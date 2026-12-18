---
task_id: T1B_08
commit_sha: ec78946a298a60aeea338c45d44b875b4adfc607
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 0
major_count: 4
---

# T1B_08 Cross-Family Adversarial Review (`antigravity / gemini-4-neon`)

## Verdict: `FAIL` (`blocker_count: 0`, `major_count: 4`)

The overall architecture of `research/cycle/` is well-structured and passes all Zone A isolation, context-snapshot separation, cross-family exclusion, `UD-01` / `UD-03` / `R-04` governance, quota-exhaustion budget settlement, CLI packaging hygiene, `pytest`, `mypy --strict`, and `dev_gate.py --task T1B_08` checks. However, adversarial code inspection and live runtime probes uncovered **4 MAJOR functional defects** inside `T1B_08`'s owned files that break knowledge retrieval in `ORIENT`, fallback context packs in `FixedSlotAllocator`, bounded Cross-EDA error/policy handling in `_explore()`, and `09 §4.1` (`P1-03`) lesson categorization in `AutopsyAndLessonExtractor`.

---

## Findings

### MAJOR-1 — Broken FTS5 Query Syntax in `_orient()` Always Returns 0 Knowledge Atoms
- **File**: `research/cycle/controller.py` (line 403)
- **Defect**: `_orient()` queries `self._knowledge.search("crypto OR funding OR momentum", limit=12)`. However, `FTSKnowledgeStore.search()` (`research/knowledge/fts_store.py:55-58`) passes every query through `_sanitize_fts_query()`, which extracts all `\w+` tokens and joins them with `" AND "` as quoted prefix terms:
  ```text
  "crypto"* AND "OR"* AND "funding"* AND "OR"* AND "momentum"*
  ```
  As a result, an atom only matches if it contains **all** of `"crypto"`, `"or"`, `"funding"`, and `"momentum"` simultaneously.
- **Live Probe Evidence**: Indexing all 26 real knowledge atoms under `knowledge/` (`knowledge/atoms/*.yaml`) into a fresh `FTSKnowledgeStore`:
  - `store.search("crypto OR funding OR momentum", limit=12)` → **`0` hits**
  - Single-term searches: `crypto` → `3` hits, `funding` → `2` hits, `momentum` → `1` hit.
- **Impact**: `R02_R03` (Mechanism/Constraint-first), `R04` (Analogy & Academic), and `OPEN_DISCOVERY` (Pool C) silently receive zero knowledge atoms during `ORIENT` even when `FTSKnowledgeStore` is populated.
- **Recommended Fix**: Query each keyword separately (e.g., `("crypto", "funding", "momentum")`), merge and deduplicate results by `atom_id` in deterministic order, and slice to `limit=12`. Add a unit test verifying populated `FTSKnowledgeStore` atoms flow into `_orient()` and `FixedSlotAllocator`.

### MAJOR-2 — `FixedSlotAllocator` Fallback to `"R03"` Drops Pool A/C Context Pack
- **File**: `research/cycle/slot_allocator.py` (lines 20–27, 68–90)
- **Defect**: `_FALLBACK` maps `"R01"`, `"R04"`, and `"R05"` to `"R03"`, while `pools` defines the Pool A/C atom pool under key `"R02_R03"` (and has no `"R03"` key). When a primary pool is empty, line 89 executes:
  ```python
  pool = pools.get(effective, [])
  ```
  `pools.get("R03", [])` always returns `[]`, even when `pools["R02_R03"]` is populated.
- **Live Probe Evidence**: Passing `available_map_cells = [{"atom_id": "a1", "pool": "A", "analogy": False}, {"atom_id": "c1", "pool": "C", "analogy": False}]` with empty observations/contradictions/lessons:
  - Slots 4–6 (`route=R02_R03`, `effective_route=R02_R03`) → `ctx_len=2`
  - Slots 1–3 (`route=R01`, `effective_route=R03`), Slots 7–8 (`route=R04`, `effective_route=R03`), Slot 10 (`route=R05`, `effective_route=R03`) → **`ctx_len=0`**
- **Impact**: Violates `09 §3.3` / `T1B_08 §4.1` fallback context-pack routing (`R01->R03`, `R04->R03`, `R05->R03`): fallback slots lose their Pool A/C context items.
- **Recommended Fix**: Resolve `"R03"` fallback lookups to `pools["R02_R03"]` (e.g., map `"R03"` to `pools["R02_R03"]` when resolving fallback pools while keeping `"effective_route": "R03"`). Add a unit test asserting non-empty Pool A/C context on `R01->R03`, `R04->R03`, and `R05->R03` fallbacks.

### MAJOR-3 — `_explore()` Crashes Cycle on `BudgetExceededError` and Mishandles Empty `mandate.allowed_statistics`
- **File**: `research/cycle/controller.py` (lines 464–466, 506–513)
- **Critical Cross-EDA Audit Finding**:
  - **Upstream Campaign 1 mismatch confirmed (non-`T1B_08`)**: `policies/mandates/crypto_evrl_lite_c1.yaml` (owned by `T1B_07`) declares `allowed_statistics: [mvs_bundle, pessimistic_cost_and_c_star, nav_metrics, same_spec_placebo, hac, feature_ablation]` and `allowed_dataset_ids: [crypto_legacy_campaign_1]`, whereas `research/observation/cross_eda.py` / `eda_runner.py` (owned by `T1B_04`) require `ALLOWED_STATISTICS` (`mean_return`, `median_return`, `t_stat_hac`, `hit_rate`, `rank_ic`, `dispersion`, `quantile_spread`, `cond_2x2_contrast`) and `CryptoLegacyDataBridge` dataset names (`bars_1m`, `funding`). Thus under the current Campaign 1 mandate YAML, zero Cross-EDA queries can pass `BoundedEDARunner`, which is an upstream `T1B_04`/`T1B_07` policy mismatch outside `T1B_08`'s `owned_paths`.
  - **Happy-path Cross-EDA verified**: When tested with a matching mandate (`allowed_statistics=["mean_return"]`, `allowed_dataset_ids=["bars_1m"]`), `_explore()` invokes `eda_plan -> BoundedEDARunner.execute_request -> eda_interpret`, caps at 3 attempts (`EDA_CAP_REACHED`), logs 3 `eda_requests` rows, and returns 3 `EDA_RESULT` items.
  - **Two defects inside `controller.py._explore()`**:
    1. **Uncaught `BudgetExceededError` aborts the cycle**: Line 512 catches only `(PolicyViolationError, LookaheadViolationError)`. When `BoundedEDARunner.execute_request()` rejects an LLM-generated `EDARequest` for invalid `expected_evaluated_cells` (`< max_lag + 1`) or insufficient remaining Search budget (`eda_runner.py:225, 242`), it logs the `REJECTED` attempt and raises `BudgetExceededError`, which crashes the entire cycle instead of cleanly stopping the EDA sub-loop per `09 §3.1b`.
       - **Live Probe Evidence**: Returning `expected_evaluated_cells: 0` from `eda_plan` raised uncaught `BudgetExceededError: EDA requires a reservation for at least 1 cells`.
    2. **Empty `mandate.allowed_statistics` disables Cross-EDA**: `eda_runner.py:185` (`if mandate.allowed_statistics and req.statistic not in mandate.allowed_statistics:`) treats an empty `allowed_statistics` list (the schema default on `ResearchMandate`) as permitting all `ALLOWED_STATISTICS`. `controller.py:464` does `ALLOWED_STATISTICS.intersection(self.mandate.allowed_statistics)`, which returns `[]` and skips Cross-EDA (`NO_MANDATE_APPROVED_CROSS_EDA_STATISTIC`).
- **Recommended Fix**:
  1. Catch `BudgetExceededError` alongside `(PolicyViolationError, LookaheadViolationError)` in `_explore()` and return `(results, "EDA_REQUEST_REJECTED")` (or `"EDA_BUDGET_EXHAUSTED"`).
  2. Treat empty `self.mandate.allowed_statistics` as `sorted(ALLOWED_STATISTICS)` to match `eda_runner.py:185`.
  3. Add unit tests covering bounded Cross-EDA execution (`<= 3` cap), `BudgetExceededError` graceful termination, and empty `allowed_statistics`.

### MAJOR-4 — `AutopsyAndLessonExtractor.run_autopsy()` Blocks `MECHANISM_EVIDENCE` (and `BOUNDARY_CONDITION` / `COMPETING_EVIDENCE` / `CONTRADICTION`) on Rejected Stage 2–3 Verdicts
- **File**: `research/cycle/autopsy.py` (lines 302–310)
- **Defect**:
  ```python
  additional_categories = {
      LessonType.BOUNDARY_CONDITION,
      LessonType.MECHANISM_EVIDENCE,
      LessonType.COMPETING_EVIDENCE,
      LessonType.CONTRADICTION,
  }
  proposed = LessonType(learned.get("type", category.value))
  if category is LessonType.DEV_POSITIVE_PATTERN and proposed in additional_categories:
      category = proposed
  ```
  Per `09 §4.1`, `MECHANISM_EVIDENCE` is explicitly defined as **"보조예측 통과 + 순수익 실패"** (auxiliary prediction passed, net return failed — i.e. `VALID + INCONCLUSIVE + REJECT + ECONOMIC_THRESHOLD_NOT_MET`), and `BOUNDARY_CONDITION`, `COMPETING_EVIDENCE`, and `CONTRADICTION` likewise apply to `VALID` Stage 2–3 non-advancing verdicts. Gating `additional_categories` solely on `category is LessonType.DEV_POSITIVE_PATTERN` (which requires `VerdictDecision.ADVANCE`) makes `MECHANISM_EVIDENCE` unreachable for its canonical definition.
- **Live Probe Evidence**: On a Stage 3 `VALID + INCONCLUSIVE + REJECT` verdict with `failure_tags=["ECONOMIC_THRESHOLD_NOT_MET", "COST"]` where `symmetric_autopsy` returned `{"type": "MECHANISM_EVIDENCE", "failed_prediction": "primary", "supported_competing_explanation": "CE1"}`, `run_autopsy()` discarded `MECHANISM_EVIDENCE` and emitted `type=ECONOMIC_REJECT`.
- **Recommended Fix**: Allow `proposed in additional_categories` when `verdict.execution_status is ExecutionStatus.VALID` and `category in {LessonType.DEV_POSITIVE_PATTERN, LessonType.ECONOMIC_REJECT}` (and allow `CONTRADICTION` on `CLOSED_SCOPE` when appropriate), while preserving deterministic enforcement of `IMPL_DEFECT`, `DATA_GAP`, and `EVIDENCE_GAP` for `INVALID` / insufficient-evidence verdicts. Add a unit test verifying `MECHANISM_EVIDENCE` is preserved on a valid `ECONOMIC_REJECT` Stage 3 verdict.

---

## Minor / Informational Notes (Non-Blocking)
1. **Cycle 1 `R01` slots in `_generate()` (`controller.py:567`)**: Because `_orient(1)` precedes `_observe()`, `R01` slots fall back to `effective_route="R03"` in Cycle 1 and do not receive Cycle 1 observations (consistent with `09 §2`'s "previous observation" input to `ORIENT`, and once MAJOR-2 is fixed they will receive Pool A/C fallback atoms; Cycle 2+ `R01` slots receive observations).
2. **Upstream policy coordination (`T1B_04` vs `T1B_07`)**: Before `T1B_09` E2E, align `policies/mandates/crypto_evrl_lite_c1.yaml` (`allowed_statistics`, `allowed_dataset_ids`) with `research/observation/eda_runner.py` (`cross_eda.ALLOWED_STATISTICS`, `bars_1m`/`funding`) if Campaign 1 is expected to execute live Cross-EDA.
3. **Standalone `AutopsyAndLessonExtractor` coupling (`autopsy.py:257-266`)**: When instantiated without `skill_runner`, it reads `self._skill_dir.parent / "policies/mandates/crypto_evrl_lite_c1.yaml"` and private attributes `self._gateway._budget` / `self._gateway._ledger`. Works in the standard layout, but worth noting if reused across mandates.

---

## Verification Summary

### Mandatory Commands
All run with `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1` on commit `ec78946a298a60aeea338c45d44b875b4adfc607`:
- `uv run pytest tests/unit/test_evrl_lite_cycle.py -q` → **PASS** (`8 passed in 218.50s`, exit `0`)
- `uv run mypy --strict research/cycle tests/unit/test_evrl_lite_cycle.py` → **PASS** (`Success: no issues found in 6 source files`, exit `0`)
- `uv run python tools/dev_gate.py --task T1B_08` → **PASS** (`GATE PASSED`, all 7 checks OK, exit `0`)

### Adversarial Live Probes (executed from `$env:TEMP`, cleaned up afterwards)
- **Packaging & CLI Hygiene**:
  - `uv run --project <worktree> python -c "import research.cycle, ..."` from `$env:TEMP` → **PASS** (exit `0`, zero unpackaged `skills` imports, `use_sandbox: bool = True` default on `run_cycle` and `run_campaign`).
  - `uv run --project <worktree> python -m research.cycle.cli run --help` from `$env:TEMP` → **PASS** (exit `0`).
  - `uv run --project <worktree> python -m research.cycle.cli run --offline-fixture --cycles 1 --ledger-path <tmp> --json` from `$env:TEMP` → **PASS** (exit `0`, `status: COMPLETED`, all 10 steps recorded).
- **Slot Allocator & Protocols**:
  - `EVRL_LITE_DEFAULT_SLOTS` sum=12 exact distribution & order-invariant determinism → **PASS**.
  - Custom `SlotAllocatorProtocol` and `MapUpdaterProtocol` swap-in → **PASS**.
  - Fallback `"R03"` Pool A/C context lookup → **FAIL** (MAJOR-2).
- **Knowledge Store FTS5 in `_orient()`**:
  - Real 26-atom corpus with `"crypto OR funding OR momentum"` → **FAIL** (`0` hits; MAJOR-1).
- **Cross-EDA `_explore()`**:
  - Matching mandate (`mean_return`, `bars_1m`) bounded loop cap `<= 3` (`EDA_CAP_REACHED`, 3 `eda_requests`) → **PASS**.
  - `BudgetExceededError` handling & empty `allowed_statistics` handling → **FAIL** (MAJOR-3).
- **Context Isolation, Cross-Family Audit & Autopsy**:
  - Separate `ContextCompiler` snapshots for `implement_and_debug` (`FRESH`), `falsification_audit` (`BLIND_AUDIT`), `symmetric_autopsy` (`EMPIRICAL`), with `exclude_family=impl_family` → **PASS**.
  - `falsification_audit` `confirmed_defect=True` → Stage 0 `INVALID`, structured `IMPL_DEFECT` (`PROCEDURAL`), 0 LLM autopsy calls → **PASS**.
  - Zone B / OOS / `PASS`-bit contamination rejected fail-closed (`ContextContaminationError`, `PolicyViolationError`, `ZoneAccessDeniedError`) → **PASS**.
  - `MECHANISM_EVIDENCE` preservation on Stage 3 `ECONOMIC_REJECT` → **FAIL** (MAJOR-4).
- **Governance & Failure Invariants**:
  - `OPEN_DISCOVERY` `PROPOSED_NEW` passes; non-`OPEN_DISCOVERY` `PROPOSED_NEW` raises `PolicyViolationError` → **PASS**.
  - Real CLI quota exhaustion via `ModelGateway` (`quota_exhausted=True`) → `PAUSED_QUOTA`, `0` leaked `RESERVED` rows in `BudgetManager` SQLite, `CYCLE_PAUSED_QUOTA` event appended, `0` partial commits in `cycle_plans`/`observations`/`cards`/`runs`/`trials`/`verdicts`/`lessons`/`scope_verdicts` → **PASS**.
  - Completed-cycle replay idempotency & parameter-mismatch `PolicyViolationError` → **PASS**.
  - Untrusted code rejected under `use_sandbox=False` (`INVALID`) → **PASS**.
  - `R-04` diagnostic warning on 2 consecutive zero-survivor placebo-indistinguishable cycles without halting → **PASS**.
