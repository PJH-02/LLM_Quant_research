---
task_id: T1B_08
commit_sha: f4f9367ca05cd59b29e85a7836f5bd5cd62bf3c7
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# T1B_08 Cross-Family Adversarial Re-Review — Attempt 2 (`antigravity / gemini-4-neon`)

## Verdict: `PASS` (`blocker_count: 0`, `major_count: 0`)

Commit `f4f9367ca05cd59b29e85a7836f5bd5cd62bf3c7` cleanly resolves all **4 MAJOR** findings from Attempt 1 (`b95fb41b45af607ac86ec5d003d962fe55335ce1`) with minimal, targeted changes restricted to `T1B_08`'s owned deliverables (`research/cycle/controller.py`, `research/cycle/slot_allocator.py`, `research/cycle/autopsy.py`, `tests/unit/test_evrl_lite_cycle.py`) and adds comprehensive unit tests covering each fix. Independent code inspection, live runtime probes from `$env:TEMP`, `pytest`, `mypy --strict`, and `dev_gate.py --task T1B_08` all pass with zero regressions.

---

## Attempt 1 Findings — Resolution Verification

### MAJOR-1 — RESOLVED: FTS5 Knowledge Orientation (`research/cycle/controller.py:394-410`)
- **Fix Verified**: `_orient()` now queries `self._knowledge.search(keyword, limit=atom_limit)` separately for each keyword in `("crypto", "funding", "momentum")`, merges and deduplicates deterministically by `atom_id` (`atoms_by_id.setdefault(atom["atom_id"], atom)`), and slices to `atom_limit = 12`. Because `FTSKnowledgeStore.search()` orders by `bm25(atoms_fts), m.atom_id`, the merged sequence is 100% deterministic.
- **Independent Live Probe Evidence**: Indexing all 26 real knowledge atoms from `knowledge/atoms/*.yaml` (3 files):
  - Per-keyword hits: `crypto` → `['M-CSMOM-006', 'M-FORCED-FLOW-001', 'M-CARRY-004']`, `funding` → `['C-FUNDING-8H-001', 'M-CARRY-004']`, `momentum` → `['M-CSMOM-006']`.
  - Merged deduplicated output: 4 unique atoms (`M-CSMOM-006`, `M-FORCED-FLOW-001`, `M-CARRY-004`, `C-FUNDING-8H-001`) flowing into `R02_R03` slots, `R01->R03` and `R05->R03` fallback slots, and `R04` (`ctx_lens=[3, 3]`).
  - Repeated `_orient(1, seed=42)` calls return byte-identical `cycle_plan` and `context_snapshot_id`.
- **Unit Test Coverage**: `test_orient_loads_unique_fts_atoms_into_slots`.

### MAJOR-2 — RESOLVED: `FixedSlotAllocator` R03 Fallback Pool Lookup (`research/cycle/slot_allocator.py:86-90`)
- **Fix Verified**: Fallback lookup now resolves `pools["R02_R03" if effective == "R03" else effective]` while preserving `"effective_route": "R03"` on `R01->R03`, `R04->R03`, and `R05->R03` fallback paths. Every possible fallback target maps to a valid key in `pools`.
- **Independent Live Probe Evidence**:
  - `EVRL_LITE_DEFAULT_SLOTS` sums to 12 with exact distribution (`R01=3, R02_R03=3, R04=2, R06=1, R05=1, RANDOM=1, OPEN_DISCOVERY=1`).
  - Order-invariant determinism verified (reversed `available_map_cells` yields identical slots).
  - With Pool A/C atoms only (`a1`, `c1`), all `R01` (3), `R04` (2), and `R05` (1) fallback slots receive `effective_route == "R03"` and full `["a1", "c1"]` Pool A/C context.
  - With observations only, `R06->R01` resolves observation context cleanly.
- **Unit Test Coverage**: `test_r03_fallback_uses_pool_a_and_c_context`.

### MAJOR-3 — RESOLVED: `BudgetExceededError` & Empty `mandate.allowed_statistics` in `_explore()` (`research/cycle/controller.py:470-472, 520-521`)
- **Fix Verified**:
  - Empty `self.mandate.allowed_statistics` now defaults to `ALLOWED_STATISTICS` (`ALLOWED_STATISTICS.intersection(self.mandate.allowed_statistics or ALLOWED_STATISTICS)`), matching `eda_runner.py:185`.
  - `_explore()` catches `(BudgetExceededError, PolicyViolationError, LookaheadViolationError)` and cleanly returns `(results, "EDA_REQUEST_REJECTED")` without crashing the cycle or leaking budget leases.
- **Independent Live Probe Evidence**:
  - Default `crypto_evrl_lite_c1.yaml` mandate (disjoint upstream `allowed_statistics`, tracked outside `T1B_08`) returns `([], "NO_MANDATE_APPROVED_CROSS_EDA_STATISTIC")` without faking Cross-EDA results.
  - Empty `allowed_statistics=[]` + `allowed_dataset_ids=["bars_1m"]` exposes all 8 `ALLOWED_STATISTICS`, executes up to the `<= 3` cap (`EDA_CAP_REACHED`, 3 `COMPLETED` rows in `eda_requests`), with `0` leaked `RESERVED` rows in budget SQLite.
  - Both invalid `expected_evaluated_cells=0` and mandate search limit exhaustion (`budget_limits={"eda_cells": 1}`) trigger `BudgetExceededError`, are caught cleanly (`EDA_REQUEST_REJECTED`, 1 `COMPLETED` + 1 `REJECTED`), and leave `0` leaked `RESERVED` rows in budget SQLite.
- **Unit Test Coverage**: `test_explore_respects_cap_budget_and_statistics` (`cap`, `budget-rejection`, `empty-statistics`).

### MAJOR-4 — RESOLVED: `AutopsyAndLessonExtractor.run_autopsy()` Lesson Categories (`research/cycle/autopsy.py:309-316`)
- **Fix Verified**: When `verdict.execution_status is ExecutionStatus.VALID`, `run_autopsy()` permits `additional_categories` (`MECHANISM_EVIDENCE`, `BOUNDARY_CONDITION`, `COMPETING_EVIDENCE`, `CONTRADICTION`) on both `DEV_POSITIVE_PATTERN` and `ECONOMIC_REJECT`, and permits `CONTRADICTION` on `CLOSED_SCOPE`, while deterministically locking `IMPL_DEFECT`, `DATA_GAP`, and `EVIDENCE_GAP` for `INVALID` / `DATA_GAP` / `INSUFFICIENT_EVIDENCE` verdicts.
- **Independent Live Probe Evidence**:
  - Stage 3 `VALID + INCONCLUSIVE + REJECT + ECONOMIC_THRESHOLD_NOT_MET`: preserves all 4 `additional_categories`; blocks invalid upgrades such as `DEV_POSITIVE_PATTERN` (stays `ECONOMIC_REJECT`).
  - Stage 3 `VALID + SUPPORTED_IN_SCOPE + ADVANCE`: preserves all 4 `additional_categories`.
  - Stage 3 `VALID + REFUTED_IN_SCOPE + REJECT`: allows `CONTRADICTION`, rejects `MECHANISM_EVIDENCE` (stays `CLOSED_SCOPE`).
  - Stage 3 `VALID + INCONCLUSIVE + REJECT + INSUFFICIENT_EVIDENCE`: stays `EVIDENCE_GAP` with `next_test=None`.
  - Stage 2 `INVALID` (`IMPL_DEFECT` / `DATA_GAP`): ignores model proposal and deterministically emits `IMPL_DEFECT` (`PROCEDURAL`) / `DATA_GAP` (`MARKET`).
  - Zone B verdict raises `PolicyViolationError`.
- **Unit Test Coverage**: `test_stage_three_autopsy_respects_verdict_categories` (`economic-reject`, `insufficient-evidence`, `contradiction`, `closed-scope`).

---

## Baseline Invariants, Scope & CLI Integrity

- **Owned Paths Audit (`git diff --name-only main..f4f9367ca05cd59b29e85a7836f5bd5cd62bf3c7`)**:
  - Touches ONLY the 6 owned deliverable paths (`research/cycle/__init__.py`, `research/cycle/autopsy.py`, `research/cycle/cli.py`, `research/cycle/controller.py`, `research/cycle/slot_allocator.py`, `tests/unit/test_evrl_lite_cycle.py`) plus Attempt 1's `reviews/T1B_08_review.md`.
- **Governance & Isolation Invariants**:
  - Zone A enforcement, separate `ContextCompiler` snapshots (`FRESH` / `BLIND_AUDIT` / `EMPIRICAL`), cross-family `exclude_family` routing, `UD-01` (zero resurrection queues), `UD-03` (`FREEZE_PENDING` handoff without live-trading/submit paths), `R-04` (`DIAGNOSTIC_WARNING` without auto-halt or slot mutation), and `CliQuotaExhaustedError` atomic budget settlement + `CYCLE_PAUSED_QUOTA` all remain intact.
- **CLI Packaging Hygiene from `$env:TEMP`**:
  - `uv run --project <worktree> python -m research.cycle.cli run --help` → exit `0`.
  - `uv run --project <worktree> python -m research.cycle.cli run --mandate ... --cycles 1 --offline-fixture --ledger-path <tmp> --json` → exit `0`, `cycle_idx=1`, `status=COMPLETED`, all 10 steps (`ORIENT`..`UPDATE`) executed cleanly.

---

## Minor / Informational Notes (Non-Blocking)
1. **Upstream Campaign 1 policy alignment (`T1B_04` vs `T1B_07`)**: Outside `T1B_08`'s owned paths, `policies/mandates/crypto_evrl_lite_c1.yaml` `allowed_statistics` / `allowed_dataset_ids` remain disjoint from `research/observation/cross_eda.ALLOWED_STATISTICS` / `bars_1m` — align before `T1B_09` E2E if Campaign 1 is expected to execute live Cross-EDA.
2. **Standalone `AutopsyAndLessonExtractor` fallback (`autopsy.py:257-267`)**: When constructed without `skill_runner`, it defaults to `policies/mandates/crypto_evrl_lite_c1.yaml` and reads private `_budget`/`_ledger` attributes from `gateway`; acceptable for EVRL-Lite C1, worth generalizing if reused standalone across multiple mandates in Phase 2+.

---

## Mandatory Verification Commands

All run in PowerShell 5.1 with `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1` on commit `f4f9367ca05cd59b29e85a7836f5bd5cd62bf3c7`:
- `uv run mypy --strict research/cycle tests/unit/test_evrl_lite_cycle.py` → **PASS** (`Success: no issues found in 6 source files`, exit `0`)
- `uv run pytest tests/unit/test_evrl_lite_cycle.py -q` → **PASS** (`17 passed in 247.38s (0:04:07)`, exit `0`)
- `uv run python tools/dev_gate.py --task T1B_08` → **PASS** (`GATE PASSED`, all 7 checks OK, exit `0`)
