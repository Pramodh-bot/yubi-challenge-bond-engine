"""FLOAT FAST PATH: vectorised float64 pricing, yield solving and risk across many bonds.

This module is the only place where money math runs in binary floating point. It exists for
throughput: cash-flow streams are still generated exactly (Decimal), then converted once to dense
numpy arrays and solved for all bonds at the same time. Parity with the Decimal path is asserted in
``tests/test_fastpath.py`` (price within 1e-9 per 100 face, yield within 1e-10).

Determinism
-----------
* Rows are grouped into buckets of fixed width (next power of two >= the row's own flow count),
  so the summation layout of a row never depends on which other bonds share the batch.
* The solver freezes a row as soon as it converges, so extra iterations needed by other rows
  never touch it. A row's result therefore depends only on its own inputs: same input in any
  batch order gives bit-identical output.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from bondengine.instruments import CashflowStream

F64 = NDArray[np.float64]

YIELD_MIN = -0.5
YIELD_MAX = 5.0
MAX_ITER = 200
NEWTON_ITERS = 60  # after this many iterations every step is a bisection (guaranteed convergence)
TOL = 1e-14


@dataclass
class Bucket:
    """Bonds whose flow counts round up to the same width."""

    rows: NDArray[np.int64]  # positions in the caller's list
    T: F64  # (n, width) flow times in coupon periods, zero padded
    A: F64  # (n, width) flow amounts per 100, zero padded
    f: F64  # (n,) coupon frequency
    accrued: F64  # (n,)


def _width(n: int) -> int:
    w = 1
    while w < n:
        w *= 2
    return w


@dataclass(frozen=True)
class FlowArrays:
    """Float image of one exact cash-flow stream (built once, possibly in a worker process)."""

    T: tuple[float, ...]
    A: tuple[float, ...]
    f: int
    accrued: float


def to_arrays(s: CashflowStream) -> FlowArrays:
    return FlowArrays(
        tuple(float(fl.periods) for fl in s.flows),
        tuple(float(fl.amount) for fl in s.flows),
        s.frequency,
        float(s.accrued),
    )


def pack(rows: Sequence[FlowArrays]) -> list[Bucket]:
    """Group rows into fixed-width zero-padded buckets."""
    groups: dict[int, list[int]] = {}
    for i, r in enumerate(rows):
        groups.setdefault(_width(max(1, len(r.T))), []).append(i)
    out = []
    for width in sorted(groups):
        idx = groups[width]
        n = len(idx)
        T = np.zeros((n, width))
        A = np.zeros((n, width))
        f = np.empty(n)
        acc = np.empty(n)
        for r, i in enumerate(idx):
            fa = rows[i]
            k = len(fa.T)
            T[r, :k] = fa.T
            A[r, :k] = fa.A
            f[r] = fa.f
            acc[r] = fa.accrued
        out.append(Bucket(np.asarray(idx, dtype=np.int64), T, A, f, acc))
    return out


def price_derivs(T: F64, A: F64, f: F64, y: F64) -> tuple[F64, F64, F64]:
    """Dirty price and first/second yield derivatives for each row."""
    base = 1.0 + y / f
    if np.any(base <= 0):
        raise ValueError("1 + y/f must be > 0")
    lnv = -np.log1p(y / f)
    df = np.exp(T * lnv[:, None])
    pv = A * df
    p = pv.sum(axis=1)
    s1 = (T * pv).sum(axis=1)
    s2 = (T * (T + 1.0) * pv).sum(axis=1)
    v = 1.0 / base
    return p, -(v / f) * s1, (v * v) / (f * f) * s2


def solve_yields(b: Bucket, dirty: F64, guess: float = 0.05) -> tuple[F64, NDArray[np.int64], NDArray[np.bool_]]:
    """Vectorised safeguarded Newton. Returns (yield, iterations, ok) per row.

    ``ok`` is False where the target price is outside [P(YIELD_MAX), P(YIELD_MIN)].
    """
    n = len(b.rows)
    lo = np.full(n, YIELD_MIN)
    hi = np.full(n, YIELD_MAX)
    p_lo, _, _ = price_derivs(b.T, b.A, b.f, lo)
    p_hi, _, _ = price_derivs(b.T, b.A, b.f, hi)
    ok = (p_hi <= dirty) & (dirty <= p_lo) & np.isfinite(dirty) & (dirty > 0)
    y = np.full(n, guess)
    iters = np.zeros(n, dtype=np.int64)
    active = ok.copy()
    for it in range(1, MAX_ITER + 1):
        idx = np.nonzero(active)[0]
        if idx.size == 0:
            break
        ya = y[idx]
        p, d1, _ = price_derivs(b.T[idx], b.A[idx], b.f[idx], ya)
        r = p - dirty[idx]
        lo_a = np.where(r > 0, ya, lo[idx])
        hi_a = np.where(r > 0, hi[idx], ya)
        with np.errstate(divide="ignore", invalid="ignore"):
            newton = ya - r / d1
        use_newton = (it <= NEWTON_ITERS) & np.isfinite(newton) & (newton > lo_a) & (newton < hi_a)
        y_new = np.where(use_newton, newton, 0.5 * (lo_a + hi_a))
        done = (np.abs(y_new - ya) <= TOL * (1.0 + np.abs(ya))) | (hi_a - lo_a <= TOL) | (r == 0)
        y_new = np.where(r == 0, ya, y_new)
        y[idx] = y_new
        lo[idx] = lo_a
        hi[idx] = hi_a
        iters[idx] = it
        active[idx[done]] = False
    if np.any(active):
        raise ArithmeticError("fast-path yield solver did not converge")  # unreachable: bisection
    return y, iters, ok


@dataclass
class FastResult:
    yield_: F64
    dirty: F64
    clean: F64
    accrued: F64
    macaulay: F64
    modified: F64
    convexity: F64
    dv01: F64
    iterations: NDArray[np.int64]
    ok: NDArray[np.bool_]


def _empty(n: int) -> FastResult:
    z = np.full(n, np.nan)
    return FastResult(
        z.copy(), z.copy(), z.copy(), z.copy(), z.copy(), z.copy(), z.copy(), z.copy(),
        np.zeros(n, dtype=np.int64), np.zeros(n, dtype=bool),
    )


def _fill(out: FastResult, b: Bucket, y: F64, iters: NDArray[np.int64], ok: NDArray[np.bool_]) -> None:
    yy = np.where(ok, y, 0.0)
    p, d1, d2 = price_derivs(b.T, b.A, b.f, yy)
    mod = -d1 / p
    r = b.rows
    out.yield_[r] = y
    out.dirty[r] = p
    out.clean[r] = p - b.accrued
    out.accrued[r] = b.accrued
    out.modified[r] = mod
    out.macaulay[r] = mod * (1.0 + yy / b.f)
    out.convexity[r] = d2 / p
    out.dv01[r] = -d1 * 1e-4
    out.iterations[r] = iters
    out.ok[r] = ok


def price_from_clean(streams: Sequence[FlowArrays], clean: Sequence[float]) -> FastResult:
    """Yield and risk for every stream given clean prices. Rows with ok=False must be reported
    as errors by the caller (their numeric fields are not meaningful)."""
    n = len(streams)
    out = _empty(n)
    cl = np.asarray(clean, dtype=np.float64)
    for b in pack(streams):
        y, iters, ok = solve_yields(b, cl[b.rows] + b.accrued)
        _fill(out, b, y, iters, ok)
    return out


def price_from_yield(streams: Sequence[FlowArrays], yields: Sequence[float]) -> FastResult:
    n = len(streams)
    out = _empty(n)
    ys = np.asarray(yields, dtype=np.float64)
    for b in pack(streams):
        yb = ys[b.rows]
        ok = np.isfinite(yb) & (1.0 + yb / b.f > 0)
        _fill(out, b, yb, np.zeros(len(b.rows), dtype=np.int64), ok)
    return out
