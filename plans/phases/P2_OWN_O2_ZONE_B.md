# Phase 2 Plan: Own O2 보호 평가 최소형 (Local Zone B)

- **대상 Phase**: `P2` (`03 §5.1, §6.2–6.3`, `04 §3–5`, `05 §5, §6, §7.3 O2`, `UD-02`, `UD-03`, `P0-02`, `P0-05`)
- **선행 조건**: `T0_03`, `T0_06`, `T1B_05`, `T1B_06`, `T1B_07`, `T1B_08` 완료
- **소속 태스크**: `T2_01`, `T2_02`, `T2_03`, `T2_04`
- **목표**: 첫 OOS 평가 이전에 로컬 Zone B의 **4분리 신뢰 경계(Strategy Code / Trusted Simulation Runner / Trusted Judge / Release Filter)**, 연구자 로컬 Cohort 사전등록(`P0-02`), 시스템 단위 노출 상속(`P18`), 인간 동결 승인(`FREEZE_PENDING → FROZEN`), `evidence_class`(`INDEPENDENT_OOS` | `HISTORICAL_PASS`), 최종 **Candidate Report(`LIVE_PILOT_READY`)** 전달 흐름을 완성한다.

---

## 1. 아키텍처 및 신뢰 경계

```mermaid
flowchart LR
  T2_01["T2_01: Zone B Trusted Runner, Judge, Release Filter"] --> T2_03["T2_03: Freeze Workflow & Candidate Report"]
  T2_02["T2_02: Local Cohort & Exposure Inheritance"] --> T2_03
  T2_03 --> T2_04["T2_04: Canary Security & O2 Acceptance"]
```

---

## 2. Wave 스케줄

| Wave | 실행 태스크 | 설명 |
|---|---|---|
| **Wave 1** | `T2_01 \|\| T2_02` | Zone B 실행·판정·릴리스 필터와 로컬 Cohort·시스템 단위 노출 상속 그래프 병렬 구현 |
| **Wave 2** | `T2_03` | 인간 동결 승인 CLI/상태 전이, `evidence_class` 자동 분류, Jinja2 기반 Candidate Report 생성 |
| **Wave 3** | `T2_04` | 카나리 문자열 역류 탐지, 권한 우회 거부, O2 E2E 수용 테스트 |

---

## 3. 핵심 불변식 및 설계 제약 (`UD-02`, `UD-03`, `P0-02`, `P0-05`)
1. **Zone B 4계층 신뢰 경계 (`P0-05`, `T2_01`)**:
   - **Strategy Code** (untrusted): 승인된 code hash 검증 후 Docker Tier B 격리 컨테이너(`--network none`, Zone B read-only view만 마운트)에서 오직 시점별 신호(`TargetPositionPolicy`/`MultiLegPolicy` 의도)만 출력한다. Raw OOS 바 데이터나 타 전략 결과에 직접 접근할 수 없다.
   - **Trusted Simulation Runner**: Zone B 컨트롤러가 실행하며 시장 시계, 체결, 비관 비용, 계좌 NAV 회계를 직접 계산한다. Strategy Code의 예외/stdout은 raw 그대로 반환하지 않고 정제한다.
   - **Trusted Judge**: 사전등록된 Cohort 계약(`cohort_id`)을 적용해 `OOS_EVALUATED → LIVE_PILOT_READY | REJECTED`를 판정하고 Zone B 전용 SQLite(`zone_b_ledger.sqlite`)에 기록한다.
   - **Release Filter (`policies/release_policy.yaml`)**: Zone A로 돌아가는 모든 정보는 승인된 최소 필드만 허용하며 수신자·시점·목적·Cohort를 기록한다. 임의 로그, 트레이스백, 평가 원시 시계열 반환을 차단한다.
2. **`cohort_id` vs `evidence_scope` 분리 (`P0-02`, `UD-02`, `T2_02`)**:
   - 모든 Cohort 계약은 연구자 로컬에서 평가 전(pre-freeze) 잠근다.
   - 이미 노출된 구간(`window_exposed_before_evaluation == true` 또는 `UNKNOWN`)에서 파생 전략을 새 `cohort_id`로 재평가해도 **절대 `INDEPENDENT_OOS`로 분류하지 않고 `HISTORICAL_PASS`로 강등**한다.
   - 노출 상속은 후보(`card_id`)뿐 아니라 `artifact_refs`(`prompt_version`, `skill_version`, `model_manifest`, `routing_config`, `mandate_id`, `selector`, `human_direction`, `peer_export`) 그래프 전체로 전파된다.
3. **Own 초기 종착점 (`UD-03`, `T2_03`)**:
   - `FREEZE_PENDING → (인간 승인) → FROZEN → OOS_EVALUATED → LIVE_PILOT_READY → REPORTED → NEXT_RESEARCH`.
   - `LIVE_PILOT_READY`는 `CandidateReport` 생성·보고로 종료하며 `SHADOW_ONLY → LIVE_PILOT` 자동 전이, 외부 ACK, 실거래 킬 스위치, 포지션 네팅을 구현하지 않는다.

---

## 4. Phase 2 종료 게이트 (`P2 Exit Gate`)
1. `uv run python tools/dev_gate.py --phase-gate P2` exit code `0`.
2. 카나리 문자열 테스트(`T2_04`): Zone B raw OOS 데이터, 상세 에러 트레이스, PASS/FAIL 비트, ranking에 삽입한 카나리 문자열이 Zone A `ContextCompiler`·`FTS5`·프롬프트 트레이스에 유입되지 않음(또는 명시적 노출 상속 및 차단).
3. 동일 노출 구간에 새 `cohort_id`를 부여해도 `HISTORICAL_PASS`로 분류되고, `T0_06` 동결 이후 신규 수집 데이터 구간만 `INDEPENDENT_OOS`로 분류됨을 검증.
4. `human_direction` 이벤트 기록 없이 동결 후 mandate/정책 변경 시 거부됨을 검증.
