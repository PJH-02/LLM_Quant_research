# 03. Defense Engine — Own Judge / WQ Judge / 경제성 및 평가 무결성

## 1. Own 표현 및 복잡도
공통 개념: 관측 피처·시장 상태·계좌/재고 상태 → edge/conditional distribution → action policy → 거래의도. TargetPositionPolicy는 compute_forecast(data, state)와 signal_to_position(signal, state, constraints); OrderEventPolicy는 estimate_edge와 propose_orders; MultiLegPolicy는 estimate_spread/carry와 propose_trade_group. 필수 기능과 비용, state update, hedge/legging 제약을 스키마에 선언한다. Winsorize/Vol scaling/EMA/No-trade buffer는 선택적 변환이며 일괄 강제하지 않는다. BrainExpression은 별도 L4.

C0 primitive를 출발점으로 두고 C1~C6은 V4.1 §1.2의 방법 카탈로그만 사용. 모델 도입은 statistical df/parameter count, computational RSS/latency/cost, adaptive choices/trials를 분리 평가. 간단 Bayesian/Kalman 등을 복잡한 모델이라고 일괄 금지하지 않음. MVP는 단순 정책 우선. Frozen pretrained model은 후속 challenger이며 모델 가중치/학습 데이터 overlap/cutoff unknown/라이선스/추론 비용을 기록. Fine-tune 또는 고비용 ML은 독립 증분 가치와 예산 승인 후.

## 2. Own 순차 검증 Stage (Legacy 별도)
기존 Stage 0~6 번호 유지하여 migration 비용 최소화. 기존 V4.1 정량표는 카탈로그이며 신규 OS 공통 Gate로 사용하지 않는다. 각 캠페인은 등록 전에 primary estimand, direction/null, cost, horizon, evaluation windows, threshold, dependence, multiple family, budget, required diagnostics, missing-data action을 잠근다. 미지정 필수 값이면 실행 차단. 비용 단위 통일, 계좌 NAV 기준. 과거 Legacy는 기존 기준 그대로 평가하고 신규 Judge가 이를 완화하거나 우회하지 않음.

| Stage | 역할 | 필수 판단 |
|---|---|---|
| 0 Feasibility | 데이터·시계·거래/권한·capabilities | PIT·execution 가능, spec lock, 관측/사건 개수 및 예상 검정력 기록. 부족하면 defer/탐색용. 일간30/장중100 고정 gate 삭제. **[V4.3]** Cost-to-Move prior 기록(09 §3.4). 검정력 부족이더라도 보조예측 시험 가능·저비용이면 `PILOT_ELIGIBLE` 표시 가능(§6.3). |
| 1 Signal | primitive signal/edge | 사전 정의된 baseline, horizon/반응/효과, 코드-주장 consistency, Prefix/Future audit. 적응 Dev p는 descriptive. RPT diagnostic only. **[V4.3]** 보조예측(Mechanism Fingerprint)을 primary와 별도 판정, same-spec placebo 백분위 기록(09 §3.5). |
| 2 Robustness | 검증할 만한 후보 | 시간순 fold, 비용/레짐·horizon·이웃 parameter 등 가설별 필수 항목. 효과·표본 한계 명시. 상호작용 가설만 2×2 필수. **[V4.3]** 추가 항목은 §2.1 Trigger에 해당할 때만. 연도별·Stress Episode 표 기본 산출. |
| 3 Executable Policy | 현실적 순손익/위험 | 다음 가능 시점 체결·비용·funding/borrow/roll 등 반영, baseline 및 사전등록 경제성/MaxDD 기준, 대칭 Autopsy. 상관·비용·tail·효과 불확실성 기록. 경제성 없는 후보 reject/defer/signal pool. **[V4.3]** primary 경제성 판정은 Factsheet 비관 비용(§3.1), c* 병기. |
| 4 Frozen historical gate | 동결 정책 별도 평가 | 코드·데이터·정책·비용·모델·선별 및 코호트 hash pin, 고정 기준 적용. exposure 여부와 실제 release 기록. `HISTORICAL_PASS` ≠ 순수 OOS. |
| 5 Prospective Shadow | 새로운 시간의 평가 | 동결 후 새로운 데이터, parity, operational integrity 및 실현 가능한 성과. 관측 기간/사건 수/위험 기준을 사전등록, 검정력 부족이면 defer. 30~90일 일률 의무 아님. |
| 6 Export | 전략 전달 | 완전한 package/승인/외부 인터페이스 검증. `EXPORT_ELIGIBLE`는 승인된 목적에 한정. 실거래 권한은 외부 시스템 책임. Canary/production은 연구 OS에서 실행하지 않음. **[V4.3]** 용도에 `LIVE_PILOT` 추가(§6.3). |

Stage 1에서 예측/edge가 양호해도 Stage 3 비용 후 부진하면 `SIGNAL_POOL`(포트폴리오 연구용) 보존 가능. 분산 슬리브와 DORMANT_UNLOVED는 후속 연구 큐이며 손실 전략을 현재 수익성 후보로 승격하는 예외가 아님. Dev에서 빠른 경제성 pre-screen을 Stage1~2에 사용할 수 있지만 정책/파라미터 선택 시행으로 기록. 경제성 필터 통과 후 비싼 검정 적용. 장기 목표 Calmar≥5, Sharpe≥1 추구; Legacy의 `net Calmar≥2 OR Sharpe≥1`, 기존 위험 캡 및 세부 gate는 기존 저장소 정책 정본. 신규 threshold는 Lane별 사전등록; 보편적 수치 기준으로 검증되지 않았다.

### 2.1 [V4.3] 최소 검증 세트(MVS)와 추가 검정 Trigger
원칙: MVS는 Stage 1–3의 모든 Own 후보에 적용한다. 추가 검정은 Trigger가 성립할 때만 실행하며, Trigger 없는 추가 검정은 실행하지 않는다(비용·False Negative·다중검정 통제). 판정 임계값은 캠페인 사전등록값을 쓴다.

| 구분 | 항목 | Stage | 목적 | 비용 |
|---|---|---|---|---|
| MVS | PIT/clock 자동검사(event≤available≤decision<execution) | 0 | 누출 | 낮음 |
| MVS | Prefix-truncation·Future-perturbation 자동검사(05 §5) | 1 | 누출 | 낮음 |
| MVS | 다음 실행 가능 시점 체결, 비관 비용(§3.1), c* | 1–3 | 경제성 | 낮음 |
| MVS | Same-spec placebo 백분위(09 §3.5) | 1 | 오발견 | 낮음 |
| MVS | 보조예측 판정(09 §3.2) | 1 | 메커니즘 증거 | 낮음–중 |
| MVS | 연도별 PnL·거래수·회전율 + 사전 정의 Stress Episode 표(06 B13) | 2 | 기간 의존성(판정 gate 아님) | 낮음 |
| MVS | 계좌 NAV 회계 지표(§3) + 시간순 fold | 2–3 | 경제성·강건성 | 낮음 |
| Trigger | 튜닝 파라미터 ≥1 → 이웃 파라미터 민감도(B08 고원) | 2 | 과적합 | 중 |
| Trigger | 입력 ≥2 → ablation(입력을 noise로 치환; Finding Alphas Ch.15) | 2 | 불필요 자유도 | 낮음 |
| Trigger | 상호작용 주장 → 2×2 Conditional Contrast(06 §4.1) | 1–2 | 가산 효과와 구분 | 낮음 |
| Trigger | 레짐·조건부 주장 → Finite Regime Bank 사전등록 분할 | 2 | 사후 구제 방지 | 중 |
| Trigger | A2 → half-life·out-of-fold hedge·CUSUM | 2 | 구조 변화 | 중 |
| Trigger | A3 → date-cluster IC·breadth·universe 변화 | 1–2 | 횡단면 의존성 | 중 |
| Trigger | 중첩 보유기간·자기상관 → HAC(lag ≥ 보유기간)·block bootstrap | 1–2 | 의존성 | 중 |
| Trigger | 사이징 overlay 제안 → walk-forward ΔJ, Avoided Loss vs Missed Profit(§6.4) | 3 | 과적합 | 중 |
| Trigger | 사건 수 적음(UNDERPOWERED) → MDE·검정력 보고, PILOT_ELIGIBLE 검토 | 0–3 | FN 통제 | 낮음 |

- 같은 Card의 refinement 묶음에서 추가 holdout으로 개별 변형을 골라내지 않는다(R-18). 동결 대상은 사전등록 선택 규칙으로 1개를 고른다.
- 다중검정의 1차 통제는 cohort당 동결 후보 수(Evidence budget)와 프로세스 placebo gap이다. Dev p값·DSR은 descriptive로 유지한다(§5).

## 3. 계좌 기반 경제성
시간 t 기준 NAV와 현금·마진·수수료·가격손익·carry 회계 일치. 수익률 $r_t=(NAV_t-NAV_{t-1}-external\_cashflow_t)/NAV_{t-1}$ (현금흐름 시점에 따라 정확한 시간가중 방식). 비용은 중복 차감 금지. 동일 기준통화·달력·표본 기간·annualization·무위험수익률. MaxDD = min_t(NAV_t/running_max_NAV_t -1). Calmar = CAGR/|MaxDD|, 0 DD나 비양수 NAV 등 정의 불가 시 N/A, 무한 Calmar로 최적화 금지. 짧은 표본의 CAGR/Calmar는 경고와 원시 수익 표시. Sharpe 및 dependence-adjusted Sharpe, ES/VaR(부호/기간/표본/방법), Sortino, recovery time/underwater(검열된 미회복 기록), worst-day/week, turnover, net expectancy, profit factor, concentration, capital/margin/capacity, cost/latency stress. 표본이 빈약하면 정량 추정 불안정 표시. 단일 score 직접 최대화 금지.

RPT $E[s_t r_{t:t+h}]/E[|s_t-s_{t-1}|]$는 실제 회전율과 다를 수 있으며 분모 0·중첩 기간에서 해석 제한. 실행 후 선형 편도 비용 손익분기 $c^*=\sum r^{gross,net\ of\ other\ costs}_t/\sum\|\Delta w_t\|_1$ (양수 회전율, 동일 단위, 필요시 명목 거래량/NAV로 계산). 비선형 비용 및 multi-leg는 실제 simulator cost surface 사용. 1.5x 일률 gate 삭제, Lane별 현실 비용/스트레스 사전 지정.

### 3.1 [V4.3] 비관 비용 primary (D-04)
- Stage 3의 primary 경제성 판정은 사일로 Factsheet의 **비관 비용**(full spread crossing + 수수료 + 슬리피지 버퍼, 해당 시 funding/borrow/roll)으로 한다. 중앙값 비용 결과는 병기한다.
- 실무자 사례: 코스닥 선물은 스프레드 3–4틱을 왕복 12틱으로, 달러 선물은 수수료와 스프레드 2틱을 합쳐 3.2틱으로 가정해 백테스트했다(퀀트선만 크립토 Q1). Factsheet 비관치 설정의 참고 예이며 보편 규칙이 아니다.
- 1.5x 같은 일률 배수 gate는 재도입하지 않는다. 비관치 자체를 시장·상품별로 사전 지정한다.
- c*(선형 편도 손익분기)는 Finding Alphas의 margin(PnL/거래대금)과 같은 정보이며 모든 Stage 3 보고에 병기한다.

## 4. Lane별 검증 계약
| Lane/Profile | Primary evidence | 필요한 경우 추가 진단 |
|---|---|---|
| L1 A1/A4 predictive | 시간순 forward effect/거래 기회·실제 next execution | ACF/PACF/Ljung–Box, HAC(중첩 및 의존성 고려), block bootstrap, distribution/QQ/AD, event-cluster inference |
| L1 A3 cross-section | 날짜별 IC/순수익, breadth, turnover/유니버스 | Fama–MacBeth/date cluster/HAC, baseline/residual increment |
| L2 A2 relative value | 헤지·스프레드/수렴·비용·구조 변화 | ADF+KPSS/cointegration(모형 가정에 해당하는 경우), half-life/rolling hedge, CUSUM; 정상성은 수익의 충분조건 아님 |
| L3 execution-critical | executable prices/cost/latency/size, hedge/legging, fill/markout | queue/replay/stress, 실제 실행 불가하면 BLOCKED_CAPABILITY; OHLC 접촉만으로 fill 가정 금지 |
| L4 WQ | 계정/region/universe/type별 공식 checks | 선택적 플랫폼 수율 개선 연구, Own 통계검정 강제 금지 |

비정규성·fat tail·cluster 기본 전제. 진단은 질문에 맞춰 적용하고 sample dependence를 무시하지 않는다. 2/3년 부호, Top-5 제거, plateau 50%, Sharpe 유지 40%, 고정 p<.05, 고정 block length/200회 등은 공통 절대 Gate가 아니라 선택적 진단/사전 지정 검정. 극단일 제거는 convex/trend 전략의 본질을 제거할 수 있음. MDE/power/효과 크기·CI가 유효하면 사용; 단순히 비유의=무효로 판정하지 않는다. 충분한 검정력/사전 지정 효과에 대한 반증 없이 REFUTED를 주장하지 않음.

## 5. 역사적 표본 및 다중검정
동일 연구자의 1분봉 수백만 행은 독립 레짐·사건 수가 아님. 같은 BTC 충격의 여러 종목을 독립 표본으로 보지 않는다. `archive_v4_1/03` §3의 합성 Null/Alternative 세트와 여섯 시행 지표를 유지: N_raw, N_unique, N_hypothesis, N_exposure, df_model, N_eff(추정치, 불확실). EDA query, evaluated/visible cells, selected criterion도 보존. Peer 결과/동일 데이터 노출 및 모델 선택까지 lineage에 포함.

개발 p값/DSR은 선택 후 추론 한계를 표시. Holm은 고정된 검정 가족 내 통제일 뿐, 임의 root 분할로 가족을 좁힐 수 없다. 사전 정의된 캠페인 전체 primary family 또는 계층적 보정 적용(검정 조건 성립 시). 반복 캠페인은 코호트/Evidence budget으로 관리; network 전체 탐색 수를 기록하되 단순 합산이 곧 유효 FWER 보장이라는 주장 금지. 노출된 역사적 데이터는 적응 연구용; purged/embargoed walk-forward(lookback/label overlap/holding dependency 고려)로 시간적 강건성을 보고하되 독립 OOS로 재라벨링하지 않음. 한정된 자원에서 합성 검정은 소형 단위 테스트→필요 시 power/size 확장, 0건 실패=완벽 안전 아님.

## 6. 판정 및 대칭 해부
### 6.1 판정 필드와 Symmetric Autopsy
`execution_status: VALID | INVALID | BLOCKED`; `evidence_status: SUPPORTED_IN_SCOPE | INCONCLUSIVE | REFUTED_IN_SCOPE`; `decision: ADVANCE | REVISE | DEFER | REJECT | SIGNAL_POOL | DORMANT_UNLOVED`; failure_tags 복수(DATA/CLOCK/LEAKAGE/COST/EXECUTION/STAT_NULL/FRAGILITY/UNDERPOWERED 등). 결과 예: ECONOMIC_FAIL=VALID+scope 기록+REJECT/COST; 검정력 부족=INCONCLUSIVE+DEFER; historical pass=단계 상태, evidence scope 별도. 부진과 오류 구분. V4.1 세 필드 구조 호환 adapter 필요.

Symmetric Autopsy: 거래 전체와 미거래 가능한 기회를 사전에 정의하고 손실·수익·중립·놓친 이익·회피 손실을 대칭 분석. Ex-post 분류와 Ex-ante 신호를 구분하고 새 filter는 parent lineage와 새로운 사전등록. Avoided Loss vs Missed Profit/추가 비용 비교. 기존 `archive_v4_1/03` §4 사례 및 구체 유형 유지. 무제한 사후 레짐 구제 금지. Finite Regime Bank(외생 baseline 5종은 참고) 및 사전등록 ALWAYS_ON / CONDITIONAL_STRESS / EVENT_WINDOW. Alpha Momentum은 별도 가설, 자동 적용 안 함. DD Ladder는 외부 Risk 시스템의 승인 정책, tail hedge도 hard risk limit 면제 없음.

### 6.2 [V4.3] Lifecycle 상태와 판정 매핑 (D-11, 정본)
Lifecycle state는 후보가 "어디에 있는가", decision은 "판정이 무엇인가"다. 두 enum을 섞지 않는다.

| 상황 | execution_status | evidence_status | decision | 다음 lifecycle state |
|---|---|---|---|---|
| Stage 0–2 통과 | VALID | SUPPORTED_IN_SCOPE | ADVANCE | 다음 Stage RUNNING |
| Stage 3 통과 | VALID | SUPPORTED_IN_SCOPE | ADVANCE | FREEZE_PENDING(인간 승인) → FROZEN |
| 수정 후 재시험(같은 Card 새 version) | VALID | INCONCLUSIVE | REVISE | REFINED → REGISTERED |
| 순경제성 primary가 적정 검정력에서 사전등록 기준 미달(ECONOMIC_FAIL) | VALID | REFUTED_IN_SCOPE | REJECT(+tags) | REJECTED |
| 검정력 부족 | VALID | INCONCLUSIVE | DEFER | DEFERRED(UNDERPOWERED), PILOT_ELIGIBLE 표시 가능 |
| 신호 양호·비용 후 실패 | VALID | REFUTED_IN_SCOPE(순경제성) | SIGNAL_POOL | SIGNAL_POOL |
| 스타일 스프레드 확대·대중 이탈 | VALID | INCONCLUSIVE 또는 SUPPORTED_IN_SCOPE | DORMANT_UNLOVED | DORMANT_UNLOVED |
| 코드·데이터 결함 | INVALID | — | — | INVALID(재실행은 새 attempt) |
| OOM/timeout 등 | INVALID(TECHNICAL_FAILURE) | — | — | 같은 spec 새 attempt |
| 데이터·capability·정책·실행 불가 | BLOCKED | — | DEFER | BLOCKED_DATA / BLOCKED_CAPABILITY / BLOCKED_POLICY / BLOCKED_EXECUTION |
| Triage 중복·비용 불충분 | — | — | — | DUPLICATE / DEFERRED(COST) |
| Lesson에서 새 가설 | — | — | — | 새 Card PROPOSED(DERIVED 행위, parent 기록) |

- 동결 이후: FROZEN → HISTORICAL_GATE(Stage 4) → SHADOW 및/또는 LIVE_PILOT(Stage 5 증거 수집) → EXPORT_ELIGIBLE → EXPORTED. 05 §4는 이 표를 따른다.
- evidence_status는 **사전등록 primary estimand** 기준이다. 순경제성을 primary로 둔 후보가 적정 검정력에서 비용 후 기준 미달이면 REFUTED_IN_SCOPE이며 INCONCLUSIVE가 아니다(07 §3 예시 정정).

### 6.3 [V4.3] Evidence Ladder와 LIVE_PILOT (P15)
| 단계 | 증거 | 연구 OS 상태 | 필요 승인 |
|---|---|---|---|
| E0 | Dev(노출 데이터, 적응적) | Stage 0–3 | Campaign Envelope |
| E1 | Locked historical(Stage 4; HISTORICAL_PASS ≠ 순수 OOS) | HISTORICAL_GATE | 동결 승인 |
| E2 | Shadow/paper + parity | SHADOW | Shadow 승인 |
| E3 | 소자본 실거래 파일럿(외부 시스템) | LIVE_PILOT | 자본 cap·kill rule 승인 + 외부 시스템 승인 |
| E4 | 확대 | 외부 시스템 | 외부 |

- **LIVE_PILOT Export 최소 요건**: (a) Stage 3 통과(비관 비용); (b) Stage 4 HISTORICAL_PASS 또는 `PILOT_ELIGIBLE`(Stage 3 통과 + Stage 4 UNDERPOWERED + 보조예측 통과); (c) parity 최소 세트(batch vs streaming, warmup/restart; 05 §5); (d) 사전 kill rule: 최대 허용 손실 Y, 최대 DD, 검토 주기(Finding Alphas Ch.3: 활동 전에 최대 허용 손실을 정하고 초과 시 절단); (e) 인간이 정한 자본 cap; (f) 외부 시스템 인터페이스 확인(05 §6).
- 파일럿 실적은 Zone B의 prospective cohort로 집계한다. 실적을 본 뒤 전략을 바꾸면 새 후보·새 cohort다(04 §4).
- LIVE_PILOT은 실거래 승인이 아니다. 주문·자본 집행 승인은 외부 시스템 책임이다(P8).
- `LIVE_CANDIDATE`(확대 후보) Export는 E2 Shadow 또는 E3 LIVE_PILOT 실적이 사전등록 Stage 5 기준(관측 기간·사건 수·위험 기준)을 충족한 뒤에만 쓴다.

### 6.4 [V4.3] Sizing Overlay (06 B02·B12)
- 실무자 사이징 규칙(레짐별 Sharpe에 따른 미사용/1배/2배, 최근 승률에 따른 0.7/1.0/1.5배 등; 퀀트팀선만 Q&A Q1·Q10)은 **사전등록 C1 가설**로만 검정한다: 레벨·lookback·레짐 정의 사전 고정, $t-1$ 정보만 사용, walk-forward ΔJ>0 및 Avoided Loss > Missed Profit일 때 채택, 모든 변형은 trials로 계수.
- 채택된 overlay는 Strategy Export의 policy 일부로 전달한다. DD Ladder·자본 배분은 외부 시스템 정책으로 유지한다(R-07).

## 7. WQ Commercial Judge (별도 상태 머신)
`GENERATED → SYNTAX_VALID → SIMULATED → CHECKS_PASS → SUBMITTABLE → APPROVED_SUBMISSION → SUBMITTED → REWARD_RECORDED`. 실패/요청 오류/쿼터/보류/중복은 명시 상태와 이유로 저장. Check snapshot: official account/region/universe/delay/alpha type/settings, Sharpe, Return, Fitness, Drawdown, Turnover, Weight/Sub-universe/Correlation 및 기타 실제 필수 check, check timestamp/version, response IDs. 필수 조건은 공식 계정별 결과를 정본; 누락/오류/미확인 상태는 pass 아님. 수치 경계 하드코드하지 않고 정책 version/플랫폼 응답 기록. 상관 test와 제출 상태는 계정별로 분리, 공유 알파가 모든 계정에서 제출 가능하다고 가정하지 않는다.

목적은 $E[\Delta compensation]-C_{AI}-C_{compute}$; 실제 수령 보상 전 proxy: metric pass/eligible yield, nonduplicate families, cost per eligible/approved/submitted, simulation failures, correlation fail, reward per dollar. 공식 정책이 기준, 실제 제출 승인 및 계정 권한 준수. HAC/Time Under Water/Prospective/Own Calmar gate는 기본 생략. 개발용 성과 개선·강건성 분석은 보상/적격성 증분 가치가 있을 때만. WQ 자체 결과를 Own evidence로 이전하지 않는다.

**[V4.3]** WQ 생성·탐색·학습 절차는 `06 §8 WQ Commercial Attack Engine`이 정본이다. 제출 승인은 계정별 batch 목록으로 할 수 있으며(D-10) 자동 제출 기본 OFF는 유지한다. 생성기(LLM 템플릿 arm)의 가치는 같은 grammar의 random-grammar arm 대비 eligible yield/sim·yield/$로만 판단한다(P14). 상관 실패는 `CORR_BLOCKED` 상태와 상관 대상 ID로 기록한다.

## 8. Portfolio는 후속 연구
단독 전략 없는 시점에는 PM 최적화 구현 안 함. 향후 동일 시계/NAV 기준 net returns, positions/legs, exposure, turnover, margin, costs를 저장하여 공동 최적화·swap·Shapley(평균 한계 기여, 최적 보장 아님) 등을 별도 코호트에서 비교. 순차 선택 $\Delta J_i=J(P+i)-J(P)$는 P에 의존. 단순 상품 합산은 총 delta 수학 자체를 바꾸지 않지만 실행/청산/마진 단계에서 B/C hedge group 깨질 수 있음. multi-leg group/virtual book/venue+account+instrument/atomicity/legging/hedge 제약 보존; Netting 구현은 외부 Trading System. 단일 Sharpe 최적화·2차 조합 스누핑 금지.
