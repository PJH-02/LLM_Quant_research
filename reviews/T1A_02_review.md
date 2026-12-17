---
task_id: T1A_02
commit_sha: 60f950aeaf34f5822b60c2817f1d35f8bb41b61f
implementer_family: google
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
---

# Adversarial Code Re-Review: `T1A_02` (Attempt 2)

- **Target Branch / Commit**: `PJH/t1a-02-wq-judge` @ `60f950aeaf34f5822b60c2817f1d35f8bb41b61f`
- **Prior review**: attempt 1 @ `8c26a9a624d18d5891cc7b74c23e5c94dbd4847f` (FAIL, 2 MAJOR)
- **Implementer**: `antigravity / gemini-4-hydrogen` (`google`)
- **Reviewer**: `claude / claude-opus-5-5` (`anthropic`, effort `high`)
- **Run ID**: `run_2b672e09374d`
- **Overall Assessment**: **PASS**. Both attempt-1 MAJOR fail-open paths are closed, and real probes confirm this. In none of more than 60 adversarial Tier-2 payloads did a `FAIL`, `PENDING`, `ERROR`, `UNVERIFIED`, submit-only or malformed signal produce `SUBMITTABLE`. MINOR-1 through MINOR-5 and NIT-1 are resolved. The issues that remain are MINOR or NIT, and none is a fail-open path to `SUBMITTABLE` (see §3).

---

## 1. Workspace Hygiene and Scope

- `git rev-parse HEAD` = `60f950aeaf34f5822b60c2817f1d35f8bb41b61f`; `git status --porcelain` was empty before the review.
- `git diff --stat 8c26a9a 60f950a` touches only owned paths: `silos/worldquant/{judge,ledger_mirror,manual_submit_cli}.py` and `tests/unit/test_wq_judge.py`.
- `grep -rniE "submit_alpha|requests|urllib|httpx|/submit|WqbApiClient|nosubmit|aiohttp|socket" silos/worldquant` returned no matches (exit 1), so the silo has no BRAIN HTTP or submit path.
- All probes ran from `$env:TEMP\t1a02_probe` against a real `AppendOnlyLedger` (Zone C, built from `001_init.sql`) and were deleted afterwards.

## 2. Mandatory Verification Commands (observed)

All run with `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1`:

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_wq_judge.py -q` | `19 passed in 3.38s`, exit `0` |
| `uv run mypy --strict silos/worldquant/ tests/unit/test_wq_judge.py` | `Success: no issues found in 6 source files`, exit `0` |
| `uv run python tools/dev_gate.py --task T1A_02` | all 8 stages `[ OK ]` (validate_dag, owned_paths, ruff check, ruff format, mypy, forbidden AST audit, external repos clean, acceptance tests), `GATE PASSED`, exit `0` |

---

## 3. Re-Audit of Attempt-1 Findings (probe evidence)

`required_checks=["A","B"]` and role `research_consultant` unless noted.

### MAJOR-1 (duplicate check names): **RESOLVED**
`judge.py:171-173` now marks a repeated exact name as malformed, and `parsed_checks` keeps the first value instead of overwriting.
- `[A:PASS, B:FAIL, B:PASS]` → `CHECK_UNVERIFIED` / `UNVERIFIED`
- `[A:PASS, B:PENDING, B:PASS]` → `CHECK_UNVERIFIED`
- `[A:PASS, B:UNVERIFIED, B:PASS]` → `CHECK_UNVERIFIED`
- `[A:PASS, B:PASS, B:PASS]` → `CHECK_UNVERIFIED`
- `[SELF_CORRELATION:FAIL, SELF_CORRELATION:PASS]` → `CHECK_UNVERIFIED`
- Case and whitespace variants: `[A:PASS, B:FAIL, "b":PASS]` → `CHECKS_FAIL`; `[A:PASS, B:PENDING, " b ":PASS]` → `CHECKS_PENDING`; `[A:PASS, " B ":PASS]` → `CHECK_UNVERIFIED` (the exact required name is missing). No entry is erased, and every non-PASS variant blocks `SUBMITTABLE`. See MINOR-A for the all-PASS variant case.

### MAJOR-2 (`submit_only` / `requires_submit_only_check`): **RESOLVED**
`_parse_optional_bool_flag` (`judge.py:66-72`) accepts only `True` (submit-only) or `None`/`False` (absent). Any other value is malformed and fails closed.
- `submit_only` = `"true"`, `1`, `"false"` or `0` → `CHECK_UNVERIFIED`; `True` → `UNVERIFIABLE_WITHOUT_SUBMIT`; `False` or `None` → `SUBMITTABLE` (correct)
- Top-level `requires_submit_only_check=True` → `UNVERIFIABLE_WITHOUT_SUBMIT`; `"true"` or `1` → `CHECK_UNVERIFIED`
- Per-check `requires_submit_only_check=True` → `UNVERIFIABLE_WITHOUT_SUBMIT`; `"true"` or `1` → `CHECK_UNVERIFIED`
- Precedence: `ERROR + submit_only` → `CHECK_UNVERIFIED`; `PENDING + submit_only` → `CHECKS_PENDING`; `PENDING + top-level flag` → `CHECKS_PENDING`; `ERROR + top-level flag` → `CHECK_UNVERIFIED`; `FAIL + submit_only` → `UNVERIFIABLE_WITHOUT_SUBMIT`. All follow the spec §4.2 order.
- Dict-form `checks` with the top-level flag → `UNVERIFIABLE_WITHOUT_SUBMIT`.

### MINOR-1 (non-finite values): **RESOLVED** (one residual noted as MINOR-B)
- Scalar `value=NaN`, `limit=Inf`, or `value=-Inf` on a FAIL → `CHECK_UNVERIFIED`, and `record_evaluation` **persisted** it (the stored value is sanitized to `null`).
- `self_corr=NaN` / `prod_corr=Inf` on the main path, and on the `check_response=None` path (`judge.py:336-337`) → sanitized to `None`, then persisted, with no `Out of range float` error.
- Top-level `sharpe=NaN` → sanitized to `None`, then persisted.

### MINOR-2 (tampered `WQEvaluationResult`): **RESOLVED** (defense-in-depth gaps noted as MINOR-C)
`ledger_mirror.py:58-73` now raises `ValueError` for:
- `replace(<CHECKS_PENDING>, lifecycle_state=SUBMITTABLE)`
- a mismatched `alpha_id`
- a mismatched `account_alias`
- a mismatched `checked_at_utc`

### MINOR-3 (`CORR_TOO_HIGH` as a result value): **RESOLVED**
- `{SELF_CORRELATION: CORR_TOO_HIGH, blocked_ids:[p9]}` → `CORR_BLOCKED`, ids `('p9',)`.
- A lowercase `corr_too_high` on `PROD_CORRELATION` → `CORR_BLOCKED`.

### MINOR-4 (contradictory `corr_blocked_ids`): **RESOLVED**
- All-PASS with top-level `corr_blocked_ids:["zz"]` → `CHECK_UNVERIFIED`, ids `()`.
- A correlation FAIL with top-level ids → `CORR_BLOCKED`, ids `('p1','p2')` (merged).

### MINOR-5 (Tier-1): **RESOLVED** (residual noted as MINOR-D)
- Tier-1 `checks` with `PENDING`, `WARNING` or unknown results (list or dict form), a non-collection `checks`, `passed=False` or `passed="true"` → `CHECKS_FAIL`.
- The hard-coded `Sharpe/Fitness <= 0` cutoff is gone (`Sharpe=0`, `Sharpe=-1` → `METRIC_CHECKED`).
- `judge.py` contains no numeric threshold.

### NIT-1 (CLI default `--zones-config`): **RESOLVED**
- `manual_submit_cli.py:18` now resolves the path from the package location.
- The CLI was run with `cwd=$env:TEMP` and `python -W error::RuntimeWarning -m silos.worldquant.manual_submit_cli record --alpha-id cli_tmp_1 --account wq_rc_main --override-root <temp>` → exit `0`, `USER_REPORTED`, written to the temp Zone C DB.
- The same run with `--platform-confirmed` → exit `0`, `PLATFORM_CONFIRMED`.
- Neither run raised a `RuntimeWarning`.

---

## 4. Regression and Baseline Verification

- **Router**:
  - `pick_tier1_sim_account("USA",1)` → `wq_rc_main`; `pick_tier2_check_account("USA")` → `wq_rc_main`; `pick_tier2_check_account("EUR")` → `AccountRoleError`.
  - `assert_tier2_allowed` rejects `wq_std_worker_1`, `WQ_RC_MAIN` and unknown aliases with `AccountRoleError`.
- **Judge role gate**: `standard`, `Research_Consultant`, `" research_consultant"`, `""` and `None` → `AccountRoleError`.
- **Fallback**:
  - `is_summary_fallback=True` with all PASS → `CHECK_UNVERIFIED`, source `FALLBACK`.
  - The truthy string `"false"` also → `FALLBACK` (fail-closed).
- **Append-only** (tables populated with real rows first, then probed with raw `sqlite3`): `UPDATE`, `DELETE` and `INSERT OR REPLACE` on `wq_checks` (1 row), `wq_submission_history` (1 row) and `events` (3 rows) are all blocked with `append_only_table_mutation_forbidden`.
- **Zone isolation** is unchanged since attempt 1 (no diff to the constructor guard), and the unit test `test_ledger_mirror_rejects_zone_a_and_records_evaluation` still passes.

---

## 5. Remaining Findings (non-blocking)

### MINOR-A: Case- and whitespace-variant check names are accepted as distinct checks
- **Location**: `judge.py:171` (duplicate detection compares exact `name`).
- **Probe**: `[A:PASS, B:PASS, "b":PASS]`, `[…, " b ":PASS]` and `[…, "B ":PASS]` each → `SUBMITTABLE`. The snapshot `checks` records `{'A','B','b'}` verbatim.
- **Why MINOR, not MAJOR**: Nothing is overwritten or erased. Every recorded result must be `PASS` for `SUBMITTABLE` (`judge.py:386`), and the same condition is enforced again by the Pydantic validator and `trg_wq_checks_submittable_guard`. Any non-PASS variant blocks (`CHECKS_FAIL`/`CHECKS_PENDING`, as probed above). The outcome matches the spec §4.2 `SUBMITTABLE` condition, so this is not a UD-04 fail-open.
- **Gap vs. the re-review brief**: The orchestrator brief asks for case/whitespace duplicates to go to `CHECK_UNVERIFIED`. Recommend normalizing names (`strip().upper()`) for duplicate detection and treating any collision as malformed. That would also reject the non-canonical names (`" b "`) that are currently persisted.

### MINOR-B: Non-scalar `value`/`limit` containing NaN bypasses sanitization
- **Location**: `judge.py:75-83` (`_sanitize_check_numeric` only inspects scalar numbers).
- **Probe**: `value=[nan]` or `value={"x": nan}` on a PASS check → the judge returns `SUBMITTABLE`, then `record_evaluation` raises `ValueError: Out of range float values are not JSON compliant`. This fails loud and nothing is persisted, but the judge emits an unrecordable `SUBMITTABLE`. Recommend treating any non-scalar (or non-`int`/`float`/`None`) `value`/`limit` as malformed → `CHECK_UNVERIFIED`. (By contrast, `settings` containing NaN is rejected at snapshot construction with a Pydantic `ValidationError`, which also fails loud.)

### MINOR-C: Mirror consistency check covers 4 of 8 fields
- **Location**: `ledger_mirror.py:58-73`.
- **Probe**: all three of these are recorded without error:
  - `replace(<SUBMITTABLE>, corr_blocked_ids=("zz",))` → the `wq_checks.payload_json` and the `WQ_EVALUATION` event carry `corr_blocked_ids:["zz"]` with `status=SUBMITTABLE`.
  - `replace(<CHECKS_PENDING>, report_summary={…, "lifecycle_state": "SUBMITTABLE"})` → the stored `report_summary` contradicts the row status.
  - `replace(<…>, account_role="standard")` → `result.account_role` is ignored. The persisted row uses `snap.account_role` (`research_consultant`), so nothing inconsistent is written.
- The authoritative `status` column cannot be forged, but defense-in-depth should also reject:
  - non-empty `corr_blocked_ids` unless the state is `CORR_BLOCKED`
  - `report_summary["lifecycle_state"] != lifecycle_state.value`
  - `result.account_role != snap.account_role`

### MINOR-D: Tier-1 with no check evidence returns `METRIC_CHECKED`
- **Location**: `judge.py:110-124`.
- **Probe**: Sharpe `-1.2`, Fitness `-1.0` with no `checks` key, `checks=[]` or `checks={}` → `METRIC_CHECKED`.
- Spec §6 makes Tier-1 pass on non-missing metrics *and* "기본 metric check 충족". An absent or empty checks collection is treated as satisfied rather than unverified. Tier-1 is not a submission path, and Tier-2 RC re-verification gates `SUBMITTABLE`, so this is MINOR. Recommend requiring a non-empty all-PASS checks collection (or explicit `passed is True`) for `METRIC_CHECKED`.

### MINOR-E: Flags nested under `is` are ignored when `checks` is read from `is`
- **Location**: `judge.py:143-160`.
- **Probe**: `{"is": {"checks": [A:PASS, B:PASS], "requires_submit_only_check": True}, "required_checks": ["A","B"]}` → `SUBMITTABLE`. When `checks` falls back to `check_response["is"]["checks"]`, the sibling `is.requires_submit_only_check` and `is.corr_blocked_ids` are not read.
- The spec defines these flags only at the top level and per check (per-check flags inside `is.checks` *are* honored), so this concerns an unspecified shape. Still, the parse is asymmetric, and a fail-closed design should either read flags from the same container or reject a nested container that carries unread flags.

### NIT-A: Malformed correlation side-fields are silently ignored
- A top-level `corr_blocked_ids` given as a non-list (`"zz"`), and `blocked_ids` on a *PASS* correlation check, are dropped without marking the payload malformed. All-PASS → `SUBMITTABLE`. This is consistent with the MINOR-4 intent, but fail-closed would flag it.

### NIT-B: Constant `metric_threshold_fail: False` in the Tier-1 report
- `judge.py:134` always emits `False`. This is a dead field now that the cutoff has been removed. Drop it, or wire it to a policy-driven threshold.

### NIT-C (carried from attempt 1, unchanged)
- NIT-2: CLI input errors surface as tracebacks, and `--account` is not validated against `policies/wq_accounts.yaml`. This is fail-safe, because the record is only a human claim.
- NIT-3: Result strings are case- and whitespace-normalized (`"pass "` → `PASS`).

---

## 6. Verdict

**PASS**, with `blocker_count: 0` and `major_count: 0`. In every probed payload, UD-04 / R-28 fail-closed holds, and so do the Q8 Tier-2 RC-only gate, Zone C exclusivity, append-only persistence and the absence of any BRAIN submit path. MINOR-A through MINOR-E and the NITs are recommended follow-ups and do not block merge. Attestation is issued with `tools/review_attest.py`.
