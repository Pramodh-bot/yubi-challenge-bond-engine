# AI assistance log

Tool: Claude (Anthropic), used as a coding assistant for design, implementation, tests and docs.

Each entry records a real case where AI-generated output was wrong, how it was found, and the
fix. Entries are added only when a failure actually happened.

## 1. Schedule generator produced empty/negative accrual periods (P1)

* **What the AI wrote:** the first version of `generate_schedule` adjusted payment dates (and, with
  `adjust_accrual=True`, accrual dates) and assumed the result was still strictly increasing.
* **How it was caught:** the Hypothesis property `test_periods_tile_without_gaps_or_overlaps`
  shrank to a 1-day bond issued Saturday 1 Jan 2000, maturing Sunday 2 Jan, with `Preceding`:
  the adjusted accrual end (Fri 31 Dec 1999) fell before the issue date, and `year_fraction`
  raised a bare `ValueError` deep in the stack. A second shrunk case (monthly schedule with
  adjusted accrual) produced `accrual_start == accrual_end`.
* **Fix:** the generator now checks every adjusted period and raises a typed `ScheduleError`
  ("period ... collapses after Preceding adjustment") instead of emitting a degenerate period.
  A regression test pins the shrunk example.

## 2. Wrong expected values in my own known-answer tests (P1)

* **What the AI wrote:** expected day-count fractions computed as `Decimal(60) / Decimal(360)` in
  the test module.
* **How it was caught:** the test failed with a mismatch in the 29th digit. Python's default
  Decimal context has 28 significant digits; the engine computes in a 34-digit context
  (`numeric.CTX`), so the test's "expected" value was the less precise one.
* **Fix:** expected values are now computed with `CTX.divide`, and the additivity tests do their
  sums in `CTX` too. Lesson recorded for later phases: every Decimal comparison must use the
  engine's context.

## 3. A property I asserted was false for 30/360 (P1)

* **What the AI wrote:** the invariant "every accrual period has a positive year fraction".
* **How it was caught:** Hypothesis found a 1-day period 30 Jan -> 31 Jan under 30/360 US,
  whose fraction is exactly 0 (the convention maps D2 = 31 to 30 when D1 = 30).
* **Fix:** the convention is right and the invariant was wrong. The test now asserts `> 0` for
  ACT conventions and `>= 0` for 30/360 conventions, and the case is listed in SUBMISSION.md.
