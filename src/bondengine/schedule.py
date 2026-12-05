"""Cash-flow schedule generation.

Conventions
-----------
* Dates are generated on an unadjusted roll cycle of ``12 / frequency`` months.
  - Front stubs (default, ``SHORT_FRONT``/``LONG_FRONT``): generated backward from maturity (or the
    penultimate coupon date if given). This is the market default for bonds.
  - Back stubs (``SHORT_BACK``/``LONG_BACK``): generated forward from issue (or first coupon date).
* End-of-month rule: if ``eom`` is set and the cycle anchor is a month end, every generated date is
  a month end (e.g. 2024-02-29 -> 2024-08-31 -> 2025-02-28).
* Accrual uses unadjusted dates by default (bond market standard); payment dates are adjusted by
  the business-day convention. ``adjust_accrual=True`` accrues on adjusted dates instead.
* Each period is measured in *coupon periods* (ICMA Rule 251 style): a regular period is exactly 1;
  a stub is the sum, over the notional regular periods it overlaps, of
  ``DCF(overlap) / DCF(notional period)`` under the bond's day count. Coupon amounts and discount
  exponents are both expressed in this unit, so stubs are priced consistently with regular periods.
* Record (ex-coupon) date = payment date minus ``ex_coupon_days`` calendar days, rolled Preceding.

Invariant: accrual periods tile ``[issue, maturity]`` with no gaps and no overlaps.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
from enum import Enum
from functools import lru_cache

from bondengine.calendar import (
    BusinessDayConvention,
    HolidayCalendar,
    add_months,
    adjust,
    is_month_end,
)
from bondengine.daycount import DayCount, year_fraction
from bondengine.errors import ScheduleError
from bondengine.numeric import CTX

VALID_FREQUENCIES = (1, 2, 4, 12)
_ONE = Decimal(1)


class StubType(str, Enum):
    SHORT_FRONT = "short_front"
    LONG_FRONT = "long_front"
    SHORT_BACK = "short_back"
    LONG_BACK = "long_back"


@dataclass(frozen=True)
class ScheduleSpec:
    """Everything that determines a schedule. Frozen and hashable: used as the cache key."""

    issue_date: date
    maturity_date: date
    frequency: int
    day_count: DayCount
    calendar: HolidayCalendar
    bdc: BusinessDayConvention = BusinessDayConvention.FOLLOWING
    eom: bool = True
    stub: StubType = StubType.SHORT_FRONT
    first_coupon_date: date | None = None
    penultimate_coupon_date: date | None = None
    ex_coupon_days: int = 0
    adjust_accrual: bool = False


@dataclass(frozen=True)
class Piece:
    """Overlap of an accrual period with one notional regular period."""

    start: date
    end: date
    ref_start: date
    ref_end: date


@dataclass(frozen=True)
class Period:
    """One accrual period of the schedule."""

    unadj_start: date
    unadj_end: date
    accrual_start: date
    accrual_end: date
    payment_date: date
    record_date: date
    year_fraction: Decimal
    period_fraction: Decimal
    pieces: tuple[Piece, ...]
    is_regular: bool

    def accrued_fraction(self, day_count: DayCount, settle: date) -> Decimal:
        """Coupon periods accrued from ``accrual_start`` to ``settle`` (clamped to the period)."""
        if settle <= self.accrual_start:
            return Decimal(0)
        if settle >= self.accrual_end:
            return self.period_fraction
        with localcontext(CTX):
            acc = Decimal(0)
            for p in self.pieces:
                if settle <= p.start:
                    break
                e = settle if settle < p.end else p.end
                acc += year_fraction(day_count, p.start, e) / year_fraction(
                    day_count, p.ref_start, p.ref_end
                )
            return acc


@dataclass(frozen=True)
class Schedule:
    spec: ScheduleSpec
    periods: tuple[Period, ...]

    def period_index(self, settle: date) -> int:
        """Index of the period with ``accrual_start <= settle < accrual_end``."""
        starts = [p.accrual_start for p in self.periods]
        i = bisect_right(starts, settle) - 1
        if i < 0 or settle >= self.periods[-1].accrual_end:
            raise ScheduleError(f"settlement {settle} outside schedule")
        return i


def _validate(spec: ScheduleSpec) -> None:
    if spec.frequency not in VALID_FREQUENCIES:
        raise ScheduleError(f"frequency must be one of {VALID_FREQUENCIES}, got {spec.frequency}")
    if spec.maturity_date <= spec.issue_date:
        raise ScheduleError(f"maturity {spec.maturity_date} must be after issue {spec.issue_date}")
    if spec.ex_coupon_days < 0:
        raise ScheduleError("ex_coupon_days must be >= 0")
    f, p = spec.first_coupon_date, spec.penultimate_coupon_date
    if f is not None and not (spec.issue_date < f <= spec.maturity_date):
        raise ScheduleError(f"first coupon date {f} must be in (issue, maturity]")
    if p is not None and not (spec.issue_date < p < spec.maturity_date):
        raise ScheduleError(f"penultimate coupon date {p} must be in (issue, maturity)")
    if f is not None and p is not None and not f <= p:
        raise ScheduleError(f"first coupon date {f} must not be after penultimate {p}")


def _roll_for(anchor: date, eom: bool) -> tuple[int, bool]:
    return anchor.day, eom and is_month_end(anchor)


def _unadjusted_dates(spec: ScheduleSpec) -> tuple[list[date], int, bool, bool]:
    """Unadjusted boundary dates, plus (roll_day, eom_flag, backward)."""
    m = 12 // spec.frequency
    backward = spec.stub in (StubType.SHORT_FRONT, StubType.LONG_FRONT)
    first, penult = spec.first_coupon_date, spec.penultimate_coupon_date
    if backward:
        end_anchor = penult or spec.maturity_date
        lower = first or spec.issue_date
        roll, eomf = _roll_for(end_anchor, spec.eom)
        regular = [end_anchor]
        k = 1
        while True:
            d = add_months(end_anchor, -k * m, roll, eomf)
            if d <= lower:
                break
            regular.append(d)
            k += 1
        regular.reverse()
        if (
            spec.stub is StubType.LONG_FRONT
            and first is None
            and len(regular) > 1
            and add_months(regular[0], -m, roll, eomf) != lower
        ):
            regular.pop(0)  # merge the short front stub into the next period
        dates = [spec.issue_date] + ([first] if first else []) + regular
        if penult:
            dates.append(spec.maturity_date)
    else:
        start_anchor = first or spec.issue_date
        upper = penult or spec.maturity_date
        roll, eomf = _roll_for(start_anchor, spec.eom)
        regular = [start_anchor]
        k = 1
        while True:
            d = add_months(start_anchor, k * m, roll, eomf)
            if d >= upper:
                break
            regular.append(d)
            k += 1
        if (
            spec.stub is StubType.LONG_BACK
            and penult is None
            and len(regular) > 1
            and add_months(regular[-1], m, roll, eomf) != upper
        ):
            regular.pop()  # merge the short back stub into the previous period
        dates = ([spec.issue_date] if first else []) + regular + ([penult] if penult else [])
        dates.append(spec.maturity_date)
    # Remove duplicates that can arise when an explicit date coincides with a generated one.
    out: list[date] = []
    for d in dates:
        if not out or d != out[-1]:
            out.append(d)
    for a, b in zip(out, out[1:]):
        if not a < b:
            raise ScheduleError(f"non-increasing schedule dates {a} -> {b}")
    return out, roll, eomf, backward


def _on_cycle(d: date, roll: int, eomf: bool) -> bool:
    return d == add_months(d, 0, roll, eomf)


def _pieces(
    a: date, b: date, anchor_end: bool, roll: int, eomf: bool, m: int
) -> tuple[Piece, ...]:
    """Split [a, b] into overlaps with notional regular periods anchored at b (or a)."""
    anchor = b if anchor_end else a
    if not _on_cycle(anchor, roll, eomf):
        roll, eomf = anchor.day, False
    pieces: list[Piece] = []
    if anchor_end:
        ref_e = b
        j = 1
        while True:
            ref_s = add_months(b, -j * m, roll, eomf)
            pieces.append(Piece(max(a, ref_s), ref_e, ref_s, ref_e))
            if ref_s <= a:
                break
            ref_e = ref_s
            j += 1
        pieces.reverse()
    else:
        ref_s = a
        j = 1
        while True:
            ref_e = add_months(a, j * m, roll, eomf)
            pieces.append(Piece(ref_s, min(b, ref_e), ref_s, ref_e))
            if ref_e >= b:
                break
            ref_s = ref_e
            j += 1
    return tuple(pieces)


@lru_cache(maxsize=65536)
def generate_schedule(spec: ScheduleSpec) -> Schedule:
    """Build the schedule for ``spec``. Cached: identical specs share one immutable Schedule."""
    _validate(spec)
    dates, roll, eomf, backward = _unadjusted_dates(spec)
    m = 12 // spec.frequency
    cal, dc = spec.calendar, spec.day_count
    n = len(dates) - 1
    periods: list[Period] = []
    with localcontext(CTX):
        for i, (a, b) in enumerate(zip(dates, dates[1:])):
            pay = adjust(b, spec.bdc, cal)
            if spec.adjust_accrual:
                acc_a = a if i == 0 else adjust(a, spec.bdc, cal)
                acc_b = pay
            else:
                acc_a, acc_b = a, b
            if acc_b <= acc_a or pay <= a:
                raise ScheduleError(
                    f"period {a} -> {b} collapses after {spec.bdc.value} adjustment "
                    f"(payment {pay}); stub too short for this calendar"
                )
            # Which end of the period sits on the regular cycle?
            if i == 0 and spec.first_coupon_date is not None and n > 1:
                anchor_end = True
            elif i == n - 1 and spec.penultimate_coupon_date is not None and n > 1:
                anchor_end = False
            else:
                anchor_end = backward
            # Fast check for the common case: a full regular period on the roll cycle.
            if (
                acc_a == a
                and acc_b == b
                and _on_cycle(b, roll, eomf)
                and add_months(b, -m, roll, eomf) == a
            ):
                pcs = (Piece(a, b, a, b),)
                regular = True
                pf = _ONE
            else:
                pcs = _pieces(acc_a, acc_b, anchor_end, roll, eomf, m)
                regular = (
                    len(pcs) == 1
                    and pcs[0].start == pcs[0].ref_start
                    and pcs[0].end == pcs[0].ref_end
                )
                pf = _ONE if regular else sum(
                    (year_fraction(dc, p.start, p.end) / year_fraction(dc, p.ref_start, p.ref_end)
                     for p in pcs),
                    Decimal(0),
                )
            if spec.ex_coupon_days:
                rec = adjust(
                    pay - timedelta(days=spec.ex_coupon_days),
                    BusinessDayConvention.PRECEDING,
                    cal,
                )
            else:
                rec = pay
            periods.append(
                Period(
                    unadj_start=a,
                    unadj_end=b,
                    accrual_start=acc_a,
                    accrual_end=acc_b,
                    payment_date=pay,
                    record_date=rec,
                    year_fraction=year_fraction(dc, acc_a, acc_b),
                    period_fraction=pf,
                    pieces=pcs,
                    is_regular=regular,
                )
            )
    return Schedule(spec=spec, periods=tuple(periods))
