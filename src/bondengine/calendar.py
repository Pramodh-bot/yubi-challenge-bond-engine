"""Holiday calendars, business-day conventions and date rolling.

Business-day conventions follow ISDA 2006 Section 4.12:
* Following: next business day.
* Modified Following: next business day unless that falls in the next calendar month, in which
  case the preceding business day.
* Preceding: previous business day.
* Unadjusted: no adjustment.

Calendars are pluggable through the :class:`HolidayCalendar` protocol. ``India`` combines weekends,
rule-generated fixed-date national holidays, and any extra (moving) holidays loaded from a CSV
file. Moving festival holidays (Diwali, Holi, Eid...) are not rule-generated: they must be supplied
as data from the official exchange/RBI circular for the year.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum
from pathlib import Path
from typing import Protocol, runtime_checkable

from bondengine.errors import InputValidationError


class BusinessDayConvention(str, Enum):
    FOLLOWING = "Following"
    MODIFIED_FOLLOWING = "ModifiedFollowing"
    PRECEDING = "Preceding"
    UNADJUSTED = "Unadjusted"


@runtime_checkable
class HolidayCalendar(Protocol):
    """Anything that can say whether a date is a business day."""

    name: str

    def is_business_day(self, d: date) -> bool: ...


@dataclass(frozen=True)
class WeekendsOnly:
    """Saturday and Sunday are holidays; every weekday is a business day."""

    name: str = "WEEKENDS"

    def is_business_day(self, d: date) -> bool:
        return d.weekday() < 5


#: Fixed-date national/market holidays observed in India (month, day).
INDIA_FIXED_HOLIDAYS: tuple[tuple[int, int], ...] = (
    (1, 26),   # Republic Day
    (5, 1),    # Maharashtra Day (Mumbai markets)
    (8, 15),   # Independence Day
    (10, 2),   # Gandhi Jayanti
    (12, 25),  # Christmas
)


@dataclass(frozen=True)
class India:
    """India market calendar: weekends + fixed-date holidays + extra dated holidays.

    Fixed-date holidays falling on a weekend are not moved (Indian markets do not observe
    substitute holidays).
    """

    extra_holidays: frozenset[date] = field(default_factory=frozenset)
    name: str = "INDIA"

    def is_business_day(self, d: date) -> bool:
        if d.weekday() >= 5:
            return False
        if (d.month, d.day) in INDIA_FIXED_HOLIDAYS:
            return False
        return d not in self.extra_holidays

    @classmethod
    def from_csv(cls, path: str | Path) -> India:
        """Load extra holidays from a CSV with a ``date`` column (ISO yyyy-mm-dd).

        Lines starting with ``#`` are comments.
        """
        p = Path(path)
        try:
            with p.open(newline="", encoding="utf-8") as fh:
                rows = [ln for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
        except OSError as exc:
            raise InputValidationError(f"cannot read holiday file {p}: {exc}") from exc
        reader = csv.DictReader(rows)
        if reader.fieldnames is None or "date" not in reader.fieldnames:
            raise InputValidationError(f"holiday file {p} needs a 'date' column")
        out: set[date] = set()
        for i, row in enumerate(reader, start=2):
            try:
                out.add(date.fromisoformat(row["date"].strip()))
            except (ValueError, AttributeError) as exc:
                raise InputValidationError(f"{p}:{i}: bad date {row.get('date')!r}") from exc
        return cls(extra_holidays=frozenset(out))

    @classmethod
    def with_holidays(cls, holidays: Iterable[date]) -> India:
        return cls(extra_holidays=frozenset(holidays))


def get_calendar(name: str, holiday_file: str | Path | None = None) -> HolidayCalendar:
    """Resolve a calendar by name (``WEEKENDS`` or ``INDIA``)."""
    key = name.strip().upper()
    if key == "WEEKENDS":
        return WeekendsOnly()
    if key == "INDIA":
        return India.from_csv(holiday_file) if holiday_file else India()
    raise InputValidationError(f"unknown calendar {name!r}; expected WEEKENDS or INDIA")


def adjust(d: date, bdc: BusinessDayConvention, cal: HolidayCalendar) -> date:
    """Roll ``d`` to a business day according to ``bdc``."""
    if bdc is BusinessDayConvention.UNADJUSTED or cal.is_business_day(d):
        return d
    if bdc is BusinessDayConvention.FOLLOWING:
        return _step(d, 1, cal)
    if bdc is BusinessDayConvention.PRECEDING:
        return _step(d, -1, cal)
    # Modified Following
    f = _step(d, 1, cal)
    return f if f.month == d.month else _step(d, -1, cal)


def _step(d: date, direction: int, cal: HolidayCalendar) -> date:
    one = timedelta(days=direction)
    cur = d + one
    # 30 consecutive non-business days would mean a broken calendar.
    for _ in range(30):
        if cal.is_business_day(cur):
            return cur
        cur += one
    raise InputValidationError(f"calendar {cal.name}: no business day within 30 days of {d}")


def add_business_days(d: date, n: int, cal: HolidayCalendar) -> date:
    """T+n: move ``n`` business days forward from ``d`` (n >= 0). T+0 on a holiday rolls Following."""
    if n < 0:
        raise InputValidationError(f"settlement lag must be >= 0, got {n}")
    cur = d if cal.is_business_day(d) else _step(d, 1, cal)
    for _ in range(n):
        cur = _step(cur, 1, cal)
    return cur


_DAYS_IN_MONTH = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def days_in_month(year: int, month: int) -> int:
    """Days in ``month`` of ``year`` (Gregorian), without calendar.monthrange's weekday work."""
    if month == 2 and (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)):
        return 29
    return _DAYS_IN_MONTH[month - 1]


def is_month_end(d: date) -> bool:
    return d.day == days_in_month(d.year, d.month)


def add_months(d: date, months: int, roll_day: int, eom: bool) -> date:
    """Shift ``d`` by ``months``, landing on ``roll_day`` clamped to the month length.

    With ``eom`` True the result is always the last day of the target month (end-of-month rule).
    """
    total = d.year * 12 + (d.month - 1) + months
    y, m = divmod(total, 12)
    m += 1
    last = days_in_month(y, m)
    if eom:
        return date(y, m, last)
    return date(y, m, min(roll_day, last))
