---
task_id: T3_01
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 3
nit_count: 4
---
# T3_01 Review · Cross-family adversarial

**Final: PASS · blocker_count 0 · major_count 0 · minor_count 3 · nit_count 4** (Attempt 2, commit `b083e4b`)

The Attempt 2 re-review comes first, directly below. The Attempt 1 review of `64533b1` (FAIL: 0 BLOCKER, 3 MAJOR, 5 MINOR, 7 NIT) is kept unchanged after it as history.

- All three MAJORs are closed.
- MINOR-1 to MINOR-4 are closed. MINOR-5 is reclassified as a deferred upstream item and is not counted.
- NIT-1, NIT-3, NIT-4, NIT-5, NIT-6 and NIT-7 are closed. NIT-2 carries forward.
- There are three new MINORs and three new NITs. All of them are test-coverage or hardening gaps. None of them is a behavioural defect in the current code.

## Attempt 2 re-review (`b083e4b`)

- **Implementer**: openai / codex / gpt-6.2-sol, commit `b083e4b` on top of the Attempt 1 review `1c4df93`.
- **Reviewer**: anthropic / claude / claude-opus-5-5. This was a read-only audit. Production files were edited in place only by the mutation harness, which restored each one after its run. `git status --porcelain` was empty after every probe batch.
- **Diff since `1c4df93`**: the 4 modules and `tests/unit/test_full_evrl_map.py` (5 files, +626/−81). `research/map/__init__.py` is unchanged.

### Commands run (actual output)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_full_evrl_map.py -q` | `95 passed in 29.09s` |
| `uv run mypy --strict <4 modules> tests/unit/test_full_evrl_map.py` | `Success: no issues found in 5 source files` |
| `uv run python tools/dev_gate.py --task T3_01` | checks 1–7 all `[ OK ]`, `GATE PASSED`, exit `0` |
| `git diff --name-only main...HEAD` | the 6 owned paths plus `reviews/T3_01_review.md` |
| `git diff --check main...HEAD` | exit `0`, no output |
| `crypto_research` / `GenomicWQB` HEAD and status | `59e13d6` / `2f57dd2`, both clean |
| `grep xfail/skip/approx` in the test file | matches only the test name `test_map_skips_…` and the string `SKIPPED_MISSING_COST`; no skip markers and no tolerance |
| `grep except\|SIGNAL_POOL\|DORMANT\|PILOT_ELIGIBLE\|NEAR_MISS\|queue\|revive\|reactivat` in the 4 modules | only `from core.exceptions import …` lines; no swallowed exceptions and no reactivation queue |

### Mutation re-run (task item 1)

- **Harness**: the Attempt 1 harness, with patterns updated to the new source. It is at `C:\Users\박제형\AppData\Local\Temp\claude\s\648976851160\scratchpad\mutate2.py`, and its log is `…\mut2.log` in the same folder.
- **Method**: one mutant at a time, a full-file `pytest -x` run, then a byte-exact restore. `process_stats.py` has CRLF line endings, so its six multi-line patterns were re-run with CRLF matching. All six were then applied and killed.

**All 20 Attempt 1 survivors are now killed**, each by a named test that asserts the specific exclusion or error:

| ID | Guard | Killing test (first failure under `-x`) |
|---|---|---|
| M10 | projection CAS `rowcount != 1` | `test_stale_map_projection_aborts_publish_and_rolls_back_history` (asserts `AppendOnlyViolationError("map cell projection changed during publication")` and rollback of all 3 tables) |
| M13 | `MapCellRecord.model_validate` | `test_invalid_cell_silo_rolls_back_scope_and_projection` (`ValidationError` matching `MapCellRecord.*silo`, all 3 tables empty) |
| S02 | constructor `_validate_slots` | `test_invalid_slot_constructor_plan_never_changes_random` (`RANDOM must have exactly one slot`) |
| S10 (now S10a–S10h) | survivors range, cost > 0, ratio range, missing cost, finite number, family counts, cards type, eligible arm with an unroutable route | `test_corrupt_eligible_arm_raises_without_changing_plans[...]`, `test_corrupt_concentration_counts_raise_without_changing_plan[counts0]`, `test_unknown_eligible_arm_route_raises_without_changing_plan` |
| S15 | BLOCKED-cell filter in `allocate` | `test_blocked_cells_are_excluded_from_seeded_context` |
| S11 | strict-improvement transfer | `test_equal_arm_scores_do_not_transfer_a_slot` |
| P02 | cards `_development` filter | `test_stats_does_not_count_cards_with_incompatible_payload` |
| P03 | lifecycle mask | `test_stats_masks_post_evaluation_lifecycle_before_counting_valid_cards` |
| P04 | events filter | `test_stats_does_not_apply_oos_triage_event` |
| P05 | trials filter | `test_stats_excludes_trials_with_incompatible_provenance[payload]` |
| P06 (P06b, P06c) | trials→runs stage > 3 / run payload | `test_stats_excludes_trials_with_incompatible_provenance[run-stage]` / `[run-payload]` |
| P07 | verdict `stage BETWEEN 0 AND 3` (the leak shown in Attempt 1) | `test_stats_excludes_verdict_before_it_can_add_an_implementation_defect[4-extra0]` (asserts `implementation_defects == 0`) |
| P08 | `evidence_class = 'NOT_EVALUATED'` | `…[2-extra3]` (`INDEPENDENT_OOS`) |
| P10 / P11 / P11b | EDA request, query and joined-request filters | `test_stats_excludes_foreign_eda_requests_and_cells[request]` / `[query]` |
| P14 | budget payload filter | `test_stats_excludes_foreign_budget_settlement_cost` |
| P15 / P16 | payload `stage <= 3` / `prospective` | `…implementation_defect[2-extra5]` / `[2-extra6]` |
| P17 / P17b | `OOS_*` / `PROSPECTIVE_*` globs | `…[2-extra7]` / `[2-extra8]` |
| P19 | `INSUFFICIENT if n < 30` | `test_stats_arm_boundary_is_thirty_cards[29-INSUFFICIENT]` |
| P20 | survivors require `VALID` | `test_stats_invalid_advance_counts_as_evaluation_but_never_survival` |

**Spot-checks of the implementer's other claimed kills are confirmed.** These were all killed:

- map: M01–M09, M11, M12, M14–M18, M19 (PEER_IMPORT-only supersedes), M20 (reopen with conflicting history), M21 (recency by `seq_id`), M22 (exact id before sequence reference), M23 (SUSPECT ref exclusion)
- slots: S01, S03–S09, S12–S14, S17 (inactive-lesson filter)
- reopen: R01–R03
- stats: P01, P09, P12, P13, P18, P18b (`'OOS'` literal), P18c (`'PROSPECTIVE'` literal), P18e (`$.evidence_scope` prefix), P21 (negative cost)

The Attempt 1 table had no survivors left.

Four **new** mutants that neither the Attempt 1 table nor the implementer's 67-check table contained **survived**. These are new probes, not re-runs of earlier survivors, so they are graded on their merits below:

- S16: the R05 recipient branch, which becomes MINOR-A1
- P14b: the `SETTLE` filter, which becomes MINOR-A2
- P18d: the `HISTORICAL_PASS` payload literal, which becomes NIT-A1
- P22: the superseded-verdict filter, which becomes NIT-A2

None of them changes current behaviour. I confirmed the current output of S16 with the probe below. The brief's rule "any survivor is a MAJOR" applies to the Attempt 1 table and to the claimed kills, and that set is fully killed.

### MAJOR-3 / silent drops in the slot path (task item 2)

`compute_next_campaign_slots` now validates every row before it uses that row:

- `_family_counts` requires a mapping of non-blank `str` to non-negative `int`, so a `bool` is refused.
- `_performance` requires an integer `cards_generated >= 0`.
- For eligible arms (30 or more Cards), `_performance` also requires an integer `0 <= stage2_survivors <= cards`, a measured, finite and positive `compute_cost`, and finite ratios in [0, 1].
- An eligible arm whose route is outside the policy raises an error.

All of these raise `AdaptiveSlotInputError`, a `ValueError` subclass. The input lists and the current plan are left unmutated; tests assert both. A missing cost raises with the explicit tag `SKIPPED_MISSING_COST`.

`ProcessStatsAggregator._measured_cost` raises on negative, non-finite or non-numeric cost and token values. It no longer discards them.

`_concentration` raises when the cap is exceeded but no family counts exist.

`allocate` drops only BLOCKED cells, SUSPECT atoms and inactive lessons. All three are specified filters, and each has a killing test (S15, S14, S17).

One residual silent skip remains; it is MINOR-A3.

### MINOR-5 / similarity links (task item 3)

**Decision: this is a deferred upstream item and does not count against T3_01.**

- **What the specification says**: the spec (§4.2) and canon 09 (§3.3 (a), §4.2 CROWDED, §4.4 metrics) make T3_01 a *consumer* of the similarity-link ratio. Canon 09 §3.4.4 places link recording in Triage, where similar cells, mechanisms or behaviours are "links, not duplicates". T3_01 does not own the Triage path, and its spec does not ask it to derive similarity.
- **Producer status**: `grep -rn similar research/`, outside the T3_01 files, still finds no producer.
- **What the implementer did**: the contract (`cards.payload_json.similar_link: bool`, produced by Triage) is now in the `research_map.py` module docstring.
- **Why the fail-closed handling is correct**: a missing flag counts as "no link".
  - For CROWDED, this direction is safe. CROWDED only moves Cards back on ties and never blocks research (R-25/F03), so a missing link can only make a cell *less* deprioritised. It cannot hide or block a cell.
  - For slot adaptation, novelty is the third key in a lexicographic score after efficiency and validity, so a constant novelty term cannot invert an ordering.
- **Remaining gap**: the emitted `similar_link_ratio` cannot distinguish "unmeasured" from "measured zero" (NIT-A3).
- **Follow-up for the orchestrator**: open a Triage follow-up task to persist `similar_link`, and revisit NIT-A3 when that task lands.

### Invariants reconfirmed (task item 4)

- **UD-01**:
  - `ReopenAuditor` keeps a row only when `outcome == "REFUTED"`, the identity has no conflicting outcome history, and neither the row nor its payload status is SUSPECT.
  - `is_refuted_scope_reopenable` additionally requires `all(row.outcome == current.outcome for row in history)`, and an exact `verdict_id` takes precedence over a numeric sequence reference.
  - These paths are killed by R01–R03, M14, M20 and M22.
  - `REJECTED_INCONCLUSIVE`, `EVIDENCE_GAP`, `REFUTED_IN_SCOPE` and SUSPECT rows are excluded in `test_reopen_auditor_selects_only_refuted_never_inconclusive`.
  - Neither API writes state. The 4 modules contain no queue, pool, revive or reactivation construct.
  - `update_from_verdicts` still keeps `REFUTED` separate from `REJECTED_INCONCLUSIVE`.
- **Zone A isolation of process stats (P18)**:
  - `compute_stats` now raises `ZoneAccessDeniedError` on a Zone B or Zone C ledger (P01 is killed).
  - Each source table is filtered by stage and by payload zone, window, stage and prospective tags at 8 JSON path prefixes, and each filter is now pinned by a test that observes an emitted field.
  - `HISTORICAL_PASS` as a payload window literal is the only exception (NIT-A1). It is still excluded today.
- **Determinism**:
  - `probe_det.py` ran the same card, verdict, lesson, atom, update and SUSPECT sequence on two fresh ledgers. `scope_verdicts` (4 rows), `map_cells` (1), `map_cells_history` (2), `lessons` (2), `knowledge_atoms_meta` (2) and `events` (2) were identical once the wall-clock timestamp columns were removed.
  - `compute_next_campaign_slots` returned the same result when the input row order was reversed.
  - Two `allocate` calls with the same seed returned identical output.
- **Append-only**:
  - `UPDATE` on `scope_verdicts` and on `map_cells_history` fails with `append_only_table_mutation_forbidden`.
  - SUSPECT writes new rows, and a repeat call writes nothing; the existing test asserts both.
  - The `map_cells` projection is updated under a compare-and-swap, and a stale publish now aborts and rolls back the whole snapshot (M10 is killed).

### Status of Attempt 1 findings

| Finding | Status |
|---|---|
| MAJOR-1 process-stats exclusions | **Closed**: all 15 guards are killed by targeted tests (see table) |
| MAJOR-2 map and slot guards | **Closed**: M10, M13, S02, S10 and S15 are killed |
| MAJOR-3 silent fallbacks | **Closed**: typed `AdaptiveSlotInputError` and `ValueError` on corrupt or missing inputs; one narrow residual is MINOR-A3 |
| MINOR-1 Zone B/C returns `[]` | **Closed**: raises `ZoneAccessDeniedError` (P01 is killed) |
| MINOR-2 lexicographic recency | **Closed**: uses `seq_id`; `test_crowding_uses_latest_campaign_even_if_id_sorts_before_old_one` kills M21 |
| MINOR-3 outcome-changing amendment | **Closed**: both reopen paths exclude conflicting identities (R03, M20) |
| MINOR-4 tie transfer | **Closed**: S11 is killed |
| MINOR-5 `similar_link` producer | **Deferred upstream**: contract documented, not counted (see above) |
| NIT-1 redundant guard | Closed: kept as a boundary check and covered by `test_update_rejects_foreign_zone_alias_of_same_ledger` (M03 is killed) |
| NIT-2 private registry/controller APIs | **Carried**: now documented in `_atomic`; still coupled to `_writer`, `_reader`, `_CycleLedger` and `_journal` |
| NIT-3 hard-coded event metadata | Closed: taken from `lock.policy_version` / `node_id` / ledger context, with `UNKNOWN` as the fallback; asserted in the SUSPECT test |
| NIT-4 sticky SUSPECT | Closed: documented as an audit marker, while the label and refs are recomputed (M23 is killed) |
| NIT-5 numeric id collision | Closed: an exact id wins (`test_numeric_verdict_id_precedes_legacy_sequence_reference`) |
| NIT-6 supersedes not peer-limited | Closed: `PEER_IMPORT` only (M19 is killed) |
| NIT-7 root exclusion untested | Closed: M17 is killed |

### New findings (Attempt 2)

#### MINOR-A1: The concentration rule's R05 recipient branch is untested

- **File**: `research/cycle/adaptive_slots.py:154`
- **Reproduction**:
  - Mutant S16 replaces `"R05" if donor == "OPEN_DISCOVERY" else "OPEN_DISCOVERY"` with `"OPEN_DISCOVERY"`, and all 95 tests pass.
  - Under that mutant, when OPEN_DISCOVERY is the most concentrated route and holds 2 slots, the rule takes the slot away and gives it straight back, so the plan does not change. That breaks spec §4.2 and canon 09 §3.3 (b).
  - The current code is correct. On `{…, R01: 2, OPEN_DISCOVERY: 2}` with `OPEN_DISCOVERY` holding 9 of 10 `MOMENTUM` cards and a share of 0.9, the probe returned `OPEN_DISCOVERY −1, R05 +1`.
- **Fix**: add a test that asserts exactly that transfer.

#### MINOR-A2: The `SETTLE` restriction on measured compute cost is untested

- **File**: `research/cycle/process_stats.py:188`
- **Reproduction**:
  - Mutant P14b removes `AND b.event_type = 'SETTLE'`, and all 95 tests pass.
  - `core/budget.py` writes a `RESERVE` row with the reserved `cpu_sec` and a `SETTLE` row under the same `reservation_id`. Without the filter, `compute_cost` would add the reservation *estimate* to the settled *measurement*. That value then feeds the Stage 2 survivors-per-cost score that slot adaptation uses.
  - The only fixture, `test_stats_excludes_foreign_budget_settlement_cost`, inserts `SETTLE` rows only.
- **Fix**: add a `RESERVE` row to that fixture and assert that `compute_cost` stays equal to the settled amount.

#### MINOR-A3: Family counts from an ineligible arm with an unknown or null route are dropped silently

- **File**: `research/cycle/adaptive_slots.py:140-145`
- **Reproduction**:
  - `cards.route` is nullable (`registry/migrations/001_init.sql:189`), so `ProcessStatsAggregator` can emit `route=None`.
  - A row with a route outside the policy and fewer than 30 Cards hits `continue`, and its `mechanism_family_counts` never reach `_concentration`.
  - In the probe, rows were `{None: Z×50}`, `{R01: A×3}` and `{R04: Z×2}`, with a share of 0.9. The dominant family was computed as `A`, so R01 became the donor. With the `None` row counted, the dominant family would be `Z` and the donor R04.
  - The rule still moves one slot and every floor holds, but the dominant family is chosen from a filtered subset without recording that. This is the only silent drop left in the slot path.
- **Fix**: raise `AdaptiveSlotInputError` for any row whose route is outside the policy and which carries non-empty family counts. Alternatively, count its families toward `total` before skipping the row. Add a test.

#### NIT-A1: The `HISTORICAL_PASS` payload literal is untested

- **File**: `research/cycle/process_stats.py:47`
- **Reproduction**: mutant P18d removes `'HISTORICAL_PASS'` from the payload deny-list and survives. The verdict-side test covers `evidence_class = 'HISTORICAL_PASS'`, but not the payload tag on cards, runs, trials or EDA rows.

#### NIT-A2: The superseded-verdict filter is almost an equivalent mutant

- **File**: `research/cycle/process_stats.py:158-161`
- **Reproduction**: mutant P22 (`if True:`) survives. The filter only differs from the default behaviour when a superseding verdict changes stage or card, because `verdicts[key][stage]` already keeps the latest row by `seq_id`. Either add a cross-stage supersession case or drop the filter.

#### NIT-A3: The similarity ratio reports "unmeasured" as zero

- **Files**: `research/cycle/process_stats.py:232, 294`
- **Reproduction**: until Triage persists `similar_link` (MINOR-5), `similar_link_ratio` is `0.0` for every arm, which looks like a measured "no links". Emit `None` (or `similar_link_measured: false`) when no Card in the arm carries the flag, and make `_performance` handle that case explicitly. This can wait for the upstream producer.

### Verdict

**PASS**: `blocker_count 0`, `major_count 0`, `minor_count 3`, `nit_count 4` (NIT-2 carried, plus NIT-A1 to NIT-A3).

- Spec §4 signatures, §5 invariants, §6 fallback and the 5 required tests in §7 are met.
- Every Attempt 1 guard is now pinned by a test.
- The gate passes.

The attestation is issued with `uv run python tools/review_attest.py --task T3_01 --implementer-family openai --reviewer-family anthropic`. The new MINORs are recommended follow-ups and do not block the merge.

---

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
