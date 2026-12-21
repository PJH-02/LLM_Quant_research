# T3_03 cross-family correctness review, Attempt 3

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
