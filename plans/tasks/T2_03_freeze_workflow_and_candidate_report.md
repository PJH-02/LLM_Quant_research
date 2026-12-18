# Task Spec: T2_03 — Human Freeze Approval Workflow & `LIVE_PILOT_READY` Candidate Report

## 1. Header Metadata
- **Task ID**: `T2_03`
- **Phase**: `P2`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T2_01, T2_02, T1B_08]`
- **Primary Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`
- **Attempt 3 (2026-12-19)**: 구현 `codex / gpt-6.2-sol` (`openai`), 리뷰 `claude / claude-opus-5-5` (`anthropic`). Attempt 1·2 리뷰 결함은 §10 Mini-Spec Amendment로 계약화했다. **§10이 §3–§9와 충돌하면 §10이 우선한다.**

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `03 §6.2–6.3` 및 `UD-03` 정본에 따라 IS 통과 후보(`IS_EVALUATED → FREEZE_PENDING`)의 **인간 동결 승인(13항목 스냅샷 해시 고정 → `FROZEN`)**, Zone B OOS 실행·판정 연결(`OOS_EVALUATED → LIVE_PILOT_READY`), 그리고 모든 필수 위험·비용·회계·재현 항목을 담은 **Candidate Report 생성기(`REPORTED → NEXT_RESEARCH`)**를 구현한다.
- **정본 근거**: `03 §6.2–6.3`, `04 §4`, `05 §4, §6`, `UD-03`, `R-12`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/freeze.py`
  - `evaluation/candidate_report.py`
  - `evaluation/templates/candidate_report.md.j2`
  - `tests/unit/test_freeze_and_report.py`
  - `evaluation/freeze_trust.py` *(Attempt 3 추가, §10.0)*
  - `evaluation/zone_b/freeze_handoff.py` *(Attempt 3 추가, §10.0)*
  - `policies/trust_anchors.yaml` *(Attempt 3 추가, §10.0)*
  - `tests/unit/test_freeze_handoff.py` *(Attempt 3 추가, §10.0)*
- **Read-Only References**:
  - `evaluation/zone_b/release_filter.py`
  - `evaluation/cohort.py`
  - `03_defense_engine_v4_3_1.md`
  - Attempt 3 추가분은 §10.0 DAG change request 참조.

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

> **Attempt 3**: 아래 §4.1–4.2 시그니처 중 `approve_freeze`, `finalize_oos_and_mark_ready`, `build_candidate_report`는 §10.3–§10.7의 시그니처로 **대체**된다. `FrozenBundle13`의 필드 목록은 유지하되 컨테이너 타입과 불변성은 §10.9를 따른다.

### 4.1 `evaluation/freeze.py`
```python
@dataclass(frozen=True)
class FrozenBundle13:
    spec_hash: str
    code_hash: str
    feature_pipeline_hash: str
    parameters: dict[str, Any]
    universe: list[str]
    windows: dict[str, Any]
    costs_and_fill_policy: dict[str, Any]
    seed_and_env: dict[str, Any]
    benchmark: str
    estimands: dict[str, Any]
    thresholds: dict[str, Any]
    family_and_trials: dict[str, Any]
    release_rule: dict[str, Any]
    owner_and_cohort_id: str
    knowledge_and_peer_snapshot: str
    frozen_at_utc: str
    approved_by_human: str

class FreezeApprovalError(PolicyViolationError): ...

class FreezeWorkflow:
    def __init__(self, zone_a_ledger: AppendOnlyLedger, cohort_mgr: LocalCohortManager) -> None: ...
    def approve_freeze(self, *, card: HypothesisCard, strategy_file: Path, cohort_contract: CohortContract, human_approver: str) -> FrozenBundle13:
        """FREEZE_PENDING -> FROZEN 전이 (인간 승인 없으면 FreezeApprovalError).
        13+추가 항목 해시를 원장에 append-only 고정."""
    def finalize_oos_and_mark_ready(self, *, frozen_bundle: FrozenBundle13, filtered_release: dict[str, Any], evidence_class: EvidenceClass) -> OwnLifecycleState:
        """UD-03: 통과 시 OOS_EVALUATED -> LIVE_PILOT_READY 반환, 미달 시 REJECTED (큐 없음).
        SHADOW_ONLY, LIVE_PILOT, EXPORT 상태를 절대 반환하지 않음."""
```

### 4.2 `evaluation/candidate_report.py` & `templates/candidate_report.md.j2`
```python
REQUIRED_REPORT_FIELDS: tuple[str, ...] = (
    "card_and_lineage", "code_and_spec_hash", "parameters", "data_dependencies_and_pit",
    "execution_mode_and_cost_assumptions", "is_and_oos_results_with_evidence_class",
    "performance_index_metrics", "yearly_and_stress_episode_table", "exposures_and_factor_betas",
    "hedge_leg_margin_constraints", "sizing_overlay", "reproduction_and_parity", "known_limitations",
)

def build_candidate_report(
    *,
    card: HypothesisCard,
    frozen_bundle: FrozenBundle13,
    is_summary: dict[str, Any],
    oos_release: dict[str, Any],
    evidence_class: EvidenceClass,
    risk_items: dict[str, Any],
    parity_report: dict[str, Any] | None,
    template_path: Path,
    out_md_path: Path,
    ledger: AppendOnlyLedger,
) -> Path:
    """03 §6.3 모든 필수 항목 검증 후 Markdown/JSON Candidate Report 출력 및 REPORTED -> NEXT_RESEARCH 기록."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **인간 승인 없는 동결 불가 (`R-12`)**: `human_approver`가 `"LLM"`, `"AI"`, 빈 문자열이면 `FreezeApprovalError` 발생. **Attempt 3**: 이름 문자열 검사는 보조 수단일 뿐이며 인증은 §10.2의 등록된 인간 서명(`HumanFreezeAuthorization`)으로만 성립한다.
2. **종착점 엄격 제한 (`UD-03`)**: 상태 전이는 반드시 `LIVE_PILOT_READY → REPORTED → NEXT_RESEARCH`에서 끝나며 `SHADOW_ONLY`, `LIVE_PILOT`, `LIVE_CANDIDATE`, `EXPORT_PENDING` 또는 외부 ACK 호출이 존재해서는 안 된다.
3. **`HISTORICAL_PASS` 라벨 정직성 (`03 §6.2`)**: `evidence_class == HISTORICAL_PASS`로 통과해 `LIVE_PILOT_READY` 보고서를 쓸 때도 보고서 헤더에 `"HISTORICAL_PASS (NOT INDEPENDENT_OOS)"` 경고를 강제 표시한다.
4. **Candidate Report 필수 항목 누락 차단**: `REQUIRED_REPORT_FIELDS` 중 하나라도 누락되면 `SchemaValidationError` 발생(정보 없으면 명시적 `"UNKNOWN"` 또는 `"NONE"` 문자열 필수).
5. **Attempt 3 추가 불변식**: §10.1–§10.10의 모든 규칙(Zone 경계 handoff, 권한 있는 종결 전이, 연대기, 스냅샷 인증, IS·시행 회계 게이트, 보고서 스키마·게시, 비용 조건, guard-mutation 표).

---

## 6. Zero-Question Fallback Decisions
- `Strategy Risk Fingerprint` 전체 및 `ExportRiskContract`는 `UD-03` 참고 계약이므로 여기서는 `03 §6.3` Candidate Report에 필요한 개별 전략 위험 항목(`MaxDD`, `Calmar`, `gross/net exposure`, `stress episode`, `주요 요인 beta(가용 시 또는 UNKNOWN)`, `hedge/leg/margin 제약`)만 정확히 채운다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_freeze_and_report.py`
1. `test_freeze_requires_human_approver_and_locks_13_items`: `human_approver=""` 또는 `"LLM"` 거부, 인간 승인 시 `FrozenBundle13` 생성 확인.
2. `test_lifecycle_terminates_at_reported_next_research_without_shadow_or_export`: `LIVE_PILOT_READY → REPORTED → NEXT_RESEARCH` 전이 및 이후 자동 실운용 상태 부재 검증.
3. `test_candidate_report_contains_all_required_sections_and_historical_pass_banner`: Jinja2 렌더링된 보고서에 13개 필수 섹션 및 `HISTORICAL_PASS` 명시 확인.
4. `test_missing_required_report_field_raises_schema_error`: 필수 위험/비용 필드 누락 시 거부 확인.
5. **Attempt 3**: §10.10의 named test 전부(파일 `tests/unit/test_freeze_and_report.py`, `tests/unit/test_freeze_handoff.py`). 1–4번 테스트는 §10 계약에 맞게 갱신한다(예: 1번은 서명 없는 승인 거부로).

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_freeze_and_report.py tests/unit/test_freeze_handoff.py -q
uv run mypy --strict evaluation/freeze.py evaluation/freeze_trust.py evaluation/candidate_report.py evaluation/zone_b/freeze_handoff.py
uv run python tools/dev_gate.py --task T2_03
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T2_03` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 8개 `owned_paths` 완성(Attempt 3), §10.10 mutation-kill 표 충족, `dev_gate.py --task T2_03` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.

---

## 10. Mini-Spec Amendment (Attempt 3)

작성: `claude / Opus 5.5 medium` (설계 역할), 2026-12-19. 근거: `plans/01_MODEL_AND_ORCHESTRATION_POLICY.md` §5.1. Attempt 1(`e629e2c`)·Attempt 2(`5d760bd`) 리뷰의 BLOCKER·MAJOR·MINOR를 **계약으로 불가능하게 만들고 테스트로 반증 가능하게** 한다. UD-01..UD-04와 AGENTS.md §4는 변경하지 않는다. 어떤 guard도 완화하지 않는다. 범위는 T2_03 목적(인간 동결 승인, OOS 종결, Candidate Report)을 넘지 않는다.

### 10.0 DAG change request (오케스트레이터가 `plans/TASK_DAG.yaml`에 적용)

```yaml
# DAG change request — T2_03 Attempt 3 (spec §10)
T2_03:
  primary_agent: { agent: "codex", model: "gpt-6.2-sol", effort: "high", family: "openai" }   # Attempt 3 implementer
  reviewer_candidates:
    - { agent: "claude", model: "claude-opus-5-5", effort: "high", family: "anthropic" }        # Attempt 3 reviewer
  owned_paths:                       # add 4, keep existing 4
    - "evaluation/freeze.py"
    - "evaluation/candidate_report.py"
    - "evaluation/templates/candidate_report.md.j2"
    - "tests/unit/test_freeze_and_report.py"
    - "evaluation/freeze_trust.py"            # NEW: zone-neutral canonical payloads, Ed25519 verify, trust-anchor loader
    - "evaluation/zone_b/freeze_handoff.py"   # NEW: Zone B handoff producer (uses only T2_01 public API)
    - "policies/trust_anchors.yaml"           # NEW: pinned public keys; ships with empty lists (fail closed)
    - "tests/unit/test_freeze_handoff.py"     # NEW: Zone B producer tests
  readonly_refs:                     # add, keep existing 3
    - "evaluation/zone_b/trusted_judge.py"
    - "evaluation/zone_b/trusted_runner.py"
    - "evaluation/exposure.py"
    - "core/zones.py"
    - "core/file_lock.py"
    - "core/contracts.py"
    - "core/schemas.py"
    - "core/exceptions.py"
    - "registry/ledger.py"
    - "silos/crypto/factsheet.yaml"
  acceptance_cmd: "uv run pytest tests/unit/test_freeze_and_report.py tests/unit/test_freeze_handoff.py -q"
T2_04:
  readonly_refs:                     # add, keep existing 3 (canary tests must cover the new handoff path)
    - "evaluation/freeze_trust.py"
    - "evaluation/zone_b/freeze_handoff.py"
    - "evaluation/candidate_report.py"
```

- T2_01 소유 파일(`evaluation/zone_b/{__init__,trusted_runner,trusted_judge,release_filter}.py`, `policies/release_policy.yaml`, `tests/unit/test_zone_b_runner.py`)은 **변경하지 않는다**. Producer는 T2_01의 공개 이름만 쓴다: `require_zone_b_ledger`, `load_registration`, `find_evaluation_claim`, `completion_event`, `recorded_verdict`, `lifecycle_after_zone_b_verdict`, `zone_b_event`, `stamp`, `ReleaseFilter.filter_and_record_release`, 상수 `RELEASE_EVENT_TYPE`, `OOS_STAGE`, `PRIMARY_COST_MODEL`, 그리고 `AppendOnlyLedger.query_events/append_event`. `_reader()` 등 밑줄 이름은 사용 금지.
- T2_03 테스트는 `tests/unit/test_zone_b_runner.py`의 private helper를 import하지 않는다(Attempt 2 scope 지적). 필요한 fixture는 T2_03 테스트 파일 안에 둔다. Zone B simulation record는 T2_01 공개 API(`ZoneBTrustedRunner` 또는 `register_frozen_cohort` + 테스트 내 runner 호출)로 만들고, 직접 ledger insert로 우회하지 않는다. Docker가 필요한 경로는 `RESTRICTED_SUBPROCESS` 격리로 대체할 수 있으나 그 결과는 judge 규칙에 따라 `HISTORICAL_PASS`가 되므로, `INDEPENDENT_OOS` 경로 테스트는 judge가 기록한 실제 verdict를 쓰되 Docker 불가 시 `pytest.mark.docker`로 표시한다.

### 10.1 Zone B → Zone A handoff (B1, M2)

**원칙.** Zone A 코드(`evaluation/freeze.py`, `evaluation/candidate_report.py`)는 Zone B ledger, Zone B 경로, Zone B private ID(`zbverdict_*`, release event id, claim id, run id)를 **열거나 저장하지 않는다**. Zone B 내부 검증은 Zone B producer가 수행하고, 그 결론을 **서명된 handoff envelope**로 전달한다. Zone A는 서명과 내용 바인딩만 검증한다.

**10.1.1 키와 신뢰 앵커 (`evaluation/freeze_trust.py`, `policies/trust_anchors.yaml`)**
- 알고리즘: Ed25519 (`cryptography` 패키지, 기존 의존성). 서명 대상은 `canonical_json(payload)`의 UTF-8 bytes(`core.contracts.canonical_json_hash`와 같은 canonical 규칙).
- `policies/trust_anchors.yaml` 스키마(`schema_version: "1.0"`, 다른 최상위 키 금지):
  ```yaml
  schema_version: "1.0"
  zone_b_handoff_keys: []      # [{key_id: "zbh-<16 hex>", public_key_b64: <raw 32B base64>}]
  human_approvers: []          # [{approver_id: "human:<slug>", display_name: <Unicode>, public_key_b64: <raw 32B base64>}]
  ```
  저장소 기본본은 **두 목록 모두 비어 있고**, 비어 있으면 모든 승인·handoff 검증이 실패한다(fail closed). 실제 키 등록은 인간이 git 커밋으로 한다. 모든 API는 `trust_anchors_path: Path` 인자를 받으며 테스트는 `tmp_path`의 앵커 파일과 테스트 내 생성 키를 쓴다.
- `load_trust_anchors(path) -> TrustAnchors`: 크기 상한 64 KiB, 알 수 없는 키·중복 `key_id`/`approver_id`·중복 공개키(인간 키와 handoff 키 간 재사용 포함)·32바이트가 아닌 키를 거부(`TrustAnchorError(code=...)`).
- `key_id = "zbh-" + sha256(raw_public_key)[:16]`. 앵커 파일의 `key_id`가 이 값과 다르면 거부.
- Handoff 개인키: `provision_handoff_key(zone_b_paths) -> str(public_key_b64)`가 `<zone_b.secrets_dir>/freeze_handoff_ed25519.pem`(PKCS8)을 생성한다. 파일이 이미 있으면 덮어쓰지 않고 거부한다. 경로는 `core.zones.assert_zone_boundary(ZoneId.ZONE_B, ...)` 통과 및 Zone A에서 `assert_zone_boundary(ZoneId.ZONE_A, ...)` 거부가 성립해야 한다. `secrets_dir`가 `None`이면 실패.

**10.1.2 Producer (`evaluation/zone_b/freeze_handoff.py`)**
```python
HANDOFF_SCHEMA: Final = "t2_03.freeze_handoff/1"
HANDOFF_RECIPIENT: Final = "zone_a.own_freeze_workflow"
HANDOFF_PURPOSE: Final = "OWN_T2_03_OOS_FINALIZE"
HANDOFF_EVENT_TYPE: Final = "ZONE_B_FREEZE_HANDOFF_ISSUED"

def issue_freeze_handoff(
    *,
    zone_b_ledger: AppendOnlyLedger,
    zone_b_paths: ZonePaths,
    zone_map: Mapping[ZoneId, ZonePaths],
    release_policy_path: Path,
    trust_anchors_path: Path,
    frozen_record: Mapping[str, Any],   # Zone A FROZEN payload: {"bundle": ..., "authorization": ...} (§10.2)
    cohort: CohortContract,
    candidate_id: str,
    clock: Clock = system_clock,
) -> dict[str, Any]:                    # signed envelope {"payload": {...}, "key_id": str, "signature_b64": str}
```
Producer는 쓰기 전에 다음을 **모두** 검증하고, 하나라도 실패하면 Zone B ledger와 파일에 아무것도 쓰지 않고 `HandoffRefusedError(code=...)`를 낸다(메시지·code에 private ID·지표·트레이스 금지):
1. `frozen_record.authorization`이 §10.2 서명 검증을 통과하고, 그 서명 payload의 `bundle_digest`가 `frozen_record.bundle`을 재계산한 digest와 같다. (`H_AUTH`)
2. `load_registration(ledger, cohort.cohort_id)`가 존재하고 `contract_sha256 == canonical_json_hash(cohort) == authorization.cohort_policy_sha256`, `code_sha256[candidate_id] == bundle.code_hash`, `approved_by == authorization.approver_id`, `release_policy_sha256 == authorization.release_policy_sha256`. (`H_REG`)
3. 연대기: `authorization.signed_at_utc <= cohort.frozen_at <= registration.registered_at < claim_timestamp`. claim은 `find_evaluation_claim(ledger, cohort_id)`의 timestamp. (`H_CHRONO`)
4. `completion_event(ledger, cohort_id)`가 존재하고 `verdict_ids[candidate_id]`의 `recorded_verdict(...)`가 단 하나, `stage == OOS_STAGE(4)`, 그 verdict의 `evidence_scope.candidate_id == candidate_id`, `card_version == authorization.card.version`. (`H_VERDICT`)
5. `ReleaseFilter(...).filter_and_record_release(verdict_id=..., recipient=HANDOFF_RECIPIENT, purpose=HANDOFF_PURPOSE)`를 정확히 1회 호출해 projection을 얻는다(필터 거부 시 `H_RELEASE`). 방금 기록된 release event(`RELEASE_EVENT_TYPE`, `recipient`, `purpose`, `candidate_id`, `released_sha256 == canonical_json_hash(projection)`)가 ledger에서 단 하나로 조회되어야 한다.
6. 같은 `(cohort_id, candidate_id)`에 `HANDOFF_EVENT_TYPE`이 이미 있으면 1–5를 다시 수행하지 않고 **저장된 envelope을 그대로** 반환한다(idempotency key `freeze_handoff:{cohort_id}:{candidate_id}`; release를 두 번 기록하지 않음). 저장본의 `bundle_digest`가 이번 입력과 다르면 `H_CONFLICT`.

**Envelope payload (정확히 이 키들, 추가 키 금지)**
| key | 값 | 출처 |
|---|---|---|
| `schema` | `HANDOFF_SCHEMA` | 상수 |
| `recipient`, `purpose` | 위 상수 | 상수 |
| `issued_at_utc` | producer clock | Zone B |
| `bundle_digest`, `authorization_digest` | §10.2 digest | 서명된 승인 |
| `card_id`, `card_version`, `card_identity_digest` | §10.6 | 서명된 승인 |
| `cohort_id`, `cohort_policy_sha256`, `release_policy_sha256` | registration | Zone B |
| `chronology` | `{frozen_at_utc, registered_at_utc, evaluated_at_utc, window_start_utc, window_end_utc}` | registration·claim |
| `stage` | `4` | verdict |
| `execution_status` | `VALID`/`INVALID`/`BLOCKED` | verdict |
| `evidence_status` | `SUPPORTED_IN_SCOPE`/`INCONCLUSIVE`/`REFUTED_IN_SCOPE`/`null` | verdict (UD-01 구분 보존) |
| `decision` | `ADVANCE`/`REJECT`/`DEFER`/`null` | verdict |
| `reason_codes` | 고정 enum 부분집합(`ECONOMIC_THRESHOLD_NOT_MET`, `INSUFFICIENT_EVIDENCE`, `NOT_SELECTED_BY_FROZEN_RULE`, `NON_ISOLATED_EXECUTION`, `LOOKAHEAD`, `EXPOSURE_UNVERIFIED`, `EVIDENCE_NOT_EVALUATED`, `EXECUTION_NOT_VALID`, `DECISION_NOT_ADVANCE`) | verdict 태그 ∩ enum; 그 외 태그는 버림 |
| `evidence_class` | `INDEPENDENT_OOS`/`HISTORICAL_PASS`/`NOT_EVALUATED` | verdict |
| `effective_disposition` | §10.3 표 | producer가 계산 |
| `released_projection` | 필터가 반환한 dict **그대로**(빈 dict 포함) | ReleaseFilter |
| `released_sha256` | `canonical_json_hash(released_projection)` | 계산 |
| `zone_b_commitment` | `HMAC-SHA256(handoff 개인키 seed에서 HKDF로 파생한 키, canonical(verdict_id, release_event_id, claim_id))` hex | Zone B 감사용, Zone A는 해석하지 않음 |

- `metrics_summary`는 cohort `release_fields`와 release policy가 허용해 `released_projection`에 들어 있을 때만 존재한다. governance 필드(`execution_status`, `evidence_status`, `decision`, `reason_codes`, `evidence_class`, `effective_disposition`)는 03 §6.2 lifecycle 결정에 필요한 고정 최소값으로, researcher projection과 별개다. private ID·raw 지표·로그·예외 문자열은 envelope 어디에도 없다.
- Producer는 envelope 전체를 `HANDOFF_EVENT_TYPE` 이벤트로 Zone B ledger에 append(`visibility="ZONE_B_INTERNAL"`)한 뒤 반환한다. Zone A로의 전달은 반환값(신뢰 controller가 인자로 넘김)으로만 하며 Zone B가 Zone A 경로에 쓰지 않는다.

**10.1.3 Zone A 검증 (`evaluation/freeze_trust.py`)**
```python
def verify_freeze_handoff(envelope: object, *, anchors: TrustAnchors) -> VerifiedHandoff: ...
```
- 최상위 키는 정확히 `{payload, key_id, signature_b64}`; payload 키는 위 표와 정확히 같음(누락·추가 모두 `HandoffInvalidError(code="A_HANDOFF_SCHEMA")`).
- `key_id`가 `anchors.zone_b_handoff_keys`에 있고 서명이 유효해야 함(`A_HANDOFF_SIGNATURE`). 인간 키로 서명된 envelope은 거부.
- `recipient == HANDOFF_RECIPIENT`, `purpose == HANDOFF_PURPOSE`(`A_HANDOFF_RECIPIENT`); `released_sha256` 재계산 일치(`A_HANDOFF_PROJECTION`); 각 enum 값이 domain 안(`A_HANDOFF_DOMAIN`); `effective_disposition`이 §10.3 표로 재계산한 값과 같음(`A_HANDOFF_DISPOSITION`).
- `VerifiedHandoff`는 deeply immutable(§10.9). 검증 함수는 파일·ledger를 읽지 않는 순수 함수다.
- 테스트는 Zone A 쪽 모든 경로에서 `assert_zone_boundary(ZoneId.ZONE_A, zone_b_ledger.db_path, zone_map)`가 `ZoneAccessDeniedError`인 zone map을 쓰고, Zone A 함수 실행 중 Zone B DB 파일이 열리지 않음을 확인한다(예: Zone B DB를 테스트 중 다른 이름으로 옮긴 뒤 finalize/report 성공, 또는 `sqlite3.connect`를 감시해 Zone B 경로 호출 0회).

### 10.2 인간 동결 승인 인증 (B4, M1, R-12)

```python
@dataclass(frozen=True)
class HumanFreezeAuthorization:
    payload: Mapping[str, Any]   # deeply immutable, keys exactly as below
    approver_id: str             # "human:<slug>"
    signature_b64: str

def build_freeze_authorization_request(
    *, zone_a_ledger: AppendOnlyLedger, card: HypothesisCard, strategy_file: Path,
    cohort_contract: CohortContract, release_policy_path: Path, approver_id: str, signed_at_utc: str,
) -> dict[str, Any]:            # canonical payload a human reviews and signs
def sign_freeze_authorization(payload: Mapping[str, Any], private_key: Ed25519PrivateKey, approver_id: str) -> HumanFreezeAuthorization
```
- Payload 키(정확히): `schema="t2_03.freeze_authorization/1"`, `approver_id`, `signed_at_utc`, `nonce`(32 hex), `card` (= §10.6 card identity block), `card_identity_digest`, `bundle_digest`(§10.9, `frozen_at_utc`·`approved_by_human` 포함 전체 bundle), `snapshot_digest`(그 두 필드를 뺀 13항목), `code_hash`, `spec_hash`, `cohort_id`, `cohort_policy_sha256`, `release_policy_sha256`, `is_evidence` (= §10.5 IS identity block), `pending_event_id`.
- Bundle은 request 단계에서 **기록과 입력으로만** 계산된다: `frozen_at_utc = cohort_contract.frozen_at`, `approved_by_human = approver_id`.
- **인간 신원 정의**: `approver_id`는 `^human:[a-z0-9][a-z0-9._-]{1,62}$`이고 `anchors.human_approvers`에 등록된 공개키로 서명이 검증되어야 한다. `load_trust_anchors`는 slug 또는 NFKC casefold한 `display_name`을 `[^0-9a-z]+`로 나눈 토큰 중 하나라도 예약 토큰 집합 `RESERVED_ACTOR_TOKENS = {llm, ai, agent, worker, bot, automation, orchestrator, scheduler, system, claude, codex, agy, antigravity, gemini, gpt, opus, sonnet, haiku, fable, luna, sol, neon, hydrogen, astra, zone, own}`에 있으면 그 항목을 거부한다. ledger의 actor 상수(`FREEZE_ACTOR`, `RELEASE_ACTOR`, `zone_b.*`)와 같은 문자열도 거부. Unicode display name(예: 한글)은 허용한다.
- **서명 수단**: 인간은 `uv run python -m evaluation.freeze sign --request <json> --key <pem> --out <json>`로 서명한다. CLI는 (a) `sys.stdin.isatty()`가 거짓이면 거부, (b) 암호화되지 않은 PEM 거부, (c) 비밀번호는 `getpass`로만 받고 인자·환경변수 경로를 두지 않는다, (d) 개인키 경로가 저장소 또는 어떤 zone root 안이면 거부한다. 워커는 비대화식(stdin null)으로 실행되므로 서명할 수 없다. 테스트는 CLI 대신 `sign_freeze_authorization`에 테스트 생성 키를 넘기고, CLI의 (a)(b)(d) 거부를 별도 테스트한다.
- **소비 시 재검증**: `approve_freeze`, `finalize_oos_and_mark_ready`, `build_candidate_report` 모두 FROZEN 기록의 authorization 서명을 재검증하고, payload의 `is_evidence`·`card`·`pending_event_id`·`cohort_policy_sha256`을 **현재 Zone A ledger 기록에서 다시 계산한 값**과 비교한다. 따라서 다른 ledger의 FROZEN payload를 유일한 기록으로 복사하면(B4 재현) IS evidence identity 또는 pending event id가 달라 실패한다. 서명과 무관한 self-computed hash, actor 문자열은 provenance 근거가 아니다.
- `human_approver` 이름 문자열 검사(§5.1)는 앵커 로더의 `T_ANCHOR_RESERVED_NAME`으로 일원화한다. 앵커에 없는 `approver_id`는 `F_AUTH_APPROVER`. `"LLM"`, `"AI"`, 빈 문자열은 패턴 불일치로 `F_AUTH_APPROVER`가 된다(별도 guard를 두지 않는다; 중복 guard는 생존 mutant를 만든다).
- 승인 1건은 1회만 사용: FROZEN idempotency key `own_freeze:{card_id}:{version}`; 같은 card version의 FROZEN이 이미 있으면 `F_ALREADY_FROZEN`. 소비 시 card version당 FROZEN이 정확히 1건이 아니면 `F_FROZEN_NOT_UNIQUE`.

### 10.3 권한 있는 OOS 종결 전이 (B2, M2, UD-01)

```python
def finalize_oos_and_mark_ready(self, *, frozen_bundle: FrozenBundle13, handoff: Mapping[str, Any]) -> OwnLifecycleState
```
- 호출자 입력 `filtered_release`와 `evidence_class` 인자는 **제거**한다. 결과는 오직 검증된 handoff에서 나온다.
- `effective_disposition` 표(producer와 Zone A가 같은 함수 `effective_disposition(...)`를 `freeze_trust.py`에서 공유):
  | 조건(위에서부터 첫 일치) | disposition | reason |
  |---|---|---|
  | `execution_status == INVALID` | `INVALID` | `EXECUTION_NOT_VALID` |
  | `execution_status == BLOCKED` | `BLOCKED_EXECUTION` | `EXECUTION_NOT_VALID` |
  | `stage != 4` | 거부(handoff invalid) | — |
  | `evidence_class == NOT_EVALUATED` | `REJECTED` | `EVIDENCE_NOT_EVALUATED` |
  | `decision == ADVANCE` and `evidence_status == SUPPORTED_IN_SCOPE` | `LIVE_PILOT_READY` | `null` |
  | 그 외 | `REJECTED` | verdict reason_codes(비면 `ECONOMIC_THRESHOLD_NOT_MET`가 아니라 `DECISION_NOT_ADVANCE`) |
  `released_projection`이 decision·class를 숨겨도 disposition은 governance 필드로 결정되므로 caller가 바꿀 수 없다(M2). 빈 projection은 서명된 `{}`이고, 서명 없는 `{}`·발명된 projection은 `A_HANDOFF_SIGNATURE`로 거부된다.
- Zone A 전이 기록(단일 append, Zone A ledger): `event_type = "OWN_OOS_OUTCOME"`, `actor = FREEZE_ACTOR`, `policy_version = FREEZE_POLICY_VERSION`, `node_id = card_id`, `idempotency_key = f"own_oos_outcome:{card_id}:{version}"`(판정 무관), payload 정확히 `{card_id, card_version, cohort_id, bundle_digest, from_state: "FROZEN", via_state: "OOS_EVALUATED", to_state, decision, evidence_status, evidence_class, reason, handoff, handoff_digest}`. `to_state/decision/evidence_status/evidence_class/reason`은 handoff에서 유도한 값과 같아야 한다.
- 쓰기 전 검사(모두 쓰기 전에, 실패 시 ledger 무변경): handoff 검증, `bundle_digest == digest(frozen_bundle) == FROZEN 기록의 bundle_digest`, card identity 일치, cohort 일치, §10.4 연대기, 기존 `OWN_OOS_OUTCOME`이 있으면 같은 `handoff_digest`일 때만 그 기록의 `to_state`를 반환(idempotent), 다르면 `F_OUTCOME_CONFLICT`. 로컬 lock(`exclusive_file_lock(<zone_a.root>/locks/own_freeze_{card_id}.lock)`)으로 검사와 append를 직렬화.
- **보고서 측 재검증**: `build_candidate_report`는 card version의 `OWN_OOS_OUTCOME`이 정확히 1건이고, 그 row의 `event_type`, `actor`, `policy_version`, `idempotency_key`가 위 상수와 같고, 내장 handoff가 다시 서명 검증되며, row payload의 `to_state/decision/evidence_status/evidence_class/reason`이 handoff 재유도값과 **모두** 같고, `to_state == LIVE_PILOT_READY`일 때만 진행한다. B2 재현(정확한 release와 ID를 가진 위조 `LIVE_PILOT_READY` 이벤트, payload `decision="REJECT"`)은 (i) 이벤트 타입/키 불일치, (ii) handoff 서명 부재 또는 (iii) disposition 불일치 중 하나로 반드시 거부되며, 거부는 파일·ledger 쓰기 이전이다.
- UD-01: `REJECTED` 기록은 `evidence_status`(`INCONCLUSIVE` vs `REFUTED_IN_SCOPE`)와 reason을 보존한다. 재활성화 큐·보존 상태를 만들지 않는다. 반환 상태는 `LIVE_PILOT_READY | REJECTED | INVALID | BLOCKED_EXECUTION`뿐이며 `SHADOW_ONLY`, `LIVE_PILOT`, `LIVE_CANDIDATE`, `EXPORT_PENDING`은 불가.

### 10.4 연대기 (B3)

용어: `S` = 서명 시각(`authorization.signed_at_utc`), `F` = `cohort.frozen_at`(bundle `frozen_at_utc`), `A` = Zone A FROZEN 이벤트 기록 시각(workflow clock), `R` = Zone B registration 시각, `E` = Zone B evaluation claim 시각, `W0/W1` = evaluation window 시작/끝, `EA` = `cohort.evaluation_at`.
1. `approve_freeze` 요구: `locked_cohort.created_at_utc <= S <= F <= A < EA` 그리고 `A >= FREEZE_PENDING 시각`. 위반 `F_CHRONO`.
2. **엄격한 사전 동결**: `cohort.evidence_scope.window_exposed_before_evaluation is False`(prospective 주장) 이면 `A < W0`와 `F < W0`가 **엄격히** 성립해야 한다. 같거나(equality) window 중간·이후면 **거부**(`F_CHRONO_PROSPECTIVE`). 결정 근거: T2_02는 `frozen < minimum`의 strict 규칙으로만 INDEPENDENT를 주므로, window 시작 이후 승인된 동결을 prospective cohort로 받아들이면 class가 caller 시계에 의존하게 된다. 거부가 HISTORICAL 강등보다 단순하고 반증 가능하다.
3. **역사 평가**: `window_exposed_before_evaluation`가 `True` 또는 `"UNKNOWN"`인 cohort는 `A >= W0`여도 승인할 수 있다. 이 경우 종결 시 handoff `evidence_class`는 반드시 `HISTORICAL_PASS`(또는 `NOT_EVALUATED`→REJECTED)여야 하고 `INDEPENDENT_OOS`면 `F_CLASS_CONTRADICTION`으로 쓰기 전 거부. 보고서는 §10.7의 HISTORICAL 경고 헤더를 단다.
4. 종결 요구: handoff `chronology.frozen_at_utc == F`, `S <= F <= R < E`, `A < E`(Zone A가 자기 FROZEN 시각으로 확인), `E >= EA`, `W0 < W1`, 그리고 `evidence_class == INDEPENDENT_OOS`이면 `F < W0` 및 `A < W0`. 위반 `F_CHRONO_OUTCOME`. 따라서 동결 전에 평가된 경우(E <= A)는 불가능하다.
5. 보고서 요구: report clock `>= ` `OWN_OOS_OUTCOME` 기록 시각, 그리고 handoff `issued_at_utc <= OWN_OOS_OUTCOME 시각`.
6. 테스트는 **진행하는 clock**(호출마다 단조 증가하는 iterator, 각 단계 시각을 명시)을 쓴다. 고정 clock 하나로 모든 단계를 같은 시각에 두지 않는다. 필수 케이스: `F == W0`(거부), `A == W0`(거부), prospective cohort의 window 중간 승인(거부), historical cohort의 window 이후 승인 + HISTORICAL_PASS(성공, 경고 헤더), historical cohort + INDEPENDENT_OOS handoff(거부), 평가 claim이 FROZEN 이전(`E < A`, 거부), `E == A`(거부), `S > F`(거부).

### 10.5 IS 게이트와 시행 회계 (B5, 03 §6.3(a)(c))

IS identity block(서명 payload `is_evidence`): `{pending_event_id, verdict_id, run_id, attempt, stage, card_id, card_version, root_id, campaign_id, spec_hash, code_hash, data_manifest_id, seed, metrics_digest, uncertainty_digest, trials}`. `trials = {trial_ids(sorted), N_raw, N_unique, N_hypothesis, family_N_raw, family_N_unique, family_N_hypothesis}`.
- FREEZE_PENDING은 card version당 정확히 1건, payload의 `verdict_id`가 Zone A `verdicts`에서 1건. (`F_PENDING`)
- verdict: `stage == 3`, `execution_status == VALID`, `evidence_status == SUPPORTED_IN_SCOPE`, `decision == ADVANCE`, `card_id/card_version/root_id/campaign_id`가 card·pending과 같음. (`F_IS_VERDICT`)
- run: `run_id == verdict.run_id`인 row 1건, **`run.stage == 3 == verdict.stage`**, `execution_status == VALID`, `card_id/card_version/root_id/campaign_id/spec_hash/code_hash`가 같음. (`F_IS_RUN`, 그중 stage 불일치는 `F_IS_STAGE`로 별도 code)
- 시행 회계: `trials`에서 `run_id == run.run_id`인 row가 1건 이상(`F_TRIALS_MISSING`), 각 row의 `card_id/card_version/root_id/campaign_id`가 일치하고 `N_raw >= 1`, `N_hypothesis >= 1`(`F_TRIALS_UNATTRIBUTABLE`). family 합계는 `(root_id, campaign_id)`의 모든 trial row 합; 그중 `card_id`·`run_id`가 null이거나 `runs`에서 같은 root/campaign의 row로 해소되지 않는 row가 하나라도 있으면 `F_TRIALS_UNATTRIBUTABLE`. `"UNKNOWN"` trials는 허용하지 않는다.
- metrics: verdict payload `metrics`에 `max_drawdown`, `calmar`, `sharpe`가 유한 실수로 있어야 함(`F_IS_METRICS`).
- 소비 시(종결·보고서) 위 block을 Zone A 기록에서 재계산해 서명 payload와 비교(`F_IS_DRIFT`).
- Negative test: run stage 2 + verdict stage 3, run_id 불일치, trials row 없음, trials row card_version 불일치, family에 unattributable row 존재, metrics 누락 — 각각 단독으로(다른 모든 입력은 유효) 해당 code로 거부되고 FROZEN 미기록.

### 10.6 Card identity와 lineage (M1)

- `card` identity block = `{card_id, version, root_id, parents, campaign_id, cycle_id, slot, sample_id, model_manifest_id, context_snapshot_id, silo, spec_hash}`; `card_identity_digest = canonical_json_hash(card.model_dump(mode="json"))`(전체 card).
- 승인 시 caller `card`의 전체 digest가 서명 payload와 같아야 하고, FROZEN payload에 card 전체 JSON을 저장한다. 종결·보고서는 caller `card`를 받더라도 **각 identity 필드를 개별 비교**(`R_CARD_<FIELD>` code 또는 단일 `R_CARD_IDENTITY` + 필드명 attribute)하고 전체 digest도 비교한다. 출력의 card/lineage 섹션은 FROZEN 기록의 card JSON에서만 채운다. spec hash에 포함되지 않는 필드(version, root, parents, cycle, campaign, context snapshot) 각각의 변경 테스트가 필요하다.

### 10.7 Candidate Report 스키마·렌더링·게시 (M3, M4, M5)

```python
def build_candidate_report(
    *, zone_a_ledger: AppendOnlyLedger, card: HypothesisCard, frozen_bundle: FrozenBundle13,
    report_inputs: CandidateReportInputs, parity_report: ParityReport | None,
    trust_anchors_path: Path, out_md_path: Path, clock: Clock = ...,
) -> Path
```
- `is_summary`, `oos_release`, `evidence_class`, `risk_items` 인자는 제거한다. IS 수치는 Zone A Stage 3 verdict 기록에서, OOS 결과·class는 `OWN_OOS_OUTCOME`의 검증된 handoff에서만 가져온다.
- `CandidateReportInputs`는 pydantic `extra="forbid"`, `strict=True`, 모든 하위 모델도 동일. 호출자가 줄 수 있는 것은 **기록되지 않는 서술 항목만**: `hedge_leg_margin_constraints: list[ConstraintItem]`, `known_limitations: list[str]`(1..50개, 각 1..500자), `exposure_notes: str | Literal["UNKNOWN"]`, `factor_betas: dict[str, float] | Literal["UNKNOWN"]`(키는 card `primary_estimand`/`benchmark`에 선언된 요인명만). 숫자 성과 지표(MaxDD, Calmar, Sharpe, ES, 회복기간, 연도별·stress 수익)는 caller가 줄 수 없다: Stage 3 verdict payload `metrics`/`uncertainty`에 해당 키가 있으면 그 값, 없으면 문자열 `"UNKNOWN"`. Stress episode 목록은 `silos/crypto/factsheet.yaml`의 `stress_episodes` 키 순서로 고정하고 값은 기록된 `metrics.stress_episodes[<key>]` 또는 `"UNKNOWN"`. Sizing overlay는 bundle `parameters`에 기록된 overlay 또는 `"NONE"`.
- 섹션 데이터(`REQUIRED_REPORT_FIELDS` 13개 유지)와 필수 하위 키:
  - `data_dependencies_and_pit`: `data_manifest_id`(IS run row; null이면 `"UNKNOWN"`), card `data_requirements`, PIT 조건, OOS window.
  - `execution_mode_and_cost_assumptions`: §10.8 검증된 cost 객체, primary와 base 열, zero-fee 참고 열(라벨 `REFERENCE_ONLY_NOT_DECISION_ELIGIBLE`).
  - `is_and_oos_results_with_evidence_class`: IS metrics·uncertainty, trials(§10.5 전체 숫자), OOS `effective_disposition`, `evidence_status`, `evidence_class`, `released_projection`(그대로), 적용한 선택 편향 보정(`cohort.adjustment`, `test_count`) 또는 그 한계 문자열.
  - `reproduction_and_parity`: **manifest와 재현 방법 필수** — `spec_hash`, `code_hash`, IS `run_id`, `seed`(없으면 `"UNKNOWN"`), `data_manifest_id`, cost scenario, 재현 명령 문자열, parity(`ParityReport` 모델 또는 `"NONE (parity not run)"`). OOS seed는 `"UNKNOWN"`(Zone A에 공개되지 않음).
  - 나머지 섹션도 각각 pydantic 모델; 누락·추가 키·도메인 밖 값은 `SchemaValidationError(code="R_SCHEMA", field=...)`.
- Markdown·JSON 두 출력은 같은 validated 모델에서 생성한다. JSON은 `{"header": {...}, "sections": {<13 field>: ...}, "manifest": {...}}`.
- **고정 헤더와 템플릿 고정 (M4)**: 헤더(제목, `Evidence class: <class>` 줄, HISTORICAL이면 다음 줄에 정확히 `HISTORICAL_PASS (NOT INDEPENDENT_OOS)` 경고)는 Python이 생성해 템플릿 렌더 결과 **앞에** 붙인다. 템플릿은 `evaluation/templates/candidate_report.md.j2`만 허용하며 파일 SHA-256이 모듈 상수 `TEMPLATE_SHA256`과 같아야 한다(`R_TEMPLATE`). 렌더 후 검사: 출력에 `<!--`, `-->`, `<details`, `<div`, `<span`, `<style` 없음; `## <field>` 헤딩이 각 필드당 정확히 1회, `REQUIRED_REPORT_FIELDS` 순서; 그 외 `#`·`##` 헤딩 없음; HISTORICAL 보고서는 경고 문자열이 정확히 1회이고 헤더 안에 있음; INDEPENDENT 보고서는 `HISTORICAL_PASS` 문자열 0회; HISTORICAL 보고서는 헤더 class 줄 외에 `INDEPENDENT_OOS` 0회. 위반 `R_RENDER`.
- **게시 (M5)** — card version별 직렬화와 재개 가능한 2단계:
  1. lock `<zone_a.root>/locks/own_report_{card_id}_{version}.lock` 획득 후 모든 검증(위 + §10.3 보고서 측 재검증) 수행. 검증 실패 시 파일·ledger 무변경.
  2. 기존 `REPORTED`가 없으면: 같은 디렉터리 임시 파일에 md/json 작성 → digest 계산 → 대상 경로가 이미 존재하면 거부(`R_PATH_EXISTS`) → `os.replace`로 게시 → `REPORTED` append(payload `{card_id, card_version, md_path, json_path, md_sha256, json_sha256, outcome_event_id}`, key `own_reported:{card_id}:{version}`) → `NEXT_RESEARCH` append(key `own_next_research:{card_id}:{version}`).
  3. 기존 `REPORTED`가 있으면 새 파일을 쓰지 않는다: 기록된 경로의 파일 digest를 검증(불일치 `R_PUBLISHED_TAMPERED`)하고, `NEXT_RESEARCH`가 없으면 append해 완료한 뒤 **기록된 md 경로를 반환**(호출자 경로가 달라도). 이것이 idempotent 재개다.
  4. 임시 파일은 `finally`에서 제거; 실패한 호출은 자신이 만든 파일만 지우고 승자의 파일은 건드리지 않는다.
  테스트: 두 스레드 barrier 동시 게시(서로 다른 경로) → 파일 쌍 정확히 1개, REPORTED·NEXT_RESEARCH 각 1건, 패자는 승자 경로 반환; `NEXT_RESEARCH` append에서만 OSError 주입 → REPORTED 1, NEXT_RESEARCH 0 → 다른 경로로 재호출 시 새 파일 없이 NEXT_RESEARCH 1건 완료.

### 10.8 비용 조건 검증 (Attempt 2 cost observation, D-04)

- 인식 가능한 execution term은 `silos/crypto/factsheet.yaml`에서 로드한다: `execution_mode ∈ {"taker", "maker", "multi_leg", "carry"}`; `maker`는 factsheet `capability_available: false`이면 `F_COST_CAPABILITY`(BLOCKED_CAPABILITY 의미)로 거부; `order_type ∈ {"TAKER", "MAKER"}`이고 `MAKER`는 `execution_mode == "maker"`에서만(그 외 조합은 `F_COST_TERM_UNRECOGNIZED`); `fill_policy ∈ {"NEXT_BAR_CLOSE"}`(T2_01 Trusted Runner 규칙: t에 결정, t+1 close 체결, `order_type="TAKER"`). 모듈 상수 `RECOGNIZED_EXECUTION_MODES`, `RECOGNIZED_ORDER_TYPES`, `RECOGNIZED_FILL_POLICIES`로 공개한다. 목록 밖 문자열(예: `"0% fee"`)은 `F_COST_TERM_UNRECOGNIZED`.
- **필수 cost**(없으면 `F_COST_MISSING`, `"UNKNOWN"` 불허): `primary.scenario == PRIMARY_COST_MODEL == "perp:stress/robust_1"`(perp), `primary.round_trip_fee_bp == 10.0`, `primary.round_trip_slippage_ticks == 2.0`, `base.scenario`(factsheet base), `execution_mode`. 값 불일치는 `F_COST_PRIMARY`.
- **선택 metadata**(venue fee tier, funding source, tick size source 등): 없으면 값 `"UNAVAILABLE"`로 기록하고 `unavailable_metadata: [key...]` 목록에 넣는다. `"UNKNOWN"`은 사용하지 않아 필수 누락과 구별한다.
- zero-fee(`perp:base/base`)는 `reference` 열에만, `decision_eligible: false`일 때만. primary 또는 base 자리에 오면 `F_COST_ZERO_PRIMARY`.
- 테스트: 각 필수 키 단독 누락, primary scenario만 교체, fee만 교체, ticks만 교체, `"0% fee"` order_type, `"0% fee"` fill_policy, zero-fee를 primary로, 선택 metadata 누락(성공 + `UNAVAILABLE` 표기).

### 10.9 불변 스냅샷 (m1)

- `FrozenBundle13`과 `VerifiedHandoff`, `HumanFreezeAuthorization`의 dict 필드는 `types.MappingProxyType`(내부 값도 재귀적으로 MappingProxyType/tuple), list 필드는 `tuple`로 저장한다. `dict`·`list`의 서브클래스를 쓰지 않는다(Attempt 2의 `dict.clear(bundle.thresholds)` 우회 차단). 생성자는 입력을 깊은 복사 후 동결한다.
- 직렬화는 명시적 `bundle_plain(bundle) -> dict`(새 dict/list로 thaw)와 `bundle_digest(bundle) = canonical_json_hash(bundle_plain(bundle))`.
- 테스트: `dict.clear(...)`, `dict.__setitem__(...)`, `list.append(...)`, `object.__setattr__` 대신 dataclass 필드 대입, 중첩 값 변경이 모두 `TypeError`/`AttributeError`/`FrozenInstanceError`이고 digest 불변. 입력 dict를 생성 후 변경해도 bundle digest 불변.

### 10.10 M6 근본 원인과 mutation-kill 계약

**근본 원인.** 두 attempt 모두 자체 테스트는 통과했으나 리뷰에서 실패한 이유:
1. 명세가 "인간 승인", "Zone B 판정 연결"을 *무엇으로 증명하는지*(provenance 수단)를 정의하지 않아, 구현자가 actor 문자열·self-computed hash·Zone B DB 직접 조회 같은 위조 가능하거나 경계를 위반하는 수단을 택했다. 테스트는 그 수단이 정상 경로에서 동작하는지만 확인했다.
2. 테스트 fixture가 정상 경로를 helper로 일괄 생성하고 negative 테스트가 여러 필드를 동시에 바꿔, 한 입력이 여러 guard에 걸렸다. 그래서 개별 guard를 꺼도 다른 guard가 같은 테스트를 실패시켜 mutant가 살아남았다(57개 중 16개 생존, 35개 미도달).
3. 대부분 assertion이 예외 **타입**만 확인하고 code·부작용 부재를 확인하지 않았다.
4. 위조 시나리오(유일 기록 교체, 완전한 모순 이벤트, 진행 clock)가 테스트 목록에 없었다.

**계약.**
- 모든 거부는 `code: str` 속성을 가진 예외로 낸다(`FreezeApprovalError`, `HandoffRefusedError`, `HandoffInvalidError`, `TrustAnchorError`, `SchemaValidationError`). 각 모듈은 `GUARD_CODES: Final[frozenset[str]]`를 공개한다. 하나의 code는 하나의 guard 조건 묶음에만 쓴다.
- 테스트 파일에 meta-test `test_every_guard_code_has_isolated_test`: 두 모듈의 `GUARD_CODES` 합집합의 각 code에 대해, `GUARD_TESTS: dict[str, str]`(code → test 함수명)가 존재하고 그 함수가 테스트 모듈에 있으며 함수 소스에 `code == "<CODE>"` 또는 `exc.value.code == "<CODE>"` assertion이 있음을 확인한다.
- 각 guard 테스트는: (a) 유효한 정상 fixture에서 **그 guard만** 위반하도록 한 입력, (b) 정확한 `code` assertion, (c) 부작용 부재 assertion(Zone A·Zone B ledger의 관련 테이블 row 수 불변, 출력 디렉터리 파일 목록 불변)을 포함한다.
- 도달 불가 guard는 삭제하거나, 타입 시스템이 보장하는 경우 주석으로 근거를 남기고 `GUARD_CODES`에서 제외한다.
- 리뷰어는 guard 단위(각 `if ...: raise` 또는 `_refuse(code)` 호출을 비활성화) mutation을 단독으로 적용해 `GUARD_TESTS`의 해당 테스트를 실행한다. **생존한 mutant 1개 = MAJOR.** 미도달 guard도 MAJOR.

**최소 guard → named test 표** (구현자는 확장 가능, 축소 불가):
| code | 모듈 | named test (단독 위반) |
|---|---|---|
| `T_ANCHOR_SCHEMA` | freeze_trust | `test_anchor_unknown_key_rejected` |
| `T_ANCHOR_DUPLICATE` | freeze_trust | `test_anchor_reused_public_key_rejected` |
| `T_ANCHOR_RESERVED_NAME` | freeze_trust | `test_anchor_reserved_actor_token_rejected` (예: `human:worker`, display `Claude Reviewer`) |
| `T_ANCHOR_KEY_ID` | freeze_trust | `test_anchor_key_id_mismatch_rejected` |
| `F_AUTH_SIGNATURE` | freeze | `test_freeze_rejects_unregistered_key_signature` |
| `F_AUTH_APPROVER` | freeze | `test_freeze_rejects_unregistered_approver_id` |
| `F_AUTH_BINDING` | freeze | `test_freeze_rejects_authorization_for_other_snapshot` (thresholds만 변경) |
| `F_ALREADY_FROZEN` | freeze | `test_freeze_second_approval_rejected` |
| `F_FROZEN_NOT_UNIQUE` | freeze | `test_consumption_rejects_duplicate_frozen_records` |
| `F_PENDING` | freeze | `test_freeze_requires_single_pending_record` |
| `F_IS_VERDICT` | freeze | `test_freeze_rejects_failing_is_verdict` (decision만 REJECT) |
| `F_IS_RUN` | freeze | `test_freeze_rejects_run_not_bound_to_code` |
| `F_IS_STAGE` | freeze | `test_freeze_rejects_stage2_run_with_stage3_verdict` |
| `F_TRIALS_MISSING` | freeze | `test_freeze_rejects_missing_trials` |
| `F_TRIALS_UNATTRIBUTABLE` | freeze | `test_freeze_rejects_unattributable_trial_row` |
| `F_IS_METRICS` | freeze | `test_freeze_rejects_missing_is_metrics` |
| `F_IS_DRIFT` | freeze | `test_sole_frozen_record_copied_from_other_ledger_rejected` (B4 재현) |
| `F_CHRONO` | freeze | `test_freeze_rejects_signature_after_cohort_frozen_at` |
| `F_CHRONO_PROSPECTIVE` | freeze | `test_prospective_cohort_freeze_at_window_start_rejected`, `test_prospective_cohort_mid_window_freeze_rejected` |
| `F_CLASS_CONTRADICTION` | freeze | `test_historical_cohort_with_independent_handoff_rejected` |
| `F_CHRONO_OUTCOME` | freeze | `test_evaluation_before_freeze_rejected`, `test_evaluation_equal_to_freeze_rejected` |
| `F_OUTCOME_CONFLICT` | freeze | `test_second_outcome_with_other_handoff_rejected` |
| `F_COST_MISSING` | freeze | `test_cost_missing_primary_fee_rejected` |
| `F_COST_PRIMARY` | freeze | `test_cost_primary_scenario_swapped_rejected` |
| `F_COST_TERM_UNRECOGNIZED` | freeze | `test_cost_zero_fee_order_type_rejected` |
| `F_COST_ZERO_PRIMARY` | freeze | `test_cost_zero_fee_as_primary_rejected` |
| `F_COST_CAPABILITY` | freeze | `test_cost_maker_without_capability_rejected` |
| `A_HANDOFF_SCHEMA` | freeze_trust | `test_handoff_extra_payload_key_rejected` |
| `A_HANDOFF_SIGNATURE` | freeze_trust | `test_handoff_unsigned_empty_projection_rejected`, `test_handoff_signed_by_human_key_rejected` |
| `A_HANDOFF_RECIPIENT` | freeze_trust | `test_handoff_wrong_purpose_rejected` |
| `A_HANDOFF_PROJECTION` | freeze_trust | `test_handoff_projection_digest_mismatch_rejected` |
| `A_HANDOFF_DOMAIN` | freeze_trust | `test_handoff_nested_decision_rejected` |
| `A_HANDOFF_DISPOSITION` | freeze_trust | `test_handoff_disposition_contradicts_verdict_rejected` |
| `H_AUTH` | freeze_handoff | `test_producer_rejects_bundle_not_matching_authorization` |
| `H_REG` | freeze_handoff | `test_producer_rejects_registration_approver_mismatch` |
| `H_CHRONO` | freeze_handoff | `test_producer_rejects_registration_before_signature` |
| `H_VERDICT` | freeze_handoff | `test_producer_rejects_missing_stage4_verdict` |
| `H_RELEASE` | freeze_handoff | `test_producer_propagates_release_refusal_without_handoff_event` |
| `H_CONFLICT` | freeze_handoff | `test_producer_second_issue_other_bundle_rejected` |
| `R_OUTCOME` | candidate_report | `test_report_rejects_forged_ready_event_with_authentic_release` (B2 재현), `test_report_rejects_actual_rejected_outcome` |
| `R_CARD_IDENTITY` | candidate_report | `test_report_rejects_card_version_change`, 그리고 root/parents/cycle/campaign/context snapshot 각각 |
| `R_SCHEMA` | candidate_report | `test_report_rejects_extra_input_field`, `test_report_rejects_numeric_metric_from_caller` |
| `R_TEMPLATE` | candidate_report | `test_report_rejects_modified_template` |
| `R_RENDER` | candidate_report | `test_report_rejects_duplicate_heading_render`, `test_report_rejects_hidden_banner_render` (렌더 검사 함수 직접 호출) |
| `R_PATH_EXISTS` | candidate_report | `test_report_refuses_to_clobber_existing_path` |
| `R_PUBLISHED_TAMPERED` | candidate_report | `test_report_resume_detects_tampered_published_file` |

추가 필수 positive/시나리오 테스트(code 없음): `test_zone_a_paths_never_open_zone_b_ledger`, `test_narrow_release_decision_only_disposition_from_handoff`, `test_verified_empty_projection_finalizes_with_governance_fields`, `test_historical_report_has_fixed_visible_banner`, `test_concurrent_publication_single_pair`, `test_resume_after_next_research_failure`, `test_snapshot_base_class_mutation_blocked`, `test_progressing_clock_full_lifecycle_to_next_research`, `test_rejected_outcome_preserves_inconclusive_vs_refuted`, `test_no_shadow_live_export_states_reachable`.

### 10.11 Attempt 1·2 리뷰 항목 → 계약 매핑

| 리뷰 항목 | 계약 |
|---|---|
| A2 B1 / A1 B4 Zone 경계 | §10.1 |
| A2 B2 / A1 B2 거부 판정 → 보고서 | §10.3 |
| A2 B3 / A1 B3, M1 연대기·class | §10.4 |
| A2 B4 / A1 B1 스냅샷·승인자 인증 | §10.2 |
| A2 B5 IS·시행 회계 | §10.5 |
| A2 M1 card identity | §10.6 |
| A2 M2 좁은 release | §10.1.2 표, §10.3 |
| A2 M3 / A1 M4 보고서 증거 | §10.7 |
| A2 M4 경고 가시성 | §10.7 고정 헤더 |
| A2 M5 / A1 M2 게시·경쟁 | §10.3 lock, §10.7 게시 |
| A2 M6 / A1 M6 테스트 강도 | §10.10 |
| A2 m1 불변성 | §10.9 |
| A1 M3 / A2 cost 관찰 | §10.8 |
| A1 M5 seed | §10.5 `seed`, §10.7 재현(OOS seed `UNKNOWN`) |
