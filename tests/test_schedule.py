from datetime import date, timedelta
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bondengine.calendar import BusinessDayConvention as BDC
from bondengine.calendar import India, WeekendsOnly
from bondengine.daycount import DayCount, year_fraction
from bondengine.errors import ScheduleError
from bondengine.numeric import CTX
from bondengine.schedule import ScheduleSpec, StubType, generate_schedule

US = DayCount.THIRTY_360_US
IN = India()


def spec(**kw) -> ScheduleSpec:
    base = dict(
        issue_date=date(2024, 1, 15),
        maturity_date=date(2029, 1, 15),
        frequency=2,
        day_count=US,
        calendar=IN,
    )
    base.update(kw)
    return ScheduleSpec(**base)


def test_regular_semiannual() -> None:
    s = generate_schedule(spec())
    assert len(s.periods) == 10
    assert all(p.is_regular and p.period_fraction == 1 for p in s.periods)
    assert s.periods[0].unadj_end == date(2024, 7, 15)


def test_short_front_stub() -> None:
    s = generate_schedule(spec(issue_date=date(2024, 3, 1)))
    p0 = s.periods[0]
    assert (p0.unadj_start, p0.unadj_end) == (date(2024, 3, 1), date(2024, 7, 15))
    assert not p0.is_regular
    # 30/360: Mar 1 -> Jul 15 = 134 days, notional period Jan 15 -> Jul 15 = 180 days.
    assert p0.period_fraction == CTX.divide(Decimal(134), Decimal(180))
    assert all(p.is_regular for p in s.periods[1:])


def test_long_front_stub() -> None:
    s = generate_schedule(spec(issue_date=date(2024, 3, 1), stub=StubType.LONG_FRONT))
    p0 = s.periods[0]
    assert (p0.unadj_start, p0.unadj_end) == (date(2024, 3, 1), date(2025, 1, 15))
    assert p0.period_fraction == CTX.add(1, CTX.divide(Decimal(134), Decimal(180)))
    assert len(p0.pieces) == 2


def test_short_and_long_back_stub() -> None:
    s = generate_schedule(spec(maturity_date=date(2029, 3, 1), stub=StubType.SHORT_BACK))
    last = s.periods[-1]
    assert (last.unadj_start, last.unadj_end) == (date(2029, 1, 15), date(2029, 3, 1))
    assert last.period_fraction == CTX.divide(Decimal(46), Decimal(180))
    s2 = generate_schedule(spec(maturity_date=date(2029, 3, 1), stub=StubType.LONG_BACK))
    last2 = s2.periods[-1]
    assert (last2.unadj_start, last2.unadj_end) == (date(2028, 7, 15), date(2029, 3, 1))
    assert last2.period_fraction == CTX.add(1, CTX.divide(Decimal(46), Decimal(180)))


def test_explicit_first_and_penultimate_dates() -> None:
    s = generate_schedule(
        spec(
            issue_date=date(2024, 2, 1),
            first_coupon_date=date(2024, 7, 15),
            penultimate_coupon_date=date(2028, 7, 15),
            maturity_date=date(2028, 11, 30),
        )
    )
    assert s.periods[0].unadj_end == date(2024, 7, 15)
    assert s.periods[-1].unadj_start == date(2028, 7, 15)
    assert s.periods[-1].unadj_end == date(2028, 11, 30)


def test_end_of_month_rule() -> None:
    s = generate_schedule(
        spec(issue_date=date(2024, 2, 29), maturity_date=date(2026, 2, 28), eom=True)
    )
    ends = [p.unadj_end for p in s.periods]
    assert ends == [date(2024, 8, 31), date(2025, 2, 28), date(2025, 8, 31), date(2026, 2, 28)]
    assert all(p.is_regular for p in s.periods)
    s2 = generate_schedule(
        spec(issue_date=date(2024, 2, 29), maturity_date=date(2026, 2, 28), eom=False)
    )
    assert [p.unadj_end for p in s2.periods][0] == date(2024, 8, 28)


def test_payment_dates_adjusted_accrual_unadjusted() -> None:
    # 15 Aug is a holiday in India: the payment moves, the accrual end does not.
    s = generate_schedule(
        spec(issue_date=date(2024, 2, 15), maturity_date=date(2026, 8, 15), bdc=BDC.FOLLOWING)
    )
    p = s.periods[0]
    assert p.accrual_end == date(2024, 8, 15)
    assert p.payment_date == date(2024, 8, 16)


def test_collapsing_stub_rejected_with_typed_error() -> None:
    # Issue Saturday 1 Jan 2000, maturity Sunday: Preceding rolls payment before issue.
    with pytest.raises(ScheduleError, match="collapses"):
        generate_schedule(
            spec(issue_date=date(2000, 1, 1), maturity_date=date(2000, 1, 2), bdc=BDC.PRECEDING)
        )


def test_maturity_on_holiday() -> None:
    # 26 Jan 2030 is a Saturday and Republic Day.
    s = generate_schedule(spec(issue_date=date(2025, 1, 26), maturity_date=date(2030, 1, 26)))
    assert s.periods[-1].payment_date == date(2030, 1, 28)
    assert s.periods[-1].accrual_end == date(2030, 1, 26)


def test_adjusted_accrual_tiles() -> None:
    s = generate_schedule(
        spec(issue_date=date(2024, 2, 15), maturity_date=date(2026, 8, 15), adjust_accrual=True)
    )
    assert s.periods[0].accrual_end == date(2024, 8, 16) == s.periods[1].accrual_start


def test_record_dates() -> None:
    s = generate_schedule(spec(ex_coupon_days=15))
    p = s.periods[0]
    assert p.record_date <= p.payment_date - timedelta(days=15)
    assert IN.is_business_day(p.record_date)


@pytest.mark.parametrize(
    "kw",
    [
        dict(frequency=3),
        dict(maturity_date=date(2024, 1, 15)),
        dict(first_coupon_date=date(2023, 1, 1)),
        dict(penultimate_coupon_date=date(2030, 1, 1)),
        dict(ex_coupon_days=-1),
    ],
)
def test_invalid_specs(kw) -> None:
    with pytest.raises(ScheduleError):
        generate_schedule(spec(**kw))


def test_cache_returns_same_object() -> None:
    assert generate_schedule(spec()) is generate_schedule(spec())


# ---------------------------------------------------------------- property-based invariants

spec_strategy = st.builds(
    lambda issue, years, days, f, dc, stub, eom, bdc, adj: ScheduleSpec(
        issue_date=issue,
        maturity_date=issue + timedelta(days=365 * years + days),
        frequency=f,
        day_count=dc,
        calendar=IN,
        bdc=bdc,
        eom=eom,
        stub=stub,
        adjust_accrual=adj,
    ),
    st.dates(min_value=date(2000, 1, 1), max_value=date(2040, 12, 31)),
    st.integers(min_value=0, max_value=40),
    st.integers(min_value=1, max_value=364),
    st.sampled_from([1, 2, 4, 12]),
    st.sampled_from(list(DayCount)),
    st.sampled_from(list(StubType)),
    st.booleans(),
    st.sampled_from([BDC.FOLLOWING, BDC.MODIFIED_FOLLOWING, BDC.PRECEDING]),
    st.booleans(),
)


@settings(max_examples=300, deadline=None)
@given(spec_strategy)
def test_periods_tile_without_gaps_or_overlaps(sp: ScheduleSpec) -> None:
    try:
        s = generate_schedule(sp)
    except ScheduleError as exc:
        # Only a few-day stub that collapses under date adjustment may be rejected.
        assert "collapses" in str(exc)
        return
    ps = s.periods
    assert ps[0].accrual_start == sp.issue_date
    for a, b in zip(ps, ps[1:]):
        assert a.accrual_end == b.accrual_start  # no gap, no overlap
        assert a.unadj_end == b.unadj_start
    for p in ps:
        assert p.accrual_start < p.accrual_end
        # 30/360 can give a zero-length period (e.g. 30 Jan -> 31 Jan); ACT conventions cannot.
        if sp.day_count in (DayCount.THIRTY_360_US, DayCount.THIRTY_E_360):
            assert p.period_fraction >= 0
        else:
            assert p.period_fraction > 0
        assert p.record_date <= p.payment_date
    if not sp.adjust_accrual:
        assert ps[-1].accrual_end == sp.maturity_date
        # Only the two outermost periods may be irregular.
        assert all(p.is_regular for p in ps[1:-1])
    # Additivity of accrual fractions (exact for every convention except 30/360 US).
    if sp.day_count is not DayCount.THIRTY_360_US:
        total = Decimal(0)
        for p in ps:
            total = CTX.add(total, p.year_fraction)
        whole = year_fraction(sp.day_count, ps[0].accrual_start, ps[-1].accrual_end)
        # 34 significant digits on totals up to ~40 years: allow last-digit rounding per period.
        assert abs(CTX.subtract(total, whole)) < Decimal("1e-28")


@settings(max_examples=200, deadline=None)
@given(spec_strategy)
def test_accrued_fraction_continuous_and_monotone(sp: ScheduleSpec) -> None:
    try:
        s = generate_schedule(sp)
    except ScheduleError:
        return
    p = s.periods[0]
    prev = Decimal(-1)
    d = p.accrual_start
    while d <= p.accrual_end:
        a = p.accrued_fraction(sp.day_count, d)
        assert a >= prev
        prev = a
        d += timedelta(days=max(1, (p.accrual_end - p.accrual_start).days // 20))
    assert p.accrued_fraction(sp.day_count, p.accrual_start) == 0
    assert p.accrued_fraction(sp.day_count, p.accrual_end) == p.period_fraction


def test_weekends_calendar_works_too() -> None:
    s = generate_schedule(spec(calendar=WeekendsOnly()))
    assert len(s.periods) == 10
