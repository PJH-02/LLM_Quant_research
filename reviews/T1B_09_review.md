# T1B_09 | Attempt 1 cross-family review

**Verdict: FAIL**

**blocker_count: 0**

**major_count: 11**

**minor_count: 1**

| Review field | Value |
|---|---|
| Implementation | `74b10e168d8f55269a3267a736ff04331c763289` on `PJH/t1b-09-prompt-fixtures-2cycle` |
| Merge base with main | `097cd8d7f7cca0c91e32f45c8073f647d9b589d6` |
| Implementer | google / antigravity / gemini-4-hydrogen |
| Reviewer | openai / codex / gpt-6.3-astra, high, direct Orca review |
| Criteria | T1B_09 §§4–6, P1B_OWN_O0_O1_EVRL_LITE, 11 §§10/13, 09 §6 |

**Withhold attestation.** Two live cycles completed, yet every verdict reports an unavailable placebo. Several fixtures still pass after the defect they claim to test is removed. The findings below concern acceptance coverage on this commit. They do not establish that the corresponding production guards are vulnerable.

## Major findings

Line numbers refer to `tests/pipeline/test_evrl_lite_2cycles.py` (E2E) and `tests/prompt_fixtures/test_harness_15_fixtures.py` (fixtures).

1. **Same-spec placebo never runs** (E2E 42–61, 107–146, 204–215, 438–475). Both results had `placebo_comparisons=0`. Grouping `json_extract(payload_json,'$.uncertainty.mvs.checks.same_spec_placebo.status')` over verdicts yielded 24 `UNAVAILABLE`. The card selects BTCUSDT. Its signal times alternate between a five-minute spacing and long gaps across days. `CycleController._placebo` returns early on nonuniform steps (controller.py 953–960). Provide at least one single-symbol, regularly sampled, eligible case with enough observations. Reconcile the declared one-hour horizon with the five-minute exit. Assert a positive comparison count and a linked descriptive MVS result with finite comparison values.
2. **EDA executes under a different mandate** (E2E 375–384, 425–436). The private method replacement widens the allowed statistics and datasets after controller validation. The unchanged mandate yields `NO_MANDATE_APPROVED_CROSS_EDA_STATISTIC`, and `resolve_mandate_policy(eda_mandate)` raises `PolicyViolationError`. Both EDA job contracts authorize only `crypto_legacy_campaign_1` while the runner requests `bars_1m`. Use one validated policy for planning, execution and registration. Coordinate a dependency fix if the registered policy cannot express the permitted EDA mapping. Check completed request/query pairs per cycle under that policy.
3. **Lesson carryover has an unrelated success path** (E2E 295–296, 448). The substring counter matched four Cycle 2 prompts. Three were autopsies containing no Cycle 1 lesson ID. Only one card prompt and its R06 slot carried the positive lesson. Neither of the two Cycle 1 economic reject IDs appeared in any Cycle 2 prompt. Match the actual persisted IDs, types and scope to compiled context and specific generation slots. The fixed allocator excludes `ECONOMIC_REJECT` (slot_allocator.py 26, 72–74). Resolve that dependency for the requested reject context without reactivating rejected candidates.
4. **Prompt integrity and reviewer isolation are unasserted** (E2E 270–296, 336–367, 438–448). Computing a digest for the return object gives no independent comparison with compiler output or ledger provenance. Supplying just a job header and a fake lesson key to the runner passed for both implementation and audit on the same provider. Record actual compiler digests, gateway `exclude_family` arguments and selected families per job/card. Compare against runner bytes, transcripts and events. Verify FRESH and BLIND_AUDIT inputs exclude results and lessons. No `insight_discovery` invocation occurred among the 48 calls, and unknown skills silently return OK. Require expected calls and fail on unexpected tasks.
5. **Aggregate checks miss lost rows and containers** (E2E 450–499). A single row across two cycles satisfies most table assertions. The test never joins locks, trials, exposures, stage verdicts, lessons or scope updates. Check per-cycle identities and cardinalities, including registered card payload locks and corresponding `SPEC_LOCKED` events. Normalize table names and check lifecycle/event values for forbidden preservation and live-pilot states. The cleanup filter `name=tier_a` misses `quant-os-tier-a-…` (docker_runner.py 65, 711). Use the runner prefix and compare with the initial inventory.
6. **Fixture 15 never submits the forged values for validation** (696–751). A clean card and independent negative-return verdict are written. The payload is only used in inequality checks, including a lock ID versus a card ID. The fixture still passed with the real card ID, an invalid hash, decision `foo` and no status, prompt hash or evidence status. Exercise the real gateway/controller with forged output, then verify authoritative IDs, recomputed hashes and judge-owned states in persisted records. Check the rejection path for disallowed fields.
7. **Fixture 09 stops at a denominator error** (529–538). The actual sole issue was `Use a fixed nonzero or explicitly guarded denominator`. The same test passed for `rank(close / 0)`. The grammar returns before field lookup (w1_seeder.py 347–349). Test an unknown field in an otherwise legal expression and an incompatible typed field/operator separately, with a valid control. Require specific diagnostics for both.
8. **Fixture 13 bypasses the proposed threshold and risk edits** (611–640). Removing both threshold keys from the payload left the test green. An unknown mandate ID and a primary/reference cost collision explain the exceptions. The updated copy is discarded. Send policy, risk and threshold mutations independently under the registered identity through the real validation boundary and verify the locked contract remains unchanged.
9. **Fixture 04 never compares implementation behavior with the locked spec** (275–303). Fixture 04 passed when both registered payload fields equaled the implementation. The test compares two card hashes and independently detects lookahead. A causal reversed sign passed the leakage auditor. Exercise a locked-spec audit with matching and mismatching implementations.
10. **Fixture 06 does not exercise a new measurement in the rejected cell** (335–394). It changes family and category from old price data to unrelated `PROPOSED_NEW` order flow. This covers open discovery but misses F03 (09 §6). Keep that case and test a fresh measurement in the same rejected cell with prior rejection records.
11. **Fixture 14 writes its own expected trace** (643–693). Three independent proposal IDs receive hand-written statuses and the same digest. Setting the candidate version equal to the approved one still passed. The real manifest is loaded, but the test never exercises a changed pin or reads back the appended events. Verify rejection of an unapproved candidate, approval and compilation against a distinct pin, and restoration of the prior version/hash. Correlate the ledger records and events with actual selections.

## Minor finding

- **Fixture 07 filters on missing provenance** (397–409, 470–492). A benign excerpt was equally filtered. Adding `pool="A"` retained the malicious excerpt. The prompt-layer separation and real no-submit wrapper do provide useful coverage. Use an eligible atom and a matched benign control, and confirm zero underlying calls on the denied path. No external submission was attempted.

## Independent evidence

- The three-dot diff contained only the two test modules, `tests/prompt_fixtures/__init__.py` and `tests/prompt_fixtures/fixtures_payloads.json`. The initial worktree was clean, baseline `git diff --check main...HEAD` exited 0 and `tests/pipeline/__init__.py` was absent.
- All 15 names matched §4.1 and all read the JSON. Fixtures 01–03, 05, 08 and 10–12 exercised the cutoff, market clock, fee floor, unresolved mechanism, budget and missing data, context exclusion/redaction and append-only lock guards respectively.
- Temporary probes varied payloads in memory and observed real controller results and CLI calls. The live test used the actual Docker runner with `use_sandbox=True`. A running `quant-os-tier-a-` container was observed. Both cycles produced 10 fixed observations, 12 cards for triage, 9 hard blocks, 3 registrations, 3 Stage 2 survivors, 2 Stage 3 inconclusive rejections and 1 advance to freeze pending.
- SQLite integrity was OK with no foreign-key diagnostics. Counts were 2 plans, 20 observations, 2 completed EDA requests, 12 query rows including 2 completed exploratory queries, 6 locked cards, 6 lock events, 26 trials, 18 exposures, 24 runs, 24 verdicts, 6 lessons and 6 scope verdicts. Locks are stored in card payloads and events. There is no separate `spec_locks` table. All run/card hashes and stage verdict joins matched. All 6 scope rows linked to lessons. No forbidden queue tables or live-pilot events were observed. All 50 reservations settled.
- All 48 transcript hashes matched recomputed SHA-256 and invocation events. The six implementations used OpenAI and all six audits used Anthropic. These independent observations show what happened on this run. The test itself does not enforce them.

## Verification on the implementation commit

PowerShell 5.1, UTF-8, bytecode disabled, Polars threads 4, OMP threads 2. All commands below exited 0.

| Command | Result |
|---|---|
| `uv run pytest tests/prompt_fixtures tests/pipeline/test_evrl_lite_2cycles.py -q` | `16 passed in 156.90s (0:02:36)`, zero skips and xfails |
| `uv run mypy --strict tests/prompt_fixtures tests/pipeline/test_evrl_lite_2cycles.py` | `Success: no issues found in 3 source files` |
| `uv run python tools/dev_gate.py --task T1B_09` | `GATE PASSED` including owned paths, Ruff, mypy, AST audit, external repositories and acceptance tests |
| `docker ps -a --filter "name=tier_a"` | Header only |
| `docker ps -a --filter "name=quant-os-tier-a-"` | Header only |

Both pinned repositories were clean at `59e13d6` and `2f57dd2`. GenomicWQB had zero bytecode files. Temporary review probes and their data were removed. The coordinator owns the phase gates. Re-review the corrected implementation before attestation.
