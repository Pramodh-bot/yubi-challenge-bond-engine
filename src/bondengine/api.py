"""Small importable API.

>>> from bondengine.api import price
>>> r = price({"id": "X", "issue_date": "2024-01-15", "maturity_date": "2044-01-15",
...            "frequency": 2, "day_count": "30/360 US", "coupon_rate": "0.09",
...            "settlement_lag": 0, "trade_date": "2024-01-15", "quote_yield": "0.12"})
>>> r["clean"]
'77.4305546927'
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from bondengine.batch import Job, price_job, run_exact, run_fast
from bondengine.curve import ZeroCurve
from bondengine.elasticity import IssueAnalysis, analyse_issue
from bondengine.errors import BondEngineError
from bondengine.models import BondInput, parse_bond

__all__ = ["price", "price_many", "analyse_book", "BondInput", "ZeroCurve"]


def price(term_sheet: Mapping[str, Any], curve: ZeroCurve | None = None) -> dict[str, str]:
    """Price one term sheet + quote on the exact path. Raises on any error (typed)."""
    item = parse_bond(dict(term_sheet))
    row = price_job(Job(item, curve))
    if row["status"] != "ok":
        raise BondEngineError(row["error"])
    return row


def price_many(
    term_sheets: Sequence[Mapping[str, Any]],
    fast: bool = False,
    workers: int = 1,
    curve: ZeroCurve | None = None,
) -> list[dict[str, str]]:
    """Batch pricing; per-row errors are returned as ``status == "error"`` rows."""
    items: list[BondInput] = [parse_bond(dict(t), f"row {i}") for i, t in enumerate(term_sheets, 1)]
    return run_fast(items, workers=workers) if fast else run_exact(items, curve=curve, workers=workers)


def analyse_book(bids: Sequence[tuple[Decimal, Decimal]], issue_size: Decimal) -> IssueAnalysis:
    return analyse_issue(bids, issue_size)
