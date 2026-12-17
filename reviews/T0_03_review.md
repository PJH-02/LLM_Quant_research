---
task_id: T0_03
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# Independent 3rd-Family Adversarial Code Audit — `T0_03` (Attempt 3)

## 1. Audit Scope & Target Commit

- **Task**: `T0_03` — Append-Only SQLite 원장 및 Windows `msvcrt` 파일 락
- **Implementation**: Attempt 3 escalated implementation (`codex` / `openai`) at commit `7b781449acc7540dd7c90d4031485c953421efa4` on branch `PJH/t0-03-ledger`
- **Reviewer**: Independent 3rd-family auditor (`google` / `antigravity` / `gemini-4-neon`, effort `high`)
- **Runtime Audited**: Python `3.12.2`, SQLite `3.43.1`, Windows 11 (PowerShell 5.1, `PYTHONUTF8=1`)
- **Pre-Audit Workspace Check**:
  - `git rev-parse HEAD` == `7b781449acc7540dd7c90d4031485c953421efa4`
  - `git status --porcelain` == empty (clean)
  - `git diff --name-only main...HEAD`:
    - `core/file_lock.py`
    - `registry/ledger.py`
    - `registry/migrations/001_init.sql`
    - `reviews/T0_03_review.md`
    - `tests/unit/test_ledger.py`

## 2. Findings Summary

- **BLOCKER**: `0`
- **MAJOR**: `0`
- **Verdict**: **`PASS`**

All three BLOCKERs and two MAJORs from Review 2 (`8c3f7e2`) are closed cleanly across both direct SQLite SQL (`isolation_level=None`, default `recursive_triggers=0`) and the Python `AppendOnlyLedger` API, with zero regressions against Review 1 baseline invariants or the shared `budget_reservations` DDL contract.

### Non-Blocking Nuances Noted

1. **Existing Pre-Fix DB vs. Fresh Schema (`MAJOR 2`)**: `registry/migrations/001_init.sql` creates tables with `CREATE TABLE IF NOT EXISTS wq_checks (...)` and triggers with `CREATE TRIGGER IF NOT EXISTS ...`. Re-running `initialize()` on a pre-Attempt-3 database will install the three new triggers (`trg_mandates_zone_update_guard`, `trg_wq_checks_nul_guard`, `trg_verdicts_nul_guard`), but SQLite does not alter an already-created `wq_checks` table's `CHECK` constraint in place. Because `T0_03` is pre-merge initial DDL (`001_init.sql`, not yet on `main`), no production ledger exists under the Attempt 2 schema; every fresh database receives the updated `wq_checks` `CHECK` constraint cleanly.
2. **`cards` Frozen Column Set**: `trg_cards_identity_immutable` (`registry/migrations/001_init.sql:782-791`) freezes the 8 core identity/refinement-cap columns (`seq_id`, `card_id`, `version`, `root_id`, `campaign_id`, `spec_hash`, `is_refinement`, `created_at_utc`) plus all `rowid`/`_rowid_`/`oid` aliases via unqualified `BEFORE UPDATE`. Metadata columns such as `silo` and `lifecycle_state` remain mutable on `UPDATE` (consistent with Review 2 and `T0_03` spec §4.2).

---

## 3. Disposition of Review 2 Findings (3 BLOCKERs + 2 MAJORs)

### BLOCKER 1 — Mandate Zone Reassignment on `UPDATE` (**CLOSED**)

- **Fix Reviewed**: `registry/migrations/001_init.sql:770-773` adds `trg_mandates_zone_update_guard BEFORE UPDATE ON mandates` aborting with `zone_mismatch` whenever `NEW.zone IS NOT NULL AND NEW.zone IS NOT (SELECT zone FROM ledger_identity WHERE singleton = 1)`.
- **Independent Adversarial Probe Results** (fresh Zone A ledger, direct SQL `isolation_level=None`, `recursive_triggers=0`):
  - `UPDATE mandates SET zone='ZONE_B' WHERE mandate_id='m1'` → rejected (`sqlite3.IntegrityError: zone_mismatch`).
  - `UPDATE OR REPLACE mandates SET zone='ZONE_B' WHERE mandate_id='m1'` → rejected (`zone_mismatch`).
  - `INSERT INTO mandates (seq_id, ...) VALUES (..., 'ZONE_A', ...) ON CONFLICT(seq_id) DO UPDATE SET zone='ZONE_B'` → rejected (`zone_mismatch`).
  - `INSERT OR REPLACE INTO mandates (seq_id, ...) VALUES (..., 'ZONE_B', ...)` → rejected (`zone_mismatch`).
  - Original row verified unchanged (`zone == 'ZONE_A'`).
  - Nullable mandate behavior preserved: `UPDATE mandates SET zone=NULL` succeeded, subsequent `UPDATE mandates SET zone='ZONE_B'` from `NULL` was rejected (`zone_mismatch`), restoring `zone='ZONE_A'` succeeded, and `insert_record("mandates", {..., "zone": None})` succeeded.

### BLOCKER 2 — Escaped NUL (`\u0000`) Truncation Bypass in `wq_checks` (**CLOSED**)

- **Fix Reviewed**: `registry/migrations/001_init.sql:682-687` adds `trg_wq_checks_nul_guard BEFORE INSERT ON wq_checks` checking `instr(..., char(0)) > 0` and `instr(lower(...), '\u0000') > 0` on both `NEW.checks_json` and `NEW.required_checks_json` (aborting with `wq_check_nul_forbidden`).
- **Independent Adversarial Probe Results** (both direct SQL and `AppendOnlyLedger.insert_record`):
  - **Result bypass**: `'{"A":"PASS\u0000ERROR"}'` with `'["A"]'` → rejected by SQL (`wq_check_nul_forbidden`) and Python API (`ValidationError`).
  - **Key bypass**: `'{"A\u0000B":"PASS"}'` with `'["A"]'` → rejected by SQL (`wq_check_nul_forbidden`) and Python API (`ValidationError`).
  - **Required-name bypass**: `'{"A":"PASS"}'` with `'["A\u0000B"]'` → rejected by SQL (`wq_check_nul_forbidden`) and Python API (`ValidationError`).
  - **Additional edge vectors tested**:
    - Uppercase `\U0000` (`'{"A":"PASS\U0000ERROR"}'`) → rejected (`wq_check_nul_forbidden`).
    - Matched key+required with NUL (`{"A\x00B": "PASS"}` + `["A\x00B"]`) → rejected by both SQL and Python API (`wq_check_nul_forbidden`).
    - JSON5 escapes `\x00` and `\0` → rejected (`json_valid=0` in SQLite 3.43.1 and `wq_submittable_requires_all_official_checks_pass`).
    - Raw NUL trailing bytes (`'{"A":"PASS"}\0'`, `'["A"]\0'`) and BLOB smuggling (`b'{"A":"PASS\\u0000ERROR"}'`, `b'{"A":"PASS"}\x00{"B":"FAIL"}'`) → rejected (`wq_check_nul_forbidden`).
    - Duplicate-key JSON strings (`'{"A":"FAIL","A":"PASS"}'`, `'{"A":"PASS","A":"FAIL"}'`) → rejected by both SQL and Python API (`wq_submittable_requires_all_official_checks_pass`).
    - NUL guards also fire on `SUBMISSION_CHECKED` and `METRIC_CHECKED` rows (`wq_check_nul_forbidden`).
  - **Positive control**: Valid official all-`PASS` row (`{"A": "PASS"}`, `["A"]`, `source="OFFICIAL"`, `account_role="research_consultant"`, `status="SUBMITTABLE"`) succeeded on both direct SQL and Python API.

### BLOCKER 3 — Escaped NUL (`\u0000`) Truncation Bypass in `verdicts.failure_tags_json` (**CLOSED**)

- **Fix Reviewed**: `registry/migrations/001_init.sql:756-760` adds `trg_verdicts_nul_guard BEFORE INSERT ON verdicts` rejecting `char(0)` and `'\u0000'` in `failure_tags_json` as well as `char(0)` in `refutation_evidence_ref` (aborting with `verdict_evidence_nul_forbidden`).
- **Independent Adversarial Probe Results** (`INCONCLUSIVE + REJECT`):
  - `["INSUFFICIENT_EVIDENCE\u0000OTHER"]` and `["ECONOMIC_THRESHOLD_NOT_MET\u0000OTHER"]` → rejected by direct SQL (`verdict_evidence_nul_forbidden`) and Python API (`ValidationError` for both list and JSON string inputs).
  - Additional vectors: `\U0000`, JSON5 `\x00`, raw trailing `\0`, BLOB `b'["INSUFFICIENT_EVIDENCE\\u0000OTHER"]'`, and valid tag paired with NUL extra tag (`["INSUFFICIENT_EVIDENCE", "OTHER\x00X"]`) → all rejected (`verdict_evidence_nul_forbidden` / `verdict_evidence_tags_invalid`).
  - **Positive control**: Exact `["INSUFFICIENT_EVIDENCE"]` and `["ECONOMIC_THRESHOLD_NOT_MET"]` (with `refutation_evidence_ref = NULL`) succeeded via both direct SQL and Python API.

### MAJOR 1 — Handle Invalidation After Zone Identity Check Failure (**CLOSED**)

- **Fix Reviewed**: `registry/ledger.py:376-383` clears `self._columns = {}` inside `_verify_identity` before raising `ZoneAccessDeniedError`. Additionally, `_require_initialized()` (`registry/ledger.py:427-431`) returns a local snapshot of `self._columns` so concurrent invalidation cannot trigger a `KeyError` before `_reader()`/`_writer()` re-checks initialization.
- **Independent Adversarial Probe Results**:
  - Created separate initialized Zone A (`neutral_a.sqlite`) and Zone B (`neutral_b.sqlite`) ledgers for each of 6 operations (`query_events`, `query_events(table="process_stats_view")`, `get_card_refinement_count`, `append_event`, `insert_record`, `append_wq_manual_submit`).
  - Swapped Zone B's file onto Zone A's path: every single operation raised `ZoneAccessDeniedError("zone_mismatch")` without modifying a single byte of the swapped file.
  - Restored Zone A's original file: all 6 subsequent operations on the invalidated handle raised `RuntimeError("... is not initialized; call initialize()")`.
  - After explicit `a.initialize()`, reading restored `["evt-1"]` cleanly.

### MAJOR 2 — `SUBMISSION_CHECKED` Intermediate Snapshot Alignment (`WQCheckSnapshot`) (**CLOSED**)

- **Fix Reviewed**:
  - `registry/ledger.py:310-312` removes the extra `_OFFICIAL_WQ_STATES` non-empty `required_checks` rejection and delegates directly to `WQCheckSnapshot.model_validate(...)`.
  - `registry/migrations/001_init.sql:508-515` removes `AND json_array_length(required_checks_json) > 0` from the `wq_checks` table `CHECK` constraint while retaining `account_role IS NOT NULL AND account_role IS 'research_consultant' AND source IS 'OFFICIAL'` for both `SUBMISSION_CHECKED` and `SUBMITTABLE`, and keeping `json_array_length(NEW.required_checks_json) = 0` + all-`PASS` strictness in `trg_wq_checks_submittable_guard` (`lines 667-680`) for `SUBMITTABLE`.
- **Independent Adversarial Probe Results**:
  - `WQCheckSnapshot`, `AppendOnlyLedger.insert_record`, and fresh-schema direct SQL all accepted `status="SUBMISSION_CHECKED"` with `required_checks=[]` (tested with `{"A": "PASS"}`, `{}`, `{"A": "FAIL"}`, and `{"A": "PENDING"}`).
  - Both direct SQL and Python API still rejected `SUBMISSION_CHECKED` with `source="FALLBACK"`, `source="UNVERIFIED"`, `account_role="pool"`, `account_role=None`, invalid result `"BOGUS"`, blank check key `" "`, and blank required check name `" "`.
  - Both direct SQL and Python API still rejected `SUBMITTABLE` with `required_checks=[]` or any non-`PASS` result (`"PENDING"`).

---

## 4. Disposition of Baseline Attempt 1 Invariants & Cross-Task Contracts

- **`events` `WITHOUT ROWID` & Append-Only Triggers**: `PRAGMA table_list` confirmed `events.wr == 1`. All 12 append-only tables (`events`, `runs`, `trials`, `verdicts`, `scope_verdicts`, `exposures`, `lessons`, `map_cells_history`, `budget_reservations`, `wq_checks`, `wq_submission_history`, `prompt_jobs`) plus bookkeeping tables (`schema_migrations`, `ledger_identity`, `record_idempotency`) enforce `BEFORE UPDATE`, `BEFORE DELETE`, and `BEFORE INSERT` (`*_no_replace`) triggers blocking `rowid`/`_rowid_`/`oid` replacement.
- **`cards` Identity Immutability**: Direct SQL probes confirmed `seq_id`, `rowid`, `_rowid_`, `oid`, `card_id`, `version`, `root_id`, `campaign_id`, `spec_hash`, `is_refinement`, and `created_at_utc` reject updates with `append_only_table_mutation_forbidden`, while `UPDATE cards SET lifecycle_state = 'TRIAGED'` succeeds.
- **Lexical Path Rejection Before `Path.resolve()`**: Monkeypatching `Path.resolve` to unconditionally fail confirmed all 10 tested UNC (`\\server\share\...`, `//server/share/...`), Windows device (`\\?\...`, `\\.\...`, `\\?\UNC\...`), cloud-sync (`Google Drive`, `OneDrive`, `Dropbox`, `G:\내 드라이브\...`), and wrong-zone (`zone_b`) paths are rejected lexically before `Path.resolve()` runs.
- **Cross-Process Windows `msvcrt` Lock Contention**: Spawned an independent Python subprocess holding `exclusive_file_lock` on a sidecar `.lock` file; parent acquisition timed out after `0.250s` (`TimeoutError`, `timeout_sec=0.25`) and acquired cleanly after child exit. No mock or silent exception swallow exists in `core/file_lock.py`.
- **Shared `budget_reservations` DDL Contract (`P0_DAY1_FOUNDATION.md` §3.1)**: Extracted `CREATE TABLE IF NOT EXISTS budget_reservations (...)` through the final `END;` of `trg_budget_reservations_no_delete` (including `trg_budget_reservations_no_update`) from both `registry/migrations/001_init.sql:427-457` and `git show main:core/budget.py`. Confirmed **100% byte-identical** (`sha256=2344b8260274c6a019767d65d23405ba6a9672480980d4b1047273d911c9535f`).
- **Forbidden Patterns & Imports Audit**: Scanned all 4 T0_03 owned files (`core/file_lock.py`, `registry/ledger.py`, `registry/migrations/001_init.sql`, `tests/unit/test_ledger.py`); confirmed zero occurrences of `submit_alpha`, `ALPHA_UNSEAL`, silent `except ...: pass`, or mock/stub fallbacks.

---

## 5. Mandatory Verification Command Outputs

All commands were executed in PowerShell 5.1 with `$env:PYTHONUTF8 = "1"`:

1. **`uv run pytest tests/unit/test_ledger.py -q`** (exit code `0`):
   ```text
   ........................................................................ [ 43%]
   ........................................................................ [ 86%]
   .......................                                                  [100%]
   167 passed in 28.62s
   ```

2. **`uv run mypy --strict core/file_lock.py registry/ledger.py tests/unit/test_ledger.py`** (exit code `0`):
   ```text
   Success: no issues found in 3 source files
   ```

3. **`uv run python tools/dev_gate.py --task T0_03`** (exit code `0`):
   ```text
   [ OK ] 1. validate_dag
   [ OK ] 2. owned_paths boundary
   [ OK ] 3a. ruff check
   [ OK ] 3b. ruff format --check
   [ OK ] 4. mypy
   [ OK ] 5. forbidden path/import AST audit
   [ OK ] 6. external repos clean
   [ OK ] 7. acceptance / invariant tests
   GATE PASSED
   ```
