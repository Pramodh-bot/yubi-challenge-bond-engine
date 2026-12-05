"""Pricing invariants, known answers and edge cases (Decimal path)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import make_bond
from hypothesis import assume, given
from hypothesis import strategies as st

from bondengine.daycount import DayCount, year_fraction
from bondengine.errors import InputValidationError, SettlementError, YieldNotBracketedError
from bondengine.numeric import CTX
from bondengine.risk import risk_analytic, risk_bumped
from bondengine.pricing import (
    clean_price,
    dirty_price,
    quote_from_clean,
    quote_from_yield,
    yield_from_clean,
    yield_from_dirty,
)

D = Decimal
ALL_DC = list(DayCount)

rates = st.decimals(min_value=D("0.0005"), max_value=D("0.20"), places=4)
yields = st.decimals(min_value=D("-0.03"), max_value=D("0.40"), places=6)
freqs = st.sampled_from([1, 2, 4, 12])
dcs = st.sampled_from(ALL_DC)
issues = st.dates(min_value=date(2000, 1, 1), max_value=date(2040, 12, 31))


def regular_bond(issue: date, years: int, rate: Decimal, f: int, dc: DayCount):
    return make_bond(
        issue=issue,
        maturity=date(issue.year + years, issue.month, min(issue.day, 28)),
        rate=rate,
        frequency=f,
        day_count=dc,
    ) if issue.day <= 28 else None


# ------------------------------------------------------------------------ invariants


@given(issues, st.integers(1, 30), rates, freqs, dcs, st.data())
def test_par_bond_prices_at_100_on_coupon_dates(issue, years, rate, f, dc, data) -> None:
    assume(issue.day <= 28)
    b = regular_bond(issue, years, rate, f, dc)
    regular_starts = [p.accrual_start for p in b.schedule.periods if p.is_regular]
    settle = data.draw(st.sampled_from(regular_starts))
    s = b.cashflows(settle)
    assert s.accrued == 0
    assert abs(clean_price(s, rate) - 100) < D("1e-24")


@given(issues, st.integers(1, 40), rates, freqs, dcs, yields, yields, st.integers(0, 4000))
def test_price_strictly_decreasing_in_yield(issue, years, rate, f, dc, y1, y2, offset) -> None:
    assume(issue.day <= 28 and y1 != y2)
    b = regular_bond(issue, years, rate, f, dc)
    settle = issue + timedelta(days=offset % ((b.spec.maturity_date - issue).days))
    s = b.cashflows(settle)
    lo, hi = sorted((y1, y2))
    assert dirty_price(s, lo) > dirty_price(s, hi)


@given(issues, st.integers(1, 40), rates, freqs, dcs, yields, st.integers(0, 4000))
def test_yield_round_trip(issue, years, rate, f, dc, y, offset) -> None:
    assume(issue.day <= 28)
    b = regular_bond(issue, years, rate, f, dc)
    settle = issue + timedelta(days=offset % ((b.spec.maturity_date - issue).days))
    s = b.cashflows(settle)
    y_back, _ = yield_from_dirty(s, dirty_price(s, y))
    assert abs(y_back - y) < D("1e-10")


@given(issues, st.integers(1, 30), freqs, dcs, yields, st.integers(0, 4000))
def test_zero_coupon_closed_form(issue, years, f, dc, y, offset) -> None:
    """Zero-coupon dirty = clean = 100 / (1 + y/f) ** (f t), t = remaining periods / f."""
    assume(issue.day <= 28)
    b = regular_bond(issue, years, D(0), f, dc)
    settle = issue + timedelta(days=offset % ((b.spec.maturity_date - issue).days))
    s = b.cashflows(settle)
    sch = b.schedule
    k = sch.period_index(settle)
    p = sch.periods[k]
    # Independent time computation: unaccrued fraction of the current period (1 - accrued
    # fraction, i.e. "E - A" days; for 30/360 US this differs from DCF(settle, next)/E because
    # that convention is not additive) + whole periods after it.
    w = CTX.subtract(
        1,
        CTX.divide(year_fraction(dc, p.accrual_start, settle), year_fraction(dc, p.accrual_start, p.accrual_end)),
    )
    n_after = len(sch.periods) - 1 - k
    ft = CTX.add(w, D(n_after))
    expected = CTX.divide(D(100), CTX.power(CTX.add(1, CTX.divide(y, D(f))), ft))
    assert s.accrued == 0
    assert abs(clean_price(s, y) - expected) < D("1e-24")


@given(issues, st.integers(1, 20), rates, freqs, dcs, yields)
def test_dirty_equals_clean_plus_accrued_and_accrual_path(issue, years, rate, f, dc, y) -> None:
    assume(issue.day <= 28)
    b = regular_bond(issue, years, rate, f, dc)
    per = b.schedule.periods[0]
    # The first period can be a stub (e.g. EOM rule: issue 28 Feb 2000, maturity 28 Feb 2001
    # rolls to 29 Feb 2000), so scale the coupon by its period fraction.
    full = CTX.divide(CTX.multiply(D(100), rate), D(f))
    coupon = CTX.multiply(full, per.period_fraction)
    prev = D(-1)
    d = per.accrual_start
    while d < per.accrual_end:
        s = b.cashflows(d)
        # Identity up to the last of 34 significant digits.
        assert abs(CTX.subtract(CTX.subtract(dirty_price(s, y), clean_price(s, y)), s.accrued)) < D(
            "1e-28"
        )
        assert s.accrued >= prev  # non-decreasing inside the period
        # Continuity: one calendar day adds at most 3 accrual days (30/360 counts 28 Feb -> 1 Mar
        # as 3 days) out of a period of at least 28 days.
        assert s.accrued - max(prev, D(0)) <= full * 3 / 28 + D("1e-20")
        prev = s.accrued
        d += timedelta(days=1)
    # Accrued resets to exactly 0 on the next coupon date (if the bond is still alive).
    if len(b.schedule.periods) > 1:
        assert b.cashflows(per.accrual_end).accrued == 0
    # Just before the coupon date the accrued is within one day of a full coupon.
    assert coupon - b.cashflows(per.accrual_end - timedelta(days=1)).accrued <= full * 3 / 28


@given(issues, st.integers(1, 100), rates, freqs, dcs, yields, st.integers(0, 40000))
def test_analytic_risk_matches_bump_and_reprice(issue, years, rate, f, dc, y, offset) -> None:
    assume(issue.day <= 28)
    b = regular_bond(issue, years, rate, f, dc)
    settle = issue + timedelta(days=offset % ((b.spec.maturity_date - issue).days))
    s = b.cashflows(settle)
    a, n = risk_analytic(s, y), risk_bumped(s, y)
    for x, z in [
        (a.modified_duration, n.modified_duration),
        (a.macaulay_duration, n.macaulay_duration),
        (a.dv01, n.dv01),
        (a.convexity, n.convexity),
    ]:
        assert abs(x - z) <= D("1e-6") * max(D(1), abs(x))


# ------------------------------------------------------------------------ known answers


def test_fabozzi_textbook_bond() -> None:
    """Fabozzi, Bond Markets: 20y 9% semi-annual bond at a 12% yield prices at 77.4306."""
    b = make_bond(issue=date(2020, 1, 15), maturity=date(2040, 1, 15), rate="0.09")
    s = b.cashflows(date(2020, 1, 15))
    assert abs(clean_price(s, D("0.12")) - D("77.4306")) < D("0.00005")
    # Exact closed form 4.5 * (1 - 1.06^-40) / 0.06 + 100 * 1.06^-40:
    assert abs(clean_price(s, D("0.12")) - D("77.43055469271264513109469392532")) < D("1e-27")
    y, _ = yield_from_clean(s, D("77.4306"))
    assert abs(y - D("0.12")) < D("1e-6")


def test_zero_coupon_textbook() -> None:
    """5y zero at 6% semi-annual: 100 / 1.03^10 = 74.4094."""
    b = make_bond(issue=date(2020, 1, 15), maturity=date(2025, 1, 15), rate="0")
    s = b.cashflows(date(2020, 1, 15))
    assert abs(clean_price(s, D("0.06")) - D("74.40939149")) < D("1e-8")


def test_accrued_30_360_known_value() -> None:
    """6% semi-annual 30/360: last coupon 1 Mar, settle 17 Jul -> 136/180 of a 3.00 coupon."""
    b = make_bond(issue=date(2023, 3, 1), maturity=date(2033, 3, 1), rate="0.06")
    s = b.cashflows(date(2023, 7, 17))
    assert s.accrued == CTX.divide(CTX.multiply(D(3), D(136)), D(180))


def test_accrued_act_365f_known_value() -> None:
    """8% semi-annual ACT/365F, period 15 Jan -> 15 Jul 2024 (182 days), settle 15 Apr (91 days)."""
    b = make_bond(rate="0.08", day_count=DayCount.ACT_365F)
    s = b.cashflows(date(2024, 4, 15))
    assert s.accrued == CTX.divide(CTX.multiply(D(4), D(91)), D(182))


def test_risk_known_values_par_bond() -> None:
    """Par 2y 10% annual bond: Macaulay = (10/1.1 + 2*110/1.21)/100 = 1.909090..."""
    b = make_bond(issue=date(2024, 1, 15), maturity=date(2026, 1, 15), rate="0.10", frequency=1)
    s = b.cashflows(date(2024, 1, 15))
    r = risk_analytic(s, D("0.10"))
    assert abs(r.macaulay_duration - D("1.909090909090909090909090909")) < D("1e-25")
    assert abs(r.modified_duration - r.macaulay_duration / D("1.1")) < D("1e-25")


# ------------------------------------------------------------------------ edge cases


def test_negative_and_zero_yields() -> None:
    b = make_bond(rate="0.01")
    s = b.cashflows(date(2024, 1, 15))
    p0 = clean_price(s, D(0))
    assert p0 == D(100) + D(20) * D("0.5")  # sum of undiscounted flows: 100 + 20 coupons of 0.5
    pneg = clean_price(s, D("-0.01"))
    assert pneg > p0
    y, _ = yield_from_clean(s, pneg)
    assert abs(y + D("0.01")) < D("1e-20")
    ytiny, _ = yield_from_clean(s, clean_price(s, D("1e-12")))
    assert abs(ytiny - D("1e-12")) < D("1e-20")


def test_very_long_and_very_short_bonds() -> None:
    long = make_bond(issue=date(2024, 1, 15), maturity=date(2124, 1, 15), rate="0.07", frequency=12)
    s = long.cashflows(date(2030, 6, 3))
    y, _ = yield_from_dirty(s, dirty_price(s, D("0.0712")))
    assert abs(y - D("0.0712")) < D("1e-20")
    short = make_bond(issue=date(2024, 1, 15), maturity=date(2024, 1, 16), rate="0.07", frequency=2)
    s2 = short.cashflows(date(2024, 1, 15))
    assert len(s2.flows) == 2  # tiny stub coupon + principal
    y2, _ = yield_from_dirty(s2, dirty_price(s2, D("0.065")))
    assert abs(y2 - D("0.065")) < D("1e-14")


def test_settlement_outside_bond_life() -> None:
    b = make_bond()
    with pytest.raises(SettlementError):
        b.cashflows(date(2034, 1, 15))  # on maturity
    with pytest.raises(SettlementError):
        b.cashflows(date(2035, 1, 1))  # after maturity
    with pytest.raises(SettlementError):
        b.cashflows(date(2023, 1, 1))  # before issue


def test_unattainable_price_and_bad_inputs() -> None:
    s = make_bond().cashflows(date(2024, 3, 1))
    with pytest.raises(YieldNotBracketedError):
        yield_from_clean(s, D("100000"))
    with pytest.raises(InputValidationError):
        yield_from_dirty(s, D("-1"))
    with pytest.raises(InputValidationError):
        dirty_price(s, D("-2.5"))  # 1 + y/f <= 0


def test_ex_coupon_negative_accrued() -> None:
    b = make_bond(ex_coupon_days=10)
    # Coupon 15 Jul 2024 (Mon); record date = 5 Jul. Settle 10 Jul: ex-coupon.
    s = b.cashflows(date(2024, 7, 10))
    assert s.ex_coupon
    assert s.accrued < 0
    assert s.flows[0].payment_date > date(2024, 7, 15)  # first flow is the next coupon
    cum = b.cashflows(date(2024, 7, 4))
    assert not cum.ex_coupon and cum.accrued > 0
    with pytest.raises(SettlementError):
        b.cashflows(date(2034, 1, 10))  # inside final ex window


def test_quotes_consistent() -> None:
    b = make_bond(rate="0.0725", day_count=DayCount.ACT_ACT_ISDA)
    q1 = quote_from_yield(b, date(2025, 5, 20), D("0.068"))
    q2 = quote_from_clean(b, date(2025, 5, 20), q1.clean)
    assert abs(q2.yield_ - D("0.068")) < D("1e-20")
    assert abs(CTX.subtract(q1.dirty, CTX.add(q1.clean, q1.accrued))) < D("1e-28")
