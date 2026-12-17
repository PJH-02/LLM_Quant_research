# Task Spec: T1A_01 — GenomicWQB Pure Module Guard & W0 No-Submit Client

## 1. Header Metadata
- **Task ID**: `T1A_01`
- **Phase**: `P1A`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T0_03, T0_05]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: 외부 고정 저장소 `C:\Users\박제형\Desktop\GenomicWQB` (`2f57dd2`)에서 Flask 서버·워커·자동 제출 경로(`app`, `worker`, `submit_push`, `superalpha`)를 완전히 배제하고 **순수 연구 모듈만 선택 import하는 가드(`module_guard.py`)**, BRAIN 제출을 코드+HTTP 레벨로 이중 봉쇄하는 **`NoSubmitWqbClient`**, 다계정 설정(`policies/wq_accounts.yaml`) 및 Zone C 전용 암호화 볼트(`vault.py`)를 구현해 **W0 게이트**를 통과한다.
- **정본 근거**: `03 §7`, `05 §7.2 W0`, `06 §8.0–8.1, §8.7`, `UD-04`, `D-16`, `R-22`, `R-28`, **사용자 확정 Q4, Q8**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `adapters/genomic_wqb/__init__.py`
  - `adapters/genomic_wqb/nosubmit_client.py`
  - `adapters/genomic_wqb/module_guard.py`
  - `adapters/genomic_wqb/vault.py`
  - `policies/wq_accounts.yaml`
  - `tests/unit/test_wq_nosubmit.py`
- **Read-Only References**:
  - `core/zones.py`
  - `03_defense_engine_v4_3_1.md`
  - `06_attack_engine_v4_3_1.md`
  - `C:\Users\박제형\Desktop\GenomicWQB\server\wqb_api.py` (Read-Only)

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/wq_accounts.yaml`
비밀번호·쿠키는 절대 넣지 않고 계정 메타데이터·역할·티어만 정의:
```yaml
schema_version: "1.0"
genomic_wqb_root: "C:/Users/박제형/Desktop/GenomicWQB"
pinned_commit: "2f57dd2"
accounts:
  - alias: "wq_rc_main"
    role: "research_consultant"     # Tier-1 시뮬 + Tier-2 공식검사/상관/보고
    tier1_sim_enabled: true
    tier2_check_enabled: true
    regions: ["USA", "GLB"]
    default_universe: "TOP3000"
    default_delay: 1
    daily_sim_quota: 400
  - alias: "wq_std_worker_1"
    role: "standard"                # Tier-1 시뮬/핵심지표 전용 (Tier-2 금지)
    tier1_sim_enabled: true
    tier2_check_enabled: false
    regions: ["USA"]
    default_universe: "TOP3000"
    default_delay: 1
    daily_sim_quota: 200
```

### 4.2 `adapters/genomic_wqb/module_guard.py`
```python
PURE_ALLOWED_MODULES: frozenset[str] = frozenset({
    "alpha_ast", "alpha_lint", "genome_models", "alpha_mutate", "alpha_repair",
    "directed_mutation", "criteria", "result_cache", "settings_fp",
    "research_v2", "bandit", "selection", "datafield_palette", "reward", "wqb_api",
    "alpha_similarity", "field_cards", "field_types", "focus_priority", "constraint_spec",
    "operator_catalog", "pyramids", "alpha_seeds", "combine_layer", "improve_layer", "hunt_ladder",
})
FORBIDDEN_MODULES: frozenset[str] = frozenset({
    "app", "worker", "submit_push", "superalpha", "wqb_backend", "post_submission", "check_sweep",
})

class ForbiddenModuleImportError(ImportError): ...

def install_import_guard() -> None:
    """sys.meta_path에 가드를 설치해 FORBIDDEN_MODULES import 시 즉시 ForbiddenModuleImportError 발생."""

def load_pure_module(module_name: str, *, wqb_root: Path | None = None) -> ModuleType:
    """install_import_guard() 후 PURE_ALLOWED_MODULES만 안전하게 로드."""

def audit_wqb_no_submit_static(code_root: Path) -> list[str]:
    """우리 저장소 전체에서 FORBIDDEN_MODULES import 및 submit_alpha 호출/URL을 정적 AST 검사."""
```

### 4.3 `adapters/genomic_wqb/nosubmit_client.py`
```python
SUBMIT_URL_PATTERN = re.compile(r"/alphas/[^/]+/submit", re.IGNORECASE)

def make_nosubmit_client_class(wqb_api_mod: ModuleType) -> type:
    """WqbApiClient를 상속해 submit_alpha를 SubmitForbiddenError로 덮어쓰고,
    내부 requests.Session.request를 래핑해 SUBMIT_URL_PATTERN 매칭 요청을 전송 직전 차단하는 클래스 반환."""

class SafeWqbSessionFacade:
    def __init__(self, client: Any, account_alias: str, account_role: str) -> None: ...
    # 안전 메서드만 노출: authenticate, refresh_token, seconds_to_expiry, sim_quota,
    # accessible_operators, accessible_datasets, submit_simulation, poll, cancel,
    # harvest_alpha, check_alpha, read_self_correlation, read_prod_correlation, get_json
    def submit_alpha(self, *args: Any, **kwargs: Any) -> NoReturn: ...  # 항상 SubmitForbiddenError
```

### 4.4 `adapters/genomic_wqb/vault.py`
- Zone C 경로(`resolve_zone_paths(ZoneId.ZONE_C)`) 내에서만 동작(`assert_zone_boundary(ZoneId.ZONE_C, ...)`).
- Fernet(`cryptography.fernet.Fernet`) 마스터 키(`data/.fernet.key` 또는 Windows DPAPI/env)로 `(email, password)`를 암호화 저장·조회.
- `ZoneId.ZONE_A` 또는 `ZONE_B` 컨텍스트에서 접근 시도 시 `ZoneAccessDeniedError`.

---

## 5. Behavioral Invariants & Edge Cases
1. **이중 Submit 봉쇄 (`UD-04`, `D-16`)**:
   - `client.submit_alpha("alpha123")` 직접 호출 → `SubmitForbiddenError`.
   - `client.session.post("https://api.worldquantbrain.com/alphas/alpha123/submit")` 우회 호출 → HTTP 인터셉터가 전송 전 `SubmitForbiddenError` 발생.
   - `client.get_json("/alphas/alpha123/submit")` 우회 호출 역시 동일 패턴 차단.
2. **금지 모듈 트랜지티브 차단**: 허용 모듈 내부에서 실수로 `submit_push`를 import하려 해도 `sys.meta_path` 가드가 즉시 차단한다.
3. **Zone C 전용 자격증명 격리**: 자격증명 볼트 파일은 절대 Git 저장소 내부(`LLM_Quant_research`)에 두지 않고 `policies/zones.yaml`의 Zone C `vault_dir`에만 저장한다.
4. **GenomicWQB 원본 0변경**: `load_pure_module`은 `GenomicWQB/server`를 읽기 전용으로 로드하며 `__pycache__` 외 어떤 파일도 변경하지 않는다(`PYTHONDONTWRITEBYTECODE=1` 권장 또는 경로 분리).

---

## 6. Zero-Question Fallback Decisions
- `GenomicWQB` `server/*.py` 로드 시 패키지 상대 import(`from . import criteria`)를 지원하기 위해 `genomic_wqb_ext.server` 가상 패키지로 `sys.modules`에 마운트하되 `FORBIDDEN_MODULES`가 해당 네임스페이스 아래로 import되려 할 때도 가드가 차단한다.
- 테스트에서는 실제 `C:\Users\박제형\Desktop\GenomicWQB`가 존재하면 실제 순수 모듈(`alpha_ast`, `criteria`) 로딩을 검증하고, 부재 시 임시 스텁 디렉터리 픽스처로도 동일 테스트가 동작하게 분기(단, 로컬 통합 테스트는 실제 경로 확인).

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_wq_nosubmit.py`
1. `test_forbidden_modules_blocked_by_import_guard`: `app`, `worker`, `submit_push`, `superalpha` 로드 시도 시 `ForbiddenModuleImportError` 발생.
2. `test_nosubmit_client_blocks_submit_alpha_method`: `submit_alpha()` 호출 시 `SubmitForbiddenError`.
3. `test_nosubmit_client_blocks_raw_http_submit_url`: `session.post(".../alphas/xyz/submit")` 호출 시 네트워크 송신 없이 `SubmitForbiddenError`.
4. `test_safe_pure_modules_load_without_error`: `alpha_ast.parse`, `criteria.submittability` 정상 호출 확인.
5. `test_vault_denies_zone_a_caller_and_encrypts_secrets`: `ZoneId.ZONE_A` 컨텍스트에서 vault 열기 시 `ZoneAccessDeniedError`, `ZoneId.ZONE_C`에서는 암복호화 라운드트립 성공.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_wq_nosubmit.py -q
uv run python tools/dev_gate.py --task T1A_01
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1A_01` exit `0`, `GenomicWQB` `git status` clean.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T1A_01` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.
