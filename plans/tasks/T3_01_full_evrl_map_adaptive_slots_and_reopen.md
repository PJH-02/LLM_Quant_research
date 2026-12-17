# Task Spec: T3_01 — Full EVRL (Research Map Auto-Labeling, Adaptive Slots, `SUSPECT` Propagation & Reopen Audit)

## 1. Header Metadata
- **Task ID**: `T3_01`
- **Phase**: `P3`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1B_09, T2_03]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: EVRL-Lite(`T1B_08`)의 플러그인 프로토콜을 구현해 **Full EVRL 학습 루프**를 완성한다: (1) 결정론적 **Research Map** 셀 라벨 갱신(`UNEXPLORED | OPEN | HAS_REJECTED_SCOPES | ACTIVE_CANDIDATE | CROWDED | BLOCKED`, `R-20`/`R-25` 준수), (2) `INVALID` 런 및 peer `supersedes` 기반 **`SUSPECT` 자동 전파**, (3) 캠페인 종료 후 **적응 슬롯 & 집중도 규칙(`RANDOM=1` 고정, `OPEN_DISCOVERY`/`R05 +1`, `arm>=30`)**, (4) **`REFUTED` scope 전용 Reopen Audit(`UD-01`)**, (5) **Process Statistics 집계기**.
- **정본 근거**: `04 §2`, `07 §2`, `09 §3.3, §4.2–4.3, §4.6`, `UD-01`, `F03`, `P1-02`, `R-20`, `R-25`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `research/map/__init__.py`
  - `research/map/research_map.py`
  - `research/cycle/adaptive_slots.py`
  - `research/cycle/reopen_audit.py`
  - `research/cycle/process_stats.py`
  - `tests/unit/test_full_evrl_map.py`
- **Read-Only References**:
  - `research/cycle/controller.py`
  - `research/cycle/slot_allocator.py`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `research/map/research_map.py` (`MapUpdaterProtocol` 구현)
```python
class DeterministicResearchMap:
    def __init__(self, ledger: AppendOnlyLedger, *, crowded_similarity_threshold: float = 0.50) -> None: ...
    def update_from_verdicts(self, verdicts: list[VerdictRecord], lessons: list[LessonRecord], ledger: AppendOnlyLedger) -> dict[str, Any]:
        """09 §4.2 규칙:
        - 판정은 (hypothesis_version, scope) 단위 scope_verdicts에 저장(합집합·교차조합 금지).
        - 셀 라벨은 요약일 뿐 연구 금지 상태가 아님(HAS_REJECTED_SCOPES, CROWDED에서도 새 측정/행동/정보 허용).
        - map_cells_history append-only 이력 기록."""
    def propagate_suspect(self, invalid_run_id: str, reason: str) -> dict[str, list[str]]:
        """INVALID 재판정 또는 peer supersedes 시 의존 scope_verdicts, lessons, atom.transfer_status,
        파생 Card에 SUSPECT 전파 후 영향을 받은 ID 목록 반환."""
    def is_refuted_scope_reopenable(self, scope_verdict_id: str, *, new_data_months: int, cost_changed: bool, structural_event: bool, replication_conflict: bool) -> bool:
        """기본 신규 데이터 >= 6개월, 비용 변경, O12 이벤트, 불일치 중 하나 충족 시 True."""
```

### 4.2 `research/cycle/adaptive_slots.py` (`SlotAllocatorProtocol` 구현)
```python
class AdaptiveSlotAllocator:
    """Full EVRL 전용:
    - 캠페인 중 슬롯 불변; 캠페인 종료 후에만 다음 캠페인 배분 조정.
    - arm당 Card < 30이면 조정 금지.
    - Stage 2 생존/비용, 유효 Card 비율, 유사 링크 비율 기반 경로별 +/- 1 조정(same-spec placebo는 보조 참고).
    - 집중도 규칙(09 §3.3): 상위 mechanism family 비중 > cap 시 가장 집중된 경로 -1, OPEN_DISCOVERY 또는 R05 +1.
      RANDOM은 항상 1, OPEN_DISCOVERY >= 1, 나머지 경로 >= 1, 총합 K=12 불변."""
    def compute_next_campaign_slots(self, current_slots: dict[str, int], process_stats: list[dict], concentration_share: float, *, concentration_cap: float = 0.40) -> dict[str, int]: ...
    def allocate(self, *, campaign_id: str, cycle_idx: int, seed: int, available_map_cells: list[dict], open_contradictions: list[dict], lessons: list[dict]) -> list[dict[str, Any]]: ...
```

### 4.3 `research/cycle/reopen_audit.py` & `process_stats.py`
```python
class ReopenAuditor:
    def select_audit_target(self, scope_verdicts: list[dict[str, Any]], *, seed: int) -> dict[str, Any] | None:
        """09 §4.6: 오직 outcome == 'REFUTED' scope의 최우수 과거 Card만 무작위 1개 선택.
        REJECTED_INCONCLUSIVE 및 EVIDENCE_GAP은 절대 제외(UD-01)!"""

class ProcessStatsAggregator:
    def compute_stats(self, ledger: AppendOnlyLedger, campaign_id: str) -> list[dict[str, Any]]:
        """(route, operator, model_manifest, skill_version, context_mode)별 집계.
        arm당 Card < 30 -> status='INSUFFICIENT'. Stage 4/5/Zone B/OOS 결과는 입력에서 물리 제외(P18)."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **LLM의 Map/슬롯 수정 차단 (`R-20`)**: `DeterministicResearchMap`과 `AdaptiveSlotAllocator`는 LLM 호출을 전혀 수행하지 않으며 LLM 출력으로 셀 상태를 직접 변경하는 API를 두지 않는다.
2. **`CROWDED`/`HAS_REJECTED_SCOPES` 비금지 (`R-25`, `F03`)**: 두 라벨은 Triage 동률 후순위와 중복 안내에만 쓰이며 새 측정/proxy Card 실행을 막지 않는다.
3. **`RANDOM == 1` 고정 (`P1-02`, `D03`)**: 집중도 규칙이 발동해도 `RANDOM` 슬롯은 절대 증가/감소시키지 않고 `OPEN_DISCOVERY` 또는 `R05`만 `+1`한다.
4. **불확실 전략 Reopen Audit 제외 (`UD-01`)**: `REJECTED_INCONCLUSIVE`나 `EVIDENCE_GAP`은 `ReopenAuditor` 후보에서 원천 배제.
5. **Process Stats OOS 오염 방지 (`P18`)**: `ProcessStatsAggregator`는 `zone == ZONE_A` Stage 0–3 기록만 읽는다.

---

## 6. Zero-Question Fallback Decisions
- `concentrated_route`가 집중도 규칙으로 `-1` 될 때 해당 경로가 이미 최소치(`1`)라면 그다음으로 집중도가 높은 가용 경로(`> 1`)에서 `-1`을 차감해 총합 `K=12`를 정확히 보존한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_full_evrl_map.py`
1. `test_suspect_propagation_marks_downstream_verdicts_lessons_atoms_cards`: `INVALID` 재판정 시 하위 전체 `SUSPECT` 전파 확인.
2. `test_adaptive_slots_do_not_adjust_below_30_cards_and_keep_random_fixed`: `card < 30` 무조정 및 집중도 초과 시 `RANDOM == 1` 유지·`OPEN_DISCOVERY` 증가 확인.
3. `test_reopen_auditor_selects_only_refuted_never_inconclusive`: `REJECTED_INCONCLUSIVE` 10건 + `REFUTED` 1건 중 반드시 `REFUTED`만 선택(및 `REFUTED` 없으면 `None`) 검증.
4. `test_scope_verdict_does_not_block_new_measurement_in_same_cell`: 동일 셀 `HAS_REJECTED_SCOPES` 상태에서 신규 측정 Card 정상 진행 확인.
5. `test_process_stats_excludes_zone_b_and_oos_results`: Zone B 이벤트가 프로세스 통계에 포함되지 않음 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_full_evrl_map.py -q
uv run python tools/dev_gate.py --task T3_01
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T3_01` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T3_01` exit `0`, 교차 리뷰어(`agy/Gemini Neon` 또는 `claude/Opus 5.5`) attestation 완료.
