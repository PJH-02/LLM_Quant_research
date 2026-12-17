# Task Spec: T3_04 — WQ W2 Sequential Incremental Benchmark & ROI/Correlation Report

## 1. Header Metadata
- **Task ID**: `T3_04`
- **Phase**: `P3`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T1A_05, T0_07]`
- **Primary Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `06 §8.5–8.6` (`F06`, `D-18`, `V06`) 정본에 따라 **기존 GenomicWQB baseline (`Control`) vs `+Knowledge Seeding (Treatment 1)` vs `+실패/Peer 학습 (Treatment 2)`**의 동등 sim quota·동일 계정·시점 블록 기준 순차 증분 비교 실험 러너와 보고서 생성기를 구현한다.
- **정본 근거**: `05 §7.2 W2`, `06 §8.5–8.6`, `D-18`, `F06`, `V06`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `silos/worldquant/w2_benchmark.py`
  - `silos/worldquant/w2_report.py`
  - `tests/unit/test_wq_w2_benchmark.py`
- **Read-Only References**:
  - `silos/worldquant/w05_baseline.py`
  - `silos/worldquant/w1_seeder.py`
  - `06_attack_engine_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `silos/worldquant/w2_benchmark.py`
```python
@dataclass(frozen=True)
class W2ArmConfig:
    arm_name: Literal["CONTROL_W05", "TREATMENT_1_SEEDING", "TREATMENT_2_LEARNING", "RANDOM_GRAMMAR_DIAG"]
    account_alias: str
    region: str
    universe: str
    delay: int
    sim_quota_budget: int
    cli_call_budget: int
    time_block_id: str

@dataclass(frozen=True)
class W2ArmMetrics:
    arm_name: str
    sims_executed: int
    submittable_count: int
    eligible_per_sim: float
    distinct_families: int
    corr_blocked_ratio: float
    cli_calls_used: int
    eligible_per_cli_call: float
    realized_reward_usd: float | None     # 실수령 보상이 없으면 None (ROI 산출 금지!)
    roi_reported: float | None

class W2BenchmarkRunner:
    def __init__(self, zone_c_ledger: AppendOnlyLedger) -> None: ...
    def validate_fair_block(self, control: W2ArmConfig, treatment: W2ArmConfig) -> None:
        """region, universe, delay, sim_quota_budget 불일치 시 PolicyViolationError."""
    def compute_arm_metrics(self, arm: W2ArmConfig, outcomes: list[WQSimOutcome], *, realized_reward_usd: float | None = None, cli_calls_used: int = 0) -> W2ArmMetrics: ...
```

### 4.2 `silos/worldquant/w2_report.py`
```python
def render_w2_comparison_report(arms: list[W2ArmMetrics], *, confounding_notes: list[str], out_path: Path) -> str:
    """eligible/sim, distinct_families, CORR_BLOCKED 비율, reward(실수령 없으면 N/A) 비교표 생성.
    V06 준수: Own 증거로 표기하지 않고 실수령 전 ROI 주장을 금지한다."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **실수령 보상 없으면 ROI 금지 (`06 §8.5`)**: `realized_reward_usd is None` 또는 `<= 0` 미수령 상태일 때 `roi_reported`는 반드시 `None`으로 두고 `"예상 보상"`을 ROI로 계산하지 않는다.
2. **Confounding 기록 강제 (`06 §8.5`)**: 계정의 제출 풀이 바뀌어 이후 correlation 결과가 달라질 수 있으므로 `time_block_id`와 수동 제출 전/후 구분을 `confounding_notes`에 강제 기록한다.
3. **공정 비교 강제**: `region`, `universe`, `delay`, `sim_quota_budget`이 다른 arm 간 비교 시 `validate_fair_block`이 차단한다.
4. **WQ ≠ Own 격리 (`V06`)**: 보고서에 `"WQ_COMMERCIAL_ONLY_NOT_OWN_OOS"` 라벨을 명시한다.

---

## 6. Zero-Question Fallback Decisions
- `RANDOM_GRAMMAR_DIAG`는 단독 비교 대상이 아닌 소량 진단 대조군으로만 보고서 별도 섹션에 분리 표기한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_wq_w2_benchmark.py`
1. `test_roi_is_none_when_realized_reward_missing`: `realized_reward_usd=None`일 때 `roi_reported is None` 검증.
2. `test_fair_block_rejects_mismatched_region_or_quota`: 다른 `region` 또는 다른 `sim_quota_budget` 비교 시도 시 `PolicyViolationError`.
3. `test_w2_metrics_compute_eligible_per_sim_and_corr_blocked_ratio`: 모의 시뮬 결과 집합에서 지표 계산 및 리포트 렌더링 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_wq_w2_benchmark.py -q
uv run python tools/dev_gate.py --task T3_04
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T3_04` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 3개 `owned_paths` 완성, `dev_gate.py --task T3_04` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.
