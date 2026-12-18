---
task_id: T2_01
commit_sha: 520d6e7f2ab47cd54745912e07490726ebc7eede
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 3
nit_count: 3
---

# T2_01 | Attempt 3 cross-family adversarial review

**Verdict: PASS** · **BLOCKER: 0** · **MAJOR: 0** · **MINOR: 3** · **NIT: 3**

Reviewed `520d6e7` (implementation by openai / codex / gpt-6.2-sol, review by anthropic / claude-opus-5-5) against the §9 Mini-Spec Amendment. All three Attempt 2 blockers and both majors are closed for every attack variant the brief names. All 22 §9.8 mutants that disable a guard were killed by in-place edits of the production files. One further mutant was equivalent. The 11 Attempt 1 findings stay closed.

Three minor findings remain. Each is a residual that the §9 contract allows as written, so the implementer cannot close any of them without a spec amendment. They are escalated to the designer:
- MINOR-1 is a lookahead strategy that knows the deterministic cut set and still reaches ADVANCE on Docker.
- MINOR-2 is an exposure ledger that is not bound to the registration, so independence can be laundered.
- MINOR-3 is a race between the audit sink's identity re-check and `os.open`.

The attestation is issued.

All probes used the unit suite's synthetic bars and disposable zone layouts under the system temp directory. No sealed, vault or live data was read.

## Findings

### MINOR-1 (spec-level) — A strategy that knows the cut set can confine its lookahead between cuts and reach ADVANCE

`evaluation/zone_b/trusted_runner.py:1037–1062` (`_active_cut_coverage`), `:1383–1403` (`_causality_replay`)

**Reproduction.** §9.4 fixes the cut set as a deterministic function of the active set and `n`. A frozen strategy can therefore compute it in advance. The probe strategy keeps every bar active, so A = all 1,080 bars and the cuts are bars 0, 270, 540, 809 and 1078. At each cut bar, at the bar before it and at the last two bars of its input, it uses the causal sign `close − close.shift(1)`. Everywhere else it uses the exact future sign `close.shift(-2) − close.shift(-1)`, which applies to 1,070 of 1,080 bars.

```python
CUTS = (0, 270, 540, 809, 1078)
SAFE = sorted({j for c in CUTS for j in (c - 1, c) if j >= 0})
def compute_forecast(b):
    n = b.height; i = pl.int_range(pl.len())
    look = (pl.col('close').shift(-2) - pl.col('close').shift(-1)).sign()
    causal = (pl.col('close') - pl.col('close').shift(1)).sign()
    pos = pl.when(i.is_in(SAFE) | (i >= n - 2)).then(causal).otherwise(look).fill_null(1.0)
    pos = pl.when(pos == 0.0).then(1.0).otherwise(pos)
    return b.select('ts', pos.cast(pl.Float64).alias('target_position'))
```

On the real Docker runner with the default constructor (`leakage_cuts=3`), the run returned `VALID`, `leakage_audit_passed=True` and `covered=True`, with 5 of 5 cuts active and net Sharpe 72.49. The judge's verdict was `VALID/ADVANCE`. The offline twin gave the same metrics.

The result does not depend on the implementation. Every prefix and perturbation check compares only bars at or before a cut, and the strategy is causal on exactly those bars. §9.4 and `LEAKAGE_COVERAGE_LIMITS` accept "lookahead confined strictly between cuts", and 05 §5 says only detection rates of finite tests are reported. So this is not a defect against the amendment. It is the same outcome class as Attempt 2's B3, however, and it is reached by a strategy of a few lines.

**Required fix (designer amendment, then implementer).** Make cut placement unpredictable to the strategy. For example, add cuts drawn from a per-run Zone B secret after the main run, at a density over A that makes dense lookahead detection near certain, and record the seed in the audit and the run event. Alternatively, require a causal-by-construction strategy interface. Also update `test_active_cut_placement`, which currently pins the exact deterministic cut list. Until that lands, an `ADVANCE` depends on the human freeze approval noticing such code.

### MINOR-2 (spec-level) — The exposure ledger is not bound to the registration, so independence can be laundered through an unrelated ledger

`evaluation/zone_b/trusted_judge.py:194–278` (`resolve_exposure_binding`), `:366` (`exposure_ledger` parameter)

**Reproduction.** In the researcher's ledger, another cohort had already used the same scope, so T2_02 classified the cohort `HISTORICAL_PASS`. The judge over that ledger returned `HISTORICAL_PASS` with `EXPOSURE_UNVERIFIED`. A fresh, unrelated `AppendOnlyLedger` received a genuine T2_02 `preregister_cohort`, `assert_candidate_in_locked_cohort` and `classify_evidence_class` sequence, which yields `INDEPENDENT_OOS` because that ledger records no exposure history. Passed as `exposure_ledger`, it made the judge return `INDEPENDENT_OOS` with no tag.

Similarly, a classification row inserted through `insert_record` with a recomputed `evidence_class:` id, with no T2_02 classify call, resolved to `INDEPENDENT_OOS`. The monotone rule holds: a forged `INDEPENDENT_OOS` row next to a genuine `HISTORICAL_PASS` row stays `HISTORICAL_PASS`. The ten §9.6 negative cases, a candidate that was not admitted, the Zone B ledger passed as the exposure ledger, and a non-ledger object all fail closed to `HISTORICAL_PASS`.

The resolver implements §9.6 exactly. §9.6 just has no notion of *which* ledger is the researcher's.

**Required fix (designer amendment).** Bind the exposure ledger's identity in the Zone B registration. For example, record its path, an instance id or genesis-event hash, and the `cohorts` row hash at freeze time. The judge should then require the same ledger and row. Consider an integrity tag on T2_02 classification rows so that a recomputed public hash alone cannot mint one.

### MINOR-3 (spec-level) — Audit sink race between the identity re-check and `os.open`

`evaluation/zone_b/trusted_runner.py:391–395` (`ZoneBAuditSink.write_json`)

**Reproduction.** The probe built the release sink, then wrapped `_verify_directories` from the test side. The wrapper runs the real check, then renames `audit/release_rejections` and puts a Zone A junction in its place. `write_json` then created `<A>/<uuid>.json` containing the canary. Windows has no `O_NOFOLLOW`, and on POSIX that flag covers only the final path component. Without the race, every variant fails closed:
- junctions to Zone A, or to another Zone B directory, on each of four chain depths before construction;
- a junction replacing the Zone B root;
- a parent or leaf swap after construction.

In each of those cases the result was `ZoneAccessDeniedError` or a uniform `RELEASE_REFUSED` with no cause or context, and Zone A was unchanged. Paths over 260 characters fail closed at construction. The attack needs write access to the Zone B audit tree and a won race. For the runner's `strategy_runs` sink, the record would carry strategy stderr.

**Required fix (designer amendment).**
- On Windows, keep a handle open on every chain component without `FILE_SHARE_DELETE` for the sink's lifetime, so that no component can be renamed or replaced.
- On POSIX, walk the chain with directory file descriptors and `openat` (`dir_fd=`, `O_NOFOLLOW|O_DIRECTORY`).
- Add a regression test that swaps the leaf between the re-check and the open.

### NIT-1 — Stale comment in the release policy

`policies/release_policy.yaml:14` says patterns block "any requested or released value". Requests now carry no values (§9.2); only released values are checked.

### NIT-2 — A huge exact `int` refusal is a `ValueError`, not a `PolicyViolationError`

`evaluation/zone_b/trusted_judge.py:127` accepts any exact `int`. A nested `10**5000` passes `_snapshot_results` and then raises `ValueError` (Python's 4,300-digit conversion limit) in `canonical_json_hash` during `_check_recorded`. Zero claims, verdicts and completions are written, so the run still fails closed. Only the exception type differs from §9.3's "refused with `PolicyViolationError`".

### NIT-3 — A resumed judge with a changed exposure binding leaves an orphan verdict row

On resume, `INDEPENDENT_OOS` is correctly downgraded (§9.6). The original verdict row from the interrupted run stays in `verdicts`, so the candidate has two rows. The release filter resolves only the completion event's verdict, and `test_resumed_evaluation_downgrades_changed_exposure_binding` pins this. T2_03 and T2_04 must read verdicts through the completion event, never by `(cohort_id, card_id)`.

## Attempt 2 findings: reproductions and variants

| Finding | Original reproduction | Variants and outcome |
| --- | --- | --- |
| **B1** release oracle | **Closed.** Verdicts A (ADVANCE, `trade_count` 3) and B (REJECT, 4) gave identical outcomes. | **18 refusal conditions:** embargo with `None`, `[]`, a narrowing list, a widening list or a wrong policy; after the embargo with a wrong policy, a widening to `decision`, `metrics_summary` or `released_at_utc`, an unknown field, a mixed list, a non-`str` field, a tuple, a blank, long, `str`-subclass or `None` label. **Identical across A and B:** exception type, `str`, `args`, `__cause__`/`__context__` (both `None`), traceback with ids masked, and no return value. **Spy:** `_project` was called zero times. **Audit:** 180 `ZONE_B_RELEASE_BLOCKED` events per verdict, an identical multiset after removing ids, nonce and timestamp. **Timing (idle machine):** the median of 15 calls per condition was 0.8–27 ms, and the A/B gap was within run-to-run noise (largest 6 ms, at 20.6 vs 26.6 ms). §9.2 does not claim uniform timing. |
| **B2** judge TOCTOU | **Closed.** A `sys.settrace` hook changed the caller's Sharpe to 20 and Calmar to 50 after `_claim`, and after `_check_recorded`. The stored metrics stayed 0.2 / 0.1, the decision was REJECT and the release was 0.2. | **Refused with zero claims, verdicts and completions:** `OrderedDict` outer, `defaultdict` / `UserDict` candidate, a key that is a `str` subclass with custom `__eq__`/`__hash__`, a `float` subclass with `__float__`, a generator, a `list` subclass, a self-referential dict. **Digest mismatch:** `True` as `trade_count`, a tuple-for-list swap. **`ValueError`, zero records:** a huge int (NIT-2). |
| **B3** lookahead coverage | **Closed.** The early and late forecasts on Docker and offline gave `INVALID`, `LOOKAHEAD_REPLAY_INCONSISTENT` and `covered=True`. | **Quarantined offline:** middle window, every 40th bar (27 active), a single bar, a single trade at the argmax of the future return, a 48-bar horizon in a mid window, `leakage_cuts=1` early and `leakage_cuts=10` middle. **Quarantined on Docker:** middle, sparse and argmax single trade. **Causal controls:** VALID. **Exception:** the cut-aware strategy reaches ADVANCE (MINOR-1). |
| **M1** audit sink | **Closed.** A junction at the parent or leaf, before or after construction, for both sinks, left Zone A unchanged. | Every ancestor depth (0–3) to Zone A or Zone B, a Zone B root junction and paths over 260 characters fail closed. A swap between the re-check and the open succeeds (MINOR-3). |
| **M2** exposure reference | **Closed.** `does-not-exist` gave `HISTORICAL_PASS` with `EXPOSURE_UNVERIFIED`. | Missing, mismatched and dropped-table cases, an extra `HISTORICAL_PASS` row, and a forged row next to a genuine one all fail closed. An unrelated fresh ledger, or a forged row with a recomputed id, gives `INDEPENDENT_OOS` (MINOR-2). |

## §9.8 mutation-kill table (reviewer, in-place edits of the production files)

Each mutant was written into the production file, then `uv run pytest tests/unit/test_zone_b_runner.py -q -x` was run, and the file was restored byte for byte. `git status` was clean afterwards. The mutants were written independently of the implementer's `ZONE_B_TEST_MUTATION` helper.

| § | Mutant | Exit | First failing test |
| --- | --- | --- | --- |
| 9.2 | `_project` before the policy and embargo gates | 1 | `test_release_refusal_is_identical_for_secret_variants` |
| 9.2 | refusal chained (`from _Rejected(reason)`) | 1 | same |
| 9.2 | embargo check removed | 1 | same |
| 9.3 | `_verdict` reads `sim_results` | 1 | `test_judge_ignores_caller_mutation_after_snapshot[claim]` |
| 9.3 | `_assess` reads `sim_results` | 1 | same |
| 9.3 | outer exact-type gate uses `isinstance` | 1 | `test_judge_refuses_dict_subclass_results[outer]` |
| 9.3 | nested `freeze` gate uses `isinstance` | 1 | `test_judge_refuses_dict_subclass_results[metrics]` |
| 9.3 | candidate-level gate uses `isinstance` | 0 | none (131 passed). Equivalent mutant: `freeze()` still refuses a dict subclass at that level with zero reads. |
| 9.4 | active cuts dropped | 1 | `test_offline_early_window_lookahead_quarantined` |
| 9.4 | runner coverage requirement removed | 1 | `test_flat_strategy_is_coverage_insufficient` |
| 9.4 | `_assess` missing-coverage term removed | 1 | `test_judge_requires_active_coverage_even_with_a_passing_replay` |
| 9.4 | the whole `_assess` coverage branch removed | 1 | `test_flat_strategy_is_coverage_insufficient` |
| 9.4 | `covered` ignores replay completion (`and`→`or`) | 1 | `test_flat_strategy_is_coverage_insufficient` |
| 9.5 | ancestor redirect check removed | 1 | `test_audit_sink_rejects_private_ancestor_redirect` |
| 9.5 | per-write identity re-check removed | 1 | `test_zone_b_audit_sinks_reject_zone_a_junction[release-after-leaf]` |
| 9.5 | `mkdir(parents=True)` | 1 | `test_audit_sink_creates_components_individually` |
| 9.6 | `exposure_check_ref` ignored | 1 | `test_unresolved_exposure_stays_historical[wrong-reference]` |
| 9.6 | classification rows not validated | 1 | `…[extra-historical]` |
| 9.6 | classifications not required | 1 | `…[extra-historical]` |
| 9.6 | admission row skipped | 1 | `…[absent-admission]` |
| 9.6 | a `HISTORICAL_PASS` row skipped instead of failing | 1 | `…[extra-historical]` |
| 9.6 | a `HISTORICAL_PASS` row accepted | 1 | `…[extra-historical]` |

**Result:** 22 of 22 guard mutants were killed, and 1 was equivalent. No guard survives, so there is no §9.8 MAJOR.

## Recheck of Attempt 1 (11 findings)

All tagged regressions pass. In addition, 12 Attempt 1 guards were mutated in place:

| Guard | Exit | First failing test |
| --- | --- | --- |
| B2 code hash | 1 | `test_frozen_code_hash_mismatch_rejected` |
| B2 single attempt | 1 | `test_offline_early_window_lookahead_quarantined` |
| B2 `evaluation_at` | 1 | `test_runner_verifies_registration_contract_and_time_before_oos_read` |
| B3 frozen policy digest | 1 | `test_release_refusal_is_identical_for_secret_variants` |
| B3 frozen `release_fields` | 1 | `test_release_refusal_is_identical_for_secret_variants` |
| B5 window coverage | 1 | `test_runner_rejects_wrong_instrument_or_partial_window[…cover0]` |
| B5 frozen symbol | 1 | `test_runner_rejects_wrong_instrument_or_partial_window[…frozen instrument]` |
| M1 single evaluation | 1 | `test_judge_rejects_unregistered_or_missing_candidates_and_reevaluation` |
| M3 forbidden patterns | 1 | `test_release_filter_rejects_forbidden_pattern_in_allowed_field[candidate_id-cand-sealed-7-True]` |
| M6 position limit | 1 | `test_position_limit_boundary[1.000000001-INVALID]` |
| M6 drawdown limit | 1 | `test_drawdown_limit_boundary[-0.2500001-REJECT]` |
| B1 stage `lstat` redirect check | 0 | Equivalent for the B1 property. `_private_dir` still re-checks the resolved path, so a stage redirected into Zone A, Zone C, the vault or outside Zone B is refused before any OOS read. That case is covered by `test_redirected_stage_is_refused_before_oos_read`. |

The Docker end-to-end test passes. It covers Zone-B-only staging with ambient temp watched (B1), a causal replay and quarantined lookahead (B4), a release limited to the frozen fields (B3), and `INDEPENDENT_OOS` from a resolved binding (M2, §9.6). M2, M4 and M5 are pinned by their tagged tests. No Attempt 1 finding has reopened.

## Spec conformance notes

- §9.2: the signature is ID-only, and refusal is a single `raise PolicyViolationError(RELEASE_REFUSED) from None` outside every `except` block (`release_filter.py:284`).
- §9.3: `_snapshot_results` runs before `_claim`, and `sim_results` is not referenced after it.
- §9.4: the cut set matches the definition, including clamping to `n-2`. All three checks feed `leakage_audit_passed`. Coverage is recorded in the result, the run event and the audit file.
- §9.5: the sink is built once, components are created one at a time with `mkdir(mode=0o700)`, and every write re-checks each component's `lstat` identity.
- §9.6: the resolver follows steps 1–5. It never raises and never writes. The claim records `exposure_binding_sha256`, and a changed binding is downgraded on resume.

## Verification (actual outputs)

- `uv run pytest tests/unit/test_zone_b_runner.py -q -rs` exited 0 with 131 passed in 612.85s. The run included Docker tests, had no skips and overlapped the reviewer probes.
- `uv run pytest tests/unit/test_zone_b_runner.py -q -m docker -rs` exited 0 with 5 passed and 126 deselected in 241.74s. This ran on Docker 29.7.2.
- `docker ps -a` showed no `quant-os-*` containers before the review, after the full run, after the Docker probes or after the Docker-only run.
- `uv run mypy --strict evaluation/zone_b tests/unit/test_zone_b_runner.py` reported "Success: no issues found in 5 source files".
- `uv run python tools/dev_gate.py --task T2_01` exited 0 with `GATE PASSED`. Steps 1–7 were all OK.
- `git diff --name-only main...HEAD` lists the six owned files plus `reviews/T2_01_review.md`. The Attempt 3 delta `a20c6ae..520d6e7` touches only owned files. `git diff --check` exited 0 for both ranges.
- The external repos were clean: `crypto_research` at `59e13d6` and `GenomicWQB` at `2f57dd2`, each with empty `git status --porcelain`.

## History

- **Attempt 2** (`52cac3e`, anthropic implementation, openai / gpt-6.3-astra review): FAIL with 3 BLOCKER and 2 MAJOR findings. B1 was a release error oracle, B2 a mutable-results TOCTOU in the judge, B3 an early-window lookahead blind spot, M1 a rejection sink writing into Zone A and M2 an unresolved exposure reference. The full report is at `95433ae:reviews/T2_01_review.md`.
- **Attempt 1** (`51d954c`): FAIL with 5 BLOCKER and 6 MAJOR findings. The full report is at `fbf890b:reviews/T2_01_review.md`.
