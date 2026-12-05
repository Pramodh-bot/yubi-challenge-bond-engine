"""Validated input models (pydantic) and loaders for CSV/JSON market data.

Every loader raises :class:`~bondengine.errors.InputValidationError` with the file, row and field
that failed. Decimal fields reject NaN/Infinity; nothing downstream ever sees a non-finite number.

CSV conventions
---------------
* bonds: one row per term sheet; ``amortization`` and ``calls`` are ``date:amount`` pairs separated
  by ``;`` (e.g. ``2026-01-15:20;2028-01-15:20``). Empty cells mean "not set".
* curve: columns ``tenor_years,zero_rate``.
* order book: columns ``price,quantity``.
JSON files hold a list of objects with the same field names (lists for amortization/calls).
"""

from __future__ import annotations

import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from bondengine.calendar import BusinessDayConvention, get_calendar
from bondengine.curve import Compounding, ZeroCurve
from bondengine.daycount import DayCount
from bondengine.errors import InputValidationError
from bondengine.instruments import Bond, FloatingLeg
from bondengine.schedule import ScheduleSpec, StubType


def _finite(v: Decimal | None) -> Decimal | None:
    if v is not None and not v.is_finite():
        raise ValueError("must be a finite number")
    return v


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class DatedAmount(_Strict):
    date: date
    amount: Decimal = Field(gt=0)

    chk_finite = field_validator("amount")(_finite)


class BondInput(_Strict):
    """One term sheet plus (optionally) a market quote to price it from."""

    id: str = Field(min_length=1, max_length=64)
    issue_date: date
    maturity_date: date
    frequency: int
    day_count: DayCount
    coupon_rate: Decimal = Field(default=Decimal(0), ge=0, le=1)
    bdc: BusinessDayConvention = BusinessDayConvention.FOLLOWING
    calendar: Literal["INDIA", "WEEKENDS"] = "INDIA"
    eom: bool = True
    stub: StubType = StubType.SHORT_FRONT
    first_coupon_date: date | None = None
    penultimate_coupon_date: date | None = None
    ex_coupon_days: int = Field(default=0, ge=0, le=60)
    settlement_lag: int = Field(default=1, ge=0, le=10)
    adjust_accrual: bool = False
    redemption: Decimal = Field(default=Decimal(100), gt=0, le=1000)
    floating_index_forward: Decimal | None = Field(default=None, ge=-1, le=1)
    floating_spread: Decimal | None = Field(default=None, ge=-1, le=1)
    current_fixing: Decimal | None = Field(default=None, ge=-1, le=1)
    amortization: tuple[DatedAmount, ...] = ()
    calls: tuple[DatedAmount, ...] = ()
    # Quote (optional): exactly one of yield / clean_price / dirty_price.
    trade_date: date | None = None
    quote_yield: Decimal | None = Field(default=None, ge=-0.5, le=5)
    quote_clean: Decimal | None = Field(default=None, gt=0, le=10000)

    chk_finite = field_validator(
        "coupon_rate",
        "redemption",
        "floating_index_forward",
        "floating_spread",
        "current_fixing",
        "quote_yield",
        "quote_clean",
    )(_finite)

    @field_validator("frequency")
    @classmethod
    def chk_frequency(cls, v: int) -> int:
        if v not in (1, 2, 4, 12):
            raise ValueError("frequency must be 1, 2, 4 or 12 payments per year")
        return v

    @model_validator(mode="after")
    def chk_cross_fields(self) -> BondInput:
        if self.maturity_date <= self.issue_date:
            raise ValueError("maturity_date must be after issue_date")
        is_float = self.floating_index_forward is not None or self.floating_spread is not None
        if is_float and (self.floating_index_forward is None or self.floating_spread is None):
            raise ValueError("floating bonds need both floating_index_forward and floating_spread")
        if is_float and self.coupon_rate != 0:
            raise ValueError("floating bonds must not set coupon_rate")
        if self.current_fixing is not None and not is_float:
            raise ValueError("current_fixing only applies to floating bonds")
        if self.quote_yield is not None and self.quote_clean is not None:
            raise ValueError("give at most one of quote_yield / quote_clean")
        if (self.quote_yield is not None or self.quote_clean is not None) and self.trade_date is None:
            raise ValueError("a quote needs a trade_date")
        return self

    def to_bond(self, holiday_file: str | Path | None = None) -> Bond:
        cal = get_calendar(self.calendar, holiday_file if self.calendar == "INDIA" else None)
        spec = ScheduleSpec(
            issue_date=self.issue_date,
            maturity_date=self.maturity_date,
            frequency=self.frequency,
            day_count=self.day_count,
            calendar=cal,
            bdc=self.bdc,
            eom=self.eom,
            stub=self.stub,
            first_coupon_date=self.first_coupon_date,
            penultimate_coupon_date=self.penultimate_coupon_date,
            ex_coupon_days=self.ex_coupon_days,
            adjust_accrual=self.adjust_accrual,
        )
        floating = None
        if self.floating_index_forward is not None and self.floating_spread is not None:
            floating = FloatingLeg(self.floating_index_forward, self.floating_spread, self.current_fixing)
        bond = Bond(
            id=self.id,
            spec=spec,
            coupon_rate=self.coupon_rate,
            redemption=self.redemption,
            floating=floating,
            amortization=tuple((a.date, a.amount) for a in self.amortization),
            calls=tuple((c.date, c.amount) for c in self.calls),
            settlement_lag=self.settlement_lag,
        )
        bond.validate()
        return bond


class CurvePoint(_Strict):
    tenor_years: Decimal = Field(gt=0, le=200)
    zero_rate: Decimal = Field(ge=-0.5, le=5)

    chk_finite = field_validator("tenor_years", "zero_rate")(_finite)


class Bid(_Strict):
    price: Decimal = Field(gt=0, le=10000)
    quantity: Decimal = Field(gt=0)

    chk_finite = field_validator("price", "quantity")(_finite)


# ---------------------------------------------------------------------- loaders


def _fmt_errors(where: str, exc: ValidationError) -> str:
    parts = []
    for e in exc.errors():
        loc = ".".join(str(x) for x in e["loc"]) or "<row>"
        parts.append(f"{loc}: {e['msg']}")
    return f"{where}: " + "; ".join(parts)


def _parse_pairs(cell: str) -> list[dict[str, str]]:
    out = []
    for item in cell.split(";"):
        item = item.strip()
        if not item:
            continue
        if ":" not in item:
            raise ValueError(f"expected date:amount, got {item!r}")
        d, a = item.split(":", 1)
        out.append({"date": d.strip(), "amount": a.strip()})
    return out


def _clean_csv_row(row: dict[str | None, Any]) -> dict[str, Any]:
    if None in row:
        raise ValueError("row has more cells than the header")
    out: dict[str, Any] = {}
    for k, v in row.items():
        assert k is not None
        if v is None or (isinstance(v, str) and v.strip() == ""):
            continue
        if k in ("amortization", "calls"):
            out[k] = _parse_pairs(v)
        elif k in ("eom", "adjust_accrual"):
            s = v.strip().lower()
            if s not in ("true", "false", "1", "0", "yes", "no"):
                raise ValueError(f"{k}: expected true/false, got {v!r}")
            out[k] = s in ("true", "1", "yes")
        else:
            out[k] = v
    return out


def read_rows(path: str | Path) -> list[dict[str, Any]]:
    """Raw rows from a .csv or .json file (validation happens in the caller)."""
    p = Path(path)
    if p.suffix.lower() not in (".csv", ".json"):
        raise InputValidationError(f"{p}: unsupported file type (use .csv or .json)")
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputValidationError(f"cannot read {p}: {exc}") from exc
    if p.suffix.lower() == ".json":
        try:
            data = json.loads(text, parse_float=Decimal)
        except json.JSONDecodeError as exc:
            raise InputValidationError(f"{p}: invalid JSON: {exc}") from exc
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise InputValidationError(f"{p}: expected a JSON list of objects")
        return data
    if p.suffix.lower() == ".csv":
        reader = csv.DictReader(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
        rows = []
        for i, row in enumerate(reader, start=2):
            try:
                rows.append(_clean_csv_row(row))
            except ValueError as exc:
                raise InputValidationError(f"{p}:{i}: {exc}") from exc
        return rows
    raise InputValidationError(f"{p}: unsupported file type (use .csv or .json)")


def parse_bond(row: dict[str, Any], where: str = "bond") -> BondInput:
    try:
        return BondInput.model_validate(row)
    except ValidationError as exc:
        raise InputValidationError(_fmt_errors(where, exc)) from None


def load_bonds(path: str | Path) -> list[BondInput]:
    rows = read_rows(path)
    out = [parse_bond(r, f"{path}: row {i}") for i, r in enumerate(rows, start=1)]
    ids = [b.id for b in out]
    if len(set(ids)) != len(ids):
        dup = sorted({i for i in ids if ids.count(i) > 1})[:5]
        raise InputValidationError(f"{path}: duplicate bond ids {dup}")
    return out


def load_curve(path: str | Path, compounding: Compounding = Compounding.CONTINUOUS) -> ZeroCurve:
    pts = []
    for i, r in enumerate(read_rows(path), start=1):
        try:
            cp = CurvePoint.model_validate(r)
        except ValidationError as exc:
            raise InputValidationError(_fmt_errors(f"{path}: row {i}", exc)) from None
        pts.append((cp.tenor_years, cp.zero_rate))
    return ZeroCurve.from_zero_rates(pts, compounding)


def load_bids(path: str | Path) -> list[tuple[Decimal, Decimal]]:
    out = []
    for i, r in enumerate(read_rows(path), start=1):
        try:
            b = Bid.model_validate(r)
        except ValidationError as exc:
            raise InputValidationError(_fmt_errors(f"{path}: row {i}", exc)) from None
        out.append((b.price, b.quantity))
    return out
