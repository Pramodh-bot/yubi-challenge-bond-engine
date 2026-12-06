# bondengine: high-precision bond pricing engine

Yubi Engineering Campus Challenge, Problem 1. This is a deterministic, high-throughput bond
pricing engine covering term-sheet conventions, day counts, cash-flow schedules, yield/curve
pricing, risk, and the price elasticity of demand from an order book.

## Run it

```bash
make run          # install pinned deps (uv), generate seeded data, run the end-to-end demo
make test         # full test suite (unit, known-answer, Hypothesis invariants)
make bench        # latency percentiles and throughput (writes bench/RESULTS.txt)
```

With Docker only (no local Python or uv needed):

```bash
docker build -t bondengine . && docker run --rm bondengine     # runs `make test && make run`
```

`make run` needs [uv](https://docs.astral.sh/uv/) (`pip install uv==0.11.32`) and Python 3.12;
uv installs the exact versions in `uv.lock`. The demo is sized to finish well inside the
3-minute limit (measured times below); the 100k-bond runs live in `make bench`
(`bench/RESULTS.txt`).

Windows: use the Docker command, or run `make` from Git Bash / WSL.

## What the demo does

1. Generates 30,000 seeded synthetic bonds (fixed, zero, FRN, amortizing, callable; every day
   count, frequency, stub type and business-day convention), a zero curve and an order book.
2. Prints a single-bond report (price, accrued, yield, durations, convexity, DV01).
3. Prices 4,000 bonds on the exact Decimal path across all cores, with Z-spreads.
4. Prices 30,000 bonds on the float64 fast path (100k-bond runs: `make bench`).
5. Checks fast-vs-exact parity on the overlapping bonds.
6. Re-prices 2,000 bonds shuffled with a different worker count and compares SHA-256 digests.
7. Shows malformed inputs being rejected with typed errors.
8. Fits demand elasticity from the order book: clearing price and revenue-maximizing price.

## Architecture and execution flow

```
 CSV / JSON ──► models.py (pydantic) ──► BondInput ──► Bond + ScheduleSpec (frozen, hashable)
                 typed errors                                   │
                                                                ▼
 calendar.py (holidays, BDC, T+n) ──► schedule.py  generate_schedule()  [lru_cache by spec]
 daycount.py (5 conventions)            periods: accrual dates, payment/record dates,
                                        period fractions (stubs measured ICMA-style)
                                                                │
                                                                ▼
                                  instruments.py  Bond.cashflows(settle[, call_date])
                                  coupons, amortization, FRN projection, ex-coupon, accrued
                                                                │
               ┌────────────────────────────┬───────────────────┴────────────┐
               ▼                            ▼                                ▼
   pricing.py (Decimal)            curve.py (Decimal)               fastpath.py (float64)
   price <-> yield, YTW/PTW        log-DF interpolation,            vectorised Newton +
   analytic + bumped risk          curve price, Z-spread            bisection, all bonds at once
               └──────────────┬─────────────┘                                │
                              ▼                                              ▼
                  batch.py run_exact (process pool)              batch.py run_fast
                              └───────────────► results CSV + SHA-256 ◄──────┘
 elasticity.py: order book ──► cumulative demand ──► OLS ln Q = a − e ln P ──► clearing / revenue-max
 cli.py (typer): price | batch | elasticity | generate | demo        api.py: importable facade
```

Source modules live in `src/bondengine/`. Each module's docstring cites the convention it
implements.

## CLI

```bash
uv run bondengine price --clean 98.75 --coupon 0.0725 --maturity 2031-06-30 --day-count ACT/365F
uv run bondengine price --yield 0.071 --freq 4 --day-count "ACT/ACT ISDA"
uv run bondengine batch data/samples/bonds_small.csv --out results.csv --curve data/samples/curve.csv
uv run bondengine batch data/samples/bonds.json --mode fast --out fast.csv
uv run bondengine elasticity data/samples/orderbook.csv --issue-size 1500
uv run bondengine generate --n 5000 --seed 1 --out /tmp/data
```

## Python API

```python
from bondengine.api import price, price_many, analyse_book
price({"id": "X", "issue_date": "2024-01-15", "maturity_date": "2044-01-15", "frequency": 2,
       "day_count": "30/360 US", "coupon_rate": "0.09", "settlement_lag": 0,
       "trade_date": "2024-01-15", "quote_yield": "0.12"})["clean"]   # '77.4305546927'
```

## Input formats

**Bonds** (`.csv` or `.json`). Required fields are `id, issue_date, maturity_date, frequency
(1|2|4|12), day_count`. Optional fields: `coupon_rate, bdc (Following|ModifiedFollowing|
Preceding), calendar (INDIA|WEEKENDS), eom, stub (short_front|long_front|short_back|long_back),
first_coupon_date, penultimate_coupon_date, ex_coupon_days, settlement_lag, adjust_accrual,
redemption, floating_index_forward, floating_spread, current_fixing, amortization, calls`, and a
quote: `trade_date` plus exactly one of `quote_clean` or `quote_yield`. In CSV, amortization and
calls are written as `2026-01-15:20;2028-01-15:20`.

**Curve:** `tenor_years,zero_rate` (continuously compounded by default).
**Order book:** `price,quantity`.

## Conventions (summary)

| Topic | Implementation |
|---|---|
| Day counts | 30/360 US (SIA, Feb EOM rules), 30E/360, ACT/360, ACT/365F, ACT/ACT ISDA |
| Schedule | Backward from maturity (front stubs) or forward from issue (back stubs); EOM rule; explicit first/penultimate dates |
| Accrual | Unadjusted dates by default; payment dates adjusted by BDC; record date = payment − ex days (Preceding) |
| Stubs | Measured in coupon periods: Σ DCF(overlap)/DCF(notional period) |
| Yield | Street convention, compounding at coupon frequency; T in coupon periods |
| Curve | Linear in ln DF, flat-forward extrapolation, ACT/365F time to adjusted payment date |
| Precision | Decimal, 34 significant digits, ROUND_HALF_EVEN, traps on invalid/overflow; outputs rounded to 1e-10 |

## Tests

`tests/` holds unit, known-answer (ISDA, textbook) and Hypothesis property tests for every
invariant listed in `SUBMISSION.md` section 5. `make test` runs all of them in about 15 s.

## Layout

```
src/bondengine/   daycount calendar schedule instruments pricing risk solver curve
                  elasticity fastpath batch models sample api cli numeric errors
tests/            one module per area + conftest.py (bond factory)
bench/bench.py    benchmark; bench/RESULTS.txt holds the last measured run
docs/             brief.md (challenge brief), ai_log.md (AI mistakes found and fixed)
```
