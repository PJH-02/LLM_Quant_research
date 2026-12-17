# 10. Changelog V4.2 → V4.3

- 작성일: 2026-12-15. 근거 Finding ID는 `V4.3_Due_Diligence_Review.md` Deliverable 2.
- 원칙: V4.2 본문은 삭제하지 않았다. 추가는 `[V4.3]` 표기로 원 위치에 삽입했고, **대체(replace)** 한 문장은 §B에 원문을 보존했다. 사용자 확정 전제(P1~P12)와 R-01~R-12는 변경하지 않았다.

## A. 변경 목록
| # | 문서 §위치 | 유형 | 내용 | 근거 |
|---|---|---|---|---|
| 1 | 09 (신설) | Add | Research Cycle·Card 스키마·Observation Scan·슬롯·Triage·Placebo·Lesson·Research Map·Process stats·MVP 테이블·acceptance | F-A01, A02, A03, A04, A05, A07, F-K02, K03, K05 |
| 2 | 00 버전·읽는 순서·정본 문장 | Replace | V4.3 정본, 09·10 추가 | — |
| 3 | 00 §4 | Add | V4.3 이력 | — |
| 4 | 00 §5 | Add | P0/P1/P2 재정의, WQ-first | F-I01, F-I09 |
| 5 | 00 §6 | Add | archive 부록 A 이관 조건 | F-I08 |
| 6 | 00A 제목, §4 첫 항목 | Replace | V4.3 우선 | — |
| 7 | 00A §6 | Add | P13–P16, D-01–D-12, R-13–R-20, 보류, 검증 가정, 재논쟁 방지 | Deliverable 5 |
| 8 | 01 §2 | Add | Budget throttle | F-I07 |
| 9 | 01 §3 | Add | 프로세스 수준 증거(P14) | F-A04 |
| 10 | 01 §6 | Add | LIVE_PILOT 승인, WQ batch approval | F-D04, F-W06 |
| 11 | 02 머리말, §1 Profile 참조, L1 표 셀 | Replace | 참조 오류(03 §3→§2.1/§4) 정정, 2×2·RPT 적용 조건 | F-D11 |
| 12 | 02 §2 KR 행 | Add | 실사 Sprint 0 병행 | F-I09 |
| 13 | 02 §3 | Add | Crypto 수익 경로 기본값(Cost-to-Move, ≥1h·A3·carry) | F-A09, F-I09 |
| 14 | 03 §2 Stage 0·1·2·3·6 셀 | Add | Cost-to-Move, 보조예측·placebo, Trigger, 비관 비용, LIVE_PILOT | F-A03, A04, A09, F-D02, D03, D04 |
| 15 | 03 §2.1 | Add | MVS + Trigger 표, R-18, 다중검정 1차 통제 | F-D02, D08, D09 |
| 16 | 03 §3.1 | Add | 비관 비용 primary, c*=margin | F-D03 |
| 17 | 03 §6 | Add heading | §6.1 제목 부여(본문 불변) | — |
| 18 | 03 §6.2 | Add | Lifecycle·decision 매핑 정본 | F-D10 |
| 19 | 03 §6.3 | Add | Evidence Ladder, LIVE_PILOT 요건, LIVE_CANDIDATE 조건 | F-D04, F-D05 |
| 20 | 03 §6.4 | Add | Sizing Overlay | F-D06 |
| 21 | 03 §7 | Add | WQ 엔진 참조, batch approval, random-grammar, CORR_BLOCKED | F-W01, W02, W06 |
| 22 | 04 §2 | Add | Learning state, SUSPECT 전파, Reopen, Pool A 공개문헌 사본의 WQ 사용 | F-K02, K03 |
| 23 | 04 §3 | Add | 노출 기록 단위 단순화 | F-D12 |
| 24 | 04 §5 | Add | 추가 acceptance | — |
| 25 | 05 §1 | Add | aarch64 스모크 | F-I04 |
| 26 | 05 §2 repo `research/` 행 | Replace | cycle·observation 추가 | F-A01, A02 |
| 27 | 05 §2 | Add | EVRL 최소 생성 범위 | F-I01 |
| 28 | 05 §3 | Add | MVP 스키마 | F-I02 |
| 29 | 05 §4 Own 상태 줄 | Replace | 03 §6.2 기반 상태열 | F-D10 |
| 30 | 05 §5 | Add | Sandbox 최소 구현 | F-I05 |
| 31 | 05 §6 Export 용도 | Replace | LIVE_PILOT 추가 | F-D04 |
| 32 | 05 §7 Sprint | Replace | V4.3 Sprint 0–3+ (EVRL) | F-I01, D-01–D-03 |
| 33 | 05 §7 검수 | Add | 09 §6 acceptance | — |
| 34 | 06 §1 | Add | 09 연결, 생성 방식 적용 조건 | F-A15 |
| 35 | 06 §2.3 | Add | B11–B14 | F-A11, F-D07 |
| 36 | 06 §2.4 | Add | 40/25/20/15 비율의 위치 한정 | F-A14 |
| 37 | 06 §3.1 표 R02·R05·R06 활성 시점 | Replace | Sprint 1(슬롯) | F-A08 |
| 38 | 06 §3.1 표 아래 | Add | 슬롯 규칙 주석 | F-A07 |
| 39 | 06 §4.1 | Add | Observation Scan | F-A02 |
| 40 | 06 §5 | Add | 지연 경쟁 gate, Cost-to-Move, Generator Grammar | F-A10, A12 |
| 41 | 06 §6 | Add | 프로세스 수준 평가 | F-A04 |
| 42 | 06 §8 | Add | WQ Commercial Attack Engine | F-W01–W04 |
| 43 | 07 §1 | Add | EVRL 라우팅, cli_worker, R-13 | F-M01, M02 |
| 44 | 07 §2 | Add | commit-reveal, 공유 Map, 집중도 감시 | F-C01, C02 |
| 45 | 07 §3 예시 `policy_version`, `evidence_status` | Replace | v4.3, REFUTED_IN_SCOPE | F-D10 |
| 46 | 07 §4 | Add | Matcher MVP | F-C03 |
| 47 | 07 §5 | Add | Drive 활성 시점 | F-I06 |
| 48 | 08 제목, §6 항목 1·2·4 | Replace | V4.3 읽기 순서, P1~P16·R-01~R-20, EVRL | — |
| 49 | 08 §1 | Add | 패키지 구성, archive 미수령·부록 A | F-I08 |
| 50 | 08 §4 | Add | 외부 레포 README 재확인 표 | 0.2 |
| 51 | 08 §5 | Add | 운영 조건 6행 | F-I10, F-M02, F-D03, F-I04, F-I08 |

## B. 대체된 V4.2 원문 보존
### 00 버전
```
- 버전: V4.2 / 2026-12-15 / 구현 착수용 기준 명세(설계 감사 결과, 구현·수익성 미검증)
```

### 00 읽는 순서
```
- 읽는 순서: 본 문서 → `00A_decision_log_v4_2.md` → `01`~`07` → `08_external_materials_and_bootstrap.md`.
```

### 00 정본 문장
```
**현재 실행 정책은 canonical V4.2가 정본**이다. 충돌 시 V4.2 우선.
```

### 00A 제목
```
# 00-A. Decision Log & Fixed Premises — V4.2
```

### 00A §4 첫 항목
```
- canonical 문서 00~08 및 archive 보존 방식. V4.1과 충돌할 때 V4.2 규칙 우선.
```

### 02 머리말
```
성과 Gate 및 Sprint 시점은 V4.2 03/05 우선.
```

### 02 §1 Profile
```
이에 맞춰 필수 통계 진단(`03 §3`)이 자동 매핑된다.
```

### 02 L1 셀
```
| 시계열 HAC / 날짜별 횡단면 HAC / Event-Date Cluster Bootstrap, 2×2 상호작용, RPT |
```

### 05 §2 repo
```
  research/{discovery,hypothesis,diagnosis,knowledge,allocation}/
```

### 05 §4 Own
```
Own: PROPOSED→TRIAGED→REGISTERED/LOCKED→IMPLEMENTED→RUNNING→DIAGNOSED→REJECT/DEFER/DERIVED/REFINED/FROZEN→HISTORICAL_GATE→SHADOW→EXPORT_ELIGIBLE→EXPORTED.
```

### 05 §6 Export 용도
```
Export 용도 `RESEARCH_REPLICATION | SHADOW_ONLY | LIVE_CANDIDATE` 구분.
```

### 05 §7 Sprint
```
- Sprint 0: 동결 checkout/테스트, 권한·데이터·노출·비용·AI 예산·Drive benchmark 실사, prospective collection 시작(가능 시장), corpus 원천 확보/최소 atom 컴파일, WQ 정책 snapshot. 캠페인 기준/비용/예산 승인. 기존 연구 훼손 없이 실행 가능한 최소 기반.
- Sprint 1: Own 자율 연구 1회 완주(관측→가설→검증→기각/파생), WQ 탐색 1회 완주(병렬 가능), common contracts/ledger/cost/sandbox/cheap Judge, static router, 초기 export schema. 반드시 알파 성공을 exit criterion으로 삼지 않음. 유망 후보가 먼저 나오면 동결/검증을 지연하지 않음.
- Sprint 2: 공동 연구 pilot(동일인 독립 세션 또는 2~3명), model adapters, continuous export/import, conflict/replication, wiki/skill, Korea 준비 시 activation, 필요한 parity/Shadow. 성과보다 비용·재현·유효 후보 수를 확인.
- Sprint 3+: 실제 승인된 전략 Export/실수령 WQ reward, 연구비 재투자, 순차 meta research, 필요 시장 확장. Portfolio/attribution research/TSFM 등은 유효 후보 누적 후 별도 투자 연구, 실운용 개발은 제외.
```

### 06 §3.1 R02/R05/R06 활성 시점
```
R02: Sprint 2 / R05: Sprint 2 / R06: Sprint 2
```

### 07 §3 예시
```
  policy_version: v4.2
  ...
  evidence_status: INCONCLUSIVE
  decision: REJECT
```

### 08 제목
```
# 08. 인계 자료 체크리스트 / Bootstrap / 참고 레포
```

### 08 §6
```
1. README 및 canonical 읽기. V4.1 archive는 배경과 참조 카탈로그; V4.2의 superseding rules 우선.
2. P1~P12 및 R-01~12 재논쟁 금지. ...
4. 가장 저비용인 자율 연구 캠페인 및 WQ 탐색을 완주. 설계 문서의 모든 후기 기능을 미리 구현하지 않는다.
```

## C. 생성 순서(구현자용)
1. 00 → 00A → 09 → 01~08 순으로 읽는다.
2. 부록 A(archive 이관)를 만든 뒤 03 §1·§6의 C0~C6·Finite Regime Bank 참조를 부록으로 연결한다.
3. 05 §7 Sprint 0 산출물(manifest·Factsheet·WQ snapshot·예산)을 `policies/`에 버전으로 둔다.
