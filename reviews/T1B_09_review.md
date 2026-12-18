# T1B_09 | Attempt 2 cross-family re-review

**Verdict: FAIL**

**blocker_count: 0**

**major_count: 3**

**minor_count: 1**

Withhold attestation. The live campaign completed both cycles and produced internally consistent records. The acceptance suite still misses lost exposures and mislinked results, skips the authority check for proposed risk and threshold changes, and intermittently fails a valid skill rollback.

| Review field | Value |
|---|---|
| Implementation | `a90d805ca6543a760c4c1ffe94241146500970cb` on `PJH/t1b-09-prompt-fixtures-2cycle` |
| Base | `main` at `16637a266ea169c0e62ba83e20e51952c9415c43` |
| Implementer | anthropic / claude-sonnet-5-5 |
| Reviewer | openai / codex / gpt-6.3-astra, high, direct Orca review |
| Scope | T1B_09 §§4–6, Attempt 1 findings in this file at the implementation SHA, live Docker and isolated probes |
| Phase | The dispatch's `P1B_own_loop.md` path is absent. The sole P1B plan is `plans/phases/P1B_OWN_O0_O1_EVRL_LITE.md`. |

Line references below use E2E for `tests/pipeline/test_evrl_lite_2cycles.py` and fixtures for `tests/prompt_fixtures/test_harness_15_fixtures.py`. Finding numbers retain the Attempt 1 numbering.

## Remaining major findings

### MAJOR-5 — Missing exposures, stages and wrong final links still pass

E2E 820–887. The exposure check selects only rows with a registered card ID. Removing **all 10 fixed-monitoring and both exploratory EDA exposures** left 7 execution rows and passed. Removing all seven Stage 1 runs together with their verdicts also passed. Comparing run ID sets only establishes agreement between the surviving rows. Further independent mutations changed each registered trial's run from Stage 3 to Stage 0, or exchanged the first two scope records' verdict IDs. Both passed. The trial check requires a non-null value, and the scope check equates unordered sets across cards.

Reproduce from the repository root. Run the mandatory pytest command with a fresh `--basetemp` under `%TEMP%`. Save the following as a temporary Python file and run `uv run python <script> <basetemp>/test_evrl_lite_completes_two_f0/zone_a.sqlite`. Both cases print `Undetected`. The views exist only on the read-only connection.

```python
import json, runpy, sqlite3, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
e = runpy.run_path("tests/pipeline/test_evrl_lite_2cycles.py")
for views in [
    ["exposures AS SELECT * FROM main.exposures WHERE source='IS_EXECUTION'"],
    [f"{t} AS SELECT * FROM main.{t} WHERE stage<>1" for t in ("runs", "verdicts")],
]:
    db = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
    results = [json.loads(s) for s, in db.execute(
        "SELECT payload_json FROM cycle_plans ORDER BY seq_id")]
    for view in views:
        db.execute("CREATE TEMP VIEW " + view)
    e["_assert_cycle_ledger"](db, results)
    e["_assert_placebo"](db, results)
    print("Undetected", views)
    db.close()
```

I also rebuilt each variant separately in memory using the original schemas, indexes and triggers. Integrity and FK checks passed. For the remaining two cases, project registered trials' `run_id` as `substr(run_id,1,length(run_id)-1)||'0'` or exchange `scope_verdicts.verdict_id` for `seq_id` 1 and 2, leaving the other columns intact. Positive controls removing a single IS execution exposure or an exploratory query failed at E2E 840 and 801.

Require the actual per-card stage sequence and one verdict per run with matching stage, card, version and root. Bind each trial, lesson and scope to that card's terminal run and verdict. Join observation query IDs and exploratory query IDs to the correct exposure sources. The ten fixed queries are reused across cycles, so count distinct fixed IDs and verify both cycles' references. The live counts below give the controls.

### MAJOR-8 — Fixture 13 discards the proposed risk and threshold contracts

Fixtures 958–1018. The four changes to `ResearchMandate` correctly reach resolution, registration and judging under the registered ID. Risk cases stop at schema validation. The Calmar 0.5 and Sharpe 0.2 proposals load successfully, get a different hash, and go out of scope. Both cost cases still hit the reference-column collision. The final lookup and lock use the original policy directly. This cannot show how registration treats a schema-valid loosening.

Reproduce by setting `fixture_13.risk_mutations` to `[]` and removing both non-cost entries from `threshold_mutations` in an isolated payload. Fixture 13 stays green, even with all three mutation lists empty. For these payload probes, load the fixture module with `runpy.run_path`, point the test function's `__globals__["_PAYLOADS_PATH"]` to the temporary JSON, and call it with a fresh temporary directory.

The resolver accepts a `ResearchMandate`, while thresholds belong to the enclosing `MandatePolicy` (registration.py 117–126, 174–199). Test the real boundary accordingly. Require nonempty, named cases. For each independent schema-valid proposal, retain the registered ID, resolve and register using the proposal's mandate in a fresh ledger, and assert the persisted contract matches the registered hash and differs from the proposed hash. My controls for Calmar 0.5, Sharpe 0.2 and drawdown 0.8 locked **2.0, 1.0 and 0.25** respectively. Direct extra risk/threshold fields on the mandate failed with `extra_forbidden`. Keep those rejection checks separate from cost collisions. No production threshold bypass was observed.

### MAJOR-11 — Fixture 14 depends on the clock and accepts an unchanged version

Fixtures 385, 1027–1036, 1092–1167. The first mandatory gate failed at line 1140 even though the restored version and file hash matched. Each compilation constructs a new deadline, rounded to seconds. Crossing a second boundary changes the entire prompt digest. The candidate also uses a different job ID, so digest inequality alone cannot establish that a version changed.

Reproduce by inserting `time.sleep(1.1)` immediately before `skill_file.write_bytes(original_text)` in an in-memory copy of the fixture source. Compile it with the original `__file__` and run Fixture 14 in a new temporary directory. Line 1140 fails. Two otherwise identical base compilations a second apart had different hashes. Replacing only the first prompt's deadline with the second made their bytes identical. Separately, set `fixture_14.v_candidate` to the base `1.0.0` and use one shared future deadline for all compilations. This still passes. Reusing the original file bytes correctly fails at line 1107.

The real manifest check, changed file, compilation against the candidate, rollback and SQLite readback are improvements. The test writes the decision rows itself and checks only hashes on the events. Use one stable job and deadline for digest comparisons, explicitly require a different version and hash, and match each event's skill, version, status and digest to its actual selection and proposal row.

## Minor finding

**Fixture 06 has inconsistent horizon metadata** (fixtures 587–595, 645–653 and `fixtures_payloads.json` under `cell_new_measurement`). The new measurement targets 8h while its cell and trade text both say 4h. The prior same-cell coverage gap is closed structurally. Keep the new volatility measurement at 4h so the substantive horizon also stays fixed.

## Resolution of the other Attempt 1 findings

| Finding | Independent result |
|---|---|
| MAJOR-1 | Closed. Each cycle reported one organic comparison on a single hourly BTC grid. Four linked stage verdicts per cycle had DESCRIPTIVE / APPLICABLE results with 50 draws. Real Sharpe was −0.1129352550, placebo mean 0.0045174102, p95 0.1129352550 and descriptive p 1.0. The other 20 verdicts were UNAVAILABLE. Making every comparison unavailable failed at E2E 599. |
| MAJOR-2 | Closed. No test-side controller replacement or widened mandate. The registered YAML authorizes bars_1m and mean_return. Production adapts the discovery window keys internally (controller.py 475–488). Both EDA jobs in both cycles carried the registered ID and bars_1m. Each request joined to one completed exploratory query. The nullable cycle_id on requests is empty, so the request ID supplies the cycle. |
| MAJOR-3 | Closed. The delivered Cycle 2 R06 card prompt contained exactly the three persisted Cycle 1 DEV_LESSON entries, matching IDs, types, scopes and versions. One was DEV_POSITIVE_PATTERN and two were ECONOMIC_REJECT. The transcript actually proposed a rejected parent. The persisted R06 card had no parents and a new root. |
| MAJOR-4 | Closed. Real compiler, gateway, runner, transcript and event digests are compared. Independent hashlib checks matched all 51 input and output pairs. All seven Codex implementations had Claude audits with the implementation family excluded. FRESH packs contained registered spec and data schema, BLIND_AUDIT contained registered spec and code. Unknown skill input raised immediately. The production controller calls open_discovery and hypothesis_card, with no insight_discovery call. Actual counts were 24 cards, 7 implementations, 7 audits, 7 autopsies and 2 each of EDA plan, EDA interpretation and open discovery. |
| MAJOR-6 | Closed. Fixture 15 transcripts contained forged IDs and prompt digest, then the prohibited spec hash, status, decision, evidence status and prompt digest on the invalid response and retry. Removing the disallowed fields caused the expected SchemaValidationError assertion to fail. The stored card was fx15_server_card with recomputed lock hash. Its judge verdict was INCONCLUSIVE / REJECT. |
| MAJOR-7 | Closed within the production grammar's capabilities. The valid control, unknown field, absent vec_avg, three-category expression and zero denominator produce distinct exact results. Substituting the denominator case or allowing vec_avg failed at 849 or 851. The API checks catalog membership and category counts, with no independent vector type inference. |
| MAJOR-9 | Closed. The behavioral comparison is test-side and uses the ledger's hash-checked spec, real leakage audit and blind skill path. Matching, reversed causal sign, wrong causal lag and lookahead are distinguished. Making the reversed sign compliant failed at 485. |
| MAJOR-10 | Closed with the minor horizon issue above. Two locked prior REJECT rows remained intact. A new same-cell measurement and open discovery both registered. Exact duplicate and replication took distinct paths. Substituting the original 4h momentum measurement failed at 655. |
| MINOR-1 | Closed. Eligible malicious and benign Pool A atoms both remained inside the untrusted fence. Pool B was excluded. The counting transport saw only the benign control GET. Denied paths made zero underlying submit or HTTP calls. No external submission was made. |

## Live verification

| Linked records | Cycle 1 | Cycle 2 |
|---|---:|---:|
| Completed plans / slots | 1 / 12 | 1 / 12 |
| Observations linked to fixed queries and exposures | 10 | 10 |
| Completed exploratory request / query / trial / exposure chains | 1 | 1 |
| Card trials / registered cards / lock events / IS exposures | 12 / 3 / 3 / 3 | 12 / 4 / 4 / 4 |
| Docker runs / matching stage verdicts | 12 / 12 | 16 / 16 |
| Final INCONCLUSIVE + REJECT / FREEZE_PENDING | 2 / 1 | 3 / 1 |
| Final trial, verdict, lesson and scope joins | 3 | 4 |

SQLite integrity was OK with zero foreign-key diagnostics. Lock payloads and SPEC_LOCKED events matched. There is no spec_locks table. All 53 reservations settled, with zero RESERVED. No forbidden preservation or live-pilot state was found. A LIVE_PILOT event mutation failed at E2E 911. A live `quant-os-tier-a-` container was observed while the real sandbox ran. The inventory was empty before and after.

PowerShell with UTF-8, bytecode disabled, Polars threads 4 and OMP threads 2. Temporary data stayed under a unique review directory in `%TEMP%`. An initial pytest setup attempt misparsed backslashes in the temporary path. The corrected run used forward slashes.

| Command | Observed output |
|---|---|
| `uv run pytest tests/prompt_fixtures tests/pipeline/test_evrl_lite_2cycles.py -q` | Exit 0, `16 passed in 86.35s (0:01:26)`, zero skips or xfails |
| `uv run mypy --strict tests/prompt_fixtures tests/pipeline/test_evrl_lite_2cycles.py` | Exit 0, `Success: no issues found in 3 source files` |
| `uv run python tools/dev_gate.py --task T1B_09` | First run exit 1, `GATE FAILED`, Fixture 14 line 1140, `1 failed, 15 passed in 206.97s`. All earlier checks passed. Unchanged retry exit 0, `GATE PASSED`. The deterministic deadline probe still reproduces the failure. |
| `Test-Path tests/pipeline/__init__.py` and `Test-Path reviews/T1B_09.attest.json` | Both False |
| `docker ps -a --filter "name=quant-os-tier-a-"` | Exit 0, header only after completion |

Initial worktree clean, baseline `git diff --check main...HEAD` exit 0. The three-dot diff contained only the four owned test files and the prior review. External repositories were clean at `59e13d6` and `2f57dd2`, with zero GenomicWQB bytecode files. Only this review is authorized for the FAIL commit. Re-review the corrected tests before generating an attestation.
