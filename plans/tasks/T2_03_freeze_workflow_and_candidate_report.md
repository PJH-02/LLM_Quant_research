# Task Spec: T2_03 — Human Freeze Approval Workflow & `LIVE_PILOT_READY` Candidate Report

## 1. Header Metadata
- **Task ID**: `T2_03`
- **Phase**: `P2`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T2_01, T2_02, T1B_08]`
- **Primary Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `03 §6.2–6.3` 및 `UD-03` 정본에 따라 IS 통과 후보(`IS_EVALUATED → FREEZE_PENDING`)의 **인간 동결 승인(13항목 스냅샷 해시 고정 → `FROZEN`)**, Zone B OOS 실행·판정 연결(`OOS_EVALUATED → LIVE_PILOT_READY`), 그리고 모든 필수 위험·비용·회계·재현 항목을 담은 **Candidate Report 생성기(`REPORTED → NEXT_RESEARCH`)**를 구현한다.
- **정본 근거**: `03 §6.2–6.3`, `04 §4`, `05 §4, §6`, `UD-03`, `R-12`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/freeze.py`
  - `evaluation/candidate_report.py`
  - `evaluation/templates/candidate_report.md.j2`
  - `tests/unit/test_freeze_and_report.py`
- **Read-Only References**:
  - `evaluation/zone_b/release_filter.py`
  - `evaluation/cohort.py`
  - `03_defense_engine_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `evaluation/freeze.py`
```python
@dataclass(frozen=True)
class FrozenBundle13:
    spec_hash: str
    code_hash: str
    feature_pipeline_hash: str
    parameters: dict[str, Any]
    universe: list[str]
    windows: dict[str, Any]
    costs_and_fill_policy: dict[str, Any]
    seed_and_env: dict[str, Any]
    benchmark: str
    estimands: dict[str, Any]
    thresholds: dict[str, Any]
    family_and_trials: dict[str, Any]
    release_rule: dict[str, Any]
    owner_and_cohort_id: str
    knowledge_and_peer_snapshot: str
    frozen_at_utc: str
    approved_by_human: str

class FreezeApprovalError(PolicyViolationError): ...

class FreezeWorkflow:
    def __init__(self, zone_a_ledger: AppendOnlyLedger, cohort_mgr: LocalCohortManager) -> None: ...
    def approve_freeze(self, *, card: HypothesisCard, strategy_file: Path, cohort_contract: CohortContract, human_approver: str) -> FrozenBundle13:
        """FREEZE_PENDING -> FROZEN 전이 (인간 승인 없으면 FreezeApprovalError).
        13+추가 항목 해시를 원장에 append-only 고정."""
    def finalize_oos_and_mark_ready(self, *, frozen_bundle: FrozenBundle13, filtered_release: dict[str, Any], evidence_class: EvidenceClass) -> OwnLifecycleState:
        """UD-03: 통과 시 OOS_EVALUATED -> LIVE_PILOT_READY 반환, 미달 시 REJECTED (큐 없음).
        SHADOW_ONLY, LIVE_PILOT, EXPORT 상태를 절대 반환하지 않음."""
```

### 4.2 `evaluation/candidate_report.py` & `templates/candidate_report.md.j2`
```python
REQUIRED_REPORT_FIELDS: tuple[str, ...] = (
    "card_and_lineage", "code_and_spec_hash", "parameters", "data_dependencies_and_pit",
    "execution_mode_and_cost_assumptions", "is_and_oos_results_with_evidence_class",
    "performance_index_metrics", "yearly_and_stress_episode_table", "exposures_and_factor_betas",
    "hedge_leg_margin_constraints", "sizing_overlay", "reproduction_and_parity", "known_limitations",
)

def build_candidate_report(
    *,
    card: HypothesisCard,
    frozen_bundle: FrozenBundle13,
    is_summary: dict[str, Any],
    oos_release: dict[str, Any],
    evidence_class: EvidenceClass,
    risk_items: dict[str, Any],
    parity_report: dict[str, Any] | None,
    template_path: Path,
    out_md_path: Path,
    ledger: AppendOnlyLedger,
) -> Path:
    """03 §6.3 모든 필수 항목 검증 후 Markdown/JSON Candidate Report 출력 및 REPORTED -> NEXT_RESEARCH 기록."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **인간 승인 없는 동결 불가 (`R-12`)**: `human_approver`가 `"LLM"`, `"AI"`, 빈 문자열이면 `FreezeApprovalError` 발생.
2. **종착점 엄격 제한 (`UD-03`)**: 상태 전이는 반드시 `LIVE_PILOT_READY → REPORTED → NEXT_RESEARCH`에서 끝나며 `SHADOW_ONLY`, `LIVE_PILOT`, `LIVE_CANDIDATE`, `EXPORT_PENDING` 또는 외부 ACK 호출이 존재해서는 안 된다.
3. **`HISTORICAL_PASS` 라벨 정직성 (`03 §6.2`)**: `evidence_class == HISTORICAL_PASS`로 통과해 `LIVE_PILOT_READY` 보고서를 쓸 때도 보고서 헤더에 `"HISTORICAL_PASS (NOT INDEPENDENT_OOS)"` 경고를 강제 표시한다.
4. **Candidate Report 필수 항목 누락 차단**: `REQUIRED_REPORT_FIELDS` 중 하나라도 누락되면 `SchemaValidationError` 발생(정보 없으면 명시적 `"UNKNOWN"` 또는 `"NONE"` 문자열 필수).

---

## 6. Zero-Question Fallback Decisions
- `Strategy Risk Fingerprint` 전체 및 `ExportRiskContract`는 `UD-03` 참고 계약이므로 여기서는 `03 §6.3` Candidate Report에 필요한 개별 전략 위험 항목(`MaxDD`, `Calmar`, `gross/net exposure`, `stress episode`, `주요 요인 beta(가용 시 또는 UNKNOWN)`, `hedge/leg/margin 제약`)만 정확히 채운다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_freeze_and_report.py`
1. `test_freeze_requires_human_approver_and_locks_13_items`: `human_approver=""` 또는 `"LLM"` 거부, 인간 승인 시 `FrozenBundle13` 생성 확인.
2. `test_lifecycle_terminates_at_reported_next_research_without_shadow_or_export`: `LIVE_PILOT_READY → REPORTED → NEXT_RESEARCH` 전이 및 이후 자동 실운용 상태 부재 검증.
3. `test_candidate_report_contains_all_required_sections_and_historical_pass_banner`: Jinja2 렌더링된 보고서에 13개 필수 섹션 및 `HISTORICAL_PASS` 명시 확인.
4. `test_missing_required_report_field_raises_schema_error`: 필수 위험/비용 필드 누락 시 거부 확인.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_freeze_and_report.py -q
uv run python tools/dev_gate.py --task T2_03
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T2_03` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 4개 `owned_paths` 완성, `dev_gate.py --task T2_03` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.
