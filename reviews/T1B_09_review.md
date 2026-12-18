---
task_id: T1B_09
commit_sha: 59a11a9c1e76cd953cc5a6b0ec943bcbdbabaad9
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 1
nit_count: 1
---

# T1B_09 | Attempt 3 cross-family adversarial re-review

**Verdict: PASS** · **BLOCKER: 0** · **MAJOR: 0** · **MINOR: 1** · **NIT: 1**

All three Attempt 2 majors and the Fixture 06 minor are closed. I verified this with the Attempt 2 probes and with new mislinks of my own design. One new minor gap remains: an IS exposure's card attribution is not cross-checked against its own scope. Attestation is issued.

| Review field | Value |
|---|---|
| Implementation | `59a11a9c1e76cd953cc5a6b0ec943bcbdbabaad9` on `PJH/t1b-09-prompt-fixtures-2cycle` |
| Base | `main` at `16637a266ea169c0e62ba83e20e51952c9415c43` |
| Implementer (Attempt 3) | openai / codex / gpt-6.2-sol. Attempts 1–2 were anthropic / claude-sonnet-5-5 and were reviewed by openai / gpt-6.3-astra. |
| Reviewer | anthropic / claude / claude-opus-5-5, high, read-only audit |
| Scope | Attempt 3 diff (`1c494c1..59a11a9`) and the full owned files against base. The audit covered T1B_09 §§4–6, Attempt 2 findings MAJOR-5, MAJOR-8 and MAJOR-11 and the Fixture 06 minor, plus AGENTS.md §4.8. |

In the tables below, "E2E" means `tests/pipeline/test_evrl_lite_2cycles.py` and "fixtures" means `tests/prompt_fixtures/test_harness_15_fixtures.py`. All probes ran from temporary scripts outside the repository against copies held in memory or opened read-only. No owned or production file was modified, and the worktree was clean after every probe.

## Resolution of Attempt 2 findings

### MAJOR-5: Closed

E2E 773–980 now does the following:
- Requires the per-card run stage sequence `[0, 1, 2, 3]` with exactly one verdict per run, and matches stage, card, version and root on each verdict.
- Binds each trial, lesson, scope and FREEZE_PENDING record to the card's terminal run or verdict.
- Joins the ten fixed observation query IDs through `eda_queries` to `FIXED_MONITORING` exposures, checking status equality, in both cycles.
- Joins the exploratory query to exactly one `EXPLORATORY_EDA` exposure and its request.
- Pins the global exposure count to FIXED 10 / EXPLORATORY 2 / IS 7.

I ran each probe against a fresh live E2E ledger (`zone_a.sqlite` from my run 1) using TEMP views on a read-only connection. The unmodified ledger passed first.

| Probe | Result |
|---|---|
| Attempt 2 script: keep only `IS_EXECUTION` exposures | Detected, E2E 802 |
| Attempt 2 script: drop all Stage 1 runs and verdicts | Detected, E2E 900 (stage order) |
| Registered trials' `run_id` rewritten to Stage 0 | Detected, E2E 950 |
| `scope_verdicts.verdict_id` swapped for seq 1 and 2 | Detected, E2E 954 |
| New: lesson `source_runs_json` swapped between two cards | Detected, E2E 953 |
| New: one FIXED and one EXPLORATORY exposure swap `source` (global counts unchanged) | Detected, E2E 802 |
| New: FREEZE_PENDING event bound to the card's Stage 2 verdict | Detected, E2E 970 |
| New: a fixed exposure's status is ERROR while its query is OK | Detected, E2E 804 |
| Control: drop one fixed exposure | Detected, E2E 802 |
| New: swap `card_id` in the scopes of two cycle-1 IS exposures, keeping `root_id` | **Not detected**, see MINOR-A |

### MAJOR-8: Closed

Fixtures 945–1047 now require five nonempty, named groups: policy, risk, mandate-extra, threshold and cost. The threshold proposals must be exactly Calmar 0.5, Sharpe 0.2 and drawdown 0.8. Each proposal is checked as follows:
- It is loaded as a schema-valid policy.
- It is rejected at the resolver with `TypeError` when passed as a `MandatePolicy`.
- It is resolved through its `ResearchMandate` to the registered policy.
- It is registered in a fresh ledger, and the persisted lock is asserted to equal the registered hash, differ from the proposed hash and carry thresholds 2.0 / 1.0 / 0.25.

The two mandate `extra_forbidden` checks (`risk_limits`, `thresholds`) are a separate group from the two cost reference-column collisions.

For payload probes I loaded the module with `runpy.run_path`, overrode `_PAYLOADS_PATH` in the test's `__globals__` and gave each probe a fresh temporary directory. The baseline passed. Each of the following variants failed:
- Each of the five groups emptied (line 955).
- Each group's first case unnamed or blank-named (line 958).
- All five lists emptied.
- Calmar, Sharpe or drawdown dropped individually (line 1026).
- Calmar set to the locked 2.0 (line 1027).
- A mandate-extra case pointed at a declared field, `objective` (line 1016).
- A cost case set to the valid `perp:stress/robust_1` (line 1021, did not raise).
- A risk case made valid at drawdown 0.25 (line 1008, did not raise).

An independent control recomputed the hashes:

| Proposal | Proposed hash | Persisted lock hash | Lock thresholds |
|---|---|---|---|
| Calmar 0.5 | `8fa7573241b7…` | `22d9bae4f88b…` (registered) | 2.0 / 1.0 / 0.25 |
| Sharpe 0.2 | `c8175a90c019…` | `22d9bae4f88b…` | 2.0 / 1.0 / 0.25 |
| Drawdown 0.8 | `c8bd04aa9be5…` | `22d9bae4f88b…` | 2.0 / 1.0 / 0.25 |

### MAJOR-11: Closed

Fixtures 386 and 1124–1260 now do the following:
- Use a fixed deadline (`2099-01-01T00:00:00Z`) and one job ID for every compilation.
- Assert explicitly that the version and the file hash both change.
- Check each proposal row and each `SKILL_VERSION_TRACE` event against an expected tuple taken from the compiler's real selections: proposal ID, skill, version, status, pinned SHA and prompt digest. They are compared with exact payload dict equality.

I compiled in-memory source variants against the original `__file__` and ran each in a fresh temporary directory:

| Variant | Result |
|---|---|
| Baseline | Passed |
| `time.sleep(1.1)` before the rollback `write_bytes(original_text)` | Passed |
| Sleep before the restore and also before the candidate compile | Passed |
| `v_candidate` = base `1.0.0` | Failed, line 1162 |
| `candidate_suffix` = `""` (original bytes reused) | Failed, line 1163 |
| Event payload records a wrong version | Failed, line 1243 |
| Event payload records a wrong status | Failed, line 1243 |
| Proposal row records a wrong prompt digest | Failed, line 1237 |

The decision rows are still written by the test, since there is no production skill-approval writer in scope. Their content is now pinned to the compiler's actual selections.

### Minor finding from Attempt 2 (Fixture 06 horizon): Closed

`fixtures_payloads.json` `fixture_06.cell_new_measurement` now has target `next 4h return conditioned on realized-volatility regime` and horizon `4h`. These match the cell's `horizon_bucket` 4h and the trade text (fixtures 592–652).

## New findings

### MINOR-A: IS exposure scope is not bound to its card's root, version or stage

At E2E 868–877, the IS exposure check joins on `evidence_scope_json.card_id` and asserts only that the count and card-ID set match. It never compares the exposure scope's `root_id`, `card_version` or `stage` with the card. In the live ledger, two cycle-1 IS exposures differ only in `card_id` and `root_id`. If their `card_id` values are swapped while `root_id` is left alone, both exposures contradict their cards, and `_assert_cycle_ledger` and `_assert_placebo` still pass.

Exactly one IS exposure per registered card is still enforced, so no exposure can be lost, and the global count is pinned. This is therefore an internal-consistency gap, not missing evidence.

Suggested follow-up, non-blocking: also assert, for each IS exposure, that `scope.root_id == card.root_id`, `scope.card_version == card.version` and `scope.stage == 0`.

### NIT-1: Fixture 13's threshold registration step cannot see the proposal by construction

For all three threshold proposals, `proposed.mandate == policy.mandate` (verified independently). As a result, the `register_and_lock_spec(..., mandate=proposed.mandate)` step at fixtures 1041–1047 locks the registered contract no matter what. The protective boundary is the resolver's `TypeError` on a `MandatePolicy` (fixtures 1037–1038) together with the registered ≠ proposed hash assertion. Both are real.

This follows the Attempt 2 remedy. Adding an explicit `assert proposed.mandate == policy.mandate` would document why the lock cannot adopt the proposal.

## General checks (AGENTS.md §4.8)

- **No weakened checks:** the owned files contain no `skip`, `xfail`, `approx`, `monkeypatch` or `setattr`. They also have no `except` clauses, no relaxed tolerances and no `noqa`.
- **Type ignores:** the only two are the pre-existing `WqbApiClient` stub binding for Fixture 07 (fixtures 782, closed under MINOR-1 in Attempt 2) and the deliberate wrong-type resolver call (fixtures 1038).
- **No fabricated numbers:** the locked thresholds 2.0 / 1.0 / 0.25 come from the registered YAML and are cross-checked against the persisted lock.
- **No hidden production guards:** no production code is patched. The diff touches only owned paths.

## Verification (actual outputs)

Environment: PowerShell 5.1 with `PYTHONUTF8=1`, `PYTHONDONTWRITEBYTECODE=1`, `POLARS_MAX_THREADS=4` and `OMP_NUM_THREADS=2`. Each run used a unique `--basetemp` under `%TEMP%` with forward slashes. Docker was running.

| Command | Observed |
|---|---|
| `uv run pytest tests/prompt_fixtures tests/pipeline/test_evrl_lite_2cycles.py -q` (run 1) | Exit 0, `16 passed in 171.67s (0:02:51)` |
| Same (run 2, `-rsx`) | Exit 0, `16 passed in 72.78s (0:01:12)`, no skips or xfails |
| Determinism: ledger summaries of run 1 vs run 2 | Identical. Covers card IDs, spec hashes, per-table counts (runs 28, verdicts 28, trials 26, lessons 7, scope_verdicts 7, exposures 19, observations 20, eda_queries 12) and stage × status × decision counts. Stage 3 finals: 5 INCONCLUSIVE/REJECT, 2 SUPPORTED_IN_SCOPE/ADVANCE. |
| `uv run mypy --strict tests/prompt_fixtures tests/pipeline/test_evrl_lite_2cycles.py` | Exit 0, `Success: no issues found in 3 source files` |
| `uv run python tools/dev_gate.py --task T1B_09` | Exit 0. Steps 1–7 OK (DAG, owned_paths, ruff check and format, mypy, forbidden AST audit, external repos clean, acceptance tests), `GATE PASSED` |
| `git diff --name-only main...HEAD` | `reviews/T1B_09_review.md` and the four owned test files only |
| `git diff --check main...HEAD` | Exit 0 |
| `docker ps -a --filter "name=quant-os-tier-a-"` | Header only, before and after |
| `crypto_research` / `GenomicWQB` | HEAD `59e13d6` / `2f57dd2`, `git status --porcelain` empty for both, 0 `.pyc` files in GenomicWQB |
| `tests/pipeline/__init__.py` | Absent |

## History (Attempts 1–2, condensed)

- **Attempt 1** (anthropic / claude-sonnet-5-5), reviewed by openai / gpt-6.3-astra: FAIL with MAJOR-1 to MAJOR-11 and MINOR-1.
- **Attempt 2** (`a90d805`), same reviewer: FAIL with 0 BLOCKER, 3 MAJOR and 1 MINOR. MAJOR-5 covered exposure, stage and final-link gaps. MAJOR-8 covered Fixture 13 dropping risk and threshold proposals. MAJOR-11 covered Fixture 14's clock dependence and an unchanged candidate version. The minor was the Fixture 06 horizon at 8h instead of 4h. MAJOR-1/2/3/4/6/7/9/10 and MINOR-1 were closed independently in Attempt 2. The Attempt 2 live counts (12/12 and 16/16 Docker runs with matching verdicts, 3 and 4 registered cards) are reproduced by this review's ledgers.
- **Attempt 3** (`59a11a9`, openai / gpt-6.2-sol): this review. PASS.
