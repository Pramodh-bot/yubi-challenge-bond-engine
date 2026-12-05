"""Typer CLI: ``price``, ``batch``, ``elasticity``, ``generate``, ``demo``.

Run with ``python -m bondengine.cli --help`` (or ``bondengine --help`` once installed).
"""

from __future__ import annotations

import platform
import random
import sys
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Optional

import typer

from bondengine import __version__
from bondengine.batch import (
    default_workers,
    result_digest,
    run_exact,
    run_fast,
    settlement_date,
    write_csv,
)
from bondengine.curve import Compounding
from bondengine.elasticity import IssueAnalysis, analyse_issue
from bondengine.errors import BondEngineError
from bondengine.models import BondInput, load_bids, load_bonds, load_curve, parse_bond
from bondengine.numeric import q
from bondengine.pricing import quote_from_clean, quote_from_yield, yield_to_worst
from bondengine.sample import generate

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Deterministic bond pricing engine.")


def _fail(exc: Exception) -> None:
    typer.secho(f"error: {type(exc).__name__}: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code=2)


def _rule(title: str) -> None:
    typer.echo(f"\n== {title} " + "=" * max(0, 66 - len(title)))


@app.command()
def version() -> None:
    """Print the engine version."""
    typer.echo(__version__)


@app.command()
def price(
    issue: Annotated[str, typer.Option(help="Issue date (YYYY-MM-DD)")] = "2024-01-15",
    maturity: Annotated[str, typer.Option(help="Maturity date")] = "2034-01-15",
    coupon: Annotated[str, typer.Option(help="Annual coupon rate, e.g. 0.0725")] = "0.0725",
    freq: Annotated[int, typer.Option(help="Coupons per year: 1, 2, 4 or 12")] = 2,
    day_count: Annotated[str, typer.Option(help="30/360 US | 30E/360 | ACT/360 | ACT/365F | ACT/ACT ISDA")] = "ACT/365F",
    trade: Annotated[str, typer.Option(help="Trade date")] = "2026-12-04",
    lag: Annotated[int, typer.Option(help="Settlement lag T+n business days")] = 1,
    clean: Annotated[Optional[str], typer.Option(help="Clean price per 100 (solve for yield)")] = None,
    yld: Annotated[Optional[str], typer.Option("--yield", help="Yield (solve for price)")] = None,
    calendar: Annotated[str, typer.Option(help="INDIA or WEEKENDS")] = "INDIA",
    bdc: Annotated[str, typer.Option(help="Following | ModifiedFollowing | Preceding")] = "Following",
    file: Annotated[Optional[Path], typer.Option(help="Bond file (.csv/.json); use with --id")] = None,
    bond_id: Annotated[Optional[str], typer.Option("--id", help="Bond id in --file")] = None,
    flows: Annotated[bool, typer.Option(help="Print the cash-flow table")] = True,
) -> None:
    """Price one bond from a yield or a clean price and print a terminal report."""
    try:
        if file is not None:
            items = {b.id: b for b in load_bonds(file)}
            if bond_id not in items:
                raise BondEngineError(f"id {bond_id!r} not found in {file}")
            item = items[bond_id]
        else:
            if (clean is None) == (yld is None):
                yld = yld or "0.07"
            row = dict(
                id="CLI", issue_date=issue, maturity_date=maturity, frequency=freq,
                day_count=day_count, coupon_rate=coupon, trade_date=trade, settlement_lag=lag,
                calendar=calendar, bdc=bdc,
            )
            if clean is not None:
                row["quote_clean"] = clean
            else:
                row["quote_yield"] = yld
            item = parse_bond(row, "command line")
        _report(item, flows)
    except BondEngineError as exc:
        _fail(exc)


def _report(item: BondInput, show_flows: bool) -> None:
    bond = item.to_bond()
    if item.trade_date is None:
        raise BondEngineError("bond has no trade_date / quote")
    settle = settlement_date(bond, item.trade_date)
    if item.quote_clean is not None:
        qt = yield_to_worst(bond, settle, item.quote_clean) if bond.calls else quote_from_clean(
            bond, settle, item.quote_clean
        )
    else:
        assert item.quote_yield is not None
        qt = quote_from_yield(bond, settle, item.quote_yield)
    sp = bond.spec
    _rule(f"Bond {item.id}")
    typer.echo(f"  {sp.issue_date} -> {sp.maturity_date}  freq {sp.frequency}  {sp.day_count.value}  "
               f"{sp.bdc.value}  {sp.calendar.name}  stub {sp.stub.value}")
    typer.echo(f"  trade {item.trade_date}  settle {settle} (T+{bond.settlement_lag})")
    _rule("Price")
    rows = [
        ("Yield", q(qt.yield_)), ("Clean price", q(qt.clean)), ("Accrued", q(qt.accrued)),
        ("Dirty price", q(qt.dirty)), ("Macaulay duration", q(qt.risk.macaulay_duration)),
        ("Modified duration", q(qt.risk.modified_duration)), ("Convexity", q(qt.risk.convexity)),
        ("DV01 (per 100)", q(qt.risk.dv01)),
    ]
    for k, v in rows:
        typer.echo(f"  {k:<20}{v:>24}")
    if qt.workout_date:
        typer.echo(f"  {'Workout (call)':<20}{qt.workout_date.isoformat():>24}")
    if show_flows:
        _rule("Cash flows")
        s = bond.cashflows(settle, call_date=qt.workout_date)
        typer.echo(f"  {'pay date':<12}{'kind':<11}{'periods T':>14}{'amount':>18}")
        for fl in s.flows[:40]:
            typer.echo(f"  {fl.payment_date.isoformat():<12}{fl.kind.value:<11}{q(fl.periods):>14}{q(fl.amount):>18}")
        if len(s.flows) > 40:
            typer.echo(f"  ... {len(s.flows) - 40} more")


@app.command()
def batch(
    input: Annotated[Path, typer.Argument(help="Bonds with quotes (.csv or .json)")],
    out: Annotated[Path, typer.Option(help="Output CSV")] = Path("results.csv"),
    mode: Annotated[str, typer.Option(help="exact (Decimal) or fast (float64)")] = "exact",
    workers: Annotated[int, typer.Option(help="Worker processes for exact mode (0 = all cores)")] = 0,
    curve: Annotated[Optional[Path], typer.Option(help="Zero curve CSV for Z-spreads (exact mode)")] = None,
    compounding: Annotated[str, typer.Option(help="continuous | annual | semiannual")] = "continuous",
) -> None:
    """Price every row of a file; per-row errors are reported, never silently dropped."""
    try:
        t0 = time.perf_counter()
        items = load_bonds(input)
        zc = load_curve(curve, Compounding(compounding)) if curve else None
        n_workers = workers or default_workers()
        t1 = time.perf_counter()
        if mode == "exact":
            rows = run_exact(items, curve=zc, workers=n_workers)
        elif mode == "fast":
            rows = run_fast(items, workers=n_workers)
        else:
            raise BondEngineError(f"unknown mode {mode!r}")
        t2 = time.perf_counter()
        write_csv(rows, out)
        n_err = sum(r["status"] == "error" for r in rows)
        typer.echo(f"priced {len(rows)} bonds ({len(rows) - n_err} ok, {n_err} errors) "
                   f"mode={mode} workers={n_workers}")
        typer.echo(f"load {t1 - t0:.2f}s  price {t2 - t1:.2f}s  "
                   f"throughput {len(rows) / max(t2 - t1, 1e-9):,.0f} bonds/s")
        typer.echo(f"output {out}  sha256 {result_digest(rows)}")
    except BondEngineError as exc:
        _fail(exc)


def _print_issue(an: IssueAnalysis) -> None:
    f = an.fit
    _rule("Demand fit: ln Q = a - e ln P  (OLS on cumulative book demand)")
    typer.echo(f"  points (distinct prices) {f.n_points}")
    typer.echo(f"  elasticity e             {q(f.elasticity)}  (s.e. {q(f.elasticity_stderr)}, "
               f"t {q(f.t_stat) if f.t_stat is not None else 'n/a (perfect fit)'})")
    typer.echo(f"  intercept a              {q(f.a)}")
    typer.echo(f"  R^2                      {q(f.r_squared)}   residual s.e. {q(f.residual_stderr)}")
    _rule(f"Issue of {an.issue_size} face")
    typer.echo(f"  model clearing price     {q(an.clearing_price)}"
               + ("  (EXTRAPOLATED beyond observed bids)" if an.clearing_extrapolated else ""))
    typer.echo(f"  book clearing price      {an.empirical_clearing_price if an.empirical_clearing_price is not None else 'book too small for the issue'}")
    typer.echo(f"  revenue-max price        {q(an.revenue_max_price)}  [{an.regime}]")
    typer.echo(f"  quantity sold            {q(an.revenue_max_quantity)}")
    typer.echo(f"  cash raised              {q(an.revenue_max)}")


@app.command()
def elasticity(
    book: Annotated[Path, typer.Argument(help="Order book CSV/JSON with price,quantity")],
    issue_size: Annotated[str, typer.Option(help="Face amount to be issued")] = "1000",
) -> None:
    """Fit price elasticity of demand from an order book; clearing and revenue-max prices."""
    try:
        _print_issue(analyse_issue(load_bids(book), Decimal(issue_size)))
    except BondEngineError as exc:
        _fail(exc)


@app.command("generate")
def generate_cmd(
    out: Annotated[Path, typer.Option(help="Output directory")] = Path("data/samples"),
    n: Annotated[int, typer.Option(help="Number of bonds")] = 10000,
    seed: Annotated[int, typer.Option(help="Random seed")] = 20261205,
) -> None:
    """Write seeded synthetic bonds, a zero curve and an order book."""
    paths = generate(out, n, seed)
    for k, p in paths.items():
        typer.echo(f"{k:<12} {p}")


@app.command()
def demo(
    out: Annotated[Path, typer.Option(help="Directory for generated data and results")] = Path("data/samples"),
    n_exact: Annotated[int, typer.Option(help="Bonds priced on the exact Decimal path")] = 10000,
    n_fast: Annotated[int, typer.Option(help="Bonds priced on the float fast path")] = 100000,
    seed: Annotated[int, typer.Option(help="Random seed")] = 20261205,
    workers: Annotated[int, typer.Option(help="Worker processes (0 = all cores)")] = 0,
) -> None:
    """End-to-end run on generated sample data (the `make run` target)."""
    t_start = time.perf_counter()
    n_workers = workers or default_workers()
    typer.echo(f"bondengine {__version__} | Python {platform.python_version()} | "
               f"{platform.system()} {platform.machine()} | {n_workers} worker(s)")
    _rule("1. Generate seeded sample data")
    paths = generate(out, max(n_exact, n_fast), seed)
    typer.echo(f"  {max(n_exact, n_fast)} bonds, seed {seed} -> {out}")
    items = load_bonds(paths["bonds_json"])
    zc = load_curve(paths["curve"])

    _rule("2. Single bond report (first sample bond)")
    _report(items[0], show_flows=False)

    _rule(f"3. Exact (Decimal) batch: {n_exact} bonds, Z-spreads on the zero curve")
    sub = items[:n_exact]
    t0 = time.perf_counter()
    exact = run_exact(sub, curve=zc, workers=n_workers)
    t1 = time.perf_counter()
    write_csv(exact, out / "results_exact.csv")
    n_err = sum(r["status"] == "error" for r in exact)
    typer.echo(f"  {len(exact)} rows, {n_err} errors, {t1 - t0:.2f}s, {len(exact) / (t1 - t0):,.0f} bonds/s")
    typer.echo(f"  sha256 {result_digest(exact)}")
    for r in [r for r in exact if r["status"] == "error"][:3]:
        typer.echo(f"  rejected {r['id']}: {r['error'][:110]}")

    _rule(f"4. Fast (float64) batch: {n_fast} bonds")
    t0 = time.perf_counter()
    fast = run_fast(items[:n_fast], workers=n_workers)
    t1 = time.perf_counter()
    write_csv(fast, out / "results_fast.csv")
    typer.echo(f"  {len(fast)} rows, {t1 - t0:.2f}s, {len(fast) / (t1 - t0):,.0f} bonds/s")

    _rule("5. Parity: fast path vs exact path (same bonds, non-callable)")
    exact_by_id = {r["id"]: r for r in exact}
    worst_px = worst_y = Decimal(0)
    compared = 0
    for r in fast[:n_exact]:
        e = exact_by_id.get(r["id"])
        if not e or e["status"] != "ok" or r["status"] != "ok" or e["workout_date"]:
            continue
        compared += 1
        worst_px = max(worst_px, abs(Decimal(r["clean"]) - Decimal(e["clean"])))
        worst_y = max(worst_y, abs(Decimal(r["yield"]) - Decimal(e["yield"])))
    typer.echo(f"  compared {compared} bonds: max |clean diff| {worst_px:.3E}, max |yield diff| {worst_y:.3E}")
    typer.echo("  (exact output is rounded to 1e-10, so differences up to 5e-11 are rounding)")

    _rule("6. Determinism: shuffled re-run of 2,000 bonds")
    probe = sub[:2000]
    shuffled = list(probe)
    random.Random(seed + 1).shuffle(shuffled)
    d1 = result_digest(run_exact(probe, curve=zc, workers=1))
    d2 = result_digest(run_exact(shuffled, curve=zc, workers=n_workers))
    typer.echo(f"  in order, 1 worker : {d1}")
    typer.echo(f"  shuffled, {n_workers} workers: {d2}")
    typer.echo(f"  identical: {d1 == d2}")
    if d1 != d2:
        raise typer.Exit(code=1)

    _rule("7. Invalid inputs are rejected with typed errors")
    import json as _json

    for raw in _json.loads(paths["bad_json"].read_text()):
        try:
            item = parse_bond(raw, raw.get("id", "?"))
            row = run_exact([item])[0]
            msg = row["error"] if row["status"] == "error" else "UNEXPECTEDLY PRICED"
        except BondEngineError as exc:
            msg = f"{type(exc).__name__}: {exc}"
        typer.echo(f"  {raw['id']:<14} {msg[:100]}")

    _rule("8. Price elasticity of demand (book-building)")
    _print_issue(analyse_issue(load_bids(paths["orderbook"]), Decimal("1500")))

    typer.echo(f"\nDone in {time.perf_counter() - t_start:.1f}s. Results in {out}/")


if __name__ == "__main__":
    sys.exit(app())
