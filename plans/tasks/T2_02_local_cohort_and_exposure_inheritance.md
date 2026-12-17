# Task Spec: T2_02 — Local Cohort Pre-Registration (`P0-02`), System Exposure Inheritance (`P18`) & `human_direction`

## 1. Header Metadata
- **Task ID**: `T2_02`
- **Phase**: `P2`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T0_03, T1B_07]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `03 §5.1` 및 `04 §3–4`에 따라 (1) 연구자 로컬 사전등록 Cohort 관리자(`cohort.py`: `cohort_id` vs `evidence_scope` 분리, 동결 후 후보 추가·재시도·정책 변경 거부, Evidence Budget 접근 통제), (2) 시스템 단위 노출 상속 그래프(`exposure.py`: `artifact_refs` 전파, `INDEPENDENT_OOS` vs `HISTORICAL_PASS` 판정 보조, `human_direction` 이벤트 필수 기록)를 구현한다.
- **정본 근거**: `03 §5.1, §6.2`, `04 §3–5`, `UD-02`, `P0-02`, `P18`, `V01`, `V02`, `D-05`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/cohort.py`
  - `evaluation/exposure.py`
  - `tests/unit/test_cohort_and_exposure.py`
- **Read-Only References**:
  - `registry/ledger.py`
  - `03_defense_engine_v4_3_1.md`
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `evaluation/cohort.py` (`P0-02`, `UD-02`, `V02`)
```python
class CohortMutationError(PolicyViolationError): ...

class LocalCohortManager:
    def __init__(self, ledger: AppendOnlyLedger, budget_mgr: BudgetManager) -> None: ...
    def preregister_cohort(self, contract: CohortContract) -> str:
        """평가 시작 전 cohort_id(후보 집합, selection_rule, 기간, 비용, 기준, release_rule) 및
        evidence_scope(markets, instruments, start_utc, end_utc)를 분리해 잠근다."""
    def assert_candidate_in_locked_cohort(self, cohort_id: str, card_id: str, policy_hash: str) -> None:
        """동결된 cohort에 없는 후보 추가·재시도·정책 변경 시도 시 CohortMutationError 발생."""
    def classify_evidence_class(self, *, cohort: CohortContract, exposure_graph: "ExposureGraph", frozen_at_utc: str, data_min_event_utc: str, prospective_captured_utc: str | None) -> EvidenceClass:
        """P0-02 핵심 규칙:
        - cohort_id가 새것이라도 evidence_scope가 이미 노출되었거나 exposure_graph에 해당 기간/종목 노출이 있거나
          노출 여부가 UNKNOWN이면 무조건 EvidenceClass.HISTORICAL_PASS.
        - 오직 동결 이후(frozen_at_utc < data_min_event_utc) 신규 관측·미노출이 기록으로 증명된 경우만
          EvidenceClass.INDEPENDENT_OOS."""
```

### 4.2 `evaluation/exposure.py` (`P18`, `V01`, `D-05`)
```python
class HumanDirectionRequiredError(PolicyViolationError): ...

class ExposureGraph:
    def __init__(self, ledger: AppendOnlyLedger) -> None: ...
    def record_manifest_exposure(self, *, actor_node: str, zone: ZoneId, dataset_version: str, instrument_set_hash: str, month_bucket: str, source_kind: str, artifact_refs: list[str], parent_exposure_ids: list[str]) -> str:
        """D-05 일상 노출 단위 기록."""
    def record_human_direction(self, *, actor: str, mandate_id: str, rationale: str, seen_release_ids: list[str]) -> str:
        """04 §4: 인간이 평가 결과를 본 뒤 가설/우선순위/mandate 변경 시 필수 기록."""
    def propagate_system_exposure(self, target_artifact_id: str, *, used_artifact_refs: list[str], parent_card_ids: list[str]) -> tuple[list[str], list[str]]:
        """P18 시스템 단위 노출 상속:
        후보뿐 아니라 prompt_version, skill_version, routing_config, mandate_id, selector,
        human_direction, peer_export, cache_key로 이어지는 모든 노출 합집합과 evidence_warnings 반환."""
    def assert_mandate_change_authorized(self, new_mandate_id: str, prev_mandate_id: str, *, has_human_direction_event: bool) -> None:
        """human_direction 이벤트 없이 평가 이후 mandate 변경 시 HumanDirectionRequiredError."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **새 `cohort_id` ≠ 새 독립 증거 (`P0-02`)**: 노출된 `2022~2024` 또는 사전 노출 `2025` 구간에서 `cohort_id="cohort_v99"`로 재검증해도 `classify_evidence_class`는 반드시 `HISTORICAL_PASS`를 반환해야 한다.
2. **Evidence Budget ≠ FDR 보장 (`P0-02`)**: `CohortContract`와 판정 출력에 `evidence_budget_is_not_fdr_control: True` 메타 플래그를 유지한다.
3. **동결 Cohort 불변성 (`04 §5`)**: `preregister_cohort` 이후 `cohort_id`에 새 후보를 넣거나 `policy_hash`를 바꾸면 `CohortMutationError` 발생.
4. **시스템 단위 전파 (`P18`)**: `A`가 평가 Release를 본 뒤 수정한 `skill_v2`를 `B`가 사용해 만든 카드는 `B`가 원본 평가 결과를 못 봤더라도 `skill_v2`의 `artifact_refs`를 통해 노출과 `SHARED_EVALUATION_EXPOSURE` 경고를 상속한다.
5. **Observation 최근 창 제외 (`04 §3`)**: `RECENT_OBS`로 관측한 최근 창(`month_bucket`)은 동일 mechanism family의 향후 `prospective cohort`에서 자동 제외 대상으로 마킹된다.

---

## 6. Zero-Question Fallback Decisions
- `ExposureGraph`는 내부적으로 `exposures` 테이블을 읽어 BFS 그래프 탐색을 수행하며, 순환 참조 방지를 위해 `visited` 집합을 둔다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_cohort_and_exposure.py`
1. `test_new_cohort_id_on_exposed_scope_returns_historical_pass`: 동일 노출 구간 + 새 `cohort_id` → `HISTORICAL_PASS` 강등 확인.
2. `test_post_freeze_prospective_unexposed_returns_independent_oos`: `frozen_at < data_min_event` & 노출 없음 → `INDEPENDENT_OOS`.
3. `test_cohort_rejects_adding_candidate_or_changing_policy_after_lock`: 동결 후 후보 추가/재시도/정책 변경 시 `CohortMutationError`.
4. `test_system_exposure_propagates_through_skill_and_prompt_artifacts`: 평가 노출된 `skill_v2`로 만든 하위 Card가 노출 상속 + `evidence_warnings` 수신 확인.
5. `test_mandate_change_without_human_direction_event_rejected`: `human_direction` 이벤트 누락 시 `HumanDirectionRequiredError`.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_cohort_and_exposure.py -q
uv run python tools/dev_gate.py --task T2_02
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T2_02` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 3개 `owned_paths` 완성, `dev_gate.py --task T2_02` exit `0`, 교차 리뷰어(`agy/Gemini Neon` 또는 `claude/Opus 5.5`) attestation 완료.
