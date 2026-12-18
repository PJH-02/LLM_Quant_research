---
task_id: T2_02
commit_sha: 9e2e1a7c0adcac7a76edb269e26293caeb4c09b1
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 1
nit_count: 1
---

# T2_02 | Attempt 2 cross-family adversarial re-review

**Verdict: PASS** · **BLOCKER: 0** · **MAJOR: 0** · **MINOR: 1** · **NIT: 1**

Both Attempt 1 majors and all four minors are closed, and each fix is pinned by a test. Every one of the 36 in-place mutation probes is now killed. That includes the three survivors from Attempt 1 (P13, P22, P24). One new minor gap remains: the registration-time proof added for MAJOR-1 trusts a `created_at_utc` that a caller can supply through the generic ledger API. Attestation is issued.

| Review field | Value |
|---|---|
| Implementation | `9e2e1a7c0adcac7a76edb269e26293caeb4c09b1` on `PJH/t2-02-cohort-exposure` |
| Base | `main` at `d0d8ccdb29271b2ff51f0cfe565b0f3a27be8380` |
| Implementer | openai / codex / gpt-6.2-sol |
| Reviewer | anthropic / claude / claude-opus-5-5, read-only audit |
| Scope | Attempt 2 diff (`0ac9495..9e2e1a7`) and the full owned files against T2_02 §§4–7, 03 §5.1 and §6.2, 04 §3–5, AGENTS.md §4 |

All probes ran from scratch scripts outside the repository. Behavioural probes used fresh temporary ledgers. Mutation probes edited one owned file in place, ran the test file and restored the original bytes. `git status --short` was empty after every run.

## 1. Commands (actual output)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_cohort_and_exposure.py -q` | `33 passed in 4.10s`, exit 0 |
| `uv run mypy --strict evaluation/cohort.py evaluation/exposure.py tests/unit/test_cohort_and_exposure.py` | `Success: no issues found in 3 source files`, exit 0 |
| `uv run python tools/dev_gate.py --task T2_02` | steps 1–7 `[ OK ]`, `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` | the three owned paths plus `reviews/T2_02_review.md` (reviewer file) |
| `git diff --check main...HEAD` | no output, exit 0 |
| `crypto_research` / `GenomicWQB` `status --short`, `rev-parse --short HEAD` | clean `59e13d6` / clean `2f57dd2` |

No `skip`, `xfail`, `approx`, broad `except` or mocks were found in the three files.

## 2. Attempt 1 findings

| Finding | Status | Evidence |
|---|---|---|
| MAJOR-1: independence granted without a pre-registration record | **Closed** | `classify_evidence_class` now raises `CohortMutationError` when no locked row exists (`cohort.py:185-186`). It also requires the locked row's `created_at_utc` ≤ `data_min_event_utc` and `frozen_at_utc` to equal the locked value (`cohort.py:197-208`). Probe A now raises `Unknown frozen cohort 'never'`, and probe B (locked in 2026, data in 2025) gives `HISTORICAL_PASS`. Probes M1a and M1b are killed by `test_unregistered_cohort_cannot_claim_independent_oos` and `test_backdated_freeze_cannot_make_preexisting_data_independent`. See MINOR-A2-1 for the remaining gap. |
| MAJOR-2: a new `cohort_id` on a reused scope stays independent | **Closed** | `_scope_used_by_other_cohort` (`cohort.py:245-270`) treats as use any other cohort whose scope overlaps and that has a candidate admission, a classification, a verdict or a stage-4 run. An unreadable prior scope fails closed. The check runs under the same file lock as admission. Probe C: v1 is `INDEPENDENT_OOS` and v99 is `HISTORICAL_PASS`. Probe H: a prior cohort with unknown instruments gives `HISTORICAL_PASS`. Probes M2 and M2b–M2e are killed. |
| MINOR-1: lazy append-only triggers | **Closed** | `__init__` installs the guards (`cohort.py:43`). In probe D, a foreign cohort row written before the manager was constructed can no longer be updated or deleted. Probe m1 is killed. |
| MINOR-2: `"default"` campaign fallback | **Closed** | `_campaign_id` raises when `campaign_id` is missing or blank, both at pre-registration and at admission of a legacy row (`cohort.py:32-35`, `:49`, `:126`). Probe m2 is killed. |
| MINOR-3: P13, P22 and P24 untested | **Closed** | All three are now killed: P13 by the `already locked` classify assertion, P22 by propagating from `mandate-v2` alone, P24 by `test_manifest_exposure_rejects_a_foreign_zone`. |
| MINOR-4: stale `human_direction` accepted | **Closed** | The direction must match the target mandate's campaign, silo and policy. Its ledger time and stated time must both be later than the previous mandate's creation, the target mandate's creation and the latest release or verdict tied to the previous mandate (`exposure.py:348-382`). Probes m4, m4b and m4c are killed. |
| NIT-1: private API across modules | **Partly addressed** | The scope helpers are now public (`scope_time`, `known_scope_terms`, `evidence_scopes_overlap`, `scope_exposure`). Both modules still use `AppendOnlyLedger._writer` / `_reader` (NIT-A2-1). |
| NIT-2: manifest time not recorded | **Closed** | `exposed_at_utc` is written. A retry keeps the first time, under a file lock with a check before the insert (`exposure.py:266-279`). Probes n2 and n2b are killed. |

## 3. New code audit

- **Timestamped manifests**: The `exposure_id` still excludes the timestamp, so deduplication is unchanged, and a retry returns the original row. The new path weakens no guard.
- **Public scope helpers**: `scope_time` gained `allow_date`, which defaults to the old behaviour. Classification inputs (`frozen`, `data_min`, `captured`, registration time) now reject date-only values, which turns ambiguous input into `HISTORICAL_PASS` and is stricter than before. `evidence_scopes_overlap` keeps the fail-closed rule: it reports disjoint scopes only when both sides list known terms. No new module or shared state was added, and UD-02 still holds.
- **Ordering probe G**: v99 classified before v1 is admitted gives `INDEPENDENT_OOS` (v1 had only been locked, so no data had been seen). v1 classified afterwards gives `HISTORICAL_PASS`. Both are acceptable and conservative.

## 4. Findings

### MINOR-A2-1: Registration time trusts a `created_at_utc` that callers can supply

- **Location**: `evaluation/cohort.py:197`, `:207`. Root cause outside the owned paths: `registry/ledger.py:98` (`_GENERATED_COLUMNS = {"seq_id"}`) lets `insert_record` accept a caller-supplied `created_at_utc`.
- **Problem**: The record proof for MAJOR-1 compares `data_min_event_utc` with `cohorts.created_at_utc`. A cohort row written with `ledger.insert_record("cohorts", {..., "created_at_utc": "2025-05-31T12:00:00Z"})`, bypassing `preregister_cohort`, is classified independent even though it was really recorded in 2026. Reaching this requires deliberately writing a forged row through the generic API rather than the manager, so it is not a major.
- **Reproduction** (probe F, fresh temp ledger, test helper `_cohort`): `F forged created_at via insert_record -> INDEPENDENT_OOS`, `F record_idempotency rows for cohorts: 0`.
- **Required fix**: Take the registration time from `record_idempotency.created_at_utc` for `(table_name='cohorts', idempotency_key=cohort_id)`. The ledger always sets that value with `_utc_now()`, and only `preregister_cohort` writes it. Classify as `HISTORICAL_PASS`, or raise, when the row is missing. Add a test that forges `created_at_utc`.

### NIT-A2-1: Private ledger API

`cohort.py:96`, `:157`, `:246` and `exposure.py:286`, `:355`, `:389` still use `AppendOnlyLedger._writer` / `_reader`. A public read or DDL hook on the ledger would remove the coupling.

## 5. Mutation probe matrix (Attempt 2, 36 probes)

| Group | Probes | Result |
|---|---|---|
| Attempt 1 probes re-targeted | P01–P04, P06, P08–P24 | all KILLED (P01 re-run as `WHEN 0`: 2 failed) |
| MAJOR-1 | M1a unregistered allowed, M1b drop `registered <= minimum` | KILLED |
| MAJOR-2 | M2 ignore prior use; M2b–M2d ignore admissions / verdicts / runs; M2e treat every scope as overlapping | KILLED |
| Minors | m1 lazy triggers, m2 default campaign, m4/m4b/m4c drop the evaluation cutoff | KILLED |
| NIT-2 | n2 drop manifest timestamp, n2b re-insert on retry | KILLED |

## 6. History (Attempt 1, review commit `0ac9495`, implementation `43ee19a`)

FAIL: 0 blocker, 2 major, 4 minor, 2 nit. MAJOR-1 was that an unregistered or late-locked cohort could be classified `INDEPENDENT_OOS`. MAJOR-2 was that a new `cohort_id` on the same `evidence_scope` as an admitted and classified cohort stayed `INDEPENDENT_OOS`. The minors were lazy triggers, the `"default"` campaign fallback, three untested guards and stale `human_direction`. The nits were private API use and the missing manifest time. Gates were green and 21 of 24 mutation probes were killed. All findings are dispositioned in §2.

## 7. Disposition

PASS: blocker_count 0 and major_count 0. The attestation is issued for `9e2e1a7`. MINOR-A2-1 and NIT-A2-1 are recommended follow-ups and do not block merge.
