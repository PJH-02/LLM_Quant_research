# 00-A. Decision Log & Fixed Premises — V4.3.1 Final Freeze (V4.2 기반, §6 V4.3 결정, §7 V4.3.1 결정)

상태: 구현 착수용 기준. 사용자 명시 결정과 이번 감사에서 선택한 구현 기본값을 구분한다. V4.1 원문은 archive에 보존.

## 1. 기존 P1~P6 대조
| ID | 판정 | V4.2 정본 |
|---|---|---|
| P1 | 유지+명확화 | WQ 계약/외부 AI/API/GenomicWQB 이용 가능성은 기존 사용자 전제대로 재논의 제외. 사용자 직접 확인에 따라 WQ 알파의 연구자 간 공유 허용. 자체 투자와 WQ 자료·메모리·DB·자격증명 분리. 계정별 제출 적격성/보상은 별도. |
| P2 | 유지 | 5개 사일로, Crypto·WQ ACTIVE, Korea STAGED, US/FX BLOCKED_DATA. 데이터 준비 전 가짜 어댑터 금지. |
| P3 | 부분 개정 | 각 연구자 저사양 Modular Monolith, 별도 SQLite/OS 경계 유지. 복수 연구자와 Git/Drive 동기화 허용. 중앙 연산 서버/분산 DB/Kafka/K8s/Redis/전용 Vector DB 불필요. |
| P4 | 유지 | crypto_research main 동결, registry SSOT, read-only adapter. 기존 승인·lock/OOS 절차 우회 금지. |
| P5 | 부분 개정 | Legacy 2020/2021~23/2024 분할 유지. 신규 캠페인은 노출 감사 후 역사적 Research Pool/시간순 평가 설계 가능. 진정한 신규 미래 증거는 동결 이후 데이터. Prospective라도 결과 재열람 후 변형하면 독립성 상실. |
| P6 | 유지 | 발산 자유, 검증·판정 보수적. WQ와 Own 평가 목적에 따라 경량화. |

## 2. 추가 확정 전제
- P7 Revenue-first: 현재 통과 전략이 없으므로 최초 경제적 수익이 우선. WQ 보상과 실제 거래 순수익 모두 허용. 실현 사용 가능 순수익으로 연구비 재투자. Sharpe만이 아닌 Calmar/수익률/손실 고려.
- P8 Research-only: 실운용 시스템 별도. 연구 OS는 전략 Export 및 연구적 검증까지만. 펀드 레벨 위험관리·포트폴리오·OMS 구현 후순위/범위 밖.
- P9 Multi-model: 공통 방법론 + 모델별 Adapter, 역할별 선택. 모델명/버전/라우팅 효율은 실측 전 가설. 복수 모델 의견은 통계적 증거 아님.
- P10 Overlapping collaboration: 같은 자산군/연구 과제 중첩 탐색, 결과 상시 공유, 실패·상충·동일 가설 비교 및 독립 재현. Fresh Context로 수렴 통제. 데이터·평가 노출은 네트워크 단위로 추적.
- P11 Shared storage: 사용자 보유 Google Drive 5TB를 공동 데이터·대형 연구 산출물 저장소로 사용한다는 방향 채택. 계정 유형/권한/쿼터/성능 실사 후 마운트 구성. 원격 읽기와 무전송은 구별. 로컬 캐시 허용.
- P12 Finite evidence: 데이터 기간·레짐·비용 한계를 인정. 단계별 경제성 필터 및 Lane별 필수 검증, 부족한 증거는 INCONCLUSIVE/DEFER. 성과 과장 또는 사후 기준 완화 금지.

## 3. R-01~R-12 회귀 금지 재확인
| ID | 기각 대안 | 유지/개정한 대체안 |
|---|---|---|
| R-01 | 30개 Pod 물리 모듈·6중 강제 분류 | 3축+Lane; Pod 참고 카탈로그만 유지 |
| R-02 | IS Calmar 직접 최대화 | 경제성·MaxDD·Sharpe·Calmar 종합, Legacy Calmar 기준 유지 |
| R-03 | Residual-first/선형 원형 강제 | Residual 선택, 최소 자유도 원형 |
| R-04 | 5연속 실패로 중단 | 비용·권한·구현 결함·중복 반복만 bounded stop |
| R-05 | 설명 유창함/고상관/Alpha Payer 자동 기각 | Hard/Soft 분리, 코드-주장 감사, Random+Disagreement Audit |
| R-06 | Losing-Day만 Autopsy | 전체 기회 대칭 분석, 비용과 포기수익 |
| R-07 | 무제한 레짐/STAT_NULL 사후 구제 | Finite Regime Bank, 사전등록 조건부 가설, No Noise Rescue. Alpha Momentum/DD Ladder 중앙 배분은 별도 연구/외부 시스템 |
| R-08 | 상시 Wiki/전용 Vector DB | SQLite+FTS5+배치 Wiki/Skill |
| R-09 | 전체 1m Python callback/AST 단독 | 벡터화/제한된 event replay + OS 격리, Prefix/Future/Parity 검사. bar callback 자체가 필연적으로 O(T²)라는 주장은 하지 않음 |
| R-10 | 초기 AI PM 위원회/7-arm 동시/자동 조합 | PM 보류, 순차 저비용 Meta-Research; Multi-model 연구와 PM 투표 구분 |
| R-11 | 평가 중 Live Web | 지식 수집 별도 job, as-of/출처와 노출 기록, 평가/임의 코드 네트워크 차단 |
| R-12 | 매 Stage 인간 승인 또는 guard 우회 | Campaign Envelope로 Stage 0~3 자율; 동결·봉인·Export 인간 승인, WQ 제출 별도 |

추가 기각: 단일 점수 직접 최적화, 자산군별 배타적 팀 배분, Sharpe 리더보드 자동 모방, WQ에 Own Judge 강제, 전체 실운용 시스템 중복 구축, MiroFish 합성 에이전트 예측을 실증으로 처리, 단순 합산으로 MultiLeg 정책 해체, 공유 SQLite 파일, 공개 Git에 대용량 거래·원자료/키/봉인 결과 저장, 동일 기간 peer 결과를 독립 OOS로 계산.

## 4. 이번 감사에서 결정한 운영 기본값(사용자 확정 수치 아님)
- canonical 문서 00~11, Appendix A, 10 changelog 및 archive 보존 방식. V4.1·V4.2·V4.3과 충돌할 때 V4.3.1 규칙 우선.
- 2~3명 또는 동일인 독립 세션으로 협업 pilot; 상시 공유, 일부 Fresh Context. 예시 배분 40/40/20(독립/교차파생/재현), 필요에 따라 캠페인 내 사전 변경.
- 정적 Task-to-Model Router부터; 모델별 비용과 능력 비교는 작은 순차 실험으로 진행.
- 4종 예산, 최소 Gate 정책, 각 계정/노드 식별자와 데이터 노출 이벤트. 절대 수치 예산·기준은 캠페인 승인 전에 명시.
- Drive 원자료 읽기 전용, 연구 결과 immutable export, local SSD cache. rclone을 우선 검토하되 직접 다운로드 캐시가 더 효율적이면 그 방식 채택.
- Zone B 평가 책임자의 별도 인증/스토리지, 공유 로그에 평가 정보 미포함. 승인된 최소 Release는 노출로 기록. 0-bit 절대 보장은 주장하지 않음.
- 독립 연구자의 참여/IP·데이터 권한 합의, 계정 및 실운용 시스템 Export 인터페이스는 활성화 전 확인. 이는 새 아키텍처 설계가 아니라 운영 전제이다.

## 5. 변경 관리
사용자 확정 전제나 승인된 Legacy 정책은 AI가 변경하지 않는다. 새 발견/기술 결함은 change proposal에 변경 이유·영향·비용·노출·테스트를 적고 책임자가 승인한 후 새 policy_version을 적용한다. 기존 실패와 평가 결과는 삭제하지 않고 재분류 기록을 남긴다. 실험 시작 뒤 기준을 완화하여 기존 후보를 통과시키지 않는다. 통계적 무결성·보안 오류는 즉시 중단한다. 새로운 기능 아이디어만으로 구현 착수를 지연하지 않는다.

## 6. V4.3 결정 (V4.2 독립 Due Diligence 결과)

### 6.1 유지
- P1~P12 전부 유지. R-01~R-12 전부 유지. V4.3은 사용자 확정 전제를 변경하지 않았다.
- §4의 운영 기본값 중 아래 §6.3이 대체한 항목(D-xx)만 바뀌고 나머지는 유효하다.

### 6.2 추가 설계 원칙 (V4.3) — 사용자 확정 전제(P1~P12)가 아니라 정본 설계 규칙이며 §5 변경관리 대상. P14·P16은 §7.2에서 범위 정정
| ID | 원칙 | 채택 근거 |
|---|---|---|
| P13 | **Executable Research Cycle**: Own 연구는 `09`의 사이클·입출력·결정론적 갱신 규칙으로 실행한다. 06 카탈로그는 슬롯이 호출하는 도구다. | V4.2는 선택 정책·학습 규칙이 없어 구현자가 시스템 핵심을 임의 설계해야 했다 |
| P14 | **[V4.3.1 정정] 증거 층위 구분**: same-spec placebo는 저비용 고정 전략 진단이며 FDR 추정량·생성기 유효성 근거가 아니다. 생성·관측·선별·튜닝 절차의 오발견 경향은 full-pipeline synthetic replay로, 시장 증거는 동결 이후 prospective로만 주장한다. 생성기·모델·skill·메모리·협업의 효과 주장은 같은 과제·예산의 순차 비교(fixture·replay·비용 대비 산출물·WQ 실수령)로 하며 개별 후보 성과나 모델 간 합의는 근거가 아니다. | FA Ch.15 batch·noise 입력 test; Large Language Monkeys; 재감사 F01 |
| P15 | **Evidence Ladder**: E0 Dev → E1 Historical(Stage 4) → E2 Shadow/parity → E3 LIVE_PILOT(소자본·kill rule·외부 승인) → E4 확대(외부). LIVE_PILOT 실적은 Stage 5 prospective 증거이며 실거래 승인이 아니다. | Revenue-first와 미래 증거 대기 사이의 공백(03 §6.3) |
| P16 | **[V4.3.1 정정] Mechanism Fingerprint와 증거 status**: 구체적 메커니즘을 주장하는 Card는 판별 가능한 보조예측과 경쟁설명 ≥2를 가진다. 보조예측은 TESTABLE/PROXY_ONLY/DATA_REQUIRED/MECHANISM_UNRESOLVED로 구분하며, 자료가 없으면 메커니즘을 발명하지 않고 UNRESOLVED로 둔다(탐색 차단 아님). 최소 거래 표현과 falsifier는 항상 필수. 경제적 효과와 메커니즘 증거는 별도 판정하며 PILOT_ELIGIBLE은 보조예측 실제 통과를 요구한다. | AI Slop 통제와 메커니즘 발명 방지의 균형, R-05와 양립; 재감사 F07 |

### 6.3 변경된 구현 기본값 (사용자 확정 수치 아님)
| ID | V4.3 기본값 | 대체한 V4.2 내용 |
|---|---|---|
| D-01 | [V4.3.1 정정] WQ-first는 비용·보상 가설인 기본값이며 사용자 확정 순서·수익 보장이 아니다. 준비된 경로부터 가동, 다른 경로 완료를 기다리지 않는다. WQ는 기존 GenomicWQB 재사용이 전제(D-16, D-18) | 05 §7 병렬 서술 |
| D-02 | Korea 데이터 PIT 실사를 Sprint 0 병행. 활성 판정은 P2 조건 그대로 | 05 §7 Sprint 2 "Korea 준비 시" |
| D-03 | EVRL: 로컬 Parquet + SQLite 11 테이블 + 주 모델 1 + Stage 0–3로 연구 개시. Drive·협업·Zone B 평가 실행은 필요 시점 | 05 §7 Sprint 0 선행 항목, 05 §3 전체 계약 선행 |
| D-04 | Stage 3 primary 판정은 Factsheet 비관 비용. 1.5x 일률 배수 재도입 아님 | 03 §3 "Lane별 현실 비용" |
| D-05 | 노출 단위 = (dataset_version, instrument-set hash, 월 단위 time bucket, zone, source kind), run manifest에서 자동 도출. Zone B release만 필드 단위 | 04 §3 세부 필드 |
| D-06 | 주 모델 1 + 반복 샘플링은 **비용 기본값**이며 다른 모델 사용 금지가 아니다([V4.3.1] F08). 2nd provider는 최소한 Stage≥3 후보 감사에 쓰고, 이용 가능하면 독립 생성에도 쓴다. model adapter는 실제 사용 시 생성 | 07 §1 3 provider adapter 선행 |
| D-07 | Matcher MVP = 태그 + spec hash + FTS5. LLM semantic matching Deferred | 07 §4 |
| D-08 | [V4.3.1 정정] Drive는 실제 공유 필요가 생길 때 mount+cache benchmark 후 구성(Sprint 번호에 묶지 않음). 5TB 전체 복제 금지. 그 전에는 로컬 사본 + manifest | §4 Drive 항목의 적용 시점 |
| D-09 | 초기 코퍼스 = 실무자 자료 4종 + 핵심 논문 5–8편. 나머지는 gap queue | 06 §2.2 30편 예시의 선행 해석 |
| D-10 | WQ 제출은 계정별 batch approval. 자동 제출 OFF 유지 | 01 §6 건별 승인 해석 |
| D-11 | lifecycle state와 decision 분리, 매핑은 03 §6.2 단일 표 | 05 §4·03 §6 혼재 |
| D-12 | **[V4.3.1] D-17로 대체**(예산 종류별 예약·throttle). 원 문구: "Budget throttle 80%(신규 생성 중단)/95%(read-only+보고)" | 01 §2 규칙 부재 |

### 6.4 신규 기각 대안
| ID | 기각 대안 | 사유 |
|---|---|---|
| R-13 | RouteLLM 등 학습형 라우터 초기 도입 | README상 2모델·채팅 선호 데이터 기반, 연구 작업 비적합. 정적 라우팅+escalation 유지 |
| R-14 | TimesFM 3.0 가중치를 Export 대상 전략에 사용 | README상 3.0 가중치는 비상업·비프로덕션 라이선스(검토일 기준). 후보는 2.5(Apache-2.0) |
| R-15 | MiroFish를 MVP 가설 생성기로 도입 | 정확도 검증 자료 없음·고비용·AGPL |
| R-16 | 종료 조건 없는 verify-fix/autoresearch 루프 하네스 | 무한 retry 금지와 동일 취지 |
| R-17 | QuantMuse·ai-hedge-fund·LEAN 전체 프레임워크 도입 | 성숙도·목적 불일치, 부분 개념만 참고 |
| R-18 | 자동 탐색 결과에서 추가 기간 성과로 개별 알파를 골라 채택 | 선택에 쓴 구간은 OOS가 아니게 됨(FA Ch.15). batch 단위 판단 |
| R-19 | 지연 경쟁 이벤트·뉴스 LLM 실시간 매매를 Own 연구 대상으로 | 실무자 증언(우위는 속도, DART 0.1초 호출도 늦음). 개인 인프라 기준 BLOCKED_EXECUTION |
| R-20 | LLM이 Map 셀 상태·슬롯 배분·검정/비용/승격 정책을 직접 수정 | 자기평가·정책 오염. 결정론 규칙만 |

### 6.5 보류(Deferred)
Portfolio/PM 최적화, LLM semantic matcher, multi-provider adapter 세트, TSFM challenger, Wiki 자동 생성, Drive FUSE mount, L3 MM·리베이트 연구, MiroFish 시나리오.

### 6.6 구현 후 검증할 가정
- (V4.3.1 철회: same-spec placebo는 진단으로 재정의) full-pipeline synthetic replay의 DGP가 실제 생성·선별 절차의 오발견 경향을 의미 있게 드러낸다.
- Research Map 기반 슬롯·dedupe가 yield/$를 개선한다.
- (V4.3.1 수정) 기존 GenomicWQB 흐름에 knowledge-driven seeding, 이후 실패·peer 학습을 더하면 eligible/sim·eligible/$·신규 family가 늘어난다(F06).
- 2nd provider 감사가 동일 provider 감사보다 결함을 더 찾는다.
- Observation 패널 기반 R01 Card의 Stage 1 통과율이 다른 슬롯과 다른가.
- Cost-to-Move 임계가 False Negative를 과도하게 만들지 않는다(Random Audit로 감시).
- LIVE_PILOT 자본 cap에서 얻는 정보가치가 손실 한도보다 크다.

### 6.7 재논쟁 방지 메모
- "검정을 더 추가하자": 추가 검정은 03 §2.1 Trigger가 있을 때만 실행한다.
- "실무자 조언을 규칙으로": Pool B 휴리스틱은 사전등록 가설로만 들어온다(손절 다수, 사이징 등).
- "Korea가 실무자 수익원이니 즉시 ACTIVE": P2 유지. 데이터 실사(D-02)와 외부 실행 시스템 지원 확인 후 활성화.
- "Multi-model이 당연히 낫다": P9·P14에 따라 측정 전 가설이다.

## 7. V4.3.1 결정 (V4.3 후속 재감사·Harness·VibeQuant 방어 제안의 독립 평가)
근거표 전체(상태·위치·근거·비용·검수·운영 의존)는 `V4.3.1_Freeze_Report.md` §1. 재감사 제안(F/H/V)은 사용자 확정 결정이 아니며 본 절의 채택은 설계 규칙이다. P1~P12는 변경하지 않았다.

### 7.1 처리 요약
| 항목 | 결정 | 주 반영 위치 |
|---|---|---|
| F01 Same-spec vs full-pipeline null | ACCEPTED | 09 §0, §3.5–3.5b, 03 §2.1, 06 §6, P14 |
| F02 Exploratory Observation | ACCEPTED | 09 §3.1b, 06 §4.1, 11 §5–6 |
| F03 Map 중복·폐쇄 규칙 | ACCEPTED | 09 §3.4, §4.2, 04 §2 |
| F04 Cost-to-Move 전략별 해석 | ACCEPTED | 09 §3.4, 03 §2, 02 §3, 06 §5 |
| F05 GenomicWQB 재사용 | ACCEPTED | 06 §8, 05 §1, §7, 08, D-16 |
| F06 WQ 대조군 | ACCEPTED | 06 §8.5, D-18 |
| F07 Fingerprint 증거 등급 | ACCEPTED | 09 §3.2, 03 §2, §6.3, P16 |
| F08 경량 협업·모델 다양성 | ACCEPTED | 07 §1–2, §5, D-06, D-08, D-20 |
| F09 WQ elite·보상 정렬 | ACCEPTED | 06 §8.3–8.4, 03 §7 |
| F10 예산별 throttle | MODIFIED(토큰은 상한 예약) | 01 §2, D-17 |
| F11 Archive 정의 복원 | ACCEPTED | Appendix A |
| F12 정합성·구현 순서 | ACCEPTED | 전 문서, 05 §7, 11 §2.1 |
| H01 4 Role 유지·Skill 매핑 | ACCEPTED | 11 §4.0, §12, 01 §5 |
| H02 Prompt Compiler 6계층 | ACCEPTED | 11 §2, P17 |
| H03 단계별 Harness·root cap | ACCEPTED | 09 §3.1b, §3.6, 11 §6, D-13, D-14 |
| H04 Context Compiler·provenance | ACCEPTED | 11 §8, 09 §4.4, 04 §2 |
| H05 Market/Procedural 학습 분리 | ACCEPTED | 09 §4.5, P18 |
| H06 Prompt 효과 평가 | MODIFIED(실제 연구 이후로 시점 이동, fixture는 즉시) | 11 §13, 05 §7 (vi) |
| V01 시스템 단위 역류 차단 | MODIFIED(인간 전달은 자동 테스트 대신 절차·감사) | 04 §3–5, P18 |
| V02 Cohort·증거 예산 | ACCEPTED | 03 §5.1, 04 §4 |
| V03 Strategy Risk Fingerprint | MODIFIED(기존 운용 전략 비교는 외부 release 의존) | 03 §6.5, P19 |
| V04 Decay·비용 drift·중단 경계 | ACCEPTED | 03 §6.3, §6.6, 05 §6, P19 |
| V05 목표 오염 방어 | ACCEPTED | 11 §1, §13, 01 §5, P20 |
| V06 WQ reward 차이 선언 | ACCEPTED | 03 §7, 06 §8.6, P20 |

### 7.2 설계 원칙 정정·추가 (사용자 확정 전제 아님)
| ID | 원칙 |
|---|---|
| P14 | §6.2 정정본 참조(증거 층위 구분) |
| P16 | §6.2 정정본 참조(보조예측 status, 메커니즘 발명 금지) |
| P17 | **Prompt·Role·Context 분리**: prompt = 승인된 정책 digest + Role 계약 + Task Skill + Model Adapter + 승인된 context pack + 출력 schema이며 trusted controller가 컴파일한다. 프롬프트·모델 출력은 정책·평가·자본 권한이 없다. 모델이 공급한 ID·hash·성공 상태는 신뢰하지 않는다. 문헌·peer·도구 출력은 데이터다(11 §2). |
| P18 | **시스템 단위 평가 정보 통제**: 평가 노출은 후보뿐 아니라 prompt/skill version, routing·model config, mandate, 선택기, 인간의 연구 방향 지시, peer export, registry 상태·Shadow/LIVE 진출, retrieval index·cache, artifact metadata로 상속된다(04 §3). Stage 4/5·prospective·Zone B 결과는 prompt·skill·router 개선 입력이 아니다(09 §4.5). Cohort는 선택 규칙·후보 집합·기간·기준·release 규칙까지 policy·network 단위로 사전등록한다(03 §5.1). 새 ID 부여로 증거를 다시 독립으로 만들지 않는다. |
| P19 | **경제적 독립성과 Export 위험 경계**: 표현식·변형 다양성은 경제적 독립성이 아니다. 첫 Export 전에 Strategy Risk Fingerprint를 산출한다(03 §6.5). LIVE_PILOT·LIVE_CANDIDATE Export는 외부 시스템이 ExportRiskContract를 수용·ack한 뒤에만 승인한다(05 §6). 손실 cap·중단·청산·재가동은 외부 시스템 권한이며 pilot 교체로 합산 cap이 초기화되지 않는다. |
| P20 | **역할별 성공 기준과 append-only**: Director·Researcher·Engineer·Reviewer·Judge의 성공 기준을 분리하고 단일 성과 지표를 어느 역할의 목표로도 쓰지 않는다(11 §1). 원장은 append-only. WQ는 commercial 목적상 플랫폼 피드백 적응을 허용하되 Own 증거·순수 OOS로 표시하지 않는다. |

### 7.3 구현 기본값 변경 (사용자 확정 수치 아님)
| ID | V4.3.1 기본값 | 대체한 내용 |
|---|---|---|
| D-13 | Refinement 상한 = hypothesis root당 캠페인 내 Stage 1–2 refinement 2회. Card version 재생성으로 우회 불가. Lesson 파생 새 root는 새 정보 명시 + Search 예산 차감 | V4.3 09 §3.6 "Card version당 R=4, 초과 시 새 version". V4.1 01 §5.2 max 2를 root 단위로 복원 |
| D-14 | EDA: 질문당 최대 3회, 해석 1회당 다음 요청 최대 1개, Cycle 총 셀·시간은 mandate | 신규 |
| D-15 | Job 출력 schema repair 최대 1회, 원 attempt 보존 | 신규 |
| D-16 | **GenomicWQB no-submit**: 첫 실행 전 자동 제출 경로가 비활성이거나 계정별 batch approval gate 뒤에 있음을 확인(필요 시 그 부분만 패치). PENDING ≠ PASS, scrape fallback 결과는 CHECKS_UNVERIFIED, 제출 후 공식 상태 재조회 | README의 "PASS≥7·FAIL=0·ERROR=0이면 자동 Submit" 기본 동작과의 충돌 해소 |
| D-17 | 예산 종류별 예약·throttle(01 §2). 경고·제한 비율 초기값 80%/95%는 캠페인 전 선택 | D-12 |
| D-18 | WQ 비교 baseline = checkout의 기존 GenomicWQB 정상 흐름. Treatment = +knowledge seeding → +실패·peer 학습 순차. Random grammar는 진단 대조군 | V4.3 06 §8.3 "LLM arm vs random-grammar arm" |
| D-19 | Same-spec 진단은 적용 가능성 검사 후 실행(불가 시 NOT_APPLICABLE). Full-pipeline replay는 생성·선별·튜닝 정책을 기본값으로 채택하거나 개선을 주장할 때 1–2회 | V4.3 09 §3.5 |
| D-20 | 권리·ACL 합의 후 Sprint 0~1부터 수동 협업(개인 Git export, paired comparison) 허용 | V4.3 07 §2 Sprint 2 pilot |

### 7.4 신규 기각 대안
| ID | 기각 대안 | 사유 |
|---|---|---|
| R-21 | 봉인·OOS·Stage 4/5·Shadow/LIVE 결과에 적응하는 자동 prompt·skill·router 최적화, 종료 조건 없는 agent-to-agent loop | 평가 정보 역류(P18), 무한 loop(R-16) |
| R-22 | checkout으로 구체적 한계가 확인되기 전 GenomicWQB의 GA·AST·sim·cache·복구·선택 기능 재개발 | 중복 개발, 수익 경로 지연 |
| R-23 | 변형 수·AST 다양성·평균 저상관을 독립 알파 수나 분산 증거로 집계 | 공통 경제 위험 집중을 가림(VibeQuant/Bellman 회고 서술) |
| R-24 | Same-spec placebo 또는 그 통과율 차이를 FDR 추정·승격·확대·기각·배분 근거로 사용 | 선택 편향 미재현(F01) |
| R-25 | Map의 CLOSED·CROWDED 라벨을 연구 금지로 쓰거나 반증 scope의 합집합·교차 조합을 폐쇄 | 미반증 가설 차단(F03) |
| R-26 | 연구 OS에 실시간 kill·자동 청산·단순 net sum 위험 집계 구현 | P8, 외부 시스템 책임 |

### 7.5 재감사 제안 중 채택하지 않았거나 바꾼 부분
- V01 "승인 인간의 정보 전달 테스트": 구두·비기록 전달은 자동 테스트할 수 없다. `human_direction` event 기록 의무, release 수신자 기록, 새 cohort 요구, 감사로 대체했다(04 §4). 1인 운영에서 이 경로는 기술적으로 차단되지 않는 잔여 위험이다.
- V03 "추가 Export 시 기존 운용 전략과 비교 요약 제공": 연구 OS는 실운용 데이터를 보유하지 않는다. 자체 Export 후보 간 연구 시점 비교만 제공하고, 운용 전략과의 비교는 외부 시스템 또는 외부가 release한 승인 요약으로 한다.
- F10 "모든 필요 예산의 사전 예약": 토큰 사용량은 사전에 정확히 알 수 없으므로 상한 예약 후 정산한다.
- F01 "g를 Dev 배분에 사용": 슬롯 조정의 주 입력을 Stage 2 생존/비용·유효 Card 비율·유사 링크 비율로 바꾸고 same-spec 통과율은 보조 참고로만 둔다.
- H06 "prompt 효과 순차 비교": known-bug fixture 검수는 즉시, 효과 비교 실험은 실제 연구 기록이 생긴 뒤(05 §7 (vi))로 미룬다.

### 7.6 보류
자동 matcher·중앙 서비스·학습형 router, MAP-Elites(기존 novelty/Thompson 대비 비교 전), Drive mount(필요 전), prompt 효과 비교 실험, Zone B 자동화(첫 후보 전 최소형 외), Portfolio·Barra·OMS·중앙 netting, 대규모 학습.

### 7.7 구현 후 검증할 가정 (추가)
- GenomicWQB 실제 코드가 README 기능과 일치하고 no-submit 운용이 가능하다. README와 V4.1 archive의 모듈 목록 불일치가 버전 차이인지 확인된다.
- 외부 트레이딩 시스템이 ExportRiskContract 필드를 수용하고 ack를 반환할 수 있다.
- Strategy Risk Fingerprint의 요인 목록이 Crypto 후보의 주요 공통 노출(BTC beta, 변동성, 유동성, funding)을 드러낸다.
- root당 refinement 2회와 EDA 3회 상한이 유효 후보를 과도하게 막지 않는다(Random Audit·Reopen Audit로 감시).
- Full-pipeline replay가 축소 예산에서도 의미 있는 오발견 경향을 보여준다.
