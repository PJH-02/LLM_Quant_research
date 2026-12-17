---
task_id: T1B_07
commit_sha: 72e5672c07a982694bd355be88e63bc2a53e0d0c
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 0
major_count: 3
---

# T1B_07 Cross-Family Adversarial Code Review (Attempt 1)

- **Reviewed Commit**: `72e5672c07a982694bd355be88e63bc2a53e0d0c`
- **Branch**: `PJH/t1b-07-triage-own-judge`
- **Implementer**: `anthropic` (`claude / claude-opus-5-5`)
- **Reviewer**: `google` (`antigravity / gemini-4-neon`, effort `high`)
- **Overall Assessment**: The core architecture is strong and cleanly written—mandate YAML enforcement, P0-07 score-free 5-class deterministic triage, type-aware cost diagnosis, root-level refinement cap, Stage 0–3 Own Judge cost/OR-gate enforcement, and UD-01 zero-preservation-queue invariants all work as designed, and `pytest` / `mypy --strict` / `dev_gate.py --task T1B_07` all pass. However, adversarial probes against real Zone A / Zone B SQLite ledgers uncovered **3 Major** defects (and **3 Minor** hardening items) that must be fixed before attestation and merge.

---

## 1. Mandatory Verification Results

All commands executed with `$env:PYTHONUTF8 = "1"` and `$env:PYTHONDONTWRITEBYTECODE = "1"`:

| Check | Command | Exit Code | Result |
|---|---|---:|---|
| Unit Tests | `uv run pytest tests/unit/test_triage_and_own_judge.py -q` | `0` | `13 passed in 3.61s` |
| Strict Typing | `uv run mypy --strict research/hypothesis/ evaluation/own_judge.py tests/unit/test_triage_and_own_judge.py` | `0` | `Success: no issues found in 6 source files` |
| Dev Gate | `uv run python tools/dev_gate.py --task T1B_07` | `0` | `GATE PASSED` (steps 1–7 OK, external repos clean) |

---

## 2. Major Findings (`major_count: 3`)

### [MAJOR-1] `validate_hypothesis_card` allows empty `auxiliary_predictions=[]` for both `SPECIFIC` and `UNRESOLVED` cards
- **Location**: `research/hypothesis/card_validator.py:106-130`
- **Spec / Contract Violated**: `09_research_cycle_and_learning_loop_v4_3_1.md` §3.2 ("Validator는 status·basis·provenance 누락, 최소 거래 표현·falsifier 누락을 거부한다(`INVALID_CARD`)"), `03_defense_engine_v4_3_1.md` §2.1 ("보조예측 status 기록, TESTABLE이면 판정"), `plans/tasks/T1B_07_card_validator_triage_and_own_judge.md` §4.2 ("`auxiliary_predictions` status 필수").
- **Observed Behavior (Adversarial Probe 2)**:
  - `core/schemas.py:225` defines `auxiliary_predictions: list[AuxiliaryPrediction]` with no `min_length=1`.
  - `_auxiliary_reasons()` iterates `for index, prediction in enumerate(card.auxiliary_predictions):` and returns `[]` when the list is empty.
  - Calling `validate_hypothesis_card()` on a card with `auxiliary_predictions=[]` returned `(True, [])` for **both** `mechanism_claim="UNRESOLVED"` and `mechanism_claim="SPECIFIC"`.
- **Impact**: An LLM-generated Hypothesis Card can omit `auxiliary_predictions` entirely (`[]`) and bypass the mandatory auxiliary-prediction status requirement (`TESTABLE | PROXY_ONLY | DATA_REQUIRED | MECHANISM_UNRESOLVED`), even on `SPECIFIC` mechanism claims. The canonical schema specifically includes `DATA_REQUIRED` and `MECHANISM_UNRESOLVED` statuses so every valid card explicitly declares at least one auxiliary prediction status and basis.
- **Required Fix**:
  1. In `_auxiliary_reasons()` (`research/hypothesis/card_validator.py`), reject empty `card.auxiliary_predictions` with an `INVALID_CARD:AUXILIARY_STATUS` reason (e.g., `"auxiliary_predictions must declare at least one entry with an explicit status"`).
  2. Add unit test coverage verifying `auxiliary_predictions=[]` returns `(False, [...INVALID_CARD...])` for both `UNRESOLVED` and `SPECIFIC` cards.

---

### [MAJOR-2] `record_verdict` fails to enforce Zone A isolation (`ledger.zone`) and `card.version` / `card.root_id` consistency
- **Location**: `evaluation/own_judge.py:503-534`
- **Spec / Contract Violated**: `AGENTS.md` §4 (`UD-02` physical zone separation), `plans/phases/P1B_OWN_O0_O1_EVRL_LITE.md` §3.2 (Zone A / Zone B boundary), append-only ledger lineage integrity.
- **Observed Behavior (Adversarial Probe 5, Edge B & E)**:
  - Unlike `events`, `mandates`, and `prompt_jobs`, the `verdicts` table in `registry/migrations/001_init.sql:249-295` has **no `zone` column** and no SQLite zone trigger; `AppendOnlyLedger.insert_record("verdicts", ...)` therefore relies on callers to enforce zone matching.
  - Both `register_and_lock_spec` (`registration.py:259`) and `DeterministicTriageEngine.triage_batch` (`triage.py:628`) enforce `ledger.zone is mandate.zone`, but `record_verdict` never inspects `ledger.zone` or `isinstance(ledger, AppendOnlyLedger)`.
  - In our probe, calling `record_verdict(zone_b_ledger, zone_a_verdict, card=card, stage=3)` **silently succeeded** and persisted a `ZONE_A` Stage 3 verdict into a `ZONE_B` SQLite ledger.
  - Additionally, `record_verdict` checks `scope.get("card_id") != card.card_id or scope.get("stage") != stage`, but does not check `scope.get("card_version") == card.version` or `scope.get("root_id") == card.root_id` before writing `card.version` and `card.root_id` into the append-only `verdicts` table columns (allowing mismatched lineage metadata if an unrecorded verdict is persisted with a different `HypothesisCard` version/root).
- **Required Fix**:
  1. Validate `isinstance(ledger, AppendOnlyLedger)` and enforce that `scope.get("zone") == ledger.zone.value` (raising `PolicyViolationError` on mismatch, and refusing missing zone in `evidence_scope`).
  2. Enforce `scope.get("card_version") == card.version` and `scope.get("root_id") == card.root_id` (raising `ValueError` on mismatch).
  3. Add unit tests confirming `record_verdict` rejects a `ZoneId.ZONE_B` ledger and mismatched `card.version`/`card.root_id`.

---

### [MAJOR-3] `OwnStage0To3Judge.evaluate` leaks `refutation_ci_upper` and `refutation_evidence_ref` onto `SUPPORTED_IN_SCOPE + ADVANCE` verdicts
- **Location**: `evaluation/own_judge.py:309-346, 454`
- **Spec / Contract Violated**: `03_defense_engine_v4_3_1.md` §6.1–6.2 (`REFUTED_IN_SCOPE` vs `SUPPORTED_IN_SCOPE` semantic separation).
- **Observed Behavior (Adversarial Probe 5, Edge A)**:
  - On line 309, `refuted` is computed as `True` whenever `inputs.refutation["ci_upper"] < inputs.refutation["min_economic_effect"]` (e.g., `net_sharpe_annualized` CI upper bound `0.6 < 1.0`).
  - Under the pre-registered `CALMAR_OR_SHARPE` OR-gate (`min_net_calmar: 2.0 OR min_net_sharpe: 1.0`, `max_drawdown_abs: 0.25`), a strategy with `calmar = 2.0, sharpe = 0.7, max_drawdown = -0.25` legitimately passes Stage 3 (`economic_tags == []`), taking the `elif stage == 3 and not economic_tags:` branch on line 321 (`status = SUPPORTED_IN_SCOPE`, `decision = ADVANCE`).
  - However, line 345 still passes `refuted=refuted` (`True`) into `self._verdict(...)`, which populates `VerdictRecord.refutation_ci_upper = 0.6` and `VerdictRecord.refutation_evidence_ref = "boot:1"` on a `SUPPORTED_IN_SCOPE + ADVANCE` verdict (and persists those columns into SQLite `verdicts`).
- **Impact**: Downstream autopsy (`T1B_08`) and SQL queries over `verdicts.refutation_ci_upper` / `verdicts.refutation_evidence_ref` receive a contradictory record asserting both `SUPPORTED_IN_SCOPE + ADVANCE` and refutation proof fields. (The raw CI diagnostic is already preserved in `verdict.uncertainty["refutation"]`.)
- **Required Fix**:
  1. On `evaluation/own_judge.py:345`, pass `refuted=(status is EvidenceStatus.REFUTED_IN_SCOPE)` instead of `refuted=refuted`.
  2. Add a unit test verifying a Calmar-passing Stage 3 `ADVANCE` verdict with Sharpe `ci_upper < 1.0` keeps `refutation_ci_upper is None` and `refutation_evidence_ref is None` (while `uncertainty["refutation"]` still preserves the diagnostic).

---

## 3. Minor Findings (Non-Blocking Hardening Recommendations)

1. **[MINOR-1] Inverted NAV dates accepted as `VALID`** (`evaluation/own_judge.py:349-361`):
   - `_check_period` checks `start < low.date() or end > high.date()` but does not check `end < start`. Manually constructed `NAVMetrics(period_start="2024-06-01", period_end="2022-01-01")` passes as `VALID`. Recommend adding `if end < start: inputs.invalid("ACCOUNTING", "NAV period_end precedes period_start")`.
2. **[MINOR-2] Blank `cost_result.blocked_reason` breaks SQLite trigger** (`evaluation/own_judge.py:292-304, 368-370`):
   - If a caller constructs `CostFeasibilityResult(..., blocked_reason="")`, `blocked_reason is not None` appends `""` to `failure_tags`, which causes `record_verdict` to raise `sqlite3.IntegrityError: verdict_evidence_tags_invalid`. Recommend treating blank `blocked_reason` as an accounting error (`INVALID`) or normalizing blank blocked reasons before appending to `failure_tags`.
3. **[MINOR-3] Non-finite floats in an invalid card crash `_log_batch`** (`research/hypothesis/triage.py:682-683`):
   - When an invalid card created via `model_copy(update={"falsification": "", "budget_estimate": {"compute": float("nan")}})` is passed to `triage_batch`, step 1 (`_assess`) cleanly rejects it as `HARD_BLOCK / INVALID`, but `_log_batch` subsequently calls `canonical_json_hash({"cards": cards_json, ...})` (`allow_nan=False`), raising `ValueError: Out of range float values are not JSON compliant: nan` and aborting the entire batch. Recommend sanitizing non-finite floats (or replacing raw card dumps with sanitized representations for `INVALID` cards) before hashing/logging.

---

## 4. Adversarial Audit Probe Summary

| Probe | Scope | Result | Notes |
|---|---|---|---|
| **Probe 1** | Mandate YAML (`crypto_evrl_lite_c1.yaml`) & cwd-independent threshold resolution | **PASS** | Exact Q6 windows (`2020-01-01..2021-12-31`, `2022-01-01..2024-12-31`, OOS `2025+` blocked), Silo `CR`, Lanes `[L1, L2]`, `perp:stress/robust_1`, all thresholds & budgets match. `OwnStage0To3Judge.evaluate` resolved YAML cleanly from `cwd=$env:TEMP` and failed closed (`PolicyViolationError`) on unknown and mutated `ResearchMandate`. |
| **Probe 2** | Card Validator (`card_validator.py`) | **FAIL (MAJOR-1)** | Missing/blank `minimal_trade_representation`, `falsification`, `cost_feasibility` (`basis`/`provenance`), invalid `auxiliary_predictions` status, `UNRESOLVED` vs `SPECIFIC` competing-explanation rules (including duplicate IDs & 0 `NON_MECHANISM`) all pass. **Gap**: `auxiliary_predictions=[]` passes for both `UNRESOLVED` and `SPECIFIC`. |
| **Probe 3** | P0-07 5-Class Triage (`triage.py`) | **PASS (with MINOR-3)** | Zero `0~2` point-sum or LLM self-score ranking (`sum()` / `score` absent). Fixed 7-step order verified: invalid card -> `HARD_BLOCK` (`BLOCKED_DATA` incl. `NOT_PIT`, `BLOCKED_EXECUTION` for `R-19`, maker capability, 0bp/sub-floor one-way & round-trip taker fee, `BLOCKED_POLICY`) -> type-aware soft cost (`CONDITIONAL_STRESS`, `EVENT_WINDOW`, `A2 Carry`, `A3`) -> `EXACT_DUPLICATE` vs `replication=True` against real Zone A ledger -> 5-class classification -> `m_limit` ordering (`cost`, `PIT_VERIFIED > AVAILABLE`, family/route diversity, `CROWDED` tie-break, overflow -> `DEFERRED` with zero queue) -> uniform `Random Audit` across seeds + `Disagreement Audit` in both directions logged in `TRIAGE_BATCH`. Zone B ledger rejected. |
| **Probe 4** | `root_id` Refinement Cap & Spec Lock (`registration.py`) | **PASS** | Against real Zone A ledger: v1 (count=0) + v2 (count=1) + v3 (count=2) succeed; v4 raises `RefinementLimitExceededError`. Bypass vectors (new `card_id` + bumped version, new `card_id` + `is_refinement=False`, Zone B ledger, mutated re-registration) all blocked cleanly. |
| **Probe 5** | Stage 0–3 Own Judge & SQLite `verdicts` Persistence (`own_judge.py`) | **FAIL (MAJOR-2, MAJOR-3; MINOR-1, MINOR-2)** | All valid/invalid/blocked/refuted/inconclusive branches persisted to real Zone A `verdicts` with zero `IntegrityError`. Leakage (`False` & non-bool), `NaN`/`Inf`/`bool` NAV/cost, Stage 3 cost enforcement (`perp:stress/robust_1` on both `cost_result.method` and `mvs_result['nav_cost_model']`, `0% fee` never flips failure), OR-gate (`Calmar>=2.0` / `Sharpe>=1.0`), MaxDD `<=0.25` cap, and `UD-01` zero-queue verified. **Gaps**: `record_verdict` permits Zone B writes and mismatched version/root; Stage 3 Calmar-pass `ADVANCE` leaks `refutation_ci_upper`/`refutation_evidence_ref`. |

---

## 5. Verdict & Next Action

- **Verdict**: `FAIL` (`blocker_count: 0`, `major_count: 3`)
- **Attestation**: Not created (per mandatory review policy).
- **Required for Attempt 2 PASS**: Resolve `MAJOR-1`, `MAJOR-2`, and `MAJOR-3` (and ideally `MINOR-1`..`MINOR-3`), add targeted regression tests in `tests/unit/test_triage_and_own_judge.py`, and re-verify with `pytest`, `mypy --strict`, and `tools/dev_gate.py --task T1B_07`.
