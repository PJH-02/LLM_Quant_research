---
task_id: T0_02
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 3
major_count: 3
---

# Cross-Family Adversarial Code Review: T0_02 (Attempt 1)

- **Reviewed Commit**: `b6269642bcbd4312e4ba5b67e7be19123970516b` (`PJH/t0-02-contracts`)
- **Implementer**: `codex / gpt-6.2-sol` (`openai`)
- **Reviewer**: `antigravity / gemini-4-neon` (`effort: high`, `google`)
- **Scope Verified**: `git diff --name-only main...HEAD` contains only the 4 `owned_paths`: `core/contracts.py`, `core/exceptions.py`, `core/schemas.py`, `tests/unit/test_contracts.py`.

## Findings

### BLOCKER Findings (3)

#### BLOCKER-1: `assert_market_clock` silently accepts `bool` (and `float`) as epoch milliseconds
- **Location**: `core/contracts.py:160-168`
- **Detail**: `assert_market_clock` performs only `if not event_ms <= available_ms <= decision_ms < execution_ms:` with no runtime type check. Because `bool` subclasses `int` in Python (`False == 0`, `True == 1`), boolean flags and floats pass silently.
- **Reproduced Evidence**:
  - `assert_market_clock(False, False, False, True)` -> returns `None` (no exception).
  - `assert_market_clock(0, False, 0, True)` -> returns `None` (no exception).
  - `assert_market_clock(1.0, 2.0, 3.0, 4.0)` -> returns `None` (no exception).
- **Required Fix**: Reject any argument where `isinstance(ts, bool) or not isinstance(ts, int)` by raising `LookaheadViolationError`, and add unit tests in `tests/unit/test_contracts.py` asserting `LookaheadViolationError` for `bool` and `float` inputs.

#### BLOCKER-2: Critical numeric and integer fields in `core/schemas.py` silently coerce `bool` to `0.0`/`1.0` or `0`/`1`
- **Location**: `core/schemas.py:91, 172, 205, 255, 266-267, 281-282, 284, 344, 458-462`
- **Detail**: While `_EpochMilliseconds`, `_NonNegativeInt`, and `_NonNegativeFloat` properly enforce `strict=True`, other critical numeric/integer fields use bare `float`, `FiniteFloat`, or `int`. Pydantic v2 non-strict coercion silently converts `False -> 0.0` (`0`) and `True -> 1.0` (`1`), undermining Null-vs-Zero separation, `AGENTS.md` §4.8 (no silent coercion/fallback), and the `REFUTED_IN_SCOPE` invariant.
- **Reproduced Evidence**:
  - `VerdictRecord(execution_status=ExecutionStatus.VALID, evidence_status=EvidenceStatus.REFUTED_IN_SCOPE, decision=VerdictDecision.REJECT, refutation_ci_upper=False)` -> **SUCCEEDS** with `refutation_ci_upper=0.0`, letting a boolean `False` satisfy the statistical refutation CI requirement.
  - `RunRecord(..., sharpe=False)` -> `sharpe=0.0`; `sharpe=True` -> `sharpe=1.0`; `metrics={"a": False}` -> `{"a": 0.0}`; `seed=True` -> `seed=1`.
  - `VerdictRecord(..., sharpe=False)` -> `sharpe=0.0`; `metrics={"a": False}` -> `{"a": 0.0}`.
  - `WQCheckSnapshot(..., sharpe=False)` -> `sharpe=0.0` (same for `returns`, `fitness`, `drawdown`, `turnover`).
  - `MarketDataContract(..., multiplier=True)` -> `multiplier=1.0` (`False` -> `0.0`).
  - `CostFeasibility(method="EVENT_STUDY", items=[{"name": "fee", "value": False, "unit": "bp", "provenance": "MEASURED"}])` -> `value=0.0`.
  - `CohortContract(..., alpha_allocation={"a": True})` -> `{"a": 1.0}`.
  - `HypothesisCard(..., slot=True)` -> `slot=1`.
- **Required Fix**: Define `_StrictFiniteFloat = Annotated[FiniteFloat, Field(strict=True)]` (accepts valid Python `int`/`float` and JSON numbers such as `0`/`0.0`/`-1.5`, while rejecting `bool`, `str`, `NaN`, `Inf`) and `_StrictInt = Annotated[int, Field(strict=True)]`, and apply them to all numeric/integer fields above. Add regression tests proving `bool` is rejected on `VerdictRecord.refutation_ci_upper`, `RunRecord.sharpe`/`seed`/`metrics`, `WQCheckSnapshot.sharpe`, and `MarketDataContract.multiplier`.

#### BLOCKER-3: `WQCheckSnapshot` accepts `status == SUBMITTABLE` even when `checks` contains `FAIL`, `PENDING`, `ERROR`, or `UNVERIFIED`
- **Location**: `core/schemas.py:481-492`
- **Detail**: `WQCheckSnapshot.validate_official_checks` only checks `any(self.checks.get(check) != "PASS" for check in self.required_checks)` for `SUBMITTABLE`. Any recorded check in `self.checks` not listed in `required_checks` can be `FAIL`, `PENDING`, `ERROR`, or `UNVERIFIED` and still validate as `SUBMITTABLE`, violating immutable principle `AGENTS.md` §4.4 (`UD-04` / `D-16` / `R-28`) and `03_defense_engine_v4_3_1.md` §7.
- **Reproduced Evidence**:
  - `WQCheckSnapshot(alpha_id="a1", account="u1", account_role="research_consultant", checked_at="2026-12-18T00:00:00Z", status=WQLifecycleState.SUBMITTABLE, source="OFFICIAL", required_checks=["weight"], checks={"weight": "PASS", "correlation": "ERROR", "sub_universe": "PENDING", "other": "FAIL"})` -> **SUCCEEDS** with `status=WQLifecycleState.SUBMITTABLE`.
- **Required Fix**: For `status is WQLifecycleState.SUBMITTABLE`, additionally reject whenever `any(result != "PASS" for result in self.checks.values())`, and add a regression test covering extra non-`PASS` checks in `checks`.

### MAJOR Findings (3)

#### MAJOR-1: `canonical_json_hash` allows `NaN`/`Infinity` in `dict[str, Any]` inputs
- **Location**: `core/contracts.py:156`
- **Detail**: `json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` uses Python's default `allow_nan=True`. `canonical_json_hash({"a": float("nan")})` silently hashes non-RFC-8259 JSON `{"a":NaN}` (`0ce896293703c00486a61416514acc94d2919f4bd42141dedcca7ddfb97ec422`), inconsistent with `_Snapshot`'s `allow_inf_nan=False`.
- **Recommendation**: Pass `allow_nan=False` to `json.dumps(...)` and add a test confirming `ValueError` on `NaN`/`Inf` dict values.

#### MAJOR-2: `HypothesisCard` with `mechanism_claim == "SPECIFIC"` allows empty `mechanism={}`
- **Location**: `core/schemas.py:216-245`
- **Detail**: `09_research_cycle_and_learning_loop_v4_3_1.md` §3.2 (`L102`) permits empty `mechanism` specifically for `UNRESOLVED`, and `T0_02` §7 #3 contrasts `UNRESOLVED` allowing empty `mechanism`. Currently `HypothesisCard(..., mechanism_claim="SPECIFIC", mechanism={})` passes validation.
- **Recommendation**: Require non-empty `mechanism` when `mechanism_claim == "SPECIFIC"`, while continuing to allow `mechanism={}` when `mechanism_claim == "UNRESOLVED"`.

#### MAJOR-3: `core/contracts.py` does not re-export Phase 0 §3.2 inter-task models
- **Location**: `core/contracts.py` vs `plans/phases/P0_DAY1_FOUNDATION.md:37`
- **Detail**: `P0_DAY1_FOUNDATION.md` §3.2 states that `ZoneId`, `BudgetReservation`, `BudgetDelta`, `CliProvider`, `PromptJob`, `JobResult`, `LedgerEvent`, and `LedgerProtocol` are established in `core/contracts.py`, while `T0_02` §4.3 defines the Pydantic models in `core/schemas.py`. Wave 3 tasks (`T0_03`, `T0_04`, `T0_06`, `T0_07`) read `P0_DAY1_FOUNDATION.md` (not `T0_02`) and may attempt `from core.contracts import BudgetReservation, BudgetDelta, LedgerEvent`.
- **Recommendation**: Add lazy module `__getattr__` re-exports (paired with `TYPE_CHECKING` imports) in `core/contracts.py` for `BudgetReservation`, `BudgetDelta`, `PromptJob`, `JobResult`, and `LedgerEvent` so both `core.schemas` and `core.contracts` imports work cleanly without circular imports.

### Minor Observation (Non-Blocking)
- `_Snapshot.schema_version: str = "1.0"` currently accepts blank strings (`schema_version=""`); tightening to `_NonBlank = "1.0"` prevents empty schema versions.

## Verification Summary

### Verified Passing Baseline
- **Git worktree & scope**:
  - `git rev-parse HEAD` -> `b6269642bcbd4312e4ba5b67e7be19123970516b` on `PJH/t0-02-contracts`
  - `git status --short` -> clean (0 modified/untracked files)
  - `git diff --name-only main...HEAD` -> `core/contracts.py`, `core/exceptions.py`, `core/schemas.py`, `tests/unit/test_contracts.py` (exact `owned_paths` match)
- **Completeness**:
  - All 9 exception classes in `core/exceptions.py` match `T0_02` §4.1.
  - All 13 Enums, `LedgerProtocol`, `canonical_json_hash`, and `assert_market_clock` exist in `core/contracts.py`; forbidden states (`SIGNAL_POOL`, `PILOT_ELIGIBLE`, `NEAR_MISS`) are absent from `OwnLifecycleState` and `TriageClass`, and `DORMANT_UNLOVED` exists only in `SiloStatus`.
  - All models from `T0_02` §4.3 plus `BudgetDelta` exist in `core/schemas.py` with `ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)`, explicit `schema_version = "1.0"`, and zero USD dollar budget fields (`Q6`).
  - `WQManualSubmitRecord` strictly enforces `MANUAL`, `HUMAN`, and `USER_REPORTED | PLATFORM_CONFIRMED`.
  - Circular import check passed in all import orders (`exceptions`/`contracts`/`schemas`).
- **Command Results**:
  - `uv run pytest tests/unit/test_contracts.py -q` -> `27 passed in 0.31s` (exit `0`)
  - `uv run python tools/dev_gate.py --task T0_02` -> all 7 checks `[ OK ]`, `GATE PASSED` (exit `0`)
  - `uv run mypy --strict core/exceptions.py core/contracts.py core/schemas.py tests/unit/test_contracts.py` -> `Success: no issues found in 4 source files` (exit `0`)
- **Adversarial Probe Result**: Reproduced **3 BLOCKER** and **3 MAJOR** defects above -> **Verdict: `FAIL`** (no `reviews/T0_02.attest.json` created).
