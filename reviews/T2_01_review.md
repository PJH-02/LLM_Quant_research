FAIL
blocker_count: 3
major_count: 2
minor_count: 0

# T2_01 cross-family review — Attempt 2

Reviewed `52cac3e0fc6a0e1d718426ba948b60492b2f6572` (Anthropic implementation, OpenAI review). All probes used the unit suite's synthetic bars and disposable zone layouts. No protected market data was accessed. The original probes now meet their expected outcomes, but the following variants still succeed.

## BLOCKER 1 — Release errors disclose embargoed decisions and excluded metrics

`evaluation/zone_b/release_filter.py:233–241,276–312`

**Reproduction.** Register a cohort with only `candidate_id` releasable, set `release_at` to March 1 and request a completed Docker verdict on February 16. Supply only its verdict ID and a guess for `decision`, with `approved_fields=[]`. Guessing ADVANCE returned “the cohort's release_at has not been reached”. Guessing REJECT returned “requested values differ from the recorded verdict”. The same distinction identified a synthetic fixture's hidden trade count (3 versus 4). After the embargo the matching guess returned `{}` and the other raised. Even a mismatched policy digest produced different errors for matching and nonmatching requests. A caller with a verdict ID can learn a decision without authorization or a successful release event.

**Required fix.** Check policy, embargo and permitted fields before any value comparison. Avoid comparing unapproved data to secret values, including metrics outside the permitted summary. Prefer an ID-only request with a trusted projection. Keep detailed reasons internal. Test identical observable outcomes for both guesses before release, under a wrong policy and with empty or narrowed approvals.

## BLOCKER 2 — The judge uses mutable results after verifying their hashes

`evaluation/zone_b/trusted_judge.py:213–226,367–372`

**Reproduction.** Record a fixture with Calmar 0.1 and Sharpe 0.2. Change the caller's nested Sharpe to 20.0 after the evaluation claim and before line 219. A trace hook scheduled the change without altering any production method. The result digest then differed from the claim, yet the judge stored ADVANCE and the filter released it. Independently, a dict subclass returning the recorded result on its first candidate lookup and the altered one thereafter received three lookups and produced the same outcome without tracing.

**Required fix.** Materialize a private, plain-data snapshot once. Verify its exact digest and use only that snapshot throughout assessment, selection, publication and resume. Add regressions for changed nested data and differing successive reads. Assert the published metrics and decision always correspond to the claimed digest.

## BLOCKER 3 — The default replay misses a strategy whose entire trading period uses future prices

`evaluation/zone_b/trusted_runner.py:147,1065–1068,1097–1102,1172–1221`

**Reproduction.** Run the following forecast in the real Docker runner with the standard 1,080 hourly bars and default three cuts.

```python
import polars as pl

def compute_forecast(b):
    return b.select(
        "ts",
        pl.when(pl.int_range(pl.len()) < 120)
        .then((pl.col("close").shift(-2) - pl.col("close").shift(-1)).sign().fill_null(0.0))
        .otherwise(0.0)
        .alias("target_position"),
    )
```

The audit used prefixes of 271, 541 and 810 bars. Every trade uses future prices during the first five days, before any cut. The run returned VALID, `leakage_audit_passed=True`, net Sharpe 20.1245 and ADVANCE. The full-window version was caught. This is a demonstrated blind spot of the finite sample under 05 §5.

**Required fix.** Cover actual trading activity, including early and late decisions, in the prefix and perturbation checks. Enforce causal inputs or withhold advancement when no check exercises the active interval. Add this Docker regression with a causal control and report the coverage limits.

## MAJOR 1 — Unresolved release requests can write audit records into Zone A

`evaluation/zone_b/release_filter.py:209,343–366`

**Reproduction.** In a fresh fixture create a Windows junction from the ledger parent's `audit/release_rejections` directory to the Zone A root. Submit an empty verdict with a canary in `purpose`. The filter refused the request but created a JSON file in Zone A. The Zone A boundary check permitted reading it and the canary was present. This probe exposed rejection metadata, not raw bars.

**Required fix.** Use a trusted Zone B audit sink for unresolved requests. Reject redirected ancestors and destinations before creating directories or files. Test the audit parent and leaf with Zone A junctions and assert zero external writes.

## MAJOR 2 — A nonexistent exposure reference qualifies as verified independence

`evaluation/zone_b/trusted_judge.py:447–461` and `tests/unit/test_zone_b_runner.py:196–205,1500–1532`

**Reproduction.** Use a post-registration window, Boolean false for prior exposure and `exposure_check_ref="does-not-exist"` in a fresh fixture. Both a real Docker verdict and an independent judge fixture returned INDEPENDENT_OOS. No exposure check was recorded or resolved. A blank string downgrades correctly. Any nonblank string passes the provenance test.

**Required fix.** Resolve a trusted exposure result bound to the candidate, window and evidence scope, or require a verified registration record carrying that binding. Keep HISTORICAL_PASS when the check is absent, unrelated or unavailable pending integration with the exposure workflow. Test nonexistent and mismatched references separately.

## Recheck of Attempt 1

| Prior findings | Observed on the revision |
| --- | --- |
| B1 | With ambient temp in Zone A, all 16 observed bar and signal paths across eight Docker calls were denied to A. Temp and stage ended empty. Redirecting the stage to A stopped the loader at zero reads. The separate rejection sink remains affected above. |
| B2 | Changed code and premature execution made zero reads. One authorized run made one read total across retries before and after judgment. A truncated load left one claim and zero run events. Retry and judgment of that claim were refused. |
| B3 | Default releases honored the frozen fields. Empty and decision-only approvals returned exactly those projections. Ordinary premature releases and wrong policy digests were refused. See the error channel above. |
| B4–B5 | Docker quarantined the original full-window lookahead. ETHUSDT substitution and truncated BTCUSDT coverage were refused. A fully pre-freeze Docker run yielded HISTORICAL_PASS. |
| M1 | Synchronized judges produced one success, one refusal, one verdict and one completion. Interrupting a two-candidate evaluation after the first insert blocked partial release and altered resume. Exact resume produced two unique verdicts and one completion. Another evaluation was refused. |
| M2–M3 | Unrecorded or substituted identifiers, negative fractional trades, malformed decisions, nested canaries and unknown approvals could not return the canary. Timing, size, errors and tainted silo metadata were omitted. No canary appeared in the checked error traces. |
| M4–M5 | The specified policy loaded. Widened summary keys, an unknown adjustment and trade-count-only statistics were refused. |
| M6 | Removing the position guard failed two boundary cases. Removing the drawdown guard failed one. All 18 isolated in-memory guard mutations triggered targeted pytest failures (exit 1), including the frozen policy digest check, release timing and replay checks. No implementation files were changed. |

## Verification

- `uv run pytest tests/unit/test_zone_b_runner.py -q` exited 0 with 67 passed in 109.28s. A separate `-q -m docker -rs` run on Docker 29.7.2 exited 0 with 2 passed and 65 deselected in 35.98s. `docker ps -a` showed no `quant-os-*` containers before or after.
- `uv run mypy --strict evaluation/zone_b tests/unit/test_zone_b_runner.py` exited 0 with no issues in five source files. `uv run python tools/dev_gate.py --task T2_01` exited 0 with `GATE PASSED`. No skips, xfails or loosened accounting tolerances were observed.
- `git diff --name-only main...HEAD` showed the six owned files and the previous review. The implementation delta since `fbf890b` touched only the six owned files. Baseline and attempt-specific diff checks exited 0. External worktrees were clean at `59e13d6` and `2f57dd2`.
- FAIL. Attestation withheld. No `--verify` command was run.

## Attempt 1 history

`51d954c` received FAIL with 5 blockers, 6 major findings and 0 minor findings. The full original report is preserved in `fbf890b:reviews/T2_01_review.md`. The table above tracks all eleven original findings.
