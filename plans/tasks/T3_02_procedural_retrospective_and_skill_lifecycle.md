# Task Spec: T3_02 — OOS-Isolated Procedural Retrospective & Skill Proposal Lifecycle

## 1. Header Metadata
- **Task ID**: `T3_02`
- **Phase**: `P3`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T3_01, T3_03]`
- **Primary Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Fallback Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `09 §4.5 [H05]` 및 `11 §5.11, §9`에 따라 Market learning과 분리된 **Procedural Retrospective** (`IMPL_DEFECT >= 3회` 트리거 또는 캠페인 종료 시 실행, Stage 4/5·OOS·PASS/FAIL 역류 완전 차단)와 **Skill 제안 → 고정 픽스처 회귀 비교 → 인간 승인 → 차기 캠페인 pin → 롤백** 라이프사이클을 구현한다.
- **정본 근거**: `04 §2`, `09 §4.5`, `11 §5.11, §9, §13`, `H05`, `P18`, `R-21`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `research/diagnosis/__init__.py`
  - `research/diagnosis/retrospective.py`
  - `research/diagnosis/skill_lifecycle.py`
  - `tests/unit/test_procedural_retrospective.py`
- **Read-Only References**:
  - `research/cycle/process_stats.py`
  - `evaluation/synthetic/full_pipeline_replay.py`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`
  - `11_prompt_and_research_harness_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `research/diagnosis/retrospective.py`
```python
class RetrospectiveContaminationError(PermissionError): ...

class ProceduralRetrospectiveEngine:
    def __init__(self, prompt_compiler: PromptCompiler, context_compiler: ContextCompiler, gateway: ModelGateway, ledger: AppendOnlyLedger, *, impl_defect_trigger_count: int = 3) -> None: ...
    def collect_procedural_inputs(self, campaign_id: str) -> dict[str, Any]:
        """오직 IMPL_DEFECT 레슨, 스키마 오류, 도구 오용, latency/token 기록만 수집.
        Stage 4/5, OOS verdict, LIVE_PILOT_READY, PASS/FAIL 성능 지표가 1건이라도 섞이면
        RetrospectiveContaminationError 발생."""
    def should_trigger(self, campaign_id: str, *, campaign_ended: bool = False) -> bool: ...
    def generate_skill_proposal(self, campaign_id: str) -> dict[str, Any]: ...
```

### 4.2 `research/diagnosis/skill_lifecycle.py`
```python
class SkillApprovalError(PolicyViolationError): ...

class SkillLifecycleManager:
    def __init__(self, manifest_path: Path, ledger: AppendOnlyLedger) -> None: ...
    def evaluate_proposal_on_fixed_fixtures(self, proposal_id: str, fixture_runner: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
        """기존 skill vs 신규 diff를 동일 고정 픽스처(11 §10)에서 A/B 비교."""
    def approve_and_pin_for_next_campaign(self, proposal_id: str, *, human_approver: str, next_campaign_id: str) -> str:
        """인간 승인 필수, 현재 진행 중 캠페인에는 적용 금지(다음 캠페인부터 적용), 정책/비용/평가 파일 수정 금지."""
    def rollback_skill(self, skill_id: str, target_version: str, *, reason: str, human_approver: str) -> None: ...
```

---

## 5. Behavioral Invariants & Edge Cases
1. **OOS / Stage 4/5 물리 격리 (`P18`, `H05`, `11 §13`)**: `collect_procedural_inputs`와 `generate_skill_proposal` 입력에 `OOS`, `ZONE_B`, `LIVE_PILOT_READY`, `Stage 4`, `Sharpe` 랭킹 등이 포함되면 즉시 `RetrospectiveContaminationError`를 발생시킨다(조용한 무시 대신 테스트/감사 적발).
2. **정책·평가 기준 자기 수정 금지 (`04 §2`, `R-21`)**: `SkillProposal.affected_skill`은 오직 `skills/` 하위의 Skill Markdown만 허용하며 `policies/` 또는 `evaluation/` 코드 파일 대상 제안은 거부한다.
3. **진행 중 캠페인 변경 금지 (`09 §4.5`)**: 승인된 Skill은 `effective_from_campaign = next_campaign_id`로만 pin된다.
4. **이력 보존 & 롤백**: 승인 및 롤백 모두 append-only 원장에 `skill_version`, `rollback_version`, `fixture_scores`와 함께 기록한다.

---

## 6. Zero-Question Fallback Decisions
- `evaluate_proposal_on_fixed_fixtures`는 `schema_first_pass_rate`, `known_defect_recall`, `false_alert_rate`가 기준선 대비 악화(`regression`)되지 않았음을 확인해 `fixture_regression_passed: bool`을 반환한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_procedural_retrospective.py`
1. `test_retrospective_blocks_oos_winner_or_stage4_inputs`: OOS/Stage 4 데이터 혼입 시 `RetrospectiveContaminationError` 확인.
2. `test_triggers_on_3_impl_defects`: 동일 `IMPL_DEFECT` 3회 누적 시 자동 트리거 판정 `True`.
3. `test_skill_proposal_cannot_target_policy_or_judge_files`: `policies/release_policy.yaml` 등 대상 제안 거부 확인.
4. `test_approve_pins_for_next_campaign_and_rollback_logs_trace`: 인간 승인·차기 캠페인 pin·롤백 이력 원장 기록 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_procedural_retrospective.py -q
uv run python tools/dev_gate.py --task T3_02
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T3_02` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 4개 `owned_paths` 완성, `dev_gate.py --task T3_02` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `claude/Opus 5.5`) attestation 완료.

---

## 10. Attempt 3 Mini-Spec Amendment (Zero-Ambiguity Contract)

> **Precedence.** Where this section conflicts with §§3–8, §10 wins. The reviewer judges Attempt 3 against §10 first, then against the unchanged parts of §§4–7.
>
> **Attempt 3 assignment (`01 §5.1`, 3-family separation)**: designer `claude / claude-opus-5-5` (anthropic, this section); implementer `codex / gpt-6.2-sol` (openai, effort `high`); independent cross-family validator `antigravity / gemini-4-neon` (google, effort `high`); orchestrator `antigravity / gemini-4-neon`. The implementer must not write `reviews/T3_02*`.
>
> **Branch and compatibility.** Implement on `PJH-02/t3-02-retrospective` on top of `fd68199` (B1/M1/M2 repair). Before writing code, merge the `T3_02` amendment commit(s) from `PJH-02/t3-02-amendment` (`plans/tasks/T3_02_*.md`, `plans/TASK_DAG.yaml`) into that branch, so that `dev_gate.py --task T3_02` reads the amended `owned_paths`. `fd68199` is kept. It is not reverted. Every change below is a forward edit on top of it. `da32867` (`reviews/T3_02_review.md`, the provisional review) stays as history. The validator replaces it with a new review.
>
> **Closed, do not reopen**: the §4 class names and the exception bases (`RetrospectiveContaminationError(PermissionError)`, `SkillApprovalError(PolicyViolationError)`); the `impl_defect_trigger_count=3` default; the three 11 §10 metric names; the "no regression, zero tolerance" pass rule of §6; UD-01..UD-04 and AGENTS.md §4 (append-only, zero mock, no silent fallback, no swallowed exception, no relaxed tolerance). Nothing here calls BRAIN. The only LLM call stays the subscription CLI call through `ModelGateway`.
>
> **Scope rule.** This contract is derived from the written specs and from the ancestor interfaces only. The implementer and the validator write deterministic tests against this contract. They do not re-run, port or reproduce the external review's mutation batches or its scratch probes.

### 10.0 File map and ownership (single source for §10.1–§10.9)

| File | Status | Ancestor owner | Purpose in Attempt 3 |
| --- | --- | --- | --- |
| `research/diagnosis/__init__.py` | owned (unchanged, empty) | — | package marker |
| `research/diagnosis/retrospective.py` | owned (edit) | — | B1 screen, M1 counting, generation; Full-EVRL guard |
| `research/diagnosis/skill_lifecycle.py` | owned (edit) | — | B3, B5 row schema, M4 pin chain, M5 projection, entry points |
| `research/diagnosis/procedural_handoff.py` | owned (**new**) | — | M1 producer→lesson handoff (§10.1.3) |
| `research/diagnosis/skill_patch.py` | owned (**new**) | — | B2 diff parser/applier and trusted file I/O (§10.2) |
| `research/diagnosis/skill_authorization.py` | owned (**new**) | — | B4 Ed25519 human authorization (§10.4) |
| `registry/migrations/002_skill_proposals_append_only.sql` | owned (**new**) | `T0_03` area | B5 triggers (§10.5.1) |
| `registry/ledger.py` | owned (edit, narrow) | `T0_03` | B5 multi-migration runner only |
| `tests/unit/test_ledger.py` | owned (edit, narrow) | `T0_03` | B5 schema assertions only |
| `core/prompt_compiler.py` | owned (edit, narrow) | `T1B_03` | M3 Full-EVRL mode, M4 campaign pins |
| `policies/skill_manifest.yaml` | owned (edit, one key) | `T1B_03` | M3 `full_evrl_skills` activation |
| `tests/unit/test_prompt_compiler.py` | owned (edit, additive) | `T1B_03` | M3/M4 compiler tests |
| `tests/unit/test_procedural_retrospective.py` | owned (edit) | — | §10.9 groups R, G |
| `tests/unit/test_procedural_handoff.py` | owned (**new**) | — | §10.9 group H |
| `tests/unit/test_skill_lifecycle_trust.py` | owned (**new**) | — | §10.9 groups D, F, A, L, P, X |
| `tests/unit/test_procedural_retrospective_full_evrl.py` | owned (**new**) | — | §10.9 group E (shipped config) |

**Not modified (read-only):** `research/cycle/autopsy.py`, `research/cycle/controller.py`, `research/cycle/process_stats.py`, `evaluation/synthetic/full_pipeline_replay.py`, `evaluation/freeze_trust.py`, `policies/trust_anchors.yaml`, `skills/common/*.md` (no Skill markdown byte changes, so every manifest SHA-256 stays valid), `registry/migrations/001_init.sql`, `core/schemas.py`, `core/file_lock.py`, `tests/prompt_fixtures/test_harness_15_fixtures.py`. `T3_07` paths (`collaboration/storage/`, `policies/drive_storage.yaml`, `scripts/setup_rclone_zones.ps1`, `tests/unit/test_rclone_storage.py`) are out of scope.

**Import direction (no cycles):** `skill_patch` and `skill_authorization` import only `core.*`, `evaluation.freeze_trust` and the stdlib. `procedural_handoff` imports `core.*` and `registry.ledger`. `skill_lifecycle` imports those three. `retrospective` imports `skill_lifecycle`, `skill_patch` and `procedural_handoff`. `core/prompt_compiler.py` imports nothing from `research/`.

**Shared error-code convention.** Every new exception class below has the signature `__init__(self, *, code: str, detail: str = "")`. It calls `super().__init__(f"{code}: {detail}" if detail else code)` and sets `self.code = code`. This mirrors `evaluation/freeze_trust.TrustAnchorError`. Tests assert `excinfo.value.code == "<CODE>"`, never a message substring. Each module exports `GUARD_CODES: Final[frozenset[str]]`, which lists every code it can raise. A test asserts that each code in that set is raised by at least one test in §10.9.

---

### 10.1 B1 / M1 / M2: isolation, producer→lesson handoff, provenance, persisted rows

#### 10.1.1 Contamination screen (keeps `fd68199`, with three normative additions)

The `fd68199` recursive screen is normative. It consists of `_tokens`, `_BARRED`, `_PROCESS_ALLOWED`, `_OUTCOME_WORD`, `_scan(value, where, *, stage_context)` and `_campaign`. The `_BARRED` token list in `retrospective.py` at `fd68199` is frozen as the minimum set; entries may be added, never removed. The screen runs on the **complete raw record before any projection**: every lesson column, the cited run row and its parsed `payload_json`, and every event `payload_json`. It runs again on the projected item, on `campaign_id` and on every model artifact (all six fields, recursively), for both a fresh proposal and a cached one. A hit raises `RetrospectiveContaminationError`. It is never redacted or skipped.

Three additions to `_scan`:

1. **Zone context.** When a mapping key's tokens contain `zone`, every leaf value below it must equal `"ZONE_A"` (string, exact). Any other value raises, including `"B"`, `"zone b"`, `["ZONE_A", "ZONE_B"]`, `null` and `2`. The message is `"<path>: zone {value!r} is barred"`.
2. **Window/split context.** When a key's tokens intersect `{"window", "windows", "split", "segment", "period", "sample", "phase"}`, every string leaf below it is barred if its tokens intersect `{"oos", "holdout", "heldout", "test", "prospective", "forward", "live", "sealed", "validation"}`. Numeric leaves are allowed, for example `{"start_ms": 0, "end_ms_exclusive": 86400000}` from `full_pipeline_replay._window`.
3. **Stage context** (unchanged rule, now normative): below a key whose tokens contain `stage` or `stages`, an `int` or `float` leaf in `{4, 5}` is barred, and so is any string leaf with a `4` or `5` token. This applies at any depth and inside lists. `bool` leaves are not stages.

**Positive controls (must NOT raise; group R tests them one per case).** `"schema_first_pass_rate"`, `"first pass rate"`, `"bypass"`, `"password"`, `"compass"`, `"tool call failed"` (lower case), `{"stage": 2}`, `{"stage": [0, 1, 3]}`, `{"zone": "ZONE_A"}`, `{"window": {"start_ms": 0, "end_ms_exclusive": 1}}`, `{"retries": 4}` (a 4 outside stage context), `"evaluation_harness"` (`evaluation` alone is not barred), `"run_c1_card7_0"`.

**Negative controls (each must raise, one isolated test per row, neutral IDs such as `r1`, `r2`, `r3`, never `stage4`/`oos` in IDs).** Each of the following is tested in four positions: event payload (`SCHEMA_VALIDATION_ERROR`), event payload (`TOOL_MISUSE`), lesson `payload_json`, and source-run `payload_json`:

- `{"meta": [{"evaluation_result": "PASS"}]}`; `{"failure_outcome": "FAIL"}`; `{"sample": "HISTORICAL_PASS"}`
- `{"events": [{"window": "PROSPECTIVE"}]}`; `{"stage": [4, 5]}`; `{"scope": {"stage": "5"}}`; `{"zone": "B"}`
- `{"scope": {"window": "OOS"}}`; `"sharpe"`; `"leaderboard"`; `"LIVE_PILOT_READY"`; `"derived_result"`; `"pass_rate"` (not preceded by `first`)

The `MODEL_CLI_INVOCATION` case: a payload of `{"wall_time_sec": 2, "stage": 4, "scope": {"window": "OOS"}}` must raise **before** `_usage` projection. Each negative test asserts four things: the exact exception type, **zero** `gateway.execute_job` calls, **zero** budget reservations left open, and **zero** new `skill_proposals` rows.

**Ledger read restriction (normative).** `collect_procedural_inputs` reads only the following:

- `lessons` filtered by `learning_kind="PROCEDURAL"`
- `runs` filtered by each cited `run_id`
- `events` filtered by `(event_type, campaign_id)` for the three procedural event types

It never reads `verdicts`, `scope_verdicts`, `cohorts`, `exposures`, `trials` or `map_cells*`. Group R enforces this with a spy ledger that records the `table` and `filters` arguments of every `query_events` call.

#### 10.1.2 M1: provenance and occurrence counting (amends `fd68199`)

A lesson is **eligible** for campaign `C` when all of the following hold:

- `learning_kind == "PROCEDURAL"`, `lesson_type == "IMPL_DEFECT"`, `status == "ACTIVE"`, and the lesson is not superseded;
- `failure_tags_json` is a JSON list that contains the exact string `"IMPL_DEFECT"` and contains neither `"DATA_GAP"` nor `"BLOCKED_DATA"` (this mirrors `autopsy._lesson_type`);
- `source_runs_json` is a non-empty list of unique non-blank strings;
- every cited `run_id` resolves to at least one `runs` row, and every resolved row has `campaign_id == C` and `stage` in `{0, 1, 2, 3}`.

A lesson that cites at least one run of `C` but fails any provenance rule raises `InvalidProvenanceError`. The provenance rules are: unresolved id, mixed campaign, duplicate id in the list, or `stage` not an int in 0..3. A lesson cites a Stage 4/5 run raises `RetrospectiveContaminationError`, which takes precedence. A lesson that cites no run of `C` is ignored for `C`.

**Occurrence key (changed from `fd68199`).** An occurrence is a distinct defective run, not a distinct lesson payload.

- `should_trigger(C)` returns `True` iff `campaign_ended` is true, or `len(union of source_runs over eligible lessons of C) >= impl_defect_trigger_count`.
- `collect_procedural_inputs` deduplicates lessons by `canonical_json_hash(sorted(set(source_runs)))`. The first lesson in `seq_id` order wins.
- Consequences: three identical rows that cite one run count as 1. Two lessons that cite the same run with different payloads count as 1. A lesson that cites runs `r1` and `r2` counts as 2.

#### 10.1.3 M1: producer→lesson handoff (new module `research/diagnosis/procedural_handoff.py`)

**Decision.** `autopsy.py`, `controller.py` and `full_pipeline_replay.py` are **not modified**. The controller path already persists PROCEDURAL `IMPL_DEFECT` lessons through `AutopsyAndLessonExtractor.run_autopsy`. The replay path (`_invalid` and `_record_assessment`) persists `runs` and `verdicts` but no lessons. A dedicated deterministic helper closes that gap from **ledger rows only**. It calls no LLM, so no lesson content is invented. It produces the same `lesson_id` as autopsy would, so the controller path and the helper path cannot both persist a lesson for one verdict.

```python
HANDOFF_GUARD_CODES: Final[frozenset[str]]  # {"H_CAMPAIGN", "H_PROVENANCE", "H_VERDICT_SHAPE", "H_LESSON_CONFLICT"}

class ProceduralHandoffError(QuantOSException):
    def __init__(self, *, code: str, detail: str = "") -> None: ...

def derive_impl_defect_lessons(ledger: AppendOnlyLedger, campaign_id: str) -> tuple[str, ...]:
    """Persist a PROCEDURAL IMPL_DEFECT lesson for every eligible INVALID/BLOCKED verdict of
    the campaign that has none yet; return the lesson_ids written by this call, in order."""
```

The algorithm is exact:

1. `ledger.zone is ZoneId.ZONE_A`; otherwise raise `ZoneAccessDeniedError`. `campaign_id` passes `retrospective._campaign`-equivalent rules. That logic is copied into `procedural_handoff._campaign` so `procedural_handoff` does not import `retrospective`. Failure raises `H_CAMPAIGN`.
2. Read `verdicts` with four equality queries, `{"campaign_id": C, "stage": s}` for `s` in `(0, 1, 2, 3)`. Stage 4/5 verdict rows are never read. Read once per run id: `runs` `{"run_id": run_id}`; `lessons` `{"lesson_id": lesson_id}`. Also read once `lessons` `{"learning_kind": "PROCEDURAL"}`, used for the "already cited" check.
3. A verdict is eligible iff all of the following hold:
   - `execution_status in {"INVALID", "BLOCKED"}`;
   - its tag list contains `"IMPL_DEFECT"` and neither `"DATA_GAP"` nor `"BLOCKED_DATA"`;
   - `run_id`, `card_id` and `card_version` are non-null;
   - no other read verdict has `supersedes_verdict_id == verdict_id`.

   The tag list comes from `failure_tags_json`, parsed as a list of strings; a different shape raises `H_VERDICT_SHAPE`.
4. For an eligible verdict, the `runs` rows for its `run_id` must be non-empty, and each must have `campaign_id == C`, `stage == verdict.stage` and `card_id == verdict.card_id`. Otherwise raise `H_PROVENANCE`.
5. `lesson_id = "lesson_" + canonical_json_hash({"campaign_id": C, "version": f"{card_id}:v{card_version}", "verdict": verdict_id})`. This is byte-identical to `autopsy.run_autopsy`. Skip the verdict if a lesson with that `lesson_id` exists, or if any ACTIVE PROCEDURAL lesson already cites `run_id`.
6. Otherwise build `LessonRecord` (pydantic-validated) with these fields:
   - `learning_kind="PROCEDURAL"`, `type=IMPL_DEFECT`, `source_runs=[run_id]`;
   - `hypothesis_version=f"{card_id}:v{card_version}"`;
   - `scope={"zone": "ZONE_A", "stage": s, "card_id": card_id, "card_version": card_version, "campaign_id": C}`;
   - `failed_prediction="none"`, `failure_tags=<verdict tags as stored>`;
   - `supported_competing_explanation=None`, `next_test=None`;
   - `claim_type="dev_observation"`, `status="ACTIVE"`.

   **Never copied**: `decision`, `evidence_status`, `evidence_class`, `cohort_id`, `refutation_ci_upper`, `uncertainty_json` / `failure` reason text, or any other verdict column.
7. Insert with `ledger.insert_record("lessons", {...same columns as controller.py lines 1316–1331...}, idempotency_key=lesson_id)`. If the insert raises `AppendOnlyViolationError`, wrap it as `H_LESSON_CONFLICT` (`raise ... from exc`).
8. The helper is idempotent. A second call on unchanged ledger state writes nothing and returns `()`.

**Caller hook.** `ProceduralRetrospectiveEngine.sync_procedural_lessons(self, campaign_id: str) -> tuple[str, ...]` delegates to `derive_impl_defect_lessons(self._ledger, campaign_id)`. `collect_procedural_inputs`, `should_trigger` and `generate_skill_proposal` stay **read-only** and never call it implicitly. The campaign runner calls `sync_procedural_lessons(C)` and then `should_trigger(C)`. Verdicts are never placed in a context item or a prompt. Only the derived lesson, after the §10.1.1 screen, reaches the prompt.

#### 10.1.4 M2: persisted-row validation (extends `fd68199` `validate_proposal_rows`)

`validate_proposal_rows(proposal_id: str, rows: list[dict[str, Any]]) -> dict[str, Any]` is the single validator. It is used by generation (cache hit), by every lifecycle entry point and by pin resolution (§10.7). In addition to the `fd68199` checks:

- **Row columns.** Every row satisfies all of these: `proposal_id` equals the argument; `skill_name == affected_skill`; `skill_version == candidate_version`; `proposer` is the PROPOSED row's `proposer` on every row; `status` equals the payload `status`.
- **Per-status payload schemas are closed (exact key sets).**
  - PROPOSED: `PROPOSAL_FIELDS = {"proposal_id", "campaign_id", "affected_skill", "evidence_refs", "minimal_diff", "test_fixtures", "regression_risks", "rollback_version", "proposed_version", "baseline_sha256", "candidate_sha256", "inputs_sha256", "policy_version", "status", "proposer"}`. `rollback_version` is the baseline version and `proposed_version` is the candidate version; the names are kept from `fd68199`.
  - EVALUATED: `PROPOSAL_FIELDS | {"evaluation"}`, with `evaluation` exactly as in §10.3.
  - APPROVED and ROLLED_BACK: `PROPOSAL_FIELDS | {"transition"}`, with `transition` exactly as in §10.5.2.
  - Every row repeats all PROPOSED fields unchanged. The `fd68199` bug, where `ROLLED_BACK` overwrote `rollback_version`, is removed because transition data lives only under `transition`.
- **Transition table (exact).** `None→PROPOSED`, `PROPOSED→EVALUATED`, `EVALUATED→EVALUATED` (re-evaluation), `EVALUATED→APPROVED`, `APPROVED→ROLLED_BACK`. Nothing follows `ROLLED_BACK`. At most one APPROVED row and at most one ROLLED_BACK row are allowed per proposal. Any other sequence raises `InvalidSkillProposalError`.
- **Content identity.** `candidate_version == f"{manifest_version}+{proposal_id}"`, where `manifest_version` is the shipped manifest version of the skill (`PromptCompiler.manifest_entry(skill_id).version`, §10.6). `baseline_sha256` and `candidate_sha256` match `^[0-9a-f]{64}$` and differ.
- **Cached proposal (generation).** The cache is accepted only if the stored PROPOSED payload equals, key for key, the proposal that would be built now from the current inputs: same `inputs_sha256`, same baseline (`rollback_version`, `baseline_sha256`) for the campaign's effective pin, and `minimal_diff` re-parsed and re-applied (§10.2) to give the same `candidate_sha256`. Otherwise the cache raises `InvalidSkillProposalError`. The engine never returns a cached proposal that a fresh check would reject.

---

### 10.2 B2: single-target unified diff and trusted filesystem access (`research/diagnosis/skill_patch.py`)

```python
PATCH_GUARD_CODES: Final[frozenset[str]]  # every P_* and FS_* code below

class SkillPatchError(InvalidSkillProposalError):
    def __init__(self, *, code: str, detail: str = "") -> None: ...
class TrustedPathError(SkillApprovalError):
    def __init__(self, *, code: str, detail: str = "") -> None: ...

@dataclass(frozen=True)
class Hunk:
    old_start: int; old_count: int; new_start: int; new_count: int
    lines: tuple[str, ...]           # each line starts with " ", "-" or "+", without the "\n"

@dataclass(frozen=True)
class SkillPatch:
    target: str                      # == affected_skill, e.g. "skills/common/eda_plan.md"
    hunks: tuple[Hunk, ...]
    diff_sha256: str                 # sha256 of the LF-normalized diff text

def parse_single_target_diff(diff: str, affected_skill: str) -> SkillPatch: ...
def apply_skill_patch(baseline_text: str, patch: SkillPatch) -> str: ...   # returns LF text
def read_trusted_text(root: Path, relative: str, *, suffix: str) -> tuple[Path, str]: ...
def check_trusted_path(root: Path, path: Path, *, suffix: str, must_exist: bool) -> Path: ...
def is_link_like(st: os.stat_result) -> bool: ...
```

#### 10.2.1 Parsing rules (`parse_single_target_diff`)

1. `affected_skill` passes `validate_skill_target`, which is kept from `fd68199`. The text is converted CRLF→LF first. It must then contain no `"\r"`, no NUL and no C0 control other than `\t` and `\n`; otherwise raise `P_DIFF_ENCODING`. Empty text, or text that is only whitespace, raises `P_DIFF_EMPTY`.
2. **Preamble** (optional, in this order only): `diff --git a/<S> b/<S>`, then optionally `index <7–64 hex>..<7–64 hex>` **without** a trailing mode. `<S>` must equal `affected_skill` byte for byte. Each of the following raises `P_DIFF_META`:
   - a line starting with `old mode `, `new mode `, `deleted file mode `, `new file mode `, `similarity index `, `dissimilarity index `, `rename from `, `rename to `, `copy from ` or `copy to `;
   - a line equal to `GIT binary patch`;
   - a line starting with `Binary files `;
   - an `index` line with a mode.
3. **Headers.** These must be exactly one `--- a/<S>` line immediately followed by exactly one `+++ b/<S>` line, with `<S> == affected_skill`. A trailing tab followed by a timestamp is allowed. Any other path raises `P_DIFF_TARGET`; this includes `/dev/null`, a path without the `a/` or `b/` prefix, a different file and a case variant. A missing or out-of-order header raises `P_DIFF_HEADER`.
4. **Hunks.** At least one hunk is required. Each header matches `^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?$` (an omitted count is 1). Body lines are consumed **by count**: a hunk ends exactly when the `" "`/`"-"` lines total `old_count` and the `" "`/`"+"` lines total `new_count`. Inside a hunk, a line that starts with `--- ` is content. `\ No newline at end of file` is allowed only directly after a body line. Hunks must be strictly increasing and must not overlap in old-file coordinates. Count mismatch, a bad header, overlap or a stray line raises `P_DIFF_HUNK`.
5. **Single file.** After the last hunk, the only thing allowed is end of text, optionally after blank lines. Any further line raises `P_DIFF_MULTI_FILE`. This covers a second `diff --git`, `---`/`+++` pair or `@@`.
6. **Policy-lever edits embedded in skill text.** Every changed line (`+` or `-`; context lines are exempt) is checked:
   - after `retrospective._tokens` normalization (shared helper moved to `skill_patch._tokens` and imported back by `retrospective`), its tokens must not intersect `POLICY_LEVER_TOKENS`;
   - its lower-cased text must not contain any of `POLICY_PATH_MARKERS`.

   Either hit raises `P_DIFF_POLICY_EDIT`. Removing a guard line counts as an edit.
   - `POLICY_LEVER_TOKENS = {"fee", "fees", "slippage", "commission", "cost", "costs", "threshold", "thresholds", "drawdown", "leverage", "risk", "budget", "quota", "judge", "judges", "attest", "attestation", "release", "promotion", "promote", "holdout", "policy", "policies", "evaluation", "evaluator", "significance", "pvalue", "p_value", "deflated", "multiple_testing", "bonferroni", "fdr", "sharpe"}`
   - `POLICY_PATH_MARKERS = ("policies/", "evaluation/", "skills/roles/", "global_policy_digest", "skill_manifest", "trust_anchors", "model_adapters/", "registry/")`
7. The B1 contamination screen (`_scan`) also runs over the whole diff text inside the retrospective. A diff that names the policy file `affected_skill` is already rejected by rule 1.

#### 10.2.2 Applying (`apply_skill_patch`)

The apply is exact. There is no fuzz, no offset search and no whitespace leniency. Context and `-` lines must equal the baseline lines at the stated positions; otherwise raise `P_DIFF_APPLY`. If the result equals the baseline, raise `P_DIFF_NOOP`. The placeholder set `PromptCompiler._placeholders` must be identical between baseline and candidate; otherwise raise `P_DIFF_PLACEHOLDER`. Changing placeholders would break the manifest `required_inputs` contract. The result is LF text. `candidate_sha256 = normalized_sha256(result)`, using `core.prompt_compiler.normalized_sha256`.

#### 10.2.3 Trusted filesystem rules (`check_trusted_path`, `read_trusted_text`)

These run **before any read or write**. They apply to the genesis Skill Markdown under `skills_root`, the pin manifest (`manifest_path`), every parent directory of both, and the lock file `<manifest>.lock`.

- `is_link_like(st)` returns true when either of these holds:
  - `stat.S_ISLNK(st.st_mode)`;
  - on win32, `getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT` is non-zero. This covers junctions, mount points and every other reparse point.
- Each component from the anchor's first child down to the leaf is `os.lstat`-ed. A link-like component raises `FS_LINK`. Additionally, `Path.is_junction()` (Python 3.12) on any component raises `FS_LINK`.
- Alias escapes raise `FS_ALIAS`. These are:
  - any component containing `~` (8.3 short names), `:` (ADS) or a trailing `.` or space;
  - a Windows reserved device stem (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, case-insensitive);
  - `os.path.normcase(str(path.resolve(strict=must_exist)))` differing from `os.path.normcase(str(lexical_absolute_path))`;
  - an existing leaf whose on-disk name, found by `os.scandir(parent)`, differs in case from the requested name.
- Suffixes must be exact and lower-case, otherwise `FS_SUFFIX`: the skill is `.md`; the pin manifest is `.jsonl`; the lock is `.jsonl.lock`. The manifest path must not contain a `policies`, `evaluation`, `skills` or `registry` component (case-insensitive), otherwise `FS_PROTECTED`.
- `read_trusted_text` does the following in order:
  1. lstat the leaf;
  2. open it;
  3. compare `os.fstat(fd)` `(st_dev, st_ino, st_size)` with the lstat result, raising `FS_TOCTOU` on a difference;
  4. read UTF-8 strictly, raising `FS_ENCODING` on a decode error;
  5. return LF-normalized text.
- **Use-time pin verification.** The genesis baseline content is `read_trusted_text(skills_root, entry.file, suffix=".md")`. Its `normalized_sha256` must equal the shipped manifest `sha256`, otherwise `FS_HASH`. A pinned (non-genesis) baseline comes from the ledger (§10.5–§10.7). It is never read from a lexical path.
- **Tests (group F).** `is_link_like` is unit-tested with synthetic `os.stat_result` tuples, covering both the `S_IFLNK` and the reparse-attribute branch on every platform. On win32, a real directory junction (`cmd /c mklink /J`, no admin needed) is tested in three places: as the manifest parent, as `skills/common`, and as a manifest ancestor. Each asserts `FS_LINK`, and also asserts the protected target file's bytes are unchanged. On POSIX, a real `os.symlink` is tested for the skill file, the manifest and the lock. These real-link tests use `pytest.mark.skipif(sys.platform ...)` for platform selection only. A symlink that cannot be created because of privilege (WinError 1314) is never turned into a pass; on win32 the junction tests are the required real-link coverage.

Both entry points apply these rules. `generate_skill_proposal` parses and applies the diff before inserting PROPOSED. `evaluate_proposal_on_fixed_fixtures` re-parses and re-applies against the **current** baseline. Approval does it again (§10.5.3).

---

### 10.3 B3: content- and fixture-bound A/B evaluation

```python
FixtureCategory = Literal["SCHEMA", "KNOWN_DEFECT", "CLEAN"]

@dataclass(frozen=True)
class FixtureCase:
    fixture_id: str                  # IDENTIFIER regex from evaluation.freeze_trust
    category: FixtureCategory
    content_sha256: str              # ^[0-9a-f]{64}$, the digest of the fixture input bytes

@dataclass(frozen=True)
class FixtureManifest:
    fixture_set_id: str              # IDENTIFIER
    version: str                     # non-blank single line
    cases: tuple[FixtureCase, ...]   # >= 1 KNOWN_DEFECT and >= 1 CLEAN, unique fixture_id
    @property
    def digest(self) -> str: ...     # canonical_json_hash of the full plain structure, cases sorted by fixture_id
    def plain(self) -> dict[str, Any]: ...
    @classmethod
    def from_plain(cls, data: Mapping[str, Any]) -> FixtureManifest: ...   # exact keys, raises F_MANIFEST

@dataclass(frozen=True)
class SkillFixtureRun:
    arm: Literal["BASELINE", "CANDIDATE"]
    affected_skill: str
    version: str
    sha256: str
    markdown: str                    # the LF text actually under test
    fixture_manifest: FixtureManifest

FixtureResult = Mapping[str, Mapping[str, bool]]   # fixture_id -> {"schema_first_pass": bool, "flagged_defect": bool}

class FixtureEvidenceError(InvalidSkillProposalError):
    def __init__(self, *, code: str, detail: str = "") -> None: ...

def evaluate_proposal_on_fixed_fixtures(
    self,
    proposal_id: str,
    fixture_runner: Callable[[SkillFixtureRun], FixtureResult],
    *,
    fixture_manifest: FixtureManifest,
) -> dict[str, Any]: ...
```

**Signature migration (explicit, breaking by design).** `fixture_runner` stays the second positional parameter. It now receives a `SkillFixtureRun` instead of a version string, and returns **per-fixture booleans** instead of aggregate scores. Metrics are computed by the manager and are never accepted from the runner. `fixture_manifest` is a new **required** keyword-only argument with no default. The `fd68199` tests that pass `Callable[[str], dict]` runners are rewritten in the same commit.

**Algorithm (in this order; every failure leaves the ledger unchanged):**

1. Run `validate_proposal_rows`. The proposal must not be APPROVED or ROLLED_BACK, otherwise `S_ALREADY_FINAL`.
2. Resolve the **current chain head** of `affected_skill` (§10.7), giving `(head_version, head_sha256, head_text)`. The PROPOSED `(rollback_version, baseline_sha256)` must equal `(head_version, head_sha256)`, otherwise `S_STALE_PREDECESSOR`. The baseline text is `head_text`.
3. `candidate_text = apply_skill_patch(head_text, parse_single_target_diff(minimal_diff, affected_skill))`. `normalized_sha256(candidate_text)` must equal the PROPOSED `candidate_sha256`, otherwise `F_CANDIDATE_MISMATCH`. The candidate version differs from the baseline version and the candidate SHA differs from the baseline SHA, otherwise `F_IDENTICAL`.
4. **Fixture lock.** The first EVALUATED row ever written for `affected_skill`, across all proposals and found by ledger scan, fixes `(fixture_set_id, digest)` for that skill. A later evaluation of that skill with a different digest raises `F_FIXTURE_SUBSTITUTED`, whether the `fixture_set_id` is the same or different. With no prior EVALUATED row, the supplied manifest becomes the lock. The lock is recorded in that first EVALUATED row.
5. Call `fixture_runner` **exactly twice**, `BASELINE` first and then `CANDIDATE`, passing the **same** `fixture_manifest` object. Each result must satisfy all of these, otherwise `F_COVERAGE`:
   - it is a `Mapping` whose key set equals `{c.fixture_id for c in cases}`;
   - each value has exactly the keys `{"schema_first_pass", "flagged_defect"}`;
   - each of those values is a real `bool` (not an `int`).

   A runner exception propagates unchanged. Nothing is written.
6. Compute the metrics with `N = len(cases)`, `K = #KNOWN_DEFECT` and `G = #CLEAN`:
   - `schema_first_pass_rate = Σ schema_first_pass / N`
   - `known_defect_recall = Σ flagged_defect over KNOWN_DEFECT / K`
   - `false_alert_rate = Σ flagged_defect over CLEAN / G`

   Apply `_scores` (kept from `fd68199`) and `_regressions` (zero tolerance, kept). `fixture_regression_passed = not regressions`.
7. Insert the EVALUATED row with the key `f"{proposal_id}:EVALUATED:{n}"`, where `n` is the count of existing rows. Its `evaluation` payload has exactly these keys:

```text
evaluation = {
  "baseline":  {"version", "sha256"},
  "candidate": {"version", "sha256", "markdown"},      # full candidate text, used by §10.7 pins
  "fixture_manifest": FixtureManifest.plain(),
  "fixture_manifest_digest": str,
  "fixture_results": {"baseline": {fid: {...}}, "candidate": {fid: {...}}},
  "fixture_scores":  {"baseline": {3 metrics}, "candidate": {3 metrics}},
  "regressions": [metric, ...],                         # FIXTURE_METRICS order
  "fixture_regression_passed": bool,
  "head_seq_id": int | None,                            # skill_proposals seq_id of the chain head, None = genesis
  "evidence_digest": str                                # canonical_json_hash of this object without evidence_digest
}
```

**Verification on every read (`validate_proposal_rows` → `_check_evaluation`).** The checks are:

- every key set is exact;
- `fixture_manifest_digest == FixtureManifest.from_plain(...).digest`;
- the results cover the manifest exactly;
- the scores recompute from the results;
- the regressions and the flag recompute from the scores;
- `normalized_sha256(candidate.markdown) == candidate.sha256 == PROPOSED candidate_sha256`;
- `baseline.sha256 == PROPOSED baseline_sha256`;
- `evidence_digest` recomputes.

Any mismatch raises `FixtureEvidenceError(code="F_EVIDENCE_MISMATCH")`. Because of this check, a regression row with a forged flag fails independently of its scores, and the reverse also holds.

**Return value.** The keys are `{"proposal_id", "fixture_regression_passed", "regressions", "baseline": {"version", "sha256", "scores"}, "candidate": {"version", "sha256", "scores"}, "fixture_manifest_digest", "evidence_digest"}`.

**Approval consumes only the latest EVALUATED row.** If that row has `fixture_regression_passed is not True`, raise `S_FIXTURE_REGRESSION`. If its `head_seq_id` and baseline no longer equal the current chain head, raise `S_STALE_PREDECESSOR`.

**Real differing behavior (group D).** The test runner is a deterministic pure function of `run.markdown` and a local fixture dict. For each case it checks whether the markdown contains an instruction line, for example `"- Validate the JSON schema before emitting output."`, and derives the booleans from that. The candidate diff adds that line. The baseline and the candidate then genuinely score differently on the **same** cases. A second runner deliberately drops one fixture for the candidate and must raise `F_COVERAGE`.

---

### 10.4 B4: verifiable local human authorization (`research/diagnosis/skill_authorization.py`)

This reuses the T2_03 primitives from `evaluation/freeze_trust.py` read-only: `load_trust_anchors`, `TrustAnchors`, `TrustAnchorError`, `valid_signature`, `canonical_bytes`, `APPROVER_ID`, `SHA256`, `IDENTIFIER`, `immutable`, `plain`, `object_keys`, `matches`, `utc_time`, `stamp`, `system_clock`, `Clock`. The anchor file schema is **unchanged**: `policies/trust_anchors.yaml` with `human_approvers: [{approver_id, display_name, public_key_b64}]`. Reserved names are still rejected at load (`T_ANCHOR_RESERVED_NAME`, `RESERVED_ACTOR_TOKENS`), and that `TrustAnchorError` propagates unchanged. The shipped file has `human_approvers: []`, so production approval is impossible until a human registers a key. That is the intended fail-closed default. Tests write a temporary anchors file with keys generated by `Ed25519PrivateKey.generate()`.

`_AUTOMATED_ACTOR_TOKENS`, `_require_human` and the `human_approver: str` parameters are **deleted**.

```python
SKILL_AUTH_SCHEMA: Final = "t3_02.skill_authorization/1"
AUTHORIZATION_MAX_AGE: Final = timedelta(hours=24)
APPROVE_FIELDS: Final = frozenset({"schema", "action", "approver_id", "signed_at_utc", "nonce",
    "proposal_id", "affected_skill", "baseline_version", "baseline_sha256", "candidate_version",
    "candidate_sha256", "fixture_manifest_digest", "fixture_evidence_digest", "next_campaign_id"})
ROLLBACK_FIELDS: Final = frozenset({"schema", "action", "approver_id", "signed_at_utc", "nonce",
    "affected_skill", "rolled_back_proposal_id", "from_version", "from_sha256", "target_version",
    "target_sha256", "fixture_evidence_digest", "effective_from_campaign", "reason"})
AUTH_GUARD_CODES: Final = frozenset({"S_AUTH_SCHEMA", "S_AUTH_APPROVER", "S_AUTH_SIGNATURE",
    "S_AUTH_BINDING", "S_AUTH_REPLAY", "S_AUTH_CHRONO"})

class SkillAuthorizationError(SkillApprovalError):
    def __init__(self, *, code: str, detail: str = "") -> None: ...

@dataclass(frozen=True)
class HumanSkillAuthorization:
    payload: Mapping[str, Any]       # immutable() in __post_init__
    approver_id: str
    signature_b64: str
    def envelope(self) -> dict[str, Any]: ...      # {"payload", "approver_id", "signature_b64"}
    @property
    def digest(self) -> str: ...                    # canonical_json_hash(envelope())

def sign_skill_authorization(payload: Mapping[str, Any], private_key: Ed25519PrivateKey,
                             approver_id: str) -> HumanSkillAuthorization: ...
def verify_skill_authorization(auth: object, *, anchors: TrustAnchors, expected: Mapping[str, Any],
                               used_nonces: frozenset[str], now: datetime) -> str: ...
    """Return the verified approver_id. `expected` is every field except signed_at_utc/nonce,
    computed by the manager from ledger state (never from the caller)."""
```

**Verification order (exact; the first failure wins):**

1. `S_AUTH_SCHEMA`: `auth` is a `HumanSkillAuthorization`, or an envelope dict converted to one.
   - `payload["action"] in {"APPROVE_PIN", "ROLLBACK"}`.
   - The key set equals `APPROVE_FIELDS` or `ROLLBACK_FIELDS` for that action, and `schema == SKILL_AUTH_SCHEMA`.
   - `nonce` matches `^[0-9a-f]{32}$`, every `*_sha256`/`*_digest` field matches `SHA256`, and every other field is a non-blank `str`.
   - `payload["approver_id"] == auth.approver_id`.
2. `S_AUTH_APPROVER`: `approver_id` matches `APPROVER_ID` (`human:[a-z0-9][a-z0-9._-]{1,62}`) and is a key of `anchors.human_approvers`. An unknown or arbitrary string is rejected; so is an automated identity, which is never registrable because of the anchor reserved-name rule.
3. `S_AUTH_SIGNATURE`: `valid_signature(anchors.human_approvers[approver_id], payload, signature_b64)`.
4. `S_AUTH_BINDING`: `{k: payload[k] for k in payload if k not in {"signed_at_utc", "nonce", "approver_id"}} == expected`. The comparison uses `canonical_json_hash`. This catches a wrong proposal, skill, baseline or candidate digest, fixture digest, campaign, rollback target or reason.
5. `S_AUTH_CHRONO`: `utc_time(signed_at_utc)` is not after `now`, and `now - signed_at <= AUTHORIZATION_MAX_AGE`. For approval it must also be at or after the latest EVALUATED row's `created_at_utc`; for rollback, at or after the rolled-back APPROVED row's `created_at_utc`.
6. `S_AUTH_REPLAY`: `nonce not in used_nonces`. `used_nonces` is the set of `transition.authorization.payload.nonce` over **all** APPROVED and ROLLED_BACK rows in the ledger, across all skills. The manager reads it under the manifest lock (§10.8). **Exception (recovery, not replay):** if the only row carrying the nonce is the exact transition row being retried, with the same idempotency key and the same `authorization.digest`, verification returns its `approver_id` and the manager resumes projection (§10.8).

**Recorded actor.** `transition.approver_id`, the event `actor` and the manifest `approver_id` all equal the verified `approver_id`, for example `"human:jhpark"`. No caller-supplied string is ever recorded.

**Entry-point signatures (migration from §4.2).**

```python
def approve_and_pin_for_next_campaign(self, proposal_id: str, *,
        authorization: HumanSkillAuthorization, next_campaign_id: str) -> str: ...
def rollback_skill(self, skill_id: str, target_version: str, *, reason: str,
        authorization: HumanSkillAuthorization, effective_from_campaign: str) -> None: ...
```

`human_approver: str` is removed from both. `rollback_skill` gains the required keyword `effective_from_campaign`, because rollbacks, like pins, never change an already-started campaign (§10.7).

---

### 10.5 B5: append-only `skill_proposals` and ledger-authoritative history

#### 10.5.1 Migration `registry/migrations/002_skill_proposals_append_only.sql`

The file has exactly one `BEGIN IMMEDIATE;` and one `COMMIT;`. It contains no `PRAGMA journal_mode` statement; that pragma stays only in 001. Every object uses `IF NOT EXISTS`:

```sql
BEGIN IMMEDIATE;
CREATE TRIGGER IF NOT EXISTS trg_skill_proposals_no_update BEFORE UPDATE ON skill_proposals
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_skill_proposals_no_delete BEFORE DELETE ON skill_proposals
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_skill_proposals_no_replace BEFORE INSERT ON skill_proposals
WHEN EXISTS (SELECT 1 FROM skill_proposals WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
INSERT INTO schema_migrations (version, name, applied_at_utc)
SELECT 2, '002_skill_proposals_append_only', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version = 2);
COMMIT;
```

No `CHECK` constraint is added to `skill_proposals.status`. `tests/prompt_fixtures/test_harness_15_fixtures.py` legitimately inserts `REJECTED_UNAPPROVED` and must stay green unchanged.

#### 10.5.2 `registry/ledger.py` runner (narrow edit)

- `MIGRATIONS: Final[tuple[tuple[int, str, Path], ...]] = ((1, "001_init", <dir>/001_init.sql), (2, "002_skill_proposals_append_only", <dir>/002_skill_proposals_append_only.sql))`. `MIGRATION_PATH` stays as the 001 path for compatibility. `SCHEMA_VERSION: Final = 2` (latest).
- `APPEND_ONLY_TABLES` gains `"skill_proposals"`, giving 13 tables. `ALLOWED_TABLES`, `INSERTABLE_TABLES` and `QUERYABLE_RELATIONS` are unchanged.
- `initialize()`:
  1. Under the existing `exclusive_file_lock`, check every script for exactly one `BEGIN IMMEDIATE` and one `COMMIT` before any execution.
  2. Run `_precheck_existing` once.
  3. Apply the scripts in version order, each in its own transaction:
     - 001 binds the identity exactly as today (`_bind_identity` before its `COMMIT`); `_bind_identity` checks that version **1** was recorded.
     - Each later script checks, just before its own `COMMIT`, that its own version row exists.
  4. After the last commit, check `set(versions) == {1, ..., SCHEMA_VERSION}`. A recorded version greater than `SCHEMA_VERSION` raises `RuntimeError("ledger schema version N is newer than this build")`. That check runs at the start, before any script.
  5. Load the columns.
  6. Any failure leaves the handle uninitialized. A transaction that already committed stays committed; the migrations are idempotent, so the next `initialize()` completes the upgrade.
- **Existing databases.** A v1-only ledger is upgraded in place by the next `initialize()`. The triggers apply to future statements; existing rows stay as they are.
- `tests/unit/test_ledger.py` (edit only these assertions and fixtures):
  - `schema_migrations == [(1, "001_init"), (2, "002_skill_proposals_append_only")]`;
  - `len(APPEND_ONLY_TABLES) == 13`;
  - `MINIMAL_RECORDS` gains one `skill_proposals` row, so the parametrized trigger test covers it;
  - **new** `test_v1_ledger_upgrades_to_skill_proposal_triggers`: monkeypatch `registry.ledger.MIGRATIONS` to the 001 entry only and `SCHEMA_VERSION` to 1, `initialize()`, insert a `skill_proposals` row, restore, then `initialize()` again. It asserts that the three triggers exist, that version 2 is recorded, and that raw `UPDATE`, `DELETE` and `INSERT OR REPLACE` on that row raise `append_only_table_mutation_forbidden`;
  - **new** `test_newer_schema_version_refused`.

#### 10.5.3 Transition rows, events and authority

The ledger `skill_proposals` table is the **single authoritative source** for proposal state, pins, rollbacks and their order (`seq_id`). Events and the JSONL manifest are **projections** (§10.8).

```text
transition (APPROVED) = {
  "action": "APPROVE_PIN", "authorization": envelope, "authorization_digest": str, "approver_id": str,
  "evaluated_seq_id": int, "fixture_manifest_digest": str, "fixture_evidence_digest": str,
  "fixture_scores": {"baseline": {...}, "candidate": {...}},
  "effective_from_campaign": str, "predecessor_seq_id": int | None,
  "predecessor_version": str, "predecessor_sha256": str,
  "version": str, "sha256": str                       # == candidate_version / candidate_sha256
}
transition (ROLLED_BACK) = {
  "action": "ROLLBACK", "authorization": envelope, "authorization_digest": str, "approver_id": str,
  "rolled_back_seq_id": int,                          # the APPROVED row of this proposal
  "fixture_manifest_digest": str, "fixture_evidence_digest": str,
  "fixture_scores": {...},                            # copied verbatim from that APPROVED row
  "effective_from_campaign": str, "reason": str,
  "from_version": str, "from_sha256": str,
  "version": str, "sha256": str,                      # == target_version / target_sha256
  "target_source_seq_id": int | None                  # the chain entry whose content is restored; None = genesis
}
```

- **Idempotency keys.** APPROVED uses `f"{proposal_id}:APPROVED"`. ROLLED_BACK uses `f"{proposal_id}:ROLLED_BACK"`. A proposal is rolled back at most once.
- **Events (projections).** `SKILL_PROPOSAL_APPROVED` and `SKILL_ROLLBACK`. The event id and idempotency key are `f"skill_{action.lower()}:{proposal_id}:{row_digest[:16]}"`, where `row_digest = canonical_json_hash(<inserted row record>)`. The fields are `actor=approver_id`, `campaign_id=<the proposal's source campaign_id>` (never the target campaign, so a projection can never make the target campaign look started), `silo=SiloId.CR`, `spec_hash=row_digest` and `visibility="LOCAL"`. The payload has exactly `{"proposal_id", "skill", "status_seq_id", "status_row_digest", "action", "version", "sha256", "predecessor_version" | "from_version", "effective_from_campaign", "approver_id", "authorization_digest", "fixture_evidence_digest", "fixture_scores"}`, with `fixture_scores` identical to the status row (B5 consistency on both `SKILL_ROLLBACK` and `ROLLED_BACK`).
- **History verification before any rollback or lookup.** Every APPROVED or ROLLED_BACK row is re-verified from the ledger:
  - its proposal rows pass `validate_proposal_rows`;
  - `evaluated_seq_id` points at that proposal's latest EVALUATED row, and the digests match;
  - `authorization` passes `verify_skill_authorization`, with the nonce-uniqueness check run as a global ledger-wide duplicate scan;
  - the predecessor fields equal the chain head immediately before that row in `seq_id` order.

  A failure raises `SkillHistoryError(SkillApprovalError, code="S_HISTORY_TAMPER")`. The JSONL manifest is never an input to this verification.

---

### 10.6 M3: authorized Full EVRL activation of `procedural_retrospective`

**`policies/skill_manifest.yaml` (one additive key; no SHA, version or `active_in_evrl_lite` value changes).** Add the following top-level key after `model_adapters`:

```yaml
# Full EVRL (P3, 09 §4.5 / 11 §5.11): markdown_only skills compiled only by a PromptCompiler
# constructed with evrl_mode="FULL". Lite compilers ignore this list.
full_evrl_skills: [procedural_retrospective]
```

**`core/prompt_compiler.py` (narrow additive edit).**

- `EvrlMode = Literal["LITE", "FULL"]`. `_MANIFEST_KEYS` stays the required set. Add `_MANIFEST_OPTIONAL_KEYS = {"full_evrl_skills"}`; the root mapping check becomes `required <= actual <= required | optional`.
- `full_evrl_skills` must be a list of unique strings. Each must name an existing skill whose `active_in_evrl_lite == "markdown_only"`; otherwise `PolicyViolationError("skill manifest: full_evrl_skills ...")`. If the key is absent, the list is empty.
- The constructor becomes `PromptCompiler(skills_root: Path, manifest_path: Path, *, evrl_mode: EvrlMode = "LITE", campaign_pins: CampaignSkillPins | None = None)`. Any other `evrl_mode` raises `PolicyViolationError`. A `campaign_pins` value with `evrl_mode == "LITE"` is allowed (§10.7).
- New read-only properties: `evrl_mode` and `full_evrl_skills: frozenset[str]`.
- `_check_authorization` becomes an instance method (the shape of the `markdown_only` branch changes):
  - LITE: `markdown_only` is refused with the **unchanged** message prefix `"skill {id} is markdown_only (Full EVRL) and cannot be compiled"`. The existing `test_markdown_only_skill_and_zone_mismatch_refused` stays green.
  - FULL: a `markdown_only` skill compiles iff it is in `full_evrl_skills`. Otherwise it is refused with `"skill {id} is markdown_only and not activated for Full EVRL"`. `academic_extension` and `contradiction_research` stay refused in FULL.
- `MARKDOWN_ONLY_SKILLS`, `test_all_13_own_skills_and_4_roles_load_with_manifest_hash` and every other existing test in `tests/unit/test_prompt_compiler.py` stay unchanged and green. New compiler tests are additive (§10.9 group C).

**Engine guard.** `generate_skill_proposal` checks `self._prompts.evrl_mode == "FULL"` and `SKILL_ID in self._prompts.full_evrl_skills` **before** any context compile or budget reservation. Otherwise it raises `RetrospectiveGenerationError("procedural_retrospective requires a Full EVRL PromptCompiler")`, with zero reservations and zero gateway calls. `collect_procedural_inputs`, `should_trigger` and `sync_procedural_lessons` work with any compiler.

**Shipped-config integration (group E, `tests/unit/test_procedural_retrospective_full_evrl.py`).** It constructs `PromptCompiler(REPO/"skills", REPO/"policies/skill_manifest.yaml", evrl_mode="FULL")` directly over the **repository files**. It does not copy or rewrite them in the test or at runtime. It uses a real `ContextCompiler`, a real local `BudgetManager` and a `ModelGateway` whose CLI runner is a captured local fake that returns a fixed valid artifact. Three replay-produced INVALID stage-0 runs are converted by `sync_procedural_lessons`. The test asserts these things:

- `should_trigger` is `True`;
- exactly one gateway call is made;
- the compiled prompt contains no barred token (rerun `_scan` on the captured prompt text);
- the reservation settled exactly once;
- one PROPOSED row exists.

A LITE compiler over the same files raises `RetrospectiveGenerationError` with zero reservations.

---

### 10.7 M4: campaign-scoped pin chain and `PromptCompiler` integration

**Campaign identity.** One validator, `canonical_campaign_id(value: object) -> str`, lives in `skill_lifecycle.py` and is reused by `retrospective._campaign` and `procedural_handoff._campaign`. The value must be a `str` that matches `IDENTIFIER` (`[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}`), has no surrounding whitespace and passes the §10.1.1 screen. Otherwise raise `SkillApprovalError(code="S_CAMPAIGN_ID")` (in retrospective: `ValueError`, kept from `fd68199`; in the contamination case, `RetrospectiveContaminationError`). It is applied to every `campaign_id`, `next_campaign_id` and `effective_from_campaign` argument and to every stored value on read.

**Chain model (per skill, from the ledger only).**

- The chain of skill `S` is the genesis entry, followed by every APPROVED and ROLLED_BACK row whose `skill_name == S`, ordered by `seq_id`. The genesis entry is `(version, sha256)` from the shipped manifest, with its text read through §10.2.3.
- Each chain entry has `(seq_id, action, version, sha256, effective_from_campaign, text)`. The text for APPROVED comes from that proposal's EVALUATED `candidate.markdown`. The text for ROLLED_BACK comes from the entry at `target_source_seq_id`, or from genesis.
- **Head** is the last entry.
- **Predecessor rule.** An APPROVED row's `(predecessor_version, predecessor_sha256)` equals the head immediately before it. This is enforced at evaluation (§10.3 step 2), at approval (recheck under the lock) and at history verification (§10.5.3).
  - Consequence: proposals A and B both evaluated against `1.0.0` cannot both be approved. Once A is approved, B raises `S_STALE_PREDECESSOR` and must be re-proposed or re-evaluated against A.
- **One live pin per (skill, campaign).** Approval raises `S_CAMPAIGN_ALREADY_PINNED` if the head is an APPROVED entry whose `effective_from_campaign == next_campaign_id`. After a rollback of that pin, a new pin is allowed.

**Campaign snapshot binding (snapshot preservation).**

```python
@dataclass(frozen=True)        # defined in core/prompt_compiler.py (no research/ import)
class PinnedSkillContent:
    skill_id: str; version: str; sha256: str; text: str   # text LF-normalized
@dataclass(frozen=True)
class CampaignSkillPins:
    campaign_id: str
    skills: Mapping[str, PinnedSkillContent]              # only skills whose effective version != manifest version
    snapshot_digest: str                                  # canonical_json_hash({"campaign_id", "skills": {id: {"version", "sha256"}}})

# skill_lifecycle.SkillLifecycleManager
def bind_campaign_snapshot(self, campaign_id: str) -> CampaignSkillPins: ...
def resolve_campaign_pins(self, campaign_id: str) -> CampaignSkillPins: ...
def chain_head(self, affected_skill: str) -> tuple[int | None, str, str]: ...   # (seq_id, version, sha256)
```

- **`bind_campaign_snapshot(C)`.** It runs under the manifest lock and is idempotent.
  - If a `SKILL_SNAPSHOT_BOUND` event for `C` exists, return it after re-verification. Its key is `f"skill_snapshot:{C}"` and its `campaign_id` is `C`.
  - If `C` has rows in `events`, `cards`, `runs` or `cycle_plans` but no snapshot, raise `S_CAMPAIGN_UNBOUND_STARTED`. The event types `SKILL_SNAPSHOT_BOUND`, `SKILL_PROPOSAL_APPROVED` and `SKILL_ROLLBACK` never count as a campaign start, and the last two never carry the target campaign id anyway. A campaign must be bound before it starts; legacy campaigns keep the plain-manifest compiler.
  - Otherwise compute the effective content per skill and append the event. Its payload is `{"campaign_id", "skills": {skill_id: {"version", "sha256", "source_seq_id"}}, "bound_after_seq_id": max skill_proposals seq_id, "snapshot_digest"}`. Return the pins.
- **Effective content for a new campaign `C`.** For each skill, walk the chain and take the last entry `e` that satisfies one of these:
  - `e` is genesis;
  - `e.effective_from_campaign == C`;
  - `e.effective_from_campaign` names a campaign whose `SKILL_SNAPSHOT_BOUND` event was appended **before** now, meaning it started earlier.

  Entries effective from a campaign that has not started (and is not `C`) are not yet visible. Two examples:
  - Pin A for campaign 2, then campaign 2 binds (sees A), then pin B for campaign 3: campaign 2's stored snapshot still says A.
  - A newly bound campaign 4, bound before campaign 3: it sees A, not B.
- **Approval and rollback restrictions.** Approval and rollback reject a `next_campaign_id`/`effective_from_campaign` that already has a snapshot, or that has started per the `_STARTED_TABLES` check kept from `fd68199`. The error is `S_CAMPAIGN_STARTED`. Approval also rejects the proposal's own source campaign (`S_SOURCE_CAMPAIGN`, kept). Pins and rollbacks therefore never alter a running campaign.
- **`resolve_campaign_pins(C)`.** It is read-only. It returns the bound snapshot if one exists, otherwise the would-be snapshot. Before returning, it verifies chain history (§10.5.3) and each `PinnedSkillContent` hash.

**Rollback scope.**

- `rollback_skill(S, target_version, ...)` requires the current head of `S` to be an APPROVED entry; otherwise `S_ROLLBACK_NO_ACTIVE_PIN`. That APPROVED row belongs to the proposal being rolled back.
- `target_version` must equal the version of an **ancestor** entry of that head in the chain, meaning an earlier entry, genesis included. Otherwise `S_ROLLBACK_UNKNOWN_TARGET`. It must also differ from the head version, otherwise `S_ROLLBACK_SAME_VERSION`. When several ancestors share the version, the nearest one is used.
- The restored content is that ancestor's text, and `target_source_seq_id` names it.
- A rollback never touches another skill's chain. Because rollbacks are only allowed on the head, it never resurrects a stale baseline over a later, unrelated pin.

**Compiler integration.**

- `PromptCompiler(..., campaign_pins=pins)` validates each pinned entry at construction. Each `skill_id` must exist in the manifest, `normalized_sha256(text) == sha256`, and the placeholder set must equal the manifest `required_inputs`; otherwise `PolicyViolationError`.
- `skill_entry(id)` returns `dataclasses.replace(entry, version=pin.version, sha256=pin.sha256)` for pinned skills. `manifest_entry(id)` (new) always returns the unpinned manifest entry. `skill_text(id) -> str` (new) returns the verified text: the pinned text, or `_read_verified` from disk. `campaign_id: str | None` is a new property.
- `compile_job` uses the pinned text for a pinned skill, re-checked against `pin.sha256` on every compile, instead of reading the file. All other files are re-verified from disk as today.
- `ProceduralRetrospectiveEngine` takes the baseline for a proposal in campaign `C` from `self._prompts.skill_entry` and `skill_text`. The caller constructs the compiler with `campaign_pins=manager.bind_campaign_snapshot(C)`, or with no pins for an unbound legacy campaign. `rollback_version`/`baseline_sha256` are therefore the version and content campaign `C` actually ran. Evaluation then enforces head equality (§10.3 step 2).

---

### 10.8 M5: recoverable, idempotent ledger and manifest projection

**Single authoritative write.** Each transition commits exactly **one** authoritative ledger insert, the APPROVED or ROLLED_BACK `skill_proposals` row. It is a single SQLite transaction inside `insert_record`. Everything else is a deterministic projection that can be recreated from it:

1. the event (§10.5.3);
2. one JSONL manifest line.

**Procedure for `approve_and_pin_for_next_campaign` and `rollback_skill` (all under `exclusive_file_lock(lock_path)`, after the §10.2.3 trusted-path checks on the manifest, its parents and the lock):**

1. Validate the full existing manifest file (rules below) **before** any write.
2. **Recheck under the lock.** Re-read the proposal rows and the chain head. Compute `expected` and `used_nonces`.
3. If the authoritative row already exists for this idempotency key:
   - Its `transition.authorization_digest == authorization.digest`: this is a **resume**. Skip steps 4–5 and go to 6.
   - Otherwise raise `S_ALREADY_FINAL`.
4. Verify the authorization (§10.4). **Precheck projections:** the event key either does not exist, or it exists with an identical `(event_type, campaign_id, silo, spec_hash, payload_json)`. Otherwise raise `SkillProjectionError(code="S_PROJECTION_CONFLICT")` **before** the authoritative insert, so an unrelated event that already occupies the key can never strand a status row.
5. Insert the authoritative row (`insert_record` with its idempotency key).
6. Project the event with `append_event`, which is idempotent on an identical payload.
7. Project the manifest line (below).
8. Return the version (approve) or `None` (rollback) only after steps 5–7 all succeeded.

If step 6 or 7 raises, for example `PermissionError` on a read-only manifest or an `OSError`, the exception is re-raised as `SkillProjectionError(code="S_PROJECTION_INCOMPLETE")` with the original chained (`from exc`). The authoritative row stays committed. **Retrying the same call with the same authorization completes the projection and returns normally.** That retry is the resume path in step 3. It is not replay, because the nonce belongs to this row. Pin resolution (§10.7) reads only the ledger, so a projection failure cannot make the lookup disagree with the ledger.

```python
def reconcile_projections(self) -> tuple[int, int]: ...
    """Under the lock: for every authoritative APPROVED/ROLLED_BACK row in seq_id order, ensure
    its event and manifest line exist (append the missing ones); return (events_added, lines_added).
    Needs no authorization: each row's stored authorization is re-verified (§10.5.3)."""
```

**Manifest file rules (`_read_manifest` / `_append_manifest_line`).**

- **Line format.** The format is deterministic: `json.dumps(entry, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"`. The entry keys are exactly `{"action": "PIN"|"ROLLBACK", "skill", "version", "sha256", "predecessor_version", "effective_from_campaign", "proposal_id", "approver_id", "authorization_digest", "fixture_evidence_digest", "fixture_scores", "ledger_seq_id", "recorded_at_utc"}`. `recorded_at_utc` is the authoritative row's `created_at_utc`, never the wall clock at projection time. For a PIN, `predecessor_version` is the predecessor; for a ROLLBACK, it is `from_version`.
- **Whole-file validation before every append.** Read the bytes. Decode UTF-8 strictly. Split on `"\n"`. Every complete line must be valid JSON equal to the expected line derived from the ledger for its position, in authoritative `seq_id` order. The manifest must therefore be an exact **prefix** of the expected projection. A blank line, an extra line, a reordered line or a mismatched line raises `SkillManifestTamperError(SkillApprovalError, code="S_MANIFEST_TAMPER")`. The file is never rewritten or truncated; a human repairs it out of band.
- **Final record boundary.** If the file is non-empty and does not end with `"\n"`, the final fragment is handled as follows:
  - (a) It is a complete, valid JSON line equal to the expected line: append only `"\n"`.
  - (b) It is a strict byte prefix of the expected serialized line, which happens after a torn write: append exactly the missing suffix and `"\n"`.
  - (c) Otherwise raise `S_MANIFEST_TAMPER`.
- **Append mechanics.** Open with `open(path, "ab")`, write the bytes, `flush()` and `os.fsync()`. A new file is created with `os.open(path, O_WRONLY | O_CREAT | O_APPEND | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0), 0o644)`. The §10.2.3 checks run immediately before it.
- `pinned_versions()` is **removed** from the public API. It trusted JSONL. Use `resolve_campaign_pins` or `chain_head` instead.

**Failure-injection tests (group X).** These use `monkeypatch`, never real crashes:

- `_append_manifest_line` raises `PermissionError` once;
- `append_event` raises `OSError` once;
- a read-only manifest file;
- a pre-existing unrelated event under the projected event key;
- a final valid line without a newline;
- a torn final prefix;
- a tampered middle line.

Each test does three readbacks, independent of each other and of the manager instance:

- raw `sqlite3` row counts for `skill_proposals` and `events`;
- the raw manifest bytes;
- a **new** `SkillLifecycleManager` over the same paths, which simulates a restart, calling `resolve_campaign_pins` and `reconcile_projections`.

Each test then asserts one of two outcomes. Either the retry completes to exactly one authoritative row, one event and one line, or the precheck refused before any authoritative write (zero new rows).

---

### 10.9 M6: required tests (orthogonal, neutral IDs) and DAG sync

**General rules.**

- IDs in fixtures are neutral (`r1`, `card_a`, `c1`, `c2`, `c3`). An ID never contains a token that the guard under test matches, such as `stage4`, `oos` or `run_stage4`.
- Each negative test changes **exactly one** field relative to a shared valid builder. Kind and type are toggled independently. A score regression and a forged flag are separate tests.
- Every negative test asserts the specific exception class and `code`, plus **unchanged persisted state** (raw row counts and manifest bytes).
- Every guard family has a positive control that succeeds, which excludes an unconditional deny.
- Path checks are tested through the public lifecycle entry points **with a manifest-pinned membership that would otherwise pass**, so the path guard is not masked by the membership check.

| Group | File | Minimum cases |
| --- | --- | --- |
| R (screen) | `test_procedural_retrospective.py` | All §10.1.1 positive controls (13); all negative controls × 4 positions; `MODEL_CLI_INVOCATION` pre-projection; spy ledger: no `verdicts`/`trials`/`cohorts`/`exposures` reads; `campaign_id` with a trailing space, `OOS_c1` and blank |
| M (provenance/count) | `test_procedural_retrospective.py` | 3 identical rows citing 1 run → no trigger; 2 lessons citing the same run → 1; 1 lesson citing `r1`+`r2` → 2; `IMPL_DEFECT` type with only `DATA_GAP` tags → ignored; kind toggle alone (MARKET + IMPL_DEFECT); type toggle alone (PROCEDURAL + DATA_GAP); mixed-campaign lesson → `InvalidProvenanceError`; unresolved run → `InvalidProvenanceError`; Stage 4 source run (neutral id `r3`) → contamination |
| H (handoff) | `test_procedural_handoff.py` | Replay-produced 3 INVALID stage-0 verdicts → 3 lessons, `lesson_id` equal to `autopsy` formula, then `should_trigger` True; idempotent second call `()`; controller-produced lesson already present → skipped; superseded verdict ignored; `DATA_GAP` tag ignored; VALID verdict ignored; stage-4 verdict never queried (spy); run campaign mismatch → `H_PROVENANCE`; malformed tags → `H_VERDICT_SHAPE`; derived lesson payload lacks every verdict-only column |
| G (generation) | `test_procedural_retrospective.py` | Off-target headers (`evaluation/judge.py`) with allowed label → `P_DIFF_TARGET`, zero rows; cached proposal with foreign field → `InvalidSkillProposalError`; cached proposal with a stale baseline → rejected; contaminated artifact → contamination; valid generation → one PROPOSED row with both SHAs |
| P (patch) | `test_skill_lifecycle_trust.py` | One test per `P_DIFF_*` code (11), including a policy-lever edit in **skill text** (`+ lower the risk threshold`), a removed guard line, a `--- ` content line inside a hunk (positive), a second header pair, rename, mode, binary, `/dev/null`, fuzz offset, no-op and placeholder change |
| F (filesystem) | `test_skill_lifecycle_trust.py` | `is_link_like` synthetic stats (both branches); win32 junction ×3; POSIX symlink ×3 (skill file, manifest, lock); `FS_ALIAS` (`~1`, trailing dot, `NUL.jsonl`, case variant); `FS_SUFFIX`; `FS_PROTECTED`; `FS_HASH` (tampered genesis file); `FS_TOCTOU` (monkeypatched `os.fstat`) |
| D (fixtures) | `test_skill_lifecycle_trust.py` | Real differing runner passes; candidate-only fixture drop → `F_COVERAGE`; non-bool value → `F_COVERAGE`; substituted manifest on second evaluation → `F_FIXTURE_SUBSTITUTED`; identical version/content → `F_IDENTICAL`; stored candidate markdown edited → `F_EVIDENCE_MISMATCH`; forged flag only → mismatch; forged scores only → mismatch; stale head → `S_STALE_PREDECESSOR`; regression in each metric (3, including the reversed direction for false alerts) blocks approval |
| A (authorization) | `test_skill_lifecycle_trust.py` | One test per `S_AUTH_*` code; unregistered `human:alice`; anchors containing `human:schedulerbot` → `T_ANCHOR_RESERVED_NAME`; wrong proposal, wrong candidate digest, wrong campaign, wrong rollback target, wrong reason (each alone → `S_AUTH_BINDING`); replayed nonce on another proposal → `S_AUTH_REPLAY`; future-dated and expired → `S_AUTH_CHRONO`; recorded actor equals the verified `approver_id` in row, event and manifest |
| L (ledger/history) | `test_skill_lifecycle_trust.py` + `test_ledger.py` | Raw `UPDATE`/`DELETE`/`INSERT OR REPLACE` on `skill_proposals` refused (fresh and upgraded DB); tampered manifest line does not change `resolve_campaign_pins`, and the next append raises `S_MANIFEST_TAMPER`; `SKILL_ROLLBACK` event and `ROLLED_BACK` row carry identical `fixture_scores` |
| C (compiler) | `test_prompt_compiler.py` | LITE refuses `procedural_retrospective` (existing test unchanged); FULL compiles it; FULL still refuses `academic_extension`; `full_evrl_skills` naming a `true` skill or an unknown skill → `PolicyViolationError`; manifest without the key still loads; `campaign_pins` with a bad hash or placeholder drift → `PolicyViolationError`; pinned `skill_entry` version and pinned text in the compiled prompt; `manifest_entry` unpinned |
| E (shipped Full EVRL) | `test_procedural_retrospective_full_evrl.py` | §10.6 integration over the repository files (no copy or rewrite of `policies/`) |
| K (multi-campaign) | `test_skill_lifecycle_trust.py` | Pin A for `c2` → bind `c2` → pin B (re-evaluated on A) for `c3` → `c2` snapshot still A, new `c4` bound before `c3` sees A, `c3` sees B; B against stale `1.0.0` → `S_STALE_PREDECESSOR`; roll back B → head A, `c2` unchanged; rolling back again with head = ROLLBACK → `S_ROLLBACK_NO_ACTIVE_PIN`; pin for a started or bound campaign → `S_CAMPAIGN_STARTED`; duplicate live pin → `S_CAMPAIGN_ALREADY_PINNED`; unbound started campaign → `S_CAMPAIGN_UNBOUND_STARTED` |
| X (recovery) | `test_skill_lifecycle_trust.py` | §10.8 failure injections with a restart readback |

`mypy --strict` and `ruff` (via `dev_gate`) pass on every owned file. No test is skipped except by the platform `skipif` markers named in §10.2.3.

**`plans/TASK_DAG.yaml` `T3_02` (synced in this amendment commit).** Every added owned path either is a new file or is owned by a strict ancestor: `T0_03` owns `registry/ledger.py` and `tests/unit/test_ledger.py`; `T1B_03` owns `core/prompt_compiler.py`, `policies/skill_manifest.yaml` and `tests/unit/test_prompt_compiler.py`. Nothing overlaps the parallel `T3_07`.

- `owned_paths` **added**:
  - `research/diagnosis/procedural_handoff.py`
  - `research/diagnosis/skill_patch.py`
  - `research/diagnosis/skill_authorization.py`
  - `registry/ledger.py`
  - `registry/migrations/002_skill_proposals_append_only.sql`
  - `tests/unit/test_ledger.py`
  - `core/prompt_compiler.py`
  - `policies/skill_manifest.yaml`
  - `tests/unit/test_prompt_compiler.py`
  - `tests/unit/test_procedural_handoff.py`
  - `tests/unit/test_skill_lifecycle_trust.py`
  - `tests/unit/test_procedural_retrospective_full_evrl.py`
- `readonly_refs` **added**:
  - `research/cycle/autopsy.py`, `research/cycle/controller.py`
  - `evaluation/freeze_trust.py`, `policies/trust_anchors.yaml`
  - `registry/migrations/001_init.sql`
  - `core/schemas.py`, `core/contracts.py`, `core/file_lock.py`, `core/context_compiler.py`, `core/model_gateway.py`
  - `skills/common/procedural_retrospective.md`
  - `tests/prompt_fixtures/test_harness_15_fixtures.py`
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`
- `acceptance_cmd` **becomes**: `uv run pytest tests/unit/test_procedural_retrospective.py tests/unit/test_procedural_handoff.py tests/unit/test_skill_lifecycle_trust.py tests/unit/test_procedural_retrospective_full_evrl.py tests/unit/test_ledger.py tests/unit/test_prompt_compiler.py tests/prompt_fixtures/test_harness_15_fixtures.py -q`. This keeps the ancestor suites that the narrow edits touch green, together with the read-only `skill_proposals` consumer.

**Implementation order (recommended, TDD first at each step).**

1. Migration 002, the `ledger.py` runner and the `test_ledger` edits; run `test_ledger.py` and `test_harness_15_fixtures.py`.
2. The `prompt_compiler.py` FULL mode, pins and manifest key; run `test_prompt_compiler.py` (existing tests untouched).
3. `skill_patch.py` and group P/F.
4. `skill_authorization.py` and group A.
5. `procedural_handoff.py` and group H.
6. The `skill_lifecycle.py` chain, evaluation, transitions and projection; groups D/L/K/X.
7. The `retrospective.py` screen additions, M1 counting, Full-EVRL guard and caller hook; groups R/M/G/E.
8. `uv run python tools/dev_gate.py --task T3_02` exits `0`.

### 10.10 Definition of Done (Attempt 3)

- Every §10 signature, schema, error code and invariant is implemented. `git diff --name-only main...HEAD` lies within the amended `owned_paths`. `uv run python tools/dev_gate.py --task T3_02` exits `0`.
- The validator (`antigravity / gemini-4-neon`) writes `reviews/T3_02_review.md` with `BLOCKER == 0` and issues `reviews/T3_02.attest.json` via `tools/review_attest.py`. The implementer writes neither.
