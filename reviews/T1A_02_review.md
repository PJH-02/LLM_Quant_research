---
task_id: T1A_02
commit_sha: c681f67a3b1315ac2938ee615b0b64a7c22f9e75
implementer_family: google
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: FAIL
blocker_count: 0
major_count: 2
---

# Adversarial Code Review: `T1A_02` (Attempt 1)

- **Target Branch / Commit**: `PJH/t1a-02-wq-judge` @ `c681f67a3b1315ac2938ee615b0b64a7c22f9e75`
- **Implementer**: `antigravity / gemini-4-hydrogen` (`google`)
- **Reviewer**: `claude / claude-opus-5-5` (`anthropic`, effort `high`)
- **Overall Assessment**: **FAIL**. The router, the Zone C mirror, the SQLite trigger compatibility and the manual-submit CLI are solid, and every mandatory gate passes. But real probes found **two fail-open paths in `evaluate_tier2_submission_checks` that let a payload with a `FAIL`, `PENDING`, `UNVERIFIED` or submit-only check be judged `SUBMITTABLE`**. That breaks UD-04 (`PENDING`/unconfirmed results are never `SUBMITTABLE`) and the brief's rule that a malformed payload must never become `SUBMITTABLE`. Because the loss happens before persistence, the ledger's `trg_wq_checks_submittable_guard` cannot catch it.

---

## 1. Workspace Hygiene and Scope

- `git rev-parse HEAD` = `c681f67a3b1315ac2938ee615b0b64a7c22f9e75` (exact match).
- `git status --porcelain` was empty before the review.
- `git diff --name-only main...HEAD` lists exactly the 6 `owned_paths`: `silos/worldquant/{__init__,account_router,judge,ledger_mirror,manual_submit_cli}.py` and `tests/unit/test_wq_judge.py`.
- `git grep -i -E "submit_alpha|requests|urllib|httpx|/submit|WqbApiClient|nosubmit" -- silos/worldquant` returned no matches (exit 1). There is no BRAIN HTTP or submission path in the silo.

## 2. Mandatory Verification Commands (observed)

All run with `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1`:

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_wq_judge.py -q` | `12 passed in 2.76s`, exit `0` |
| `uv run mypy --strict silos/worldquant/ tests/unit/test_wq_judge.py` | `Success: no issues found in 6 source files`, exit `0` |
| `uv run python tools/dev_gate.py --task T1A_02` | all 8 stages `[ OK ]` (DAG, owned_paths, ruff check, ruff format, mypy, forbidden AST audit, external repos clean, acceptance tests), `GATE PASSED`, exit `0` |

A green gate does not cover the defects below: the 12 tests never send duplicate check names, a non-boolean `submit_only` flag, or a `requires_submit_only_check` signal.

---

## 3. Findings

### MAJOR-1: Duplicate check names erase `FAIL`/`PENDING`/`UNVERIFIED` and yield `SUBMITTABLE` (fail-open)

- **Location**: `silos/worldquant/judge.py:173` (`parsed_checks[name] = norm_res`), and the decision chain at `judge.py:326-344`, which reads only `parsed_checks.values()`.
- **Defect**: `_extract_checks` stores results in a dict keyed by check name, so a later entry with the same `name` silently overwrites an earlier one. The state decision then sees only the last result. `check_details` still lists both entries, but nothing uses it for the state.
- **Probe evidence** (real calls; `required_checks=["A","B"]`, role `research_consultant`):
  - `[A:PASS, B:FAIL, B:PASS]` → `SUBMITTABLE`, source `OFFICIAL`
  - `[A:PASS, B:PENDING, B:PASS]` → `SUBMITTABLE`, source `OFFICIAL`
  - `[A:PASS, B:UNVERIFIED, B:PASS]` → `SUBMITTABLE`, source `OFFICIAL`
- **Impact**: The `WQCheckSnapshot` and the persisted `wq_checks.checks_json` hold only `{"A":"PASS","B":"PASS"}`. Both the Pydantic `SUBMITTABLE` validator and the SQLite `trg_wq_checks_submittable_guard` therefore accept the row, and a `PENDING` or `FAIL` result is laundered into a durable `SUBMITTABLE` record. This violates UD-04 / 03 §7 ("누락/오류/미확인 상태는 pass 아님") and the brief's rule that a malformed payload must never become `SUBMITTABLE`. (The correlation variant `[SELF_CORRELATION:FAIL, SELF_CORRELATION:PASS]` happens to stay `CORR_BLOCKED`, because the correlation flag is computed per entry, but the generic path is open.)
- **Required fix**: Treat a repeated check name (list form) as a malformed payload and return `CHECK_UNVERIFIED`. As a weaker alternative, merge duplicates by worst result (`ERROR` > `PENDING` > `FAIL` > `UNVERIFIED` > `PASS`). Add a regression test covering FAIL→PASS, PENDING→PASS and UNVERIFIED→PASS duplicates.

### MAJOR-2: Submit-only signals other than a literal `submit_only: True` are ignored, so the check counts as `PASS` (fail-open)

- **Location**: `silos/worldquant/judge.py:154` (`submit_only = bool(item.get("submit_only") is True)`), and the absence of any handling of `requires_submit_only_check` anywhere in `judge.py`.
- **Defect**:
  1. Only the exact boolean `True` is recognized. A truthy but non-boolean flag (`"true"`, `1`) is ignored, and the check is then judged on its `result`.
  2. The spec docstring (T1A_02 §4.2) and the review brief both name `requires_submit_only_check → UNVERIFIABLE_WITHOUT_SUBMIT`. The implementation does not recognize this signal at all, at the top level or per check.
- **Probe evidence**:
  - `[A:PASS, B:PASS submit_only="true"]` → `SUBMITTABLE`
  - `[A:PASS, B:PASS submit_only=1]` → `SUBMITTABLE`
  - `{checks:[A:PASS, B:PASS], requires_submit_only_check: True}` → `SUBMITTABLE`
- **Impact**: A check that can only be decided by submitting (06 §8.2) is promoted to `SUBMITTABLE` whenever the upstream adapter's flag isn't exactly a Python `True`. A signal that is present but not understood should fail closed.
- **Required fix**: When `submit_only` is present and not exactly `False`/`None`, treat it as submit-only, or treat a non-boolean value as malformed (`CHECK_UNVERIFIED`). Also honor `requires_submit_only_check` (a top-level flag and/or a per-check key) as `UNVERIFIABLE_WITHOUT_SUBMIT`. Add regression tests for all three probes.

### MINOR-1: Non-finite platform `value`/`limit` (or NaN `self_corr` on the `None`-response path) makes the result impossible to persist

- **Location**: `judge.py:175-178` copies `item["value"]` and `item["limit"]` into `report_summary.check_details` without checking them. `judge.py:289-293` puts the raw `self_corr`/`prod_corr` into `report_summary` on the `check_response is None` branch, while the main branch sanitizes them with `_finite_float_or_none`.
- **Probe**: `[A:PASS value=NaN, B:PASS]` → the judge returns `SUBMITTABLE`, then `WQZoneCLedgerMirror.record_evaluation` raises `ValueError: Out of range float values are not JSON compliant: nan`. `evaluate(None, self_corr=NaN)` → `record_evaluation` raises the same error.
- **Assessment**: This fails loudly, not silently, so it is not fail-open. But the judge produces a `SUBMITTABLE` result that cannot be recorded. Recommend treating a non-finite `value`/`limit` as malformed (`CHECK_UNVERIFIED`), or recording it as a string marker, and sanitizing `self_corr`/`prod_corr` on the `None` branch too.

### MINOR-2: `record_evaluation` does not check that `WQEvaluationResult` is internally consistent

- **Location**: `ledger_mirror.py:50-118`.
- **Probe**: `dataclasses.replace(<CHECKS_PENDING result>, lifecycle_state=SUBMITTABLE)` was recorded without error. The `wq_checks` row says `CHECKS_PENDING`, while the `WQ_EVALUATION` event payload says `lifecycle_state: SUBMITTABLE`.
- **Recommendation**: Assert `result.lifecycle_state is snap.status`, `result.account_alias == snap.account`, `result.checked_at_utc == snap.checked_at` and `result.alpha_id == snap.alpha_id` before writing (defense in depth, because `WQEvaluationResult` is a public dataclass).

### MINOR-3: `CORR_TOO_HIGH` is recognized only as a check *name*, not as a *result* string

- **Location**: `judge.py:28` and `judge.py:153-168`.
- **Probe**: `{name: "SELF_CORRELATION", result: "CORR_TOO_HIGH"}` → `CHECK_UNVERIFIED` (treated as an unrecognized result, so `ERROR`), not `CORR_BLOCKED`. This fails closed, but the spec maps `CORR_TOO_HIGH → CORR_BLOCKED`, so the reason for the failure is mislabeled.

### MINOR-4: Top-level `corr_blocked_ids` are attached even when no correlation check failed

- **Location**: `judge.py:228-236`.
- **Probe**: a clean all-PASS response carrying `corr_blocked_ids: ["zz"]` → `SUBMITTABLE` with `corr_blocked_ids=("zz",)`. Downstream code that treats a non-empty `corr_blocked_ids` as a block signal could misread this. Recommend attaching the IDs only when the state is `CORR_BLOCKED`, or rejecting the inconsistency as malformed.

### MINOR-5: Tier-1 hard-codes a `Sharpe <= 0 or Fitness <= 0` cutoff and ignores PENDING/unknown Tier-1 check results

- **Location**: `judge.py:101-107` and `judge.py:90-99`.
- **Assessment**: 03 §7 and 06 §8.2 say not to hard-code numeric thresholds. The `0` cutoff is undocumented in the T1A_02 spec. Probes also show that Tier-1 `checks` containing `PENDING` or `WARNING` still yield `METRIC_CHECKED`. Tier-1 is not a `SUBMITTABLE` path, and Tier-2 re-checks everything, so this is MINOR. Recommend taking the cutoff from policy or the platform response, and making non-PASS/FAIL Tier-1 check results fail closed.

### NIT-1: The manual-submit CLI's default `--zones-config` is relative to the working directory

- `manual_submit_cli.py:233` `Path("policies/zones.yaml")`. Running `python -m silos.worldquant.manual_submit_cli record ...` from a directory other than the repo root fails with `FileNotFoundError: policies\zones.yaml` (verified). Resolve it relative to the repository or package root.

### NIT-2: CLI input errors surface as tracebacks, and the account alias is not validated

- Running with `--alpha-id " "` prints a `ValueError` traceback and exits `1`. Running with `--account not_configured` is accepted and written (`exit 0`). Both are fail-safe for UD-04, because the record is only a human claim. Consider `parser.error(...)` for a clean exit `2`, and optionally a check against `policies/wq_accounts.yaml`.

### NIT-3: Case and whitespace normalization of result strings

- `result="pass "` and `result="Pass"` are normalized to `PASS` (`.strip().upper()`). This is acceptable, but stricter parsing (an exact platform vocabulary) would be more in keeping with the fail-closed design.

---

## 4. Verified Correct (no findings)

- **Router (`account_router.py`)**:
  - `AccountRoleError` subclasses `PermissionError` (verified).
  - `pick_tier1_sim_account` considers both `standard` and `research_consultant` accounts. It returned `wq_rc_main` (400) before `wq_std_worker_1` (200), and switched to the standard account after 250 slots of usage. It rejects an unmatched region or delay (`PolicyViolationError`), a blank region, and a `bool` or negative delay (`ValueError`). It raises `BudgetExceededError` when per-account quotas are exhausted, when the quota is 0, or when the global `WQ_SIM` throttle is active.
  - `pick_tier2_check_account` returns only an account with `role == research_consultant` and `tier2_check_enabled`, and raises `AccountRoleError` for an RC account with tier-2 disabled or for a region with no eligible account.
  - `assert_tier2_allowed` rejects a standard alias, a disabled RC alias, an unknown alias and a case-spoofed alias (`WQ_RC_MAIN`).
  - YAML validation rejects a mis-cased role, a non-boolean flag, a negative quota, empty regions, and a standard account with `tier2_check_enabled=True`.
  - Note: per-account quota is tracked in memory, because `core/budget.py` has no per-account dimension. This is acceptable for this task's scope.
- **Judge role gate**: `standard`, `Research_Consultant`, `" research_consultant"`, `"research_consultant "`, `""` and `None` all raise `AccountRoleError`.
- **Judge fail-closed baseline**: `None`, `checks=[]`, missing or non-list checks, a non-dict item, a blank name, `ERROR`, `WARNING`/`UNKNOWN`/`""`/`None`/`1`/`True` results, `UNVERIFIED`, a required check missing from the response, and no `required_checks` all → `CHECK_UNVERIFIED`. `is_summary_fallback=True` with all six PASS → `CHECK_UNVERIFIED` with source `FALLBACK`.
- **Judge precedence**: `ERROR+PENDING` → `CHECK_UNVERIFIED`; `PENDING+FAIL` → `CHECKS_PENDING`; `submit_only(True)+PASS` → `UNVERIFIABLE_WITHOUT_SUBMIT`; `submit_only+PENDING` → `CHECKS_PENDING`; `corr FAIL + other FAIL` → `CORR_BLOCKED`; a correlation FAIL keeps `blocked_ids` (`('p1','p2')`); a non-correlation FAIL → `CHECKS_FAIL`; a clean pass binds `(account_alias, checked_at_utc)` on the snapshot. There is no `0.7` (or any correlation cutoff) in `judge.py`; the platform's `value` and `limit` are kept in `check_details`.
- **Tier-1**: `None`, NaN, ±Inf, `bool` and `str` values for each of Sharpe, Turnover, Return, Fitness and Drawdown all → `CHECKS_FAIL`.
- **Ledger mirror (real `AppendOnlyLedger` built from `001_init.sql`)**:
  - Zone A, Zone B and non-ledger objects are refused at construction (`ZoneAccessDeniedError` / `TypeError`).
  - `record_evaluation` succeeded for every outcome (`SUBMITTABLE`, `CHECKS_FAIL`, `CHECKS_PENDING`, `CHECK_UNVERIFIED` (ERROR, `None`, fallback), `CORR_BLOCKED`, `UNVERIFIABLE_WITHOUT_SUBMIT`), and the row status matched each time.
  - Negative or `bool` `cost_calls` are rejected.
  - `record_manual_submission` writes `SUBMITTED/MANUAL/HUMAN/USER_REPORTED`, and `PLATFORM_CONFIRMED` with the flag (the exact schema enum); blank inputs are rejected.
  - `record_reward` rejects NaN, Inf, negative, `bool` and `str` amounts.
  - Direct `UPDATE`/`DELETE` on `wq_checks`, `wq_submission_history` and `events` are blocked by the append-only triggers.
- **CLI (real subprocess, `-W error::RuntimeWarning`)**:
  - `record --alpha-id cli_a1 --account wq_rc_main` → exit `0`, with a `USER_REPORTED` row.
  - Adding `--platform-confirmed` → exit `0`, with a `PLATFORM_CONFIRMED` row.
  - Each run also wrote a `WQ_MANUAL_SUBMISSION` event.
  - `--ledger-db` pointing at the Zone A ledger, or at a path outside Zone C → `ZoneAccessDeniedError`, exit `1`, nothing written.
  - A missing `--account` → argparse exit `2`.
  - No `RuntimeWarning`. The lazy `__getattr__` exports in `__init__.py` resolve correctly.

## 5. Required for Attempt 2

1. Fix MAJOR-1 and MAJOR-2 in `silos/worldquant/judge.py`, with regression tests in `tests/unit/test_wq_judge.py`.
2. Fixing MINOR-1 and MINOR-2 is strongly recommended in the same pass (low effort, closes the persistence and consistency gaps).
3. Re-run `pytest`, `mypy --strict` and `tools/dev_gate.py --task T1A_02`.

No attestation is issued for this attempt.
