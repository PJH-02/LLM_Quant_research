# Task Spec: T1A_02 — WQ 2-Tier Account Router & Fail-Closed Judge/Manual Submit CLI

## 1. Header Metadata
- **Task ID**: `T1A_02`
- **Phase**: `P1A`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T1A_01, T0_04]`
- **Primary Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Fallback Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: WQ 다계정 2계층 라우터(`account_router.py`: Tier-1 다계정 시뮬 ↔ Tier-2 `research_consultant` 전용 공식 검사/상관), Fail-Closed WQ Judge(`judge.py`), Zone C 원장 미러링(`ledger_mirror.py`), 및 사용자 수동 BRAIN 제출 후 append-only 기록 CLI(`manual_submit_cli.py`)를 구현한다.
- **정본 근거**: `03 §7`, `06 §8.2–8.4`, `UD-04`, `R-28`, **사용자 확정 Q8**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `silos/worldquant/__init__.py`
  - `silos/worldquant/judge.py`
  - `silos/worldquant/account_router.py`
  - `silos/worldquant/ledger_mirror.py`
  - `silos/worldquant/manual_submit_cli.py`
  - `tests/unit/test_wq_judge.py`
- **Read-Only References**:
  - `adapters/genomic_wqb/nosubmit_client.py`
  - `policies/wq_accounts.yaml`
  - `registry/ledger.py`
  - `03_defense_engine_v4_3_1.md`
  - `06_attack_engine_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `silos/worldquant/account_router.py`
```python
class AccountRoleError(PermissionError): ...

class WQAccountRouter:
    def __init__(self, accounts_yaml: Path, budget_mgr: BudgetManager) -> None: ...
    def pick_tier1_sim_account(self, region: str, delay: int) -> str:
        """standard + research_consultant 계정 중 잔여 sim quota가 가장 큰 계정 반환."""
    def pick_tier2_check_account(self, region: str) -> str:
        """반드시 role == 'research_consultant' AND tier2_check_enabled == True 인 계정만 반환.
        없으면 AccountRoleError 발생."""
    def assert_tier2_allowed(self, account_alias: str) -> None: ...
```

### 4.2 `silos/worldquant/judge.py`
```python
@dataclass(frozen=True)
class WQEvaluationResult:
    alpha_id: str
    account_alias: str
    account_role: str
    checked_at_utc: str
    lifecycle_state: WQLifecycleState
    check_snapshot: WQCheckSnapshot
    corr_blocked_ids: tuple[str, ...]
    report_summary: dict[str, Any]

def evaluate_tier1_metrics(alpha_id: str, account_alias: str, raw_sim_payload: dict[str, Any]) -> tuple[WQLifecycleState, dict[str, Any]]: ...
def evaluate_tier2_submission_checks(
    alpha_id: str,
    account_alias: str,
    account_role: str,
    check_response: dict[str, Any] | None,
    *,
    is_summary_fallback: bool = False,
    self_corr: float | None = None,
    prod_corr: float | None = None,
    policy_version: str = "wqb-live-policy",
) -> WQEvaluationResult:
    """UD-04 Fail-Closed 판정:
    - account_role != 'research_consultant' -> AccountRoleError
    - check_response is None or is_summary_fallback or ERROR > 0 -> CHECK_UNVERIFIED
    - PENDING > 0 -> CHECKS_PENDING
    - requires_submit_only_check -> UNVERIFIABLE_WITHOUT_SUBMIT
    - corr FAIL or CORR_TOO_HIGH -> CORR_BLOCKED
    - FAIL > 0 -> CHECKS_FAIL
    - PASS > 0 and FAIL == 0 and ERROR == 0 and PENDING == 0 -> SUBMITTABLE (account_alias, checked_at 귀속)"""
```

### 4.3 `silos/worldquant/ledger_mirror.py` & `manual_submit_cli.py`
```python
class WQZoneCLedgerMirror:
    def __init__(self, zone_c_ledger: AppendOnlyLedger) -> None: ...
    def record_evaluation(self, result: WQEvaluationResult, *, cost_calls: int, sim_slots_used: int) -> str: ...
    def record_manual_submission(self, alpha_id: str, account_alias: str, *, platform_confirmed: bool = False, note: str = "") -> str: ...
    def record_reward(self, account_alias: str, period: str, amount_usd: float, alpha_ids: list[str]) -> str: ...
```
- `manual_submit_cli.py`: `python -m silos.worldquant.manual_submit_cli record --alpha-id <ID> --account wq_rc_main [--platform-confirmed]` CLI 제공 (`USER_REPORTED` 또는 `USER_REPORTED + PLATFORM_CONFIRMED` append-only 기록).

---

## 5. Behavioral Invariants & Edge Cases
1. **Tier-2 `standard` 계정 절대 차단 (`Q8`)**: `standard` 계정의 응답으로 `evaluate_tier2_submission_checks`를 호출하면 즉시 `AccountRoleError` 발생. 2차 공식 검사·상관 평가는 오직 `research_consultant` 계정만 수행한다.
2. **Fail-Closed 엄격성 (`UD-04`)**:
   - GenomicWQB README의 `"PASS 6 capping"`(scrape 실패 후 요약 지표로 6항목 도출 fallback)은 `is_summary_fallback=True`로 표시해 **무조건 `CHECK_UNVERIFIED`로 분류**하고 절대 `SUBMITTABLE`로 승격하지 않는다.
   - `PENDING` 1건이라도 남아 있으면 `CHECKS_PENDING` (제출 확인을 위해 제출 시도 금지).
   - 제출해야만 판정되는 체크(`submit_only: true`)는 `UNVERIFIABLE_WITHOUT_SUBMIT`.
3. **계정·시각 종속성**: `SUBMITTABLE`은 영구 속성이 아니므로 `(account_alias, checked_at_utc)`를 반드시 스냅샷에 결합한다.
4. **수치 경계 미하드코드**: self-correlation 컷(예: 0.7) 등을 코드에 하드코딩하지 않고 플랫폼 `/check` 응답의 `result` (`PASS`/`FAIL`)와 `limit`·`value`를 그대로 스냅샷에 저장한다.
5. **Zone C 전용**: `WQZoneCLedgerMirror`는 `zone == ZoneId.ZONE_C` 원장만 허용(Zone A 원장 주입 시 거부).

---

## 6. Zero-Question Fallback Decisions
- `evaluate_tier1_metrics`는 Tier-1 통과 기준(`Sharpe`, `Turnover`, `Return`, `Fitness`, `Drawdown` 결측 없음 및 기본 metric check 충족 여부)을 판정해 `METRIC_CHECKED` 또는 `CHECKS_FAIL`을 반환하며, 통과한 알파 스펙은 Tier-2 `research_consultant` 계정에서 동일 수식+설정을 재시뮬레이션·`check_alpha`로 검증한다(플랫폼 제약상 계정이 다르면 알파 ID가 달라지므로 Tier-2 RC 계정에서 수식/설정을 시뮬레이션한 `rc_alpha_id`로 공식 `check_alpha` 실행!).

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_wq_judge.py`
1. `test_account_router_tier1_uses_all_and_tier2_requires_rc`: `pick_tier2_check_account`가 `standard` 계정을 제외하고 RC만 반환, `standard` 강제 전달 시 `AccountRoleError`.
2. `test_pending_and_error_and_fallback_never_submittable`: `PENDING`, `ERROR`, `is_summary_fallback=True` 각각 `CHECKS_PENDING`, `CHECK_UNVERIFIED` 반환 확인.
3. `test_corr_failure_marks_corr_blocked_with_ids`: 상관 실패 시 `CORR_BLOCKED` + 대상 ID 보존.
4. `test_clean_all_pass_becomes_submittable_with_account_timestamp`: 전체 PASS 시 `SUBMITTABLE` + `(account_alias, checked_at_utc)` 검증.
5. `test_manual_submit_cli_appends_user_reported_record`: CLI 실행 후 Zone C 원장 `wq_submission_history`에 `MANUAL / HUMAN / USER_REPORTED` append-only 저장 확인.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_wq_judge.py -q
uv run python tools/dev_gate.py --task T1A_02
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1A_02` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T1A_02` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `claude/Opus 5.5`) attestation 완료.
