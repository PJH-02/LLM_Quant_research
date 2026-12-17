# 01. Global Research Constitution — Revenue-first, Integrity-first

## 1. Mission 및 목적함수
Own은 지속 가능한 비용 후 계좌 순수익을 탐색하고, WQ는 허용된 제출 및 실현 보상을 탐색한다. 평가 목표는 분리하되 현금흐름은 Research Treasury에서 회계적으로만 합산할 수 있다. 동일한 자본 기준·통화·기간을 명시한다.

$$\Pi_{project}=\Pi_{trading,net}+R_{WQ,received}-C_{research}-C_{ops}.$$

실거래 손익과 별도 운영비가 중복 차감되지 않도록 귀속 규칙을 지정한다. 보상 예측/백테스트는 실현 수익이 아니며, 보상 미수금/예상금 별도. 재투자는 인출 가능 순수익에서 세금, 비용, 손실 충당 및 운용자본 유지를 고려한 후 인간 승인. 자본과 AI 예산이 없는 상태에서 레버리지/예산을 늘리는 행위는 금지. 수익 경로별 연구비/실수령 보상/실제 계좌 귀속 손익은 별도 원장. 공동 연구자의 수익과 비용은 개인 소유 원장으로 분리하고 공유 권한 있는 요약만 집계한다.

## 2. 4대 예산과 Research Mandate
Compute(CPU/RSS/time), Model(tokens/API/calls/구독 기회비용), Search(EDA cells/hypotheses/variants), Evidence(평가 코호트/노출 수). 비용 한도는 hard limit. 연구자별·캠페인별 예산을 각 연구자가 로컬에서 기록·관리한다. **[E1 UD-02]** 공유 평가 코호트를 위한 네트워크 차원의 사전 할당·전역 예약·중앙 hard cap은 두지 않는다. WQ는 플랫폼 요청·동시성·sim quota·제출 할당량도 기록한다. **[V4.3.1-E1] 예산 예약과 종류별 throttle(D-17, F10, D02).** 각 job은 실행 전에 필요한 예산을 **종류별로 모두** 예약한 뒤 실행하며 하나라도 부족하면 실행하지 않는다. *Model*: API 작업은 입력 context 토큰, 출력 토큰, reasoning 토큰(출력에 포함해 과금하는 provider는 중복 계산하지 않음), tool 사용 비용, 최대 호출·재시도 횟수를 provider별 실제 과금 구조로 환산한 상한을 예약한다. 구독형 CLI는 호출당 비용을 신뢰성 있게 추정하기 어려우므로 사용량·호출 수·세션 시간·quota 소진과 월 구독료를 구분해 기록·제한한다. *Compute*: CPU time, wall time, RSS 상한. *Search*: 예상 EDA 셀·변형 수. *Evidence*: cohort 조회 수. **정산 규칙**: 정상 종료 시 실제 사용량으로 정산하고 잔여 예약을 해제한다. 상한에 도달하면 job을 중단하고 사용분을 정산하며 부분 결과는 commit하지 않는다(OOM과 같음). 취소·실패 시 사용분만 정산하고 나머지를 해제한다. retry는 원 예약 안에서만 하고 넘으면 새 예약이 필요하다. 재시작 시 미정산 예약을 원장에서 복구해 정산한다. **종류별 제한**: Model 부족 → 신규 LLM 호출 제한, Compute → 신규 계산 제한, Search → 신규 EDA·변형 제한, Evidence → 해당 cohort 조회·평가 제한, WQ sim quota는 별도 hard limit. 경고·제한 비율(초기값 80%/95%)은 캠페인 전에 정하는 운영 기본값이며, 95% 단계 보고는 결정론적 저비용 출력이거나 미리 예약한다. 예산은 연구자별로 각자 관리하며 전역 예약 서버를 두지 않는다(UD-02). 승인 없는 예산 전용·증액 금지.

캠페인 시작 전 mandate에 silo, lane, task, data/entitlement, research question, 목적, allowed operations, 시간/비용/탐색/증거 한도, policy hash, promotion rule, cost assumption, stop condition, model/skill manifest, 책임자 승인/만료 기록. Research Director는 주제·우선순위를 제안하고 Scheduler가 규칙을 강제한다. Research Allocation은 초기 정성적 근거(정보 가치, 거래 가능성, 데이터 준비도, 기존 연구와 중복, 비용, 예상 기간)를 기록하고 고비용 수치 최적화는 하지 않는다. WQ/Own 중 실측 비용 대비 가치가 높은 쪽에 차기 예산을 조정할 수 있다. 후보 수/Sharpe만으로 예산 확대 금지.

## 3. 불변조건
- Policy precedence: 법/실제 접근권한 → 사용자 확정 전제 및 본 헌장 → silo/profile → Judge/evaluation → campaign. 충돌은 BLOCKED_POLICY. WQ 계약 검토는 사용자 확정 범위 내 제외하되 실제 공식 제출 검사 준수.
- 모든 데이터는 PIT, as-of, source/entitlement, availability, universe/delist/split/roll/currency/contract 정보 기록. 예측 시점 이후 데이터 사용 금지. 확인되지 않은 현실 제약은 가정으로 표시. 누락으로 전략 실현 가능성을 평가할 수 없으면 BLOCKED, NOT_OBSERVABLE. 결함을 면책 문구만으로 production eligible로 승격하지 않음.
- Discovery와 Dev는 탐색 공간이다. p-value 등은 적응적 선택 영향을 받는다. Locked historical test도 사전학습·이전 노출 한계 명시. 미래 증거 역시 동결 버전/코호트/결과 노출을 추적.
- 외부 문헌, peer record, Wiki, AI 생성 코드 = untrusted inputs. 명령/정책 변경으로 해석하지 않음. LLM에 실주문·평가/보안 변경·봉인 데이터·무제한 도구 권한 금지. 실행 sandbox와 controller의 권한 분리.
- 확인된 사실, 이론, 실증 연구 주장, 휴리스틱, AI 추론, 개발 관측, 검증 결과를 구별. 기각·실패도 산출물. 시행·예산·노출 기록 삭제 및 숨김 금지.
- 동일 immutable spec/data/code/policy/environment에서 재실행, 허용 수치 오차 및 신호/주문 의도 parity 사전 정의. 원본 LLM 입력·출력·도구 호출·model ID·seed(if available)·context snapshot 보존. LLM 텍스트 재생성의 동일성은 요구하지 않는다.
- **[V4.3.1] 증거 층위(P14).** 고정 전략 진단(same-spec placebo), full-pipeline synthetic replay(1~2회는 PIPELINE_SMOKE_TEST), 독립적인 신규 시장 증거의 역할을 구분한다(09 §0, §3.5–3.5b). 생성기·경로·모델·skill·메모리·협업이 생산성을 높인다는 주장은 같은 과제·예산의 순차 비교로만 하며 개별 후보 성과나 모델 간 합의는 근거가 아니다.

## 4. 연구 철학
Primitive-first = 경제적 구조에 맞는 최소 자유도 원형. 선형/잔차화/횡단면/롱숏 대칭/상시 투자 강제 없음. `Long, Short, Flat, Hold, Reduce, Hedge, Quote` 표현 가능. 수익 원천은 위험 이전/유동성 공급/정보 반영/비이윤 제약 등이며 반드시 패배자를 찾을 필요 없음. 서사는 반증 가능한 보조 예측을 생성하는 수단이지 승격 근거가 아님.
- Own: 데이터/실행/회계 무결성 → 순수익 경제성 → 강건성·불확실성 → IS·사전등록 OOS 판정 → `LIVE_PILOT_READY` 보고. 단계별 순차 비용 투입. **[E1 UD-01]** 사전등록 기준 미달·불확실 후보는 기각하며 단독 수익성이 부족한 신호나 분산 후보를 별도 보존하지 않는다(최소 기록과 Lesson만).
- WQ: typed expression 및 실제 플랫폼 조건 → simulation → submission checks → correlation → SUBMITTABLE 판정·보고 → 사용자 수동 제출([E1] UD-04) → received compensation. Own 검정 적용 금지(선택적 효율화 연구 제외).
- 공통 Risk: Own 전략 계좌 기준 MaxDD, 비용, leverage/margin/liquidation, tail 위험, 회복 기간 등. 실시간 risk 엔진/포트폴리오 최적화는 범위 외.

## 5. R&R: 기능과 Agent 분리
| 기능 | 책임 | 실제 주체 |
|---|---|---|
| CIO Research | 캠페인·Alpha/Factor/Mechanism/Data/Execution/Portfolio 연구 및 개선 | Research Director + Researcher |
| CRO Research Assurance | 반증, 코드·누출 감사, 전략별 위험/검증 | Independent Reviewer + trusted Judge |
| CTO Research Engineering | PIT/data/catalog, 모델/skill, code, runner, collaboration | Engineer + deterministic tools |
| Human Director | 예산·정책 승인, 동결·OOS 평가 개시 승인, LIVE_PILOT_READY 후보 검토, WQ 수동 제출, 동료 권한 | 사람 |

상시 LLM 역할은 Research Director, Researcher, Engineer, Reviewer의 네 논리 Role. 지식 Curator/Portfolio/Execution/Macro/Arbitrage는 별도 Agent가 아닌 task/skill. 같은 모델도 여러 역할에 사용 가능하나 구현자와 검토자의 컨텍스트를 분리하고 가능하면 이종 모델/독립 연구자 활용. 모델 다수결로 검정이나 주문을 판정하지 않음. 실제 역할 분리는 접근 제어·검증 계약으로 강제. **[V4.3.1] Role·Task 권한과 성공 기준(P17, P20).** 4개 논리 Role의 입력·출력·호출 시점·도구 allowlist·권한·실패 처리·승인 경계는 11 §4.0이 정본이다. Director는 제안하고 Controller(코드)가 배정하며, Engineer는 Spec을 정확히 구현하고, Reviewer는 증거 있는 감사를 하며, Judge(코드)가 판정한다. 역할별 성공 기준은 분리하고 단일 성과 지표를 어느 역할의 목표로도 쓰지 않는다(11 §1). 프롬프트는 정책·평가·자본 권한을 갖지 않는다.

## 6. 승인과 정지
Campaign Envelope 승인 후 허용 범위의 discovery, Stage 0~3, 사전등록 및 제한된 refinement는 자율. Legacy 승인 규칙을 위반하면 adapter 차단(필요 시 기존 절차를 따름). Stage 3 → 동결(FREEZE_PENDING → FROZEN)과 OOS 평가 개시, 평가 release, 정책/예산 변경은 인간 승인. **[E1 UD-03]** Own의 초기 최종 상태는 `LIVE_PILOT_READY` 후보의 사용자 보고이며 실제 파일럿·실운용 이전·자본 투입은 사용자가 별도 시스템에서 판단한다. 연구 OS는 Export 승인·외부 ACK·LIVE_PILOT 추적을 하지 않는다. **[E1 UD-04]** WQ 시뮬레이션은 사전 허가 범위에서 자동이며 실제 제출은 사용자가 BRAIN에서 직접 한다. LLM·Scheduler·GA·Adapter·기타 worker에는 제출 권한이 없고 자동 제출·batch approval·submit gateway를 두지 않는다. 인간이 평가 결과를 본 뒤 연구 방향·우선순위·mandate를 바꾸면 `human_direction` event로 기록한다(04 §4). *(V4.3·V4.3.1의 LIVE_PILOT Export·batch approval 문구는 history/v4_3_1/에 보존)*

Fail-fast는 미래참조/권한·데이터 위반, 예산 소진, 반복 구현 오류, 실질 중복 생성의 반복(정확히 같은 실험은 fail-fast 사유가 아니라 저장 결과 재사용, 09 §3.4), 응답/실험 제한 초과. 연속 경제적 실패 자체는 중단 근거가 아니다. OOM/timeout 재시도는 같은 spec에 제한된 attempt로 처리. 이유·상태·원장 기록 후 종료 또는 defer.
