# Task Spec: T1B_08 — EVRL-Lite Cycle Controller (`ORIENT -> UPDATE`), K=12 Fixed Slots & CLI

## 1. Header Metadata
- **Task ID**: `T1B_08`
- **Phase**: `P1B`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1B_04, T1B_05, T1B_07]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `09 §2, §3.3, §4.1, §4.7` 정본의 10단계 실행 루프(`1 ORIENT → 2 OBSERVE-FIXED → 3 OBSERVE-EXPLORE → 4 GENERATE → 5 TRIAGE → 6 REGISTER → 7 IMPLEMENT → 8 TEST(IS) → 9 AUTOPSY → 10 UPDATE`)를 조율하는 **결정론 `CycleController`**, **EVRL-Lite K=12 고정 슬롯 할당기**, **대칭 Autopsy/Lesson 추출기**, 및 **CLI 엔트리포인트**를 구현한다.
- **정본 근거**: `05 §7.3 O1`, `09 §1–5`, `11 §4, §6`, `UD-01`, `D-21`, `P1-02`, `P1-03`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `research/cycle/__init__.py`
  - `research/cycle/controller.py`
  - `research/cycle/slot_allocator.py`
  - `research/cycle/autopsy.py`
  - `research/cycle/cli.py`
  - `tests/unit/test_evrl_lite_cycle.py`
- **Read-Only References**:
  - `core/prompt_compiler.py`
  - `research/observation/eda_runner.py`
  - `research/hypothesis/triage.py`
  - `evaluation/sandbox/docker_runner.py`
  - `evaluation/own_judge.py`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `research/cycle/slot_allocator.py`
```python
EVRL_LITE_DEFAULT_SLOTS: dict[str, int] = {
    "R01": 3, "R02_R03": 3, "R04": 2, "R06": 1, "R05": 1, "RANDOM": 1, "OPEN_DISCOVERY": 1,
}  # Sum == 12 (E1 D-21, P1-02)

class SlotAllocatorProtocol(Protocol):
    def allocate(self, *, campaign_id: str, cycle_idx: int, seed: int, available_map_cells: list[dict], open_contradictions: list[dict], lessons: list[dict]) -> list[dict[str, Any]]: ...

class FixedSlotAllocator:
    """EVRL-Lite용 결정론 고정 K=12 할당기 (seed에 따른 context subset 선택만 무작위, 슬롯 수 고정).
    대상 없을 때 폴백: R01->R03, R04->R03, R06->R01, R05->R03, OPEN_DISCOVERY->R01."""
```

### 4.2 `research/cycle/autopsy.py`
```python
class AutopsyAndLessonExtractor:
    def __init__(self, prompt_compiler: PromptCompiler, context_compiler: ContextCompiler, gateway: ModelGateway, skill_dir: Path) -> None: ...
    def run_autopsy(self, *, card: HypothesisCard, verdict: VerdictRecord, trade_summary: dict[str, Any], bt_summary: dict[str, Any], campaign_id: str) -> LessonRecord:
        """Stage >= 2 도달 시 SYMMETRIC_AUTOPSY(구현자와 다른 컨텍스트/가급적 타 계열) 호출,
        Stage 0-1 종료 시 구조화된 짧은 Lesson 생성.
        반드시 P1-03 유형 중 하나 매핑:
        CLOSED_SCOPE | ECONOMIC_REJECT | DEV_POSITIVE_PATTERN | BOUNDARY_CONDITION |
        MECHANISM_EVIDENCE | COMPETING_EVIDENCE | CONTRADICTION | EVIDENCE_GAP | IMPL_DEFECT | DATA_GAP."""
```

### 4.3 `research/cycle/controller.py`
Phase 3 (`T3_01`)에서 무충돌 확장 가능하도록 프로토콜 주입 설계:
```python
class MapUpdaterProtocol(Protocol):
    def update_from_verdicts(self, verdicts: list[VerdictRecord], lessons: list[LessonRecord], ledger: AppendOnlyLedger) -> dict[str, Any]: ...

class BasicEvrlLiteMapUpdater:
    """EVRL-Lite 기본: scope_verdicts와 태그 기록만 수행."""

class CycleController:
    def __init__(
        self,
        *,
        mandate: ResearchMandate,
        ledger: AppendOnlyLedger,
        budget_mgr: BudgetManager,
        prompt_compiler: PromptCompiler,
        context_compiler: ContextCompiler,
        gateway: ModelGateway,
        data_bridge: CryptoLegacyDataBridge,
        knowledge_store: FTSKnowledgeStore,
        triage_engine: DeterministicTriageEngine,
        own_judge: OwnStage0To3Judge,
        sandbox_runner: DockerTierARunner,
        slot_allocator: SlotAllocatorProtocol | None = None,
        map_updater: MapUpdaterProtocol | None = None,
    ) -> None: ...
    def run_cycle(self, cycle_idx: int, *, seed: int = 42, use_sandbox: bool = True) -> dict[str, Any]:
        """1 ORIENT -> 2 OBSERVE-FIXED -> 3 OBSERVE-EXPLORE(bounded EDA<=3) -> 4 GENERATE(K=12)
        -> 5 TRIAGE -> 6 REGISTER -> 7 IMPLEMENT(Tier A) -> 8 TEST(Stage 0-3 + MVS + FALSIFICATION_AUDIT)
        -> 9 AUTOPSY -> 10 UPDATE.
        IS 통과 후보는 FREEZE_PENDING 상태로만 마킹하고 다음 연구로 진행(기다리지 않음)."""
    def run_campaign(self, max_cycles: int = 2, *, seed: int = 42, use_sandbox: bool = True) -> list[dict[str, Any]]: ...
```

### 4.4 `research/cycle/cli.py`
- `uv run python -m research.cycle.cli run --mandate policies/mandates/crypto_evrl_lite_c1.yaml --cycles 2`

---

## 5. Behavioral Invariants & Edge Cases
1. **결정론적 ORIENT 계획 (`09 §6`)**: 동일 입력과 `seed`에서 `FixedSlotAllocator`가 산출하는 `cycle_plan`이 100% 동일해야 한다.
2. **2회 연속 무생존 서킷브레이커가 아닌 서술적 경고 (`09 §1`)**: 2개 연속 Cycle에서 Stage 2 생존 Card가 0이고 same-spec 진단이 placebo와 구별되지 않을 때, Director에게 **서술적 경고 이벤트(`DIAGNOSTIC_WARNING`)**만 남기고 자동 중단이나 슬롯 변경을 하지 않는다(`R-04` 준수).
3. **구독 CLI 한도 소진 시 우아한 중단**: Cycle 도중 `CliQuotaExhaustedError` (모든 CLI 소진) 발생 시 미정산 예약을 해제하고 `CYCLE_PAUSED_QUOTA` 이벤트를 원장에 기록한 뒤 안전 종료한다.
4. **`OPEN_DISCOVERY` 지원 (`P1-02`)**: `OPEN_DISCOVERY` 슬롯에서 `mechanism_family="PROPOSED_NEW"`로 생성된 Card가 거부되지 않고 정상 Triage/등록되도록 연결한다.
5. **구현자 ≠ 감사자 컨텍스트 분리**: `IMPLEMENT_AND_DEBUG`와 `FALSIFICATION_AUDIT`/`SYMMETRIC_AUTOPSY`는 반드시 별도 `ContextCompiler` 스냅샷과 가능 시 타 계열 CLI(`exclude_family=impl_family`)를 사용한다.

---

## 6. Zero-Question Fallback Decisions
- 오프라인 단위 테스트(`use_sandbox=False` 플래그 허용, 단 실제 프로덕션/E2E Gate에서는 `use_sandbox=True` 기본) 시 Tier A Docker 대신 로컬 격리 `LeakageChecks` + `bt_bridge` 실행기로 고속 검증이 가능하게 경로를 열어 두되, 실행 메타에 `sandbox_mode`를 명시한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_evrl_lite_cycle.py`
1. `test_orient_cycle_plan_deterministic_for_same_seed`: 동일 `seed=42`에서 두 번 생성한 `cycle_plan`의 `slots`와 `context_snapshot_id`가 바이트 동일함을 확인.
2. `test_k12_slot_distribution_includes_open_discovery_and_r06_1`: `R01=3, R02_R03=3, R04=2, R06=1, R05=1, RANDOM=1, OPEN_DISCOVERY=1`, 총합 12 확인.
3. `test_open_discovery_proposed_new_family_runs_through_triage`: `PROPOSED_NEW` 가족 Card가 차단 없이 통과함을 확인.
4. `test_two_consecutive_zero_survivor_cycles_emit_warning_without_stopping`: 2사이클 연속 Stage 2 0건 시 `DIAGNOSTIC_WARNING` 발행 및 캠페인 미중단 검증.
5. `test_cli_quota_exhaustion_settles_budget_and_pauses_cleanly`: 도중 `CliQuotaExhaustedError` 발생 시 예약 정산·부분 커밋 0 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_evrl_lite_cycle.py -q
uv run python tools/dev_gate.py --task T1B_08
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1B_08` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T1B_08` exit `0`, 교차 리뷰어(`agy/Gemini Neon` 또는 `claude/Opus 5.5`) attestation 완료.
