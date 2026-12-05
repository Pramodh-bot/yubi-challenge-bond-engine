"""Input validation: bad inputs raise typed errors with the failing field; never a NaN."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from bondengine.errors import CurveError, InputValidationError
from bondengine.models import load_bids, load_bonds, load_curve, parse_bond

GOOD = {
    "id": "B1", "issue_date": "2024-01-15", "maturity_date": "2034-01-15", "frequency": 2,
    "day_count": "30/360 US", "coupon_rate": "0.07", "trade_date": "2026-12-04", "quote_clean": "99.5",
}


def test_good_row_round_trips() -> None:
    b = parse_bond(GOOD)
    assert b.coupon_rate == Decimal("0.07") and b.frequency == 2
    assert b.to_bond().schedule.periods[0].unadj_end.isoformat() == "2024-07-15"


@pytest.mark.parametrize(
    "patch, field",
    [
        ({"coupon_rate": "NaN"}, "coupon_rate"),
        ({"coupon_rate": "inf"}, "coupon_rate"),
        ({"coupon_rate": "-0.01"}, "coupon_rate"),
        ({"frequency": 3}, "frequency"),
        ({"day_count": "ACT/999"}, "day_count"),
        ({"maturity_date": "2020-01-01"}, "maturity_date"),
        ({"issue_date": "2024-02-30"}, "issue_date"),
        ({"quote_yield": "0.05"}, "at most one"),
        ({"trade_date": None}, "trade_date"),
        ({"floating_spread": "0.01"}, "floating"),
        ({"current_fixing": "0.05"}, "current_fixing"),
        ({"unknown_field": 1}, "unknown_field"),
        ({"quote_clean": "-5"}, "quote_clean"),
        ({"id": ""}, "id"),
    ],
)
def test_bad_rows_name_the_problem(patch, field) -> None:
    row = {**GOOD, **patch}
    if row.get("trade_date") is None:
        row.pop("trade_date")
    with pytest.raises(InputValidationError, match=field):
        parse_bond(row)


def test_cross_checks_need_schedule() -> None:
    with pytest.raises(InputValidationError, match="amortization"):
        parse_bond({**GOOD, "amortization": [{"date": "2025-02-01", "amount": "10"}]}).to_bond()
    with pytest.raises(InputValidationError, match="call date"):
        parse_bond({**GOOD, "calls": [{"date": "2040-01-15", "amount": "100"}]}).to_bond()


def test_csv_and_json_loaders(tmp_path) -> None:
    csv_path = tmp_path / "b.csv"
    csv_path.write_text(
        "id,issue_date,maturity_date,frequency,day_count,coupon_rate,amortization,eom\n"
        "A,2024-01-15,2034-01-15,2,ACT/365F,0.07,2026-01-15:20;2028-01-15:20,true\n"
    )
    [a] = load_bonds(csv_path)
    assert a.amortization[1].amount == Decimal(20) and a.eom
    js = tmp_path / "b.json"
    js.write_text(json.dumps([GOOD, {**GOOD, "id": "B2"}]))
    assert [b.id for b in load_bonds(js)] == ["B1", "B2"]
    js.write_text(json.dumps([GOOD, GOOD]))
    with pytest.raises(InputValidationError, match="duplicate"):
        load_bonds(js)
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(InputValidationError, match="invalid JSON"):
        load_bonds(bad)
    with pytest.raises(InputValidationError, match="row 2"):
        js.write_text(json.dumps([GOOD, {**GOOD, "id": "X", "frequency": 5}]))
        load_bonds(js)
    with pytest.raises(InputValidationError, match="unsupported"):
        load_bonds(tmp_path / "x.txt")
    with pytest.raises(InputValidationError, match="cannot read"):
        load_bonds(tmp_path / "missing.csv")


def test_curve_and_book_loaders(tmp_path) -> None:
    c = tmp_path / "c.csv"
    c.write_text("tenor_years,zero_rate\n1,0.06\n5,0.07\n")
    assert len(load_curve(c).times) == 2
    c.write_text("tenor_years,zero_rate\n5,0.06\n1,0.07\n")
    with pytest.raises(CurveError):
        load_curve(c)
    c.write_text("tenor_years,zero_rate\n1,abc\n")
    with pytest.raises(InputValidationError, match="zero_rate"):
        load_curve(c)
    ob = tmp_path / "ob.csv"
    ob.write_text("price,quantity\n99.5,10\n100,5\n")
    assert load_bids(ob) == [(Decimal("99.5"), Decimal(10)), (Decimal(100), Decimal(5))]
    ob.write_text("price,quantity\n99.5,0\n")
    with pytest.raises(InputValidationError, match="quantity"):
        load_bids(ob)
