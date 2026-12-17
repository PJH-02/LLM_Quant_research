# Task Spec: T1A_04 — WQ W1 Knowledge-Driven Seeding, Failure Diagnosis & Zone C Skills

## 1. Header Metadata
- **Task ID**: `T1A_04`
- **Phase**: `P1A`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1A_02, T0_07]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `06 §8.1`, `11 §7`에 따라 **W1 신규 능력**인 (1) 공개 학술 지식(Pool A 사본) + Finding Alphas Generator Grammar(`06 §5`) 기반 **`WQ_TEMPLATE` 지식 시딩**, (2) 실패 체크 스냅샷 기반 **`WQ_FAILURE_DIAGNOSIS`**, (3) Zone C 전용 Skill Markdown(`skills/wq/template.md`, `skills/wq/failure_diagnosis.md`)을 구현하고, **구독 CLI(`ModelGateway`)**로 실행하며 Zone A 데이터 혼입을 완벽히 차단한다.
- **정본 근거**: `04 §2`, `06 §5, §8.1, §8.3`, `11 §7`, `UD-04`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `silos/worldquant/w1_seeder.py`
  - `silos/worldquant/failure_diagnosis.py`
  - `skills/wq/__init__.py`
  - `skills/wq/template.md`
  - `skills/wq/failure_diagnosis.md`
  - `tests/unit/test_wq_w1_seeder.py`
- **Read-Only References**:
  - `core/model_gateway.py`
  - `silos/worldquant/judge.py`
  - `06_attack_engine_v4_3_1.md`
  - `11_prompt_and_research_harness_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `skills/wq/template.md` & `skills/wq/failure_diagnosis.md`
- `11 §7` 정본 프롬프트를 그대로 반영하고 Zone C 규칙을 명시:
  - `WQ_TEMPLATE`: 공개 Pool A 사본 + 허용 필드/연산자 카탈로그 + 기존 WQ family 이력만 입력; Own 연구 자료·봉인 성과 절대 금지; Generator Grammar(무단위 정규화, 데이터 범주 ≤2, 분모 0 근처 역수 사용) 적용; 출력 `WQTemplateDraft`.
  - `WQ_FAILURE_DIAGNOSIS`: 공식 체크 스냅샷 원인 분류, 기존 GenomicWQB 정향 변이 가능 항목은 GA로 넘기고 새 정보/표현 필요 시만 새 템플릿 제안; 제출 제안 금지.

### 4.2 `silos/worldquant/w1_seeder.py`
```python
@dataclass(frozen=True)
class WQTemplateDraft:
    economic_idea: str
    fields: list[str]
    operators: list[str]
    expression_template: str
    parameter_slots: dict[str, list[Any]]
    expected_behavior: str
    family: str
    source_atom_ids: list[str]

class ZoneIsolationFilterError(PermissionError): ...

def filter_public_atoms_for_wq(atoms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """04 §2 규칙: 출처가 공개 문헌이고 Own 실험·성과 필드가 없는 Pool A atom만 사본 허용."""

def validate_generator_grammar(expr: str, *, allowed_fields: set[str], allowed_ops: set[str], field_categories: dict[str, str]) -> list[str]:
    """06 §5 Generator Grammar 검사: 미등록 필드/연산자 차단, 데이터 범주 > 2 경고/차단, AST 깊이 제한."""

class W1KnowledgeSeeder:
    def __init__(self, gateway: ModelGateway, mirror: WQZoneCLedgerMirror, skill_dir: Path) -> None: ...
    def propose_templates(self, *, region: str, universe: str, delay: int, public_atoms: list[dict[str, Any]], allowed_fields: set[str], allowed_ops: set[str], recent_families: list[str], campaign_id: str) -> list[WQCandidateSpec]: ...
```

### 4.3 `silos/worldquant/failure_diagnosis.py`
```python
class W1FailureDiagnoser:
    def __init__(self, gateway: ModelGateway, skill_dir: Path) -> None: ...
    def diagnose(self, eval_result: WQEvaluationResult, *, campaign_id: str) -> dict[str, Any]:
        """1차 결정론 라우팅(06 §8.3):
        - CHECK_UNVERIFIED / ERROR -> 'RETRY_TECHNICAL_CHECK' (LLM 미호출)
        - TURNOVER_FAIL -> 'DELEGATE_DIRECTED_MUTATION' (LLM 미호출)
        - 반복 SHARPE/FITNESS/CORR 실패 -> 구독 CLI로 WQ_FAILURE_DIAGNOSIS 호출 -> MutationClassProposal | NewTemplateDraft | DEFER"""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **Zone A ↔ Zone C 지식 오염 차단 (`04 §1–2`)**:
   - `filter_public_atoms_for_wq`는 `own_experiment_id`, `own_sharpe`, `own_calmar`, `zone_b`, `sealed` 등 Own 전용 필드가 1개라도 포함된 atom을 즉시 거부(`ZoneIsolationFilterError`)한다.
2. **필드·연산자 환각 차단**: LLM이 출력한 `WQTemplateDraft`는 반드시 `allowed_fields` / `allowed_ops` 화이트리스트와 Generator Grammar 검사를 통과해야만 `WQCandidateSpec`으로 시드에 투입된다.
3. **구독 CLI Budget/Quota 준수**: `ModelGateway`를 통해서만 LLM을 호출하며, CLI 소진 시 `W0.5` 0-LLM GA 탐색을 중단시키지 않고 `seeder`만 우아하게 `[]` 반환 또는 `DEFER` 기록 후 계속 진행한다(fail-safe isolation).
4. **어떤 프롬프트·출력에서도 Submit 명령 생성 금지**: `template.md`, `failure_diagnosis.md`, `w1_seeder.py`, `failure_diagnosis.py` 모두 `submit_alpha` 호출을 일절 포함하지 않는다.

---

## 6. Zero-Question Fallback Decisions
- `parameter_slots`가 여러 파라미터 조합을 갖는 경우 데카르트 곱 최대 `8`개로 상한 캡을 걸어 단일 시딩이 라운드 슬롯을 독점하지 않도록 한다.
- `validate_generator_grammar`는 `alpha_ast`가 로드 가능하면 `alpha_ast.fields_used` / `operators_used` / `max_depth`를 그대로 재사용하고, 단위 테스트에서 `alpha_ast` 미주입 시 경량 정규식·괄호 깊이 파서 폴백을 사용한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_wq_w1_seeder.py`
1. `test_filter_rejects_own_experiment_atoms`: Own 성과/실험 필드가 섞인 atom 입력 시 `ZoneIsolationFilterError` 또는 차단 확인, 순수 Pool A 공개 문헌 atom은 통과.
2. `test_w1_seeder_rejects_hallucinated_field_or_operator`: Mock `ModelGateway`가 존재하지 않는 필드 `fake_magic_field` 반환 시 시드 후보에서 탈락 검증.
3. `test_w1_seeder_validates_and_expands_template_slots`: 유효 `WQTemplateDraft` → `WQCandidateSpec` 확장(상한 8개) 및 lineage 보존 확인.
4. `test_failure_diagnoser_routes_turnover_without_llm_call`: Turnover 실패는 LLM 호출 0회로 `DELEGATE_DIRECTED_MUTATION` 반환.
5. `test_failure_diagnoser_ignores_check_unverified_from_learning`: `CHECK_UNVERIFIED`는 진단/학습 제외 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_wq_w1_seeder.py -q
uv run python tools/dev_gate.py --task T1A_04
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1A_04` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T1A_04` exit `0`, 교차 리뷰어(`agy/Gemini Neon` 또는 `claude/Opus 5.5`) attestation 발급.
