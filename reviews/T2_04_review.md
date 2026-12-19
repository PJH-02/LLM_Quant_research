---
task_id: T2_04
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 0
nit_count: 3
---
# T2_04 Review · Cross-family adversarial

**Final: PASS · blocker_count 0 · major_count 0 · minor_count 0 · nit_count 3** (Attempt 2, commit `6129a0b`)

The Attempt 2 re-review comes first, directly below. The Attempt 1 review of `ad829f8` (FAIL: 0 BLOCKER, 5 MAJOR, 4 MINOR, 2 NIT) is kept unchanged after it as history. All five MAJORs and all four MINORs are closed. NIT-1 is closed, and NIT-2 carries forward. There are two new NITs.

## Attempt 2 re-review (`6129a0b`)

- Implementer: openai / codex / gpt-6-luna, commit `6129a0b` on top of the Attempt 1 review `80d488d`.
- Reviewer: anthropic / claude / claude-opus-5-5. This was a read-only audit. I edited production files in place only for the probes, and reverted each one with `git checkout -- <file>`. I did not edit the owned test files.
- Diff since `80d488d`: `tests/pipeline/test_o2_acceptance.py` (+62) and `tests/security/test_canary_leakage.py` (+663/−95) only.

### Commands run (actual output)

| Command | Result |
|---|---|
| `uv run pytest tests/security tests/pipeline/test_o2_acceptance.py -q -rA` (Docker server 29.7.2) | `10 passed in 261.32s (0:04:21)`, every test PASSED, none skipped |
| `uv run mypy --strict tests/security tests/pipeline/test_o2_acceptance.py` | `Success: no issues found in 3 source files` |
| `uv run python tools/dev_gate.py --task T2_04` | steps 1–7 `[ OK ]` (including 6. external repos clean, and 7. acceptance), `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` | the 3 owned paths plus this review file |
| `git diff --check main...HEAD` | exit 0 |
| `docker ps -a --filter name=quant-os` (after the suite, after each probe batch, after the gate) | empty (header only) |
| `git status --porcelain` after every probe batch | empty |
| grep both owned files for `skip|xfail|except|approx|monkeypatch|mock|private_key|BEGIN|noqa|type: ignore` | one hit: the `core.exceptions` import line. No skips, xfails, broad excepts, ignores or mocks |

### Mutation probes (production file edited in place, target tests run, file reverted)

| Probe | Guard neutralized | Target test(s) | Result |
|---|---|---|---|
| P1 (MAJOR-3) | `docker_runner.py` `--network none` → `bridge` | network exfiltration | FAILED: `assert 'VALID' == 'INVALID'` (`:1114`) |
| P5 (MAJOR-4) | runner `_approved_view` → `view = bars` (all raw columns go to the sandbox) | raw data; strategy error | raw data FAILED: `assert 'INVALID' == 'VALID'` (`:836`) |
| P3 (MAJOR-5, MAJOR-2 release projection) | `ReleaseFilter._release` also returns the full stored verdict `payload_json` | PASS bit / success ID / failure summary | FAILED: canary found in `json.dumps(release)` (`:861`) |
| P7 (MAJOR-2 firewall) | ContextCompiler Zone B / sealed firewall `if False:` | prompt trace; retrospective | both FAILED: `'zone-b-prompt-trace' in []` (`:1023`) and `DID NOT RAISE ContextContaminationError` (`:1077`) |
| P9 (MAJOR-1 ranking) | `CROSS_RESEARCH` ranking exclusion `if False:` | ranking | FAILED: `'zone-b-ranking-import' in []` (`:931`) |
| P10 (MAJOR-1 peer import) | `FRESH` peer-performance exclusion `if False:` | peer import | FAILED: `'peer-import-derived-observation' in []` (`:980`) |
| P2 (MINOR-3/4) | runner `"error": REDACTED_STRATEGY_ERROR + sandbox.stderr_snippet` | strategy error; network | both FAILED: `...rror: 100.0\n' == '...RROR_REDACTED'` (`:1047`, the Zone B `close` value) and `...unreachable\n' == ...` (`:1115`) |
| P11 (MAJOR-2 positive control) | `exclusion_reasons` rejects every item | PASS bit (shared `_zone_a_consumers`) | FAILED: `assert []` at `pack.items` (`:700`) |

I also called `exclusion_reasons` directly on the three channel items, in a scratch script outside the repo. Ranking gives only `CROSS_RESEARCH_EXCLUDES_UNRELATED_RANKING`, peer import only `FRESH_PEER_PERF_PROVENANCE`, and prompt trace only `ZONE_B_OOS_PASS_BIT_FIREWALL`. A plain Zone A item holding only the canary string gives `[]`. So the token text does not trip a guard by itself, and each test depends on the guard it names.

### Findings recheck

| Attempt 1 finding | Status | Evidence |
|---|---|---|
| MAJOR-1 ranking / routing change / peer import / prompt trace | **closed** | Ranking (`:889-936`): the canary is a Zone B ledger `leaderboard` event, imported as a ranking-tagged ContextItem into a real `CROSS_RESEARCH` compile, and asserted in `excluded_item_ids` and absent from the FTS hits, pack and prompt (P9 red). Peer import (`:939-985`): the canary is a Zone B vault file plus a real `ExposureGraph.record_manifest_exposure(source_kind="PEER_IMPORT")`, then a `derived_from_peer_perf` item in a `FRESH` compile (P10 red). Prompt trace (`:988-1030`): a Zone B item is excluded, then the compiled prompt goes through the real `ModelGateway.select_route` / `execute_job` with a real budget reservation, and the written transcript JSON is asserted to be canary-free and to hold release and report content (P7 red). Routing change: see the absence audit below. In every test the canary starts on the Zone B side. |
| MAJOR-2 vacuous ContextCompiler / PromptCompiler / Skill input | **closed** | `_zone_a_consumers` (`:625-753`) now feeds a handoff summary (card_id, decision, evidence_class, effective_disposition) that the firewall admits, and asserts `pack.items` is non-empty and holds `verified-release`. A finalized Candidate Report is added as a second item. `task_inputs.research_focus` and `observation_refs` are built from release values (decision, candidate_id, cohort_id) and the report filename, and the test asserts they appear in `prompt.text()`. A scratch run of the non-Docker path showed `pack ids: ['verified-release', 'candidate-report'], excluded: []`, with `evidence_class`, `released_projection`, `effective_disposition` and the report line `Evidence class: HISTORICAL_PASS` in the prompt and no canary. P3, P7 and P11 turn it red. |
| MAJOR-3 network test passes with the network enabled | **closed** | The strategy (`:1104-1109`) returns a valid forecast only if `create_connection` succeeds. The test asserts `INVALID`, `DOCKER_TIER_A` and the redacted error (P1 red). |
| MAJOR-4 raw OOS guard never exercised | **closed** | The strategy (`:820-825`) raises with `bars['canary_trace'][5]` if that column is visible. The test asserts `VALID` and canary absence through result, release, handoff, Candidate Report and the consumers (P5 red). |
| MAJOR-5 ReleaseFilter projection not tested against a canary | **closed** | `release_from_zone_b_verdict_fixture` (`:441-595`) seeds an append-only Zone B `VerdictRecord` whose `evidence_scope.zone_b_private_fields` carries the PASS-bit, success-ID and failure-summary canaries, before the default `filter_and_record_release` and `issue_freeze_handoff` run. The test asserts the canary is in the Zone B verdict rows and absent from release, handoff and consumers (P3 red). The widen refusal is still asserted. |
| MINOR-1 Docker isolation not asserted in O2 | **closed** | `result["isolation"] == "DOCKER_TIER_A"` (`test_o2_acceptance.py:78`, `:142`). |
| MINOR-2 Candidate Report not fed to Zone A consumers | **closed** | `build_zone_a_candidate_report` runs finalize → LIVE_PILOT_READY → report. The report text is indexed into FTS, compiled as a `REPORT` item and checked in the prompt in five tests. |
| MINOR-3 traceback canary from Zone A, wrong guard named | **closed** | The error is now built from Zone B data (`bars['close'][0]`, or `canary_trace` if visible). The test asserts `result["error"] == REDACTED_STRATEGY_ERROR` and is renamed `..._redacted_before_release` (P2 red, with leaked text `100.0`). |
| MINOR-4 network test does not check result | **closed** | `CANARY_TOKEN not in json.dumps(result)` and redacted error (`:1115-1116`; P2 red). |
| NIT-1 underscore helpers imported across modules | **closed** | The helpers are now public (`make_case`, `approve_case`, `run_zone_b_release`). |
| NIT-2 `tmp_path_factory` instead of spec `tmp_path` | **carried forward** | `git log -1 --format=%B` of `6129a0b` does not record the deviation. Still acceptable under coordinator decision 3. |

### Absence audit (coordinator decision: routing change)

I searched production code (`core research skills evaluation adapters silos registry collaboration policies knowledge scripts tools`, `*.py`) for `routing.?change|route.?change|leaderboard|ranking|peer.?import|PEER_IMPORT|prompt.?trace|transcript|select_route|model_routing|static_routing`.

- **Routing change: absent, the claim is true.** `ModelGateway.__init__` builds `self._routes` once from `config["static_routing"]` (`core/model_gateway.py:85-98`). `select_route` depends only on those routes, `exclude_family`, `attempt` and `BudgetManager.is_cli_available` (`:110-130`). Its callers are `research/cycle/autopsy.py:97,101`, `research/cycle/cli.py:396` and `silos/worldquant/w1_seeder.py:550`. Nothing under `evaluation/zone_b/` imports `ModelGateway` or `BudgetManager`. The only budget user under `evaluation/` is the Zone A `evaluation/cohort.py`. No code reads or writes a routing-change record.
- **Invariance test** (`test_o2_acceptance.py:37-112`): it snapshots `model_routing.yaml` bytes and `select_route` for every `static_routing` role around a full Docker O2 chain, with a Zone B routing-change canary event present. It asserts the bytes and routes are unchanged and the canary is absent from both. It is meaningful as a regression tripwire, because it would catch a future O2-chain write to the routing config or a budget change that flips CLI availability. Today it is close to tautological (NIT-4).
- **Ranking and peer import:** there is no production producer. `collaboration/` holds only `__init__.py`, and `PEER_IMPORT` appears only as an exposure `source_kind` (`evaluation/exposure.py:30`). The only production guard is the consumer side in `core/context_compiler.py:346,365,373`, and the tests exercise exactly those guards.
- **Prompt trace:** the only producer is `ModelGateway._record` (Zone A transcripts, plus the WQ Zone C check in `w1_seeder.py:477-481`). Zone B never calls the gateway. The test covers the real transcript writer.

### New findings

#### NIT-3 — `"ADVANCE" in prompt.text()` does not on its own prove the release item is rendered
- **Where:** `tests/security/test_canary_leakage.py:740`, `:847`, `:885`, `:934`, `:983`.
- **Note:** `research_focus` already contains the decision, so this check passes on the task input alone. The release item's presence is asserted through `pack.items` (`:701`), and the report line check proves that pack items are rendered. My scratch run confirmed that `released_projection` and `evidence_class` do appear. An explicit `'"released_projection"' in prompt.text()` would make the positive control self-contained.

#### NIT-4 — The Zone B "ranking", "prompt trace" and "routing change" ledger events are inert
- **Where:** `:894-909`, `:993-1008`, `test_o2_acceptance.py:37-52`.
- **Note:** no production code reads these event types, and the hop to Zone A is done by the test. That is the right shape given there is no producer (see the absence audit), and the consumer guards are what the tests exercise. If a producer is added later, these tests should route the canary through it.

### Production leak check

No probe and no run showed the canary reaching Zone A through unmodified production code. `crypto_research` / `GenomicWQB` cleanliness was checked by gate step 6 (`[ OK ]`).

### Attestation

blocker_count 0 and major_count 0, so the attestation is issued with `uv run python tools/review_attest.py --task T2_04 --implementer-family openai --reviewer-family anthropic` and checked with `--verify`.

---

# Attempt 1 (history, unchanged)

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
