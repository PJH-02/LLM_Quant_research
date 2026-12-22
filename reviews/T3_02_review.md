# T3_02 administrative handoff for incomplete cross-family review

```yaml
task_id: T3_02
verdict: BLOCKED
review_complete: false
blocker_count: 5
major_count: 6
minor_count: 0
implementer_family: anthropic
reviewer_family: openai
reviewer_model: gpt-6.3-astra
implementation: 2c43805c81a22161663e3900fd8b0c0aa5ff250a
```

**BLOCKED.** The coordinator requested a stop before the full review was complete. The counts above are provisional findings from completed work. Evaluation outcomes reached a compiled retrospective prompt. A patch aimed at an evaluation file passed the full proposal and approval flow. A pin manifest redirected through a filesystem link wrote into a protected directory in a scratch tree. No attestation was generated or verified.

## Stop status and preserved evidence

No review jobs remain running. No implementation files were changed. No attestation or verification command was run. No merge or push was performed. The stop instruction superseded completion of the mutation plan.

- The Windows mutation batch finished with wrapper exit 0, one control and 63 completed mutations. The supplementary WSL batch completed one control and 13 mutations. At the stop request I terminated only the owned WSL parent PID 317 and its active pytest child PID 736. That batch exited 15. A separate WSL timing control had already finished with exit 0 and 72 passes. It contributed no mutants.
- Scratch records remain under `%TEMP%\t302_review_5e9ja03s\` on the local Windows host. The batch results are `summary.txt`, `summary2.txt`, `summary3.txt`, per-copy `out.txt` files and individual WSL case logs. The scripts and the partial WSL tree `/tmp/t302_mut_4gaz7pca` were left in place. The tables below preserve the completed results even if temporary storage expires.
- The captured prompt and ledger checks in `probe.py` completed (PowerShell wrapper exit 0, `probe.log`). The Windows lifecycle and link script `life.py` exited 1 when the compiler rejected a redirected common directory, after recording the preceding probes in `life.log`. The WSL symlink script `posix.py` and the score and integration script `extra.py` each exited 0. The latter's output is in `extra.log`. A successful reproduction script means the observations were collected. Acceptance remains blocked.
- **Unfinished** — 25 planned variations have no completed full-module result. R and S refer to the two source files defined in the matrix below. The remaining cases were R87 fail_rate token, S80 nonblank argument, S92 nonblank target, S128 score mapping, S167 manifest type, S169 ledger type, S179 missing directory, S200 manifest entry shape, S226 partial query, S232 unknown proposal, S303 callable runner, S310 baseline score validation, S311 rerun baseline for candidate, S337 take oldest evaluation, S341 stored baseline validation, S342 stored candidate validation, S386 ignore prior rollback, S174a manifest suffix, S174b protected folder, R388 skip cached return, R367 end trigger, S418 omit PIN, S488 omit ROLLBACK, S411 omit approval event, S481 omit rollback event. No status is inferred for them.

## Provisional blockers

### B1. Outcome and source isolation fails before generation

`research/diagnosis/retrospective.py:83–90,131–166,257–274,291–305,310–319,330–340,506,546`

- With three clean lessons, append a `SCHEMA_VALIDATION_ERROR` payload `{"meta":[{"evaluation_result":"PASS","failure_outcome":"FAIL","sample":"HISTORICAL_PASS"}]}`. Collection returned it and the captured prompt contained `HISTORICAL_PASS`. A `TOOL_MISUSE` payload `{"events":[{"window":"PROSPECTIVE","stage":[4,5]}]}` also reached the runner. A model diff containing `if evaluation result is PASS choose this model, else FAIL` persisted. A campaign ID of `OOS_winner` reached the prompt.
- An invocation with `wall_time_sec=2`, `stage=4` and nested `window=OOS` contributed to usage because projection discarded the markers before scanning. A stage-2 source run with payload `{"scope":{"window":"OOS","stage":5}}` yielded a proposal. The source check reads only the stage column. The ledger query materializes all runs and lessons, including unrelated payloads, before any filtering (`registry/ledger.py:739–742`).

**Required fix.** Restrict ledger reads to the necessary local procedural rows and provenance. Reject conflicting source metadata and contaminated raw records before projection. Validate the complete input, including IDs, and the returned artifact recursively. Cover stage collections, split zone/stage fields, standalone outcomes, prospective and derived results, retaining the specific process metric exception. Assert the precise exception, zero gateway calls for rejected inputs, and zero proposals.

### B2. An allowed label can conceal an off-target patch or redirected write

`research/diagnosis/retrospective.py:546–578`, `research/diagnosis/skill_lifecycle.py:85–110,173–184,209–212,244,376`

- Return `affected_skill=skills/common/eda_plan.md` with `minimal_diff` headers `--- a/evaluation/judge.py` and `+++ b/evaluation/judge.py`, changing a limit from 8 to 0. Generation, evaluation and approval all succeeded. A policy YAML patch and a request to lower the risk threshold and zero execution fees also persisted. No patch was applied during review.
- In a disposable Linux directory, symlink `skills/common/x.md` to `policies/x.md` and `pins.jsonl` to `policies/scratch.jsonl`. A stored proposal passed evaluation and approval and appended 453 bytes to the protected file. A Windows directory junction used as the manifest parent led to the same result (494 bytes). The compiler checks its own loaded files, but the lifecycle accepts arbitrary lexical names and follows the manifest and lock paths.

**Required fix.** Resolve and verify the actual pinned Markdown and its content at use time. Enforce a single target and permitted edits in the diff, including policy changes embedded in skill text. Constrain manifest and lock operations to trusted locations, rejecting links, reparse points and alias escapes before any write. Test both generation and persisted-proposal entry points.

### B3. Fixture results do not establish a comparison of the actual change

`research/diagnosis/skill_lifecycle.py:56–62,230–245,308–324,333–348`, `tests/unit/test_procedural_retrospective.py:592–600,634–648`

The runner gets a version string only. No comparison binds the fixture set, baseline content or applied diff. A scratch callback used JSON Schema validation and counted alerts. It ran four cases for the baseline (0.75 schema, 0.5 recall, 0.5 false alerts) and two easy cases for the candidate (1, 1, 0). The manager reported a pass and pinned it. A five-field proposal for a nonexistent file with both versions equal to `1`, no diff and no fixtures also passed. The test named for identical fixtures asserts two strings and supplied scores.

**Required fix.** Bind the current pinned baseline, distinct candidate content and one immutable fixture manifest to both runs. Retain and verify fixture identities, coverage and version or content digests with scores before approval. Exercise real differing behavior on the same cases. Reject missing, stale, identical-version, substituted or mismatched evidence.

### B4. Automated actors can approve and roll back

`research/diagnosis/skill_lifecycle.py:48–55,113–124,355,439`

After evaluation, `human_approver="SchedulerBot"` approved the pin and `"ClaudeAgent"` rolled it back. The token denylist treats both as human. A caller can also type any human's name.

**Required fix.** Require a verifiable local human authorization bound to the proposal, evaluated content and target campaign or rollback operation. Derive the recorded actor from that authorization. Confirm that arbitrary strings, automated identities and replayed approvals cannot create records.

### B5. Approval history is mutable and rollback trusts editable JSONL

`research/diagnosis/skill_lifecycle.py:188–207,247–262,444–488`, `registry/migrations/001_init.sql:538–547,569–573`

On an initialized scratch database after approval, SQLite reported three affected rows for each of `UPDATE skill_proposals SET status='X'` and `DELETE FROM skill_proposals` in separate rolled-back transactions. The analogous operations on `events` raised `append_only_table_mutation_forbidden`. No trigger exists on `skill_proposals`. Editing a scratch PIN's `base_version` to `arbitrary` and its scores to `{"wrong":42}` let rollback persist that version and those scores in the protected event. The normal rollback event includes scores, but its status row omits them.

**Required fix.** Coordinate a schema-owner change to enforce append-only status history, including existing databases. Reconstruct authorized history from protected records. Verify each manifest entry, active skill, predecessor, version, campaign and fixture evidence against that history before rollback. Reject tampering and preserve consistent scores in the audit trail.

## Provisional majors

### M1. Trigger counts unrelated or duplicate evidence

`research/diagnosis/retrospective.py:253–275,364–369,374–378`

- Seed two clean campaign-A defects. Link a third lesson to runs in A, B and an unknown ID. A triggered and both campaigns collected the same mixed lesson. Three identical active rows with the same lesson and single source run triggered with just one unique record reference. Three `IMPL_DEFECT`-typed rows carrying only `DATA_GAP` tags triggered too.
- Conversely, three Stage 0 invalid runs with `IMPL_DEFECT` in `verdicts.failure_tags_json` and no derived lesson returned false. The replay records tagged verdicts (`evaluation/synthetic/full_pipeline_replay.py:1291–1317,1444–1464`) and process statistics inspect verdict tags (`research/cycle/process_stats.py`, `compute_stats`). The handoff to eligible lessons needs an explicit contract. Never forward verdicts to the prompt.

**Required fix.** Validate every source, reject ambiguous or unresolved provenance and count distinct in-campaign occurrences of the actual defect tag. Test the real producer-to-lesson handoff, mixed campaigns, duplicated rows and mismatched tags.

### M2. Cached proposals and evaluations are accepted on ID alone

`research/diagnosis/retrospective.py:385–392`, `research/diagnosis/skill_lifecycle.py:230–245,333–348`

Insert the first row under the deterministic ID for clean inputs with `affected_skill=evaluation/own_judge.py` and `minimal_diff=+ OOS winner`. Generation returns it without validation. Separately, append an EVALUATED row sharing only the proposal ID with the original but naming a foreign campaign, skill and version. Supply passing scores and a true flag. Approval pins the original against this unrelated evaluation. The schema allows multiple rows per ID.

**Required fix.** Revalidate cached and loaded proposals against a complete schema, current input digest, evidence, path, pinned version and contamination rules. Require a valid initial status and consistent row columns, content identity and state transitions for every dependent record.

### M3. Full EVRL generation is unreachable with the shipped configuration

`research/diagnosis/retrospective.py:481–498`, `tests/unit/test_procedural_retrospective.py:199–211,544–552`, `policies/skill_manifest.yaml:155–163`, `core/prompt_compiler.py:596–599`

Using the checked-in compiler inputs and three valid defects produced `PolicyViolationError` for `markdown_only`, one cancelled reservation, zero runner calls and zero proposals. The positive test edits a copied manifest to enable the skill. The negative test explicitly expects the shipped configuration to refuse it. With an activated temporary manifest and a real local BudgetManager the generation flow settled successfully.

**Required fix.** Coordinate an authorized Full EVRL activation and integration test with the manifest owner. Preserve the Lite restriction. Exercise the approved full configuration without rewriting a policy inside the test or at runtime.

### M4. Future pins are exposed immediately and stale baselines can replace them

`research/diagnosis/skill_lifecycle.py:214–219,308–311,361–390,444–458,488–500`

Evaluate proposals A and B against `1.0.0`. Pin A for campaign 2 and start that campaign. Pin B for campaign 3. The only lookup now returns B while 2 is running. Rolling B back to its stale baseline yields `1.0.0` globally, losing A in that view. The compiler still reported `1.0.0` after a successful pin in the integrated probe. A trailing space in the source campaign ID also bypassed the exact-match check.

**Required fix.** Resolve pins by canonical campaign identity and effective order, verify the expected predecessor at evaluation and approval, and make the resolved skill content available through the campaign's compiler configuration. Preserve already-started snapshots. Scope rollbacks to the correct chain and test across at least two successive pins.

### M5. Write failures leave terminal states without corresponding pins

`research/diagnosis/skill_lifecycle.py:188–212,401–431,471–501`

- Create a read-only empty pin file after evaluation. Approval raised `PermissionError` after committing APPROVED and its event. Counts were three status rows, one event and zero pin lines. Retry after restoring access was rejected as already approved. Preusing the event key for an unrelated event also left APPROVED without an approval event or pin.
- With an existing pin made read-only, rollback raised after committing ROLLED_BACK and the event. The old pin stayed active until retry. A valid last JSON record without a trailing newline let approval return success but the concatenated manifest failed on readback.

**Required fix.** Use one protected authoritative transaction or an explicit recoverable transition with idempotent projection and retry. Recheck state under the lock. Validate the full file and handle final record boundaries. Test failures at each write, restart and retry with independent ledger and manifest readback.

### M6. The module misses required rejection behavior

`tests/unit/test_procedural_retrospective.py:370–376,412–423,481–512,634–648,682–702,847–871,917–939`

Independent one-guard removals in the matrix below left the full module green. The stage-source fixture uses `run_stage4` and `from_stage4`, so the text filter catches the same row even without checking the run stage. Using `r3` and `third` against the original code confirmed the numeric source guard works. The market fixture changes both kind and type together. Several invalid paths are rejected by subsequent pin membership checks even with the individual path check removed. A regression row sets both the false flag and worse scores, masking either individual check.

**Required fix.** Add orthogonal cases with neutral IDs, independent kind and type changes, a wrong rollback version, path tests through the lifecycle with no membership masking, isolated inconsistent evaluations, invalid baseline scores and illegal transitions after approval and rollback. Assert specific errors and unchanged persisted state. Include successful paths to exclude unconditional denial. Cover the other behaviorally distinct survivors below. Redundant predicates need no artificial failure.

## Verification and scope

Reviewed `PJH-02/t3-02-retrospective` at the implementation SHA above against the Phase 3 plan, T3_02 §§4–9, 04 §2, 09 §4.5 and 11 §§5.11, 9, 10, 13. All requested signatures, defaults, keyword-only arguments and exception bases match. The package initializer has no runtime behavior. Review only, with no implementation changes or live services.

**Baseline before review files.** Clean worktree. `git diff --check` exited 0 with no local diagnostics. The main comparison had no pre-existing whitespace diagnostics.

| Independent command | Exit | Observed result |
|---|---:|---|
| `git diff --name-only main...HEAD` | 0 | Only `research/diagnosis/{__init__,retrospective,skill_lifecycle}.py` and `tests/unit/test_procedural_retrospective.py` |
| `git diff --check main...HEAD` | 0 | No diagnostics |
| `uv run pytest tests/unit/test_procedural_retrospective.py -q` | 0 | 72 passed in 20.14 s |
| `uv run mypy --strict research/diagnosis/retrospective.py research/diagnosis/skill_lifecycle.py tests/unit/test_procedural_retrospective.py` | 0 | No issues in 3 source files |
| `uv run python tools/dev_gate.py --task T3_02` | 0 | GATE PASSED, including ownership, static checks and acceptance tests |

Windows commands used `PYTHONUTF8=1`, `PYTHONDONTWRITEBYTECODE=1`, `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`. Independent probes used temporary real Zone A SQLite ledgers, the prompt/context compilers and gateway with a captured local test runner. No subscription CLI job or external data was used. Windows denied native file symlink creation (1314), so I exercised a Windows directory junction and actual POSIX symlinks in local WSL scratch space. Replacing the entire common directory by a junction correctly failed compiler verification for the retrospective skill itself. B2 concerns the separate lifecycle entry point and output paths.

**Positive and rejection controls.** A neutral Stage 4 run, nested scalar Stage 5 and a generated OOS diff were rejected. A schema first-pass metric was accepted. Direct relative traversal, absolute POSIX, drive and UNC forms were refused. All 14 invalid score probes across both sides (boolean, string, NaN, both infinities and both range violations) left the proposal unchanged. A one-representable-step regression in each metric failed, including the reversed direction for false alerts. The ordinary successful flow recorded PROPOSED, EVALUATED, APPROVED, ROLLED_BACK with approval and rollback events, scores and restored version. Approval of the source campaign and of campaigns already represented in events, cards, runs or cycle plans was rejected.

## Mutation evidence

Each run started a fresh Python process, asserted that both diagnosis modules came from scratch, and ran the unchanged full test module with isolated temporary files and pytest cache disabled. The controls passed all 72 tests on Windows and local WSL. Each copy disabled only the indicated check, or made the indicated single success-path substitution. No assertions were altered, no tests were skipped and every row accounts for all 72 cases.

Of **76 completed mutations**, **51** produced test failures and **25** survived. R denotes `research/diagnosis/retrospective.py` and S denotes `research/diagnosis/skill_lifecycle.py`. Numbers are source lines at the reviewed SHA. Exit 1 names one actual failing test, including cases where an unexpected exception exposed the removal. Exit 0 means all 72 passed. S140 is redundant with the range predicate, which still excludes NaN and infinities. R547 has a second membership check. A surviving branch indicates missing independent coverage or overlapping protection, not by itself a demonstrated runtime bypass.

| Source | Disabled guard or single change | Exit | Failed | Example failing test |
|---|---|---:|---:|---|
| R84 | OOS token | 1 | 2 | `test_retrospective_blocks_oos_winner_or_stage4_inputs[oos-text]` |
| R85 | stage_5 token | 0 | 0 | **Survived** |
| R85 | stage_4 token | 1 | 1 | `test_retrospective_blocks_oos_winner_or_stage4_inputs[stage-4-text]` |
| R85 | stage4 token | 0 | 0 | **Survived** |
| R86 | pass_fail token | 0 | 0 | **Survived** |
| R86 | verdict token | 1 | 1 | `test_retrospective_blocks_oos_winner_or_stage4_inputs[verdict]` |
| R137 | stage field dispatch | 1 | 1 | `test_retrospective_blocks_oos_winner_or_stage4_inputs[stage-5-key]` |
| R151 | barred key | 1 | 4 | `test_retrospective_blocks_oos_winner_or_stage4_inputs[oos-key]` |
| R160 | textual stage number | 0 | 0 | **Survived** |
| R161 | stage value | 1 | 1 | `test_retrospective_blocks_oos_winner_or_stage4_inputs[stage-5-key]` |
| R165 | barred text | 1 | 9 | `test_retrospective_blocks_oos_winner_or_stage4_inputs[oos-text]` |
| R177 | measurement validity | 1 | 4 | `test_collect_rejects_invalid_latency_measurements[-1.0]` |
| R180 | measurement finiteness | 0 | 0 | **Survived** |
| R188 | nonblank input | 1 | 1 | `test_collect_rejects_blank_campaign_and_non_zone_a_ledger` |
| R230 | Zone A | 1 | 1 | `test_collect_rejects_blank_campaign_and_non_zone_a_ledger` |
| R232 | positive integer threshold | 1 | 1 | `test_trigger_count_is_configurable_and_validated` |
| R249 | partial query | 0 | 0 | **Survived** |
| R265 | procedural kind | 0 | 0 | **Survived** |
| R266 | defect type | 0 | 0 | **Survived** |
| R267 | active status | 1 | 2 | `test_collect_returns_only_procedural_records` |
| R268 | supersession | 1 | 2 | `test_collect_returns_only_procedural_records` |
| R273 | source campaign | 1 | 2 | `test_collect_returns_only_procedural_records` |
| R278 | event campaign filter | 1 | 2 | `test_collect_returns_only_procedural_records` |
| R292 | source stage | 0 | 0 | **Survived** |
| R305 | lesson scan | 1 | 13 | `test_retrospective_blocks_oos_winner_or_stage4_inputs[oos-key]` |
| R312 | event object | 0 | 0 | **Survived** |
| R319 | event scan | 1 | 1 | `test_contamination_via_scope_and_failure_event` |
| R349 | required latency | 0 | 0 | **Survived** |
| R369 | threshold set to 1 | 1 | 2 | `test_triggers_on_3_impl_defects` |
| R375 | empty records | 1 | 1 | `test_generate_without_records_does_not_call_gateway` |
| R390 | cached object | 0 | 0 | **Survived** |
| R526 | gateway failure | 1 | 1 | `test_generate_fails_closed_on_gateway_failure` |
| R546 | artifact scan | 1 | 1 | `test_generate_rejects_contaminated_model_output` |
| R547 | target validation | 0 | 0 | **Survived** |
| R552 | manifest membership | 1 | 1 | `test_skill_proposal_cannot_target_policy_or_judge_files[skills/common/unknown_skill.md]` |
| R559 | evidence membership | 1 | 1 | `test_generate_rejects_fabricated_evidence_refs` |
| R565 | rollback version | 0 | 0 | **Survived** |
| S96 | relative POSIX | 0 | 0 | **Survived** |
| S98 | empty or dot segment | 0 | 0 | **Survived** |
| S100 | skill directory | 1 | 8 | `test_skill_proposal_cannot_target_policy_or_judge_files[policies/release_policy.yaml]` |
| S102 | Markdown suffix | 0 | 0 | **Survived** |
| S104 | target rejection | 1 | 3 | `test_evaluate_guards` |
| S115 | blank human | 1 | 2 | `test_approve_requires_human_approver` |
| S119 | automated tokens | 1 | 2 | `test_approve_requires_human_approver` |
| S130 | exact metrics | 1 | 2 | `test_evaluate_rejects_malformed_fixture_scores[bad0]` |
| S138 | boolean score | 1 | 1 | `test_evaluate_rejects_malformed_fixture_scores[bad5]` |
| S139 | numeric score | 1 | 1 | `test_evaluate_rejects_malformed_fixture_scores[bad6]` |
| S140 | finite score | 0 | 0 | **Survived** |
| S141 | score range | 1 | 2 | `test_evaluate_rejects_malformed_fixture_scores[bad2]` |
| S155 | false-alert regression | 1 | 2 | `test_evaluate_flags_each_regression_without_tolerance[false_alert_rate-0.11]` |
| S157 | higher-is-better regression | 1 | 2 | `test_evaluate_flags_each_regression_without_tolerance[schema_first_pass_rate-0.89]` |
| S171 | Zone A | 1 | 1 | `test_manager_rejects_policy_or_non_jsonl_manifest_locations` |
| S174 | manifest path | 1 | 1 | `test_manager_rejects_policy_or_non_jsonl_manifest_locations` |
| S235 | payload fields | 0 | 0 | **Survived** |
| S242 | proposal ID | 0 | 0 | **Survived** |
| S244 | loaded target | 1 | 2 | `test_evaluate_guards` |
| S306 | final status at evaluation | 0 | 0 | **Survived** |
| S335 | missing evaluation | 1 | 1 | `test_approve_requires_passed_fixture_evaluation` |
| S339 | stored score object | 0 | 0 | **Survived** |
| S344 | combined pass check | 1 | 1 | `test_approve_requires_passed_fixture_evaluation` |
| S344 | computed regression | 0 | 0 | **Survived** |
| S344 | stored pass flag | 0 | 0 | **Survived** |
| S355 | approval human | 1 | 1 | `test_approve_requires_human_approver` |
| S357 | blank campaign | 1 | 1 | `test_approve_guards_unknown_blank_target_and_double_approval` |
| S359 | duplicate approval | 1 | 1 | `test_approve_guards_unknown_blank_target_and_double_approval` |
| S362 | source campaign | 1 | 1 | `test_approve_never_applies_to_the_running_campaign` |
| S368 | already started | 1 | 4 | `test_approve_rejects_campaign_that_already_started[events]` |
| S382 | duplicate campaign pin | 1 | 1 | `test_approve_rejects_second_pin_for_same_skill_and_campaign` |
| S439 | rollback human | 1 | 1 | `test_rollback_guards_leave_no_trace` |
| S440 | reason | 1 | 1 | `test_rollback_guards_leave_no_trace` |
| S441 | rollback target version | 1 | 1 | `test_rollback_guards_leave_no_trace` |
| S442 | rollback skill path | 1 | 1 | `test_rollback_guards_leave_no_trace` |
| S445 | missing history | 1 | 1 | `test_rollback_guards_leave_no_trace` |
| S448 | same version | 1 | 1 | `test_rollback_guards_leave_no_trace` |
| S455 | unknown version | 1 | 1 | `test_rollback_guards_leave_no_trace` |
| S457 | inactive pin | 0 | 0 | **Survived** |
