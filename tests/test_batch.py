"""Batch engine: determinism, ordering, parity between paths, error isolation, CLI."""

from __future__ import annotations

import random
from datetime import date
from decimal import Decimal

import numpy as np
import pytest
from conftest import make_bond
from hypothesis import given, settings
from hypothesis import strategies as st
from typer.testing import CliRunner

from bondengine import fastpath
from bondengine.api import analyse_book, price, price_many
from bondengine.batch import result_digest, run_exact, run_fast
from bondengine.cli import app
from bondengine.daycount import DayCount
from bondengine.errors import BondEngineError
from bondengine.models import load_bonds
from bondengine.pricing import dirty_price
from bondengine.sample import generate

D = Decimal


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    out = tmp_path_factory.mktemp("sample")
    paths = generate(out, 600, seed=7)
    return paths, load_bonds(paths["bonds_json"])


def test_generator_is_seeded(tmp_path) -> None:
    a = generate(tmp_path / "a", 50, seed=1)
    b = generate(tmp_path / "b", 50, seed=1)
    c = generate(tmp_path / "c", 50, seed=2)
    for k in a:
        assert a[k].read_bytes() == b[k].read_bytes()
    assert a["bonds_json"].read_bytes() != c["bonds_json"].read_bytes()


def test_same_input_twice_identical(sample) -> None:
    _, items = sample
    assert result_digest(run_exact(items)) == result_digest(run_exact(items))
    assert result_digest(run_fast(items)) == result_digest(run_fast(items))


def test_order_and_worker_count_do_not_change_results(sample) -> None:
    _, items = sample
    base = run_exact(items, workers=1)
    shuffled = list(items)
    random.Random(3).shuffle(shuffled)
    multi = run_exact(shuffled, workers=2, chunk_size=64)
    assert result_digest(base) == result_digest(multi)
    # Output order equals input order.
    assert [r["id"] for r in multi] == [i.id for i in shuffled]
    fast_a = run_fast(items, workers=1)
    fast_b = run_fast(shuffled, workers=2, chunk_size=64)
    assert result_digest(fast_a) == result_digest(fast_b)


def test_fast_row_result_independent_of_batch(sample) -> None:
    """A bond priced alone gives the same bits as inside a large mixed batch."""
    _, items = sample
    full = {r["id"]: r for r in run_fast(items)}
    for it in items[:25]:
        assert run_fast([it])[0] == full[it.id]


def test_exact_vs_fast_parity(sample) -> None:
    _, items = sample
    ex = {r["id"]: r for r in run_exact(items)}
    worst_px = worst_y = 0.0
    n = 0
    for r in run_fast(items):
        e = ex[r["id"]]
        assert e["status"] == r["status"], (e, r)
        if e["status"] != "ok" or e["workout_date"]:
            continue
        n += 1
        worst_px = max(worst_px, abs(float(e["clean"]) - float(r["clean"])))
        worst_y = max(worst_y, abs(float(e["yield"]) - float(r["yield"])))
    assert n > 400
    # Exact output is quantized to 1e-10; the float path adds < 1e-11 on top.
    assert worst_px < 1e-9
    assert worst_y < 1e-10


@settings(max_examples=60)
@given(
    st.decimals(min_value=D("0"), max_value=D("0.15"), places=4),
    st.decimals(min_value=D("-0.02"), max_value=D("0.30"), places=6),
    st.sampled_from([1, 2, 4, 12]),
    st.sampled_from(list(DayCount)),
    st.integers(1, 100),
    st.integers(0, 3000),
)
def test_fastpath_parity_property(rate, y, f, dc, years, offset) -> None:
    b = make_bond(issue=date(2020, 3, 10), maturity=date(2020 + years, 3, 10), rate=rate,
                  frequency=f, day_count=dc)
    settle = date.fromordinal(date(2020, 3, 10).toordinal() + offset % (years * 365))
    s = b.cashflows(settle)
    exact = dirty_price(s, y)
    res = fastpath.price_from_yield([fastpath.to_arrays(s)], [float(y)])
    assert res.ok[0]
    assert abs(float(exact) - res.dirty[0]) < 1e-9 * max(1.0, float(exact) / 100)
    back = fastpath.price_from_clean([fastpath.to_arrays(s)], [float(exact - s.accrued)])
    assert abs(back.yield_[0] - float(y)) < 1e-10


def test_fastpath_flags_unsolvable_rows() -> None:
    s = make_bond().cashflows(date(2025, 1, 15))
    res = fastpath.price_from_clean([fastpath.to_arrays(s)] * 3, [100.0, 1e6, -5.0])
    assert list(res.ok) == [True, False, False]
    assert np.isfinite(res.yield_[0])


def test_errors_are_isolated_rows(sample) -> None:
    paths, items = sample
    import json

    from bondengine.models import parse_bond

    bad = [parse_bond(r) for r in json.loads(paths["bad_json"].read_text()) if r["id"] in
           ("BAD_MATURED", "BAD_PRICE")]
    rows = run_exact(list(items[:5]) + bad)
    assert [r["status"] for r in rows[:5]].count("ok") >= 4
    assert rows[5]["status"] == "error" and "SettlementError" in rows[5]["error"]
    assert rows[6]["status"] == "error" and "YieldNotBracketedError" in rows[6]["error"]
    for r in rows:
        for v in r.values():
            assert "nan" not in v.lower() and "inf" not in v.lower().replace("info", "")


def test_api() -> None:
    r = price({"id": "X", "issue_date": "2024-01-15", "maturity_date": "2044-01-15",
               "frequency": 2, "day_count": "30/360 US", "coupon_rate": "0.09",
               "settlement_lag": 0, "trade_date": "2024-01-15", "quote_yield": "0.12"})
    # Closed form: 4.5 * (1 - 1.06^-40) / 0.06 + 100 * 1.06^-40 = 77.43055469271...
    assert r["clean"] == "77.4305546927"
    with pytest.raises(BondEngineError):
        price({"id": "X", "issue_date": "2024-01-15", "maturity_date": "2025-01-15",
               "frequency": 2, "day_count": "30/360 US", "trade_date": "2026-01-15",
               "quote_yield": "0.1"})
    rows = price_many([{"id": "A", "issue_date": "2024-01-15", "maturity_date": "2030-01-15",
                        "frequency": 2, "day_count": "ACT/365F", "coupon_rate": "0.07",
                        "trade_date": "2025-06-02", "quote_clean": "98"}], fast=True)
    assert rows[0]["status"] == "ok"
    an = analyse_book([(D(99), D(10)), (D(100), D(5)), (D(101), D(2))], D(8))
    assert an.fit.n_points == 3


def test_cli_commands(sample, tmp_path) -> None:
    paths, _ = sample
    runner = CliRunner()
    r = runner.invoke(app, ["price", "--clean", "98.75", "--maturity", "2031-06-30"])
    assert r.exit_code == 0, r.output
    assert "Modified duration" in r.output
    r = runner.invoke(app, ["batch", str(paths["bonds_csv"]), "--out", str(tmp_path / "o.csv"),
                            "--workers", "1", "--curve", str(paths["curve"])])
    assert r.exit_code == 0, r.output
    assert "sha256" in r.output
    r = runner.invoke(app, ["batch", str(paths["bonds_csv"]), "--out", str(tmp_path / "f.csv"),
                            "--mode", "fast", "--workers", "1"])
    assert r.exit_code == 0, r.output
    r = runner.invoke(app, ["elasticity", str(paths["orderbook"]), "--issue-size", "1500"])
    assert r.exit_code == 0, r.output
    assert "elasticity e" in r.output
    r = runner.invoke(app, ["price", "--yield", "0.07", "--day-count", "ACT/999"])
    assert r.exit_code == 2 and "InputValidationError" in r.output
