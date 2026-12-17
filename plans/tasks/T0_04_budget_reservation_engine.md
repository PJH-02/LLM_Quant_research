# Task Spec: T0_04 — Local 4-Budget Reservation Engine & Subscription CLI Circuit Breaker

## 1. Header Metadata
- **Task ID**: `T0_04`
- **Phase**: `P0`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T0_02]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: 4대 예산(Compute, Model[구독 CLI 전용], Search, Evidence) + WQ sim quota를 job 실행 전 **동시에 원자적으로 예약하고**, 종료/실패/재시작 시 **해제·정산**하며, 80% 경고·95% hard-throttle·CLI 쿼터 소진 서킷브레이커를 적용하는 로컬 예산 원장 엔진을 구현한다.
- **정본 근거**: `01 §2`(D-17, F10, D02, UD-02), `00A §8.2`, **사용자 확정 Q6(구독 CLI 전용, 월 USD API 예산 배제)**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `core/budget.py`
  - `policies/budget_defaults.yaml`
  - `tests/unit/test_budget.py`
- **Read-Only References**:
  - `core/contracts.py`
  - `core/schemas.py`
  - `01_global_research_constitution_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/budget_defaults.yaml`
```yaml
schema_version: "1.0"
model_mode: "subscription_cli_only"   # 월간 USD API 비용 추적 없음
warn_threshold_pct: 80.0
hard_stop_threshold_pct: 95.0
compute:
  host_ram_gb: 15.7
  max_concurrent_workers: 2
  max_docker_memory_mb: 3072
  polars_max_threads: 4
  omp_num_threads: 2
  default_campaign_cpu_sec: 14400
  default_campaign_wall_sec: 28800
subscription_cli:
  agy:   { daily_call_limit: 200, daily_session_wall_sec: 14400, default_cooldown_sec: 3600 }
  claude:{ daily_call_limit: 200, daily_session_wall_sec: 14400, default_cooldown_sec: 3600 }
  codex: { daily_call_limit: 200, daily_session_wall_sec: 14400, default_cooldown_sec: 3600 }
search:
  default_campaign_eda_cells: 5000
  default_campaign_hypotheses: 60
evidence:
  default_cohort_queries: 20
wq_sim:
  daily_sim_slots: 400
```

### 4.2 `core/budget.py`
`T0_03`와의 Wave 3 병렬성을 위해 `core.contracts.LedgerProtocol`과 로컬 SQLite `budget_reservations` 테이블 DDL/인터페이스를 통해 독립 동작한다(SQLite 연결/프로토콜 주입).
```python
@dataclass(frozen=True)
class ThrottleStatus:
    resource_kind: str        # COMPUTE | MODEL_CLI | SEARCH | EVIDENCE | WQ_SIM
    usage_pct: float
    level: str                # OK | WARN_80 | THROTTLE_95
    blocked_actions: tuple[str, ...]

class BudgetManager:
    def __init__(self, db_path: Path, defaults_path: Path, ledger: LedgerProtocol | None = None) -> None: ...
    def init_campaign_limits(self, campaign_id: str, limits: dict[str, Any]) -> None: ...
    def reserve(self, req: BudgetRequest) -> BudgetReservation: ...
    def settle(self, reservation_id: str, actual: BudgetDelta, status: str) -> None: ...
    def mark_cli_quota_exhausted(self, provider: CliProvider, cooldown_until_utc: str) -> None: ...
    def is_cli_available(self, provider: CliProvider, now_utc: str | None = None) -> bool: ...
    def all_clis_exhausted(self, now_utc: str | None = None) -> bool: ...
    def get_throttle_status(self, campaign_id: str) -> list[ThrottleStatus]: ...
    def recover_orphaned_reservations(self, campaign_id: str | None = None) -> int: ...
```

---

## 5. Behavioral Invariants & Edge Cases
1. **All-or-Nothing 다중 예산 예약**: Compute, Model(CLI 호출/세션시간), Search(EDA 셀), Evidence(Cohort 조회), WQ sim slot 중 **하나라도 부족하면 전체 예약을 거부(`BudgetExceededError`)**하고 부분 예약도 남기지 않는다.
2. **예약 정산 및 해제 (`D02`)**:
   - `status="SETTLED"`: `actual <= reserved` 사용량만 확정 차감하고 잔여 예약은 즉시 반환.
   - `status="ABORTED_LIMIT"` (상한 도달/OOM/타임아웃): 실제 사용분만 정산, 부분 결과 커밋 금지 플래그 기록.
   - `status="CANCELLED"`: 사용분(`actual`, 없으면 0)만 정산하고 나머지 해제.
   - **Retry 제한**: 재시도는 원 예약 한도 안에서만 가능; 초과 시 새 `reserve()` 필수.
3. **종류별 Throttle 분리 (`01 §2`)**:
   - Model CLI 소진/95% → 신규 LLM 호출만 차단(결정론 백테스트/보고는 허용 가능, 95% 보고는 저비용 결정론 생성).
   - Compute 95% → 신규 연산 차단. Search 95% → 신규 EDA·변형 차단. Evidence 95% → 해당 cohort 평가 차단.
4. **재시작 복구**: 프로세스 비정상 종료로 `RESERVED` 상태에 머문 행은 `recover_orphaned_reservations()`가 부팅 시 `ABORTED_ORPHAN`으로 안전 정산한다(append-only 원장에 정산 이벤트 기록).
5. **구독 CLI 서킷브레이커**: 한 CLI가 `quota_exhausted` 되면 해당 CLI만 즉시 차단(`CliQuotaExhaustedError`), 3개 모두 차단 시 `all_clis_exhausted() is True` 반환.

---

## 6. Zero-Question Fallback Decisions
- `budget_reservations` 테이블 스키마는 `001_init.sql`과 동일한 컬럼 구조를 사용하되 `BudgetManager`는 초기화 시 자체 `CREATE TABLE IF NOT EXISTS`도 보장(단독 unit test 독립성 확보)하고 Append-Only 규칙에 따라 `INSERT`(상태 변화 이력) + `reservation_ledger` 뷰 합산으로 잔액을 계산한다! (즉, `budget_reservations` 행 자체를 UPDATE하지 않고 `EVENT_TYPE = RESERVE | SETTLE | EXHAUST` append-only 행들의 SUM으로 잔액 계산 — `UD`와 `01 §2` 완전 일치!)
- USD 금액 필드는 전혀 요구하지 않는다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_budget.py`
1. `test_reserve_all_or_nothing_fails_if_any_dimension_short`: Search 예산만 부족할 때 Compute/Model 예약도 전혀 차감되지 않음 검증.
2. `test_settle_releases_unused_reservation`: 100 셀 예약 후 30 셀만 소비하고 정산하면 70 셀이 즉시 재사용 가능.
3. `test_throttle_80_warns_and_95_blocks_specific_resource`: Model CLI 95% 도달 시 LLM 호출은 차단되나 0-LLM 결정론 Search/Compute는 정상 동작 확인.
4. `test_cli_circuit_breaker_and_all_exhausted`: `agy`, `claude`, `codex` 순차 소진 시 `is_cli_available` False 및 `all_clis_exhausted` True.
5. `test_orphan_recovery_settles_unclosed_reservations`: `RESERVED` 행 잔존 상태에서 재기동 시 안전 정산 확인.
6. `test_no_update_delete_on_budget_table`: 모든 상태 전이가 append-only INSERT 합산으로 계산됨을 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_budget.py -q
uv run python tools/dev_gate.py --task T0_04
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T0_04` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- `core/budget.py`, `policies/budget_defaults.yaml`, `tests/unit/test_budget.py` 완성, `dev_gate.py` exit `0`, 교차 리뷰어(`agy/Gemini Neon` 또는 `claude/Opus 5.5`) attestation 완료.
