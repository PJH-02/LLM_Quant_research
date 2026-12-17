# Task Spec: T0_02 — Core Domain Contracts & Versioned Pydantic Schemas

## 1. Header Metadata
- **Task ID**: `T0_02`
- **Phase**: `P0`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T0_01]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: V4.3.1-E1 전 시스템이 공유하는 불변 enum, 8+ 추가 버전 관리 Pydantic v2 계약 모델, Null vs Zero 구분 직렬화, Market Clock 불변식, 원장 프로토콜 인터페이스를 정의한다.
- **정본 근거**: `01 §2–3`, `02 §1–2`, `03 §1, §5.1, §6.1–6.2, §7`, `04 §3`, `05 §3–4`, `06 §2.1`, `09 §3.1b, §3.2, §3.4, §4.1`, `11 §2`, `UD-01`~`UD-04`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `core/contracts.py`
  - `core/schemas.py`
  - `core/exceptions.py`
  - `tests/unit/test_contracts.py`
- **Read-Only References**:
  - `03_defense_engine_v4_3_1.md`
  - `05_architecture_and_migration_v4_3_1.md`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`
  - `11_prompt_and_research_harness_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `core/exceptions.py`
```python
class QuantOSException(Exception): ...
class PolicyViolationError(QuantOSException): ...
class ZoneAccessDeniedError(PermissionError): ...
class LookaheadViolationError(QuantOSException): ...
class BudgetExceededError(QuantOSException): ...
class CliQuotaExhaustedError(QuantOSException):
    def __init__(self, provider: str, cooldown_until_utc: str | None = None, detail: str = "") -> None: ...
class SubmitForbiddenError(PolicyViolationError): ...
class SchemaValidationError(QuantOSException): ...
class AppendOnlyViolationError(PolicyViolationError): ...
```

### 4.2 `core/contracts.py`
모든 Enum과 Protocol 및 직렬화 헬퍼 정의:
```python
class ZoneId(str, Enum):
    ZONE_A = "ZONE_A"  # Own Dev
    ZONE_B = "ZONE_B"  # Sealed / Prospective Eval
    ZONE_C = "ZONE_C"  # WQ Commercial

class SiloId(str, Enum):
    CR = "CR"; WQ = "WQ"; KR = "KR"; US = "US"; FX = "FX"

class SiloStatus(str, Enum):
    ACTIVE = "ACTIVE"; STAGED = "STAGED"
    BLOCKED_DATA = "BLOCKED_DATA"; BLOCKED_EXECUTION = "BLOCKED_EXECUTION"
    DORMANT_UNLOVED = "DORMANT_UNLOVED"; DORMANT = "DORMANT"

class ExecutionStatus(str, Enum):
    VALID = "VALID"; INVALID = "INVALID"; BLOCKED = "BLOCKED"

class EvidenceStatus(str, Enum):
    SUPPORTED_IN_SCOPE = "SUPPORTED_IN_SCOPE"
    INCONCLUSIVE = "INCONCLUSIVE"
    REFUTED_IN_SCOPE = "REFUTED_IN_SCOPE"

class VerdictDecision(str, Enum):
    ADVANCE = "ADVANCE"; REVISE = "REVISE"; DEFER = "DEFER"; REJECT = "REJECT"

class EvidenceClass(str, Enum):
    INDEPENDENT_OOS = "INDEPENDENT_OOS"
    HISTORICAL_PASS = "HISTORICAL_PASS"
    NOT_EVALUATED = "NOT_EVALUATED"

class OwnLifecycleState(str, Enum):
    PROPOSED = "PROPOSED"; TRIAGED = "TRIAGED"; REGISTERED = "REGISTERED"
    IMPLEMENTED = "IMPLEMENTED"; IS_EVALUATED = "IS_EVALUATED"
    FREEZE_PENDING = "FREEZE_PENDING"; FROZEN = "FROZEN"
    OOS_EVALUATED = "OOS_EVALUATED"; LIVE_PILOT_READY = "LIVE_PILOT_READY"
    REPORTED = "REPORTED"; NEXT_RESEARCH = "NEXT_RESEARCH"
    REFINED = "REFINED"; REJECTED = "REJECTED"; INVALID = "INVALID"
    EXACT_DUPLICATE = "EXACT_DUPLICATE"; DEFERRED = "DEFERRED"
    BLOCKED_DATA = "BLOCKED_DATA"; BLOCKED_CAPABILITY = "BLOCKED_CAPABILITY"
    BLOCKED_POLICY = "BLOCKED_POLICY"; BLOCKED_EXECUTION = "BLOCKED_EXECUTION"

class WQLifecycleState(str, Enum):
    GENERATED = "GENERATED"; SYNTAX_VALID = "SYNTAX_VALID"; SIMULATED = "SIMULATED"
    METRIC_CHECKED = "METRIC_CHECKED"; SUBMISSION_CHECKED = "SUBMISSION_CHECKED"
    SUBMITTABLE = "SUBMITTABLE"; REPORTED = "REPORTED"; NEXT_RESEARCH = "NEXT_RESEARCH"
    SUBMITTED = "SUBMITTED"
    CHECKS_PENDING = "CHECKS_PENDING"; CHECK_UNVERIFIED = "CHECK_UNVERIFIED"
    UNVERIFIABLE_WITHOUT_SUBMIT = "UNVERIFIABLE_WITHOUT_SUBMIT"
    CHECKS_FAIL = "CHECKS_FAIL"; CORR_BLOCKED = "CORR_BLOCKED"

class TriageClass(str, Enum):
    HARD_BLOCK = "HARD_BLOCK"; READY = "READY"; PROBE_REQUIRED = "PROBE_REQUIRED"
    REPLICATION = "REPLICATION"; DEFERRED = "DEFERRED"

class CliProvider(str, Enum):
    AGY = "agy"; CLAUDE = "claude"; CODEX = "codex"

class JobStatus(str, Enum):
    OK = "OK"; NEED_INPUT = "NEED_INPUT"; BLOCKED = "BLOCKED"
    INCONCLUSIVE = "INCONCLUSIVE"; TECHNICAL_FAILURE = "TECHNICAL_FAILURE"

class LessonType(str, Enum):
    CLOSED_SCOPE = "CLOSED_SCOPE"; ECONOMIC_REJECT = "ECONOMIC_REJECT"
    DEV_POSITIVE_PATTERN = "DEV_POSITIVE_PATTERN"; BOUNDARY_CONDITION = "BOUNDARY_CONDITION"
    MECHANISM_EVIDENCE = "MECHANISM_EVIDENCE"; COMPETING_EVIDENCE = "COMPETING_EVIDENCE"
    CONTRADICTION = "CONTRADICTION"; EVIDENCE_GAP = "EVIDENCE_GAP"
    IMPL_DEFECT = "IMPL_DEFECT"; DATA_GAP = "DATA_GAP"

class LedgerProtocol(Protocol):
    def append_event(self, event: "LedgerEvent") -> str: ...
    def query_events(self, *, table: str, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]: ...

def canonical_json_hash(payload: BaseModel | dict[str, Any]) -> str: ...
def assert_market_clock(event_ms: int, available_ms: int, decision_ms: int, execution_ms: int) -> None: ...
```

### 4.3 `core/schemas.py`
Strict Pydantic v2 `BaseModel` (`model_config = ConfigDict(extra="forbid", frozen=True)` for immutable snapshots; explicit `schema_version: str = "1.0"`):
- `MarketDataContract`, `SimulatorCapabilities`, `DataManifest`
- `ResearchMandate`, `EDARequest`, `HypothesisCard` (with `auxiliary_predictions: list[AuxiliaryPrediction]` where status ∈ `{TESTABLE, PROXY_ONLY, DATA_REQUIRED, MECHANISM_UNRESOLVED}`, `competing_explanations` min length 2 for `SPECIFIC` and ≥1 non-mechanism for `UNRESOLVED`, `cost_feasibility` with `provenance`), `RunRecord`, `VerdictRecord`, `ScopeVerdictRecord`
- `ExposureEvent` (including `artifact_refs: list[str]`, `evidence_warnings: list[str]`), `CohortContract`, `LessonRecord`, `MapCellRecord`
- `BudgetRequest`, `BudgetReservation` (Compute `cpu_sec`/`wall_sec`/`rss_mb`, Model/CLI `cli_provider`/`calls`/`session_wall_sec`, Search `eda_cells`, Evidence `cohort_queries`, WQ `wq_sim_slots`; **NO USD dollar fields required**)
- `PromptJob`, `JobResult`, `LedgerEvent`, `WQCheckSnapshot`, `WQManualSubmitRecord`

---

## 5. Behavioral Invariants & Edge Cases
1. **Null vs Zero 엄격 구분**: `float | None` 필드는 `None`과 `0.0`을 절대 동일시하지 않는다(`model_dump(exclude_none=False)`로 명시적 `null` 보존).
2. **Market Clock 불변식 (`05 §3`)**: `assert_market_clock`은 `event_ms <= available_ms <= decision_ms < execution_ms` (strict `<` on `decision_ms < execution_ms`!)를 검증하며 위반 시 `LookaheadViolationError` 발생.
3. **금지 상태/용어 차단**: `OwnLifecycleState`나 `TriageClass`에는 `SIGNAL_POOL`, `PILOT_ELIGIBLE`, `NEAR_MISS`를 절대 포함하지 않는다 (`UD-01`·`R-29`). `DORMANT_UNLOVED`는 오직 `SiloStatus`에만 존재.
4. **경제적 기각 vs 반증 무결성**: `VerdictRecord` 모델 validator에서 `decision == REJECT` & `evidence_status == INCONCLUSIVE`는 `failure_tags`에 `ECONOMIC_THRESHOLD_NOT_MET` 또는 `INSUFFICIENT_EVIDENCE`가 있어야 유효하며, `REFUTED_IN_SCOPE` 시에는 `refutation_ci_upper` 또는 `refutation_evidence_ref`가 존재해야 함.
5. **WQ Manual Submit 불변식 (`UD-04`)**: `WQManualSubmitRecord`는 `submission_method == "MANUAL"`, `recorded_by == "HUMAN"`, `submission_verification in {"USER_REPORTED", "PLATFORM_CONFIRMED"}`만 허용.

---

## 6. Zero-Question Fallback Decisions
- `pydantic` 직렬화 시 datetime은 모두 UTC ISO-8601 string(`YYYY-MM-DDTHH:MM:SS.ffffffZ`) 또는 integer epoch ms(`*_ms`)로 통일한다.
- `canonical_json_hash`는 `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)`의 SHA-256 hex digest를 반환한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_contracts.py`
1. `test_market_clock_enforces_strict_decision_before_execution`: `decision_ms == execution_ms` 시 `LookaheadViolationError` 발생.
2. `test_null_preserved_vs_zero_in_json`: `sharpe=0.0`과 `sharpe=None` 직렬화 구분 검증.
3. `test_hypothesis_card_specific_requires_two_competing_explanations`: `SPECIFIC` 카드에 경쟁 설명 1개만 주면 `ValidationError`, `UNRESOLVED`는 빈 mechanism 허용 + 비메커니즘 경쟁설명 1개 이상 검증.
4. `test_canonical_hash_deterministic_with_korean_text`: 한글 문자열 포함 스키마 해시 일관성 검증.
5. `test_wq_manual_submit_rejects_auto_method`: `submission_method="AUTO"` 입력 시 `ValidationError`.
6. `test_no_forbidden_signal_pool_states`: `OwnLifecycleState` enum에 `SIGNAL_POOL`, `PILOT_ELIGIBLE`, `NEAR_MISS` 부재 확인.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_contracts.py -q
uv run python tools/dev_gate.py --task T0_02
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T0_02` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- `core/contracts.py`, `core/schemas.py`, `core/exceptions.py`, `tests/unit/test_contracts.py` 작성 및 `mypy` strict 통과.
- `dev_gate.py --task T0_02` exit `0` 및 교차 계열 리뷰어(`agy / Gemini Neon` 또는 `claude / Opus 5.5`) attestation 발급.
