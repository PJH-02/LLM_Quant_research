# Task Spec: T1B_04 — Deterministic Fixed Monitoring & Bounded Cross-EDA Sub-Loop

## 1. Header Metadata
- **Task ID**: `T1B_04`
- **Phase**: `P1B`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1B_01, T1B_02]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `09 §3.1` 결정론적 **Fixed Monitoring 패널 (P1~P10)**, `06 §4.1` 3대 Cross-EDA 연산(`extract_state`, `scan_response`, `compare_relationship` + 상호작용 주장 시 `2×2 Conditional Contrast` 및 4종 비교), 그리고 `09 §3.1b` / `11 §6`의 **Bounded Exploratory EDA Sub-Loop**(`EDARequest` 검증기, 질문당 최대 3회 상한, 해석당 1회 요청, 모든 승인/거부/실패 쿼리 `eda_queries` + `exposures` 기록)을 구현한다.
- **정본 근거**: `06 §4.1`, `09 §3.1, §3.1b, §6 [F02]`, `11 §6`, `D-14`, `F02`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `research/observation/__init__.py`
  - `research/observation/fixed_panels.py`
  - `research/observation/cross_eda.py`
  - `research/observation/eda_runner.py`
  - `policies/observation_panels.yaml`
  - `tests/unit/test_observation_eda.py`
- **Read-Only References**:
  - `adapters/crypto_legacy/data_bridge.py`
  - `06_attack_engine_v4_3_1.md`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/observation_panels.yaml`
- `09 §3.1` Crypto P1~P10 패널 정의: `P1_session_clock`, `P2_cross_sectional_dispersion`, `P3_corr_beta_break`, `P4_missing_response`, `P5_funding_oi_extreme`, `P6_liquidation_proxy`, `P7_vol_regime_transition`, `P8_unconditional_cost_to_move`(soft 진단 전용 표시), `P9_lead_lag`, `P10_listing_delisting`.
- 각각 `name, instruments, transform, window, statistic, notable_rule(top_k_abs_z=3)` 포함.

### 4.2 `research/observation/fixed_panels.py`
```python
@dataclass(frozen=True)
class ObservationRecord:
    query_id: str
    panel_id: str
    is_notable: bool
    z_score: float | None
    evaluated_cells: int
    visible_cells: int
    selection_rule: str
    payload: dict[str, Any]

def run_fixed_monitoring(data_bridge: CryptoLegacyDataBridge, panels_yaml: Path, *, start_utc: str, end_utc: str, ledger: LedgerProtocol) -> list[ObservationRecord]:
    """LLM 호출 0회 결정론적 Fixed Monitoring 실행 및 eda_queries / exposures 기록."""
```

### 4.3 `research/observation/cross_eda.py`
```python
ALLOWED_OPERATIONS: frozenset[str] = frozenset({"extract_state", "scan_response", "compare_relationship"})
ALLOWED_STATISTICS: frozenset[str] = frozenset({"mean_return", "median_return", "t_stat_hac", "hit_rate", "rank_ic", "dispersion", "quantile_spread", "cond_2x2_contrast"})

def extract_state(bars: pl.DataFrame, *, variable: str, conditions: list[str]) -> pl.DataFrame: ...
def scan_response(state_df: pl.DataFrame, *, target_col: str, horizon_bars: int, is_interaction_claim: bool = False) -> dict[str, Any]:
    """is_interaction_claim == True이면 반드시 2x2 Conditional Contrast:
    delta_interaction = (mu_11 - mu_01) - (mu_10 - mu_00) 및 4종 비교(No Signal, X-only, Z-only, X|Z) 출력."""
def compare_relationship(bars_a: pl.DataFrame, bars_b: pl.DataFrame, *, window_bars: int, max_lag: int) -> dict[str, Any]: ...
```

### 4.4 `research/observation/eda_runner.py`
```python
class EDABoundExceededError(PolicyViolationError): ...

class BoundedEDARunner:
    def __init__(self, data_bridge: CryptoLegacyDataBridge, budget_mgr: BudgetManager, ledger: LedgerProtocol, *, max_eda_per_question: int = 3) -> None: ...
    def validate_request(self, req: EDARequest, *, mandate: ResearchMandate, current_question_attempts: int) -> tuple[bool, str]:
        """Controller 검증:
        1. zone in {DISCOVERY, ADAPTIVE_DEV, RECENT_OBS} (Zone B/2025+ 거부)
        2. window in mandate.allowed_windows
        3. operation in ALLOWED_OPERATIONS & statistic in ALLOWED_STATISTICS (임의 Python/SQL 금지)
        4. current_question_attempts < max_eda_per_question (기본 3)
        5. expected_evaluated_cells <= 남은 Search 예산
        6. time_alignment (event <= available <= decision < execution) 검증
        거부된 요청도 eda_requests + eda_queries에 rejection_reason과 함께 반드시 기록!"""
    def execute_request(self, req: EDARequest, *, mandate: ResearchMandate, current_question_attempts: int) -> dict[str, Any]: ...
```

---

## 5. Behavioral Invariants & Edge Cases
1. **임의 Python/SQL 실행 금지 (`09 §3.1b`)**: `EDARequest`는 오직 `extract_state | scan_response | compare_relationship` 3연산과 화이트리스트 통계량만 허용한다.
2. **거부·실패 쿼리도 전수 기록 (`09 §6 [F02]`)**: 허용 구간(`2025+` 또는 mandate 밖) 위반, 상한 초과(4번째 EDA 요청), Search 예산 부족 등으로 거부된 `EDARequest`도 `eda_queries`와 `trials`에 남긴다.
3. **패널 밖 탐색 허용 (`F02`)**: `observation_panels.yaml`에 없는 새로운 변수/쌍 조합이라도 허용 구간·허용 연산·예산 내이면 정상 실행한다.
4. **탐색 노출 기록**: Fixed Monitoring과 Exploratory EDA가 사용한 `(dataset_version, instrument_set_hash, month_bucket, zone, source_kind)`를 `exposures`에 기록한다.
5. **Notable 선택도 탐색**: Fixed Monitoring은 `evaluated_cells = 패널×종목×창`과 `visible_cells = notable 수`, `selection_rule = "top_k_abs_z(3)"`를 빠짐없이 기록한다.

---

## 6. Zero-Question Fallback Decisions
- `P5_funding_oi_extreme`·`P10_listing_delisting` 중 합성 테스트나 일부 기간에 OI 컬럼이 없으면 크래시 대신 해당 패널만 `DATA_UNAVAILABLE_IN_PERIOD` 상태로 마킹하고 나머지 패널은 정상 실행한다.
- 동일 질문에서 임계값만 바꾼 재요청도 별도 `attempt`로 계수되어 `max_eda_per_question=3` 카운트에 합산된다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_observation_eda.py`
1. `test_fixed_panels_run_and_record_evaluated_visible_cells`: P1~P10 실행 후 `evaluated_cells >= visible_cells` 및 `selection_rule` 기록 확인.
2. `test_exploratory_eda_outside_panel_succeeds_within_window`: 패널에 없는 신규 조합 쿼리가 허용 Discovery 창에서 정상 실행됨을 확인.
3. `test_eda_outside_mandate_window_or_2025_rejected_and_logged`: `2025-01-01` 포함 요청 시 거부 + 거부 사실이 `eda_queries`에 기록됨 검증.
4. `test_eda_stops_at_max_3_per_question`: 동일 `question_id` 4번째 요청 시 `EDABoundExceededError` 거부 확인.
5. `test_interaction_claim_outputs_2x2_contrast_and_4_baselines`: `is_interaction_claim=True` 시 `delta_interaction` 및 4종 비교(`No Signal`, `X-only`, `Z-only`, `X|Z`) 반환 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_observation_eda.py -q
uv run python tools/dev_gate.py --task T1B_04
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1B_04` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T1B_04` exit `0`, 교차 리뷰어(`agy/Gemini Neon` 또는 `claude/Opus 5.5`) attestation 발급.
