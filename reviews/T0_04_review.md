---
task_id: T0_04
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 1
major_count: 1
---

## Findings

### [BLOCKER-1] Single CLI provider hitting 95% hard-throttle blocks all other healthy CLI providers (`core/budget.py:439`)
- **Location**: `core/budget.py:407-447` (specifically line 439 inside `BudgetManager._check_capacity`)
- **Defect**:
  In `_check_capacity`, lines 431–438 deliberately scope `projected` to the requested provider (`projected = cli[provider]`) for `MODEL_CLI`, while using `projected = resources[kind]` for the other four resource kinds. However, line 439 checks:
  ```python
  if self._throttle(kind, action, resources[kind]).blocked_actions:
      raise BudgetExceededError(f"{kind} is at its hard-throttle threshold")
  ```
  Because `resources["MODEL_CLI"]` concatenates the capacities of all three subscription CLI providers (`agy`, `claude`, `codex`), once **any one** provider reaches `>= 95%` of its daily call or session wall limit (e.g., `agy` at `190/200` calls), `self._throttle("MODEL_CLI", "NEW_LLM_CALL", resources["MODEL_CLI"])` returns `THROTTLE_95` and **hard-blocks reservations for the other two providers (`claude`, `codex`) even at `0%` usage**.
  Similarly, configuring any single CLI with a `0` limit disables all three CLIs.
- **Impact**:
  Breaks multi-CLI subscription failover (`AGENTS.md` §4.5, `T0_04` §4.1 & §5.5). When `agy` reaches 190/200 calls, `is_cli_available(CliProvider.CLAUDE)` and `is_cli_available(CliProvider.CODEX)` both return `True` and `all_clis_exhausted()` returns `False`, yet `reserve()` rejects `CLAUDE` and `CODEX` with `BudgetExceededError`, stranding 400 unused daily calls.
- **Reproduced Evidence**:
  ```text
  bm = BudgetManager(db, Path("policies/budget_defaults.yaml"))
  bm.reserve(BudgetRequest(request_id="agy190", cli_provider=CliProvider.AGY, calls=190))
  # Succeeds; MODEL_CLI throttle reports 95.0% THROTTLE_95
  bm.reserve(BudgetRequest(request_id="claude1", cli_provider=CliProvider.CLAUDE, calls=1))
  # Raises: BudgetExceededError: MODEL_CLI is at its hard-throttle threshold
  ```
- **Required Fix**:
  1. Change line 439 in `core/budget.py` from `self._throttle(kind, action, resources[kind]).blocked_actions` to `self._throttle(kind, action, projected).blocked_actions` (leaving `COMPUTE`, `SEARCH`, `EVIDENCE`, and `WQ_SIM` unchanged while scoping `MODEL_CLI` hard-throttle enforcement to the requested `cli[provider]`).
  2. Add a regression test in `tests/unit/test_budget.py` verifying that when `CliProvider.AGY` reaches 95% (`190/200` calls), further `CliProvider.AGY` requests are blocked while `CliProvider.CLAUDE` and `CliProvider.CODEX` reservations still succeed independently.

### [MAJOR-1] Default `rss_mb` limit blocks canonical 3 GB Tier-A Docker jobs and ignores `max_concurrent_workers` (`core/budget.py:179,350,445`)
- **Location**: `core/budget.py:179`, `core/budget.py:350`, `core/budget.py:441-447`, `policies/budget_defaults.yaml:6-8`
- **Defect**:
  `BudgetManager.__init__` sets the campaign live-sum `rss_mb` limit to `compute.max_docker_memory_mb` (`3072`), and `_check_capacity` rejects any reservation whose projected usage exceeds `hard_stop_threshold_pct` (`95.0%`). Under `policies/budget_defaults.yaml`:
  1. A single canonical Tier-A Docker worker (`--memory=3g`, `AGENTS.md` §5.4) requesting `rss_mb=3072` is rejected (`3072 / 3072 = 100.0% > 95.0%`); maximum reservable single-job RSS is `2918.4 MB`.
  2. Two concurrent workers in the same campaign (`max_concurrent_workers: 2`) requesting `2048 MB` each cannot reserve concurrently (`4096 > 3072`), leaving `compute.max_concurrent_workers` unused.
- **Recommended Fix**:
  Enforce `max_docker_memory_mb` (`3072`) as a per-job ceiling (allowing up to `3072 MB` for a single container) and size the concurrent live-sum `rss_mb` pool using `max_concurrent_workers * max_docker_memory_mb` (or document/adjust the default policy limit if single-campaign live RSS is intentionally capped below `3072 * 0.95`).

### Non-Blocking Notes & Observations
- **Orphan Recovery Accounting (`core/budget.py:540-553`)**: `recover_orphaned_reservations()` settles open `RESERVED` rows as `ABORTED_ORPHAN` (`partial_commit_forbidden=1`) at 100% of their reserved amounts (`actual = reserved`). This releases live `rss_mb` capacity and closes open cross-midnight holds idempotently while conservatively preventing crash-loop budget bypass on cumulative counters (`eda_cells`, `cpu_sec`, `calls`, `cohort_queries`, `wq_sim_slots`). Downstream orchestrator recovery should note this fail-closed accounting behavior.
- **Additional Test Coverage Suggestions**: Add unit tests for `EVIDENCE` (`cohort_queries`) 95% isolation, `budget_ledger_delivery` append-only trigger enforcement, and `init_campaign_limits` mismatch/validation errors alongside the BLOCKER-1 regression test.

## Verification Summary

- **Audited Commit**: `ab274f912c3a818d93073a4a7ff1a05bfb9ea42d` on branch `PJH/t0-04-budget` (`git status` clean; `git diff --name-only main...HEAD` strictly matches the 3 `owned_paths`: `core/budget.py`, `policies/budget_defaults.yaml`, `tests/unit/test_budget.py`).
- **Decoupling & Append-Only Contract**:
  - Confirmed zero imports of `core.file_lock` or `registry.ledger`; communicates exclusively via `core.contracts.LedgerProtocol`.
  - Confirmed zero USD/API dollar fields (`model_mode == "subscription_cli_only"` enforced).
  - Confirmed exact 19-column `budget_reservations` DDL and `BEFORE UPDATE`/`BEFORE DELETE` triggers (`append_only_table_mutation_forbidden`) on both `budget_reservations` and `budget_ledger_delivery`, with zero `UPDATE`/`DELETE` SQL statements in `core/budget.py`.
- **Commands Executed (PowerShell 5.1, `$env:PYTHONUTF8 = "1"`)**:
  - `uv run pytest tests/unit/test_budget.py -q` → `12 passed in 1.83s` (exit `0`).
  - `uv run mypy --strict core/budget.py tests/unit/test_budget.py` → `Success: no issues found in 2 source files` (exit `0`).
  - `uv run python tools/dev_gate.py --task T0_04` → `GATE PASSED` (all 7 checks `[ OK ]`, exit `0`).
  - Adversarial probes via `uv run python -c ...`:
    - Reproduced `[BLOCKER-1]`: `AGY` at 190/200 calls (`95.0%`) caused `CLAUDE` 1-call reservation to raise `BudgetExceededError: MODEL_CLI is at its hard-throttle threshold`.
    - Verified `COMPUTE`, `SEARCH`, `EVIDENCE`, and `WQ_SIM` 95% per-resource isolation, zero-limit handling, `budget_ledger_delivery` append-only triggers, `LedgerEvent` schema/idempotency key uniqueness across all event types, UTC timestamp parsing/expiry boundaries, int/float idempotent `reserve()`, and 8-thread multi-dimensional concurrent oversubscription serialization (`ok_count = 3` at `cohort_queries=3/10`).
- **Attestation**: `reviews/T0_04.attest.json` intentionally NOT created because `verdict == FAIL` (`blocker_count: 1`).
