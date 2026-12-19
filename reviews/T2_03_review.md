---
task_id: T2_03
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 3
---
# T2_03 Attempt 3 · Cross-family review

**Final: PASS · blocker_count 0 · major_count 0 · minor_count 3** (after the test-only fix pass `61f8637`)

The re-review of `61f8637` comes first, directly below. The original Attempt 3 review of `fe8914a` (FAIL: 0 BLOCKER, 2 MAJOR, 3 MINOR) is kept unchanged after it as history. Both of its MAJORs are now closed. Its three MINORs and NIT 1 carry forward unchanged: the coordinator deferred them, and they do not block.

## Re-review after the test-only fix pass (`61f8637`)

The implementer is openai (codex / gpt-6.2-sol) and the reviewer is anthropic (claude / claude-opus-5-5). The user authorized one test-only pass after the `8057400` FAIL. I re-ran every mutation myself in a scratch copy (`git archive HEAD`), using the worktree's virtualenv with the scratch directory first on `sys.path`. I did not rely on the implementer's results file.

### 1. Scope and assertion strength

- `git diff --name-only 8057400..HEAD` lists only `tests/unit/test_freeze_and_report.py` and `tests/unit/test_freeze_handoff.py`. `git diff --name-only fe8914a..HEAD` adds only this review file, so the production code is byte-identical to `fe8914a`.
- The diff removes 16 lines, in three groups:
  - The old B4 test body. It survives as `test_copied_frozen_record_with_another_pending_id_rejected`, with the same `pending_id="different-pending"` setup, the same `F_IS_DRIFT` code and the same before/after state assertion.
  - Two import lines, each replaced by a wider import.
  - The `GUARD_TESTS` loop header. The loop now iterates `GUARD_TESTS` plus `REVIEW_GUARD_TESTS` and adds `assert code in declared`. `GUARD_TESTS.keys() == declared` is unchanged.

  No negative test was deleted.
- No `skip`, `skipif`, `xfail` or `importorskip` was added. No `pytest.raises` was widened: every new one names `FreezeApprovalError`, `SchemaValidationError`, `TrustAnchorError`, `HandoffInvalidError` or `HandoffRefusedError`, and then asserts the exact `code`. Every new refusal test also asserts that nothing else changed:
  - Zone A/Zone B rows and files, through `Case.state()`.
  - For producer tests, also both `verdicts` tables and the file listing, through `_producer_state`.
  - For anchor tests, the anchors bytes and the directory listing.
- The new producer fixture `judged_case` copies one real Stage 4 judgment through `sqlite3.backup`. I added a scratch-only control: the unmodified `judged_case` issues a handoff for `card-own`. Each producer refusal test therefore changes exactly one thing from a fixture that otherwise succeeds.

### 2. MAJOR 1 re-run: all 13 former survivors are now killed

Each guard was disabled alone (`If.test` → `False`), and I ran only its named test with `-m "not docker"`. Where a guard has several clauses, I also removed each clause the new test targets, one at a time.

| Site | Code | Killing test (failing parameter) | Failure under the mutant |
|---|---|---|---|
| `freeze_trust.py:280` | `T_ANCHOR_SCHEMA` | `test_anchor_size_limit_rejects_valid_yaml_prefix` | DID NOT RAISE |
| `freeze_trust.py:297` | `T_ANCHOR_SCHEMA` | `test_anchor_refuses_row_with_extra_key_or_wrong_value_type`. Key clause alone → `[changed_fields0]`; type clause alone → `[changed_fields1]` | DID NOT RAISE / uncaught `AttributeError` |
| `candidate_report.py:326` | `R_SCHEMA` | `test_report_refuses_beta_for_factor_absent_from_card` | DID NOT RAISE |
| `candidate_report.py:339` | `R_SCHEMA` | `test_report_refuses_invalid_recorded_metrics[stress_episodes…]` only | uncaught exception |
| `candidate_report.py:342` | `R_SCHEMA` | `…[yearly_returns…]` only | DID NOT RAISE |
| `candidate_report.py:347` | `R_SCHEMA` | `…[net_exposure…]` only (fixture gross 0.5, net 0.9) | DID NOT RAISE |
| `candidate_report.py:513` | `R_OUTCOME` | `test_report_refuses_two_outcomes_even_if_first_is_authentic` | DID NOT RAISE |
| `freeze_handoff.py:230` | `H_RELEASE` | `test_recovery_rejects_valid_but_changed_release_policy` | DID NOT RAISE |
| `freeze_handoff.py:246` | `H_RELEASE` | `test_recovery_rejects_duplicate_matching_releases` | DID NOT RAISE |
| `freeze_handoff.py:249` | `H_RELEASE` | `test_recovery_rejects_corrupted_recorded_release`. Both parameters fail under the whole-guard mutant; the `released_sha256` clause alone → `[released_sha256]`; the byte-comparison clause alone → `[released]` | DID NOT RAISE |
| `freeze_handoff.py:302` | `H_KEY` | `test_producer_requires_preexisting_lock_even_with_valid_key`, which also asserts that no lock is created | DID NOT RAISE |
| `freeze_handoff.py:375` | `H_CHRONO` | `test_producer_refuses_claim_bound_to_another_contract`, for the whole guard and for the `cohort_contract_sha256` clause alone | DID NOT RAISE |
| `freeze_handoff.py:398` | `H_VERDICT` | `test_producer_refuses_completion_bound_to_another_claim`, for the whole guard and for the `claim_id` clause alone | DID NOT RAISE |

The tests for `:375` and `:398` change what the producer reads, through a `query_events` seam over a real recorded judgment. That is the only way to reach these guards, because the judge writes exactly one claim and one completion per cohort (`trusted_judge.py:332-347`). I accept it as the single-condition test §10.10 asks for.

### 3. MAJOR 2 re-run: B4 is now pinned, and so are the other decisive checks

- **`freeze.py:732` removed** (the `evidence.identity != approved["is_evidence"]` clause). These all fail under the mutant:
  - `test_sole_frozen_record_copied_from_other_ledger_rejected`: DID NOT RAISE, because both finalize and report succeed.
  - All 22 parameters of `test_each_signed_is_identity_field_is_checked_against_the_ledger`.
  - My scratch-only exact A2 reproduction: case A approves; case B differs only in IS metrics (`net_sharpe`/`sharpe` 777); A's FROZEN payload is copied to B **unchanged** as `own_freeze:card-own:1`; then `B.finalize(bundle, A.handoff())`. Under the mutant it returned `LIVE_PILOT_READY` and B wrote `report.md`. Unmodified, it raised `F_IS_DRIFT` with B's state unchanged.

  As intended, `test_copied_frozen_record_with_another_pending_id_rejected` still passes under this mutant, because `:733` catches it.
- **`freeze.py:733` removed** (the pending-id clause) → `test_signed_top_level_pending_id_is_checked_independently` fails.
- **`freeze_handoff.py:156`, the human signature check, replaced by `True`** → `test_producer_refuses_forged_human_signature_on_valid_record` fails. That test uses the real record re-signed with an unregistered key, and the bundle digest is untouched.
- **`freeze_trust.py:447`, `_valid_projection`:**
  - Made always true → all four parameters fail.
  - Each clause removed alone (decision, evidence_class, `max_drawdown ≤ 0`, integer `trade_count`) → exactly its own parameter fails.
- **`freeze.py:761` (`authorization_digest` binding) and `freeze.py:769` (projection ⊆ `release_fields`)**, each removed alone → `test_finalize_refuses_independently_mismatched_handoff_binding[authorization_digest]` and `[released_field]` respectively.

**Spot-checks of the implementer's other kills (6 of their 55).** Each was disabled alone and is killed by the test their results file names:
- `freeze.py:817` (made always true) → `test_report_refuses_unauthorized_ready_event_metadata[idempotency_key]`
- `freeze_trust.py:552` → `test_handoff_disposition_contradicts_verdict_rejected`
- `freeze.py:791` → `test_evaluation_equal_to_freeze_rejected`
- `freeze_handoff.py:418` → `test_producer_rejects_unbound_stage4_card_version[2]`
- `candidate_report.py:527` → `test_report_rejects_actual_rejected_outcome`
- `freeze.py:773` → `test_historical_cohort_with_independent_handoff_rejected`

For `:552`, `:791`, `:418`, `:527` and `:773` the mutation replaced the `raise` with `pass`.

### 4. Are H10, H16 and H17 redundant?

- **H16 (finalize: an INDEPENDENT result requires `max(F, A) < W0`) is implied by an earlier guard.** In `finalize_oos_and_mark_ready`, `read_frozen` (`freeze.py:908`) runs before `outcome_payload` (`:916`), on the same FROZEN row and the same cohort object. `outcome_payload` first refuses INDEPENDENT unless `window_exposed_before_evaluation is False` (`:772-773`, `F_CLASS_CONTRADICTION`). For such a cohort, `_approval_chronology` has already required `max(at, frozen_at) < window start` (`:659-662`), where `at` is the FROZEN row timestamp (= `approved_at`) and `frozen_at`/`start` come from the same cohort. The clause cannot fail on its own, so removing it is an equivalent mutant.
- **H17 (`approved_at < evaluated`) is implied by an earlier guard.** `_approval_chronology` requires `at < cohort.evaluation_at` (`:652-653`). `outcome_payload` requires `cohort.evaluation_at ≤ evaluated` within the same condition. The implementer's claim is correct for H16 and H17.
- **H10 (`freeze_handoff.py:416`: verdict-scope `card_version` equals the cohort-scope `card_version`) is redundant for a different reason.** No earlier guard implies it. What implies it is how the judge writes verdicts: the scope is `{**terms.cohort.evidence_scope, …}`, and no later key overrides `card_version` (`trusted_judge.py:677-687`). So every verdict the judge writes satisfies H10 exactly. The clause can be reached only through a Zone B verdict row that the judge did not write. Anyone who can forge such a row can also forge `decision` and the metrics, and can satisfy H10 trivially, so the clause adds no protection. The enclosing guard at `:407` is pinned (`test_producer_rejects_unbound_stage4_card_version`, `:418` killed above), and coordinator decision 1 already records the redundancy. It is acceptable as documented. A one-line code comment would make it self-explaining: NIT 3.

### 5. Observations below the §10.10 unit (not counted)

§10.10 counts each `if …: raise` as one guard. I applied that unit to all 82 sites in the Attempt 3 review, and all of those guards are now pinned. Out of thoroughness I also removed, one at a time, four individual clauses inside three compound producer guards (`:249`, `:375` and `:398`) that are already pinned. These four clauses survive the suite:

| Clause | Location | Note |
|---|---|---|
| completion `cohort_contract_sha256` | `freeze_handoff.py:401` | My scratch probe through the implementer's own seam, a completion that keeps the `claim_id` but names another contract, refuses with `H_VERDICT` on unmodified code and passes under the mutant. The clause is reachable through a forged completion row and is untested. |
| recorded-release `release_policy_sha256` | `:252` | |
| recorded-release `cohort_id` | `:253` | `_prior_release` selects rows by `node_id == cohort_id`, so the payload's `cohort_id` can differ only in a row the filter did not write. |
| `claim_id` type check | `:378` | |

Each clause can be reached only through a Zone B judge or filter row that those components did not write. Compound guards in the other modules (for example the about 20-clause `F_AUTH_BINDING` condition in `read_frozen`) have similar clauses that I never counted. I record these four for completeness and do not raise them to a MAJOR (NIT 3).

### 6. New NITs (not counted)

- **NIT 2.** `test_sole_frozen_record_copied_from_other_ledger_rejected` adds a top-level `is_evidence` key to the copied FROZEN payload. Its comment says "Reproduce the old sibling field", but the FROZEN payload has no such key (`freeze.py:887-895`) and the code never reads it. The test also recomputes `bundle_digest` to the value it already has. Neither step changes the outcome: my unchanged-copy reproduction behaves the same with and without the `:732` mutant. Remove both steps, or correct the comment.
- **NIT 3.** Add a code comment that H10 is guaranteed by how the judge writes verdicts, and consider pinning the `:401` completion-contract clause with the existing `_change_one_judge_event_read` seam.

### 7. Verification (actual outputs, against `61f8637`)

- `uv run pytest tests/unit/test_freeze_and_report.py tests/unit/test_freeze_handoff.py -q` (no marker filter, so the Docker end-to-end test ran) → `171 passed in 707.06s (0:11:47)`, exit 0.
- `uv run mypy --strict evaluation/freeze.py evaluation/candidate_report.py evaluation/freeze_trust.py evaluation/zone_b/freeze_handoff.py tests/unit/test_freeze_and_report.py tests/unit/test_freeze_handoff.py` → `Success: no issues found in 6 source files`, exit 0.
- `uv run python tools/dev_gate.py --task T2_03` → all eight checks `[ OK ]` (validate_dag, owned_paths boundary, ruff check, ruff format --check, mypy, forbidden path/import AST audit, external repos clean, acceptance/invariant tests), `GATE PASSED`, exit 0.
- Mutation runs: 40 single mutants in total, every one on the scratch copy only:
  - 20 for MAJOR 1: 13 whole guards plus 7 clauses.
  - 10 for MAJOR 2.
  - 6 spot-checks.
  - 4 for section 5: the `:401` mutant re-run against my scratch probe, plus the `:252`, `:253` and `:378` clauses.

  The suite killed 35 mutants: all 13 whole-guard mutants, 6 of the 7 clause mutants from section 2, all 10 MAJOR 2 mutants and all 6 spot-checks. Four mutants survive the suite: the 7th clause mutant (`:401`) and the `:252`, `:253` and `:378` clauses, all listed in section 5. The `:401` mutant is killed only by my scratch-only probe. The worktree's tracked files were never modified by a probe. The scratch-only tests (exact A2 reproduction, `judged_case` control, `:401` probe) exist only in the scratch copy.

---

## Attempt 3 review of `fe8914a` (history, superseded by the re-review above)

FAIL · blocker_count 0 · major_count 2 · minor_count 3

I reviewed `fe8914a` on `PJH-02/t2-03-freeze-report` against `main`. The implementer is openai (codex / gpt-6.2-sol) and the reviewer is anthropic (claude / claude-opus-5-5). The spec is `plans/tasks/T2_03_freeze_workflow_and_candidate_report.md` with §10 as binding. No attestation was issued because major_count is not 0.

**Summary.** The Attempt 3 design closes every Attempt 2 BLOCKER. I re-ran each Attempt 2 reproduction and 25 B2–B5 variants of them against the unmodified code. Every variant was refused with the specified code before any write, and the controls that should succeed did succeed. The new trust chain is sound: Ed25519 human authorization, a signed Zone B handoff, a recomputed disposition, and the report-side recheck. The Zone A modules never opened a Zone B path during a full approve, finalize and report run. The release-time checks are UD-01/UD-03/UD-04-clean, the cost rule holds, the repository trust anchors fail closed, and the Docker end-to-end path works. dev_gate, mypy --strict and all 123 tests pass.

The task still fails the §10.10 test-strength contract. 13 guards can be disabled one at a time with every test that asserts their code staying green. For 10 of them I also ran the full non-Docker suite, and it stayed green. Separately, the named B4 regression test does not reproduce B4. With the decisive IS-identity comparison removed, the exact Attempt 2 B4 attack produces a Candidate Report showing Sharpe 777 while all 122 non-Docker tests pass. The production code behaves correctly on every input I tried. The defects are in what the tests pin down, which is the exact failure mode §10.10 was written to stop (A2 M6).

## Attempt 2 findings: how each was closed

| A2 item | Attempt 3 status | Evidence (all run against `fe8914a`, scratch ledgers only) |
|---|---|---|
| B1 Zone A reads the Zone B ledger | **Closed** | `freeze.py`, `candidate_report.py` and `freeze_trust.py` import nothing from `evaluation.zone_b` and take no Zone B handle. A `sys.addaudithook` probe over approve → finalize → report recorded **0** `open`/`sqlite3.connect`/listdir events under the Zone B root. `assert_zone_boundary(ZONE_A, b.db_path)` raises. Zone B inputs or outputs passed to Zone A fail with `F_ZONE`. The producer uses only T2_01 public names (no `_reader`), and neither test file imports `test_zone_b_runner`. The handoff carries no `zbverdict_`/`zbrun_`/release or claim IDs, only an HMAC commitment. |
| B2 rejected verdict becomes a report | **Closed** | Refused with `R_OUTCOME` before any write: (a) a forged `OWN_OOS_OUTCOME` with correct key and actor, `to_state=LIVE_PILOT_READY`, `decision=ADVANCE` and an authentic REJECT handoff; (b) a forged row that embeds *another* freeze's authentic READY handoff. A handoff re-signed with an unpinned key fails with `A_HANDOFF_SIGNATURE`. An INVALID handoff finalizes as `INVALID`, after which reporting fails with `R_OUTCOME`. |
| B3 bundle can postdate evidence or evaluation | **Closed** | Prospective cohort with F==W0 → `F_CHRONO`, A==W0 → `F_CHRONO_PROSPECTIVE`, mid-window → `F_CHRONO_PROSPECTIVE`. Each of these → `F_CHRONO_OUTCOME`: E<EA, a handoff issued after the finalize clock, R<F, and a window that differs from the cohort. UNKNOWN-exposure cohort with INDEPENDENT → `F_CLASS_CONTRADICTION`. A<pending → `F_CHRONO`. Report clock earlier than the outcome → `R_OUTCOME`. Controls succeed: S==F; historical cohort after the window with the banner; prospective INDEPENDENT. |
| B4 snapshot or approver not authenticated | **Closed in code, not pinned by tests (see MAJOR 2)** | Copying the sole FROZEN record to a ledger whose only difference is metrics (Sharpe 777), run seed, or trial N_raw → `F_IS_DRIFT` each time. Thresholds faked with a recomputed digest → `F_AUTH_BINDING`. Registered approver id with a foreign key → `F_AUTH_SIGNATURE`. Reserved names are rejected: `human:worker`, `own.freeze_workflow`, `zone_b.x`, `GPT-6`, `Opus` and a full-width `Ｃｌａｕｄｅ`. Residual trust-root issue: MINOR 3. |
| B5 trial accounting and stage | **Closed** | Each case fails alone with its own code: run stage 2 → `F_IS_STAGE`; run and verdict both stage 2 → `F_IS_VERDICT`; INVALID run → `F_IS_RUN`; `N_hypothesis=0` → `F_TRIALS_UNATTRIBUTABLE`; foreign `card_id` → `F_TRIALS_UNATTRIBUTABLE`; trial for another run → `F_TRIALS_MISSING`; orphan family trial → `F_TRIALS_UNATTRIBUTABLE`; INCONCLUSIVE IS verdict → `F_IS_VERDICT`; calmar `"UNKNOWN"` → `F_IS_METRICS`; foreign `root_id` → `F_IS_VERDICT`. |
| M1 report identity can change | **Closed** | All nine identity fields (version, root, parents, cycle, campaign, context snapshot, model manifest, sample, slot) each fail with `R_CARD_IDENTITY` and the field attribute, and the full card digest is also compared. Lineage output comes from the FROZEN card JSON. |
| M2 narrow releases | **Closed** | Real producer, filter and runner with `release_fields` = `[]`, `["decision"]`, `["evidence_class"]` and `[cohort_id, candidate_id, released_at_utc, metrics_summary]`: the disposition always comes from the signed governance fields. A signed `{}` is accepted; an unsigned `{}` is refused. |
| M3 report evidence | **Closed in behavior, guards unpinned (see MAJOR 1)** | Caller numbers and extra fields fail with `R_SCHEMA`. Metrics, uncertainty, trials, manifest, seed, data manifest and the reproduction command all come from the records. `oos_seed` is `UNKNOWN`. |
| M4 invisible warning | **Closed** | Python writes the fixed header. The template is pinned by `TEMPLATE_SHA256`. Rendering rejects comments, `<details>`/`<div>`/`<span>`/`<style>`, duplicate or extra `#`/`##` headings, a second banner, and stray `INDEPENDENT_OOS`. Coordinator decision 4 holds: in a historical report `INDEPENDENT_OOS` may appear exactly once, inside the single pinned banner line. Case variants: NIT 1. |
| M5 publication race and resume | **Closed for the specified schedules** | Barrier race → one pair of files, one REPORTED, one NEXT_RESEARCH. OSError on NEXT_RESEARCH, then a retry at another path → no new file and NEXT_RESEARCH 1. My extra probe: OSError on REPORTED → no files left behind, and the retry publishes. A forged REPORTED row is trusted on resume: MINOR 1. |
| M6 tests accept disabled checks | **Not closed** | MAJOR 1 and MAJOR 2. |
| m1 base-class mutation | **Closed** | `MappingProxyType` and tuple, deep frozen. `dict.clear`, `dict.__setitem__` and `list.append` all raise `TypeError`, and the digest is unchanged. |
| Cost observation (A1 M3 / A2) | **Closed** | `"0% fee"` as order type or fill policy → `F_COST_TERM_UNRECOGNIZED`. Zero fee as primary → `F_COST_ZERO_PRIMARY`. Fee 11 or ticks 3 → `F_COST_PRIMARY`. A missing required item → `F_COST_MISSING`. Optional metadata is recorded as `UNAVAILABLE`. |

### Coordinator decisions (audited fail-closed)

1. **H_VERDICT card_version.** The producer requires an integer `card_version` in the recorded verdict scope that equals both the signed card version and the cohort `evidence_scope.card_version`. The real judge copies the cohort scope into the verdict scope (`trusted_judge.py:677-686`). Missing, `None` or `2` → `H_VERDICT`, with no change to Zone A, Zone B or files (`test_producer_rejects_unbound_stage4_card_version`). The cohort-versus-verdict comparison is redundant with that copy, so removing it is an equivalent mutant (H10).
2. **Release refusal and recovery.** H_AUTH, H_REG, H_CHRONO and H_VERDICT all refuse before the filter is called. On refusal the only Zone B write is the filter's own `ZONE_B_RELEASE_BLOCKED` audit. The recovery path re-derives the projection, compares it byte for byte with the recorded `released` and `released_sha256`, then appends the handoff once. A second issue returns the same stored envelope without a new release (`test_release_commit_recovers_after_handoff_append_failure`). The recovery-mismatch guards themselves are untested: see MAJOR 1.
3. **Signed fixture plus real integration.** The historical-ready unit tests use test-signed handoffs. The real restricted runner, judge, filter and producer chain yields `INVALID`/`NOT_EVALUATED` with `NON_ISOLATED_EXECUTION` and can never report. `test_docker_runner_to_candidate_report` covers the ready path end to end.
4. **Banner.** Verified as described in the M4 row above.

## MAJOR 1 · 13 guard mutants survive the §10.10 contract (closed by `61f8637`; see the re-review, section 2)

`evaluation/freeze_trust.py:280,297` · `evaluation/candidate_report.py:326,339,342,347,513` · `evaluation/zone_b/freeze_handoff.py:230,246,249,302,375,398`

**Method.** I worked in scratch copies of `fe8914a` (`git archive`). I enumerated every `if …: raise` in the four modules with `ast`, 82 sites in all. 13 are defensive `TypeError`/`ValueError` raises with no guard code. For each of the other 69, I replaced only that `If.test` with `False` and ran the named §10.10/`GUARD_TESTS` test(s) for its code. If a mutant survived, I ran every test function whose source asserts that code.

- 47 were killed by their named test.
- 9 survived their named test but were killed by another test that asserts the same code (MINOR 2).
- **13 survived every test that asserts their code.** For 10 of them I also ran the full non-Docker suite, and each run passed (`122 passed, 1 deselected`). The 10 are `freeze_trust.py:280` and `:297`, `candidate_report.py:326`, `:339`, `:342`, `:347` and `:513`, and `freeze_handoff.py:230`, `:246` and `:249`. I did not finish full-suite runs for `freeze_handoff.py:302`, `:375` and `:398`.

The implementer's "64 killed" counts the 64 `raise …(code=…)` statements. It does not cover the `if …: raise ValueError` guards inside `try` blocks that map to a code, and those are guards under §10.10 ("각 `if ...: raise`").

| Site | Guard (code) | Input that only this guard catches (unmodified code refuses it correctly) |
|---|---|---|
| `freeze_trust.py:280` | 64 KiB anchor limit (`T_ANCHOR_SCHEMA`) | 70 KB anchors file with a valid YAML prefix. Disabling the guard truncates the read and the file is accepted. |
| `freeze_trust.py:297` | anchor row keys and value types (`T_ANCHOR_SCHEMA`) | a `human_approvers` row with an extra `role` key |
| `candidate_report.py:326` | `factor_betas` keys limited to declared factors (`R_SCHEMA`), required by §10.7 | `factor_betas={"ETH": 0.5}` on a card that declares only `BTC` |
| `candidate_report.py:339` | recorded `stress_episodes` must be an object (`R_SCHEMA`) | verdict metrics `stress_episodes: []`. Disabled, this raises an uncaught `AttributeError`. |
| `candidate_report.py:342` | yearly keys must be `YYYY` (`R_SCHEMA`) | `yearly_returns: {"FY24": 0.1}` |
| `candidate_report.py:347` | \|net exposure\| ≤ gross (`R_SCHEMA`) | `net_exposure: 0.9`, `gross_exposure: 0.5` |
| `candidate_report.py:513` | exactly one `OWN_OOS_OUTCOME` (`R_OUTCOME`), required by §10.3 | two outcome rows (disabled: the first is taken), or none (disabled: uncaught `IndexError`) |
| `freeze_handoff.py:230` | release policy unchanged on recovery (`H_RELEASE`) | release policy file edited between the release commit and recovery |
| `freeze_handoff.py:246` | exactly one matching release (`H_RELEASE`) | a second release recorded for the same recipient, purpose and verdict |
| `freeze_handoff.py:249` | re-derived projection matches the recorded release byte for byte (`H_RELEASE`), coordinator decision 2 | a recorded release whose `released` or `released_sha256` differs from the replay |
| `freeze_handoff.py:302` | the lock must exist before issuing (`H_KEY`) | a key provisioned without its lock file |
| `freeze_handoff.py:375` | claim present and bound to the registered contract (`H_CHRONO`) | a claim whose `cohort_contract_sha256` differs. A missing claim is also caught by the `TypeError` handler, so that case alone is equivalent. |
| `freeze_handoff.py:398` | completion present, matching claim and contract (`H_VERDICT`) | a completion whose `claim_id` or contract differs. A missing completion is equivalent for the same reason. |

I ran the unmodified code on the first eight inputs: every one was refused with the listed code. The guards work; nothing pins them.

**Reproduction.** In a scratch copy, set the `If.test` at any listed line to `False`, then run `pytest -m "not docker"` on the tests that assert that code, for example `tests/unit/test_freeze_handoff.py::test_anchor_unknown_key_rejected`, `::test_anchor_bad_public_key_length_rejected` and `::test_anchor_bad_approver_id_rejected` for `freeze_trust.py:280`. They exit 0.

**Required fix.** For each listed guard, add a test that violates only that condition from a valid fixture and asserts the exact `code` plus unchanged Zone A/Zone B rows and files (§10.10 (a)–(c)). For the producer-recovery guards, build the prior release with the public `ReleaseFilter` (`approved_fields` narrowed, or called twice) or edit the policy file between calls. Where a guard is truly unreachable or equivalent (the `None` branches at `:375` and `:398`), remove it or note why, as §10.10 requires. Then rerun single-guard mutations.

## MAJOR 2 · The named B4 test does not reproduce B4; other decisive checks are unpinned (closed by `61f8637`; see the re-review, section 3)

`tests/unit/test_freeze_and_report.py:540-559`, `evaluation/freeze.py:730-735`; also `evaluation/zone_b/freeze_handoff.py:154-163`, `evaluation/freeze_trust.py:447-476`, `evaluation/freeze.py:769`

The §10.10 table names `test_sole_frozen_record_copied_from_other_ledger_rejected` as the **B4 reproduction** for `F_IS_DRIFT`. The A2 B4 attack copied the sole FROZEN record into a ledger whose IS evidence differs (Sharpe 777). This test instead builds the second ledger with `pending_id="different-pending"`. That makes it caught by the secondary `pending_event_id` comparison, and the `is_evidence` identity comparison that actually stops B4 is never tested.

**Reproduction.** In a scratch copy, delete only `or evidence.identity != plain(approved["is_evidence"])` (`freeze.py:732`). The full non-Docker suite still passes (`122 passed, 1 deselected`). With that mutant, the A2 attack succeeds: case A approves; case B is identical except metrics Sharpe 777; A's FROZEN payload is appended to B as `own_freeze:card-own:1`; `B.finalize(bundle, A.handoff())` returns `LIVE_PILOT_READY`; B's report has `performance_index_metrics.sharpe == 777.0`. Unmodified, the same script raises `F_IS_DRIFT`.

Helper-level mutations of other decisive checks also left the full suite green (`122 passed`). None of these is exploitable on its own, because a later layer still holds, but each fix rests on an unpinned condition:
- Removing the producer's human-signature check (`freeze_handoff.py:156`). The only H_AUTH test changes the bundle digest. Zone A's `read_frozen` still verifies the signature.
- Making `_valid_projection` always true (`freeze_trust.py:447`). No test signs a projection that contradicts the governance fields or carries out-of-domain `metrics_summary`.
- Removing the projection ⊆ `cohort.release_fields` check at finalize (`freeze.py:769`).
- Removing the `authorization_digest` binding at finalize (`freeze.py:761`).

Equivalent mutants, not findings: H10 (the cohort-scope `card_version` comparison, redundant because the judge copies the scope); H16 and H17 (at finalize, the INDEPENDENT pre-window check and `A < E`, which are implied by the approval and consumption chronology `A < EA ≤ E` and `max(A, F) < W0`); H14 (the full card digest at report, harmless because output comes from the recorded card).

**Required fix.** Make the named B4 test the A2 reproduction: same pending id, run, verdict and trial IDs, and only the IS metrics changed. Keep the pending-id variant as a separate test. Add single-condition tests for: a producer authorization with a valid shape but a forged signature (`H_AUTH`); a signed handoff whose projection contradicts `decision`/`evidence_class` or carries out-of-domain metrics (`A_HANDOFF_DOMAIN`); and a signed projection with a field outside `release_fields` (`F_AUTH_BINDING`).

## MINOR 1 (open, deferred) · Resuming publication trusts any REPORTED row with the report actor

`evaluation/candidate_report.py:543-559`

**Reproduction.** On a ready card, append a `REPORTED` event with `actor=own.candidate_report`, an arbitrary idempotency key (`forged-reported`), and paths and digests of attacker files whose content claims `Evidence class: INDEPENDENT_OOS` on a HISTORICAL card. Calling `build_candidate_report` returns `attacker.md` and appends NEXT_RESEARCH. This requires Zone A ledger write access and a card that is already validly ready, so no rejected or unready candidate is affected. It is the same envelope-trust pattern that §10.3 closed for `OWN_OOS_OUTCOME`.

**Required fix.** On resume, require `idempotency_key == own_reported:{card_id}:{version}`, `policy_version`, `node_id`, campaign and silo. Run `check_rendering` on the recorded Markdown with the outcome's class, then return it.

## MINOR 2 (open, deferred) · One code spans several guard bundles; GUARD_TESTS covers one site

`evaluation/freeze.py:571-582,685,693-725,757-770,860,955` · `evaluation/freeze_trust.py:256,332` · `evaluation/zone_b/freeze_handoff.py:407`

§10.10 says "하나의 code는 하나의 guard 조건 묶음에만 쓴다", and `GUARD_TESTS` maps each code to one test. `F_AUTH_BINDING` is raised for six different conditions: request cohort binding, FROZEN record binding, handoff-to-freeze binding, payload shape, expected-payload equality, and CLI shape. Other examples are `F_FROZEN_NOT_UNIQUE` (absent vs. duplicate), `T_ANCHOR_DUPLICATE` (YAML key vs. identifier/key), `T_ANCHOR_SCHEMA` and `H_VERDICT`. Nine of these guard mutants survive their `GUARD_TESTS` test and are killed only by other tests that assert the same code. `F_COST_ZERO_PRIMARY` also fires when the reference column is missing or mislabelled (`freeze.py:191-199`), which is not a zero-fee-primary condition.

**Required fix.** Split these into distinct codes, or let `GUARD_TESTS` map a code to every isolating test and extend the meta-test so that each raise site has one.

## MINOR 3 (open, deferred) · The trust root is chosen by the caller and is not recorded (spec-level)

`evaluation/freeze.py:839`, `evaluation/candidate_report.py:632`, `evaluation/zone_b/freeze_handoff.py:287`

§10.1.1 requires every API to accept `trust_anchors_path`, and the implementation follows that. Any Zone A caller can therefore pass its own anchors file. My probe did that with self-generated "human" and "Zone B" keys, and the full FROZEN → LIVE_PILOT_READY → REPORTED → NEXT_RESEARCH chain completed with no pinned key involved. The repository file is empty and fails closed: `F_AUTH_APPROVER` and `A_HANDOFF_SIGNATURE` were both confirmed. No ledger row records which anchors file or digest was used, so the substitution is visible only by re-verifying the stored signatures against the pinned file.

**Required fix (design follow-up, for Opus 5.5 medium / T2_04).** Record `trust_anchors_sha256` in FROZEN, OWN_OOS_OUTCOME and REPORTED, and have the report path require it to match the pinned `policies/trust_anchors.yaml` outside tests. Alternatively, restrict non-default paths to an explicit test-only seam. I did not count this against the implementer: it follows the spec as written.

## NIT 1 · The class-label check is case-sensitive

`evaluation/candidate_report.py:475-477`. Caller free text such as `known_limitations` or `exposure_notes` can contain "Independent OOS confirmed" in a HISTORICAL report. It renders inside a JSON code block, after the fixed banner. A case- and separator-insensitive check would close this.

## Checks without findings

- **Crypto.** The checks use Ed25519 from `cryptography`. Signatures cover the full canonical payload: `canonical_bytes` uses the same JSON rules as `canonical_json_hash` (sorted keys, compact, `ensure_ascii=False`, `allow_nan=False`). Every §10.2 field is signed, and `authorization_is_bound` enforces exactly `AUTH_FIELDS`. Every handoff payload field is signed, and an exact key set is required. Base64 must be canonical. Human and handoff keys cannot overlap: reuse fails with `T_ANCHOR_DUPLICATE`. A human-signed handoff fails with `A_HANDOFF_SIGNATURE`. An authorization cannot be used as a handoff (different schema and key set), and a handoff cannot move to another card, version, cohort or freeze, because it carries `authorization_digest`, `bundle_digest` and card identity. FROZEN is one per card version, and OWN_OOS_OUTCOME is one per card version with a verdict-independent key.
- **Keys.** No private key, PEM or passphrase is committed. `git ls-files` shows no `.pem`/`.key`/secret files, and the diff contains only the test literal `test-only`. The CLI refuses non-TTY input (`F_CLI_TTY`), keys inside the repository or a zone (`F_CLI_KEY_PATH`), and unencrypted PEM (`F_CLI_KEY_ENCRYPTION`). It reads the password only through `getpass`. The handoff key is created inside `zone_b.secrets_dir` and never overwritten (`H_KEY`). The producer loads only a key that is pinned in the anchors.
- **Worker or LLM approval.** `RESERVED_ACTOR_TOKENS` rejects the listed tokens in the slug or the NFKC-casefolded display name. Probes rejected `human:worker`, `human:own.freeze_workflow`, `human:zone_b.x`, `GPT-6`, `Opus`, `zone_b.freeze_handoff` and `Claude Reviewer`. `"LLM"`, `"AI"` and `""` fail with `F_AUTH_APPROVER`. The `Claudette` token is accepted, as the spec intends. Workers run non-interactively and cannot sign through the CLI. The caller-chosen trust root is the remaining gap (MINOR 3).
- **UD-01.** A REJECTED outcome keeps `evidence_status` (INCONCLUSIVE vs. REFUTED_IN_SCOPE) and its reason. No queue, pool, dormant or near-miss state exists.
- **UD-03.** Only `LIVE_PILOT_READY`, `REJECTED`, `INVALID` and `BLOCKED_EXECUTION` are returned. The event sequence ends `REPORTED → NEXT_RESEARCH`. Grepping the diff for SHADOW_ONLY, LIVE_PILOT, LIVE_CANDIDATE, EXPORT_PENDING, kill, netting and submit found nothing.
- **UD-04.** There is no BRAIN or WQ submission path.
- **Cost rule.** `perp:stress/robust_1` at 10 bp round trip and 2 ticks is the primary. `perp:stress/base` is the base. The zero fee (`perp:base/base`) appears only as the `reference` column with `decision_eligible: false`, `informational_only: true` and the label `REFERENCE_ONLY_NOT_DECISION_ELIGIBLE`, and it is rejected as primary or base. Maker is blocked by the factsheet capability flag.
- **Template.** `candidate_report.md.j2` emits each section as a JSON code block. JSON lines always start with whitespace plus a quote, brace, bracket or digit, so caller text cannot close the code fence or add a heading.

## Verification (actual outputs)

- `uv run pytest tests/unit/test_freeze_and_report.py tests/unit/test_freeze_handoff.py -q` → `123 passed in 401.68s (0:06:41)`. This run includes the Docker-marked test.
- `uv run pytest tests/unit/test_freeze_handoff.py::test_docker_runner_to_candidate_report -m docker -v` → `1 passed in 98.57s`, with a real `DockerTierARunner`, judge, filter, producer and a prospective INDEPENDENT_OOS cohort, through to a report with no `HISTORICAL_PASS`. Afterwards `docker ps -a --filter name=quant-os` printed nothing.
- `uv run mypy --strict evaluation/freeze.py evaluation/candidate_report.py evaluation/freeze_trust.py evaluation/zone_b/freeze_handoff.py tests/unit/test_freeze_and_report.py tests/unit/test_freeze_handoff.py` → `Success: no issues found in 6 source files`, exit 0.
- `uv run python tools/dev_gate.py --task T2_03` → all eight checks `[ OK ]`, `GATE PASSED`, exit 0.
- `git diff --check main...HEAD` → exit 0, no output. `git diff --name-only main...HEAD` → the eight owned paths plus `reviews/T2_03_review.md`.
- External repositories (read-only `git status`/`rev-parse`): `crypto_research` at `59e13d6`, clean; `GenomicWQB` at `2f57dd2`, clean.
- Mutation method: I disabled one guard at a time and recorded which tests killed it (82 `if…raise` sites plus 22 helper-level mutations). Helper mutations killed by a test: H1 signature always valid, H2 authorization always bound, H4/H5 outcome match, H8 to_state check, H9 family attribution, H11 approved card version, H12 banner count, H20 expected payload, H21 resume digest, H22 IS stage.
- All probes and mutations ran on scratch copies or temporary ledgers outside the worktree. The worktree's tracked files were never modified, and `git status --porcelain` was empty before this review was written.
