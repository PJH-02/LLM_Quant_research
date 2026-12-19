FAIL

blocker_count: 2
major_count: 4
minor_count: 1

## Attempt 2

Reviewed `68a95797fd46137fda9fe18faa5631bfe74616c4` (anthropic / claude-sonnet-5-5) as openai / gpt-6.3-astra. Counts above cover only this revision. Attestation withheld. Neither issuance nor verification ran.

| Attempt 1 | Result on the revised code |
| --- | --- |
| B1 | Stale pending, error, fallback and failed snapshots raise a lifecycle error. Neither empty nor incomplete checks earned eligibility. Empty official evidence still enters another metric (B1 below). |
| B2 | Direct scoring rejects mismatched aliases, roles and alpha IDs. An independent Tier 1 pool alias remained valid. Ledger attribution remains open (B2). |
| M1 | Missing block and phase failed. TB1 versus TB2 failed by default. Explicit cross-block mode preserves other comparisons. Conflicting phases remain possible (M3). |
| M2 | Closed. Both outputs rejected ROI 99 with USD 24 and 0 or 12 calls, and with no reward. USD 24 over 12 calls produced 2.0000. |
| M3 | Closed. Zero-slot eligible and blocked outcomes raised the slot error. Cache hits and unevaluated outcomes retained their separate handling. |
| M4 | Closed for diagnostic names. Trailing space and tab failed at both output paths. The exact name stays in the separate section. |
| M5 | Closed. The Zone A fixture now constructs before the assertion. Disabling the runner guard failed the test. |
| M6 | The original validation gaps closed. Negative, boolean and fractional quota and slots failed. Real Tier 2 ERROR produced UNVERIFIED and zero eligible. See M4 for other surviving guards. |
| M7 | Invalid optional numbers, boolean ROI and negative rates failed on both paths. Removing the optional numeric guard failed the field-specific assertion. |
| M8 | Seven families were retained for eight simulations, including two attempts for fam_a. Inconsistent breakdowns still reach the ledger (M2). |
| Minor 1 | Closed. Nonpositive and missing rewards showed N/A. Positive reward with zero calls showed a separate unavailable-ROI reason. USD 1.50 over three calls showed 0.5000. |

### BLOCKER 1 — Empty official checks still counted as evaluated

`silos/worldquant/w2_benchmark.py:249-267,330-335,387`. With the test helpers, score `[_outcome(1, "corr"), _tamper_snapshot(_outcome(2, "pending"), checks={})]`. Repeat with `"fail"`. Both official empty snapshots were accepted. Each diluted the blocked ratio from 1 to 0.5. Both returned **zero eligible**. This is a blocker under the dispatch's explicit any-path empty-check rule.

The only `all(...)` at line 262 raises on an empty blocked snapshot. The separate SUBMITTABLE branch rejects empty checks, empty requirements and missing required entries. Both public tally paths behaved this way. The gap is the fall-through for other official states. Check for empty or incomplete official evidence before counting a state as evaluated. Test both variants with a real blocked numerator, retaining consumed slots and excluding malformed evidence or rejecting it explicitly.

### BLOCKER 2 — Ledger can reassign another account's eligibility

`silos/worldquant/w2_benchmark.py:422-457`. Compute metrics and family attempts from one valid `wq_rc_main` submittable result. Pass both unchanged to `record_arm_metrics(_cfg(account_alias="rc_other"), ...)`. The persisted event for `rc_other` contained `submittable_count=1`. Separate calls also relabeled USA as EUR and appended 12 used calls against a budget of 1. Only the arm name binds the aggregates to the config.

Bind the write to the validated arm and outcomes. For example, derive both aggregates from the same outcomes under the supplied config at append time. Reject a different account, block or exceeded budget before appending. Keep Tier 1 pool routing independent and test unchanged event counts on rejection.

### MAJOR 1 — Non-passing results mistaken for a correlation failure

`silos/worldquant/w2_benchmark.py:261-267,333-336`. Take `_outcome(1, "corr")` and replace its official checks with IS_SHARPE PASS and SELF_CORRELATION PENDING or ERROR. Both returned a blocked ratio of 1 and one blocked family attempt. IS_SHARPE FAIL with SELF_CORRELATION PASS did too. Require an actual failed correlation check supported by the official evidence. Reject contradictory blocked states and exclude errors from the denominator. Test both tally APIs.

### MAJOR 2 — Impossible family counts pass validation

`silos/worldquant/w2_benchmark.py:435-448`. In the breakdown from `_mixed()`, move both eligible results from fam_a to fam_d, which has one simulation, and set fam_e's blocked count to 99. The ledger accepted it because the two global sums still matched. Derive the breakdown from the same validated tally as the metrics or reconcile per-family eligible plus blocked against attempts, distinct eligible families and blocked totals. Assert no append for inconsistent counts.

### MAJOR 3 — One record can specify two phases

`silos/worldquant/w2_benchmark.py:48-50,170-180` and `silos/worldquant/w2_report.py:78-82`. The sole note `arm=CONTROL_W05 time_block_id=TB1 manual_submit_phase=BEFORE_MANUAL_SUBMIT manual_submit_phase=AFTER_MANUAL_SUBMIT` rendered both phases while the summary selected BEFORE. Reject repeated structured keys in the trailing text. Test conflicting blocks and phases before file creation. The helper at `tests/unit/test_wq_w2_benchmark.py:34-37` also labels AFTER records as before in Korean. Derive that annotation from the phase or omit it.

### MAJOR 4 — Three type checks survived removal

`silos/worldquant/w2_benchmark.py:125,168,437`. Removing each string-type check separately left all 171 tests green. Use an unhashable arm name such as `[]`, notes `[None]`, and a single integer family key `1`. Assert the current field-specific `PolicyViolationError` messages for arm_name, missing confounding records and nonblank family key. With the corresponding guard disabled these reach set membership, split or strip and raise unrelated built-in exceptions. Verify no output side effects.

### MINOR 1 — Idempotency test lost a side-effect assertion

`tests/unit/test_wq_w2_benchmark.py:788-802`. Two identical writes still have to return the same ID and one filtered W2 event. The old total event count assertion was removed. An additional event of a different type would now escape detection. Restore the total increase of exactly one across both calls alongside the payload checks.

### Independent verification

- `uv run pytest tests/unit/test_wq_w2_benchmark.py -q` — 171 passed in 41.13s, exit 0.
- `uv run mypy --strict silos/worldquant/w2_benchmark.py silos/worldquant/w2_report.py tests/unit/test_wq_w2_benchmark.py` — no issues in 3 source files, exit 0.
- `uv run python tools/dev_gate.py --task T3_04` — GATE PASSED, exit 0. Baseline diff check exited 0. Both external worktrees were clean at 59e13d6 and 2f57dd2.
- Fifteen individual in-memory guard removals triggered named pytest failures. Removing lifecycle matching failed `test_stale_submittable_over_non_passing_snapshot_is_rejected[pending]` on the expected lifecycle message. Removing nonempty requirements, subset validation or passing values failed `test_submittable_requires_complete_passing_official_checks` cases update3, update0 and update1 respectively. Removing the blocked check failed `test_corr_blocked_requires_a_failing_official_check`.
- Removing either alias comparison failed `test_result_or_snapshot_account_mismatch_is_rejected[submittable]`. Removing either role comparison failed `test_wrong_role_evidence_is_rejected[submittable]`. Each missed its expected policy error. Zone, zero-slot, slot type, quota, ROI and optional-number removals also failed their targeted tests. M4 lists the surviving removals. Source files remained untouched.
- No submission path, skips, xfails, broad handlers or relaxed numerical tolerances appeared in the reviewed changes.

## Attempt 1 (historical)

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
