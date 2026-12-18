FAIL
blocker_count: 4
major_count: 6
minor_count: 2

# T2_03 attempt 1 · Cross-family review

Reviewed `e2ac02a92f15159e5568503068c760aef3002cf0` against `a736faab7da0cd5afd454fffd9f28980d77cbd08`. Implementer family was anthropic. Reviewer family is openai. Attestation withheld.

Reproductions below use the test module's card, strategy, cohort, pending event and a fresh temporary SQLite ledger per case. Modified contracts were preregistered before approval. No market data was used.

## BLOCKER 1 · A worker can authorize a freeze
`evaluation/freeze.py:108-114,143,218-233,301-313`

**Reproduction.** Pass `human_approver="worker"`, `"automation"` or `"gpt4"` with the normal pending fixture. Each wrote FROZEN without any independent human action. A Korean-only human name was rejected. Separately, replace a frozen bundle's approver with `LLM` and its code hash with 64 zeroes. Append a worker-authored FROZEN event carrying only card ID, cohort ID and the replacement bundle hash under the same spec hash. Finalization accepted that bundle and the report was written.

**Required fix.** Verify a trusted, explicit human authorization bound to the exact candidate, snapshot and cohort before freezing. Validate its provenance and the complete stored snapshot on consumption. Reject conflicting or incomplete freeze records. Treat the name as display metadata and support Unicode. Adding more tokens cannot authenticate the approver.

## BLOCKER 2 · An invented verdict advances a candidate without Stage 4
`evaluation/freeze.py:247-282`, `evaluation/candidate_report.py:141-153`, `tests/unit/test_freeze_and_report.py:259-280`

**Reproduction.** Immediately after freeze, finalize with `filtered_release={"decision": "ADVANCE"}` and `EvidenceClass.INDEPENDENT_OOS`. The only events were FREEZE_PENDING, FROZEN and LIVE_PILOT_READY. There was no evaluation, admission, judge verdict or recorded release. The lifecycle test explicitly expects this gap. A worker-authored LIVE_PILOT_READY event with just card ID, cohort ID, bundle hash and class also unlocked reporting without finalization.

**Required fix.** Require and verify the trusted OOS evaluation and ReleaseFilter handoff for this approved bundle, candidate, cohort and policy. Bind the permitted projection and its digest to the recorded outcome. If IDs are withheld by policy, authenticate the binding outside the projected fields. Verify the same chain at report time. Preserve fail-closed rejection for absent decisions and NOT_EVALUATED. Keep the effective rejection and reason distinct from an unusable incoming decision, and preserve the authorized distinction between inconclusive and refuted outcomes. Do not create a queue.

## BLOCKER 3 · Caller input upgrades recorded historical evidence
`evaluation/freeze.py:129-130,255-264,277`, `evaluation/cohort.py:171-243`

**Reproduction.** Lock the fixture with `window_exposed_before_evaluation=True`. Call the real manager's `classify_evidence_class` with `ExposureGraph(ledger)`, the locked freeze time, scope start as minimum and no prospective capture. It recorded HISTORICAL_PASS. Pass INDEPENDENT_OOS in both the release and the argument. Finalization returned LIVE_PILOT_READY and the report omitted the historical warning. The stored manager is never consulted.

**Required fix.** Resolve the authoritative T2_02 classification for the locked policy, scope and verified freeze. Reject missing, ambiguous or contradictory provenance. Treat both caller values as consistency checks only. Exercise the real classification path, including unknown exposure and attempted upgrades.

## BLOCKER 4 · Unreleased data reaches Zone A and both reports
`evaluation/freeze.py:262-279`, `evaluation/candidate_report.py:109-111,149-163,184-211`, `evaluation/zone_b/release_filter.py:325-357`

**Reproduction.** Finalize with ADVANCE and INDEPENDENT_OOS. Keep the report argument INDEPENDENT_OOS but supply a new OOS dictionary with candidate `card-z`, cohort `other`, REJECT, HISTORICAL_PASS and `raw_bars=["UNRELEASED_MARKER"]`. Both Markdown and JSON contained the foreign candidate, rejection and marker. NEXT_RESEARCH was recorded. The cohort only permits decision and class. In a separate run a nested object under `decision` reached the Zone A REJECTED event verbatim.

**Required fix.** Build from the exact authenticated, filtered projection accepted at finalization. Reject substitutions, widened fields, invalid scalar domains and nested payloads before any output or ledger append. Keep refusal records free of raw inputs. Test both outputs and ledger payloads with canaries.

## MAJOR 1 · Pending identity and freeze timing are unchecked
`evaluation/freeze.py:144-161,215,287-299`

**Reproduction.** Mark version 1 pending in `campaign-own`. Approve version 2 with the same card ID and campaign `swapped`. The FROZEN row used `swapped` against the original cohort. A clock of `2025-08-01T00:00:00Z` also froze a candidate scheduled for evaluation on July 1.

**Required fix.** Bind the current pending transition and passing IS record to the exact card version, campaign, silo, code and spec. Check the cohort scope and enforce the approved freeze chronology before writing FROZEN. Reject stale or conflicting records.

## MAJOR 2 · Opposing terminal verdicts can both commit
`evaluation/freeze.py:258-271,332-343`

**Reproduction.** Start two threads behind a barrier on one frozen bundle. Finalize one ADVANCE and one REJECT with the same class. In three of three trials both returned successfully and both REJECTED and LIVE_PILOT_READY were appended. The idempotency key includes the chosen state.

**Required fix.** Serialize the decision check and append locally, and key a single outcome by frozen attempt independently of the verdict. Refuse conflicting outcomes at report time. Add a concurrent regression test proving exactly one winner.

## MAJOR 3 · Zero fees can be the only cost assumption
`evaluation/freeze.py:188`, `evaluation/candidate_report.py:108,164-169`, `tests/unit/test_freeze_and_report.py:388-423`

**Reproduction.** Preregister `cost_basis={"policy":"0% fee"}` for the perp fixture. Freeze, advance and report. The report contained only that policy, omitted `perp:stress/robust_1` and recorded REPORTED. The missing-field test never removes a cost assumption.

**Required fix.** Check the recorded execution mode, fill policy, base and pessimistic costs. Enforce the Own perp primary policy with 10 bp round trip and two ticks of slippage. Allow zero fees only in a labeled reference column. Test missing, swapped and zero-only costs.

## MAJOR 4 · Section headings and arbitrary numbers pass as recorded evidence
`evaluation/candidate_report.py:53-60,84-120,164-192`, `evaluation/templates/candidate_report.md.j2:14-21`

**Reproduction.** Set each of the metrics, exposure and yearly/stress sections to `{"other":true}` and supply an unrecorded IS Sharpe of 777. The report succeeded with 777 and without MaxDD, Calmar or gross exposure. With the historical class, a template containing only the 13 headings followed by the warning at the bottom also reached NEXT_RESEARCH.

**Required fix.** Validate the individual §6.3 values, including manifest/PIT, uncertainty, trials, exposure and correction, performance metrics, risk breakdowns and reproduction method. Bind figures to recorded IS evidence or approved aggregates. Require explicit UNKNOWN or NONE where permitted. Ensure the rendered sections contain the validated data and the historical banner precedes them. Test each nested omission and figure substitution.

## MAJOR 5 · A recorded execution seed is discarded
`evaluation/freeze.py:189-193`, `evaluation/candidate_report.py:114-116,202`

**Reproduction.** The local ledger has a nullable integer `runs.seed`. Insert a VALID Stage 3 run with seed 473 before pending, matching card ID, version, campaign, spec hash and strategy SHA-256. The frozen seed was UNKNOWN. A later synthetic Stage 4 row with seed 987 also left the report seed UNKNOWN. These are test records. Neither the task input models nor the T2_01 release allowlist expose an OOS seed. The runner implementation was outside the permitted read set, so actual population of private runner records is unverified.

**Required fix.** Preserve the available, authorized IS seed and run identity in the reproducibility snapshot. Distinguish it from any separately preregistered evaluation seed. Use UNKNOWN only for genuinely unavailable values. Do not infer an OOS seed from IS or read private Zone B rows to populate Zone A.

## MAJOR 6 · Five broken implementations passed all 11 tests
`tests/unit/test_freeze_and_report.py:133-180,205-216,314-338,356-366,400-423`

**Reproduction.** In separate Python processes, change one module in memory and run the whole test file. Each of these mutations exited 0 with 11 passes.

- Disable the cohort-ID mismatch check.
- Freeze empty thresholds.
- Replace the OOS results with a fixed Sharpe of 777.
- Replace the yearly/stress table with a fake value of 111.
- Set absent parity to FAKE. The test accepts UNKNOWN anywhere in the document.

**Required fix.** Assert the full frozen content against the source records and compare each output section with its own evidence in Markdown and JSON. Add a wrong-cohort case and the above negative paths. Use real classification and an authenticated release fixture. The current hand-built release dictionary bypasses the boundary under review.

## MINOR 1 · The returned snapshot is shallowly frozen
`evaluation/freeze.py:71-89,170-216`

**Reproduction.** Calling `bundle.thresholds.clear()` succeeded. The stored threshold remained 0.5 and finalization rejected the modified digest. The ledger protection worked, but the returned artifact changed.

**Required fix.** Protect nested values with immutable storage or defensive copies on access while preserving canonical serialization. Test nested lists and dictionaries as well as field assignment.

## MINOR 2 · Output paths can destroy or strand report artifacts
`evaluation/candidate_report.py:194-214`

**Reproduction.** With `out_md_path=Path("out.json")` the sidecar replaced Markdown and NEXT_RESEARCH was recorded. Existing Markdown and JSON files were overwritten. Making the sidecar path a directory caused PermissionError after Markdown was written, with no REPORTED row.

**Required fix.** Require distinct output paths, prevent clobbering prior reports, stage both files and handle partial failures with a recoverable publication and ledger sequence.

## Verification

- `uv run pytest tests/unit/test_freeze_and_report.py -q` exited 0 with `11 passed in 2.34s`.
- `uv run mypy --strict evaluation/freeze.py evaluation/candidate_report.py tests/unit/test_freeze_and_report.py` exited 0 with `Success: no issues found in 3 source files`.
- `uv run python tools/dev_gate.py --task T2_03` exited 0 with `GATE PASSED`. All displayed checks were OK.
- `git diff --name-only main...HEAD` listed only the four owned paths. `git diff --check main...HEAD` was silent and exited 0. Both external working trees were clean at `59e13d6` and `2f57dd2`. The former was one commit ahead of its remote.
- Eleven other isolated mutations each exited 1 with one failed and ten passed. They bypassed the human, pending, bundle hash, usable class, missing decision, released class, code hash, historical warning, terminal transition, required field or recorded class checks. All mutations were process-local.
- The declared bundle fields, report field tuple and required call forms are present. The workflow adds an optional keyword-only clock. Missing decisions and NOT_EVALUATED returned REJECTED with no queue, consistent with the task's fail-closed result. Their stored incoming decisions were null and ADVANCE respectively. No live deployment, pilot tracking, kill switch, BRAIN submission, reactivation path, skipped tests, xfails, tolerance weakening or swallowed exceptions were found in the change.
- No attestation issued. `--verify` was not run because the verdict is FAIL.
