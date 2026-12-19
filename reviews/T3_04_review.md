FAIL

blocker_count: 2
major_count: 8
minor_count: 1

## BLOCKER 1 — Pending evidence counted as eligible

`silos/worldquant/w2_benchmark.py:96-105,190-197` trusts the outer lifecycle after checking only the snapshot source. Start with `_outcome(1, "submittable")` and replace its Tier 2 snapshot with the snapshot from `_outcome(1, "pending")` using `dataclasses.replace`. Both are official for the same account and alpha. The snapshot says `CHECKS_PENDING` with `IS_SHARPE=PENDING`, yet the runner returned `submittable_count=1`. This violates UD-04.

Reject inconsistent lifecycle and snapshot status. Require official, complete passing evidence for eligibility, including the required checks. Test stale outer states over pending, error, missing and fallback evidence. Preserve the exclusion of cache hits and errors from correlation evidence.

## BLOCKER 2 — Eligibility transfers across accounts and roles

`silos/worldquant/w2_benchmark.py:103-105,146-153,190-197` accepts `_cfg(account_alias="rc_other")` with the unchanged official `_outcome(1, "submittable")` for `wq_rc_main`. This returned one eligible alpha for the wrong account. Changing just the result role to `regular` also returned one. Comparing two config aliases never checks the evidence behind either arm.

Bind the Tier 2 result and snapshot to the configured account and require both roles to be `research_consultant` before scoring eligibility or correlation. Verify the result and snapshot identify the same checked alpha. Keep Tier 1 pool routing independent. Add cross-account and wrong-role tests for eligible and blocked results.

## MAJOR 1 — Confounding notes can omit both required values

`silos/worldquant/w2_report.py:61-69` wrote a report for `confounding_notes=["time_block_id= 수동 제출"]`. There is no block value or before/after phase. At `silos/worldquant/w2_benchmark.py:130-143`, control TB1 and treatment TB2 also passed the same fair-block check. A single phase supplied to the builder cannot describe a submission between those runs.

Require a nonblank block identifier and unambiguous manual submission phase covering every reported arm. Reject different time blocks in a same-block comparison. For sequential runs spanning blocks, keep the separate block and phase records explicit under §8.5. Test empty values, phase-free notes and mixed blocks before writing.

## MAJOR 2 — Reports and ledger accept unsupported ROI

`silos/worldquant/w2_report.py:38-53` printed `99.0000` for a supplied metric with USD 24 realized and zero CLI calls. It also printed that figure for 12 calls, where the computed value is 2. At `silos/worldquant/w2_benchmark.py:238-260`, `record_arm_metrics(_cfg(), _metrics(realized_reward_usd=None, roi_reported=99))` appended a Zone C event with a null reward and ROI 99.

Share the runner's reward and call-count rules across both output paths. Reject inconsistent supplied ROI before writing or appending. Require unavailable ROI without a positive realized reward and positive calls. Assert that invalid inputs leave both outputs untouched.

## MAJOR 3 — Zero-slot outcomes inflate eligibility

`silos/worldquant/w2_benchmark.py:176-198,208` accepted two uncached submittable outcomes with slots 1 and 0 under a one-slot budget. The result was one simulation, two eligible and `eligible_per_sim=2.0`. The zero-slot outcome alone returned one eligible and zero simulations.

Reject countable outcomes with no consumed simulation slot. Preserve legitimate zero-slot cache hits and non-evaluated outcomes. Test the mixed case and the single zero-slot case.

## MAJOR 4 — Diagnostic arm can enter the main table

`silos/worldquant/w2_report.py:78-86` rendered `[_metrics("RANDOM_GRAMMAR_DIAG ")]` as a standalone main arm. Markdown hides the trailing space. The public metrics type accepts arbitrary strings.

Validate every arm name against the config's allowed names before duplicate detection and partitioning. Reject unknown and whitespace-altered names. Test that no output is created.

## MAJOR 5 — Zone guard test passes before the runner is constructed

`tests/unit/test_wq_w2_benchmark.py:326-330` still passed with `silos/worldquant/w2_benchmark.py:116` disabled. The Zone A ledger constructor raised `ZoneAccessDeniedError` because pytest's directory `test_runner_requires_zone_c_le0` contains `zone_c`. The expected exception hid the fixture failure.

Construct a working Zone A ledger under a neutral directory outside the exception assertion. Match the runner-specific `requires a ZONE_C ledger` message and the invalid-type message separately. Confirm removal of the runner check fails the test.

## MAJOR 6 — Runner validation gaps

`tests/unit/test_wq_w2_benchmark.py:188-191,250-262,305-323` left all 43 tests passing when either `silos/worldquant/w2_benchmark.py:77` or `:179` was disabled independently. Zero quota exercises a separate guard. Negative quota and negative consumed slots then pass the corresponding input check. Targeted mutations also survived for blank account, universe and block, nonnumeric reward and accepting `UNVERIFIED` sources. The fixture called `unverified` actually returns `FALLBACK`.

Add field-specific exception assertions for negative, boolean and fractional quota or slots, invalid string fields and a string reward. Exercise an actual Tier 2 `ERROR` producing `UNVERIFIED` alongside one blocked result and assert zero eligible and a blocked ratio of 1. Test cache and Tier 1 error exclusions with a nonzero blocked numerator too.

## MAJOR 7 — Report validation gaps

`tests/unit/test_wq_w2_benchmark.py:452-459` only checks three malformed metrics and matches the generic word `metrics`. Removing the entire optional numeric check at `silos/worldquant/w2_report.py:40-43` left 43 tests green. Targeted tests also passed after disabling integer type, boolean and negative rate checks independently.

Parameterize all fields in lines 28-43, including `realized_reward_usd=nan`, positive reward with infinite ROI, boolean counts, fractional calls and negative rates. Match the offending field and assert no file was written.

## MAJOR 8 — Family attempt counts are lost

`silos/worldquant/w2_benchmark.py:186-209,242-261` retains only the number of distinct eligible families. For `_mixed()`, there are two attempts for `fam_a` and one each for `fam_b` through `fam_g`. The metrics return two distinct eligible families. The ledger payload has no per-family attempts, so repeats and unsuccessful families cannot be audited under §8.6.

Record attempted simulations by family in Zone C for each arm and block while outcomes are available. Keep the specified metrics signature and eligible-family count unchanged. Test repeated families, failed attempts and zero-slot cache hits.

## MINOR 1 — Reward and unavailable-ROI labels

`silos/worldquant/w2_report.py:15,51-53,94` displayed rewards `0.00` and `-5.00` for the two non-receipt cases in §5.1, despite the report promising N/A. USD 24 with zero calls displayed N/A for ROI with a pre-receipt explanation even though payment was received.

Use N/A for unreceived rewards in the table. Use a neutral unavailable label or distinguish a zero denominator. Assert the actual cells for each case.

## Verification

Reviewed anthropic / claude-sonnet-5-5 commit `b0081a38069c1a93b8e06a49a1d8f1d7c428bf55` against `main` as openai / gpt-6.3-astra. The diff contained only the two W2 modules and their test file. Baseline `git diff --check main...HEAD` exited 0.

- `uv run pytest tests/unit/test_wq_w2_benchmark.py -q` — 43 passed, exit 0.
- Strict mypy on all three files — no issues, exit 0.
- `uv run python tools/dev_gate.py --task T3_04` — GATE PASSED, exit 0.
- In-memory guard removals against the full suite — 32 of 36 caused failures. Benchmark lines 77, 116, 179 and report line 40 survived. Additional predicate checks used selected tests.
- The specified signatures and evidence label are present. Equal account and CLI budgets and exclusion of the exact diagnostic name from fair comparisons agree with §8.5. The normal runner returned ROI 2 for USD 24 over 12 calls and None for missing or nonpositive reward or zero calls. A genuine Tier 2 ERROR paired with one blocked outcome yielded zero eligible and a blocked ratio of 1. No BRAIN submission call, skipped test or xfail was present in the diff.
- Read-only status showed clean external worktrees at `crypto_research` main `59e13d6` and `GenomicWQB` main `2f57dd2`. The former was one commit ahead of its remote.

Attestation withheld pending corrections and re-review.
