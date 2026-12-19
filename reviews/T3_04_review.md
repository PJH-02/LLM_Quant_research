---
task_id: T3_04
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 1
---
PASS

blocker_count: 0
major_count: 0
minor_count: 1

## Attempt 3

Reviewed `0458c4d` (openai / codex / gpt-6.2-sol) against `main` as anthropic / claude-opus-5-5. The counts above cover only this revision. The diff touches only the three owned paths and the review file: `silos/worldquant/w2_benchmark.py`, `silos/worldquant/w2_report.py`, `tests/unit/test_wq_w2_benchmark.py` and `reviews/T3_04_review.md`.

### How each Attempt 2 finding was closed

| Attempt 2 | Result on `0458c4d` |
| --- | --- |
| B1 empty official checks counted as evaluated | **Closed.** `_evidence_state` (`w2_benchmark.py:289-301`) requires nonempty `required_checks`, a required ⊆ checks subset and every value in {PASS, FAIL} before a state can count. Otherwise the state is `CHECK_UNVERIFIED`, and a SUBMITTABLE state raises. The original repro `[_outcome(1,"corr"), _tamper_snapshot(_outcome(2,k), checks={})]` gave `(sims 2, eligible 0, ratio 1.0)` for k = pending, fail, corr, error and fallback. k = submittable raised `lacks complete passing official checks`. Variations gave the same 1.0 ratio: CORR_BLOCKED with a required check missing, with an extra non-required PENDING check, with an UNVERIFIED value, with empty required and checks, and SUBMITTABLE with source FALLBACK. In the ledger, the payload for the empty-pending repro held `corr_blocked_ratio=1.0`, `submittable_count=0` and `family_attempts["sus"]={simulations:1, eligible:0, corr_blocked:0, cache_hits:0}`. The report and the ledger read the same tally. |
| B2 ledger could reassign another account's eligibility | **Closed.** `compute_arm_metrics` now returns a `_ScoredArmMetrics` bound to the scoring `W2ArmConfig` and its family counts (`:234-245, 442-445`). `record_arm_metrics` compares every config field with the bound evidence (`:489-495`) and requires `family_attempts` to equal the scored counts (`:506-508`). The repro (score as `wq_rc_main`, record as `rc_other`) raised `arm config account_alias differs from scored outcome evidence` with 0 new events. Region, cli_call_budget, time_block_id and arm_name relabels were rejected the same way with 0 events. Family counts from other outcomes were rejected. `dataclasses.replace` on scored metrics drops the binding, so both outputs reject it. Tier-2 evidence from another account is rejected for pending, error, fallback and fail outcomes, and for a cache hit that carries Tier-2 evidence. The rejection comes before classification, so it precedes any write. A `regular` role on either the result or the snapshot is rejected. Tier-1 pool account and alpha stay independent (`test_tier1_pool_account_and_alpha_are_independent_of_tier2`). |
| M1 non-passing results read as a correlation block | **Closed.** IS_SHARPE PASS with SELF_CORRELATION PENDING, ERROR or UNVERIFIED is incomplete, so it is excluded from the numerator and denominator (ratio stays 1.0). IS_SHARPE FAIL with SELF_CORRELATION PASS under CORR_BLOCKED raises `no failing official correlation check` through both `compute_arm_metrics` and `family_attempts`. The reverse contradiction is MINOR 1 below. |
| M2 impossible family counts | **Closed.** The exact repro (fam_a eligible moved to fam_d, fam_e corr_blocked=99) and a third variant all raise `family_attempts do not match scored outcomes` with no append. |
| M3 one record with two phases | **Closed.** A repeated `time_block_id=`, `manual_submit_phase=` or `arm=` in the tail raises `repeated structured key`. A standalone fragment raises `complete arm record`. No file is written in either case. The `_notes` helper no longer carries a Korean label. `build_confounding_notes` derives the label from the phase (`:469`). Uppercase variants are NIT 1. |
| M4 three type checks survived removal | **Closed.** `arm_name=[]`, notes `[None]` and family key `1`, both at tally and at record, are each tested against the field-specific `PolicyViolationError`. Removing each guard fails the matching test (see the removal pass). |
| MINOR 1 idempotency side effects | **Closed.** `test_record_arm_metrics_stores_family_attempts` asserts `first == second`, one filtered row, and `_events(ledger) == before + 1`. |

### MINOR 1 — Contradictory non-blocked state silently hides an official correlation failure

`silos/worldquant/w2_benchmark.py:302-314`. Only the CORR_BLOCKED direction is checked for consistency. To reproduce, take `_tamper_snapshot(_outcome(2, "fail"), checks={"IS_SHARPE": "PASS", "SELF_CORRELATION": "FAIL"}, required_checks=["IS_SHARPE", "SELF_CORRELATION"])`. This is complete official evidence that the judge (`silos/worldquant/judge.py:462-464`) would classify as CORR_BLOCKED, but its lifecycle and status say `CHECKS_FAIL`. Scored with `_outcome(1, "submittable")`, it returned `(sims 2, eligible 1, ratio 0.0)`. The correlation failure leaves both the numerator and the denominator, so the reported CORR_BLOCKED ratio is lower than the evidence supports. No eligibility is inflated and UD-04 is not affected. Only a snapshot inconsistent with the judge's own classification reaches this path, so it is not a MAJOR.

Required fix: when complete official evidence contains a FAIL on a correlation-named check (same rule as the judge), require the state to be `CORR_BLOCKED`; otherwise raise `PolicyViolationError`. Add a test for `CHECKS_FAIL` and `SUBMISSION_CHECKED` carrying a correlation FAIL, through both tally APIs.

### NIT 1 — Structured-key detection is case-sensitive

`silos/worldquant/w2_benchmark.py:53`. Free text `(TIME_BLOCK_ID=TB2 MANUAL_SUBMIT_PHASE=AFTER_MANUAL_SUBMIT)` after a valid BEFORE record passes and is rendered verbatim in the confounding section. The parsed record is still correct and the summary line shows BEFORE, but the bullet below it reads as a conflicting phase. Compile `_NOTE_KEY_RE` with `re.IGNORECASE`, or reject structured-looking free text.

### NIT 2 — Scored metrics never equal a plain `W2ArmMetrics`

`silos/worldquant/w2_benchmark.py:234-237`. The dataclass `__eq__` compares classes, so `compute_arm_metrics(cfg, []) == W2ArmMetrics(<identical values>)` is `False`. That surprises consumers who compare against the spec type. Document it, or define an explicit value comparison helper.

### NIT 3 — The sum checks in `record_arm_metrics` are redundant

`silos/worldquant/w2_benchmark.py:502-505` cannot reject anything that the equality check at `:507` would accept, because the metrics are bound to the same tally. Their removal is caught only through the expected error messages. They do no harm and could be removed or kept as early diagnostics.

### UD-04, AGENTS §4.7 and spec conformance

- No BRAIN submission path exists. The two modules import only `WQSimOutcome` from the headless runner, with no client and no `submit` call. The only matches for `submit` are the `manual_submit_phase` fields and docstrings.
- PENDING, ERROR, UNVERIFIED, FALLBACK, cache-hit, Tier-1-error and non-`METRIC_CHECKED` Tier-1 outcomes are never eligible and never enter the correlation denominator. Each is tested with a nonzero blocked numerator (`test_cache_and_tier1_error_exclusions_with_blocked_numerator`, `test_non_official_source_never_counts_even_with_submittable_state`, `test_tier2_error_is_unverified_and_never_eligible` and `test_non_passing_tier1_excludes_stale_tier2_evidence`).
- Tier-2 evidence must be `research_consultant` on both the result and the snapshot, bound to the arm's account. The Tier-1 pool account is unconstrained and used only for `METRIC_CHECKED`.
- Spec §4 signatures are present (`W2ArmConfig`, `W2ArmMetrics`, `W2BenchmarkRunner.__init__`, `validate_fair_block`, `compute_arm_metrics` and `render_w2_comparison_report`). The extra keyword `allow_cross_block=False` keeps the specified call compatible.
- Spec §5 behaviour:
  - (1) ROI is `None` without a positive realized reward or without CLI calls, and supplied ROI is cross-checked on both outputs.
  - (2) Per-arm `time_block_id` and manual-submit phase are mandatory in the confounding notes and bound to the scored config.
  - (3) `validate_fair_block` rejects region, universe, delay, sim quota, account, CLI budget and time block differences. Time block is skipped only under explicit `allow_cross_block`.
  - (4) The report carries `WQ_COMMERCIAL_ONLY_NOT_OWN_OOS`.
- §6: `RANDOM_GRAMMAR_DIAG` is rendered in a separate section, rejected as a comparison target, and cannot be reported alone.
- The §7 required tests are present and pass.
- No `except` clauses, skips or xfails exist. `pytest.approx` is used only at the default tolerance on exact fractions. No figures are hard-coded. `type: ignore` appears only in deliberate negative-type tests and on one Literal narrowing at `:192`.

### Independent removal spot-check

I used a scratch script kept outside the repository. Each mutant replaced one guard in the live source, ran `pytest tests/unit/test_wq_w2_benchmark.py -x -q`, and restored the original bytes in `finally`. **70 mutants, 70 killed, 0 survivors.** The first pass skipped 18 multi-line mutants because of CRLF line endings. Those 18 were re-run with CRLF matching and all were killed.

- **BLOCKER 1 guards (18):**
  - `bool(required)` killed by `test_submittable_requires_complete_passing_official_checks[update4]`.
  - The required-subset check killed by `[update0]`.
  - The all-PASS/FAIL check killed by `test_uncountable_official_evidence_keeps_slots_only[corr-update5]`.
  - Removing the incomplete→unverified branch, and separately the incomplete SUBMITTABLE raise, each killed by `[update0]`.
  - The SUBMITTABLE non-PASS check killed by `[update3]`.
  - The CORR_BLOCKED-needs-FAIL check, and separately the FAIL-value check, each killed by `test_corr_blocked_requires_a_failing_official_check`.
  - The correlation-name check killed by `test_noncorrelation_failure_cannot_support_corr_blocked`.
  - The OFFICIAL source check killed by `test_non_official_source_never_counts_even_with_submittable_state[UNVERIFIED]`.
  - The cache-hit and Tier-1 error checks each killed by `test_cache_hits_error_outcomes_and_fallback_never_count_as_eligible`.
  - The Tier-1 state check killed by `test_non_passing_tier1_excludes_stale_tier2_evidence`.
  - The lifecycle==status check killed by `test_stale_submittable_over_non_passing_snapshot_is_rejected[pending]`.
  - Widening the counted states killed by `test_roi_is_none_when_realized_reward_missing`.
  - The zero-slot check killed by `test_zero_slot_evaluated_outcomes_are_rejected`.
  - Removing `evaluated += 1` killed by `test_w2_metrics_compute_eligible_per_sim_and_corr_blocked_ratio`.
  - Granting eligibility to a missing Tier-2 result killed by `test_roi_is_none_when_realized_reward_missing`.
- **BLOCKER 2 guards (20):**
  - The result and snapshot alias checks each killed by `test_result_or_snapshot_account_mismatch_is_rejected[submittable]`.
  - The result and snapshot role checks each killed by `test_wrong_role_evidence_is_rejected[submittable]`.
  - The alpha-id check killed by `test_result_and_snapshot_must_identify_same_alpha`.
  - The snapshot block check killed by `test_snapshot_block_must_match_arm`.
  - The record config binding killed by `test_record_rejects_relabeling_scored_arm[account_alias-rc_other]`.
  - The record arm_name check killed by `test_record_rejects_mismatched_arm`.
  - Removing the required evidence binding killed by `test_outputs_require_arm_bound_outcome_evidence`.
  - The family==scored check killed by `test_record_rejects_family_counts_inconsistent_with_outcomes[<lambda>0]`.
  - The family sum, field, int and key checks were each killed by `test_record_rejects_bad_family_attempts_without_side_effects`.
  - The report block binding and the report fair-block check each killed by `test_report_rejects_mismatched_account_and_block`.
  - The outcome block check killed by `test_metrics_reject_outcome_settings_outside_arm_block`.
  - The sim quota and CLI budget checks each killed by `test_metrics_reject_sim_quota_and_cli_budget_overrun`.
- **Other guards (32):** these cover fair-block diag, distinct and time block; notes str, repeated key, fragment, unknown arm, phase, duplicate, unreported and missing; arm_name isinstance; the tally family key; the ROI rule and the calls≤0 rule; ratio>1; optional finite; eligible>sims; families>eligible; per-sim; per-CLI; time-block whitespace; Zone C; reward finite; builder phase and cover; and report validate, duplicate, diag-only, evidence, reward cell and empty. Each was killed by its targeted test.

I did not reproduce the implementer's count of 121. This sample of 70 includes every guard tied to the two Attempt 2 blockers and found no survivor. `git status --porcelain` was empty after every run.

### Verification (actual outputs)

- `uv run pytest tests/unit/test_wq_w2_benchmark.py -q`: 206 passed in 9.16s, exit 0.
- `uv run mypy --strict silos/worldquant/w2_benchmark.py silos/worldquant/w2_report.py tests/unit/test_wq_w2_benchmark.py`: `Success: no issues found in 3 source files`, exit 0.
- `uv run python tools/dev_gate.py --task T3_04`: all of steps 1-7 OK, `GATE PASSED`, exit 0.
- `git diff --check main...HEAD`: exit 0, no output.
- External repos (read-only `git status --porcelain` and `rev-parse`): `crypto_research` was clean at `59e13d6` and `GenomicWQB` was clean at `2f57dd2`.

With blocker_count 0 and major_count 0, the attestation is issued. MINOR 1 and NITs 1-3 are recommended follow-ups and do not block the merge.

## Attempt 2 (historical)

Reviewed `68a9579` (anthropic / claude-sonnet-5-5) as openai / gpt-6.3-astra and returned FAIL with 2 BLOCKER, 4 MAJOR and 1 MINOR. The full text is at `git show 68f4ec7:reviews/T3_04_review.md`.

## Attempt 1 (historical)

Reviewed `b0081a3` (anthropic / claude-sonnet-5-5) as openai / gpt-6.3-astra and returned FAIL with 2 BLOCKER, 8 MAJOR and 1 MINOR. The full text is at `git show b70697e:reviews/T3_04_review.md`.
