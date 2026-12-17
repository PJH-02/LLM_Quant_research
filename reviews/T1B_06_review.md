---
task_id: T1B_06
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 0
major_count: 2
---

# Cross-Family Adversarial Review: `T1B_06` (Attempt 1)

- **Target Commit**: `7b01569091132dfb347bd442c22ed947cef9f56d` (`PJH/t1b-06-own-statistics`)
- **Implementer**: `codex / gpt-6.2-sol` (`implementer_family: openai`)
- **Reviewer**: `antigravity / gemini-4-neon` (`effort: high`, `reviewer_family: google`)
- **Verdict**: **FAIL** (`blocker_count: 0`, `major_count: 2`, `minor_count: 3`)

## Executive Summary

The Attempt 1 implementation of `T1B_06` is clean, strictly typed (`mypy --strict` passes with zero issues), passes all 19 unit tests and `tools/dev_gate.py --task T1B_06`, and gets the core math right across cashflow-adjusted NAV (`T04`), pessimistic cost modeling (`T01`/`T05`/Q3), HAC lag / refitted ablation (`T02`/`T03`), and MVS assembly.

However, independent adversarial probing uncovered **2 MAJOR defects** that violate `AGENTS.md` §4.8 (no silent fallback) and boundary-case correctness:
1. **`evaluation/statistics/same_spec_placebo.py` (MAJOR-1)**: Silently falls back to `min_shift = 1` and returns `status="APPLICABLE"` when `lookback_bars + horizon_bars >= len(positions)`, sampling exclusively from the excluded trivial-alignment band `[0, lookback_bars + horizon_bars)` with no warning.
2. **`evaluation/parity/batch_stream.py` (MAJOR-2)**: Accepts `len(bars) == 1, warmup_bars == 0` in validation, skips restart verification (`restart_bar = 0`, `restart_match = None`), and then unconditionally returns `passed = False` (`batch_match and restart_match is True`) even for 100% identical `batch_fn` and `step_fn`.

No attestation (`reviews/T1B_06.attest.json`) has been generated.

---

## Findings

### MAJOR-1: Silent fallback into excluded trivial-alignment shifts in `run_same_spec_placebo`
- **Location**: `evaluation/statistics/same_spec_placebo.py` lines 93–101
- **Evidence**:
  ```python
  min_shift = max(1, lookback_bars + horizon_bars)
  if min_shift >= count:
      min_shift = 1
  ```
- **Adversarial Probe Reproduction**:
  - Input: 10-bar time series (`count=10`) with `lookback_bars=8`, `horizon_bars=4` (`min_shift=12 >= 10`), `endogenous_position=False`, `unsynced_multileg=False`, `draws=50`, `seed=99`.
  - Observed output: `status="APPLICABLE"`, `not_applicable_reason=None`, `empirical_p_descriptive=0.0196078431372549`.
  - Same behavior at exact boundary `count=4, lookback_bars=3, horizon_bars=1` (`min_shift=4 == count`): returns `status="APPLICABLE"`, `not_applicable_reason=None`, `empirical_p_descriptive=0.09090909090909091`.
- **Impact**:
  - Directly violates the `F01` exclusion invariant (`[0, lookback_bars + horizon_bars)` must be excluded from circular shifts): every shift drawn from `[1, count)` falls inside the excluded trivial overlap band.
  - Directly violates `AGENTS.md` §4.8 ("조용한 fallback 금지"): callers inspecting `PlaceboDiagnosticResult` receive `status="APPLICABLE"` and `not_applicable_reason=None` with zero indication that the exclusion band was discarded.
- **Required Fix**:
  - When `not is_cross_sectional and min_shift >= count`, return `PlaceboDiagnosticResult("NOT_APPLICABLE", <clear non-blank reason>, None, None, None, None, 0)` (consistent with lines 87–89 for `count < 2`), and add a unit test verifying `NOT_APPLICABLE` for `lookback_bars + horizon_bars >= len(series)`.

### MAJOR-2: Valid 1-bar boundary input (`len(bars) == 1, warmup_bars == 0`) unconditionally fails parity
- **Location**: `evaluation/parity/batch_stream.py` lines 42, 56, 70–71, 84
- **Evidence**:
  ```python
  # line 42 allows count=1, warmup_bars=0:
  or not 0 <= warmup_bars < count
  ...
  restart_bar = max(warmup_bars, count // 2)  # max(0, 0) == 0
  ...
  restart_match = restart_nan_mask_match = None
  if restart_bar > 0:  # skipped when restart_bar == 0
      ...
  return {
      "passed": batch_match and restart_match is True,  # False when restart_match is None!
      ...
  }
  ```
- **Adversarial Probe Reproduction**:
  - Input: identical identity functions `batch_fn(bars) = np.asarray(bars, dtype=np.float64)` and `step_fn(state, row) = (idx, row)` on `bars=[42.0]`, `warmup_bars=0`.
  - Observed output:
    `{'passed': False, 'batch_stream_match': True, 'nan_mask_match': True, 'restart_match': None, 'restart_nan_mask_match': None, 'restart_bar': None, 'compared_bars': 1}`.
- **Impact**:
  - Internal contradiction between input validation (permits `count == 1, warmup_bars == 0`), restart guard (`if restart_bar > 0:`), and `passed` predicate (`restart_match is True`). Identical batch and streaming implementations produce a false-negative `passed=False`.
- **Required Fix**:
  - Either reject inputs where no mid-stream checkpoint restart can be tested (i.e. `max(warmup_bars, count // 2) == 0`, which is `count < 2 and warmup_bars == 0`) with a clear `ValueError` so restart parity is always verified, or explicitly make `passed` consistent with `restart_match is None` when `restart_bar == 0` (rejecting `count < 2` is strongly preferred so restart verification cannot be bypassed). Add a unit test for this boundary.

---

### Minor / Non-Blocking Observations

1. **MINOR-1 (`evaluation/statistics/nav_accounting.py`, line 145)**: `short_sample_warning` checks only calendar span (`duration.days < 30`) and does not check effective bar span (`returns.size / periods_per_year < 30.0 / 365.0`). A sparse 3-daily-bar series over a 151-day calendar window (`period_start="2022-01-01", period_end="2022-06-01"`, `periods_per_year=365`) reports `short_sample_warning=False` despite representing only 3 days of observations. Consider `duration.days < 30 or (returns.size / frequency) * 365.0 < 30.0`.
2. **MINOR-2 (`evaluation/statistics/cost_models.py`, lines 117–133)**: When `order_type="MAKER"` and `maker_capability=True`, the code checks for `one_way_fee_bp` and `one_way_slippage_ticks` in `factsheet["cost_models"]["maker"]`, but does not check `maker.get("capability_available") is False`. If a factsheet specifies hypothetical maker pricing alongside `capability_available: false`, passing `maker_capability=True` would not return `BLOCKED_CAPABILITY`.
3. **MINOR-3 (`evaluation/statistics/mvs.py`, lines 161–167)**: At `stage >= 2`, when `bars=()` (empty) and `factsheet` defines `stress_episodes`, `yearly_breakdown` reports `UNAVAILABLE` while `stress_episodes` reports `DESCRIPTIVE` with 5 empty episodes (`bars: 0`, `pnl_ratio: None`). Nothing is fabricated, though returning `UNAVAILABLE` when `not bars` would be more consistent with `yearly_breakdown`.

*(Informational notes, no change required)*:
- `evaluation/statistics/hac_ablation.py`: `compute_hac_lag` explicitly documents and tests lag-1-onward indexing (`acf_values[0]` = lag 1). Callers passing lag-0-inclusive ACF output (e.g., `statsmodels.tsa.stattools.acf`, where `acf[0] == 1.0`) must slice `acf[1:]`. `|acf| > 1.0` is also currently accepted without bounds checking.
- `evaluation/statistics/nav_accounting.py`: On exact 100% terminal withdrawal (`NAV_T == 0.0`) of an otherwise positive-index strategy, `calmar` returns `None` due to `np.min(raw_nav) > 0`, which aligns literally with `T1B_06` §4.1/§5.4 ("비양수 NAV 시 None"). Near-full withdrawals keeping `NAV > 0` (e.g., 99.9% withdrawn) are invariant to `< 1e-11`.

---

## Independent Adversarial Probe Summary

All probes were executed from an isolated temporary script under `$env:TEMP` and removed afterward.

| Component | Probe Scope | Result | Key Observations |
|---|---|---|---|
| `nav_accounting.py` (`T04`) | 50x deposits & 99.9% near-full withdrawals invariance on `I_t` and all 11 metrics; non-positive `NAV_{t-1}`; wipeout/ruin (`0`, negative NAV, deposit-masked ruin); zero DD / zero std / zero downside-dev; `es_95 <= var_95 < 0`; constant-return quantile stability; 29d vs 30d `short_sample_warning`; recovery edge cases; `bool`/`NaN`/`Inf`/shape/`<2` bars/date validation; float64 overflow stress (`periods_per_year=1e308`) | **PASS** | Max invariance drift `1.442e-12` (Calmar), `4.663e-15` (`I_t`), all `< 1e-10`. Scale normalization prevents Sharpe/Sortino overflow even at `periods_per_year=1e308`. |
| `cost_models.py` (`T01`/`T05`/Q3) | `perp:stress/robust_1` primary; zero-fee cannot flip `feasible_under_pessimistic`; `MAKER` + `maker_capability=False` -> `BLOCKED_CAPABILITY` & `feasible=None`; `c_star_one_way_bp` positive/negative/zero-turnover (`<= 1e-12` -> `None`); misconfigured primary (`perp_zero_fee_info`) rejection; `MULTI_LEG` legging & `CARRY` carry cost paths; `bool`/`NaN`/`Inf`/negative/unknown `order_type` rejection | **PASS** | Exact unit/sign math (`5.5 bp`, `-10.0 bp`, `0.0022`, `0.0051`). Minor observation on factsheet `capability_available: false` when `maker_capability=True`. |
| `hac_ablation.py` (`T02`/`T03`) | Overlap formula (`240/60=3`, `241/60=4`, `60/60=0`, `30/60=0`); lag-1 ACF extension incl. negative ACF & empty ACF; `bool`/`<=0`/`NaN`/`Inf`/2D rejection; ablation refit callback invocation, caller list mutation protection, empty/blank/duplicate/non-finite callback rejection | **PASS** | All overlap, ACF, refit, and validation probes passed. |
| `same_spec_placebo.py` (`F01`) | `endogenous_position=True` & `unsynced_multileg=True` -> `NOT_APPLICABLE`; seeded determinism; cross-sectional panel permutation; bounded `empirical_p_descriptive`; all-zero/constant PnL; **excessive exclusion band (`L+H >= N`)** | **FAIL (MAJOR-1)** | Silent fallback `min_shift = 1` when `L+H >= N` returns `APPLICABLE` using excluded trivial shifts. |
| `mvs.py` | Stage 1–3 MVS fields; all 5 conditional triggers; overlapping/non-chronological fold detection; blocked MAKER status; 5 stress episodes; invalid `MVSBar` (`NaN`, `bool` trade_count) and invalid month (`2022-13`) rejection | **PASS** | No fabricated metrics; all triggers & validations work. Minor consistency note on empty `bars` + `stress_episodes`. |
| `evaluation/parity/batch_stream.py` | `> atol` drift; `NaN`-vs-finite mismatch; warmup boundary mismatch; 2D multi-asset outputs; mid-stream restart divergence (broken deepcopy & hidden global state); invalid parameter rejection; **1-bar `warmup_bars=0` boundary** | **FAIL (MAJOR-2)** | `len(bars)=1, warmup_bars=0` is accepted by validation but unconditionally returns `passed=False` for identical functions. |
| Code Hygiene | UTF-8 explicit encoding; strict typing; zero silent swallows / mock shortcuts; owned paths boundary | **PASS** (except MAJOR-1 silent fallback) | `test_own_statistics.py` uses explicit `encoding="utf-8"`; zero `except` swallows; diff limited to 9 `owned_paths`. |

---

## Pre-Audit Workspace & Mandatory Verification Command Outputs

### Pre-Audit Workspace Check
- `git rev-parse HEAD`: `7b01569091132dfb347bd442c22ed947cef9f56d` (exact match)
- `git status --porcelain`: empty
- `git diff --name-only main...HEAD`: exactly the 9 `owned_paths` of `T1B_06`.

### `uv run pytest tests/unit/test_own_statistics.py -q` (exit `0`)
```text
...................                                                      [100%]
19 passed in 0.33s
```

### `uv run mypy --strict evaluation/statistics/ evaluation/parity/ tests/unit/test_own_statistics.py` (exit `0`)
```text
Success: no issues found in 9 source files
```

### `uv run python tools/dev_gate.py --task T1B_06` (exit `0`)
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
