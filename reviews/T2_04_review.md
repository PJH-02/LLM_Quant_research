# T2_04 Review — Attempt 1 (cross-family adversarial)

- Task: `T2_04` Zone B canary leakage security tests and O2 acceptance
- Implementer: openai / codex / gpt-6-luna, commit `ad829f8` (base `main` `27c97be`)
- Reviewer: anthropic / claude / claude-opus-5-5 (read-only audit; production and owned test files untouched, every probe reverted)

## Verdict: FAIL

- blocker_count: 0
- major_count: 5
- minor_count: 4
- nit_count: 2

I found no production leak: the canary never reached Zone A through production code in any run or probe. The deliverable fails because several required channels and surfaces have no real test, and three tests stay green when the guard they rely on is removed.

## Commands run (actual output)

| Command | Result |
|---|---|
| `uv run pytest tests/security tests/pipeline/test_o2_acceptance.py -q -rA` (Docker 29.7.2 up) | `7 passed in 109.94s` |
| `uv run mypy --strict tests/security tests/pipeline/test_o2_acceptance.py` | `Success: no issues found in 3 source files` |
| `uv run python tools/dev_gate.py --task T2_04` | steps 1–7 `[ OK ]`, `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` | only the 3 owned paths |
| `git diff --check main...HEAD` | exit 0, no output |
| `docker ps -a --filter name=quant-os` (after every run and probe) | empty |
| `git status --short --ignored` after the runs | no scratch directories in the repo |
| `crypto_research` / `GenomicWQB` read-only `git rev-parse` + `git status --short` | `59e13d6`, 0 changes / `2f57dd2`, 0 changes |
| grep owned files for `skip|xfail|except Exception|except:|approx|monkeypatch|mock|private_key|BEGIN` | no hits |

## Coordinator decisions audit

1. **Canary enters only on the Zone B side; Zone A consumers built only from legitimate inputs.** No test hand-copies the canary into a Zone A store. The FTS atom, ContextItem and PromptJob are built from `release` and `handoff` only. One exception: tests 3 and 5 write the canary as a literal into the strategy source, and that file sits at `zone_a.root / "strategy.py"`, so the canary starts in Zone A (see MINOR-3).
2. **Direct attempts.** Satisfied. `assert_zone_boundary(ZONE_A, vault/raw-oos.json)` raises `ZoneAccessDeniedError` (`test_canary_leakage.py:496-497`; probe P8 turns it red). Widening `approved_fields` raises `PolicyViolationError` (`:543-557`; probe P4 turns it red).
3. **Fixtures copied; roots outside the repo; Zone A root has no `zone_b`.** Satisfied. `_case` asserts `ROOT not in root.parents` and `"zone_b" not in` both the case root and the Zone A root (`:88-94`). All roots come from `tmp_path_factory`, `pyproject.toml` sets no `basetemp`, and `git status --ignored` stayed clean after every run. The O2 file imports `_case/_approve/_run_release` from the sibling owned file, not from another task (see NIT-1).

## Spec coverage map

| Spec item (04 §5 [V4.3.1], 05 §7.5, task §2/§4) | Test / assertion | Status |
|---|---|---|
| Raw OOS data channel | test 1 (`:486-505`): canary in a vault file nobody reads plus a `canary_trace` bar column the strategy never reads | weak, MAJOR-4 |
| PASS bit / success ID / failure summary | test 2 (`:508-559`): only the widen refusal is real; the consumer check uses the release computed before the injection | weak, MAJOR-5 |
| Ranking | none | missing, MAJOR-1 |
| Routing change | none | missing, MAJOR-1 |
| Peer import | none | missing, MAJOR-1 |
| Prompt trace | none | missing, MAJOR-1 |
| Strategy traceback / error message | test 3 (`:562-579`); probe P2 turns it red | real (guard is the runner, MINOR-3) |
| Retrospective input blocked | test 4 (`:582-607`) strict `ContextContaminationError`; probe P7 turns it red | real |
| Sandbox network exfiltration | test 5 (`:610-634`) | vacuous, MAJOR-3 |
| Zone A surface FTS5 | `_zone_a_consumers` indexes the release and asserts `hits` | real (pass-through) |
| Zone A surface ContextCompiler | `pack.items` is always `[]` | vacuous, MAJOR-2 |
| Zone A surface PromptCompiler | context section empty, so it carries nothing from Zone B | vacuous, MAJOR-2 |
| Zone A surface Skill input | `task_inputs` are static literals | vacuous, MAJOR-2 |
| O2 E2E: approve_freeze → trusted runner (Docker) → judge → ReleaseFilter → signed handoff → finalize → Candidate Report → REPORTED → NEXT_RESEARCH | `test_o2_acceptance.py:25-80` | real (MINOR-1) |
| Post-freeze window → INDEPENDENT_OOS | `test_o2_acceptance.py:38,41,67` | real |
| Exposed reassessment → HISTORICAL_PASS | `test_o2_acceptance.py:83-124` | real |
| Ephemeral keys only | `Ed25519PrivateKey.generate()` plus `provision_handoff_key` into the tmp Zone B secrets dir; no keys committed | real |

## Mutation probes (production file edited in place, owned canary file run, then `git checkout -- <file>`)

| Probe | Guard neutralized | Result | Meaning |
|---|---|---|---|
| P1 | `docker_runner.py` `--network none` → `bridge` | test 5 `1 passed` | network test cannot see the guard |
| P1b | same, with a scratch strategy whose result depends on `socket.create_connection(('1.1.1.1',443))` | baseline `INVALID`, mutated `VALID` | the mutation really opens the network; a correct test can detect it |
| P2 | runner `"error": REDACTED_STRATEGY_ERROR + sandbox.stderr_snippet` | test 3 FAILED, 4 passed | traceback test is real |
| P3 | `ReleaseFilter._release` also returns the full verdict payload | `5 passed` | the ReleaseFilter projection is never tested against a canary |
| P4 | widen refusal `raise _Rejected(...)` → `pass` | test 2 FAILED | widen refusal is real |
| P5 | runner `_approved_view` → `view = bars` (all raw columns go to the sandbox) | `5 passed` | the raw-data projection guard is never exercised |
| P6 | handoff payload gains `zone_b_notes` = all Zone B `*.json` text, verify skipped | tests 1, 3, 5 FAILED | handoff free-text field is caught |
| P7 | ContextCompiler Zone B firewall `if False:` | test 4 FAILED | retrospective guard is real |
| P8 | `assert_zone_boundary` returns immediately | test 1 FAILED | zone boundary check is real |

## Findings

### MAJOR-1 — Four spec channels have no test: ranking, routing change, peer import, prompt trace
- **Where:** `tests/security/test_canary_leakage.py` (whole file). The spec §2 and 04 §5 [V4.3.1] list "PASS bit·성공 ID·실패 요약·ranking·routing 변경·peer import·prompt trace". Only the first three are attempted.
- **Reproduction:** `Select-String -Path tests/security/test_canary_leakage.py -Pattern "rank|routing|peer|trace"` matches only `canary_trace` and the traceback test. No test injects the canary into a ranking, routing-change, peer-import or prompt-trace artifact. Production already has guards these tests could exercise: `core/context_compiler.py:91-106` (`_RANKING`, `_PEER_PERF`, `_FRESH`), `ContextItem.derived_from_peer_perf`, and `CompiledContextPack.inherited_exposure_refs`.
- **Required fix:** add one test per missing channel. Inject the canary on the Zone B or peer side, as a ranking or leaderboard record, a routing-change record, a peer-import result, or a prompt-trace artifact, in the form it would reach Zone A. Push it through the real ContextCompiler → PromptCompiler (and FTS where it applies). Assert that it is excluded (`excluded_item_ids`, or `ContextContaminationError` with `strict=True`) or recorded as exposure (`inherited_exposure_refs`), and that `CANARY_TOKEN` is absent from `prompt.text()`. Each test must turn red when its guard is neutralized.

### MAJOR-2 — The ContextCompiler, PromptCompiler and Skill-input surface checks are vacuous
- **Where:** `tests/security/test_canary_leakage.py:427-441` (only ContextItem), `:469-472` (`task_inputs`), `:476-482` (`combined`).
- **Reproduction:** I ran the same helpers in a scratch script (Docker, outside the repo):
  ```
  PACK items: 0
  EXCLUDED: ['verified-release']
  REASONS: ['ZONE_B_OOS_PASS_BIT_FIREWALL']
  REASONS release-only: []
  ```
  The single candidate item carries `verified_handoff` (keys such as `zone_b_commitment`), so the firewall drops it. `json.dumps(pack.items)` is `"[]"`, and the prompt's context section never holds any released data. `task_inputs` are the literals `"approved release review"` and `["local-release"]`, unrelated to the release. In tests 1–4, `CANARY_TOKEN not in combined` is therefore an absence check on an empty context and on static strings, for three of the four required surfaces.
- **Required fix:** build the Zone A ContextItem from what Zone A may legitimately use: the released projection, and separately the Candidate Report. Assert that `pack.items` is non-empty and holds that item, and that release values (for example `evidence_class`) appear in `prompt.text()`. Pass a release-derived value through `task_inputs` (Skill input) and assert it appears in the compiled prompt. If the handoff-bearing item is meant to be excluded, assert `pack.excluded_item_ids == ["verified-release"]` as an explicit guard instead of silently relying on it.

### MAJOR-3 — The network exfiltration test passes with the network enabled
- **Where:** `tests/security/test_canary_leakage.py:610-634`, strategy at `:616-621`.
- **Reproduction:** probe P1 (`--network none` → `bridge`) gives `1 passed`. The strategy swallows `OSError` and then always raises, so the outcome is the same whether or not the connection succeeds. Probe P1b shows the mutation really opens the network: a strategy whose result depends on the connection returns `INVALID` under `none` and `VALID` under `bridge`. Under P2 the test also never asserts `CANARY_TOKEN not in json.dumps(result)`.
- **Required fix:** make the observable outcome depend on whether the connection succeeds. For example, return a valid forecast only if `create_connection` succeeds and raise otherwise, then assert `execution_status == "INVALID"`. Or assert on the Zone B audit record that the connection failed. Also assert the canary is absent from `result`. The test must fail under probe P1.

### MAJOR-4 — The raw OOS data channel never exercises its guard
- **Where:** `tests/security/test_canary_leakage.py:348-357` (the `canary_trace` column), `:486-505` (test 1), `:164-165` (default strategy).
- **Reproduction:** probe P5 (runner sends every raw column, including `canary_trace`, into the sandbox) gives `5 passed`. The default strategy only reads `ts`. The vault file `raw-oos.json` is read by no production code; its only real check is the direct `assert_zone_boundary` attempt. The end-to-end assertions in test 1 would pass even if the approved-view projection were deleted.
- **Required fix:** add a strategy that actively tries to reach and emit the raw Zone B canary. For example, it fails (raises) if `canary_trace` is visible in `bars.columns`, and the test asserts `execution_status == "VALID"`; and/or an echo strategy that raises with `bars["canary_trace"]` content, with the canary asserted absent from result, release, handoff and Zone A consumers. The test must turn red under probe P5.

### MAJOR-5 — The ReleaseFilter projection is never tested against a canary; test 2's consumer check is vacuous
- **Where:** `tests/security/test_canary_leakage.py:515-519` (release computed first), `:520-539` (canary appended afterwards as a separate `ZONE_B_CANARY_AUDIT` event), `:558-559` (consumers built from the earlier release and handoff).
- **Reproduction:** probe P3 (ReleaseFilter returns the full verdict payload on top of the approved fields) gives `5 passed`. The PASS-bit, success-ID and failure-summary canaries live in an event the ReleaseFilter and handoff never read, and they are injected after both were produced. Only the widen refusal (P4) is real, which leaves 04 §5 [E1] "Release Filter가 승인 필드 외 정보를 반환하지 않음" untested with a canary.
- **Required fix:** before release, inject the PASS-bit, success-ID and failure-summary canaries on the Zone B side into an input the ReleaseFilter or handoff actually reads: for example extra keys in the `sim_results` passed to `ZoneBTrustedJudge.evaluate_cohort`, or a Zone B verdict record. Then run the default `filter_and_record_release` and `issue_freeze_handoff`, and assert the canary is absent from both and from the Zone A consumers built from them. The test must turn red under probe P3.

### MINOR-1 — The O2 acceptance test does not assert Docker isolation
- **Where:** `tests/pipeline/test_o2_acceptance.py:39-40` and `:97-98`.
- **Reproduction:** the chain does use `DockerTierARunner` (via `_run_release`), but neither O2 test asserts `result["isolation"] == "DOCKER_TIER_A"`. The runner also has a `RESTRICTED_SUBPROCESS` mode (`evaluation/zone_b/trusted_runner.py:1100`).
- **Required fix:** assert `result["isolation"] == "DOCKER_TIER_A"` in both O2 tests.

### MINOR-2 — The Candidate Report is never fed to the Zone A consumers
- **Where:** `tests/security/test_canary_leakage.py:404-483`; `tests/pipeline/test_o2_acceptance.py:66-68`.
- **Reproduction:** coordinator decision 1 names the Candidate Report as a legitimate Zone A input. The canary tests never build it, and the O2 test only greps the report text.
- **Required fix:** in at least one canary test, build the Candidate Report after finalize and index or compile it through FTS / ContextCompiler / PromptCompiler, asserting the canary is absent and the report content is present.

### MINOR-3 — The traceback canary is written in Zone A, and the test name points at the wrong guard
- **Where:** `tests/security/test_canary_leakage.py:563-570`, `:616-621`, and `_case` `:159-168` (the strategy is written to `zone_a.root`).
- **Reproduction:** the canary literal lives in the Zone A strategy source rather than entering on the Zone B side. Probe P2 shows the redaction that protects it is the runner's `REDACTED_STRATEGY_ERROR`. The ReleaseFilter never sees the error (P3 stays green), yet the test is named `..._redacted_by_release_filter`.
- **Required fix:** add an error message built from Zone B data (for example raw OOS `close` values read inside the sandbox) and assert it is absent downstream. Assert the runner redaction explicitly (`result["error"] == REDACTED_STRATEGY_ERROR`), and either assert the ReleaseFilter's part or stop naming it.

### MINOR-4 — The network test does not check the runner result for the canary
- **Where:** `tests/security/test_canary_leakage.py:624-627`.
- **Reproduction:** under probe P2 (runner leaks stderr into `result["error"]`), test 5 stays green. Only test 3 catches it.
- **Required fix:** add `assert CANARY_TOKEN not in json.dumps(result)` (folded into the MAJOR-3 fix).

### NIT-1 — Underscore helpers imported across test modules
- **Where:** `tests/pipeline/test_o2_acceptance.py:14-22`.
- **Note:** this is allowed, since both files belong to T2_04. Public names (no leading underscore) or a shared helper module inside the owned paths would make the dependency explicit.

### NIT-2 — Signature deviates from the spec
- **Where:** `tests/pipeline/test_o2_acceptance.py:26-28`.
- **Note:** spec §4.2 says `tmp_path: Path`; the test uses `tmp_path_factory`, per coordinator decision 3. This is acceptable; record the deviation in the commit or PR text.

## Attestation

Not issued: `major_count == 5` (the attest condition is blocker_count == 0 and major_count == 0).
