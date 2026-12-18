FAIL
blocker_count: 5
major_count: 6
minor_count: 1

# T2_03 Attempt 2 · Cross-family review

Reviewed `9970e05734a229abc99dc584a85f9fc5ce68b591` against `main` at `a736faab7da0cd5afd454fffd9f28980d77cbd08`. Implementer family anthropic, reviewer family openai. Attestation withheld.

The tests and gate passed. All four leads reproduced. The ID check is reached, but removing it leaves all six substitution tests green. Reproductions used scratch copies outside the worktree, temporary SQLite ledgers, the test module's synthetic simulation records and the real judge and release filter. No market data was used.

## Attempt 1 disposition

| Item | Attempt 2 result |
|---|---|
| B1 | Partial. Unicode and registration matching work. The first snapshot can still be substituted. See B4. |
| B2 | Partial. An invented release alone fails. A genuine rejection can still produce a report. See B2, B3 and M2. |
| B3 | Partial. Explicit class conflicts fail. The classification can predate the bundle. See B3 and M2. |
| B4 | Partial. Substituting the OOS dictionary fails. The workflow reads private records and accepts arbitrary nested report data. See B1 and M3. |
| M1 | Partial. The pending version and evaluation deadline are checked. Stage, chronology and report identity remain incomplete. See B3, B5 and M1. |
| M2 | Closed for competing finalizations. A local lock and a verdict-independent key protect one outcome. Publication has a separate race. See M5. |
| M3 | Primary policy and reference flags fixed. Execution and fill strings still have limited validation. See cost observations below. |
| M4 | Partial. Three IS metrics are compared and headings alone fail. See M3 and M4. |
| M5 | Closed for available inputs. The fixture preserves IS seed 473 and run ID. No OOS seed is exposed by the approved projection. |
| M6 | Partial. The earlier field substitutions now have assertions. Guard mutations still survive. See M6. |
| m1 | Partial. Ordinary nested mutators raise, but base container methods still mutate the snapshot. See m1. |
| m2 | Partial. Distinct paths and no-clobber checks work. Concurrent publication and second-write recovery fail. See M5. |

## BLOCKER B1 · Zone A requires direct access to the private Zone B ledger

`evaluation/freeze.py:315-325,337-344,417-459,494-516,706-707`, `evaluation/candidate_report.py:213-219`, `core/zones.py:306-329`, `evaluation/zone_b/release_filter.py:325-357`

**Reproduction.** With the fixture zone map, `assert_zone_boundary(ZoneId.ZONE_A, env.ledger_b.db_path, env.zone_map)` raised `ZoneAccessDeniedError`. The same workflow read registration, release events, completion and verdicts there. With `release_fields=["decision"]`, the filter returned only `{"decision":"ADVANCE"}`. Zone A also stored the private release event and verdict IDs. The lookup never checks intended recipient or purpose. The specified call forms without a B handle fail closed, so ordinary Zone A callers cannot complete the task under the P2 §3 boundary.

**Required fix.** Keep private verification inside Zone B. Supply an authenticated, policy-approved handoff binding the intended recipient, purpose, freeze, candidate, cohort, outcome and exact projection. Verify it from Zone A without database access or copying private identifiers. Preserve fail-closed behavior and test with Zone A denied access to the B path.

## BLOCKER B2 · A rejected verdict can become a Candidate Report

`evaluation/freeze.py:461-487`, `evaluation/candidate_report.py:219-240`, `tests/unit/test_freeze_and_report.py:684-708`

**Reproduction.** Freeze the normal card and evaluate with `net_calmar=0.1, net_sharpe=0.1`. The actual release said `REJECT`. Instead of finalizing, append one worker-authored `LIVE_PILOT_READY` event with that release, its digest, genuine release and verdict IDs, card/cohort IDs, bundle hash, class, `decision="REJECT"` and `to_state="LIVE_PILOT_READY"`. Both report files were created and one NEXT_RESEARCH was recorded. Verification discards the event envelope and trusts the payload's destination. The existing forged-event test omits the release entirely.

**Required fix.** Derive eligibility from the authenticated Stage 4 pass and usable class on both paths. Require an authorized finalized transition with matching event type, actor provenance, identity, state, decision and reason. Reject contradictory, withheld or failed outcomes before writing anything. Test a complete contradictory event with an authentic release.

## BLOCKER B3 · The approved bundle can postdate its evidence or even its evaluation

`evaluation/freeze.py:394-414,435-459,561-567,659-681,805-808`, `evaluation/cohort.py:191-235`, `tests/unit/test_freeze_and_report.py:56,302-326,902-921`

**Reproduction.** The classification recorded a Dec 31, 2024 freeze and Jan 1, 2025 minimum event. Set the workflow clock to Feb 1, inside the Jan 1–Feb 14 window and before the Feb 15 evaluation deadline. Finalization and reporting accepted INDEPENDENT_OOS. The default fixture already freezes exactly at the minimum, while T2_02 requires a strictly earlier freeze. In a separate case, calling `evaluate()` before `freeze()` still allowed readiness and reporting. The ordinary fixture timestamped readiness Jan 1 for a Feb 16 release. The class lookup checks only policy hash and label.

**Required fix.** Bind the actual approved snapshot and freeze time to the locked scope, classification inputs, evaluation and release. Require a verified pre-evaluation freeze and prospective chronology for independent evidence. Where historical evaluation is permitted, require a consistent historical classification and warning. Reject stale or impossible sequences. Use a progressing clock and cover equality, mid-window freeze and evaluation before approval.

## BLOCKER B4 · A matching registration does not authenticate the approved snapshot

`evaluation/freeze.py:346-391,549-557,623-643`, `tests/unit/test_freeze_and_report.py:558-565,614-644`

**Reproduction.** In two fresh fixtures with the same registered contract and code, copy the first fixture's FROZEN payload into the second as its only freeze. Set thresholds to `{"fake":0}`, recompute the bundle digest, set sibling `is_evidence.metrics.net_sharpe=777` and use the public actor string `own.freeze_workflow`. The second ledger's verdict still said 1.3. With report Sharpe 777, finalization returned LIVE_PILOT_READY and reporting succeeded. The existing test adds a duplicate, so uniqueness masks this case. Separately, registering and supplying the same name `worker` succeeded. This latter result requires registration access and shows the dependency on the registration writer.

**Required fix.** Require trusted human authorization bound to the exact snapshot, card version, policy and IS evidence identity. Verify the stored fields against the approved digest and re-read the authoritative IS records. A matching actor string and self-computed hash cannot establish provenance. Test replacement as the sole record.

## BLOCKER B5 · Missing trial accounting and a non-Stage-3 run pass the IS gate

`evaluation/freeze.py:741-790`, `tests/unit/test_freeze_and_report.py:330-390,925-957`, `03_defense_engine_v4_3_1.md:132-133`

**Reproduction.** In separate fixtures, change only the referenced run's stage to 2 while leaving the verdict at 3, or omit the trials row from an otherwise valid Stage 3 run. Both cases froze, reached LIVE_PILOT_READY and wrote reports. The latter reported `trials="UNKNOWN"`. Section 6.3 treats missing trial records as a hard defect.

**Required fix.** Check run stage and identity against the verdict and pending candidate. Require complete, attributable trial accounting before approval and verify it on consumption. Add independent negative tests for both inputs.

## MAJOR M1 · Report identity can change after freeze

`evaluation/candidate_report.py:220-226,271-280`, `evaluation/freeze.py:632-642`

**Reproduction.** Finalize version 1, then report with `case.card.model_copy(update={"version":2})`. The report succeeded for version 2. Changing version, root, parents, cycle, campaign or context snapshot individually left `compute_spec_hash` unchanged. The report draws lineage from the caller.

**Required fix.** Bind the complete versioned card identity and lineage to the approval and use the recorded values for output. Check each caller field independently, including fields outside the spec hash.

## MAJOR M2 · Narrow releases let caller input change the recorded evidence

`evaluation/freeze.py:270-275,450-459,664-681`, `evaluation/zone_b/release_filter.py:325-357`

**Reproduction.** With only `decision` released, a valid ADVANCE plus caller class NOT_EVALUATED recorded REJECTED with EVIDENCE_NOT_EVALUATED. An INVALID simulation released `{"decision":null}` and caller class INDEPENDENT_OOS was recorded on the rejection. With `approved_fields=[]` the real filter returned `{}`. Finalization raised FreezeApprovalError and wrote no rejection, unlike the other withheld-decision case.

**Required fix.** Resolve usability and effective disposition in the trusted handoff, including when class or decision is withheld. Refuse caller contradictions and distinguish a verified empty projection from an invented one. Preserve separate UD-01 evidence statuses in the authorized record without disclosing withheld details. Test each projection and conflicting class.

## MAJOR M3 · Required report evidence is missing or unverifiable

`evaluation/candidate_report.py:57-63,87-145,160-190,270-312`, `tests/unit/test_freeze_and_report.py:201-218,1006-1033`, `03_defense_engine_v4_3_1.md:133`

**Reproduction.** On the normal passing fixture with parity absent, supply numeric ES 777, yearly returns `{"2022":111.0}` and sizing overlay `{"name":"x","raw_bars":["UNRELEASED_MARKER"]}`. All three values appeared in Markdown. The report contained no manifest or reproduction method. The overlay is caller data, so this demonstrates unvalidated content, not evidence of an actual private data transfer. Only drawdown, Calmar and Sharpe are compared to IS records.

**Required fix.** Validate nested schemas and bind figures to recorded evidence or approved aggregates. Include manifest, reproduction instructions, trial and exposure context, uncertainty and correction limits, with explicit unavailable values where permitted. Reject extra payload fields. Test numeric substitutions, nested omissions and both output formats.

## MAJOR M4 · A historical warning can be invisible to the reader

`evaluation/candidate_report.py:314-328,401-419`, `tests/unit/test_freeze_and_report.py:1163-1189`

**Reproduction.** Render a historical report whose template begins with a visible “Independent OOS pass” and puts `{{ historical_pass_banner }}` in an HTML comment before the normal section loop. The report was accepted. An independent report with a HISTORICAL_PASS header and a duplicate performance heading also passed. Substring positions cannot establish visible, unique content.

**Required fix.** Generate the authoritative class and warning in a fixed visible header and constrain the body template. Verify exactly one section per required field and reject contradictory labels. Test hidden warnings and duplicate headings.

## MAJOR M5 · Publication can leave an extra pair or a permanently incomplete lifecycle

`evaluation/candidate_report.py:241-242,343-398`, `tests/unit/test_freeze_and_report.py:1225-1233,1290-1310`

**Reproduction.** Start two reports for the same ready card at `a.md` and `b.md`, synchronizing both immediately before appending REPORTED. One returned `b.md`, the other raised PolicyViolationError. Both Markdown and JSON pairs remained with one REPORTED and one NEXT_RESEARCH. Separately, raise OSError only on NEXT_RESEARCH. The ledger retained one REPORTED and zero NEXT_RESEARCH. Retrying at a new path failed as already recorded.

**Required fix.** Serialize the check and publication per local card. Associate cleanup with the actual winning path and digest. Commit both transitions atomically or allow an idempotent retry to verify and finish an incomplete publication. Test both schedules and all remaining files.

## MAJOR M6 · The tests accept disabled validation checks

`tests/unit/test_freeze_and_report.py:428-435,484-526,614-644,684-708,791-848,886-922,961-985,1106-1137,1192-1222`

**Reproduction.** Remove only `or value != expected` at `evaluation/freeze.py:280`. The six substitution tests exited 0 with 6 passed and 63 deselected. Both wrong-ID tests normally reach the check. The digest lookup still rejects their input. The opposing classes in the concurrency test also encounter the class disagreement check before competing for the lock.

For a broader check, I instrumented every Python `if` whose first body statement is `raise` in the two modules. The scratch baseline passed all 69 tests. Of 92 such guards, 57 triggered. For each triggered guard I disabled only that guard and reran the tests that had triggered it, stopping at the first failure. **41 mutations caused a test failure and 16 survived**. This measures whole guards, not every term of a compound expression or every exception handler.

| Result | `evaluation/freeze.py` lines | `evaluation/candidate_report.py` lines |
|---|---|---|
| Disabled individually, affected tests exited 0 | 195, 213, 274, 280, 283, 286, 293, 410, 514, 531, 669, 730, 741 | 94, 138, 216 |
| Never raised in the baseline | 156, 172, 178, 185, 192, 234, 239, 243, 291, 316, 342, 356, 360, 373, 382, 404, 442, 450, 454, 474, 479, 484, 502, 537, 539, 559, 660, 733, 738, 754, 788 | 174, 227, 408, 418 |

**Required fix.** Isolate each reachable rejection from downstream checks and assert the specific refusal and absence of side effects. Examples include an otherwise matching prohibited approver, a valid cost object with just the model changed, wrong IDs tested at the validator, a missing classification with its specific error, an otherwise valid failing IS verdict, gross below zero with net zero, and an actual rejected outcome passed to reporting. Exercise complete conflicting records, malformed inputs, both ledger roles and release commitments. Remove or justify unreachable guards. Rerun individual mutations.

## MINOR m1 · The snapshot's nested containers still accept base-class writes

`evaluation/freeze.py:90-123,146-150`, `tests/unit/test_freeze_and_report.py:1237-1258`

**Reproduction.** On a returned bundle, `dict.clear(bundle.thresholds)` and `list.append(bundle.universe,"BAD")` succeeded and changed its digest. This affects the in-memory object. The stored ledger copy remains separate.

**Required fix.** Use immutable internal containers or defensive copies with explicit canonical serialization. Test mutation through base methods as well as normal instance methods.

## Scope and verification

- The keyword-only clock supports deterministic tests. The extra B handle is operationally mandatory and addressed in B1. The tests import private helpers from `tests/unit/test_zone_b_runner.py` via `tests/unit/test_freeze_and_report.py:52,143-155,221-275`. Collection worked. They construct simulation records directly, so the tests exercise the judge and filter without proving a full runner execution. Prefer shared test fixtures. Keep OOS seed UNKNOWN unless authorized evidence supplies it.
- The fixture froze `perp:stress/robust_1` at 10 bp round trip and two ticks with zero fees informational only and decision-ineligible. `evaluation/freeze.py:230-235,258-266` also accepted `"0% fee"` as an order type and fill string. Missing keys became UNKNOWN and reporting succeeded. Validate recognized execution terms and distinguish unavailable metadata from a missing mandatory cost. No zero-only primary was observed.
- No reactivation queue, live deployment, pilot tracking, external ACK or BRAIN submission was found in the change. The effective rejection reason is generic for non-ADVANCE. It does not by itself establish whether the private verdict was inconclusive or refuted. The evidence and reporting defects above prevent UD-01/UD-03 acceptance.
- `uv run pytest tests/unit/test_freeze_and_report.py -q` exited 0 with `69 passed in 57.19s`.
- `uv run mypy --strict evaluation/freeze.py evaluation/candidate_report.py tests/unit/test_freeze_and_report.py` exited 0 with `Success: no issues found in 3 source files`.
- `uv run python tools/dev_gate.py --task T2_03` exited 0 with `GATE PASSED`. All displayed checks were OK.
- The scratch pytest runs outside project configuration emitted five unknown Docker mark warnings. An exploratory combined mutation had 2 failures and 67 passes. The table uses separate single-guard reruns.
- Before review edits, `git status --porcelain` was empty and `git diff --check main...HEAD` exited 0 without diagnostics. `git diff --name-only main...HEAD` listed the four owned paths and the prior review. Read-only Git checks showed clean external working trees at `59e13d6` (one commit ahead of origin/main) and `2f57dd2`.
- FAIL. No attestation generated or verified.
