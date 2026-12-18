---
task_id: T2_02
commit_sha: 43ee19a817d5b9183a50c3bc67ff19c93b43c016
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: FAIL
blocker_count: 0
major_count: 2
minor_count: 4
nit_count: 2
---

# T2_02 | Attempt 1 cross-family adversarial review

**Verdict: FAIL** · **BLOCKER: 0** · **MAJOR: 2** · **MINOR: 4** · **NIT: 2**

The gates are green and most guards are real: 21 of 24 in-place mutation probes were caught by the tests. Two classification paths fail open to `INDEPENDENT_OOS`, though. First, a cohort that was never pre-registered, or was locked after its data already existed, is still classified as independent. Second, a new `cohort_id` on the same `evidence_scope` as an earlier locked and admitted cohort is classified as independent. That breaks spec §5 invariant 1 and 03 §5.1 ("바꾸면 새 cohort이지만 evidence_scope가 같으면 증거는 독립이 아니다"). No attestation is issued.

| Review field | Value |
|---|---|
| Implementation | `43ee19a817d5b9183a50c3bc67ff19c93b43c016` on `PJH/t2-02-cohort-exposure` |
| Base | `main` at `d0d8ccdb29271b2ff51f0cfe565b0f3a27be8380` |
| Implementer | openai / codex / gpt-6.2-sol |
| Reviewer | anthropic / claude / claude-opus-5-5, read-only audit |
| Scope | `evaluation/cohort.py`, `evaluation/exposure.py`, `tests/unit/test_cohort_and_exposure.py` against T2_02 §§4–7, P2 §3.2, 03 §5.1 and §6.2 (line 127), 04 §3–5, AGENTS.md §4 |

All probes ran from scratch scripts outside the repository. Behavioural probes used fresh temporary ledgers. Mutation probes edited one owned file in place, ran the test file and restored the original bytes. `git status --short` was empty after every probe run.

## 1. Commands (actual output)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_cohort_and_exposure.py -q` | `15 passed in 2.47s`, exit 0 |
| `uv run mypy --strict evaluation/cohort.py evaluation/exposure.py tests/unit/test_cohort_and_exposure.py` | `Success: no issues found in 3 source files`, exit 0 |
| `uv run python tools/dev_gate.py --task T2_02` | steps 1–7 `[ OK ]`, `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` | the three owned paths only |
| `git diff --check main...HEAD` | no output, exit 0 |
| `git -C crypto_research status --short` / `rev-parse --short HEAD` | clean / `59e13d6` |
| `git -C GenomicWQB status --short` / `rev-parse --short HEAD` | clean / `2f57dd2` |

No `skip`, `xfail`, `approx`, broad `except`, mocks or module-level mutable state were found in the three files.

## 2. Coordinator-approved interpretations

| # | Interpretation | Verdict | Evidence |
|---|---|---|---|
| (a) | Cohort UPDATE/DELETE/replace triggers are installed from `cohort.py` inside the zone-checked `_writer()` transaction and follow the `001_init.sql` naming pattern | **Holds, with a gap (MINOR-1)** | `cohort.py:80-96` creates `trg_cohorts_no_{update,delete,replace}` inside `_writer()`. After `preregister_cohort`, a raw `UPDATE cohorts SET purpose='changed'` and a raw `DELETE FROM cohorts` both abort with `append_only_table_mutation_forbidden` (test `:173-185` and probe D). Mutation probes P01–P03 kill each trigger. Rows written before the first `preregister_cohort` stay mutable (MINOR-1). |
| (b) | `policy_hash` = sha256 of canonical `CohortContract` JSON, deterministic; a change raises `CohortMutationError` | **Holds** | `canonical_json_hash(contract)` (`cohort.py:59`) sorts keys and uses compact UTF-8. Probe E: a contract rebuilt with reversed field order hashes identically. A changed `selection_rule` raises `CohortMutationError` through the idempotency-key mismatch (`cohort.py:76-77`). P04 and P14 are killed. P13, the mismatch guard inside `classify_evidence_class`, is not killed (MINOR-3). |
| (c) | `evidence_budget_is_not_fdr_control` is true in the persisted cohort payload and the classification record, both read back from SQLite; core schemas unchanged | **Holds** | `cohort.py:59` and `:202`. Test `:113-121` reads both back through `query_events`. P08 and P09 are killed. `git diff` touches no `core/` file. |
| (d) | `human_direction` resolves campaign, silo and policy from the local `mandates` row and raises when there is none | **Holds** | `exposure.py:209-216` selects the latest local mandate row and raises `HumanDirectionRequiredError` on no match. P21 is killed. MINOR-4 covers the authorization check. |

## 3. Findings

### MAJOR-1: `INDEPENDENT_OOS` is granted without a ledger record proving pre-registration before the data

- **Location**: `evaluation/cohort.py:169-199` (`classify_evidence_class`). Also `cohort.py:31-56` (`preregister_cohort`) and the test at `tests/unit/test_cohort_and_exposure.py:245-257`.
- **Problem**: When no `cohorts` row exists, `locked` is empty and classification continues on the caller-supplied contract, so no record proves the freeze. When a row does exist, its ledger `created_at_utc` is never compared with `data_min_event_utc`. `frozen_at` is self-declared, so a cohort locked after its OOS data existed can claim an earlier freeze and still be classified independent. 03 §6.2 (line 127) requires that independence be "기록으로 확인됨", and T2_02 §4.1 says only "동결 이후 … 기록으로 증명된 경우만". The test `test_disjoint_exposures_and_denied_reads_preserve_independence` asserts `INDEPENDENT_OOS` for a cohort that was never pre-registered, so the suite enshrines this fail-open behaviour.
- **Reproduction** (fresh temp ledger, test helpers `_cohort`, `FROZEN`, `DATA_MIN`, `CAPTURED`):
  ```text
  A unregistered cohort -> INDEPENDENT_OOS | cohorts rows: 0
  B lock recorded at 2026-12-18T10:33:57.432531Z data_min 2025-06-01T00:00:01Z -> INDEPENDENT_OOS
  ```
- **Required fix**: In `classify_evidence_class`, a missing locked row must raise `CohortMutationError` (or return `HISTORICAL_PASS` and record why). `INDEPENDENT_OOS` must also require the locked row's ledger `created_at_utc` ≤ `data_min_event_utc`, in addition to the declared `frozen_at`. Optionally, `preregister_cohort` should refuse to lock when local `verdicts` or stage-4 `runs` already exist for the cohort. Add tests for an unregistered cohort and for a lock recorded after `data_min_event_utc`. Change the disjoint-exposure test to pre-register first and to use timestamps after the wall-clock lock.

### MAJOR-2: A new `cohort_id` on the same `evidence_scope` as an earlier locked and admitted cohort is classified `INDEPENDENT_OOS`

- **Location**: `evaluation/exposure.py:305-306` and `:359-382` (`_scope_exposure`); `evaluation/cohort.py:133` and `:212`.
- **Problem**: Every local record of a prior cohort on the scope is written with `data_accessed: False`, and `_snapshot()` drops all such rows (`exposure.py:305`). Those records are the earlier locked `cohorts` row with the identical `evidence_scope_json`, its `COHORT_CANDIDATE_ACCESS` admission, and its `EVIDENCE_CLASSIFICATION`. `_scope_exposure` also never reads `cohorts`, `verdicts` or stage-4 `runs`, even though `_was_admitted` (`cohort.py:144-157`) does. Invariant 1 (§5.1) therefore holds only when some other component has written a data-accessing manifest exposure, as the test does by hand at `:92-101`. This contradicts 03 §5.1 (line 81, "바꾸면 새 cohort이지만 evidence_scope가 같으면 증거는 독립이 아니다") and P2 exit gate 3.
- **Reproduction** (fresh temp ledger): pre-register `cohort-v1`, admit `card-a` with `assert_candidate_in_locked_cohort`, classify `cohort-v1`, then pre-register and classify `cohort-v99` with the same scope.
  ```text
  C v1 -> INDEPENDENT_OOS
  C v99 same scope after v1 admission+classification -> INDEPENDENT_OOS | exposure sources: ['COHORT_CANDIDATE_ACCESS', 'EVIDENCE_CLASSIFICATION', 'EVIDENCE_CLASSIFICATION']
  ```
- **Required fix**: In `classify_evidence_class` / `_scope_exposure`, treat any other locked cohort (different `cohort_id`) as exposure of the requested scope when its `evidence_scope` overlaps (same overlap rule as `_Exposure.overlaps`, fail-closed on unknown dimensions) and it has an admitted candidate access, a classification, a verdict or a stage-4 run. Exclude only the cohort's own records. Add a test that reproduces the sequence above and asserts `HISTORICAL_PASS` for `cohort-v99` without any hand-written manifest exposure.

### MINOR-1: Cohort append-only triggers are installed lazily

- **Location**: `evaluation/cohort.py:57`, `:80-96`.
- **Problem**: The guards are created only on the first successful-validation call to `preregister_cohort`. A `cohorts` row written through `ledger.insert_record("cohorts", …)` before then (for example by a downstream task) can be updated or deleted.
- **Reproduction**: probe D: `ledger.insert_record("cohorts", {...})`, then a raw `UPDATE cohorts SET purpose = 'changed'` → `SUCCEEDED`. After a `preregister_cohort`, the same UPDATE and DELETE abort.
- **Required fix**: Call `_install_cohort_guards()` in `LocalCohortManager.__init__` (it is idempotent), and add a test that installs the guards on a ledger already holding a foreign cohort row.

### MINOR-2: Budget campaign falls back to `"default"`

- **Location**: `evaluation/cohort.py:112`.
- **Problem**: When the locked `evidence_scope` has no `campaign_id`, budget consumption is charged to the `"default"` campaign without any signal. That is an implicit fallback (AGENTS.md §4.8), and campaign-specific limits set with `init_campaign_limits` are bypassed.
- **Reproduction**: Every test cohort lacks `campaign_id`. `test_cohort_candidate_access_consumes_local_budget` only passes because it sets limits on `"default"`.
- **Required fix**: Require `campaign_id` in `evidence_scope` at `preregister_cohort` (raise `CohortMutationError` when it is missing or blank), or resolve it from the local mandate. Drop the default.

### MINOR-3: Three guards are not covered by any test

- **Location / probes** (each mutation left all 15 tests passing):
  - P13, `cohort.py:173-174`: the `classify_evidence_class` policy-hash mismatch against the locked row.
  - P24, `exposure.py:175-176`: `record_manifest_exposure` zone mismatch.
  - P22, `exposure.py:356`: inheritance through the mandate (`correlation_id`) of a `human_direction`. The test passes `direction_id` too, which masks it.
- **Required fix**: Add tests that classify a contract differing from the locked one and expect `CohortMutationError`, record a manifest with a foreign `ZoneId` and expect `PolicyViolationError`, and propagate from `used_artifact_refs=["mandate-v2"]` alone and expect the release exposure.

### MINOR-4: `assert_mandate_change_authorized` accepts any historical `human_direction` for the new mandate

- **Location**: `evaluation/exposure.py:282-285`.
- **Problem**: The check only requires that some `human_direction` event with `correlation_id == new_mandate_id` exists. It is not tied to `prev_mandate_id`, and it does not have to be recorded after the evaluation that prompted the change (04 §4). A direction recorded once authorizes every later switch to that mandate from any previous mandate.
- **Required fix**: Require the event to postdate the last release or verdict seen under `prev_mandate_id`, or to name `prev_mandate_id` in its payload. Add a test for a stale direction.

### NIT-1: Cross-module private API

`cohort.py` imports `_known_terms`, `_scope_time` and calls `ExposureGraph._scope_exposure`. Both modules use `AppendOnlyLedger._writer` and `_reader`. Consider promoting the small helpers to a public function in `exposure.py`.

### NIT-2: Manifest exposure time is not recorded

`record_manifest_exposure` leaves `exposed_at_utc` empty, and identical manifests collapse into one row through the content hash. Recording `exposed_at_utc` would make later "seen before freeze" checks (MAJOR-1) possible from the exposure side as well.

## 4. Mutation probe matrix

| Probe | Mutation | Result |
|---|---|---|
| P01–P03 | remove cohort UPDATE / DELETE / replace trigger | KILLED |
| P04 / P05 | accept foreign `policy_hash` / non-locked candidate | KILLED |
| P06 / P07 | allow retry / skip budget reservation | KILLED |
| P08 / P09 | drop FDR flag in classification / cohort payload | KILLED |
| P10 / P11 / P12 | ignore graph exposure / `window_exposed_before_evaluation` / `frozen < minimum` | KILLED |
| P13 | skip locked policy mismatch in classify | **SURVIVED** (MINOR-3) |
| P14 | drop cohort idempotency key | KILLED |
| P15 / P16 | ignore overlapping exposure / RECENT_OBS exclusion | KILLED |
| P17 / P18 / P19 / P23 | no UNKNOWN warning / no artifact-parent walk / no SHARED warning / no parent-exposure walk | KILLED |
| P20 / P21 | trust `has_human_direction_event` flag / record direction without mandate | KILLED |
| P22 | no mandate inheritance from `human_direction` | **SURVIVED** (MINOR-3) |
| P24 | accept foreign zone in manifest exposure | **SURVIVED** (MINOR-3) |

## 5. Checks that passed

- Signatures in §4.1–4.2 match, including keyword-only parameters and return types.
- BFS in `_LineageSnapshot.walk` uses a `visited` set, and the persisted cycle test terminates (§6).
- `artifact_refs` and parent exposures propagate: skill → prompt → card, card parents, `parent_exposure_ids`, `cards` columns (`model_manifest`, `skill_version`, `lock.mandate_id`, `context_snapshot_id`, `peer_exposure_refs`), and `human_direction` → seen releases. A missing parent exposure yields `UNKNOWN_EXPOSURE` and then `HISTORICAL_PASS` (§5.4).
- `UNKNOWN` and `True` for `window_exposed_before_evaluation`, a missing capture time, `minimum ≤ frozen` and `captured < minimum` each yield `HISTORICAL_PASS`. Unparseable or naive timestamps, and unknown or `*` markets and instruments, fail closed.
- RECENT_OBS months overlapping the cohort window are recorded as `prospective_excluded_months` and force `HISTORICAL_PASS` (§5.5).
- Concurrent managers on the same ledger admit a candidate once (cross-instance file lock).
- UD-02: all state lives in the researcher's local ledger and budget file next to it. There is no global DB, central authority or module-level mutable state.

## 6. Disposition

FAIL: MAJOR-1 and MAJOR-2 must be fixed and covered by tests before re-review. No attestation was issued.
