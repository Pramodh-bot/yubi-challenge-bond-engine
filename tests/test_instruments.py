"""Floating, amortizing, callable and stub instruments."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from conftest import make_bond
from hypothesis import given
from hypothesis import strategies as st

from bondengine.daycount import DayCount
from bondengine.errors import InputValidationError, SettlementError
from bondengine.instruments import FloatingLeg, FlowKind
from bondengine.risk import risk_analytic, risk_bumped
from bondengine.pricing import (
    clean_price,
    dirty_price,
    price_to_worst,
    quote_from_clean,
    quote_from_yield,
    yield_from_dirty,
    yield_to_worst,
)
from bondengine.schedule import StubType

D = Decimal
TOL = D("1e-24")


# ------------------------------------------------------------------ floating rate


def test_frn_prices_at_par_when_yield_equals_forward_plus_spread() -> None:
    """30/360 makes each period's year fraction exactly 1/f, so the FRN behaves like a fixed bond
    paying forward + spread; discounted at that yield it must price at par on a coupon date."""
    frn = make_bond(floating=FloatingLeg(index_forward=D("0.065"), spread=D("0.012")), frequency=4)
    s = frn.cashflows(date(2025, 1, 15))
    assert abs(clean_price(s, D("0.077")) - 100) < TOL


def test_frn_current_fixing_changes_only_current_coupon() -> None:
    leg = FloatingLeg(index_forward=D("0.065"), spread=D("0.01"))
    fixed = FloatingLeg(index_forward=D("0.065"), spread=D("0.01"), current_fixing=D("0.070"))
    a = make_bond(floating=leg, frequency=4).cashflows(date(2025, 2, 20))
    b = make_bond(floating=fixed, frequency=4).cashflows(date(2025, 2, 20))
    assert b.flows[0].amount > a.flows[0].amount
    assert [f.amount for f in a.flows[1:]] == [f.amount for f in b.flows[1:]]
    assert b.accrued > a.accrued


def test_frn_coupon_floored_at_zero() -> None:
    frn = make_bond(floating=FloatingLeg(index_forward=D("-0.02"), spread=D("0.005")))
    s = frn.cashflows(date(2025, 1, 15))
    assert all(f.kind is not FlowKind.COUPON for f in s.flows)
    zero = make_bond(rate="0").cashflows(date(2025, 1, 15))
    assert dirty_price(s, D("0.04")) == dirty_price(zero, D("0.04"))


def test_frn_must_not_set_fixed_coupon() -> None:
    from dataclasses import replace

    frn = make_bond(floating=FloatingLeg(index_forward=D("0.05"), spread=D("0.01")))
    with pytest.raises(InputValidationError):
        replace(frn, coupon_rate=D("0.05")).validate()


# ------------------------------------------------------------------ amortizing

AMORT = ((date(2026, 1, 15), D(20)), (date(2028, 1, 15), D(20)), (date(2030, 1, 15), D(20)))


def test_amortizing_par_and_outstanding() -> None:
    b = make_bond(rate="0.08", amortization=AMORT)
    s0 = b.cashflows(date(2024, 1, 15))
    assert abs(clean_price(s0, D("0.08")) - 100) < TOL
    assert sum(f.amount for f in s0.flows if f.kind is FlowKind.PRINCIPAL) == 100
    # After two amortizations 60 remains: a par-coupon bond is worth its outstanding notional.
    s1 = b.cashflows(date(2028, 7, 15))
    assert abs(clean_price(s1, D("0.08")) - 60) < TOL
    # Coupon is on outstanding: 60 * 8% / 2 = 2.4
    assert s1.flows[0].amount == D("2.4")


@given(
    st.lists(st.integers(1, 18), min_size=1, max_size=6, unique=True),
    st.decimals(min_value=D("0.01"), max_value=D("0.15"), places=4),
)
def test_amortizing_par_property(slots, rate) -> None:
    dates = sorted(date(2024 + (k + 1) // 2, 7 if (k + 1) % 2 else 1, 15) for k in slots)
    amts = [D(10)] * len(dates)
    b = make_bond(rate=rate, amortization=tuple(zip(dates, amts)))
    s = b.cashflows(date(2024, 1, 15))
    assert abs(clean_price(s, rate) - 100) < TOL


def test_amortization_validation() -> None:
    with pytest.raises(InputValidationError):
        make_bond(amortization=((date(2026, 1, 15), D(100)),))  # nothing left at maturity
    with pytest.raises(InputValidationError):
        make_bond(amortization=((date(2026, 2, 1), D(10)),))  # not a coupon date
    with pytest.raises(InputValidationError):
        make_bond(amortization=((date(2028, 1, 15), D(10)), (date(2026, 1, 15), D(10))))


# ------------------------------------------------------------------ callable

CALLS = ((date(2029, 1, 15), D(102)), (date(2031, 1, 15), D(101)), (date(2033, 1, 15), D(100)))


def test_yield_to_worst_is_min_of_workouts() -> None:
    b = make_bond(rate="0.09", calls=CALLS)
    settle = date(2025, 3, 10)
    rich = yield_to_worst(b, settle, D("108"))  # trading rich: an early call is worst
    ytm = quote_from_clean(b, settle, D("108")).yield_
    assert rich.workout_date is not None and rich.yield_ < ytm
    for cd, _ in CALLS:
        ytc = yield_from_dirty(b.cashflows(settle, call_date=cd), D("108") + rich.accrued)[0]
        assert rich.yield_ <= ytc
    cheap = yield_to_worst(b, settle, D("92"))  # trading cheap: maturity is worst
    assert cheap.workout_date is None


def test_price_to_worst_consistent_with_ytw() -> None:
    b = make_bond(rate="0.09", calls=CALLS)
    settle = date(2025, 3, 10)
    ptw = price_to_worst(b, settle, D("0.06"))
    assert ptw.dirty <= quote_from_yield(b, settle, D("0.06")).dirty
    back = yield_to_worst(b, settle, ptw.clean)
    assert abs(back.yield_ - D("0.06")) < D("1e-18")
    assert back.workout_date == ptw.workout_date


def test_par_call_at_par_price_yields_coupon() -> None:
    b = make_bond(rate="0.07", calls=((date(2029, 1, 15), D(100)),))
    q = yield_to_worst(b, date(2026, 1, 15), D(100))
    assert abs(q.yield_ - D("0.07")) < D("1e-20")


def test_past_calls_ignored_and_invalid_call_dates() -> None:
    b = make_bond(rate="0.09", calls=CALLS)
    q = yield_to_worst(b, date(2032, 3, 1), D("100.5"))
    assert q.workout_date in (None, date(2033, 1, 15))
    with pytest.raises(SettlementError):
        b.cashflows(date(2032, 3, 1), call_date=date(2029, 1, 15))
    with pytest.raises(InputValidationError):
        make_bond(calls=((date(2029, 2, 1), D(100)),))


# ------------------------------------------------------------------ odd stubs priced end-to-end


@pytest.mark.parametrize("stub", list(StubType))
@pytest.mark.parametrize("dc", list(DayCount))
def test_stub_bonds_round_trip_and_risk(stub: StubType, dc: DayCount) -> None:
    b = make_bond(
        issue=date(2024, 3, 7), maturity=date(2031, 11, 22), rate="0.0815", stub=stub, day_count=dc
    )
    assert not b.schedule.periods[0].is_regular or not b.schedule.periods[-1].is_regular
    for settle in (date(2024, 3, 7), date(2024, 4, 30), date(2031, 6, 1)):
        s = b.cashflows(settle)
        y, _ = yield_from_dirty(s, dirty_price(s, D("0.0777")))
        assert abs(y - D("0.0777")) < D("1e-20")
        a, n = risk_analytic(s, y), risk_bumped(s, y)
        assert abs(a.modified_duration - n.modified_duration) < D("1e-9")


def test_short_front_stub_coupon_and_accrued() -> None:
    b = make_bond(issue=date(2024, 3, 1), rate="0.06")
    s = b.cashflows(date(2024, 3, 1))
    # 30/360: stub is 134 of 180 days -> coupon 3 * 134/180.
    assert abs(s.flows[0].amount - D(3) * (D(134) / D(180))) < D("1e-27")
    mid = b.cashflows(date(2024, 5, 1))  # 60 days into the stub
    assert abs(mid.accrued - D(3) * D(60) / D(180)) < D("1e-27")


def test_long_front_stub_coupon() -> None:
    b = make_bond(issue=date(2024, 3, 1), rate="0.06", stub=StubType.LONG_FRONT)
    s = b.cashflows(date(2024, 3, 1))
    assert abs(s.flows[0].amount - D(3) * (1 + D(134) / D(180))) < D("1e-26")
    assert abs(s.flows[0].periods - (1 + D(134) / D(180))) < D("1e-26")
