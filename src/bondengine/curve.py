"""Zero curve with linear interpolation on log discount factors, curve pricing and Z-spread.

Curve
-----
Nodes are (t, ln DF(t)) with t in years (ACT/365F from the valuation date). Between nodes ln DF
is linear in t, i.e. instantaneous forwards are piecewise flat. Before the first node the curve
runs linearly from ln DF(0) = 0 (flat at the first zero rate); beyond the last node the last
segment's forward is extended (flat-forward extrapolation).

Input zero rates may be continuously compounded (default) or annually/semi-annually compounded;
they are converted to discount factors exactly once at construction.

Pricing on the curve
--------------------
``dirty = sum_k CF_k * DF(t_k) * exp(-z t_k)`` with ``t_k`` the ACT/365F time from settlement to the
*adjusted payment date* (curve pricing uses real payment dates, unlike street-convention yield).
The Z-spread ``z`` is the continuously-compounded parallel spread over the zero curve that
reproduces a market dirty price.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from enum import Enum

from bondengine.daycount import DayCount, year_fraction
from bondengine.errors import CurveError, InputValidationError
from bondengine.instruments import CashflowStream
from bondengine.numeric import CTX, ONE, ZERO
from bondengine.solver import solve_decreasing

Z_MIN = Decimal("-0.5")
Z_MAX = Decimal("5")


class Compounding(str, Enum):
    CONTINUOUS = "continuous"
    ANNUAL = "annual"
    SEMIANNUAL = "semiannual"


@dataclass(frozen=True)
class ZeroCurve:
    times: tuple[Decimal, ...]
    log_dfs: tuple[Decimal, ...]

    @classmethod
    def from_zero_rates(
        cls,
        points: Sequence[tuple[Decimal, Decimal]],
        compounding: Compounding = Compounding.CONTINUOUS,
    ) -> ZeroCurve:
        """Build from (t_years, zero_rate) pairs. Times must be > 0, strictly increasing."""
        if not points:
            raise CurveError("zero curve needs at least one point")
        ts: list[Decimal] = []
        lds: list[Decimal] = []
        with localcontext(CTX):
            prev = ZERO
            for t, r in points:
                if t <= prev:
                    raise CurveError(f"curve times must be > 0 and strictly increasing; got {t} after {prev}")
                if compounding is Compounding.CONTINUOUS:
                    ld = -r * t
                else:
                    m = 1 if compounding is Compounding.ANNUAL else 2
                    base = ONE + r / m
                    if base <= 0:
                        raise CurveError(f"zero rate {r} invalid for {compounding.value} compounding")
                    ld = -(m * t) * base.ln()
                ts.append(t)
                lds.append(ld)
                prev = t
        return cls(tuple(ts), tuple(lds))

    def log_df(self, t: Decimal) -> Decimal:
        if t < 0:
            raise CurveError(f"negative curve time {t}")
        with localcontext(CTX):
            ts, ls = self.times, self.log_dfs
            if t == 0:
                return ZERO
            if t <= ts[0]:
                return ls[0] * t / ts[0]
            i = bisect_right(ts, t) - 1
            if i >= len(ts) - 1:
                if len(ts) == 1:
                    return ls[0] * t / ts[0]
                t0, t1, l0, l1 = ts[-2], ts[-1], ls[-2], ls[-1]
            else:
                t0, t1, l0, l1 = ts[i], ts[i + 1], ls[i], ls[i + 1]
            return l0 + (l1 - l0) * (t - t0) / (t1 - t0)

    def df(self, t: Decimal) -> Decimal:
        with localcontext(CTX):
            return self.log_df(t).exp()

    def zero_rate(self, t: Decimal) -> Decimal:
        """Continuously-compounded zero rate at t."""
        with localcontext(CTX):
            if t <= 0:
                return -self.log_dfs[0] / self.times[0]
            return -self.log_df(t) / t


def _flow_times(stream: CashflowStream) -> list[Decimal]:
    out = []
    for fl in stream.flows:
        pay = fl.payment_date if fl.payment_date > stream.settle else stream.settle
        out.append(year_fraction(DayCount.ACT_365F, stream.settle, pay))
    return out


def price_on_curve(stream: CashflowStream, curve: ZeroCurve, z: Decimal = ZERO) -> Decimal:
    """Dirty price per 100 discounting each flow on ``curve`` plus a parallel spread ``z``."""
    with localcontext(CTX):
        total = ZERO
        for fl, t in zip(stream.flows, _flow_times(stream)):
            total += fl.amount * (curve.log_df(t) - z * t).exp()
        return total


def z_spread(stream: CashflowStream, curve: ZeroCurve, dirty: Decimal) -> tuple[Decimal, int]:
    """Continuously-compounded Z-spread that reprices ``dirty``. Returns (z, iterations)."""
    if not stream.flows:
        raise InputValidationError("no remaining cash flows to solve a Z-spread for")
    times = _flow_times(stream)
    with localcontext(CTX):
        base = [fl.amount * curve.df(t) for fl, t in zip(stream.flows, times)]

    def g(z: Decimal) -> tuple[Decimal, Decimal]:
        with localcontext(CTX):
            p = d = ZERO
            for b, t in zip(base, times):
                pv = b * (-z * t).exp()
                p += pv
                d -= t * pv
            return p, d

    return solve_decreasing(g, dirty, Z_MIN, Z_MAX, ZERO, what="z-spread")


def curve_from_flat(rate: Decimal, max_years: int = 120) -> ZeroCurve:
    """Flat continuously-compounded curve (testing and FRN examples)."""
    return ZeroCurve.from_zero_rates([(Decimal(max_years), rate)])


def valuation_time(valuation: date, d: date) -> Decimal:
    return year_fraction(DayCount.ACT_365F, valuation, d)
