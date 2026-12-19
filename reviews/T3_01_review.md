# T3_01 Review — Attempt 1 (cross-family adversarial)

- **Task**: `T3_01` Full EVRL (Research Map auto-update, adaptive slots, SUSPECT propagation, Reopen Audit, process statistics)
- **Implementer**: openai / codex / gpt-6.2-sol, commit `64533b1`
- **Reviewer**: anthropic / claude / claude-opus-5-5
- **Base**: `main`

## Verdict: FAIL

- `blocker_count`: 0
- `major_count`: 3
- `minor_count`: 5
- `nit_count`: 7

No attestation is issued (`major_count > 0`).

## Commands run (actual output)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_full_evrl_map.py -q` | `43 passed in 19.61s` |
| `uv run mypy --strict <4 modules> tests/unit/test_full_evrl_map.py` | `Success: no issues found in 5 source files` |
| `uv run python tools/dev_gate.py --task T3_01` | all 8 checks `[ OK ]`, `GATE PASSED`, exit `0` |
| `git diff --name-only main...HEAD` | exactly the 6 owned paths |
| `git diff --check main...HEAD` | exit `0`, no output |
| `git -C crypto_research rev-parse --short HEAD; status --porcelain` | `59e13d6`, clean |
| `git -C GenomicWQB rev-parse --short HEAD; status --porcelain` | `2f57dd2`, clean |
| `grep xfail/skip/approx` in test file | none |
| `grep except` in the 4 modules | none (no swallowed exceptions) |
| `grep SIGNAL_POOL/DORMANT/PILOT_ELIGIBLE/NEAR_MISS/queue/revive/reactivat` in diff | none |

## What was confirmed

- Every signature in spec §4 matches (`DeterministicResearchMap`, `AdaptiveSlotAllocator.compute_next_campaign_slots/allocate`, `ReopenAuditor.select_audit_target`, `ProcessStatsAggregator.compute_stats`). The extra `AdaptiveSlotAllocator.__init__(slots=None, *, ledger=None)` is additive.
- All 5 required tests from spec §7 exist and pass.
- **UD-01**: `update_from_verdicts` maps only `REFUTED_IN_SCOPE→REFUTED`, `INCONCLUSIVE+REJECT→REJECTED_INCONCLUSIVE`, and `SUPPORTED_IN_SCOPE→SUPPORTED`, so the two rejection kinds stay separate. `ReopenAuditor` and `is_refuted_scope_reopenable` accept only `REFUTED`, and `REFUTED_IN_SCOPE`, `REJECTED_INCONCLUSIVE`, `EVIDENCE_GAP` and SUSPECT are excluded. The REFUTED-only restriction matches spec §4.3/§5.4 and canon 09 §4.6. Neither API writes state or creates a queue. The auditor only selects, and reopen still requires a material change (≥6 months, cost, O12, replication conflict) and a new Card. The diff contains no preservation or reactivation queue.
- **R-20**: none of the four modules imports or calls an LLM, and there is no API that sets a label directly.
- **R-25/F03**: `test_scope_verdict_does_not_block_new_measurement_in_same_cell` shows Triage still accepts a new measurement while the cell is `HAS_REJECTED_SCOPES`.
- **Determinism**: probe P2 ran the same map update and SUSPECT propagation on two fresh ledgers. Every table was identical apart from wall-clock timestamp columns (`event_timestamp_utc`, `created_at_utc`, the timestamp inside `event_json`).
- **Append-only**: SUSPECT writes new `scope_verdicts`, `lessons` and `knowledge_atoms_meta` rows, plus `CARD_SUSPECT` events. Every map-label change goes to `map_cells_history`. `map_cells` is updated in place, but that table is a mutable projection by registry design (it is not in `APPEND_ONLY_TABLES`).
- **SUSPECT propagation** reaches grandchild cards, lessons, atoms (through `lesson_refs`) and the cell, and leaves the unrelated card and atom alone. A repeat call writes nothing. INVALID-verdict and supersedes triggers both work on the controller snapshot.
- **Slots**: `RANDOM == 1`, `OPEN_DISCOVERY >= 1`, every route `>= 1` and `K == 12` are enforced. Each route changes by at most ±1, and the §6 fallback (next donor above the floor) is implemented and tested.
- **UD-02**: there is no module-level mutable state, no global DB and no lock service. Everything reads the researcher's local ledger.
- **Zone handling**: `core.zones` has no record-level filter. The physical guard is the per-zone ledger file plus the registry's `trg_*_zone_guard` triggers and its identity check on every writer. The map and slot modules refuse a non-Zone-A ledger, and the process-stats behaviour is covered under MINOR-1.

## Mutation probes (each guard disabled in place, test file re-run, file restored)

The probe script lives at `C:\Users\박제형\AppData\Local\Temp\claude\s\064165233865\scratchpad\mutate.py`. After the run, `git status --porcelain` was empty.

| ID | Guard | Result |
|---|---|---|
| M01 | map `__init__` Zone A (`research_map.py:137`) | KILLED |
| M02 | similarity threshold (`:138-142`) | KILLED |
| M03 | `_require_dev(ledger)` in update (`:152`) | SURVIVED (unreachable, see NIT-1) |
| M04 | same-ledger check (`:153-154`) | KILLED |
| M05 | verdict Zone A (`:155-157`) | KILLED |
| M06–M08 | skip non-VALID / INCONCLUSIVE non-REJECT / missing id | KILLED ×3 |
| M09 | scope/outcome conflict (`:177-186`) | KILLED |
| M10 | projection CAS `rowcount != 1` (`:129-130`) | **SURVIVED** |
| M11–M12 | blank run / reason | KILLED ×2 |
| M13 | `MapCellRecord.model_validate` (`:297`) | **SURVIVED** |
| M14–M16 | reopenable REFUTED / not SUSPECT / ≥6 months | KILLED ×3 |
| M18 | transitive derived lineage | KILLED |
| S01, S03–S09, S12–S14 | slot zone / route set / positive int / RANDOM / total / fraction / family counts / arm<30 / floor donor / touched / SUSPECT atom | KILLED |
| S02 | constructor `_validate_slots(self._slots)` (`adaptive_slots.py:83`) | **SURVIVED** |
| S10 | performance range filter (`:50-51`) | **SURVIVED** |
| S11 | strict-improvement transfer (`:140`) | SURVIVED (MINOR-4) |
| S15 | BLOCKED cell filter in `allocate` (`:181`) | **SURVIVED** |
| R01–R02 | reopen REFUTED-only / SUSPECT | KILLED |
| P01, P09, P12, P13, P18 | ledger zone / verdict dev filter / run stage / run dev filter / ZONE_B denylist | KILLED |
| P02–P08, P10, P11, P14–P17, P19, P20 | see MAJOR-1 | **SURVIVED** |

## Findings

### MAJOR-1 — Process-statistics P18 exclusions are mostly unprotected by tests (15 surviving guards; one shown to leak)

- **Files**: `research/cycle/process_stats.py:47-50, 87-89, 110, 121-123, 152-153, 165, 175, 187, 238, 268`, and the test at `tests/unit/test_full_evrl_map.py:681-696`
- **Reproduction**: disable any one of these guards and the full test file still passes (43 passed):
  - P02: the cards `_development` filter (`:89`)
  - P03: the lifecycle mask that hides `OOS_EVALUATED/LIVE_PILOT_READY/REJECTED` (`:87-88`)
  - P04: the events filter (`:110`)
  - P05: the trials filter (`:121`)
  - P06: the trials→runs stage>3 exclusion (`:122-123`)
  - **P07: the verdict `stage BETWEEN 0 AND 3` filter (`:152`)**
  - P08: `evidence_class = 'NOT_EVALUATED'` (`:153`)
  - P10/P11: the EDA filters (`:165`, `:175`)
  - P14: the budget filter (`:187`)
  - P15: payload `stage <= 3` (`:49`)
  - P16: `prospective` (`:50`)
  - P17: `OOS_*` glob (`:47-48`)
  - P19: `INSUFFICIENT if n < 30` changed to `n < 2` (`:268`); spec requires `<30`
  - P20: survivors counting `execution_status == 'VALID'` (`:238`)
- **Leak demonstrated**: insert into a Zone A ledger one card plus a `stage=4` verdict with `failure_tags_json=["IMPL_DEFECT"]` and `payload_json={}`. With P07 in place, `implementation_defects == 0`. With P07 removed, `implementation_defects == 1`. The SQL stage column is the only barrier, because the payload carries no stage or zone tag and `evidence_class` defaults to `NOT_EVALUATED`.
- **Why the test misses it**: `test_process_stats_excludes_zone_b_and_oos_results` inserts stage 4/5 verdicts. But the aggregator only outputs `stage0..3_*` keys, and those verdicts carry no failure tags or same-spec report. The equality assertion therefore cannot see a stage 4/5 leak, so this required test (spec §7.5, invariant §5.5) is ineffective for Stage 4/5.
- **Required fix**: add a test for each exclusion path. Each test needs a Stage-4/5, Zone B, OOS or prospective row that would change an *emitted* field: `implementation_defects`, `same_spec_*`, `N_raw`, `eda_*`, `compute_cost`, `triage_pass_ratio`, `valid_card_ratio` (for example, lifecycle `REJECTED` after OOS must not change it) and `cards_generated`. Also add a 29-card arm that is `INSUFFICIENT`, a 30-card arm that is `SUFFICIENT`, and an `ADVANCE`+`INVALID` verdict that is not a survivor. Each test must fail when its guard is removed.

### MAJOR-2 — Surviving map and slot rejection guards

- **Files**: `research/map/research_map.py:129-130, 297` and `research/cycle/adaptive_slots.py:50-51, 83, 181`
- **Reproduction**: disable each guard alone and all 43 tests still pass:
  - M10: the projection compare-and-swap. It is reachable at `_CycleLedger.publish` time if the live `map_cells` row changed after the snapshot was taken. Without it, the replay silently does nothing and the projection drifts from `map_cells_history`.
  - M13: `MapCellRecord.model_validate`. It is reachable with a card whose `silo` is not in `SiloId`, or whose `representation` is not an allowed literal. The `cards` table stores both as free text.
  - S02: constructor validation. `AdaptiveSlotAllocator({**EVRL_LITE_DEFAULT_SLOTS, "RANDOM": 2, "R01": 2})` is accepted without it, and `allocate` then emits two RANDOM slots, which violates P1-02/D03 (RANDOM == 1).
  - S10: the range filter on eligible arms.
  - S15: the BLOCKED-cell exclusion from the context in `allocate`.
- **Required fix**: add one test per guard that asserts the specific error or exclusion: a stale-projection publish raising `AppendOnlyViolationError("map cell projection changed during publication")`, an invalid silo or representation raising `ValidationError`, an invalid constructor plan raising `ValueError` with the RANDOM / total / route-set message, malformed arms (see MAJOR-3), and a BLOCKED cell never appearing in any slot `context`.

### MAJOR-3 — Silent fallback on missing or corrupt adaptive-slot inputs (AGENTS.md §4.8)

- **Files**: `research/cycle/adaptive_slots.py:40-52` (`_performance`), `:55-61` (`_concentration`), and `research/cycle/process_stats.py:59-67` (`_number`) and `:271`
- **Reproduction** (probe P4): `compute_next_campaign_slots(DEFAULT, [arm("R01", cards=30, stage2_survivors=99, cost=100), arm("R04", 30, 5, cost=None), arm("R02_R03", 30, 1, cost=-1)], 0.0)` returns the unchanged plan with no error. An arm with 30 or more Cards and impossible figures (survivors > cards, cost ≤ 0, ratio outside [0,1]) is dropped silently. So is an arm whose cost was never measured, which `ProcessStatsAggregator` emits as `compute_cost=None` when no run carries a cost (`process_stats.py:271`). The pre-registered ±1 rule then quietly does not run, and nothing records why. Similarly, `_number` silently discards negative costs and tokens. `_concentration` passes `mechanism_family_counts` straight to `Counter.update` without type or sign checks: a list is counted element-wise and negative counts are accepted.
- **Required fix**: raise `ValueError` for an eligible arm (≥30 Cards) with out-of-range or non-numeric figures, and for non-mapping, non-integer or negative family counts. For an arm that is eligible but lacks a cost measurement, either raise or return or record an explicit `SKIPPED_MISSING_COST` reason. Do not drop it silently. In the aggregator, reject negative cost or token values instead of discarding them. Add tests.

### MINOR-1 — `compute_stats` returns `[]` for a Zone B/C ledger instead of refusing

- **File**: `research/cycle/process_stats.py:80-81`
- **Reproduction** (probe P6): `ProcessStatsAggregator().compute_stats(<Zone C ledger>, "dev")` returns `[]`. Nothing is read, so P18 holds. But a misrouted caller gets "no data" rather than an error, while `DeterministicResearchMap` and `AdaptiveSlotAllocator` raise `ZoneAccessDeniedError` in the same situation.
- **Required fix**: raise `ZoneAccessDeniedError("process statistics require a Zone A ledger")` and update `test_process_stats_never_uses_non_development_ledgers`.

### MINOR-2 — CROWDED "most recent cycle" is chosen by lexicographic campaign id

- **File**: `research/map/research_map.py:86-90, 343`
- **Reproduction** (probe P1): cell cards in `CR_C9:5` (2 of 2 similar), inserted first, then `CR_C10:1` (0 of 2 similar). The label comes out `CROWDED`, because `max(("CR_C9",5), ("CR_C10",1))` picks C9. The mandate id `CR_EVRL_LITE_C1` will reach `…C10`.
- **Required fix**: order recency by ledger insertion (`seq_id`) or by the cycle plan's chronological index, not by the campaign string. Add a test.

### MINOR-3 — `ReopenAuditor` honours an amendment that changes a verdict's outcome (UD-01 hardening)

- **File**: `research/cycle/reopen_audit.py:39-42`
- **Reproduction** (probe P3): `[{verdict_id:"x", seq_id:1, outcome:"REJECTED_INCONCLUSIVE"}, {verdict_id:"x", seq_id:2, outcome:"REFUTED"}]` selects the REFUTED row. `DeterministicResearchMap` refuses such a conflict, but `scope_verdicts` accepts inserts from any registry caller. An identity whose history contains a non-REFUTED outcome is therefore a possible way to route an inconclusive rejection into Reopen Audit.
- **Required fix**: fail closed. Raise, or exclude the identity, when the outcomes for one `verdict_id` differ across rows. Add a test.

### MINOR-4 — Tie-transfer guard untested

- **File**: `research/cycle/adaptive_slots.py:140`
- **Reproduction**: S11, replacing `scores[recipient] > scores[donor]` with `True`, survives. With equal scores where the alphabetically first scored route sits at 1 slot (for example `OPEN_DISCOVERY` 1 and `R01` 3 with identical metrics), a slot moves even though neither arm is better.
- **Required fix**: add a test where two eligible arms with identical metrics leave the plan unchanged.

### MINOR-5 — The `similar_link` input has no producer

- **Files**: `research/map/research_map.py:347`, `research/cycle/process_stats.py:224`, `research/cycle/adaptive_slots.py:47`
- **Reproduction**: `grep -rni similar research core registry`, excluding the T3_01 files, finds nothing. No upstream module writes `payload.similar_link` on cards. In real campaigns, CROWDED can therefore never fire, `similar_link_ratio` is always 0, and the novelty term in slot adaptation is constant. Only the hand-built test fixtures exercise it.
- **Required fix**: document the `cards.payload_json.similar_link` contract in the module docstring and name the producing task, or derive the value from the Triage `TRIAGE_BATCH` link decisions that already exist.

### NIT-1 — Redundant guard

`research_map.py:152`: `_require_dev(ledger)` in `update_from_verdicts` cannot be reached. The same-`db_path` check, the constructor's Zone A check and the registry's identity check on every writer already exclude a foreign zone. That is why M03 survives. Remove it or keep it as documented defence-in-depth.

### NIT-2 — Private registry and controller internals

`research_map.py:23, 49, 55, 320` and `adaptive_slots.py:161` use `ledger._writer`, `ledger._reader`, `_CycleLedger` and `ledger._journal`. This couples the modules to private APIs in modules T3_01 does not own.

### NIT-3 — Hard-coded event metadata

`research_map.py:524-528` hard-codes `policy_version="T3_01"` and `node_id="local"` in `CARD_SUSPECT` events. Take both from the ledger or policy context.

### NIT-4 — Sticky SUSPECT status and active-candidate flag

`research_map.py:279-281, 339`: a cell's payload `status: SUSPECT` and a scope's `active_candidate` are never cleared after recomputation. Document this as intended, or add a recomputation path.

### NIT-5 — Numeric verdict ids collide with seq ids

`research_map.py:546-549`: `is_refuted_scope_reopenable` treats a `scope_verdict_id` that equals some row's `seq_id` as a sequence reference. A purely numeric `verdict_id` would be resolved to a different row.

### NIT-6 — Supersedes trigger is not limited to peers

`research_map.py:229-234`: any event that supersedes an event whose payload has a `run_id` triggers SUSPECT. Canon 09 §4.2 names peer supersedes, so this should filter on peer provenance (`actor` / `node_id`). No local producer exists today.

### NIT-7 — Root-card exclusion is untested

M17 (`research_map.py:427`, `version not in roots`) is an equivalent mutant on the current fixture. Add a case where the root card carries `source_runs` containing the invalid run, and assert that the root is not listed under `cards`.

## Required for attempt 2

Fix MAJOR-1, MAJOR-2 and MAJOR-3: add tests that each fail when their guard is removed, and replace the silent fallbacks with explicit errors or recorded reasons. Then re-run the gate. The MINOR findings are recommended.
