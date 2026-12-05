"""Instrument definitions and their projected cash flows from a settlement date.

One ``Bond`` type covers every supported instrument; features compose:

* fixed-rate bullet:  ``coupon_rate`` set, no amortization, no calls
* zero-coupon:        ``coupon_rate = 0`` (the schedule still defines the compounding grid)
* floating-rate:      ``floating`` set: coupon = max(0, forward + spread) x year fraction, with a
                      flat forward for the reference rate; the current period may carry a known
                      fixing
* amortizing:         ``amortization`` lists principal repaid (per 100 original face) on coupon dates;
                      coupons accrue on the outstanding notional at the start of each period
* callable:           ``calls`` lists (call date, call price per 100 outstanding); used by
                      yield-to-call / yield-to-worst
* odd stubs:          via the schedule (``StubType``, explicit first/penultimate coupon dates)

All amounts are per 100 of original face value.

Time measure
------------
A cash flow's time ``T`` is expressed in coupon periods from settlement (see ``schedule.py``):
``T_k = w + sum(n_j)`` where ``w`` is the unaccrued part of the current period and ``n_j`` the
period fractions of later periods. Yield discounting is ``(1 + y/f) ** -T``; ``T / f`` is the time
in years used for duration.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from enum import Enum

from bondengine.errors import InputValidationError, SettlementError
from bondengine.numeric import CTX, HUNDRED, ZERO
from bondengine.schedule import Schedule, ScheduleSpec, generate_schedule


class FlowKind(str, Enum):
    COUPON = "coupon"
    PRINCIPAL = "principal"
    CALL = "call"


@dataclass(frozen=True)
class FloatingLeg:
    """Simple floating coupon: max(0, reference forward + spread) x period year fraction.

    ``index_forward`` is a flat forward for the reference rate (e.g. MIBOR / T-bill / SOFR);
    ``current_fixing``, if given, replaces the forward for the period containing settlement.
    """

    index_forward: Decimal
    spread: Decimal
    current_fixing: Decimal | None = None


@dataclass(frozen=True)
class Flow:
    payment_date: date
    periods: Decimal  # time from settlement in coupon periods (T)
    amount: Decimal   # per 100 original face
    kind: FlowKind
    step: Decimal     # T minus the previous flow's T (first flow: its own T); lets the pricer
                      # build discount factors by multiplication instead of one power per flow


@dataclass(frozen=True)
class CashflowStream:
    """Cash flows a buyer receives for settlement on ``settle``, plus the accrued interest."""

    settle: date
    frequency: int
    flows: tuple[Flow, ...]
    accrued: Decimal
    ex_coupon: bool


@dataclass(frozen=True)
class Bond:
    id: str
    spec: ScheduleSpec
    coupon_rate: Decimal = ZERO
    redemption: Decimal = HUNDRED
    floating: FloatingLeg | None = None
    amortization: tuple[tuple[date, Decimal], ...] = ()
    calls: tuple[tuple[date, Decimal], ...] = field(default_factory=tuple)
    settlement_lag: int = 0

    # ------------------------------------------------------------------ helpers
    @property
    def schedule(self) -> Schedule:
        return generate_schedule(self.spec)

    @property
    def frequency(self) -> int:
        return self.spec.frequency

    def validate(self) -> None:
        """Cross-field checks that need the generated schedule."""
        if self.coupon_rate < 0:
            raise InputValidationError(f"{self.id}: coupon_rate must be >= 0")
        if self.redemption <= 0:
            raise InputValidationError(f"{self.id}: redemption must be > 0")
        if self.floating is not None and self.coupon_rate != 0:
            raise InputValidationError(f"{self.id}: floating bond must not set coupon_rate")
        ends = {p.unadj_end for p in self.schedule.periods}
        total = ZERO
        prev: date | None = None
        for d, amt in self.amortization:
            if d not in ends or d >= self.spec.maturity_date:
                raise InputValidationError(
                    f"{self.id}: amortization date {d} must be a coupon date before maturity"
                )
            if prev is not None and d <= prev:
                raise InputValidationError(f"{self.id}: amortization dates must increase")
            if amt <= 0:
                raise InputValidationError(f"{self.id}: amortization amounts must be > 0")
            total += amt
            prev = d
        if total >= HUNDRED:
            raise InputValidationError(
                f"{self.id}: amortization totals {total}; must leave principal for maturity"
            )
        prev = None
        for d, px in self.calls:
            if d not in ends or d >= self.spec.maturity_date:
                raise InputValidationError(
                    f"{self.id}: call date {d} must be a coupon date before maturity"
                )
            if prev is not None and d <= prev:
                raise InputValidationError(f"{self.id}: call dates must increase")
            if px <= 0:
                raise InputValidationError(f"{self.id}: call price must be > 0")
            prev = d

    def _amort_map(self) -> dict[date, Decimal]:
        return dict(self.amortization)

    def _coupon(self, k: int, notional: Decimal) -> Decimal:
        """Coupon paid at the end of period ``k`` on ``notional`` (notional is already per 100)."""
        p = self.schedule.periods[k]
        if self.floating is None:
            return notional * self.coupon_rate / self.frequency * p.period_fraction
        rate = self.floating.index_forward + self.floating.spread
        return notional * max(ZERO, rate) * p.year_fraction

    def _coupon_for_current(self, k: int, notional: Decimal) -> Decimal:
        if self.floating is not None and self.floating.current_fixing is not None:
            p = self.schedule.periods[k]
            rate = self.floating.current_fixing + self.floating.spread
            return notional * max(ZERO, rate) * p.year_fraction
        return self._coupon(k, notional)

    # ------------------------------------------------------------------ cash flows
    def cashflows(self, settle: date, call_date: date | None = None) -> CashflowStream:
        """Cash flows received by a buyer settling on ``settle``.

        With ``call_date`` the stream is truncated there and the outstanding principal is redeemed
        at the call price (yield-to-call). Raises ``SettlementError`` if ``settle`` is before issue,
        on/after maturity, or inside the final ex-coupon window (the bond no longer trades).
        """
        sch = self.schedule
        periods = sch.periods
        if settle < self.spec.issue_date:
            raise SettlementError(f"{self.id}: settlement {settle} before issue {self.spec.issue_date}")
        if settle >= periods[-1].accrual_end:
            raise SettlementError(
                f"{self.id}: settlement {settle} on/after maturity {periods[-1].accrual_end}"
            )
        k0 = sch.period_index(settle)
        call_price: Decimal | None = None
        last = len(periods) - 1
        if call_date is not None:
            calls = dict(self.calls)
            if call_date not in calls:
                raise InputValidationError(f"{self.id}: {call_date} is not a call date")
            if call_date <= settle:
                raise SettlementError(f"{self.id}: call date {call_date} is not after settlement")
            call_price = calls[call_date]
            last = next(i for i, p in enumerate(periods) if p.unadj_end == call_date)

        amort = self._amort_map()
        dc = self.spec.day_count
        with localcontext(CTX):
            # Outstanding notional at the start of period k0.
            outstanding = HUNDRED - sum(
                (a for d, a in self.amortization if d <= periods[k0].unadj_start), ZERO
            )
            cur = periods[k0]
            af = cur.accrued_fraction(dc, settle)
            ex = self.spec.ex_coupon_days > 0 and settle > cur.record_date
            if ex and k0 == len(periods) - 1:
                raise SettlementError(
                    f"{self.id}: settlement {settle} is after the final record date {cur.record_date}"
                )
            c0 = self._coupon_for_current(k0, outstanding)
            if cur.period_fraction > 0:
                accrued = c0 * af / cur.period_fraction
                if ex:
                    accrued = accrued - c0
            else:
                accrued = ZERO

            flows: list[Flow] = []
            w = cur.period_fraction - af
            t = w
            pending = w
            notional = outstanding
            for k in range(k0, last + 1):
                p = periods[k]
                if k > k0:
                    t = t + p.period_fraction
                    pending = pending + p.period_fraction
                coupon = c0 if k == k0 else self._coupon(k, notional)
                principal = ZERO
                kind = FlowKind.PRINCIPAL
                if k == last:
                    if call_price is not None:
                        principal = notional * call_price / HUNDRED
                        kind = FlowKind.CALL
                    else:
                        principal = notional * self.redemption / HUNDRED
                else:
                    principal = amort.get(p.unadj_end, ZERO)
                if k == k0 and ex:
                    # Paid to the holder of record, not to this buyer.
                    notional -= principal
                    continue
                if coupon > 0:
                    flows.append(Flow(p.payment_date, t, coupon, FlowKind.COUPON, pending))
                    pending = ZERO
                if principal > 0:
                    flows.append(Flow(p.payment_date, t, principal, kind, pending))
                    pending = ZERO
                notional -= principal if kind is not FlowKind.CALL else notional
            return CashflowStream(
                settle=settle,
                frequency=self.frequency,
                flows=tuple(flows),
                accrued=accrued,
                ex_coupon=ex,
            )
