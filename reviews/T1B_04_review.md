---
task_id: T1B_04
commit_sha: 031e65d359cc275e86a490b2b0f79af510a2a89c
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
---

# Cross-Family Adversarial Review: `T1B_04` (Attempt 1)

- **Target Commit**: `031e65d359cc275e86a490b2b0f79af510a2a89c` (`PJH/t1b-04-observation-eda`)
- **Implementer**: `codex / gpt-6.2-sol` (`implementer_family: openai`)
- **Reviewer**: `claude / claude-opus-5-5` (`effort: high`, `reviewer_family: anthropic`)
- **Run ID**: `run_2b672e09374d`
- **Verdict**: **PASS** (`blocker_count: 0`, `major_count: 0`, `minor_count: 5`, `nit_count: 3`)

## Executive Summary

The implementation satisfies the `T1B_04` signatures, invariants (§5), fallback decisions (§6) and required tests (§7).
All six controller rules fail closed against a real `AppendOnlyLedger`, a real `BudgetManager` and a real `CryptoLegacyDataBridge` over synthetic Parquet data.
Every rejected or failed `EDARequest` path (from both `validate_request` and `execute_request`) writes append-only rows to `eda_requests`, `eda_queries` and `trials` with a `rejection_reason`, plus a `data_accessed: false` exposure.
The budget failure paths leave no `RESERVED` reservation.
I found no defect that breaks an invariant.
The five MINOR findings below cover accounting precision, explicit status reasons and maintainability.

## Mandatory Verification Commands

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_observation_eda.py -q` | `12 passed` |
| `uv run mypy --strict research/observation/ tests/unit/test_observation_eda.py` | `Success: no issues found in 5 source files` |
| `uv run python tools/dev_gate.py --task T1B_04` | `GATE PASSED`, exit `0` (validate_dag, owned_paths, ruff, format, mypy, forbidden AST audit, external repos clean, acceptance tests) |
| External repos | `crypto_research` @ `59e13d6` clean, `GenomicWQB` @ `2f57dd2` clean |

## Adversarial Probe Summary

All probes ran as scripts under `$env:TEMP\t1b04_probe`, using real temp SQLite ledgers built from `registry/migrations/001_init.sql`, a real `BudgetManager` with `policies/budget_defaults.yaml`, and a real bridge over temp synthetic Parquet partitions. The probe directory was deleted afterwards.

### Probe 1: Fixed Monitoring (`fixed_panels.py`, `observation_panels.yaml`)

| Case | Observed | Status |
|---|---|---|
| All 10 panels `P1_session_clock` … `P10_listing_delisting` executed | 10 records in YAML order; only `P8_unconditional_cost_to_move` carries `soft_diagnostic_only: true` | OK |
| `ObservationRecord` fields / `selection_rule` | exact spec fields; `selection_rule == "top_k_abs_z(3)"`; `evaluated_cells >= visible_cells`, `visible_cells <= 3` on every panel (e.g. P1 136/3, P9 16/3) | OK |
| Determinism and 0 LLM calls | identical records across two fresh ledgers; module imports only polars, yaml, the bridge and core (no CLI or LLM path) | OK |
| No OI / no listing columns | only `P5` and `P10` are `DATA_UNAVAILABLE_IN_PERIOD`, and the other panels run | OK |
| With OI + `listing_event` | `P5` and `P10` become `OK` | OK |
| `high`/`low`/`funding_rate` dropped and tick table removed | `P6` is `DATA_UNAVAILABLE_IN_PERIOD`, `P8` is `INSUFFICIENT_DATA`, and nothing crashes (see MINOR-2) | OK |
| Cross-year window `2021-12-01`..`2022-01-31` | discovery and IS partitions both loaded; exposures cover `2021-12` and `2022-01` (20 rows = 10 panels × 2 months) | OK |
| `eda_queries` / `exposures` persistence | 10 queries; exposure scopes contain `dataset_version`, `instrument_set_hash`, `month_bucket`, `zone=ZONE_A`, `source_kind=FIXED_MONITORING`; re-running is idempotent | OK |
| `end_utc = 2025-01-01` | `SealedAccessError` | OK |
| sub-millisecond end `2024-12-31T23:59:59.9995+00:00` | `ValueError` (fail closed) | OK |
| Zone B ledger | `PolicyViolationError("Observation requires a Zone A ledger …")` | OK |

### Probe 2: Cross-EDA (`cross_eda.py`)

| Case | Observed | Status |
|---|---|---|
| `ALLOWED_OPERATIONS` / `ALLOWED_STATISTICS` | exact match with spec §4.3 | OK |
| `__import__('os')`, `eval('1')`, `SELECT * FROM bars`, `volume > 1 or 1`, unknown column, `nan`, `inf`, `1e999`, `True`, `== true` on a float column, `p101`, `percentile(101)`, `p-5` | all `PolicyViolationError` | OK |
| Variables `__import__`, `volume; drop`, `__class__` | `PolicyViolationError` | OK |
| `extract_state` causality (future rows perturbed) | state on rows ≤ t unchanged; `p90` percentile prefix is unchanged on 200 random rows | OK |
| `scan_response` horizon `0`, `-1`, `True`, `1.0` | `ValueError` | OK |
| `scan_response` horizon > rows | `sample_count == 0`, no crash | OK |
| 2×2 contrast on 400 random rows | `delta_interaction` equals hand-computed `(μ11−μ01)−(μ10−μ00)` to 1e-12; baselines `No Signal`, `X-only`, `Z-only`, `X|Z` | OK |
| `compare_relationship` causality (future B perturbed) | rolling correlations up to t are identical for lags 0..3 | OK |
| `window_bars=1`, `max_lag=-1`, `bool` arguments | `ValueError` | OK |
| Constant series | correlations `None`, no crash | OK |
| `p90` percentile on 20k rows | 0.02 s | OK |

### Probe 3: Bounded EDA Runner (`eda_runner.py`)

Each case ran through both `validate_request` and `execute_request`, each on a fresh ledger and budget.

| Rule / Case | Observed | Ledger rows (req/query/trial/exposure) | RESERVED leak |
|---|---|---|---|
| 1. `zone_label` `ZONE_B` / `ZONE_C` / missing; mandate `ZONE_B` | `PolicyViolationError` | 1/1/1/1 `REJECTED` | none |
| 1. window end `2025-01-01` | `LookaheadViolationError` | 1/1/1/1 `REJECTED` | none |
| 2. partial overlap to `2021-01-03`, start before the mandate, DISCOVERY label spanning into 2022 | `PolicyViolationError` | 1/1/1/1 `REJECTED` | none |
| 3. statistic `__import__…` / `SELECT 1`, variable `__class__`, dict condition | `PolicyViolationError` | 1/1/1/1 `REJECTED` | none |
| 4. attempts 0, 1, 2 OK, 4th attempt | `EDABoundExceededError`; another question still runs; `validate_request` returns `(False, …)` too | 4/4/4/4 | none |
| 4. stale `current_question_attempts=0` after 3 logged attempts | `EDABoundExceededError` (ledger count wins) | logged | none |
| 5. campaign `eda_cells=2` cap with a 3-cell request | `BudgetExceededError` | 1/1/1/1 `REJECTED` | `reservation_ledger` empty |
| 5. mandate `budget_limits.eda_cells=1` with a 2-cell request | `BudgetExceededError` | 1/1/1/1 | empty |
| 5. relationship with `expected_evaluated_cells` < `max_lag+1` | `BudgetExceededError` | logged | none |
| 6. `decision == execution`, `available > decision`, `event > available`, `bool`/`float`/missing timestamp | `LookaheadViolationError` | 1/1/1/1 `REJECTED` | none |
| Runtime failure after reservation (missing `open_interest`) | `PolicyViolationError`, status `FAILED`, reservation `CANCELLED`, exposure carries `month_bucket` | logged | none |
| Out-of-panel `scan_response` (`volume` → `return`), `extract_state`, 2×2 via runner, `compare_relationship` SOL vs BTC with lags 0..2 | `COMPLETED`; exposure `source_kind=EXPLORATORY_EDA`; `evaluated_cells` 1 / 3 as planned | logged | settled |

### Probe 4: Hygiene and Zero-Mock

- All file I/O states `encoding="utf-8"`.
- There is no bare `except`, no `pass` swallow, and no mock or `monkeypatch` in the tests; the tests use the real ledger, budget and bridge.
- The broad `except Exception` blocks in `_execute` always audit and re-raise.
- The only fallback is `except FileNotFoundError` for the tick table (MINOR-2).

## Findings

### BLOCKER
None.

### MAJOR
None.

### MINOR

1. **MINOR-1: The 2×2 interaction contrast is accounted as one evaluated cell (`eda_runner.py:223`, `_audit` lines 270–272).**
   - `plan.cells = max_lag + 1`, which is `1` for every `scan_response`. A `cond_2x2_contrast` request computes four conditional means, all four of which are returned as `baselines`, plus `delta_interaction`.
   - `evaluated_cells`, `visible_cells` and the settled Search budget are each recorded as `1`. 06 §4.1 asks for `evaluated_cells` to be the internal grid size.
   - Suggested fix: count the 2×2 grid as 4 cells, or at least record `visible_cells` as the number of baselines shown.

2. **MINOR-2: A missing tick table degrades silently to `INSUFFICIENT_DATA` (`fixed_panels.py:562–566`).**
   - `except FileNotFoundError: ticks = {}` makes P8 report `INSUFFICIENT_DATA` with no reason. A data-gap and an empty-sample result look the same.
   - Suggested fix: mark P8 `DATA_UNAVAILABLE_IN_PERIOD` with a payload reason such as `tick_bp_table_missing`.

3. **MINOR-3: The 2020 low-liquidity tag is not persisted (`fixed_panels._loaded_months`, `eda_runner._load`).**
   - The bridge emits `LowBreadthWarning` for windows that start in 2020. Neither the observation payload nor the exposure scope records it.
   - AGENTS §4.6 requires the 2020 low-liquidity warning tag on Discovery data.
   - Suggested fix: catch the warning with `warnings.catch_warnings(record=True)` and add `low_breadth_warning: true` to the scope or payload.

4. **MINOR-4: The code depends on private APIs of read-only modules (`eda_runner.py:228–244, 358`; `fixed_panels.py:535`).**
   - It calls `BudgetManager._transaction`, `_check_capacity` and `_capacities`, and `CryptoLegacyDataBridge._data_root()`.
   - Behaviour is correct today, but a refactor of `core/budget.py` or the bridge could change these paths silently.
   - Suggested fix: add a public `preflight` or projected-usage API to `BudgetManager` and a public `dataset_version` accessor to the bridge in their owning tasks, then switch to them.

5. **MINOR-5: The audit trail is not atomic (`eda_runner._audit`, `_execute` lines 503–532).**
   - `_audit` inserts into four tables in separate transactions.
   - On the success path the budget is settled before the `COMPLETED` audit. A ledger failure there would leave consumed budget with partial or missing `eda_queries` and `trials` rows.
   - I could not trigger this with valid inputs: results are finite and string-keyed.
   - Suggested fix: write the attempt rows in one ledger transaction, or audit before settling.

### NIT

1. Rejected and malformed requests count toward `max_eda_per_question`, because the cap counts every logged `eda_requests` row.
   - A `validate_request` followed by `execute_request` of the same bad request uses up two attempts.
   - This is conservative and consistent with "거부 포함" and fail-closed design, but the behaviour should be documented.
2. `RECENT_OBS` is constrained only by the mandate and the 2025 cutoff. The rule that its window must not be a prospective cohort is left to the mandate author.
3. `_MAJORS` hardcodes the ticker spellings `BTC`/`BTCUSDT`/`BTC-USDT` and the ETH equivalents. Other venue spellings (e.g. `BTCUSD_PERP`) would be classified as ALTS.

## Out-of-Scope Observation (pre-existing, not counted against T1B_04)

- **`eda_requests` and `eda_queries` have no append-only triggers in `registry/migrations/001_init.sql` (owned by `T0_03`).**
- On a real probe ledger, `DELETE FROM eda_queries` and `UPDATE eda_requests SET status='X'` both succeeded, while `DELETE FROM trials` was blocked with `append_only_table_mutation_forbidden`.
- This conflicts with AGENTS §4.8 and weakens the F02 audit trail that T1B_04 writes.
- T1B_04 cannot fix it within its `owned_paths`. I recommend the orchestrator open a follow-up against `T0_03` / the migrations owner to add `no_update`, `no_delete` and `no_replace` triggers for `eda_requests`, `eda_queries` (and `observations` and `data_opportunities`).

## Conclusion

There are no BLOCKER or MAJOR findings.
The required tests, `mypy --strict` and `dev_gate.py --task T1B_04` all pass, and every adversarial probe in §2 of the brief behaved fail-closed with complete F02 ledger accounting.
Cross-family attestation is authorized.
