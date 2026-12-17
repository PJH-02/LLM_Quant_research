# Task Spec: T1B_06 — Cashflow-Adjusted NAV (`T04`), Cost Models (`T01`/`T05`), HAC (`T02`), Ablation (`T03`), Same-Spec Placebo (`F01`) & MVS

## 1. Header Metadata
- **Task ID**: `T1B_06`
- **Phase**: `P1B`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1B_01]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: Own 연구 평가 엔진의 통계·경제성·회계 핵심 연산기를 구축한다:
  - 외부 현금흐름(입출금)을 제거한 시간가중 성과지수 $I_t = \prod_{s \le t}(1 + r_s)$ 기반 CAGR/MaxDD/Calmar/Sharpe (`T04`)
  - 실행 방식별 비관 비용(`T05`: taker/maker/multi-leg/carry)과 동일 기간·동일 자본 기준 비용 비교·손익분기 $c^*$ (`T01`)
  - 보유기간→관측빈도 환산 + ACF 기반 HAC lag 설정 (`T02`) & 변수 제거+재추정 우선 Ablation (`T03`)
  - 적용 가능성 검사 내장 Same-Spec Placebo (`F01`, 서술 진단 전용) & Stage 1–3 Minimum Verification Set (`MVS`) & Batch vs Streaming Warmup Parity (`05 §5`).
- **정본 근거**: `03 §2.1, §3, §3.1`, `05 §5`, `09 §3.4–3.5`, `T01`~`T05`, `F01`, **사용자 확정 Q3**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/statistics/__init__.py`
  - `evaluation/statistics/nav_accounting.py`
  - `evaluation/statistics/cost_models.py`
  - `evaluation/statistics/hac_ablation.py`
  - `evaluation/statistics/same_spec_placebo.py`
  - `evaluation/statistics/mvs.py`
  - `evaluation/parity/__init__.py`
  - `evaluation/parity/batch_stream.py`
  - `tests/unit/test_own_statistics.py`
- **Read-Only References**:
  - `adapters/crypto_legacy/bt_bridge.py`
  - `silos/crypto/factsheet.yaml`
  - `03_defense_engine_v4_3_1.md`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `evaluation/statistics/nav_accounting.py` (`T04`)
```python
@dataclass(frozen=True)
class NAVMetrics:
    period_start: str
    period_end: str
    capital_base: Literal["NAV", "INVESTED_CAPITAL"]
    leverage: float
    total_return: float
    cagr: float | None           # 짧은 표본(예: <30일) 경고 플래그 병기
    max_drawdown: float          # 음수 또는 0.0; 성과지수 I_t 기준
    calmar: float | None         # max_dd == 0 또는 비양수 NAV 시 None (N/A)
    sharpe_annualized: float | None
    sortino_annualized: float | None
    es_95: float
    var_95: float
    max_recovery_bars: int
    unrecovered_at_end: bool
    short_sample_warning: bool

def compute_cashflow_adjusted_returns(nav_series: np.ndarray, external_cashflows: np.ndarray) -> np.ndarray:
    """r_t = (NAV_t - NAV_{t-1} - external_cashflow_t) / NAV_{t-1} (NAV_{t-1} <= 0 시 예외/무효)."""

def compute_performance_index(returns: np.ndarray) -> np.ndarray:
    """I_0 = 1.0, I_t = prod_{s<=t} (1 + r_s)."""

def compute_nav_metrics(nav_series: np.ndarray, external_cashflows: np.ndarray, *, periods_per_year: float, period_start: str, period_end: str, capital_base: Literal["NAV", "INVESTED_CAPITAL"] = "NAV", leverage: float = 1.0) -> NAVMetrics: ...
```

### 4.2 `evaluation/statistics/cost_models.py` (`T01`, `T05`, Q3)
```python
@dataclass(frozen=True)
class CostFeasibilityResult:
    method: str
    order_type: Literal["TAKER", "MAKER", "MULTI_LEG", "CARRY"]
    capital_base: Literal["NAV", "INVESTED_CAPITAL"]
    expected_gross_pnl_ratio: float | None
    turnover_notional_ratio: float | None
    pessimistic_cost_ratio: float | None
    base_cost_ratio: float | None
    zero_fee_info_ratio: float | None      # 정보성 참고 열 전용
    c_star_one_way_bp: float | None        # sum(r_gross) / sum(|dw|_1)
    feasible_under_pessimistic: bool | None
    blocked_reason: str | None             # MAKER 미지원 시 BLOCKED_CAPABILITY

def compute_pessimistic_cost_and_c_star(gross_returns: np.ndarray, turnover_one_way: np.ndarray, *, order_type: str, factsheet: dict[str, Any], tick_bp: float, carry_cost_ratio: float = 0.0, maker_capability: bool = False) -> CostFeasibilityResult: ...
```

### 4.3 `evaluation/statistics/hac_ablation.py` (`T02`, `T03`)
```python
def compute_hac_lag(holding_period_minutes: float, obs_freq_minutes: float, acf_values: np.ndarray | None = None, *, acf_cutoff: float = 0.1) -> int:
    """T02: 보유기간을 관측 빈도 단위로 환산한 중첩 길이 L = ceil(holding/obs_freq) - 1에서 출발해
    실제 ACF가 acf_cutoff 이상 유의하게 유지되는 최대 lag와 max()로 결정. WQ에는 미적용."""

def run_feature_ablation(fit_and_eval_fn: Callable[[list[str]], float], full_features: list[str]) -> dict[str, dict[str, float]]:
    """T03: 각 변수 제거 후 재추정(re-estimation)한 delta metric 계산 (우선 방식).
    noise_replace는 선택 진단으로 분리."""
```

### 4.4 `evaluation/statistics/same_spec_placebo.py` (`F01`, `09 §3.5`)
```python
@dataclass(frozen=True)
class PlaceboDiagnosticResult:
    status: Literal["APPLICABLE", "NOT_APPLICABLE"]
    not_applicable_reason: str | None
    real_sharpe: float | None
    placebo_mean: float | None
    placebo_p95: float | None
    empirical_p_descriptive: float | None   # 서술적 경고 전용, 승격/FDR 추정 금지
    draws: int

def run_same_spec_placebo(positions: np.ndarray, forward_returns: np.ndarray, *, endogenous_position: bool, unsynced_multileg: bool, is_cross_sectional: bool = False, lookback_bars: int = 1, horizon_bars: int = 1, draws: int = 50, seed: int = 42) -> PlaceboDiagnosticResult: ...
```

### 4.5 `evaluation/statistics/mvs.py` & `evaluation/parity/batch_stream.py`
- `run_mvs_bundle(...)`: Stage 1–3 MVS 일괄 실행 (`PIT/clock` + `next execution` + `pessimistic cost` + `c*` + `same-spec placebo` + `yearly & stress episode table` + `NAV metrics` + `chronological folds`) + Trigger 검사(`튜닝>=1 -> plateau`, `입력>=2 -> ablation`, `A2 -> half-life/CUSUM`, `A3 -> date-cluster IC`, `중첩 -> HAC`).
- `check_batch_vs_streaming_parity(batch_fn, step_fn, bars, warmup_bars, atol=1e-9) -> dict`: 배치 vs 스트리밍 워밍업·재시작 일치 검증(`05 §5`).

---

## 5. Behavioral Invariants & Edge Cases
1. **입출금 불변성 (`T04`)**: 외부 입출금이 들어와도 전략 수익률 $r_t$와 성과지수 $I_t$ 기반 `CAGR`, `MaxDD`, `Calmar`가 정확히 불변이어야 한다(원시 NAV만 쓰면 오작동하는 버그 방지).
2. **비관 비용 Primary (`Q3`, `T05`)**: `order_type="MAKER"`이고 `maker_capability=False`이면 `CostFeasibilityResult.blocked_reason = "BLOCKED_CAPABILITY"`. `zero_fee_info_ratio`는 절대 primary pass 판정에 사용하지 않는다.
3. **Placebo 적용 가능성 (`F01`)**: `endogenous_position=True` (손절/트레일링/PnL 기반 사이징) 또는 `unsynced_multileg=True`이면 `status="NOT_APPLICABLE"` 반환.
4. **무한 Calmar 금지 (`03 §3`)**: `max_drawdown == 0.0` 또는 비양수 NAV 시 `calmar = None` (`N/A`), `0`으로 나누기 방지.
5. **표본 불균형/짧은 표본**: `n_bars`가 30일 미만이면 `short_sample_warning=True` 강제.

---

## 6. Zero-Question Fallback Decisions
- `es_95` / `var_95`는 손실 꼬리 하위 5% 기준(음수 부호, historical quantile, 방법 `"historical_5pct"`)으로 통일 명기한다.
- `c_star_one_way_bp` 계산 시 총 회전율 `sum(|dw|_1) <= 1e-12`이면 `None` 반환.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_own_statistics.py`
1. `test_nav_metrics_invariant_to_external_cashflows`: 동일 전략 수익률에 대형 입금/출금 이벤트를 추가해도 `I_t`, `MaxDD`, `Calmar`, `CAGR`이 소수점 1e-10 이내 동일함 검증.
2. `test_zero_drawdown_returns_none_calmar`: 손실 없는 직선 수익 시 `calmar is None`.
3. `test_cost_model_uses_pessimistic_primary_and_blocks_maker`: `perp:stress/robust_1`이 primary 적용되고 `MAKER` 요청 시 `BLOCKED_CAPABILITY` 반환.
4. `test_hac_lag_uses_obs_freq_conversion_and_acf`: 보유 4시간, 1시간봉 → 최소 lag ≥ 3; ACF 잔존 시 확장 확인.
5. `test_ablation_reestimates_after_variable_removal`: 제거 후 재추정 콜백 호출 횟수 검증.
6. `test_placebo_returns_not_applicable_for_endogenous_stops`: `endogenous_position=True` 시 `NOT_APPLICABLE` 반환.
7. `test_batch_vs_streaming_parity`: `batch_fn`과 `step_fn` 일치 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_own_statistics.py -q
uv run python tools/dev_gate.py --task T1B_06
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1B_06` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 9개 `owned_paths` 완성, `dev_gate.py --task T1B_06` exit `0`, 교차 리뷰어(`agy/Gemini Neon` 또는 `claude/Opus 5.5`) attestation 완료.
