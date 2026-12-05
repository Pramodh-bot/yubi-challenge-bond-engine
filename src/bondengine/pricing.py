"""Yield-based pricing: dirty/clean price, accrued interest, yield from price, yield-to-worst.

Formula (street convention, compounding at the coupon frequency ``f``)::

    dirty(y) = sum_k  CF_k * (1 + y/f) ** (-T_k)

where ``T_k`` is the time of cash flow ``k`` in coupon periods from settlement (``instruments.py``).
On a coupon date of a regular bond with ``y == coupon rate`` this gives exactly 100 (par), and for
a zero-coupon bond ``100 / (1 + y/f) ** (f * t)`` with ``t = T / f`` years.

``clean = dirty - accrued``. All arithmetic is Decimal in ``numeric.CTX``; nothing is rounded
until a value leaves the public API.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from bondengine.errors import InputValidationError
from bondengine.instruments import Bond, CashflowStream
from bondengine.numeric import CTX, ONE, ZERO
from bondengine.solver import solve_decreasing

#: Yield search range (annual rate, compounding at the coupon frequency).
YIELD_MIN = Decimal("-0.5")
YIELD_MAX = Decimal("5")


def _v(y: Decimal, f: int) -> Decimal:
    base = ONE + y / f
    if base <= 0:
        raise InputValidationError(f"yield {y} invalid for frequency {f}: 1 + y/f must be > 0")
    return ONE / base


def discount_factors(stream: CashflowStream, y: Decimal) -> list[Decimal]:
    """``(1 + y/f) ** -T_k`` for each flow, built by multiplying per-step factors."""
    with localcontext(CTX):
        v = _v(y, stream.frequency)
        cache: dict[Decimal, Decimal] = {ZERO: ONE, ONE: v}
        out: list[Decimal] = []
        running = ONE
        for fl in stream.flows:
            fac = cache.get(fl.step)
            if fac is None:
                fac = v**fl.step
                cache[fl.step] = fac
            running = running * fac
            out.append(running)
        return out


def price_and_derivatives(stream: CashflowStream, y: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """Dirty price and its first and second derivatives with respect to ``y`` (analytic)."""
    with localcontext(CTX):
        f = stream.frequency
        v = _v(y, f)
        dfs = discount_factors(stream, y)
        p = s1 = s2 = ZERO
        for fl, df in zip(stream.flows, dfs):
            pv = fl.amount * df
            p += pv
            s1 += fl.periods * pv
            s2 += fl.periods * (fl.periods + ONE) * pv
        d1 = -(v / f) * s1
        d2 = (v * v) / (f * f) * s2
        return p, d1, d2


def dirty_price(stream: CashflowStream, y: Decimal) -> Decimal:
    with localcontext(CTX):
        return sum((fl.amount * df for fl, df in zip(stream.flows, discount_factors(stream, y))), ZERO)


def clean_price(stream: CashflowStream, y: Decimal) -> Decimal:
    with localcontext(CTX):
        return dirty_price(stream, y) - stream.accrued


def yield_from_dirty(
    stream: CashflowStream, dirty: Decimal, guess: Decimal | None = None
) -> tuple[Decimal, int]:
    """Yield reproducing ``dirty``. Newton with bisection fallback; returns (yield, iterations)."""
    if not stream.flows:
        raise InputValidationError("no remaining cash flows to solve a yield for")
    if dirty <= 0:
        raise InputValidationError(f"price must be > 0, got {dirty}")

    def g(y: Decimal) -> tuple[Decimal, Decimal]:
        p, d1, _ = price_and_derivatives(stream, y)
        return p, d1

    x0 = guess if guess is not None else Decimal("0.05")
    return solve_decreasing(g, dirty, YIELD_MIN, YIELD_MAX, x0, what="yield")


def yield_from_clean(
    stream: CashflowStream, clean: Decimal, guess: Decimal | None = None
) -> tuple[Decimal, int]:
    with localcontext(CTX):
        return yield_from_dirty(stream, clean + stream.accrued, guess)


@dataclass(frozen=True)
class Risk:
    """Yield risk measures. Durations in years; convexity in years^2; DV01 per 100 face."""

    macaulay_duration: Decimal
    modified_duration: Decimal
    convexity: Decimal
    dv01: Decimal


BP = Decimal("0.0001")


def risk_analytic(stream: CashflowStream, y: Decimal) -> Risk:
    """Closed-form risk from the price derivatives.

    * modified duration = -P'/P
    * Macaulay duration = modified x (1 + y/f) = sum(t_k PV_k) / P with t_k = T_k / f
    * convexity = P''/P
    * DV01 = -P' x 1bp (dirty price change for a 1bp fall in yield)
    """
    with localcontext(CTX):
        p, d1, d2 = price_and_derivatives(stream, y)
        mod = -d1 / p
        mac = mod * (ONE + y / stream.frequency)
        return Risk(mac, mod, d2 / p, -d1 * BP)


def risk_bumped(stream: CashflowStream, y: Decimal, h: Decimal = Decimal("1e-7")) -> Risk:
    """Bump-and-reprice (central differences) for cross-checking ``risk_analytic``."""
    with localcontext(CTX):
        p0 = dirty_price(stream, y)
        pu = dirty_price(stream, y + h)
        pd = dirty_price(stream, y - h)
        d1 = (pu - pd) / (2 * h)
        d2 = (pu - 2 * p0 + pd) / (h * h)
        mod = -d1 / p0
        return Risk(mod * (ONE + y / stream.frequency), mod, d2 / p0, -d1 * BP)


# ---------------------------------------------------------------------- bond-level helpers


@dataclass(frozen=True)
class Quote:
    settle: date
    yield_: Decimal
    dirty: Decimal
    clean: Decimal
    accrued: Decimal
    risk: Risk
    iterations: int = 0
    workout_date: date | None = None  # call date for yield-to-call/worst, None = maturity


def quote_from_yield(bond: Bond, settle: date, y: Decimal) -> Quote:
    s = bond.cashflows(settle)
    with localcontext(CTX):
        d = dirty_price(s, y)
        return Quote(settle, y, d, d - s.accrued, s.accrued, risk_analytic(s, y))


def quote_from_clean(bond: Bond, settle: date, clean: Decimal) -> Quote:
    s = bond.cashflows(settle)
    y, it = yield_from_clean(s, clean)
    with localcontext(CTX):
        d = clean + s.accrued
        return Quote(settle, y, d, clean, s.accrued, risk_analytic(s, y), it)


def yield_to_worst(bond: Bond, settle: date, clean: Decimal) -> Quote:
    """Lowest of yield-to-maturity and yield-to-call over every call date after settlement.

    Deterministic workout analysis (no option model): each call is treated as a redemption at
    the call price on the call date.
    """
    best = quote_from_clean(bond, settle, clean)
    for cd, _px in bond.calls:
        if cd <= settle:
            continue
        s = bond.cashflows(settle, call_date=cd)
        y, it = yield_from_clean(s, clean)
        if y < best.yield_:
            with localcontext(CTX):
                best = Quote(
                    settle, y, clean + s.accrued, clean, s.accrued, risk_analytic(s, y), it, cd
                )
    return best


def price_to_worst(bond: Bond, settle: date, y: Decimal) -> Quote:
    """Lowest dirty price over maturity and every future call date, at yield ``y``."""
    best = quote_from_yield(bond, settle, y)
    for cd, _px in bond.calls:
        if cd <= settle:
            continue
        s = bond.cashflows(settle, call_date=cd)
        with localcontext(CTX):
            d = dirty_price(s, y)
            if d < best.dirty:
                best = Quote(settle, y, d, d - s.accrued, s.accrued, risk_analytic(s, y), 0, cd)
    return best
