---
task_id: T3_03
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 0
nit_count: 0
---
# T3_03 cross-family correctness review

PASS

- blocker_count: 0
- major_count: 0
- minor_count: 0
- nit_count: 0

These counts cover the test-fix pass `edf7dc1` (on top of Attempt 3 `bc3a7f4`). Implementer openai / codex gpt-6.2-sol. Reviewer anthropic / claude-opus-5-5. The Attempt 3 review below is kept as history. Its counts are superseded.

## Test-fix pass (`edf7dc1`)

### Scope of the change
- `git diff 6623937 edf7dc1` touches only `tests/pipeline/test_synthetic_replay.py` (+32/−1). `evaluation/`, `dgp.py`, the mandate and the attack fixtures are unchanged, so every item marked Closed below stays closed.
- New params in `test_ledger_check_rejects_each_single_record_change`:

| Param id | Source ledger (tmp copy) | The one forged record | Asserted code | Emitter it pins |
|---|---|---|---|---|
| `L33-discovery-only` | smoke positive | `cycle_plans.$.discovery := false` (single row; `false_discovery` stays false; DGP is positive, so the recomputed `false_discovery` is also false) | `[L26]` | `full_pipeline_replay.py:2337`, the only `[L26]` emitter. Only the `discovery` clause can fire. |
| `duplicate-rejected-lifecycle` | smoke null, run 1 | one inserted copy of the first `REJECTED` event (new `event_id`, `seq_id`, `idempotency_key`), same payload | `[L14]` | `:2404-2405`. The other `[L14]` emitter (`:2400`) needs an invalid verdict, which this ledger does not have. |
| `freeze-pending-on-rejected-card` | smoke null, run 1 | the same insert with `event_type = FREEZE_PENDING`. The copied payload cites the rejected card's real terminal `verdict_id` and `cycle_id`. | `[L14]` | `:2404-2405`. This is forgery (B) from MAJOR-2. |
| `holdout-missing-card` | smoke positive | `json_remove($.card)` on the single `HOLDOUT_EVALUATED` event | `[L22]` | `:2418-2423`, the key-set clause. The later `[L22]` emitters are only reachable after that check passes. |
| `ghost-freeze` | smoke positive | `REPLAY_FREEZE.$.card := 'card_ghost:v1'` | `[L01]` | `:2148-2149`, the only `[L01]` emitter |

- **Soundness:**
  - Every param works on `_copy_ledger(source, tmp_path / …)` with its triggers dropped on the copy only. The copy must verify `[]` before the forgery.
  - Each change goes through `_single_sql` / `_duplicate`, which assert `rowcount == 1`.
  - `_ledger_snapshot(source) == baseline` proves the fixture ledger is unchanged.
  - The assertion form (`any(problem.startswith(f"[{code}] "))`) is unchanged. No tolerance was loosened, and no existing param was removed or edited.
  - `grep` for `pytest.mark.skip|xfail|pytest.skip|pytest.xfail|importorskip` over both test files finds nothing (exit 1).
- **Naming:** the report's "L33" is the spec §10.3 row id. The code the test asserts is `[L26]`, which this review cited at `:2337`. The two agree: under mutation M1 below, exactly this param turns red.

### Single-check removals, re-run by this review
Method: a scratch pytest plugin (`-p`, outside the repo) exec'd the module source with one string replacement into `evaluation.synthetic.full_pipeline_replay` before collection. It asserted that the old text occurs exactly once. No repository file was edited.

| # | Mutation | Run | Result | Failure message |
|---|---|---|---|---|
| M1 (MAJOR-1) | `plan.get("discovery") is not discovered` → `False` | full `tests/pipeline/test_synthetic_replay.py` | exit 1, `1 failed, 315 passed in 519.51s`: `[L33-discovery-only]` | `AssertionError: []` (the forgery verifies clean when mutated) |
| M2 (MAJOR-2) | `[state for state, _ in lifecycle] != [expected]` → `expected not in [state for state, _ in lifecycle]` | full module | exit 1, `2 failed, 314 passed in 458.21s`: `[duplicate-rejected-lifecycle]`, `[freeze-pending-on-rejected-card]` | `AssertionError: []` for both |
| M3 (MINOR-1) | key-set clause removed (`if status not in (`) | `-k "test_ledger_check_rejects_each_single_record_change and not L34"` | exit 1, `1 failed, 63 passed, 252 deselected`: `[holdout-missing-card]` | `['[L25] … exactly one hold-out result, and only it']` |
| M4 (MINOR-2) | `(runs.keys() \| frozen)` → `runs.keys()` | same selection | exit 1, `1 failed, 63 passed, 252 deselected`: `[ghost-freeze]` | `['[X35] …', '[L20] …', …, '[L25] …']`, with no `[L01]` |

- The first attempt at these four runs failed: the Docker Desktop engine pipe disappeared (`SandboxBuildError … dockerDesktopLinuxEngine`, `9 failed, 183 passed, 124 errors` in about 75 s). I restarted Docker Desktop (server 29.7.2) and re-ran all four. The results above come from that re-run.
- After each full-module run, `docker ps -a --filter name=quant-os` listed no containers.

### Disposition of Attempt 3 findings
| Finding | Status | Evidence |
|---|---|---|
| MAJOR-1 plan `discovery` clause | **Closed** | M1 is killed by `L33-discovery-only`. Under the mutation the forged ledger verifies to `[]`. The worker report's §10.5 rows record it (row 1). |
| MAJOR-2 one lifecycle event per card | **Closed** | M2 is killed by both new params, including forgery (B). Same-state duplicate and FREEZE_PENDING-on-REJECTED are each covered. Report rows 2–3. |
| MINOR-1 hold-out key-set clause | **Closed** | M3 is killed by `holdout-missing-card` (§10.5 rule 3: distinct input and test). |
| MINOR-2 frozen-card half of `[L01]` | **Closed** | M4 is killed by `ghost-freeze`. |
| NIT-1 isolated runtime | **Closed** | This review: gate 436 s, unmutated replay ledgers. Full module under M1 and M2: 519.5 s and 458.2 s. The worker reports a gate of 580.33 s and `322 passed in 633.89s`. All are within the earlier figures. |

### Verification (this review, on `edf7dc1`)
- **Gate:** `uv run python tools/dev_gate.py --task T3_03` exited 0 with `GATE PASSED` in 436 s. Steps 1–7 were all `[ OK ]`: validate_dag, owned_paths, ruff check, ruff format, mypy, forbidden path/import audit, external repos clean, acceptance/invariant tests. It was run once. Afterwards `docker ps -a --filter name=quant-os` showed only the header.
- **mypy:** `uv run mypy --strict` on `dgp.py`, `full_pipeline_replay.py`, `test_synthetic_replay.py` and `test_attack_capabilities.py` gave `Success: no issues found in 4 source files`.
- **Diff:** `git diff --name-only main...HEAD` exited 0 and listed the 7 owned paths (`evaluation/synthetic/{__init__,dgp,full_pipeline_replay}.py`, `policies/mandates/synthetic_replay_t3_03.yaml`, `tests/attack_fixtures/{__init__,test_attack_capabilities}.py`, `tests/pipeline/test_synthetic_replay.py`) plus `reviews/T3_03_review.md`. `git diff --check main...HEAD` exited 0.
- **External repos:** `crypto_research` is at `59e13d6` and `GenomicWQB` at `2f57dd2`, both with empty `git status --porcelain`. Read-only.
- **Worktree:** `git status --porcelain` was empty after every mutation run and after the gate, before this review file was edited.

---

# Attempt 3 review (`6623937`), superseded counts

verdict: FAIL
- blocker_count: 0
- major_count: 2
- minor_count: 2
- nit_count: 1

Reviewed fix `bc3a7f4` (on merge `0b48648`) against `main` and spec §10 (merged at `1c702e5`). Implementer openai / codex gpt-6.2-sol. Reviewer anthropic / claude-opus-5-5. Attestation withheld, because major_count > 0.

All of Attempt 2's F1–F7 reproductions are now closed. Every R, L and H test the spec names is present and green. The F01 split follows the orchestrator ruling. Two MAJORs remain, both under §10.5 rule 2. Each is a reachable §10.3 rule whose check can be removed alone without any test turning red. In both cases a single-record forged ledger then verifies to `[]`.

## Findings

### MAJOR-1: the plan `discovery` rule (§10.3 `cycle_plans`) has no killing test
- **Where:** `evaluation/synthetic/full_pipeline_replay.py:2336-2342` (the clause `plan.get("discovery") is not discovered` at 2337). Tests: `tests/pipeline/test_synthetic_replay.py:1946-1957` (params L33 and L34).
- **Problem:** §10.3 requires `discovery == (hold-out status == "HOLDOUT_CONFIRMED")`. The two clauses of the `[L26]` check are separate rules. L33 forges `discovery=false` together with `false_discovery=true`, so the `false_discovery` clause also fires. L34 only exercises the `false_discovery` clause. Row 102 of the worker's §10.5 table credits L34 with the whole `[L26]` check. Neither test isolates the `discovery` rule.
- **Reproduction 1 (the suite does not notice):** remove only that clause in memory: `plan.get("discovery") is not discovered` → `False`. Run all 113 ledger params of `test_ledger_check_rejects_each_single_record_change`, `test_ledger_check_reports_each_missing_or_forged_record` and `test_ledger_check_reconciles_refinement_freeze_and_holdout` against copies of this review's gate ledgers: `113 passed`. The non-Docker suite under the same mutation: `189 passed`. The Docker tests only verify genuine, consistent ledgers, so a weaker verifier cannot turn them red.
- **Reproduction 2 (a forgery escapes):** take a copy of the seed-42 positive smoke ledger. The plan holds `(discovery, false_discovery) = (1, 0)` and the hold-out is CONFIRMED at net t 10.9314. Set only `$.discovery` to `false` (1 row). The unmodified verifier returns `['[L26] cycle_plans: discovery flags disagree …']`. The mutated verifier returns `[]`.
- **Required fix:** add a distinct `pytest.param` (for example `id="L33-discovery-only"`) that forges `discovery=false` alone on the positive smoke ledger, leaving `false_discovery=false`, and asserts `[L26]`. Alternatively, give the `discovery` rule its own code. Record the mutation in the §10.5 table.

### MAJOR-2: "exactly one lifecycle event per card version" (§10.3) has no killing test
- **Where:** `evaluation/synthetic/full_pipeline_replay.py:2404-2405` (`[state for state, _ in lifecycle] != [expected]` in `_reconcile_lifecycle`). The only tests that exercise it delete an event: L20 (`test_synthetic_replay.py:1923`), null tamper `lifecycle event` (`:1455-1461`) and positive tamper `lifecycle event` (`:1626-1633`).
- **Problem:** the multiplicity half of the rule (exactly one event, matching the terminal verdict) is untested. A presence-only check passes every test. This is the same class of defect as Attempt 2 F7 (a duplicate hold-out caught only by set equality), applied to lifecycle events.
- **Reproduction 1 (the suite does not notice):** replace the condition with `expected not in [state for state, _ in lifecycle]`. All 113 ledger params: `113 passed`.
- **Reproduction 2 (forgeries escape):** two single-record forgeries on copies of the seed-42 null smoke ledger, run 1. Each inserts one event with a fresh `event_id`, `seq_id` and `idempotency_key`.
  - (A) A second, identical `REJECTED` event for a rejected card.
  - (B) A `FREEZE_PENDING` event for a REJECTED card, citing that card's real terminal `verdict_id`. Under UD-01 this record claims a rejected card is freeze-pending.

  The unmodified verifier returns `['[L14] …']` for both. The mutated verifier returns `[]` for both.
- **Required fix:** add L-params that duplicate a lifecycle event for a single card. Cover at least (B): an extra `FREEZE_PENDING` on a REJECTED card, plus a same-state duplicate. Assert `[L14]` on each, and record the mutation in the §10.5 table.

### MINOR-1: the hold-out key-set clause has no distinct test
- **Where:** `evaluation/synthetic/full_pipeline_replay.py:2418`.
- **Problem:** with the clause removed (`if not {"card","window","status"} <= payload.keys() or status not in (…)` → `if status not in (…)`), all 113 ledger params still pass.
- **Why only MINOR:** the forgery is still rejected under another code. Removing `card` from the positive hold-out gives `['[L25]', '[L22]', '[L26]']` unmutated and `['[L25]']` mutated. Removing `window` gives `['[L28]', '[L22]', '[L26]']` unmutated and `['[L28]']` mutated.
- **Required fix (§10.5 rule 3):** either merge the clause into the checks that already guard missing `card` and `window` (`[L25]` and `[L28]`), or add a param that removes `card` or `window` and asserts `[L22]`.

### MINOR-2: the frozen-card reference in `[L01]` duplicates `[L20]` and `[X35]`
- **Where:** `evaluation/synthetic/full_pipeline_replay.py:2148`.
- **Problem:** with `(runs.keys() | frozen)` changed to `runs.keys()`, all 113 ledger params still pass.
- **Why only MINOR:** a freeze naming `card_ghost:v1` is still rejected: `[X35] [L20] [X03] [X04] [L25]`.
- **Required fix (§10.5 rule 3):** add a ghost-freeze param asserting `[L01]`, or drop the `frozen` half and rely on `[L20]`.

### NIT-1: the §10.6 runtime was not shown in isolation
- **Measurements:** the implementer measured 940 s for the suite and 742 s for the gate, under concurrent load. This review's gate took 1153 s. It ran after a Docker Desktop restart, with this review's mutation runs and the T3_06 reviewer's suite running at the same time.
- **Why it is not inherent:**
  - Attempt 3 adds no Docker replay. The replay set matches `34a24e1`: smoke null ×2, smoke positive ×1, repeated null ×20, failed 20-run, leaky, execution ×2 and invalid hold-out ×5.
  - `repeated_null` became a shared module fixture, reused by H2 and L34.
  - The non-Docker part runs in `189 passed in 44.86s`.
- **Suggestion:** state an isolated timing in the next report. This is not blocking.

## Attempt 2 items (F1–F7)

| Item | Status | Evidence (this review) |
|---|---|---|
| F1 late INVALID | Closed | Seed-42 null run 20, re-run through the real `_run_once` with local fixture signals and the real host audit. With the Stage 2 MVS `stage` field corrupted, both cards end `[0,1,2]` as INVALID(MVS_MALFORMED). The outcome is `OPERATIONAL_FAILURE` with both `FailureRecord(stage=2, verdict_id=<Stage 2 id>, ("MVS_MALFORMED",))` entries. The ledger verifies to `[]`. Combined with 19 EVALUABLE outcomes: `estimated_fdr=None` and notice `only 19 of 20 runs were evaluable …`. Variants: Stage 3 corruption in null run 20 and in positive run 1 both give OPERATIONAL_FAILURE at stage 3, no refinement, `REPLAY_NO_FREEZE` and a withheld estimate. The uncorrupted control gives EVALUABLE and `0.0`. Removing the all-verdict scan from `classify_run` or `_Assessed.valid` is killed by R1. |
| F2 conflicting references | Closed | Removing each check alone is killed by its L-param: L09 (L10), L10 scope (L12), L13 (L19), L15 (L21), L18 (L24), L19 exact parent (L25), L11 (L15), L12 (L16), L06 (L07), L04 (L05). |
| F3 hold-out evidence and outcome | Closed except MAJOR-1 | L22 (L28a/b/c), L23 (L29/L30), L24 (L31) and the whole `[L26]` check (L33) are each killed. The `discovery` clause of `[L26]` survives (MAJOR-1). |
| F4 stop at first non-ADVANCE | Closed | Removing the `break` in `_judge` is killed by R3: the stage sequences change. In the ledger verifier, removing the `[L07]` check is killed by the L08 param. |
| F5 aggregation | Closed | Mean over all outcomes, numerator over all outcomes and leakage summed over evaluable runs only are each killed by R2 (`0.05` exactly). A threshold on `len(outcomes)` is killed by R1. Variation: 20 EVALUABLE including 1 false discovery, plus 1 failure with `discovery=false_discovery=True`, gives `0.05` and `over 20 evaluable runs of 21`. |
| F6 threshold | Closed | Removing `net_t >= HOLDOUT_T_MIN` is killed by H1 and L30 (3 failed). Removing the FAILED → INVALID branch is killed by H1. Independent recompute: null run 6 rebuilt through local signals gives hold-out net t `1.62123823188007` → `HOLDOUT_NOT_CONFIRMED`. Positive run 1 gives `10.931355848774325` → `HOLDOUT_CONFIRMED`. Both are recomputed outside Tier A. |
| F7 duplicate hold-out | Closed | `Counter` → `set` is killed by L32. MAJOR-2 is the same defect class on lifecycle events. |

## §10 checklist

| ID | Status | Evidence |
|---|---|---|
| R1 | PASS | Present and green. It uses the real judge with a monkeypatched `run_mvs_bundle` and has a control. It kills three mutations: the first-verdict-only scan in `classify_run`, the first-verdict-only `_Assessed.valid`, and the threshold on `len(outcomes)`. |
| R2 | PASS | `0.05` exactly. Kills the denominator, numerator and leakage mutations. |
| R3 | PASS | Real `_run_once` (local signals, real audit and judge). Stage sequences are `{4:[0,1,2], 16:[0,1]}`. Parent and winner are None. F01 is NOT_APPLICABLE. No freeze, no hold-out and no `refine_card`. Kills the `break` removal and both UD-01 eligibility removals. |
| R4 | PASS | Positions 0–3 plus a stage-3 failure on a refinement child. Kills the first-verdict-only mutation. |
| R5 | PASS | Kills the removal of the hold-out branch in `classify_run`. |
| R6 | PASS | Boundaries at 0, 19 and 20 evaluable runs, plus smoke runs with 0 and 1 failures. `0.0` is a float. |
| L01–L37 (incl. L28a/b/c, L35a/b) | PASS, with gaps | Every row is a distinct param and green. The unmodified copy verifies to `[]` and the source snapshot is unchanged. L08 builds its Stage 1 REJECT on the tmp copy and verifies `[]` first. L34 uses repeated run 6. L33 is present but does not isolate its rule (MAJOR-1). Uncovered rules beyond the rows: MAJOR-2, MINOR-1 and MINOR-2. |
| H1 | PASS | `nextafter`, 2.0, 1.62123823188007, None, nan, inf, FAILED. Asserts `HOLDOUT_T_MIN == 2.0`. |
| H2 | PASS | Recomputes from `net_t` and the audit only, never from the stored status. Asserts `(repeated_null, 6)` is sub-threshold. `holdout_t_min == 2.0` in every ledger. |
| H3 | PASS | Null and positive cases, both families, recomputed from the card spec. |
| H4 | PASS | Documented in the test, and the mutation is in the §10.5 table (rows 127–128). Reproduced here: removal is killed by H1 and L30. |
| §10.5 | FAIL | The worker table has 220 rows. This review ran 57 removals of its own, each alone. Of 45 in `full_pipeline_replay.py`, 41 were killed by the named tests, covering every F1–F7 check, the F01 filter and the UD-01 eligibility checks. 4 survived; none of them is decomposed in the table: MAJOR-1, MAJOR-2, MINOR-1 and MINOR-2. All 12 attack-fixture gates were killed: cap 01 outside and pooled, cap 02 short and medium, cap 03 lag 0 and later lag, cap 04 x and z, cap 05 proxy, and cap 06 mechanism, P&L and lookback. |
| §10.6 | PASS (NIT-1) | No guard was relaxed and no tolerance loosened. No new Docker replay. Closed Attempt 2 items keep their tests. |

## F01 split (orchestrator ruling)
- `test_rejected_seed_42_null_cards_are_excluded_from_f01_and_freeze` keeps its rejection and no-freeze assertions on both seed-42 null runs. It also re-assesses the seed-42 cards through the production judge (`valid and not eligible`) and asserts `_f01_diagnostic(...) == NOT_APPLICABLE`.
- Removing the `item.eligible` filter from `_f01_diagnostic` turns the test red: `AssertionError: assert 'APPLICABLE' == 'NOT_APPLICABLE'`.
- `test_null_winner_passes_same_spec_placebo_while_replay_flags_selection_bias` keeps its name. It builds its card with the production `_card_payload`, runs the production `_STRATEGY_SOURCE` and `_signal_problems`, then calls `_assess` with the shared `OwnStage0To3Judge`. Nothing hand-sets an ADVANCE.
- Its null panel is `_panel("null", _run_seed(42, 5))`. I re-ran that run through production `_run_once`: the eligible, frozen version-1 card there is `card_c37d…:v1` = MOMENTUM 16/8, the pinned case. It is the same run whose hold-out was 1.62 (NOT_CONFIRMED).

## UD-01, data scope and AGENTS.md §4
- **UD-01:** refinement, winner, F01 and freeze use only `_eligible` card versions (length 4, all VALID, Stage 3 ADVANCE, stage scope in order). A failed run's cards are never refined or frozen. In positive run 1 with a Stage 3 corruption, all four version-1 cards became INVALID, with no refinement and `REPLAY_NO_FREEZE`. No preservation or reactivation queue exists, and the F01 tuned positions are never registered.
- **Data scope:** synthetic `SYNTH_###` panels with fictional 1900s calendars only. No real, sealed or 2025+ data was read.
- **Option A mandate:** `policies/mandates/synthetic_replay_t3_03.yaml` is unchanged since Attempt 2. Its `test_synthetic_mandate_copies_c1_policy_and_resolves_only_by_its_own_id` test is green. `git diff main...HEAD -- policies/mandates/crypto_evrl_lite_c1.yaml` is empty.
- **Exceptions:** each `except` in the module converts to an INVALID failure with a tag (sandbox, audit, refinement cap) or to a recorded `[X38]`/`[L14]` problem. None are swallowed. No hard-coded performance figures were found.
- **Skips:** the 2 "skip" grep matches are comments (`full_pipeline_replay.py:570` and `:1068`). The test files contain no `skip` or `xfail`.

## Verification
- **Gate:** `uv run python tools/dev_gate.py --task T3_03`.
  - First run: exit 1 after 368 s. The Docker Desktop engine pipe disappeared mid-suite: `SandboxBuildError … dockerDesktopLinuxEngine … cannot find the file specified`, giving 9 failed and 80 errors, all Docker setup. `docker info` failed the same way afterwards.
  - I restarted Docker Desktop (server 29.7.2) and re-ran the gate once: exit 0, `GATE PASSED`, 1153.6 s. Steps 1–7 were OK.
  - Afterwards, `docker ps -a --filter name=quant-os` showed only the header.
- **Shared tests:** `uv run pytest tests/unit/test_triage_and_own_judge.py tests/unit/test_evrl_lite_cycle.py -q` gave `49 passed in 484.58s`.
- **mypy:** strict mypy on the 4 files gave `Success: no issues found in 4 source files`.
- **Diff:** `git diff --check main...HEAD` exited 0. `git diff --name-only main...HEAD` lists the 6 owned implementation and test files, the synthetic mandate and this review only.
- **External repos:** `crypto_research` is at `59e13d6` and `GenomicWQB` at `2f57dd2`, both with empty `git status --porcelain`.
- **Method:**
  - Mutations were applied in memory: a scratch pytest plugin exec'd the edited module source. Attack-fixture mutations ran on scratch copies of the test file.
  - Ledger tests used copies of this review's gate ledgers.
  - The unmutated baseline of every targeted test was green (`127 passed`; attack fixtures `6 passed`).
  - No repository file was modified apart from this review.
