from datetime import date

import pytest

from bondengine.calendar import (
    BusinessDayConvention as BDC,
    India,
    WeekendsOnly,
    add_business_days,
    add_months,
    adjust,
    get_calendar,
)
from bondengine.errors import InputValidationError

IN = India()


def test_india_fixed_holidays_and_weekends() -> None:
    assert not IN.is_business_day(date(2024, 1, 26))  # Republic Day (Fri)
    assert not IN.is_business_day(date(2024, 8, 15))  # Independence Day (Thu)
    assert not IN.is_business_day(date(2024, 10, 2))  # Gandhi Jayanti (Wed)
    assert not IN.is_business_day(date(2024, 1, 27))  # Saturday
    assert IN.is_business_day(date(2024, 1, 25))


def test_bdc_rules() -> None:
    assert adjust(date(2024, 1, 26), BDC.FOLLOWING, IN) == date(2024, 1, 29)
    assert adjust(date(2024, 1, 26), BDC.PRECEDING, IN) == date(2024, 1, 25)
    # 31 Aug 2024 is a Saturday; Following would be in September, so Modified Following goes back.
    assert adjust(date(2024, 8, 31), BDC.MODIFIED_FOLLOWING, IN) == date(2024, 8, 30)
    assert adjust(date(2024, 8, 31), BDC.FOLLOWING, IN) == date(2024, 9, 2)
    assert adjust(date(2024, 8, 31), BDC.UNADJUSTED, IN) == date(2024, 8, 31)
    # Business days are never moved.
    assert adjust(date(2024, 1, 25), BDC.PRECEDING, IN) == date(2024, 1, 25)


def test_settlement_lag() -> None:
    assert add_business_days(date(2024, 1, 25), 0, IN) == date(2024, 1, 25)
    assert add_business_days(date(2024, 1, 25), 1, IN) == date(2024, 1, 29)
    assert add_business_days(date(2024, 1, 25), 2, IN) == date(2024, 1, 30)
    assert add_business_days(date(2024, 1, 27), 0, IN) == date(2024, 1, 29)  # trade on Saturday
    with pytest.raises(InputValidationError):
        add_business_days(date(2024, 1, 25), -1, IN)


def test_extra_holidays_from_csv(tmp_path) -> None:
    f = tmp_path / "h.csv"
    f.write_text("# comment\ndate,name\n2024-11-01,Diwali\n")
    cal = India.from_csv(f)
    assert not cal.is_business_day(date(2024, 11, 1))
    assert get_calendar("india", f) == cal
    bad = tmp_path / "bad.csv"
    bad.write_text("date\n2024-13-01\n")
    with pytest.raises(InputValidationError):
        India.from_csv(bad)
    with pytest.raises(InputValidationError):
        get_calendar("MARS")


def test_add_months_eom_and_clamp() -> None:
    assert add_months(date(2024, 2, 29), 6, 29, True) == date(2024, 8, 31)
    assert add_months(date(2024, 8, 31), -6, 31, False) == date(2024, 2, 29)
    assert add_months(date(2024, 8, 31), 6, 31, False) == date(2025, 2, 28)
    assert add_months(date(2025, 2, 28), 6, 31, False) == date(2025, 8, 31)


def test_weekends_only() -> None:
    w = WeekendsOnly()
    assert w.is_business_day(date(2024, 1, 26))
    assert not w.is_business_day(date(2024, 1, 28))
