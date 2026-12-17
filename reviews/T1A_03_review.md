---
task_id: T1A_03
commit_sha: e378b7dc8004a6573d9a51ce7f05c10cd8fd49d0
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 1
major_count: 2
---

# T1A_03 Cross-Family Adversarial Code Review (Attempt 1)

- **Task**: `T1A_03` — GenomicWQB W0.5 Headless 0-LLM GA Baseline Runner
- **Reviewed Commit**: `e378b7dc8004a6573d9a51ce7f05c10cd8fd49d0` (`PJH/t1a-03-wq-w05-baseline`)
- **Implementer**: `anthropic` (`claude / claude-sonnet-5-5`)
- **Reviewer**: `google` (`antigravity / gemini-4-neon`, effort `high`)
- **Verdict**: **FAIL** (`1` Blocker, `2` Major, `3` Minor)

---

## 1. Mandatory Verification Commands

All commands ran in PowerShell 5.1 with `$env:PYTHONUTF8 = "1"` and `$env:PYTHONDONTWRITEBYTECODE = "1"`:

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_wq_w05_baseline.py -q` | PASS (`13 passed in 11.73s`) |
| `uv run mypy --strict adapters/genomic_wqb/headless_runner.py silos/worldquant/w05_baseline.py tests/unit/test_wq_w05_baseline.py` | PASS (`Success: no issues found in 3 source files`) |
| `uv run python tools/dev_gate.py --task T1A_03` | PASS (`GATE PASSED`, all 7 checks OK) |

---

## 2. Adversarial Findings

### [BLOCKER-1] Real `GenomicWQB` `WqbApiClient.harvest_alpha` Return Contract Mismatch
- **Location**: `adapters/genomic_wqb/headless_runner.py:82-90`, `adapters/genomic_wqb/headless_runner.py:175-190`, `tests/unit/test_wq_w05_baseline.py:92-98`
- **Root Cause**:
  The pinned real `GenomicWQB/server/wqb_api.py` (`WqbApiClient.harvest_alpha`) returns:
  ```python
  {
      "metrics": {"sharpe": "1.95", "fitness": "1.35", "returns": "0.12", "turnover": "0.28", "drawdown": "0.04", ...},
      "is_status": {"pass": [...], "fail": [...], "error": [...], "pending": [...], "warning": [...]},
  }
  ```
  Two incompatible assumptions in `HeadlessGenomicRunner` break real integration completely:
  1. **String-serialized metrics**: `WqbApiClient.harvest_alpha` stores every metric as a `str` (`metrics[k] = str(isf[k])`), whereas `silos/worldquant/judge.py:_finite_float_or_none` rejects non-`(int, float)` values. Passing `harvest["metrics"]` straight into `evaluate_tier1_metrics` causes **100% of real `harvest_alpha` responses** to fail Tier-1 with `invalid_metrics=['Sharpe', 'Turnover', 'Return', 'Fitness', 'Drawdown']` and never reach Tier-2.
  2. **Nested check buckets (`is_status["fail"]`)**: `_failed_check_names(harvest)` only reads top-level `harvest.get("fail")` and ignores `harvest.get("is_status", {}).get("fail")` (as well as `is_status["error"]` and `is_status["pending"]`). If metrics are numeric floats, a real failure in `is_status["fail"]` (e.g., `HIGH_TURNOVER`) is missed entirely (`failed_checks=[]`), falsely advancing to `METRIC_CHECKED` and spending a Tier-2 RC slot.
- **Empirical Probe Evidence**:
  - Real `WqbApiClient.harvest_alpha` shape (`str` metrics, empty `is_status["fail"]`):
    `tier1_state=WQLifecycleState.CHECKS_FAIL`, `invalid_metrics=['Sharpe', 'Turnover', 'Return', 'Fitness', 'Drawdown']`, `tier2=None`.
  - Float metrics + `is_status={"fail": [{"name": "HIGH_TURNOVER", ...}]}`:
    `tier1_state=WQLifecycleState.METRIC_CHECKED`, `failed_checks=[]`, `tier2_triggered=True`.
  - `FakeBrain.harvest_alpha` in `tests/unit/test_wq_w05_baseline.py:92-98` masked both bugs by returning float metrics and a top-level `"fail"` key.
- **Required Fix**:
  1. In `headless_runner.py`, parse finite numeric strings (rejecting booleans/NaN/Inf/garbage fail-closed) for the Tier-1 metric aliases before calling `evaluate_tier1_metrics`.
  2. Update `_failed_check_names(harvest)` to extract failing check names from `harvest["is_status"]["fail"]` (while optionally also supporting top-level `harvest["fail"]` for test ergonomics), and fail closed when `is_status["error"]` or `is_status["pending"]` is non-empty (treat `error` as a Tier-1 harvest error / non-learnable and `pending` as not `METRIC_CHECKED`).
  3. Add unit tests in `tests/unit/test_wq_w05_baseline.py` using the exact `WqbApiClient.harvest_alpha` payload contract (string metrics + `is_status` buckets).

---

### [MAJOR-1] `CHECKS_PENDING` (and `UNVERIFIABLE_WITHOUT_SUBMIT`) Contaminate Bandit Updates and Reset Failure Streaks
- **Location**: `silos/worldquant/w05_baseline.py:30`, `silos/worldquant/w05_baseline.py:163-167`, `silos/worldquant/w05_baseline.py:292-302`
- **Root Cause**:
  `_UNLEARNABLE` only contains `{WQLifecycleState.CHECK_UNVERIFIED, WQLifecycleState.GENERATED}`, and `run_round` line 292 only skips `"error" in outcome.tier1_metrics or state is WQLifecycleState.CHECK_UNVERIFIED`.
  When Tier-2 returns `WQLifecycleState.CHECKS_PENDING` or `WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT`:
  1. `self._learnable(outcome)` returns `True` and `self._update_bandit(spec, state)` penalizes the bandit arms with reward `0.0` (`bandit_updates == 1`).
  2. `self._track_failures(spec, [])` executes and **erases** any active failure streak (`self._streak.pop(family, None)`) even though the check did not pass.
- **Empirical Probe Evidence**:
  - With `check_alpha` returning `LOW_SHARPE=PENDING` and `engine._streak["fam_p"] = ("LOW_SHARPE", 4)`:
    `summary["bandit_updates"] == 1`, `bandit_means == {'universe:TOP3000': 0.0, 'neutralization:INDUSTRY': 0.0, 'decay_bucket:low': 0.0}`, and `engine._streak.get("fam_p") is None`.
  - With `check_alpha` returning `submit_only=True` (`UNVERIFIABLE_WITHOUT_SUBMIT`):
    `summary["bandit_updates"] == 1`, `bandit_means` updated to `0.0`.
- **Required Fix**:
  1. Add `WQLifecycleState.CHECKS_PENDING` and `WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT` to `_UNLEARNABLE`, and short-circuit (`continue`) in `run_round` alongside `CHECK_UNVERIFIED` / Tier-1 `"error"` so undetermined check states neither update bandit/elites nor wipe `self._streak`.
  2. Strengthen `test_tier2_pending_check_is_not_submittable` (and/or `test_error_and_unverified_excluded_from_bandit_update`) to assert `summary["bandit_updates"] == 0`, `env.engine.bandit_means == {}`, `env.engine.elites == []`, and preserved failure streaks on `CHECKS_PENDING` and `UNVERIFIABLE_WITHOUT_SUBMIT`.

---

### [MAJOR-2] `_assert_guarded` Allows `SafeWqbSessionFacade` Subclass Bypass
- **Location**: `adapters/genomic_wqb/headless_runner.py:62-68`
- **Root Cause**:
  `_assert_guarded` checks `if not isinstance(client, SafeWqbSessionFacade):` instead of an exact type check (`if type(client) is not SafeWqbSessionFacade:`). As documented in `adapters/genomic_wqb/nosubmit_client.py:278-288` (`_is_hardened_client`), subclassing a hardened guard type lets a caller override `__init__` (skipping `_is_hardened_client`) and reopen `submit_alpha`.
- **Empirical Probe Evidence**:
  A `class SubclassFacade(SafeWqbSessionFacade)` overriding `__init__` and `submit_alpha` passed `_assert_guarded` and executed through `HeadlessGenomicRunner.run_batch` without raising `PolicyViolationError`.
- **Required Fix**:
  Change `_assert_guarded` to enforce `if type(client) is not SafeWqbSessionFacade:` (matching `nosubmit_client._is_hardened_client`'s exact-class hardening) and add a regression test in `test_wq_w05_baseline.py` verifying a `SafeWqbSessionFacade` subclass is rejected with `PolicyViolationError`.

---

### Minor Findings (Non-Blocking)
1. **Dormancy re-triggering after mutation-class change (`silos/worldquant/w05_baseline.py:199-200`)**: Because of `and family not in self.dormant_families`, if a family marked dormant under `'random'` resumes under `'decay'` and then fails 5 consecutive times under `'decay'`, `dormant_families[family]` stays `'random'` and `'decay'` is never marked dormant (`_is_blocked` returns `False`). Tracking dormant mutation classes per family (or updating the dormant class on a new 5-failure streak) avoids looping indefinitely on a failing resumed class.
2. **Empty/whitespace `progress_url` guard (`adapters/genomic_wqb/headless_runner.py:151`)**: `if not isinstance(progress_url, str) or progress_url == "RATE_LIMITED":` allows `""` or whitespace-only strings to reach `client.poll(...)`. Add `or not progress_url.strip()`.
3. **`datafield_palette` fallback scope (`silos/worldquant/w05_baseline.py:117-118`)**: When real `GenomicWQB` `genome_models.generate_population` produces `n_candidates` items, `datafield_palette` is never consulted. Acceptable as an offline fallback when `generate_population` returns fewer items, but worth clarifying in docstring/comments.

---

## 3. Checklist Verification Summary (Probes 1–4)

| Probe | Check | Status |
|---|---|---|
| **Probe 1** | `HeadlessGenomicRunner.__init__` installs `ForbiddenImportFinder` first on `sys.meta_path`; `genomic_wqb_ext.server.app` blocked | PASS |
| **Probe 1** | Plain mock & spoofed `_nosubmit_guarded = True` rejected with `PolicyViolationError`, `0` budget reservations | PASS |
| **Probe 1** | Subclass of `SafeWqbSessionFacade` rejected | **FAIL (MAJOR-2)** |
| **Probe 1** | Zero occurrences of `"submit_alpha"` or `/alphas/.../submit` in `headless_runner.py` & `w05_baseline.py` | PASS |
| **Probe 2** | `lint_and_canonicalize` uses real `alpha_lint` + `research_v2`; lint failure consumes `0` slots and `0` reservations | PASS |
| **Probe 2** | Mid-simulation exception cancels budget lease (`reservation_ledger` view shows `[('CANCELLED', 1)]`, `0` leaked `RESERVED`) | PASS |
| **Probe 2** | 2-tier routing (`standard` -> `research_consultant`), `assert_tier2_allowed`, real Zone C `WQZoneCLedgerMirror` (`wq_checks` + `WQ_EVALUATION` events persisted) | PASS |
| **Probe 2** | Real `WqbApiClient.harvest_alpha` response shape (`str` metrics + `is_status["fail"]`) handled accurately | **FAIL (BLOCKER-1)** |
| **Probe 2** | Cache hit: `cache_hit=True, sim_slots_consumed=0`, never grants `SUBMITTABLE`; canonical key isolates `region`, `universe`, `delay`, `decay`, `neutralization` (`6/6` unique keys) | PASS |
| **Probe 3** | `generate_candidates` merges `extra_seeds`, drains `directed_queue` into subsequent round, runs with populated `bandit_means` and real pure `GenomicWQB` modules | PASS |
| **Probe 3** | 5 consecutive failures mark `family` DORMANT; different check / pass resets streak; mutation class change resumes | PASS (see Minor-1 for post-resume re-dormancy) |
| **Probe 3** | `ERROR`, `CHECK_UNVERIFIED`, and `CHECKS_PENDING` excluded from bandit/elite updates | **FAIL (MAJOR-1)** |
| **Probe 3** | `SUBMITTABLE` writes UTF-8 `.md`/`.json` report with zero submit calls and continues loop; `campaign_id` traversal payloads (`../../evil`, `..\\..\\evil`, `a/b/c`, `..`) stay strictly inside `reports_dir` | PASS |
| **Probe 4** | `C:\Users\박제형\Desktop\GenomicWQB` `git status --porcelain` empty and `0` `.pyc` files; `crypto_research` `git status --porcelain` empty | PASS |
