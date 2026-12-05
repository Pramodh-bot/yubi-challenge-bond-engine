from __future__ import annotations

from datetime import date
from decimal import Decimal

from hypothesis import settings

from bondengine.calendar import BusinessDayConvention, India
from bondengine.daycount import DayCount
from bondengine.instruments import Bond, FloatingLeg
from bondengine.schedule import ScheduleSpec, StubType

settings.register_profile("default", deadline=None, max_examples=150)
settings.load_profile("default")

IN = India()


def make_bond(
    issue: date = date(2024, 1, 15),
    maturity: date = date(2034, 1, 15),
    rate: str | Decimal = "0.05",
    frequency: int = 2,
    day_count: DayCount = DayCount.THIRTY_360_US,
    *,
    bdc: BusinessDayConvention = BusinessDayConvention.FOLLOWING,
    eom: bool = True,
    stub: StubType = StubType.SHORT_FRONT,
    ex_coupon_days: int = 0,
    first_coupon_date: date | None = None,
    penultimate_coupon_date: date | None = None,
    floating: FloatingLeg | None = None,
    amortization: tuple[tuple[date, Decimal], ...] = (),
    calls: tuple[tuple[date, Decimal], ...] = (),
    redemption: str = "100",
    bond_id: str = "TEST",
) -> Bond:
    spec = ScheduleSpec(
        issue_date=issue,
        maturity_date=maturity,
        frequency=frequency,
        day_count=day_count,
        calendar=IN,
        bdc=bdc,
        eom=eom,
        stub=stub,
        first_coupon_date=first_coupon_date,
        penultimate_coupon_date=penultimate_coupon_date,
        ex_coupon_days=ex_coupon_days,
    )
    b = Bond(
        id=bond_id,
        spec=spec,
        coupon_rate=Decimal(rate) if floating is None else Decimal(0),
        floating=floating,
        amortization=amortization,
        calls=calls,
        redemption=Decimal(redemption),
    )
    b.validate()
    return b
