"""Yield risk: Macaulay and modified duration, convexity, DV01.

Each measure is computed analytically from the closed-form price derivatives and, for
cross-checking, by bump-and-reprice (central differences). ``tests/test_pricing.py`` asserts they
agree to 1e-6 relative on random bonds up to 100 years.

Definitions (P = dirty price per 100, y = yield compounded at frequency f):

* modified duration  D_mod = -P'(y) / P
* Macaulay duration  D_mac = D_mod x (1 + y/f) = sum(t_k PV_k) / P, t_k = T_k / f years
* convexity          C = P''(y) / P
* DV01               -P'(y) x 0.0001 (price change per 100 face for a 1bp fall in yield)
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING

from bondengine.numeric import CTX, ONE

if TYPE_CHECKING:
    from bondengine.instruments import CashflowStream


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
    from bondengine.pricing import price_and_derivatives  # deferred: pricing imports this module

    with localcontext(CTX):
        p, d1, d2 = price_and_derivatives(stream, y)
        mod = -d1 / p
        mac = mod * (ONE + y / stream.frequency)
        return Risk(mac, mod, d2 / p, -d1 * BP)


def risk_bumped(stream: CashflowStream, y: Decimal, h: Decimal = Decimal("1e-7")) -> Risk:
    """Bump-and-reprice (central differences) for cross-checking ``risk_analytic``."""
    from bondengine.pricing import dirty_price  # deferred: pricing imports this module

    with localcontext(CTX):
        p0 = dirty_price(stream, y)
        pu = dirty_price(stream, y + h)
        pd = dirty_price(stream, y - h)
        d1 = (pu - pd) / (2 * h)
        d2 = (pu - 2 * p0 + pd) / (h * h)
        mod = -d1 / p0
        return Risk(mod * (ONE + y / stream.frequency), mod, d2 / p0, -d1 * BP)
