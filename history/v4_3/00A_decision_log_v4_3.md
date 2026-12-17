# 00-A. Decision Log & Fixed Premises — V4.3 (V4.2 기반, §6에 V4.3 결정)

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
- canonical 문서 00~09(+10 changelog) 및 archive 보존 방식. V4.1·V4.2와 충돌할 때 V4.3 규칙 우선.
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

### 6.2 추가 확정 원칙
| ID | 원칙 | 채택 근거 |
|---|---|---|
| P13 | **Executable Research Cycle**: Own 연구는 `09`의 사이클·입출력·결정론적 갱신 규칙으로 실행한다. 06 카탈로그는 슬롯이 호출하는 도구다. | V4.2는 선택 정책·학습 규칙이 없어 구현자가 시스템 핵심을 임의 설계해야 했다 |
| P14 | **Process-level evidence**: 생성기·경로·모델·skill·메모리·협업의 효과는 same-spec placebo 대비 gap과 yield/$로만 주장한다. 개별 후보 성과나 모델 간 합의는 근거가 아니다. | Finding Alphas Ch.15 batch·noise 입력 yield test; Large Language Monkeys(검증기 없으면 선택 방법 정체) |
| P15 | **Evidence Ladder**: E0 Dev → E1 Historical(Stage 4) → E2 Shadow/parity → E3 LIVE_PILOT(소자본·kill rule·외부 승인) → E4 확대(외부). LIVE_PILOT 실적은 Stage 5 prospective 증거이며 실거래 승인이 아니다. | Revenue-first와 미래 증거 대기 사이의 공백(03 §6.3) |
| P16 | **Mechanism Fingerprint**: Own Hypothesis Card는 보조예측 ≥1, 경쟁설명 ≥2(비메커니즘 1개 포함)를 가진다. 보조예측은 기각 사유가 아니라 시험 대상이다. | 서사+우연 PnL(AI Slop) 통제, R-05와 양립 |

### 6.3 변경된 구현 기본값 (사용자 확정 수치 아님)
| ID | V4.3 기본값 | 대체한 V4.2 내용 |
|---|---|---|
| D-01 | 수익 경로 순서 WQ-first(Sprint 1에서 WQ Engine v0 우선 완성), Own 병행 | 05 §7 병렬 서술 |
| D-02 | Korea 데이터 PIT 실사를 Sprint 0 병행. 활성 판정은 P2 조건 그대로 | 05 §7 Sprint 2 "Korea 준비 시" |
| D-03 | EVRL: 로컬 Parquet + SQLite 11 테이블 + 주 모델 1 + Stage 0–3로 연구 개시. Drive·협업·Zone B 평가 실행은 필요 시점 | 05 §7 Sprint 0 선행 항목, 05 §3 전체 계약 선행 |
| D-04 | Stage 3 primary 판정은 Factsheet 비관 비용. 1.5x 일률 배수 재도입 아님 | 03 §3 "Lane별 현실 비용" |
| D-05 | 노출 단위 = (dataset_version, instrument-set hash, 월 단위 time bucket, zone, source kind), run manifest에서 자동 도출. Zone B release만 필드 단위 | 04 §3 세부 필드 |
| D-06 | 주 모델 1 + 반복 샘플링. 2nd provider는 Stage≥3 후보 감사 전용. model adapter는 실제 사용 시 생성 | 07 §1 3 provider adapter 선행 |
| D-07 | Matcher MVP = 태그 + spec hash + FTS5. LLM semantic matching Deferred | 07 §4 |
| D-08 | Drive·rclone은 협업 활성(Sprint 2+) 시. 단독 단계는 로컬 사본 + manifest | §4 Drive 항목의 적용 시점 |
| D-09 | 초기 코퍼스 = 실무자 자료 4종 + 핵심 논문 5–8편. 나머지는 gap queue | 06 §2.2 30편 예시의 선행 해석 |
| D-10 | WQ 제출은 계정별 batch approval. 자동 제출 OFF 유지 | 01 §6 건별 승인 해석 |
| D-11 | lifecycle state와 decision 분리, 매핑은 03 §6.2 단일 표 | 05 §4·03 §6 혼재 |
| D-12 | Budget throttle 80%(신규 생성 중단)/95%(read-only+보고) | 01 §2 규칙 부재 |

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
- same-spec placebo gap이 유효 생성기와 노이즈 생성기를 구별한다.
- Research Map 기반 슬롯·dedupe가 yield/$를 개선한다.
- WQ에서 LLM 템플릿 arm이 random-grammar arm 대비 eligible yield/$ 우위를 가진다.
- 2nd provider 감사가 동일 provider 감사보다 결함을 더 찾는다.
- Observation 패널 기반 R01 Card의 Stage 1 통과율이 다른 슬롯과 다른가.
- Cost-to-Move 임계가 False Negative를 과도하게 만들지 않는다(Random Audit로 감시).
- LIVE_PILOT 자본 cap에서 얻는 정보가치가 손실 한도보다 크다.

### 6.7 재논쟁 방지 메모
- "검정을 더 추가하자": 추가 검정은 03 §2.1 Trigger가 있을 때만 실행한다.
- "실무자 조언을 규칙으로": Pool B 휴리스틱은 사전등록 가설로만 들어온다(손절 다수, 사이징 등).
- "Korea가 실무자 수익원이니 즉시 ACTIVE": P2 유지. 데이터 실사(D-02)와 외부 실행 시스템 지원 확인 후 활성화.
- "Multi-model이 당연히 낫다": P9·P14에 따라 측정 전 가설이다.
