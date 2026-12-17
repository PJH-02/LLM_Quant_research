# Quant Research OS — V4.3.1 Final Freeze + Errata 1 (V4.3.1-E1) 패키지

상태: 구현 착수용 정본(설계). 구현·수익성은 검증하지 않았다. 실제 레포·데이터·운영 환경을 보지 않았으므로 구현 가능성도 검증되지 않았다. 판정과 조건은 `V4.3.1_Freeze_Report.md` §6.
E1은 V4.3.1의 정오표(국소 수정)이며 V4.4가 아니다. 그래서 파일명은 `_v4_3_1`을 유지한다. 정오표 이전 정본은 `history/v4_3_1/`에 있다.

## 읽는 순서
1. `00_project_context_and_handoff_v4_3_1.md` — 개요·범위·우선순위, §7 문서 계층(D04)
2. `00A_decision_log_v4_3_1.md` — §8 **사용자 확정 결정 UD-01~UD-04**, 확정 전제(P1~P12), 설계 원칙(P13~P20), 기각 대안(R-01~R-30), 구현 기본값(D-xx)
3. `09_research_cycle_and_learning_loop_v4_3_1.md` — 실행 루프 정본(EVRL-Lite 범위 포함)
4. `11_prompt_and_research_harness_v4_3_1.md` — Role·Prompt·Context·Harness 정본
5. `01`~`08` — 헌장, 사일로, 방어 엔진(Own lifecycle 03 §6.2, WQ 03 §7), 지식·평가 거버넌스, 아키텍처·구현 순서(05 §7), 공격·WQ 엔진, 협업·데이터, 인계 자료
6. `A_appendix_archive_v4_1_reference_v4_3_1.md` — V4.1 원문 발췌(REFERENCE ONLY)
7. `10_changelog_v4_3_1.md` — Part III: V4.3.1 → E1 변경 목록과 대체된 원문

## 그 밖의 파일
- `V4.3.1_Canonical_Research_OS.md` — 위 정본을 읽는 순서대로 결합한 통합본(내용 동일)
- `V4.3.1_Freeze_Report.md` — E1판: 항목별 명세(문제/수정/위치/시점/유예/검수), F/H/V 보존 상태, 최종 검수 1~15, 잔여 위험, 판정
- `archive_v4_1/` — V4.1 원본 8개(바이트 그대로)
- `history/v4_3/`, `history/v4_3_1/` — 이전 정본(바이트 그대로), `history/diff_v4_3_1_to_v4_3_1_E1.patch` — 정본 00~09·11·A의 정오표 diff

## 우선순위
사용자 결정 UD-01~UD-04 및 P1~P12 > V4.3.1-E1 본문 > Appendix A §A.2 판정 > archive 원문·V4.2·V4.3·V4.3.1 이전 본문. `crypto_research` 레포의 동결·승인 규칙은 그 레포가 정본이다.

## 문서 계층 (00 §7)
| 계층 | 파일 | Researcher 자동 검색 |
|---|---|---|
| Full Design Archive | Appendix A, `archive_v4_1/`, `history/`, changelog, Freeze Report | 제외 |
| Active Specification | 정본 00~09, 11 | 기본 제외. 구현자 참조, policy digest로 컴파일 |
| Runtime Policy | 구현 시 `policies/*.yaml` | Controller만 |
| Role/Task Prompt | 구현 시 `skills/` | Prompt Compiler가 주입 |

---

## 인계 체크리스트

### A. 코딩 전에 사용자가 정해 주어야 할 것
- [ ] 연구자별 월 AI·compute 예산과 경고·제한 비율(초기값 80%/95%, 01 §2)
- [ ] 사용할 모델 provider와 실행 형태(API / 구독 CLI)와 약관 확인. 모델 ID는 문서에 고정하지 않았다
- [ ] Own 첫 캠페인 mandate(시장·기간·cohort 사전등록 내용)와 Dev/IS/OOS 구간 정의
- [ ] Zone A/B/C를 분리할 OS 사용자 계정
- [ ] WQ 계정 목록과 각 계정의 공식 검사 확인 방법
- [ ] (협업 시) 참여자 사용권·ACL·공유 범위 합의

### B. 첫 구현 순서 (05 §7)
| 순서 | 항목 | 완료 조건 |
|---|---|---|
| 1 | 공통 Day-1: 연구자 로컬 예산 예약 원장(예약·해제·정산), Zone 권한, append-only ledger, prospective 수집 시작, `policies/doc_manifest.yaml` | 권한 거부 테스트 통과, 예약 초과 시 job 미실행 |
| 2 | **WQ W0**: GenomicWQB checkout·버전 고정, 기능 확인, **자동 제출 비활성화 또는 호출 경로 제거**, 계정별 검사 기록 방식·quota·동시성 확인 | 연구 OS의 어떤 경로에서도 submit 호출 불가 확인 |
| 3 | **WQ W0.5**: 기존 baseline 가동, SUBMITTABLE 보고, 비용·시행·검사 기록, 사용자 수동 제출 후 SUBMITTED 수동 기록 | 2번 확인 전에는 시작하지 않음. W1을 기다리지 않음 |
| 4 | **Own O0**: crypto_research checkout·테스트 baseline(read-only), 데이터 PIT inventory, 실행 방식별 비용 Factsheet | 원본 변경 0 |
| 5 | **Own EVRL-Lite**: 4 Role 최소 prompt + 핵심 skill, 제한된 EDA, 기존 backtest 호출, 최소 ledger(09 §5), 고정 슬롯 | Own Cycle 2회 완주(알파 성공은 조건 아님) |
| 6 | **O2 보호 평가 최소형**: Trusted Simulation Runner·Judge·Release Filter, cohort 사전등록·release 기록 | 첫 OOS 평가 전 완료. Dev 연구는 기다리지 않음 |
| 7 | WQ W1 / Full EVRL / 협업 | 실제 연구 기록이 생긴 뒤 |

### C. 구현 중 반드시 지킬 제약
- [ ] **WQ**: LLM·Scheduler·GA·Adapter·기타 worker에 실제 제출 권한을 주지 않는다. 시스템이 적격성 확인을 위해 제출하지 않는다. PENDING·ERROR·통신 오류·불완전 scrape는 SUBMITTABLE이 아니다(03 §7).
- [ ] **Own**: 종착점은 `LIVE_PILOT_READY` → Candidate Report → 다음 연구. Export·LIVE_PILOT 추적·kill switch·netting을 만들지 않는다(03 §6.3).
- [ ] 기준 미달·불확실 후보는 `REJECT`. 보존 Pool·재활성화 큐를 만들지 않는다. 최소 기록과 Lesson은 남긴다(03 §6.1, 09 §5).
- [ ] 경제적 기각(`INCONCLUSIVE + REJECT`)과 통계적 반증(`REFUTED_IN_SCOPE`)을 섞지 않는다.
- [ ] 노출된 역사 구간의 통과는 `HISTORICAL_PASS`이며 `INDEPENDENT_OOS`로 기록하지 않는다. 새 cohort_id ≠ 새 독립 증거.
- [ ] 평가·Evidence Budget·trial accounting은 연구자 로컬. 중앙 서버·전역 lock을 만들지 않는다. 노출 상속과 로컬 Zone B 격리는 유지한다.
- [ ] 데이터 누출·비용 누락·회계 오류·시행 수 누락을 허용하는 쪽으로 기준을 낮추지 않는다(EVRL-Lite도 동일).
- [ ] 연구 OS에 주문 key를 두지 않는다. 계정 비밀·토큰을 전송하지 않는다.
- [ ] Archive·changelog·history를 Researcher 검색 인덱스에 넣지 않는다.
- [ ] 측정하지 않은 성과·데이터 경로·예산·모델 ID를 지어내지 않는다.

### D. 검수 위치
| 영역 | 위치 |
|---|---|
| Research Cycle·Triage·슬롯·Lesson | 09 §6 |
| Prompt·Harness·attack capability fixture | 11 §13 |
| Zone·노출·검색 범위 | 04 §5 |
| 전체 acceptance | 05 §7 이후 검수 문단 |
| E1 항목별 최소 검수 | Freeze Report §1 |
