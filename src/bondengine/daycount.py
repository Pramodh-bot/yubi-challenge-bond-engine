"""Day-count conventions.

Each convention maps a pair of dates (d1 <= d2) to a year fraction as an exact Decimal.

References
----------
* ISDA 2006 Definitions, Section 4.16:
  (b) Actual/Actual (ISDA), (d) Actual/365 (Fixed), (e) Actual/360,
  (g) 30E/360 (Eurobond Basis).
* "30/360 US" follows the SIFMA/SIA Standard Securities Calculation Methods rule set
  (Bond Basis with the February end-of-month adjustments):
    1. if d1 and d2 are both the last day of February, D2 = 30
    2. if d1 is the last day of February, D1 = 30
    3. if D2 = 31 and D1 >= 30 (after step 2), D2 = 30
    4. if D1 = 31, D1 = 30
"""

from __future__ import annotations

import calendar as _pycal
from datetime import date
from decimal import Decimal
from enum import Enum

from bondengine.numeric import CTX


class DayCount(str, Enum):
    """Supported day-count conventions (value is the CLI/JSON spelling)."""

    THIRTY_360_US = "30/360 US"
    THIRTY_E_360 = "30E/360"
    ACT_360 = "ACT/360"
    ACT_365F = "ACT/365F"
    ACT_ACT_ISDA = "ACT/ACT ISDA"


_ZERO = Decimal(0)
_D360 = Decimal(360)
_D365 = Decimal(365)
_D366 = Decimal(366)


def _is_last_day_of_feb(d: date) -> bool:
    return d.month == 2 and d.day == (29 if _pycal.isleap(d.year) else 28)


def day_count_days(convention: DayCount, start: date, end: date) -> int:
    """Day numerator used by the convention (calendar days for ACT/*, 30/360 days otherwise)."""
    if convention in (DayCount.ACT_360, DayCount.ACT_365F, DayCount.ACT_ACT_ISDA):
        return (end - start).days
    y1, m1, dd1 = start.year, start.month, start.day
    y2, m2, dd2 = end.year, end.month, end.day
    if convention is DayCount.THIRTY_360_US:
        if _is_last_day_of_feb(start) and _is_last_day_of_feb(end):
            dd2 = 30
        if _is_last_day_of_feb(start):
            dd1 = 30
        if dd2 == 31 and dd1 >= 30:
            dd2 = 30
        if dd1 == 31:
            dd1 = 30
    else:  # 30E/360
        if dd1 == 31:
            dd1 = 30
        if dd2 == 31:
            dd2 = 30
    return 360 * (y2 - y1) + 30 * (m2 - m1) + (dd2 - dd1)


def year_fraction(convention: DayCount, start: date, end: date) -> Decimal:
    """Year fraction between ``start`` and ``end`` (exact Decimal, 34 significant digits).

    Raises ValueError if ``end < start``. ``start == end`` gives exactly 0.
    """
    if end < start:
        raise ValueError(f"year_fraction: end {end} is before start {start}")
    if start == end:
        return _ZERO
    if convention is DayCount.ACT_360:
        return CTX.divide(Decimal((end - start).days), _D360)
    if convention is DayCount.ACT_365F:
        return CTX.divide(Decimal((end - start).days), _D365)
    if convention is DayCount.ACT_ACT_ISDA:
        return _act_act_isda(start, end)
    return CTX.divide(Decimal(day_count_days(convention, start, end)), _D360)


def _act_act_isda(start: date, end: date) -> Decimal:
    """ISDA 4.16(b): days falling in leap years / 366 + days in non-leap years / 365."""
    total = _ZERO
    cur = start
    while cur < end:
        year_end = date(cur.year + 1, 1, 1)
        seg_end = end if end < year_end else year_end
        denom = _D366 if _pycal.isleap(cur.year) else _D365
        total = CTX.add(total, CTX.divide(Decimal((seg_end - cur).days), denom))
        cur = seg_end
    return total


def year_fraction_float(convention: DayCount, start: date, end: date) -> float:
    """Float convenience wrapper (fast path only)."""
    return float(year_fraction(convention, start, end))
