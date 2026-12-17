# Task Spec: T2_01 — Zone B 4-Layer Trust Boundary (`P0-05`: Trusted Runner, Judge & Release Filter)

## 1. Header Metadata
- **Task ID**: `T2_01`
- **Phase**: `P2`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T0_06, T1B_05, T1B_06]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `true`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `05 §5 [E1 P0-05]` 및 `04 §4`에 따라 Tier B에서도 AI 생성 전략 코드를 신뢰하지 않고 기능을 4단 분리하는 **Zone B 보호 평가 실행기(`trusted_runner.py`)**, **사전등록 Cohort 판정기(`trusted_judge.py`)**, 및 **승인 필드 외 정보·오류·로그 역류를 차단하는 `ReleaseFilter` (`release_filter.py` + `policies/release_policy.yaml`)**를 구현한다.
- **정본 근거**: `04 §4–5`, `05 §5, §7.3 O2`, `P0-05`, `UD-02`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/zone_b/__init__.py`
  - `evaluation/zone_b/trusted_runner.py`
  - `evaluation/zone_b/trusted_judge.py`
  - `evaluation/zone_b/release_filter.py`
  - `policies/release_policy.yaml`
  - `tests/unit/test_zone_b_runner.py`
- **Read-Only References**:
  - `core/zones.py`
  - `evaluation/sandbox/docker_runner.py`
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`
  - `05_architecture_and_migration_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/release_policy.yaml`
```yaml
schema_version: "1.0"
allowed_release_fields:
  - cohort_id
  - candidate_id
  - evidence_class
  - decision
  - metrics_summary      # 사전등록 aggregate 지표만 (net_calmar, net_sharpe, max_drawdown, trade_count)
  - released_at_utc
forbidden_patterns:
  - "raw_bars"
  - "traceback"
  - "sealed"
  - "stdout"
  - "stderr"
  - "G:/QuantResearch_ZoneB_Vault"
```

### 4.2 `evaluation/zone_b/trusted_runner.py`
```python
class CodeHashMismatchError(PolicyViolationError): ...

class ZoneBTrustedRunner:
    def __init__(self, zone_b_paths: ZonePaths, vault_root: Path, docker_runner: DockerTierARunner, zone_b_ledger: AppendOnlyLedger) -> None: ...
    def verify_frozen_code_hash(self, strategy_file: Path, expected_sha256: str) -> None: ...
    def run_isolated_strategy(self, *, strategy_file: Path, expected_sha256: str, cohort_contract: CohortContract, oos_bars_loader: Callable[[], pl.DataFrame]) -> dict[str, Any]:
        """4계층 실행:
        1. Strategy Code는 Docker(--network none --read-only) 안에서 승인된 view 데이터만 받아 신호/포지션 의도만 생성.
        2. Trusted Simulation Runner가 Zone B 호스트에서 시계/체결/비관비용(perp:stress/robust_1)/NAV 회계 직접 계산.
        3. 전략 코드의 예외/로그/stdout은 Zone B 내부 감사 로그에만 남기고 호출자에게 원문 미반환."""
```

### 4.3 `evaluation/zone_b/trusted_judge.py` & `release_filter.py`
```python
class ZoneBTrustedJudge:
    def evaluate_cohort(self, *, cohort: CohortContract, sim_results: dict[str, dict[str, Any]], zone_b_ledger: AppendOnlyLedger) -> dict[str, VerdictRecord]:
        """동결된 selection_rule 및 사전등록 기준 집행. 중간 추가/변경 거부."""

class ReleaseFilter:
    def __init__(self, policy_path: Path, zone_b_ledger: AppendOnlyLedger) -> None: ...
    def filter_and_record_release(self, *, raw_zone_b_verdict: dict[str, Any], recipient: str, purpose: str, approved_fields: list[str] | None = None) -> dict[str, Any]:
        """policies/release_policy.yaml 화이트리스트 외 필드·에러 메시지·시계열·카나리 패턴 완전 스트립.
        Release 이벤트(actor, recipient, fields, timestamp, cohort_id, purpose)를 Zone B 원장에 기록."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **코드 해시 변경 즉시 중단**: `strategy_file` SHA-256이 동결 스냅샷(`expected_sha256`)과 다르면 `CodeHashMismatchError` 발생.
2. **예외·로그 부채널 역류 차단 (`P0-05`)**: AI 전략 코드가 `raise ValueError("SECRET_PRICE_IS_99999")`나 `print(...)`를 통해 Zone B 평가 데이터를 외부로 흘리려 해도 `ReleaseFilter`와 `ZoneBTrustedRunner`는 전략 예외 문자열을 일반화된 `"STRATEGY_RUNTIME_ERROR_REDACTED"`로 마스킹하고 상세 로그는 Zone B 내부 파일에만 격리한다.
3. **Zone B 전용 원장 격리**: `zone_b_ledger.zone == ZoneId.ZONE_B`를 검증해 Zone A DB로의 직접 기록을 차단한다.
4. **승인 필드 외 0바이트 유출 (`04 §5`)**: `ReleaseFilter`는 `allowed_release_fields` 교집합만 반환하며 `forbidden_patterns`가 값에 포함되어도 차단(`PolicyViolationError`)한다.

---

## 6. Zero-Question Fallback Decisions
- `ZoneBTrustedRunner`는 오프라인 단위 테스트(`docker` 미사용 경로 선택 시)에서도 전략 코드를 별도 제한 `subprocess` (`env={}` 빈 환경변수)로 실행해 동일한 signal-only 인터페이스와 stdout/traceback 마스킹을 검증할 수 있게 한다(단, Docker 컨테이너 검증 테스트는 `@pytest.mark.docker`로 함께 포함).

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_zone_b_runner.py`
1. `test_frozen_code_hash_mismatch_rejected`: 동결 후 전략 파일 1바이트 변경 시 `CodeHashMismatchError` 발생.
2. `test_strategy_exception_message_redacted_never_leaks_oos_price`: 전략 코드가 OOS 가격을 예외 메시지로 raise해도 반환 dict에 원문 미포함 확인.
3. `test_release_filter_strips_unapproved_fields_and_records_release_event`: 미승인 필드(`raw_trades`, `oos_bars`, `internal_debug`) 제거 및 Zone B 원장에 release 감사 로그 기록 확인.
4. `test_release_filter_rejects_forbidden_pattern_in_allowed_field`: 허용 필드 값 안에 `sealed`나 `traceback` 문자열이 숨어 있으면 차단.
5. `test_zone_b_runner_denies_zone_a_ledger`: `ZoneId.ZONE_A` 원장 전달 시 거부 확인.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_zone_b_runner.py -q
uv run python tools/dev_gate.py --task T2_01
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T2_01` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T2_01` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.
