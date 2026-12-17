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
