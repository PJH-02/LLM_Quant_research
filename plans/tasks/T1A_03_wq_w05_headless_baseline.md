# Task Spec: T1A_03 — GenomicWQB W0.5 Headless 0-LLM GA Baseline Runner

## 1. Header Metadata
- **Task ID**: `T1A_03`
- **Phase**: `P1A`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T1A_02]`
- **Primary Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `GenomicWQB`의 검증된 순수 GA·밴딧·정향 변이·캐시 엔진을 재사용(`R-22`)하여 **0-LLM W0.5 Baseline**을 헤드리스(Flask 웹서버 미사용)로 가동하고, Tier-1 다계정 시뮬레이션 → Tier-2 RC 공식 검사 → `SUBMITTABLE` 보고서 생성까지 연결하는 오케스트레이션 러너를 구현한다.
- **정본 근거**: `05 §7.2 W0.5`, `06 §8.1, §8.3–8.5`, `D-16`, `D-18`, `D-24`, `R-22`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `adapters/genomic_wqb/headless_runner.py`
  - `silos/worldquant/w05_baseline.py`
  - `tests/unit/test_wq_w05_baseline.py`
- **Read-Only References**:
  - `adapters/genomic_wqb/nosubmit_client.py`
  - `adapters/genomic_wqb/module_guard.py`
  - `silos/worldquant/judge.py`
  - `silos/worldquant/account_router.py`
  - `06_attack_engine_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `adapters/genomic_wqb/headless_runner.py`
```python
@dataclass(frozen=True)
class WQCandidateSpec:
    expression: str
    settings: dict[str, Any]
    genome: dict[str, Any] | None
    family: str
    source_tag: str    # "w05_ga" | "w1_knowledge" | "random_grammar"

@dataclass(frozen=True)
class WQSimOutcome:
    candidate: WQCandidateSpec
    tier1_account: str
    tier1_alpha_id: str | None
    tier1_state: WQLifecycleState
    tier1_metrics: dict[str, Any]
    tier2_result: WQEvaluationResult | None
    cache_hit: bool
    sim_slots_consumed: int

class HeadlessGenomicRunner:
    def __init__(
        self,
        router: WQAccountRouter,
        client_factory: Callable[[str], SafeWqbSessionFacade],
        budget_mgr: BudgetManager,
        mirror: WQZoneCLedgerMirror,
        *,
        wqb_root: Path | None = None,
    ) -> None: ...
    def lint_and_canonicalize(self, spec: WQCandidateSpec) -> tuple[bool, list[str], str]: ...
    def run_batch(self, candidates: list[WQCandidateSpec], *, campaign_id: str) -> list[WQSimOutcome]: ...
```

### 4.2 `silos/worldquant/w05_baseline.py`
```python
class W05BaselineEngine:
    def __init__(self, runner: HeadlessGenomicRunner, *, wqb_root: Path | None = None) -> None: ...
    def generate_candidates(self, *, round_num: int, n_candidates: int = 12, account_type: str = "research_consultant", extra_seeds: list[WQCandidateSpec] | None = None) -> list[WQCandidateSpec]:
        """GenomicWQB genome_models.generate_population + directed_mutation + bandit 재사용.
        extra_seeds(W1 knowledge template 등)를 1급 시드로 합류 가능."""
    def run_round(self, *, campaign_id: str, round_num: int, extra_seeds: list[WQCandidateSpec] | None = None) -> dict[str, Any]:
        """06 §8.3 결정론 실패 행동 적용:
        - Turnover 초과 -> directed_mutation(decay/smoothing) 큐 등록
        - 동일 check 연속 5회 실패 -> family DORMANT
        - SUBMITTABLE 발견 시 보고용 JSON/Markdown 생성 (제출 호출 절대 없음)."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **W0 사전 검증 강제**: `HeadlessGenomicRunner` 초기화 시 `module_guard.install_import_guard()`를 반드시 먼저 호출하며, 전달되는 모든 클라이언트에 `submit_alpha`가 차단되어 있는지 `assert hasattr(client, "_nosubmit_guarded")`로 확인한다(미보장 클라이언트 거부).
2. **2계층 실행 흐름 (`Q8`)**:
   - Step 1: `lint_and_canonicalize` (`alpha_lint.validate_alpha` + `research_v2.canonicalize`). 문법 실패 시 시뮬 쿼터 소모 없이 `SYNTAX_VALID` 미달 기록.
   - Step 2: `BudgetManager.reserve(wq_sim_slots=1)` 후 Tier-1 계정(`pick_tier1_sim_account`)으로 시뮬레이션 → `evaluate_tier1_metrics`.
   - Step 3: Tier-1 통과 시에만 Tier-2 **`research_consultant` 전용 계정**(`pick_tier2_check_account`)으로 동일 수식·설정을 시뮬 & `check_alpha` → `evaluate_tier2_submission_checks`.
3. **결정론적 실패 전이 (`06 §8.3`)**:
   - 동일 체크 연속 `5`회 실패 시 해당 `family`를 `DORMANT` 마킹(변이 클래스 변경 시 재개).
   - `ERROR`·`CHECK_UNVERIFIED` 결과는 학습(bandit/elite) 입력에서 제외.
4. **SUBMITTABLE 보고**: 발견된 `SUBMITTABLE` 후보는 `reports/wq_submittable_<campaign>.md`에 수식·설정·계정·스냅샷을 출력하고 연구 루프는 중단 없이 다음 알파 탐색으로 진행한다.

---

## 6. Zero-Question Fallback Decisions
- 오프라인 단위 테스트에서 `GenomicWQB` `genome_models.generate_population`이 외부 팔레트 파일/DB를 필요로 하는 경우, `W05BaselineEngine`이 pure generator adapter를 통해 `datafield_palette` 인메모리 팔레트/시드 딕셔너리를 주입받을 수 있게 설계한다.
- 동일 `(canonical_key)` 캐시 히트 시 `sim_slots_consumed = 0`으로 처리하고 저장 결과를 재사용한다(단, `SUBMITTABLE` 판정은 계정별 최신 체크 시각 종속이므로 캐시 히트만으로는 `SUBMITTABLE` 자동 부여 금지).

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_wq_w05_baseline.py`
1. `test_headless_runner_routes_tier1_to_standard_and_tier2_to_rc`: Mock 클라이언트로 Tier-1이 `wq_std_worker_1`에서 통과하면 Tier-2 `check_alpha`가 반드시 `wq_rc_main`에서만 실행됨 검증.
2. `test_headless_runner_rejects_unguarded_client`: `_nosubmit_guarded` 없는 일반 mock 클라이언트 주입 시 즉시 `PolicyViolationError` 발생.
3. `test_five_consecutive_failures_mark_family_dormant`: 동일 family 5연패 시 `DORMANT` 상태 기록 검증.
4. `test_error_and_unverified_excluded_from_bandit_update`: `CHECK_UNVERIFIED`가 bandit 보상 업데이트에 반영되지 않음을 검증.
5. `test_submittable_generates_report_without_any_submit_call`: `SUBMITTABLE` 달성 시 보고서 파일 생성 및 `submit_alpha` 호출 횟수 0 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_wq_w05_baseline.py -q
uv run python tools/dev_gate.py --task T1A_03
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1A_03` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 3개 `owned_paths` 완성, `dev_gate.py --task T1A_03` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 발급.
