from __future__ import annotations

from datetime import date
from decimal import Decimal, localcontext

import pytest
from conftest import make_bond
from hypothesis import given
from hypothesis import strategies as st

from bondengine.curve import Compounding, ZeroCurve, curve_from_flat, price_on_curve, z_spread
from bondengine.daycount import DayCount, year_fraction
from bondengine.errors import CurveError
from bondengine.numeric import CTX

D = Decimal

CURVE = ZeroCurve.from_zero_rates(
    [(D("0.25"), D("0.065")), (D("1"), D("0.068")), (D("5"), D("0.071")), (D("10"), D("0.072"))]
)


def test_log_df_is_linear_between_nodes() -> None:
    mid = CURVE.log_df(D("3"))
    l1, l5 = CURVE.log_df(D(1)), CURVE.log_df(D(5))
    assert abs(mid - (l1 + l5) / 2) < D("1e-30")
    assert CURVE.df(D(0)) == 1
    assert abs(CURVE.zero_rate(D(5)) - D("0.071")) < D("1e-30")


def test_extrapolation_flat_forward_and_front() -> None:
    # Before the first node: flat at the first zero rate.
    assert abs(CURVE.zero_rate(D("0.1")) - D("0.065")) < D("1e-30")
    # Beyond the last node: last segment's forward continues.
    fwd = (CURVE.log_df(D(5)) - CURVE.log_df(D(10))) / 5
    assert abs((CURVE.log_df(D(10)) - CURVE.log_df(D(20))) / 10 - fwd) < D("1e-30")


def test_discrete_compounding_input() -> None:
    c = ZeroCurve.from_zero_rates([(D(2), D("0.06"))], Compounding.ANNUAL)
    assert abs(c.df(D(2)) - CTX.divide(1, CTX.power(D("1.06"), 2))) < D("1e-30")


@pytest.mark.parametrize(
    "pts",
    [[], [(D(1), D("0.05")), (D(1), D("0.06"))], [(D(2), D("0.05")), (D(1), D("0.06"))], [(D(0), D("0.05"))]],
)
def test_bad_curves(pts) -> None:
    with pytest.raises(CurveError):
        ZeroCurve.from_zero_rates(pts)


def test_flat_curve_matches_hand_discounting() -> None:
    b = make_bond(rate="0.06")
    s = b.cashflows(date(2024, 3, 1))
    r = D("0.07")
    with localcontext(CTX):
        expected = sum(
            (fl.amount * (-r * year_fraction(DayCount.ACT_365F, s.settle, fl.payment_date)).exp()
             for fl in s.flows),
            D(0),
        )
        assert abs(price_on_curve(s, curve_from_flat(r)) - expected) < D("1e-28")


@given(st.decimals(min_value=D("-0.02"), max_value=D("0.08"), places=6))
def test_z_spread_round_trip(z) -> None:
    b = make_bond(rate="0.0775", maturity=date(2039, 1, 15))
    s = b.cashflows(date(2026, 2, 3))
    dirty = price_on_curve(s, CURVE, z)
    z_back, _ = z_spread(s, CURVE, dirty)
    assert abs(z_back - z) < D("1e-18")
