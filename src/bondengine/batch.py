"""Batch pricing engine.

Two paths over the same validated inputs:

* **exact** (default): Decimal arithmetic per bond, fanned out over worker processes in fixed-size
  chunks. ``Pool.map`` returns results in input order, so output order never depends on scheduling.
* **fast**: exact cash-flow generation, then the vectorised float64 solver in ``fastpath.py``.

Each output row depends only on its own input row (schedules are cached by the frozen term-sheet
spec, which is a pure function of the input), so the same input gives byte-identical output in any
order, with any worker count. ``result_digest`` hashes the canonical output for checking this.

Errors never abort the batch: a row that fails validation or pricing is reported with
``status=error`` and a typed message; numeric fields are left empty (never NaN).
"""

from __future__ import annotations

import csv
import hashlib
import io
import multiprocessing as mp
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from bondengine import fastpath
from bondengine.calendar import add_business_days
from bondengine.curve import ZeroCurve, z_spread
from bondengine.errors import BondEngineError
from bondengine.instruments import Bond
from bondengine.models import BondInput
from bondengine.numeric import q
from bondengine.pricing import Quote, price_to_worst, quote_from_clean, quote_from_yield, yield_to_worst

COLUMNS = (
    "id",
    "status",
    "settle",
    "yield",
    "clean",
    "dirty",
    "accrued",
    "macaulay",
    "modified",
    "convexity",
    "dv01",
    "workout_date",
    "z_spread",
    "iterations",
    "error",
)


@dataclass(frozen=True)
class Job:
    item: BondInput
    curve: ZeroCurve | None = None
    holiday_file: str | None = None


def settlement_date(bond: Bond, trade: date) -> date:
    return add_business_days(trade, bond.settlement_lag, bond.spec.calendar)


def _row(item: BondInput, q_: Quote, z: Decimal | None) -> dict[str, str]:
    r = q_.risk
    return {
        "id": item.id,
        "status": "ok",
        "settle": q_.settle.isoformat(),
        "yield": str(q(q_.yield_)),
        "clean": str(q(q_.clean)),
        "dirty": str(q(q_.dirty)),
        "accrued": str(q(q_.accrued)),
        "macaulay": str(q(r.macaulay_duration)),
        "modified": str(q(r.modified_duration)),
        "convexity": str(q(r.convexity)),
        "dv01": str(q(r.dv01)),
        "workout_date": q_.workout_date.isoformat() if q_.workout_date else "",
        "z_spread": "" if z is None else str(q(z)),
        "iterations": str(q_.iterations),
        "error": "",
    }


def error_row(bond_id: str, exc: Exception) -> dict[str, str]:
    row = dict.fromkeys(COLUMNS, "")
    row.update(id=bond_id, status="error", error=f"{type(exc).__name__}: {exc}")
    return row


def price_job(job: Job) -> dict[str, str]:
    """Price one input row on the exact (Decimal) path."""
    item = job.item
    try:
        bond = item.to_bond(job.holiday_file)
        if item.trade_date is None or (item.quote_clean is None and item.quote_yield is None):
            raise BondEngineError("row has no quote (trade_date + quote_clean or quote_yield)")
        settle = settlement_date(bond, item.trade_date)
        if item.quote_clean is not None:
            qt = yield_to_worst(bond, settle, item.quote_clean) if bond.calls else quote_from_clean(
                bond, settle, item.quote_clean
            )
        else:
            assert item.quote_yield is not None
            qt = price_to_worst(bond, settle, item.quote_yield) if bond.calls else quote_from_yield(
                bond, settle, item.quote_yield
            )
        z = None
        if job.curve is not None:
            stream = bond.cashflows(settle, call_date=qt.workout_date)
            z, _ = z_spread(stream, job.curve, qt.dirty)
        return _row(item, qt, z)
    except (BondEngineError, ArithmeticError, ValueError) as exc:
        return error_row(item.id, exc)


def _price_chunk(jobs: list[Job]) -> list[dict[str, str]]:
    return [price_job(j) for j in jobs]


def run_exact(
    items: Sequence[BondInput],
    curve: ZeroCurve | None = None,
    workers: int = 1,
    holiday_file: str | None = None,
    chunk_size: int = 256,
) -> list[dict[str, str]]:
    """Decimal path. ``workers > 1`` uses a spawn-context process pool; output is in input order."""
    jobs = [Job(it, curve, holiday_file) for it in items]
    if workers <= 1 or len(jobs) <= chunk_size:
        return _price_chunk(jobs)
    chunks = [jobs[i : i + chunk_size] for i in range(0, len(jobs), chunk_size)]
    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=workers) as pool:
        parts = pool.map(_price_chunk, chunks, chunksize=1)
    return [row for part in parts for row in part]


def _fast_float(x: float) -> str:
    # repr of a float is the shortest round-tripping decimal: deterministic text.
    return repr(float(x))


def _prepare_fast(jobs: list[Job]) -> list[tuple[str, object]]:
    """Worker side of the fast path: exact cash flows -> float arrays (or a finished row)."""
    out: list[tuple[str, object]] = []
    for job in jobs:
        item = job.item
        if item.calls:
            # Yield-to-worst needs one solve per workout date: exact path handles callables.
            out.append(("row", price_job(job)))
            continue
        try:
            bond = item.to_bond(job.holiday_file)
            if item.trade_date is None or (item.quote_clean is None and item.quote_yield is None):
                raise BondEngineError("row has no quote (trade_date + quote_clean or quote_yield)")
            settle = settlement_date(bond, item.trade_date)
            arrays = fastpath.to_arrays(bond.cashflows(settle))
            if item.quote_clean is not None:
                out.append(("clean", (arrays, float(item.quote_clean), settle)))
            else:
                assert item.quote_yield is not None
                out.append(("yield", (arrays, float(item.quote_yield), settle)))
        except (BondEngineError, ArithmeticError, ValueError) as exc:
            out.append(("row", error_row(item.id, exc)))
    return out


def run_fast(
    items: Sequence[BondInput],
    workers: int = 1,
    holiday_file: str | None = None,
    chunk_size: int = 512,
) -> list[dict[str, str]]:
    """Float fast path for yield-to-maturity / price-from-yield.

    Cash flows are generated exactly (in parallel when ``workers > 1``), then solved for all bonds
    at once in float64. Callable bonds (yield-to-worst) are routed to the exact path row by row;
    Z-spreads are only produced by ``run_exact``.
    """
    jobs = [Job(it, None, holiday_file) for it in items]
    if workers <= 1 or len(jobs) <= chunk_size:
        prepared = _prepare_fast(jobs)
    else:
        chunks = [jobs[i : i + chunk_size] for i in range(0, len(jobs), chunk_size)]
        with mp.get_context("spawn").Pool(processes=workers) as pool:
            parts = pool.map(_prepare_fast, chunks, chunksize=1)
        prepared = [x for part in parts for x in part]

    out: list[dict[str, str] | None] = [None] * len(items)
    by_kind: dict[str, list[tuple[int, fastpath.FlowArrays, float, date]]] = {"clean": [], "yield": []}
    for i, (kind, payload) in enumerate(prepared):
        if kind == "row":
            out[i] = payload  # type: ignore[assignment]
        else:
            arrays, value, settle = payload  # type: ignore[misc]
            by_kind[kind].append((i, arrays, value, settle))
    for kind, rows in by_kind.items():
        if not rows:
            continue
        arrs = [r[1] for r in rows]
        vals = [r[2] for r in rows]
        res = (fastpath.price_from_clean if kind == "clean" else fastpath.price_from_yield)(arrs, vals)
        for k, (i, _a, _v, settle) in enumerate(rows):
            if not res.ok[k]:
                out[i] = error_row(
                    items[i].id,
                    BondEngineError("price/yield outside solvable range (fast path)"),
                )
                continue
            out[i] = {
                "id": items[i].id,
                "status": "ok",
                "settle": settle.isoformat(),
                "yield": _fast_float(res.yield_[k]),
                "clean": _fast_float(res.clean[k]),
                "dirty": _fast_float(res.dirty[k]),
                "accrued": _fast_float(res.accrued[k]),
                "macaulay": _fast_float(res.macaulay[k]),
                "modified": _fast_float(res.modified[k]),
                "convexity": _fast_float(res.convexity[k]),
                "dv01": _fast_float(res.dv01[k]),
                "workout_date": "",
                "z_spread": "",
                "iterations": str(int(res.iterations[k])),
                "error": "",
            }
    assert all(r is not None for r in out)
    return [r for r in out if r is not None]


def to_csv(rows: Sequence[dict[str, str]]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def result_digest(rows: Sequence[dict[str, str]]) -> str:
    """SHA-256 of the canonical CSV (rows sorted by id): equal digests = identical results."""
    return hashlib.sha256(to_csv(sorted(rows, key=lambda r: r["id"])).encode()).hexdigest()


def write_csv(rows: Sequence[dict[str, str]], path: str | Path) -> None:
    Path(path).write_text(to_csv(rows), encoding="utf-8")


def default_workers() -> int:
    return max(1, os.cpu_count() or 1)
