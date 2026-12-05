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

## 4. Coupons 100x too small (P2)

* **What the AI wrote:** `coupon = notional * rate / f * period_fraction / 100`. Notional is already
  expressed per 100 of face, so the extra `/ 100` made every coupon 100x too small.
* **How it was caught:** the first run of the par-bond property (`coupon == yield` => clean = 100 on
  coupon dates) failed immediately: a 1-year 0.05% annual bond priced at 99.9505 instead of 100.
  Printing the cash flows showed a coupon of 0.0005 instead of 0.05.
* **Fix:** removed the stray division in the fixed and floating coupon formulas. The par invariant
  and the Fabozzi textbook value (77.4306) now both pass.

## 5. Wrong "independent" formula in a zero-coupon test (P4)

* **What the AI wrote:** the zero-coupon closed-form test computed the unaccrued part of the
  current period as `DCF(settle, next coupon) / DCF(period)`.
* **How it was caught:** Hypothesis found a 30/360 US bond (period 6 Jan -> 6 Jan, settlement
  31 Dec) where the test's value differed from the engine by 2.8e-7. 30/360 US counts 355 days
  from 6 Jan to 31 Dec and 6 days from 31 Dec to 6 Jan: 361, not 360, because the convention is
  not additive (same root cause as entry 3).
* **Fix:** the engine's definition (unaccrued = 1 - accrued fraction, i.e. "E - A" days) is the
  consistent one: it keeps the dirty price continuous and the accrual and discounting clocks in
  sync. The test now uses that definition, and SUBMISSION.md states it as an assumption.

## 6. An invented "expected value" in a docstring (P4)

* **What the AI wrote:** the `api.py` doctest and an API test asserted that a 20-year 9%
  semi-annual bond at a 12% yield has clean price `77.4306441886`. Only the textbook's rounded
  figure (77.4306) was real; the trailing digits were made up, not computed.
* **How it was caught:** the API test failed: the engine returned `77.4305546927`.
* **Diagnosis:** the closed form `4.5 * (1 - 1.06^-40) / 0.06 + 100 * 1.06^-40` evaluated
  independently at 40 digits gives 77.430554692712645..., so the engine was right and the
  asserted literal was wrong (it also rounds to 77.4306, which is why the looser textbook test
  passed).
* **Fix:** the expected value is now the independently computed closed form, asserted to 1e-27
  in `test_pricing.py`. Rule adopted: every literal expected value must be hand-derived or computed
  outside the engine, with the derivation in a comment.
