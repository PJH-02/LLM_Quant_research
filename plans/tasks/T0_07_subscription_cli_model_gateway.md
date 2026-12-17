# Task Spec: T0_07 — Subscription CLI Model Gateway (`agy`/`claude`/`codex`)

## 1. Header Metadata
- **Task ID**: `T0_07`
- **Phase**: `P0`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T0_02]`
- **Primary Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: 런타임 연구 OS가 **구독 기반 CLI (`agy`, `claude`, `codex`) 전용**으로 LLM 작업을 실행하고, 모든 입력/출력/프롬프트 해시/소요시간/에러/쿼터 소진을 원장에 기록하며, 한도 초과 시 서킷브레이커로 안전 중단하는 `ModelGateway`를 구현한다.
- **정본 근거**: `01 §2–3`, `07 §1`, `11 §2, §9`, **사용자 확정 Q6, Q10 (`opencode` 제외)**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `core/model_gateway.py`
  - `core/cli_adapters.py`
  - `policies/model_routing.yaml`
  - `tests/unit/test_model_gateway.py`
- **Read-Only References**:
  - `core/contracts.py`
  - `07_collaboration_models_and_shared_data_v4_3_1.md`
  - `11_prompt_and_research_harness_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/model_routing.yaml`
```yaml
schema_version: "1.0"
allowed_clis: [agy, claude, codex]
static_routing:
  DIRECTOR:
    primary: { cli: claude, model: "Opus 5.5 medium", effort: medium }
    fallback: { cli: agy, model: "Gemini Neon", effort: high }
  RESEARCHER:
    primary: { cli: agy, model: "Hydrogen", effort: medium }
    fallback: { cli: claude, model: "Sonnet", effort: medium }
  ENGINEER:
    primary: { cli: codex, model: "6.2 Sol", effort: high }
    fallback: { cli: claude, model: "Opus 5.5", effort: high }
  REVIEWER:
    cross_family_required: true
    candidates:
      - { cli: codex, model: "6.3 Sol", effort: high, family: openai }
      - { cli: claude, model: "Opus 5.5", effort: high, family: anthropic }
      - { cli: agy, model: "Gemini Neon", effort: high, family: google }
  TRIAGE_COMMENT:
    primary: { cli: codex, model: "GPT Luna", effort: low }
    fallback: { cli: agy, model: "Hydrogen", effort: low }
retry_policy:
  max_schema_repairs: 1
  max_impl_failures_before_escalate: 2
quota_error_patterns:
  - "rate limit"
  - "quota exceeded"
  - "usage limit"
  - "too many requests"
  - "429"
```

### 4.2 `core/cli_adapters.py`
```python
@dataclass(frozen=True)
class CliInvocationResult:
    cli_provider: CliProvider
    model_name: str
    raw_stdout: str
    raw_stderr: str
    exit_code: int
    wall_time_sec: float
    prompt_sha256: str
    output_sha256: str
    quota_exhausted: bool

class CliRunner(Protocol):
    def invoke(self, provider: CliProvider, model_name: str, prompt_text: str, *, timeout_sec: float, work_dir: Path, effort: str = "medium") -> CliInvocationResult: ...

class SubprocessCliRunner:
    """Windows 환경에서 codex / claude / gemini(agy) CLI를 subprocess(PYTHONUTF8=1, stdin pipe or temp file)로 실행.
    환경변수 CLAUDE_CLI_BIN / CODEX_CLI_BIN / AGY_CLI_BIN 우선 탐색."""
```

### 4.3 `core/model_gateway.py`
```python
class ModelGateway:
    def __init__(self, routing_config: Path, runner: CliRunner, budget_mgr: Any, ledger: LedgerProtocol | None = None, *, transcript_dir: Path) -> None: ...
    def select_route(self, task_role: str, *, exclude_family: str | None = None, attempt: int = 1) -> tuple[CliProvider, str, str]: ...
    def execute_job(self, job: PromptJob, compiled_prompt: str, output_schema: dict[str, Any], *, work_dir: Path) -> JobResult: ...
```

---

## 5. Behavioral Invariants & Edge Cases
1. **월간 USD 예산 미계산 & 구독 CLI 전용**: `ModelGateway`는 어떠한 유료 API SDK(`openai`, `anthropic`, `google-genai` HTTP API 키)도 호출하지 않고 오직 구독 CLI subprocess 어댑터(`agy`, `claude`, `codex`)만 호출한다.
2. **스키마 검증 & 최대 1회 Repair (`D-15`, `11 §2.1`)**:
   - 응답 JSON 추출 후 `jsonschema` / `JobResult` 검증 실패 시, 원본 attempt를 `transcript_dir`에 보존한 채 스키마 오류 메시지만 담아 **최대 1회** repair 요청을 수행(원 예약 한도 내). 2회째 실패 시 `JobStatus.TECHNICAL_FAILURE` 반환.
3. **쿼터 소진 탐지 & 자동 우회/중단**:
   - `CliInvocationResult.quota_exhausted == True`이면 `budget_mgr.mark_cli_quota_exhausted()` 호출 후, 동일 역할의 타 계열 fallback CLI로 1회 전환을 시도하거나, 모든 CLI가 소진되었으면 `CliQuotaExhaustedError`를 발생시켜 상위 루프가 안전 중단하게 한다.
4. **모델 출력 비신뢰 (`P17`, `11 §2`)**:
   - `JobResult`의 `job_id`, `card_id`, `model_manifest_id`, `prompt_sha256`는 LLM 응답에서 읽지 않고 Controller/`ModelGateway`가 직접 덮어쓴다.
5. **완전한 Transcript 감사 기록**: 모든 호출의 입력 프롬프트 전문, raw stdout/stderr, SHA-256 해시, 소요 시간, 모델/CLI 버전을 저장한다.

---

## 6. Zero-Question Fallback Decisions
- `SubprocessCliRunner`에서 CLI 바이너리가 시스템 PATH에 없으면 `FileNotFoundError` 대신 명시적 `CliInvocationResult(exit_code=127, quota_exhausted=False, raw_stderr="CLI_BINARY_NOT_FOUND: ...")`를 반환해 오케스트레이터/테스트가 안전하게 처리하게 한다.
- Windows PowerShell/npm `.ps1`/`.cmd` 래퍼 실행을 위해 `shutil.which`로 해석된 경로가 `.cmd`/`.ps1`이면 `cmd /c` 또는 `powershell -File`로 자동 래핑해 `WinError 193`을 방지한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_model_gateway.py`
1. `test_execute_job_records_transcript_and_overwrites_untrusted_ids`: Mock `CliRunner`가 임의 `job_id`를 응답해도 `ModelGateway`가 컨트롤러 부여 ID를 강제하고 transcript/hash 저장 확인.
2. `test_schema_repair_once_preserves_original_attempt`: 첫 응답 JSON 깨짐 → 1회 repair 후 `OK` + 원 attempt 파일 보존 검증; 2회 연속 깨짐 → `TECHNICAL_FAILURE`.
3. `test_quota_exhausted_triggers_circuit_breaker_and_fallback`: `claude`에서 `429 rate limit` 발생 시 `budget_mgr` 서킷브레이커 발동 및 `agy` 폴백 라우팅 검증.
4. `test_all_clis_exhausted_raises_cli_quota_error`: 연결된 3개 CLI 모두 소진 시 `CliQuotaExhaustedError` 발생 검증.
5. `test_cross_family_route_selection_excludes_implementer_family`: `exclude_family="anthropic"` 전달 시 `openai` 또는 `google` 리뷰어만 반환.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_model_gateway.py -q
uv run python tools/dev_gate.py --task T0_07
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T0_07` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 4개 `owned_paths` 완성, `dev_gate.py --task T0_07` exit `0`, 교차 계열 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 발급.
