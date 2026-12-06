# Problem 1 – High-Precision Bond Pricing Engine

**Candidate Name:** Pramodh A

**Institution & Roll Identifier:** VIT Vellore | 23BBS0013

**GitHub Repository Link:** https://github.com/Pramodh-bot/yubi-challenge-bond-engine

**Target Commit Hash:** given in the submission message (self-referential)

## 1. Problem Definition

Turn term sheets and quotes into prices, yields and risk, exactly and reproducibly, at batch
scale, across day counts, holidays, business-day rules, stubs, ex-coupon and T+n settlement;
and estimate how investor demand responds to issue price.

## 2. Solution Approach with use case

1. Load term sheets with quotes (CSV/JSON). Pydantic rejects bad rows with typed errors.
2. `price` reports one bond: yield, clean/dirty, accrued, durations, convexity, DV01, flows.
3. `batch` prices a book: exact (Decimal, process pool, Z-spreads) or fast (vectorised float64).
4. `elasticity` fits demand from an order book: clearing and revenue-maximising price.

**Trade-offs:** Decimal over float speed, plus a parity-tested float path; one composable
`Bond` type; callables use yield-to-worst (no option model).

**Assumptions:**
- Elasticity means primary-market demand: Q(P) is the cumulative quantity bid at or above P, fitted by OLS as ln Q = a − e ln P.
- When e < 1 there is no interior revenue maximum, so the price is capped at the top bid and flagged.
- Stubs use ICMA-style period fractions, and the unaccrued fraction is 1 − accrued (E − A days).
- 30/360 US is not additive (31 Jan→29 Feb→31 Mar: 59 vs 60 days), so additivity is asserted for the other conventions only.
- FRN coupon = max(0, flat forward + spread) × year fraction.

## 3. User Interface Design

A typer CLI (`price`, `batch`, `elasticity`, `generate`, `demo`) with terminal reports, an
importable API, and CSV output with a SHA-256 digest.

## 4. System Architecture & Technical Approach

dirty(y) = Σ CFₖ(1+y/f)^(−Tₖ), with Tₖ in coupon periods; a stub counts as
Σ DCF(overlap)/DCF(notional period). Yields are solved by safeguarded Newton with bisection fallback, which always converges when a
solution exists. The curve is linear in ln DF, with Z-spread from the same solver. Risk is
analytic, cross-checked by bumps. The frozen `ScheduleSpec` is the cache key. Decimal uses
34 digits with traps on invalid operations. The fast path solves all bonds at once in
fixed-width numpy buckets.

## 5. Invariants, Concurrency & Edge Conditions

Hypothesis-tested over random conventions, dates and rates:
- Par bonds price at exactly 100 on coupon dates.
- Price strictly decreases in yield, and yield(price(y)) = y within 1e-10.
- Zero-coupon price = 100/(1+y/f)^(ft).
- Dirty = clean + accrued; accrued is 0 on coupon dates and moves in bounded steps.
- Accrual periods tile with no gaps or overlaps.
- Analytic risk matches bump-and-reprice.
- Amortizing par bonds are worth their outstanding notional.
- Fast vs exact parity: price within 1e-9, yield within 1e-10.
- Identical SHA-256 across reruns, shuffled order and worker counts.

Known answers: ISDA ACT/ACT, Feb 29 and 31st-of-month cases, Fabozzi's 77.4306 bond.

Edge cases: holiday maturity, settlement at/after maturity, negative and near-zero yields,
100-year and 1-day bonds, collapsing stubs, unattainable prices, single-price order books,
NaN/Inf inputs.

Concurrency: fixed-chunk process pools; each output row depends only on its input row.

## 6. Empirical Benchmarks & Performance Metrics

2-core Xeon @ 2.30 GHz, 7.8 GiB RAM, Python 3.12.3, numpy 2.5.5, seeded synthetic mixed
bonds (`bench/RESULTS.txt`):

| Metric | Exact (Decimal) | Fast (float64) |
|---|---|---|
| Latency p50 / p95 / p99 | 585 µs / 2.74 ms / 5.89 ms | — |
| 100k distinct, 1 core | 1,010 bonds/s | 1,593 bonds/s |
| 100k distinct, 2 cores | 1,931 bonds/s | 2,882 bonds/s |
| 100k quotes on 2k bonds, 2 cores | 2,878 bonds/s | 6,004 bonds/s |

`make run` took 36 s here.

## 7. Trade-Off Analysis & Scalability Limits

The exact path is 1.5–2.1× slower than the float path (measured). The schedule cache trades
memory for speed on repeated term sheets.

Bottlenecks at 10× scale:
1. Generating schedules and cash flows in Python Decimal, which dominates even the fast path.
2. GIL-bound per-bond overhead of about 1k bonds/s per process.
3. Pickling and in-memory result rows (expected; not yet measured).

Remediation:
- A Rust (PyO3) or numba core for dates and schedules, using integer day serials.
- Workers sharded by term-sheet hash so each cache stays local.
- Columnar Arrow batches with streaming output.
- Decimal only for reported figures, reconciled against the float path by sampling.

## 8. AI Assistance Audit Log

Built with Claude (Anthropic). `docs/ai_log.md` records six real defects, all test-caught:
- A stray `/100` made every coupon 100× too small. The par-bond invariant caught it.
- Adjusted periods could collapse to zero length. Hypothesis shrank this to a 1-day weekend bond.
- A wrong assumption that 30/360 is additive.
- An invented price literal (77.4306441886). An independent closed-form evaluation showed the
  engine's 77.4305546927 was correct.
