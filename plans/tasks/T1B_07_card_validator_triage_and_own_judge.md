# Task Spec: T1B_07 — Card Validator, P0-07 5-Class Triage, Spec Lock & Own Judge

## 1. Header Metadata
- **Task ID**: `T1B_07`
- **Phase**: `P1B`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1B_02, T1B_03, T1B_06]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `09 §3.2, §3.4, §3.6`과 `03 §2, §6.1–6.2`를 집행하는 **Hypothesis Card 검증기(`card_validator.py`)**, 점수 합산이 제거된 **P0-07 5분류 결정론 Triage(`triage.py`: `HARD_BLOCK | READY | PROBE_REQUIRED | REPLICATION | DEFERRED` + Random/Disagreement Audit)**, **`root_id`당 최대 2회 Refinement 강제기(`registration.py`)**, Stage 0–3 **Own Judge(`own_judge.py`)**, 및 **Crypto EVRL-Lite 첫 캠페인 Mandate(`policies/mandates/crypto_evrl_lite_c1.yaml`)**를 구현한다.
- **정본 근거**: `03 §2, §6.1–6.2`, `09 §3.2, §3.4, §3.6`, `UD-01`, `P0-07`, `D-13`, `F03`, `F04`, `R-18`, `R-19`, `R-20`, `R-29`, `R-30`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `research/hypothesis/__init__.py`
  - `research/hypothesis/card_validator.py`
  - `research/hypothesis/triage.py`
  - `research/hypothesis/registration.py`
  - `evaluation/own_judge.py`
  - `policies/mandates/crypto_evrl_lite_c1.yaml`
  - `tests/unit/test_triage_and_own_judge.py`
- **Read-Only References**:
  - `evaluation/statistics/mvs.py`
  - `03_defense_engine_v4_3_1.md`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/mandates/crypto_evrl_lite_c1.yaml`
- **Silo**: `CR`, **Lanes**: `[L1, L2]`, **Focus**: `>=1h` 방향성, 횡단면(`A3`), 펀딩 캐리(`A2`, `MultiLegPolicy`).
- **Windows (Q6)**: Discovery `2020-01-01..2021-12-31`, IS `2022-01-01..2024-12-31` (OOS `2025+` 비허용).
- **Thresholds (사전등록)**: Stage 3 primary = `perp:stress/robust_1`, `min_net_calmar: 2.0` OR `min_net_sharpe: 1.0`, `max_drawdown_abs: 0.25`, `max_refinements_per_root: 2`, `max_eda_per_question: 3`, `batch_k: 12`, `ready_execute_m: 6`.

### 4.2 `research/hypothesis/card_validator.py`
```python
def validate_hypothesis_card(card: HypothesisCard) -> tuple[bool, list[str]]:
    """09 §3.2 규칙:
    - minimal_trade_representation, falsification, cost_feasibility(basis, provenance), auxiliary_predictions status 필수.
    - mechanism_claim == 'UNRESOLVED' -> 통과 허용 (빈 mechanism 가능, 단 비메커니즘 경쟁설명 >= 1 필수).
    - mechanism_claim == 'SPECIFIC' -> 경쟁설명 >= 2 (비메커니즘 포함).
    - 실패 시 INVALID_CARD 사유 반환 (생성 시도로 계수, N_hypothesis 비계수)."""
```

### 4.3 `research/hypothesis/triage.py` (`P0-07`, `F03`, `F04`, `R-19`)
```python
@dataclass(frozen=True)
class TriageDecision:
    card_id: str
    triage_class: TriageClass
    next_lifecycle_state: OwnLifecycleState
    reason: str
    estimated_validation_cost: float
    is_exact_duplicate: bool
    is_random_audit_selected: bool = False
    is_disagreement_audit_selected: bool = False

class DeterministicTriageEngine:
    def __init__(self, factsheet: dict[str, Any], ledger: AppendOnlyLedger) -> None: ...
    def triage_batch(
        self,
        cards: list[HypothesisCard],
        *,
        mandate: ResearchMandate,
        reviewer_comments: dict[str, dict[str, Any]] | None = None,
        m_limit: int = 6,
        seed: int = 42,
    ) -> list[TriageDecision]:
        """09 §3.4 고정 순서:
        1. 스키마 검증
        2. HARD_BLOCK (PIT/데이터 부족 -> BLOCKED_DATA; 실행 capability/지연경쟁 R-19/객관적 비용 하한 위반 -> BLOCKED_EXECUTION)
        3. 비용 타당성 진단 (soft, T01/F04 유형별: ALWAYS_ON vs EVENT vs A3 vs Carry vs L3)
        4. EXACT_DUPLICATE (canonical spec hash + 평가 계약 일치 & replication=False -> cache hit)
        5. 경량 5분류 (HARD_BLOCK | READY | PROBE_REQUIRED | REPLICATION | DEFERRED) — 점수 합산 없음!
        6. READY/REPLICATION 선별: 낮은 검증비용 -> 높은 데이터 준비도 -> 경로 다양성 순 M개 (CROWDED 동률 시 후순위)
        7. Random Audit 1개 (균등 추출, 선택확률 기록) + Disagreement Audit 1개."""
```

### 4.4 `research/hypothesis/registration.py` (`D-13`, `09 §3.6`)
```python
class RefinementLimitExceededError(PolicyViolationError): ...

def register_and_lock_spec(card: HypothesisCard, *, mandate: ResearchMandate, ledger: AppendOnlyLedger, is_refinement: bool = False) -> tuple[str, str]:
    """root_id 단위 Stage 1-2 refinement 횟수 조회(Card version 재생성 우회 차단!).
    >= 2회이면 RefinementLimitExceededError 발생.
    통과 시 spec_hash 및 lock 레코드 원장 등록 후 (spec_hash, lock_id) 반환."""
```

### 4.5 `evaluation/own_judge.py` (`UD-01`, `03 §6.1–6.2`)
```python
class OwnStage0To3Judge:
    def evaluate(
        self,
        *,
        card: HypothesisCard,
        stage: int,
        mvs_result: dict[str, Any],
        cost_result: CostFeasibilityResult,
        nav_metrics: NAVMetrics,
        leakage_passed: bool,
        mandate: ResearchMandate,
    ) -> VerdictRecord:
        """결정론 판정:
        - leakage_passed == False or accounting error -> INVALID
        - 비용 누락 -> Stage 3 통과 불가 (INVALID 또는 REJECT)
        - Stage 0-2 기준 충족 -> VALID + SUPPORTED_IN_SCOPE + ADVANCE
        - Stage 3 기준 충족 (비관 비용 primary, MaxDD/Calmar/Sharpe) -> VALID + SUPPORTED_IN_SCOPE + ADVANCE (다음 상태: IS_EVALUATED -> FREEZE_PENDING)
        - 사전등록 반증 조건 충족(CI 상한 < 최소 효과 등 충분 증거) -> VALID + REFUTED_IN_SCOPE + REJECT
        - 경제 기준 미달 또는 표본 부족 -> VALID + INCONCLUSIVE + REJECT [ECONOMIC_THRESHOLD_NOT_MET / INSUFFICIENT_EVIDENCE] (보존 큐 없음!)"""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **점수 합산 Triage 폐기 (`P0-07`, `R-30`)**: `0~2점` 합산이나 LLM 자기평가 점수를 선별 기준으로 쓰는 코드가 존재해서는 안 된다. LLM 리뷰어 코멘트는 오직 Code-to-Claim 실현 가능성과 Disagreement Audit 트리거에만 쓴다.
2. **유형별 비용 진단 차별화 (`F04`, `T01`)**: `CONDITIONAL_STRESS`/`EVENT_WINDOW`나 `A2 Carry` 후보가 `ALWAYS_ON` 무조건부 `Cost-to-Move` 비율 때문에 `HARD_BLOCK` 되거나 탈락하지 않아야 한다. 객관적 비용 하한 위반(예: 0bp taker 수수료 가정)만 `HARD_BLOCK`.
3. **`root_id` Refinement 상한 우회 차단 (`D-13`, `H03`)**: `card.version`을 1→2→3으로 올려 새로 등록해도 `root_id`가 같으면 원장 조회 카운트가 누적되어 3번째 시도에서 반드시 차단된다.
4. **`UD-01` 불확실 전략 보존 금지**: `INCONCLUSIVE + REJECT` 및 `DEFERRED` 판정 시 어떠한 대기 큐나 재활성화 테이블에도 삽입하지 않고, 시행·기각 사유·노출만 원장에 기록한다.

---

## 6. Zero-Question Fallback Decisions
- `Disagreement Audit` 판단 기준: Reviewer 코멘트가 `feasible=False`인데 결정론 분류가 `READY`이거나, 반대로 Reviewer가 `feasible=True`인데 결정론이 `PROBE_REQUIRED`/`DEFERRED`로 분류된 첫 1건을 선택한다(해당 건 없으면 생략).

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_triage_and_own_judge.py`
1. `test_card_validator_allows_unresolved_mechanism_but_blocks_missing_falsifier`: `UNRESOLVED` 통과, `falsification` 누락 시 거부 확인.
2. `test_triage_5_class_without_score_summing_and_latency_blocked`: `0~2` 합산 없이 5분류 동작, 뉴스 0.1초 지연경쟁 카드 `BLOCKED_EXECUTION(R-19)` 확인.
3. `test_triage_carry_and_event_not_blocked_by_unconditional_cost_to_move`: Carry(`A2`)·Event(`EVENT_WINDOW`) 카드가 `READY`/`PROBE_REQUIRED`로 정상 통과.
4. `test_refinement_cap_blocks_third_attempt_even_with_new_card_version`: `root_id` 공유 `version=3` 등록 시도 시 `RefinementLimitExceededError` 발생.
5. `test_own_judge_distinguishes_inconclusive_reject_from_refuted`: 기준 미달 → `INCONCLUSIVE + REJECT`, 반증 CI 충족 → `REFUTED_IN_SCOPE + REJECT`, 비용 누락 Stage 3 통과 불가 검증.
6. `test_deferred_and_rejected_create_no_preservation_queue`: 큐 미생성(`UD-01`) 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_triage_and_own_judge.py -q
uv run python tools/dev_gate.py --task T1B_07
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1B_07` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 7개 `owned_paths` 완성, `dev_gate.py --task T1B_07` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.
