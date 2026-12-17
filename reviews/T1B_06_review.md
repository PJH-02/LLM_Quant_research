---
task_id: T1B_06
commit_sha: 93f5c3055b10fb50c0676accc212b50fe39b2707
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# Cross-Family Adversarial Re-Review: `T1B_06` (Attempt 2)

- **Target Commit**: `93f5c3055b10fb50c0676accc212b50fe39b2707` (`PJH/t1b-06-own-statistics`)
- **Prior Review Commit**: `591c0c865ace369094e451527ad1b00c2d567c52` (Attempt 1: `FAIL`, 2 MAJOR, 3 MINOR)
- **Implementer**: `codex / gpt-6.2-sol` (`implementer_family: openai`)
- **Reviewer**: `antigravity / gemini-4-neon` (`effort: high`, `reviewer_family: google`)
- **Verdict**: **PASS** (`blocker_count: 0`, `major_count: 0`, `minor_count: 0`)

## Executive Summary

All **2 MAJOR** findings and **3 MINOR** observations from Attempt 1 have been cleanly and accurately resolved in commit `93f5c3055b10fb50c0676accc212b50fe39b2707` with zero regressions:

1. **MAJOR-1 Resolved (`evaluation/statistics/same_spec_placebo.py`)**: Removed the silent `min_shift = 1` fallback. When `not is_cross_sectional and min_shift >= count`, `run_same_spec_placebo` now returns `status="NOT_APPLICABLE"` with a clear non-blank `not_applicable_reason`, `draws=0`, and all summary statistics set to `None`. Valid boundary `count=5, lookback_bars=3, horizon_bars=1` (`min_shift=4 < 5`) executes shift `4` exclusively, and cross-sectional panel permutation remains unaffected.
2. **MAJOR-2 Resolved (`evaluation/parity/batch_stream.py`)**: Enforces `len(bars) >= 2` (`ValueError("Restart parity requires at least two bars")`) so checkpoint restart verification is always executed (`restart_bar = max(warmup_bars, count // 2) >= 1`) and removes the unreachable `restart_match is None` branch. Boundary `len(bars)==2, warmup_bars==0` verifies restart at `restart_bar=1` and accurately passes identical functions while catching divergent restarts.
3. **MINOR-1 through MINOR-3 Resolved**:
   - `nav_accounting.py`: `short_sample_warning` now checks both calendar span (`duration.days < 30`) and effective bar span (`(returns.size / frequency) * 365.0 < 30.0`).
   - `cost_models.py`: `MAKER` execution checks `maker.get("capability_available") is False` before pricing keys, returning `BLOCKED_CAPABILITY` (`feasible_under_pessimistic=None`) even when hypothetical pricing fields are present.
   - `mvs.py`: `stage >= 2` with `bars=()` now consistently returns `{"status": "UNAVAILABLE", "result": None}` for both `yearly_breakdown` and `stress_episodes`.

All 27 unit tests, `mypy --strict`, `tools/dev_gate.py --task T1B_06`, and independent adversarial probes passed. Cross-family attestation (`reviews/T1B_06.attest.json`) is authorized and generated.

---

## Resolution Verification & Adversarial Probe Summary

All probes were executed from an isolated temporary script under `$env:TEMP` and deleted afterward.

| Finding / Scope | Probe Case | Observed Result | Status |
|---|---|---|---|
| **MAJOR-1** (`same_spec_placebo.py`) | `count=10, L=8, H=4` (`L+H > N`) & `count=4, L=3, H=1` (`L+H == N`) & `count=2, L=1, H=1` | `status="NOT_APPLICABLE"`, non-blank `not_applicable_reason`, `draws=0`, all stats `None` | **RESOLVED** |
| **MAJOR-1** boundary (`same_spec_placebo.py`) | `count=5, L=3, H=1` (`L+H=4 < 5`, 25 draws) & cross-sectional `count=3, assets=3, L=8, H=4` | Time-series uses shift `4` exclusively (matches `np.roll(returns, 4)` within `1e-12`, zero samples in `[0, 4)`); cross-sectional returns `APPLICABLE` | **PASS** |
| **MAJOR-2** (`batch_stream.py`) | `len(bars) in (0, 1), warmup_bars=0` | Raises `ValueError("Restart parity requires at least two bars")` | **RESOLVED** |
| **MAJOR-2** boundary (`batch_stream.py`) | `len(bars)==2, warmup_bars in (0, 1)` for identical & broken-deepcopy restart | `restart_bar=1`; `passed=True` for identical functions; `batch_stream_match=True, restart_match=False, passed=False` on restart divergence | **PASS** |
| **MINOR-1** (`nav_accounting.py`) | Sparse 3 daily bars over 151d (`periods_per_year=365`); 29d bars over 100d; 35d bars over 29d; exact 30d bars over 30d; 720 hourly bars over 30d; 35d bars over 35d | Sparse/29d/cal-29d -> `short_sample_warning=True`; 30d (`(30/365)*365.0 == 30.0`), 720h (`(720/8760)*365.0 == 30.0`), 35d -> `short_sample_warning=False` | **RESOLVED** |
| **MINOR-2** (`cost_models.py`) | `order_type="MAKER", maker_capability=True` with `factsheet["cost_models"]["maker"]["capability_available"]=False` and pricing keys present | `blocked_reason="BLOCKED_CAPABILITY"`, `feasible_under_pessimistic=None`, `pessimistic_cost_ratio=None` | **RESOLVED** |
| **MINOR-3** (`mvs.py`) | `stage in (2, 3)` with `bars=()` and `factsheet` defining 5 `stress_episodes` | Both `yearly_breakdown` and `stress_episodes` return `{"status": "UNAVAILABLE", "result": None}` | **RESOLVED** |
| **Regression Baseline** | 50x deposit & 99.9% withdrawal invariance; `perp:stress/robust_1` primary vs `zero_fee_info_ratio`; HAC overlap + ACF extension; refit ablation + caller list immutability | Max `I_t` drift `4.108e-15`, max metric drift `9.415e-14` (`< 1e-10`); all baseline assertions green | **PASS** |

---

## Mandatory Verification Command Outputs

### Pre-Audit Workspace Check
- `git rev-parse HEAD`: `93f5c3055b10fb50c0676accc212b50fe39b2707` (exact match)
- `git status --porcelain`: empty
- `git diff --name-only main...HEAD`: exactly the 9 `owned_paths` of `T1B_06` plus `reviews/T1B_06_review.md`.

### `uv run pytest tests/unit/test_own_statistics.py -q` (exit `0`)
```text
...........................                                              [100%]
27 passed in 0.46s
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
