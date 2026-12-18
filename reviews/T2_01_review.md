FAIL
blocker_count: 5
major_count: 6
minor_count: 0

# T2_01 cross-family review, attempt 1

Reviewed `51d954c3dd33b2e6152390e32ff6248a67423cc2` (Anthropic implementation, OpenAI review) against T2_01, P2, 04 §§4–5 and 05 §§5 and 7.3 O2. All reproductions used disposable zone layouts and synthetic data from `tests/unit/test_zone_b_runner.py`. No live or sealed market data was used.

## BLOCKER 1 — Zone A can read the staged bars and signals

`evaluation/zone_b/trusted_runner.py:580–587,624–633` and `evaluation/sandbox/docker_runner.py:534–541,604`

**Reproduction.** Set Python's `tempfile.tempdir` to the fixture's Zone A root for a Docker run of `_LONG_STRATEGY`. At entry to `_read_signals`, check `out.parent / "data" / "bars.parquet"` and `out / "signals.parquet"` using `assert_zone_boundary(ZoneId.ZONE_A, path, env.zone_map)`. Both checks succeeded and Polars read **1,080 rows from each**. The run returned VALID. Removing the directory afterward leaves a window for access. Tier A also stages a second copy under the ambient temp directory.

**Required fix.** Use controller-owned private staging for every copy, including the Docker staging step, output and stderr. Verify the resolved location and permissions before materializing any data. Reject shared, redirected and Zone A paths. Test with a Zone A temp override and verify containment during execution and cleanup on failure.

## BLOCKER 2 — The runner permits retries, changed code and premature OOS reads

`evaluation/zone_b/trusted_runner.py:571–579,613–615` and `evaluation/zone_b/trusted_judge.py:178–193,281–299`

**Reproduction.** Run `_SHORT_STRATEGY` and then `_LONG_STRATEGY` with their respective matching hashes under the same `_cohort()` and candidate. Docker returned VALID twice with net Sharpe −24.5682 and +24.5131. Submitting only the second result produced ADVANCE. A second judge call was refused, but another runner call after judgment loaded the bars again and returned VALID. A fresh cohort with `evaluation_at="2999-01-01T00:00:00Z"` also loaded bars and returned VALID. The code correctly checks a supplied digest before loading. It does not bind that digest or the first attempt to the registered candidate.

**Required fix.** Before calling the loader, verify the frozen candidate, contract, authorized code digest and time against trusted registration. Atomically claim an attempt in the local ledger and reject unapproved repeats, including failed or completed attempts. Make the judge accept only the authorized attempt. Test loader call counts before and after judgment, including concurrent starts.

## BLOCKER 3 — Release ignores the cohort's frozen permissions

`evaluation/zone_b/release_filter.py:131–141,163–165,180–191` and `tests/unit/test_zone_b_runner.py:147,884–896`

**Reproduction.** The fixture authorizes cohort ID, candidate ID, evidence class and decision. Pass a genuine Docker verdict through `release_view` and the default filter. It also returned all four metrics and `released_at_utc`. The Docker test explicitly expects the extra metrics. With `approved_fields=[]` the filter still returned the precise release time. A decision-only request returned two fields.

**Required fix.** Bind the release to the recorded contract and intersect its permissions with the policy and any caller restriction. Keep the timestamp in the audit event unconditionally and return it only if authorized. Test omitted, empty and narrowed approvals and reject attempts to widen the frozen list.

## BLOCKER 4 — Future-dependent positions pass protected evaluation

`evaluation/zone_b/trusted_runner.py:453,625,653–666,679–683`

**Reproduction.** With `_bars()` in Docker, return `bars.select("ts", (pl.col("close").shift(-2) - pl.col("close").shift(-1)).sign().fill_null(0.0).alias("target_position"))`. The signal uses the exact future return direction across the simulated holding interval. The runner returned VALID with net Sharpe 74.6935 and the judge issued ADVANCE. The execution lag cannot enforce what the strategy knew when it chose its position.

**Required fix.** Enforce causal inputs or perform the 05 §5 prefix and future-perturbation replay checks before accepting vectorized results. Quarantine inconsistent runs and prevent advancement. Add a Docker regression with this signal and a causal control.

## BLOCKER 5 — Evidence can be labeled independent for the wrong market and pre-freeze period

`evaluation/zone_b/trusted_runner.py:438–445` and `evaluation/zone_b/trusted_judge.py:257–265,380–386`

**Reproduction.** Use the BTCUSDT fixture contract with `frozen_at="2025-03-01T00:00:00Z"` and exposure set to Boolean false. Replace every synthetic bar's symbol with ETHUSDT. The fixture ends on February 14, before the freeze, and covers only part of the declared January–March window. Docker returned VALID. The judge issued ADVANCE and INDEPENDENT_OOS. The symbol check counts distinct values without checking membership.

**Required fix.** Validate the input against the frozen instrument and window coverage rules. Require verified eligible post-freeze observations and exposure provenance before awarding independence. Reject mismatched inputs and fail closed when eligibility is unknown. Test symbol substitution, truncated coverage and entirely pre-freeze data separately.

## MAJOR 1 — A racing judge leaves duplicate verdicts

`evaluation/zone_b/trusted_judge.py:179–186,207–237,411–423`

**Reproduction.** Use one recorded `_forged_result` fixture and two threads with the same cohort and ledger. Use a trace barrier at line 186 so both complete the read check before inserting. One returned successfully. The other raised `AppendOnlyViolationError` at the completion event. The ledger contained **two verdicts and one completion event**. Time-dependent verdict IDs defeated deduplication.

**Required fix.** Serialize the check and publication locally. Claim a unique cohort evaluation before verdict writes and publish the full batch atomically or use a recoverable append-only protocol. Verify one verdict per candidate after a race and after interruption.

## MAJOR 2 — Unverified identifiers and metrics carry arbitrary data

`evaluation/zone_b/release_filter.py:134–141,157–177,206–224`

**Reproduction.** On a fresh ledger, call the filter with `_raw_verdict(candidate_id="SECRET_PRICE_IS_99999")`. The identifier passed through verbatim. A separate call returned `trade_count=-99999.125`. Neither had a recorded judgment. Shape checks alone allow substitution even when field names are valid.

**Required fix.** Resolve the trusted verdict by identity, verify cohort and candidate membership, and construct the released values from that record. Reject mismatched, missing or unrecorded inputs. Enforce finite metric domains including nonnegative integral trade counts. Test mutation of a real verdict after judgment.

## MAJOR 3 — Filter errors expose canaries and malformed inputs bypass controlled rejection

`evaluation/zone_b/release_filter.py:187–189,201–204,210–213`

**Reproduction.** Request `approved_fields=["SECRET_PRICE_IS_99999"]`. The exception repeats the field name. Put that canary in `evidence_scope.silo` and format the exception chain. The underlying enum error contains the canary. A list in `decision` raises a raw unhashable-list TypeError before the blocked event is recorded.

**Required fix.** Use fixed external error messages, suppress sensitive exception chains at the boundary, check scalar types before membership tests and audit rejected requests internally. Assert absence of canaries in both the exception and its formatted traceback.

## MAJOR 4 — The nested policy can authorize arbitrary timing and size fields

`evaluation/zone_b/release_filter.py:99–108,139–140` and `policies/release_policy.yaml:11–15`

**Reproduction.** In a disposable policy copy, append `wall_time_sec`, `size` and `SECRET_PRICE_IS_99999` to `metrics_summary_keys`. Supplying numeric values for those keys released all three. Removing the extension to match T2_01 §4.1 exactly instead raised `PolicyViolationError` requiring that list.

**Required fix.** Define the four permitted aggregates as the maximum set. Support the specified schema without the extension, allow only narrowing and reject unknown keys. Bind the effective policy version to the frozen approval before release.

## MAJOR 5 — Unsupported preregistered statistics and adjustments silently pass

`evaluation/zone_b/trusted_judge.py:98–130,317–335`

**Reproduction.** Create `_cohort(statistics=["trade_count"], adjustment="UNIMPLEMENTED", release_fields=["decision"])` and evaluate its recorded passing fixture. The judge returned ADVANCE using unregistered Sharpe and Calmar. It never checked the requested adjustment.

**Required fix.** Validate the supported statistical contract, including availability of the primary endpoint and all decision metrics, before evaluation. Apply the frozen adjustment or reject unsupported methods. Cover inconsistent statistics and unknown adjustments.

## MAJOR 6 — The suite misses two disabled risk controls

`tests/unit/test_zone_b_runner.py:191–198,371–381,647–687`, `evaluation/zone_b/trusted_runner.py:664` and `evaluation/zone_b/trusted_judge.py:328`

**Reproduction.** Independently replace the position magnitude check and the drawdown limit check with `if False:` in isolated in-memory imports. Each mutant passed all **28 tests**, including Docker. The bad-output fixture fails on row count first. The economic rejection fixture already misses both profitability thresholds.

**Required fix.** Use aligned, full-length signals at and just beyond both position limits. Add a profitable candidate at and just beyond the drawdown limit and assert the outcome and failure tag. Verify each mutant fails its own regression test.

## Verification record

- `uv run pytest tests/unit/test_zone_b_runner.py -q` exited 0 with 28 passed in 22.16s. A separate `-q -m docker -rs` run exited 0 with 2 passed, 26 deselected in 10.35s. Docker server 29.7.2. No skips or xfails observed. `docker ps -a` showed no `quant-os-*` containers before or after.
- `uv run mypy --strict evaluation/zone_b tests/unit/test_zone_b_runner.py` exited 0 with no issues in five source files. `uv run python tools/dev_gate.py --task T2_01` exited 0 with `GATE PASSED`.
- `git diff --name-only main...HEAD` at the reviewed commit showed the six owned files only. Baseline `git diff --check main...HEAD` exited 0 with no diagnostics. Read-only status showed clean external worktrees at `59e13d6` (one commit ahead of origin) and `2f57dd2`.
- Required entry points and call shapes are present. Optional arguments extend the runner and filter. The judge rejects unknown selection rules and extra criteria. It supports ALL_MEETING_CRITERIA and BEST_BY_PRIMARY_ENDPOINT with economic_rule, min_net_calmar, min_net_sharpe and max_drawdown_abs. Offline runs are invalid evidence with NON_ISOLATED_EXECUTION. Only literal false selected independent status in probes of false, true, 0, "false", "UNKNOWN" and null.
- With the shipped policy, unapproved top-level timing, size, error and canary keys and unknown nested keys were stripped. Nested objects under a numeric key and mixed-case forbidden content were rejected. Real Docker exception and log redaction passed. These checks do not establish complete side-channel isolation.
- Targeted tests failed as expected when isolated mutations disabled digest comparison, moved an OOS read ahead of verification, returned raw stderr, removed the ledger zone check, removed trading costs, disabled result hashing, disabled both duplicate checks, accepted unknown exposure or subprocess evidence, bypassed pattern or field filtering, or suppressed the release event. The independent duplicate-verdict check still caught a repeat when only the completion-event check was removed. No production file was edited. No weakened tolerances were observed. Synthetic judge fixtures insert run events directly and do not exercise the runner.
- **Attestation withheld.** FAIL precludes issuing or verifying an attestation.
