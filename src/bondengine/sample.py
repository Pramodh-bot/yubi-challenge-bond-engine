"""Seeded synthetic market data: bond term sheets with quotes, a zero curve and an order book.

Everything is drawn from ``random.Random(seed)``, so the same seed always produces byte-identical
files. Term sheets mix every supported feature (day counts, frequencies, stubs, BDCs, ex-coupon,
FRNs, amortizers, callables) and a small fraction of deliberately bad rows to exercise validation.
"""

from __future__ import annotations

import csv
import json
import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from bondengine.calendar import BusinessDayConvention
from bondengine.daycount import DayCount
from bondengine.schedule import StubType

BOND_FIELDS = (
    "id", "issue_date", "maturity_date", "frequency", "day_count", "coupon_rate", "bdc",
    "calendar", "eom", "stub", "ex_coupon_days", "settlement_lag", "redemption",
    "floating_index_forward", "floating_spread", "current_fixing", "amortization", "calls",
    "trade_date", "quote_yield", "quote_clean",
)


def _d(x: float, places: int) -> str:
    return str(Decimal(repr(round(x, places))))


def _add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 29 Feb
        return d.replace(year=d.year + years, day=28)


def make_bond_row(rng: random.Random, i: int, trade: date) -> dict[str, Any]:
    tenor = rng.choice([1, 2, 3, 5, 7, 10, 15, 20, 30, 40])
    issue = trade - timedelta(days=rng.randint(0, 365 * min(tenor, 8)))
    maturity = _add_years(issue, tenor) + timedelta(days=rng.choice([0, 0, 0, 17, 45, 101]))
    if maturity <= trade + timedelta(days=10):
        maturity = trade + timedelta(days=400)
    freq = rng.choice([1, 2, 2, 2, 4, 12])
    kind = rng.choices(["fixed", "zero", "frn", "amort", "callable"], [55, 10, 12, 10, 13])[0]
    row: dict[str, Any] = {
        "id": f"BND{i:07d}",
        "issue_date": issue.isoformat(),
        "maturity_date": maturity.isoformat(),
        "frequency": freq,
        "day_count": rng.choice(list(DayCount)).value,
        "coupon_rate": _d(rng.uniform(0.04, 0.11), 4),
        "bdc": rng.choice(list(BusinessDayConvention)[:3]).value,
        "calendar": rng.choice(["INDIA", "INDIA", "WEEKENDS"]),
        "eom": rng.random() < 0.8,
        "stub": rng.choice(list(StubType)).value,
        "ex_coupon_days": rng.choice([0, 0, 0, 7, 15]),
        "settlement_lag": rng.choice([0, 1, 1, 2]),
        "redemption": "100",
        "trade_date": trade.isoformat(),
    }
    if kind == "zero":
        row["coupon_rate"] = "0"
    elif kind == "frn":
        row["coupon_rate"] = "0"
        row["floating_index_forward"] = _d(rng.uniform(0.05, 0.075), 4)
        row["floating_spread"] = _d(rng.uniform(0.002, 0.03), 4)
        if rng.random() < 0.5:
            row["current_fixing"] = _d(rng.uniform(0.05, 0.075), 4)
    # Amortization/calls must sit on coupon dates: use dates on the maturity's roll cycle.
    step = 12 // freq
    cycle = []
    k = 1
    while True:
        d = _months_back(maturity, k * step)
        if d <= trade + timedelta(days=30) or d <= issue:
            break
        cycle.append(d)
        k += 1
    cycle.reverse()
    if kind == "amort" and len(cycle) >= 3:
        picks = sorted(rng.sample(cycle, k=min(len(cycle) - 1, rng.randint(1, 4))))
        each = rng.choice([10, 15, 20])
        row["amortization"] = [{"date": d.isoformat(), "amount": str(each)} for d in picks]
        row["stub"] = StubType.SHORT_FRONT.value
    if kind == "callable" and len(cycle) >= 2:
        picks = sorted(rng.sample(cycle, k=min(len(cycle) - 1, rng.randint(1, 3))))
        row["calls"] = [
            {"date": d.isoformat(), "amount": _d(100 + rng.uniform(0, 3), 2)} for d in picks
        ]
        row["stub"] = StubType.SHORT_FRONT.value
    if kind in ("amort", "callable"):
        row["eom"] = True  # keeps the generated cycle identical to the schedule's roll
    y = rng.uniform(0.045, 0.12)
    if rng.random() < 0.5:
        # Rough clean price from a duration approximation (plain arithmetic, not the engine):
        # 100 + (coupon - yield) x remaining years (capped), plus noise.
        years_left = (maturity - trade).days / 365.0
        c = float(row["floating_index_forward"]) + float(row["floating_spread"]) if kind == "frn" else float(row["coupon_rate"])
        approx = 100 + (c - y) * 100 * min(years_left, 10) * 0.6 + rng.uniform(-0.5, 0.5)
        row["quote_clean"] = _d(max(approx, 20.0), 4)
    else:
        row["quote_yield"] = _d(y, 6)
    return row


def _months_back(d: date, months: int) -> date:
    import calendar as _c

    total = d.year * 12 + (d.month - 1) - months
    y, m = divmod(total, 12)
    last = _c.monthrange(y, m + 1)[1]
    day = last if d.day == _c.monthrange(d.year, d.month)[1] else min(d.day, last)
    return date(y, m + 1, day)


def bad_rows(trade: date) -> list[dict[str, Any]]:
    """Rows that must be rejected with typed errors (never priced, never NaN)."""
    base = {
        "issue_date": "2020-01-15", "maturity_date": "2030-01-15", "frequency": 2,
        "day_count": "30/360 US", "coupon_rate": "0.07", "trade_date": trade.isoformat(),
        "quote_clean": "99.5",
    }
    return [
        {**base, "id": "BAD_MATURED", "maturity_date": "2022-01-15"},
        {**base, "id": "BAD_FREQ", "frequency": 3},
        {**base, "id": "BAD_DAYCOUNT", "day_count": "ACT/999"},
        {**base, "id": "BAD_PRICE", "quote_clean": "1000"},
        {**base, "id": "BAD_NAN", "coupon_rate": "NaN"},
    ]


def generate(out_dir: str | Path, n_bonds: int, seed: int = 20261205, n_bids: int = 60) -> dict[str, Path]:
    """Write bonds.json, bonds.csv (first 200 rows), curve.csv and orderbook.csv."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    trade = date(2026, 12, 4)
    rows = [make_bond_row(rng, i, trade) for i in range(n_bonds)]
    paths = {
        "bonds_json": out / "bonds.json",
        "bonds_csv": out / "bonds_small.csv",
        "bad_json": out / "bonds_bad.json",
        "curve": out / "curve.csv",
        "orderbook": out / "orderbook.csv",
    }
    paths["bonds_json"].write_text(json.dumps(rows, indent=None, separators=(",", ":")), encoding="utf-8")
    paths["bad_json"].write_text(json.dumps(bad_rows(trade), indent=1), encoding="utf-8")
    with paths["bonds_csv"].open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=BOND_FIELDS, lineterminator="\n")
        w.writeheader()
        for r in rows[:200]:
            flat = dict(r)
            for key in ("amortization", "calls"):
                if key in flat:
                    flat[key] = ";".join(f"{x['date']}:{x['amount']}" for x in flat[key])
            w.writerow(flat)
    # Upward-sloping zero curve with small seeded noise (continuous compounding).
    tenors = ["0.25", "0.5", "1", "2", "3", "5", "7", "10", "15", "20", "30", "50"]
    with paths["curve"].open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["tenor_years", "zero_rate"])
        for t in tenors:
            base = 0.062 + 0.012 * (1 - 2.718281828 ** (-float(t) / 6))
            w.writerow([t, _d(base + rng.uniform(-0.0005, 0.0005), 5)])
    # Book-building order book around par: demand thins out as price rises.
    with paths["orderbook"].open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["price", "quantity"])
        for _ in range(n_bids):
            price = round(rng.uniform(98.5, 101.0) * 4) / 4  # quarter-point grid
            qty = round(rng.lognormvariate(3.0, 0.8) * (101.5 - price) ** 1.5, 1)
            w.writerow([f"{price:.2f}", f"{max(qty, 0.5):.1f}"])
    return paths
