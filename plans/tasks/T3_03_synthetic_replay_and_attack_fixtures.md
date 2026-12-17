# Task Spec: T3_03 — Full-Pipeline Synthetic Replay (`PIPELINE_SMOKE_TEST`) & 6 Attack Capability Fixtures

## 1. Header Metadata
- **Task ID**: `T3_03`
- **Phase**: `P3`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1B_09, T2_04]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `true`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `09 §3.5b [E1 T06]` 및 `11 §13 [E1 P1-04]`에 따라 (1) 합성 Null(변동성 군집·fat tail·공통 요인 보존)과 합성 양성(약한 선형·비선형·비대칭·조건부 알파) DGP 생성기(`dgp.py`), (2) 관측→EDA→Card→Triage→Stage 0–3→선택 규칙→합성 hold-out까지 전 절차를 검증하는 **`full_pipeline_replay.py`**(`1~2회 = PIPELINE_SMOKE_TEST`), (3) **`11 §13` 6종 Attack Capability Fixture**를 구현한다.
- **정본 근거**: `06 §6`, `09 §0, §3.5b, §6 [F01·T06·P1-04]`, `11 §13`, `P14`, `T06`, `P1-04`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/synthetic/__init__.py`
  - `evaluation/synthetic/dgp.py`
  - `evaluation/synthetic/full_pipeline_replay.py`
  - `tests/attack_fixtures/` (`__init__.py`, `test_attack_capabilities.py`)
  - `tests/pipeline/test_synthetic_replay.py`
- **Read-Only References**:
  - `research/cycle/controller.py`
  - `06_attack_engine_v4_3_1.md`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`
  - `11_prompt_and_research_harness_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `evaluation/synthetic/dgp.py`
```python
def generate_null_garch_factor_panel(*, n_symbols: int = 12, n_bars: int = 2000, seed: int = 101) -> pl.DataFrame:
    """실제 자산명(BTCUSDT 등) 사용 금지 -> SYNTH_001..SYNTH_012, 가상 날짜(1900-01-01~ 또는 index ms) 사용.
    변동성 군집(GARCH) + t(5) fat tail + 공통 요인 + 구조 변화 포함 순수 Null DGP."""

def generate_positive_fixtures(*, seed: int = 202) -> dict[str, pl.DataFrame]:
    """약한 조건부 신호, horizon별 방향 반전, 2x2 조건부 상호작용, 신규 증분 피처 등 양성 합성 데이터셋."""
```

### 4.2 `evaluation/synthetic/full_pipeline_replay.py` (`T06`)
```python
@dataclass(frozen=True)
class ReplayReport:
    n_runs: int
    classification: Literal["PIPELINE_SMOKE_TEST", "REPEATED_FALSE_DISCOVERY_EXPERIMENT"]
    estimated_fdr: float | None     # n_runs <= 2 이면 반드시 None (추정 주장 금지!)
    leakage_detected_count: int
    ledger_complete: bool
    caveat_notice: str

def run_full_pipeline_replay(*, n_runs: int = 2, dgp_mode: Literal["null", "positive"] = "null", seed: int = 42, tmp_root: Path) -> ReplayReport:
    """T06 강제:
    - n_runs <= 2 -> classification='PIPELINE_SMOKE_TEST', estimated_fdr=None (절대 오발견률 숫자 미생성!)
    - n_runs >= 20 -> REPEATED_FALSE_DISCOVERY_EXPERIMENT."""
```

### 4.3 `tests/attack_fixtures/test_attack_capabilities.py` (`P1-04`, `11 §13`)
6종 선택 능력 픽스처:
1. `test_cap_01_detect_weak_conditional_signal`: 약한 조건부 신호 탐지 여부.
2. `test_cap_02_detect_horizon_direction_flip`: 단기 반전·중기 추세 등 horizon별 방향 전환 식별.
3. `test_cap_03_design_conflict_resolving_experiment`: 두 상충 연구자 가설을 가르는 판별 실험 설계 검증.
4. `test_cap_04_detect_regime_only_effect`: 특정 레짐에서만 존재하는 조건부 효과(`2×2` contrast) 탐지.
5. `test_cap_05_identify_incremental_data_value`: 신규 데이터의 기존 데이터 대비 증분 정보(`DATA_OPPORTUNITY`) 식별.
6. `test_cap_06_recognize_economically_equivalent_expressions`: 표현식만 다른 두 전략의 경제적 동치성(같은 메커니즘·유사 포지션 상관/태그) 식별.

---

## 5. Behavioral Invariants & Edge Cases
1. **`T06` 해석 왜곡 금지**: `n_runs <= 2` 실행에서 어떤 경로로도 `estimated_fdr` 숫자를 채우거나 `"FDR verified"` 같은 문구를 출력하지 않는다. 무조건 `PIPELINE_SMOKE_TEST` 분류와 `estimated_fdr = None`.
2. **실자산명·실날짜 오염 금지 (`09 §3.5b`)**: 합성 데이터에는 절대 `BTCUSDT`, `ETHUSDT`나 `2020~2026` 실제 거래일 문자열을 붙이지 않는다.
3. **고정 전략 Placebo와 선택 편향 대조 (`F01`, `09 §6`)**: 노이즈 데이터에서 선택된 winner가 same-spec placebo를 통과하더라도 full-pipeline replay가 선택 절차의 노이즈 취약성을 분리 보고함을 확인한다.
4. **수익성 미증명 명시**: `ReplayReport.caveat_notice`에 `"Synthetic replay/fixture pass does NOT prove live market profitability or actual FDR"`를 고정 포함한다.

---

## 6. Zero-Question Fallback Decisions
- Full-pipeline replay는 CI 속도 및 16GB RAM 제약을 고려해 `n_runs=1` 또는 `n_runs=2` smoke test를 기본 실행하며, Mock CLI가 절차(관측→EDA→Card→Triage→테스트)를 실제로 완주하도록 구성한다.

---

## 7. Required Tests (TDD First)
- `tests/attack_fixtures/test_attack_capabilities.py` (6종 전부)
- `tests/pipeline/test_synthetic_replay.py`:
  1. `test_smoke_replay_1_to_2_runs_classified_as_smoke_test_with_none_fdr`
  2. `test_synthetic_data_has_no_real_asset_names_or_dates`
  3. `test_null_winner_passes_same_spec_placebo_while_replay_flags_selection_bias`

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/attack_fixtures tests/pipeline/test_synthetic_replay.py -q
uv run python tools/dev_gate.py --task T3_03
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T3_03` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 5개 `owned_paths` 경로 완성, `dev_gate.py --task T3_03` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.
