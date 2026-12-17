---
task_id: T0_04
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

## Findings
- No BLOCKER or MAJOR findings.
- All findings from Review 1 (`ab274f912c3a818d93073a4a7ff1a05bfb9ea42d`) are fully resolved in Attempt 2 (`a71ac0df616e7b7305efca67393f65b23cb26804`):
  - **BLOCKER-1 Resolved (`core/budget.py:440-456`)**: `BudgetManager._check_capacity` now evaluates `self._throttle(kind, action, projected)` against `projected = cli[provider]` for `MODEL_CLI` rather than aggregate `resources["MODEL_CLI"]`. Reaching `>= 95%` (or a `0` limit) on one CLI provider (`agy`) blocks only that provider while healthy `claude` and `codex` reservations succeed independently.
  - **MAJOR-1 Resolved (`core/budget.py:177-190, 353-356, 435-438`, `policies/budget_defaults.yaml:7-8`)**: `compute.max_docker_memory_mb` (`3072 MB`) is enforced as a per-job RSS ceiling (a single 3 GB Tier-A job `rss_mb=3072` succeeds; `> 3072` fails with `BudgetExceededError`), while the default concurrent live-sum `rss_mb` pool scales by `max_concurrent_workers * max_docker_memory_mb` (`6144 MB`), with explicit `init_campaign_limits` overrides for `max_docker_memory_mb` and/or `rss_mb` validated and honored accurately.
  - **Regression Coverage Added (`tests/unit/test_budget.py`)**: New tests cover `MODEL_CLI` 95% and zero-limit multi-provider failover (`test_cli_hard_throttle_allows_failover`, `test_zero_cli_limit_allows_failover`), `EVIDENCE` 95% isolation (`test_evidence_hard_throttle_is_isolated`), Tier-A 3 GB per-job ceiling and concurrent 2x2048 MB RSS pool (`test_rss_enforces_per_job_ceiling`, `test_rss_enforces_concurrent_pool_capacity`, `test_rss_limit_overrides`), `init_campaign_limits` input/conflict validation (`test_init_campaign_limits_validates_inputs`, `test_init_campaign_limits_rejects_conflicting_overrides`), and `budget_ledger_delivery` append-only triggers (`test_no_update_delete_on_budget_ledger_delivery`).
- **Non-Blocking Note**: `recover_orphaned_reservations()` settles abandoned `RESERVED` rows as `ABORTED_ORPHAN` (`partial_commit_forbidden=1`) at 100% of their reserved amounts (`actual = reserved`), releasing live `rss_mb` capacity while remaining fail-closed against crash-loop cumulative budget bypass.

## Verification Summary
- **Audited Commit**: `a71ac0df616e7b7305efca67393f65b23cb26804` on branch `PJH/t0-04-budget`.
- **Workspace & Owned Paths Check**: `git status --short` clean before review edit; `git diff --stat main...a71ac0df616e7b7305efca67393f65b23cb26804` strictly modifies only the 3 `owned_paths` (`core/budget.py`, `policies/budget_defaults.yaml`, `tests/unit/test_budget.py`) plus prior `reviews/T0_04_review.md`.
- **Baseline Invariants Confirmed**:
  - Pinned 19-column `budget_reservations` DDL intact; append-only `BEFORE UPDATE`/`BEFORE DELETE` triggers (`append_only_table_mutation_forbidden`) active on both `budget_reservations` and `budget_ledger_delivery`; zero DML `UPDATE`/`DELETE` statements in `core/budget.py`.
  - Zero USD/API dollar fields (`model_mode == "subscription_cli_only"` enforced).
  - Zero imports of `core.file_lock` or `registry.ledger`; integrates exclusively via `core.contracts.LedgerProtocol`.
- **Commands Executed (PowerShell 5.1, `$env:PYTHONUTF8 = "1"`)**:
  - `uv run pytest tests/unit/test_budget.py -q` → `29 passed in 2.72s` (exit `0`).
  - `uv run mypy --strict core/budget.py tests/unit/test_budget.py` → `Success: no issues found in 2 source files` (exit `0`).
  - `uv run python tools/dev_gate.py --task T0_04` → `GATE PASSED` (all 7 checks `[ OK ]`: `validate_dag`, `owned_paths boundary`, `ruff check`, `ruff format --check`, `mypy`, `forbidden path/import AST audit`, `external repos clean`, `acceptance / invariant tests`; exit `0`).
  - Adversarial probes via `uv run python -c ...` → `ALL ADVERSARIAL PROBES PASSED` (verified `session_wall_sec` 95% failover, zero `daily_session_wall_sec` provider isolation, `max_concurrent_workers=0` compute/search isolation, 19-column `PRAGMA table_info(budget_reservations)`, and AST/static checks).
