"""Known-answer tests for day counts. Expected values are hand-counted fractions, not engine output."""

from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.daycount import DayCount, day_count_days, year_fraction
from bondengine.numeric import CTX

D = date
US, E, A360, A365, ISDA = (
    DayCount.THIRTY_360_US,
    DayCount.THIRTY_E_360,
    DayCount.ACT_360,
    DayCount.ACT_365F,
    DayCount.ACT_ACT_ISDA,
)


def frac(x: Decimal) -> Fraction:
    return Fraction(x)


def close(x: Decimal, f: Fraction, tol: Fraction = Fraction(1, 10**30)) -> bool:
    return abs(Fraction(x) - f) < tol


# ISDA 2006 / "EMU and market conventions" example: 1 Nov 2003 - 1 May 2004 (182 days).
@pytest.mark.parametrize(
    "dc, expected",
    [
        (ISDA, Fraction(61, 365) + Fraction(121, 366)),  # 0.497724380567...
        (A365, Fraction(182, 365)),
        (A360, Fraction(182, 360)),
        (US, Fraction(180, 360)),
        (E, Fraction(180, 360)),
    ],
)
def test_isda_reference_period(dc: DayCount, expected: Fraction) -> None:
    assert close(year_fraction(dc, D(2003, 11, 1), D(2004, 5, 1)), expected)


def test_isda_value_matches_published_decimal() -> None:
    # Published ISDA figure 0.49772438056740...
    v = year_fraction(ISDA, D(2003, 11, 1), D(2004, 5, 1))
    assert abs(v - Decimal("0.497724380567")) < Decimal("1e-12")


def test_act_act_isda_spanning_year_end_into_leap() -> None:
    # 30 Jul 1999 - 30 Jan 2000: 155 days in 1999, 29 days in 2000 (leap).
    assert close(
        year_fraction(ISDA, D(1999, 7, 30), D(2000, 1, 30)),
        Fraction(155, 365) + Fraction(29, 366),
    )


def test_act_act_isda_from_feb29() -> None:
    # 29 Feb 2008 -> 1 Jan 2009 = 307 days (leap year), 1 Jan 2009 -> 28 Feb 2009 = 58 days.
    assert close(
        year_fraction(ISDA, D(2008, 2, 29), D(2009, 2, 28)), Fraction(307, 366) + Fraction(58, 365)
    )
    assert year_fraction(A365, D(2008, 2, 29), D(2009, 2, 28)) == Decimal(1)


@pytest.mark.parametrize(
    "start, end, us_days, e_days",
    [
        # 31st of month: both conventions clamp both 31sts.
        (D(2024, 1, 31), D(2024, 3, 31), 60, 60),
        # D2 = 31 with D1 < 30: US keeps 31, 30E clamps to 30.
        (D(2024, 1, 15), D(2024, 3, 31), 76, 75),
        # D1 = last day of February: US treats it as 30.
        (D(2008, 2, 29), D(2008, 8, 31), 180, 181),
        # Both last day of February: US sets both to 30.
        (D(2007, 2, 28), D(2008, 2, 29), 360, 361),
        # Non-leap February end to month end.
        (D(2023, 2, 28), D(2023, 3, 31), 30, 32),
        # Plain mid-month.
        (D(2024, 3, 15), D(2024, 9, 15), 180, 180),
    ],
)
def test_thirty_360_variants(start: date, end: date, us_days: int, e_days: int) -> None:
    assert day_count_days(US, start, end) == us_days
    assert day_count_days(E, start, end) == e_days
    # Compare in the engine's 34-digit context, not Python's default 28-digit context.
    assert year_fraction(US, start, end) == CTX.divide(Decimal(us_days), Decimal(360))
    assert year_fraction(E, start, end) == CTX.divide(Decimal(e_days), Decimal(360))


def test_thirty_360_us_is_not_additive_counterexample() -> None:
    """30/360 US depends on both endpoints, so splitting a period can change the total.

    Documented limitation of the schedule-additivity invariant (see SUBMISSION.md).
    """
    a, m, b = D(2024, 1, 31), D(2024, 2, 29), D(2024, 3, 31)
    split = day_count_days(US, a, m) + day_count_days(US, m, b)
    whole = day_count_days(US, a, b)
    assert (split, whole) == (59, 60)


def test_zero_length_and_reverse() -> None:
    for dc in DayCount:
        assert year_fraction(dc, D(2024, 2, 29), D(2024, 2, 29)) == 0
        with pytest.raises(ValueError):
            year_fraction(dc, D(2024, 3, 1), D(2024, 2, 29))


dates = st.dates(min_value=D(1990, 1, 1), max_value=D(2120, 12, 31))


@given(dates, dates, dates)
def test_additive_conventions(a: date, b: date, c: date) -> None:
    """ACT/360, ACT/365F, ACT/ACT ISDA and 30E/360 are additive over any split."""
    a, b, c = sorted((a, b, c))
    for dc in (A360, A365, ISDA, E):
        diff = CTX.subtract(
            CTX.add(year_fraction(dc, a, b), year_fraction(dc, b, c)), year_fraction(dc, a, c)
        )
        # Exact up to 34-significant-digit rounding of each term (magnitudes up to ~130 years).
        assert abs(diff) < Decimal("1e-29")


@given(dates, dates)
def test_monotone_nonnegative(a: date, b: date) -> None:
    a, b = sorted((a, b))
    for dc in DayCount:
        assert year_fraction(dc, a, b) >= 0
