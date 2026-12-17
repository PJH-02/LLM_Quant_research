# 03. Defense Engine — Own Judge / WQ Judge / 경제성 및 평가 무결성

## 1. Own 표현 및 복잡도
공통 개념: 관측 피처·시장 상태·계좌/재고 상태 → edge/conditional distribution → action policy → 거래의도. TargetPositionPolicy는 compute_forecast(data, state)와 signal_to_position(signal, state, constraints); OrderEventPolicy는 estimate_edge와 propose_orders; MultiLegPolicy는 estimate_spread/carry와 propose_trade_group. 필수 기능과 비용, state update, hedge/legging 제약을 스키마에 선언한다. Winsorize/Vol scaling/EMA/No-trade buffer는 선택적 변환이며 일괄 강제하지 않는다. BrainExpression은 별도 L4.

C0 primitive를 출발점으로 두고 C1~C6은 V4.1 §1.2의 방법 카탈로그만 사용. 모델 도입은 statistical df/parameter count, computational RSS/latency/cost, adaptive choices/trials를 분리 평가. 간단 Bayesian/Kalman 등을 복잡한 모델이라고 일괄 금지하지 않음. MVP는 단순 정책 우선. Frozen pretrained model은 후속 challenger이며 모델 가중치/학습 데이터 overlap/cutoff unknown/라이선스/추론 비용을 기록. Fine-tune 또는 고비용 ML은 독립 증분 가치와 예산 승인 후.

## 2. Own 순차 검증 Stage (Legacy 별도)
기존 Stage 0~6 번호 유지하여 migration 비용 최소화. **[E1 UD-03]** 초기 연구 OS의 범위는 Stage 0~4와 `LIVE_PILOT_READY` 판정·보고까지이며 Stage 5·6은 참고 정의다(§6.2–6.3). 기존 V4.1 정량표는 카탈로그이며 신규 OS 공통 Gate로 사용하지 않는다. 각 캠페인은 등록 전에 primary estimand, direction/null, cost, horizon, evaluation windows, threshold, dependence, multiple family, budget, required diagnostics, missing-data action을 잠근다. 미지정 필수 값이면 실행 차단. 비용 단위 통일, 계좌 NAV 기준. 과거 Legacy는 기존 기준 그대로 평가하고 신규 Judge가 이를 완화하거나 우회하지 않음.

| Stage | 역할 | 필수 판단 |
|---|---|---|
| 0 Feasibility | 데이터·시계·거래/권한·capabilities | PIT·execution 가능, spec lock, 관측/사건 개수 및 예상 검정력 기록. 부족하면 실행하지 않고 DEFERRED(큐 없음)로 기록하거나 탐색용으로만 쓴다. 일간30/장중100 고정 gate 삭제. **[V4.3.1]** 유형별 비용 타당성 진단(soft, provenance 포함) 기록(09 §3.4). 객관적 비용 하한 위반만 hard. [E1] PILOT_ELIGIBLE 경로 폐지(UD-01). |
| 1 Signal | primitive signal/edge | 사전 정의된 baseline, horizon/반응/효과, 코드-주장 consistency, Prefix/Future audit. 적응 Dev p는 descriptive. RPT diagnostic only. **[V4.3.1]** 보조예측은 status(TESTABLE 등)에 따라 판정하고 경제 효과와 메커니즘 증거를 분리. same-spec 진단은 적용 가능 시 기록(09 §3.5, 판정 근거 아님). |
| 2 Robustness | 검증할 만한 후보 | 시간순 fold, 비용/레짐·horizon·이웃 parameter 등 가설별 필수 항목. 효과·표본 한계 명시. 상호작용 가설만 2×2 필수. **[V4.3]** 추가 항목은 §2.1 Trigger에 해당할 때만. 연도별·Stress Episode 표 기본 산출. |
| 3 Executable Policy | 현실적 순손익/위험 | 다음 가능 시점 체결·비용·funding/borrow/roll 등 반영, baseline 및 사전등록 경제성/MaxDD 기준, 대칭 Autopsy. 상관·비용·tail·효과 불확실성 기록. 경제성 기준 미달 후보는 REJECT([E1] signal pool 보존 없음, UD-01). **[V4.3]** primary 경제성 판정은 실행 방식별 비관 비용(§3.1, T05), c* 병기. |
| 4 Frozen OOS / historical gate | 동결 정책의 사전등록 평가 | 코드·데이터·정책·비용·모델·선별 및 코호트 hash pin, 고정 기준 적용. exposure 여부와 실제 release 기록. **[E1]** 결과에 `evidence_class`(`INDEPENDENT_OOS` / `HISTORICAL_PASS`)를 붙인다. `HISTORICAL_PASS` ≠ 순수 OOS. 통과 시 `OOS_EVALUATED → LIVE_PILOT_READY`(§6.2). Tier B 신뢰 경계는 05 §5 |
| 5 Prospective Shadow | 새로운 시간의 평가 | **[E1 UD-03] 초기 범위 밖(참고 정의).** 동결 후 새로운 데이터, parity, operational integrity 및 실현 가능한 성과. 연구 OS는 Shadow를 운영하지 않으며, Day-1 prospective 수집은 향후 Stage 4의 `INDEPENDENT_OOS` 평가 데이터로 쓴다. |
| 6 Export | 전략 전달 | **[E1 UD-03] 초기 범위 밖(참고 정의).** 초기에는 적격 전략을 Candidate Report(§6.3)로 사용자에게 보고하고 다음 연구로 넘어간다. Export bundle·ExportRiskContract는 실운용 연동 시 쓰는 참고 계약(05 §6). 실거래 권한은 외부 시스템 책임. |

**[E1 UD-01]** Stage 1에서 예측/edge가 양호해도 Stage 3 비용 후 사전등록 기준에 못 미치면 REJECT한다. `SIGNAL_POOL`·분산 슬리브·`DORMANT_UNLOVED` 같은 별도 보존·후속 연구 큐는 초기 구현에 두지 않으며, 해당 관측은 DEV_POSITIVE_PATTERN 등 Lesson으로만 남는다(09 §4.1). Dev에서 빠른 경제성 pre-screen을 Stage1~2에 사용할 수 있지만 정책/파라미터 선택 시행으로 기록. 경제성 필터 통과 후 비싼 검정 적용. 장기 목표 Calmar≥5, Sharpe≥1 추구; Legacy의 `net Calmar≥2 OR Sharpe≥1`, 기존 위험 캡 및 세부 gate는 기존 저장소 정책 정본. 신규 threshold는 Lane별 사전등록; 보편적 수치 기준으로 검증되지 않았다.

### 2.1 [V4.3] 최소 검증 세트(MVS)와 추가 검정 Trigger
원칙: MVS는 Stage 1–3의 모든 Own 후보에 적용한다. 추가 검정은 Trigger가 성립할 때만 실행하며, Trigger 없는 추가 검정은 실행하지 않는다(비용·False Negative·다중검정 통제). 판정 임계값은 캠페인 사전등록값을 쓴다.

| 구분 | 항목 | Stage | 목적 | 비용 |
|---|---|---|---|---|
| MVS | PIT/clock 자동검사(event≤available≤decision<execution) | 0 | 누출 | 낮음 |
| MVS | Prefix-truncation·Future-perturbation 자동검사(05 §5) | 1 | 누출 | 낮음 |
| MVS | 다음 실행 가능 시점 체결, 비관 비용(§3.1), c* | 1–3 | 경제성 | 낮음 |
| MVS | Same-spec 고정 전략 진단(09 §3.5; 적용 불가 시 NOT_APPLICABLE, 판정 근거 아님) | 1 | 서술적 경고 | 낮음 |
| MVS | 보조예측 status 기록, TESTABLE이면 판정(09 §3.2) | 1 | 메커니즘 증거 | 낮음–중 |
| MVS | 연도별 PnL·거래수·회전율 + 사전 정의 Stress Episode 표(06 B13) | 2 | 기간 의존성(판정 gate 아님) | 낮음 |
| MVS | 계좌 NAV 회계 지표(§3) + 시간순 fold | 2–3 | 경제성·강건성 | 낮음 |
| Trigger | 튜닝 파라미터 ≥1 → 이웃 파라미터 민감도(B08 고원) | 2 | 과적합 | 중 |
| Trigger | 입력 ≥2 → ablation: **변수 제거 + 적절한 재추정** 후 사전등록 비교 기준으로 비교(우선). 입력 noise 치환(Finding Alphas Ch.15)은 선택 진단이며 데이터 분포·변수 간 의존성을 파괴할 수 있음([E1 T03]) | 2 | 불필요 자유도 | 낮음 |
| Trigger | 상호작용 주장 → 2×2 Conditional Contrast(06 §4.1) | 1–2 | 가산 효과와 구분 | 낮음 |
| Trigger | 레짐·조건부 주장 → Finite Regime Bank 사전등록 분할 | 2 | 사후 구제 방지 | 중 |
| Trigger | A2 → half-life·out-of-fold hedge·CUSUM | 2 | 구조 변화 | 중 |
| Trigger | A3 → date-cluster IC·breadth·universe 변화 | 1–2 | 횡단면 의존성 | 중 |
| Trigger | 중첩 보유기간·자기상관 → HAC·block bootstrap. lag는 보유기간을 수익률 관측 빈도 단위로 환산한 중첩 길이에서 출발해 실제 자기상관(ACF) 구조를 보고 정한다. 보유기간 이상의 lag가 항상 충분하다고 보지 않는다. 필요한 전략에만 적용, WQ 미적용([E1 T02]) | 1–2 | 의존성 | 중 |
| Trigger | 사이징 overlay 제안 → walk-forward ΔJ, Avoided Loss vs Missed Profit(§6.4) | 3 | 과적합 | 중 |
| Trigger | 사건 수 적음 → MDE·검정력 기록. 결론 불가면 INCONCLUSIVE + REJECT(INSUFFICIENT_EVIDENCE), 재연구 큐 없음([E1 UD-01]) | 0–3 | 증거 수준 기록 | 낮음 |
| Trigger | 생성·선별·튜닝 정책을 캠페인 기본값으로 채택 → full-pipeline synthetic replay 1~2회 = `PIPELINE_SMOKE_TEST`(09 §3.5b, [E1 T06]). 정책 우열·오발견 확률 주장은 충분한 반복 실험으로만 | 정책 단위 | 절차 점검 | 중 |

- 같은 Card의 refinement 묶음에서 추가 holdout으로 개별 변형을 골라내지 않는다(R-18). 동결 대상은 사전등록 선택 규칙으로 1개를 고른다.
- 다중검정의 1차 통제는 연구자 로컬 cohort 사전등록과 로컬 Evidence budget이다(§5.1). Evidence budget은 평가 접근을 통제하는 수단이며 유의수준·FDR을 보장하지 않는다([E1 P0-02]). same-spec 진단 통과율 차이는 통제 수단이 아니다(R-24). Dev p값·DSR은 descriptive로 유지한다(§5).

## 3. 계좌 기반 경제성
시간 t 기준 NAV와 현금·마진·수수료·가격손익·carry 회계 일치. 수익률 $r_t=(NAV_t-NAV_{t-1}-external\_cashflow_t)/NAV_{t-1}$ (현금흐름 시점에 따라 정확한 시간가중 방식). 비용은 중복 차감 금지. 동일 기준통화·달력·표본 기간·annualization·무위험수익률. **[E1 T04]** CAGR·MaxDD·Calmar는 외부 현금흐름을 제거한 성과지수 $I_t=\prod_{s\le t}(1+r_s)$ 기준으로 계산한다: MaxDD = min_t(I_t/max_{s≤t} I_s − 1), Calmar = CAGR/|MaxDD|. 입출금을 포함한 원시 NAV 변화는 별도 표시하며 성과로 쓰지 않는다. 백테스트에서도 평가 기간, 투자자본(수익률 분모), 레버리지, 비용 기준을 명시한다. Calmar는 0 DD나 비양수 NAV 등 정의 불가 시 N/A, 무한 Calmar로 최적화 금지. 짧은 표본의 CAGR/Calmar는 경고와 원시 수익 표시. Sharpe 및 dependence-adjusted Sharpe, ES/VaR(부호/기간/표본/방법), Sortino, recovery time/underwater(검열된 미회복 기록), worst-day/week, turnover, net expectancy, profit factor, concentration, capital/margin/capacity, cost/latency stress. 표본이 빈약하면 정량 추정 불안정 표시. 단일 score 직접 최대화 금지.

RPT $E[s_t r_{t:t+h}]/E[|s_t-s_{t-1}|]$는 실제 회전율과 다를 수 있으며 분모 0·중첩 기간에서 해석 제한. 실행 후 선형 편도 비용 손익분기 $c^*=\sum r^{gross,net\ of\ other\ costs}_t/\sum\|\Delta w_t\|_1$ (양수 회전율, 동일 단위, 필요시 명목 거래량/NAV로 계산). 비선형 비용 및 multi-leg는 실제 simulator cost surface 사용. 1.5x 일률 gate 삭제, Lane별 현실 비용/스트레스 사전 지정. **[E1 T01]** 비용 비교는 같은 평가 기간·같은 자본 기준(NAV 또는 투자자본)에서 기대 gross PnL, 실제 거래대금(Σ|Δ포지션 명목|/자본), 비용(거래대금 × 실행 방식별 비용률 + carry·funding·borrow)으로 단위를 맞추며, 방향성·횡단면·carry·arbitrage의 수익 구조에 맞게 계산한다(09 §3.4).

### 3.1 [V4.3] 비관 비용 primary (D-04)
- Stage 3의 primary 경제성 판정은 사일로 Factsheet의 **실행 방식별 비관 비용**으로 한다([E1 T05]). taker = spread crossing + 수수료 + 슬리피지 버퍼. maker = 계정 확인 maker 수수료·리베이트 + 미체결·역선택 가정(체결 모델 capability가 있을 때만 maker 표현 허용, 없으면 BLOCKED_CAPABILITY). multi-leg = 다리별 비용 + legging·동시성 비용. carry = funding·borrow·roll + hedge 재조정 비용. 모든 전략에 full spread crossing을 일률 적용하지 않으며, 실행 방식과 맞지 않는 과도한 비용으로 유효 전략을 제거하거나 비현실적 체결 가정으로 성과를 과장하지 않는다. 기본(중앙) 비용 결과를 병기한다.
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

개발 p값/DSR은 선택 후 추론 한계를 표시. Holm은 고정된 검정 가족 내 통제일 뿐, 임의 root 분할로 가족을 좁힐 수 없다. 사전 정의된 캠페인 전체 primary family 또는 계층적 보정 적용(검정 조건 성립 시). 반복 캠페인은 연구자 로컬 코호트/Evidence budget으로 관리; 공유 Research Export로 네트워크 탐색 수를 사후 집계하되(불명은 UNKNOWN) 단순 합산이 곧 유효 FWER 보장이라는 주장 금지([E1 UD-02]). 노출된 역사적 데이터는 적응 연구용; purged/embargoed walk-forward(lookback/label overlap/holding dependency 고려)로 시간적 강건성을 보고하되 독립 OOS로 재라벨링하지 않음. 한정된 자원에서 합성 검정은 소형 단위 테스트→필요 시 power/size 확장, 0건 실패=완벽 안전 아님.

### 5.1 [V4.3.1-E1] Cohort·Evidence Budget — 연구자 로컬 관리 (P18, V02, UD-02, P0-02)
- **cohort_id와 evidence_scope를 구분한다(P0-02).** cohort_id = 동결된 후보 집합과 평가 계약의 식별자. evidence_scope = 실제 데이터 기간·시장·종목·정보·노출 범위. 새 cohort_id는 새로운 독립 증거를 뜻하지 않는다. 이미 노출된 평가 구간에서 파생 전략을 다시 검증하면 cohort_id가 새것이어도 **적응적 역사 검증**(HISTORICAL_PASS 계열)이다. 파생 전략은 이후 새로 확보되는 데이터에서 평가할 수 있다.
- Evidence Budget은 평가 데이터 접근을 통제하는 자원 수단이며 유의수준·FDR을 보장하지 않는다. 여러 확인 시험에 대해 전체 오류율 통제를 주장하려면 그 주장에 맞는 통계 절차를 별도로 정의한다.
- **관리 주체(UD-02)**: 각 연구자가 자신의 로컬 환경(로컬 Zone B 포함)에서 evaluation cohort, Evidence Budget, trial accounting, 데이터·평가 노출 기록, 동결·평가 기록, 평가 결과의 공개·공유 범위를 관리한다. 중앙 평가 서버, 중앙 예약 서비스, 전역 SQLite, 분산 lock, 실시간 전역 예산 관리를 두지 않는다.
- **사전등록(유지)**: cohort를 열기 전에 후보 집합과 **선택 규칙**, 평가 시점·기간, 평가 목적, 비용·통계량·기준, primary endpoint와 검정 수, 보정·alpha allocation, release 시점·필드·보고 규칙, 중간 평가 여부와 순차 절차를 동결한다.
- 같은 cohort에서 일부 결과를 본 뒤 후보를 추가·교체·재시도하거나 정책을 바꾸지 않는다. 바꾸면 새 cohort이지만 evidence_scope가 같으면 증거는 독립이 아니다.
- 동결 cohort 안의 사전 정의 선택은 가능하나 selection-adjusted 판단을 기록하며 winner의 평가 성과를 편향 없는 기대수익으로 보고하지 않는다. 중간 결과를 보고 조기 중단·확대하면 사전등록한 순차 절차를 따르거나 증거 한계를 명시한다.
- **다중검정·선택 편향**: family 안 Holm만으로 여러 family·연구자·모델·variant·선택이 통제되지 않는다. 자기 cohort의 primary endpoint·검정 수·보정은 정책에서 정한다. 필요하면 Deflated Sharpe Ratio, Probability of Backtest Overfitting, 적절한 다중검정 보정, 전략 간 의존성을 고려한 유효 시행 수 추정, 시간순 비교와 독립 미래 증거 확인을 **선택적으로** 적용한다. 모든 연구에 모든 검정을 강제하지 않는다. DSR 등에 필요한 성과 분포나 유효 시행 수를 신뢰성 있게 추정할 수 없으면 정밀한 보정값을 지어내지 않고 통계적 한계를 기록한다. **이런 보정은 선택 편향의 크기를 추정할 뿐 평가 독립성을 복구하지 않는다.**
- **공동 연구(07 §3–4)**: peer 결과를 비교·파생에 쓸 때 (A) 같은 시장·기간·종목에서의 같은·유사 가설 검증은 독립 시장 증거로 세지 않는다(독립 구현은 코드 재현성 증거). (B) 공유 기록에서 확인 가능한 탐색·평가 시행 수를 반영한다. (C) peer 평가 결과가 내 가설 생성·전략 수정·후보 선택에 영향을 주면 노출을 상속하고 `evidence_warnings`를 단다(04 §3). (D) 네트워크 전체 시행 수·노출을 실시간 통제한다고 주장하지 않으며 불명이면 UNKNOWN. 태그 부착만으로 독립성이 복구되지 않는다.
- 공동 확인 시험에서 전역 오류율 보장이 실제로 필요해지면 그때 별도 사전등록·공동 평가 절차를 검토한다(유예).
- 운영 원칙: 전수 검정을 강제하지 않는다. 저비용 Dev filter → 소수 동결 후보 → 사전등록 평가.

## 6. 판정 및 대칭 해부
### 6.1 판정 필드와 Symmetric Autopsy
`execution_status: VALID | INVALID | BLOCKED`; `evidence_status: SUPPORTED_IN_SCOPE | INCONCLUSIVE | REFUTED_IN_SCOPE`; `decision: ADVANCE | REVISE | DEFER | REJECT`. **[E1 UD-01]** V4.2의 `SIGNAL_POOL`·`DORMANT_UNLOVED`는 초기 운영에서 쓰지 않는 예약값이며 과거 기록 호환용이다. `DEFER`는 실행 전 BLOCKED·자원 사유에만 쓰고 큐를 만들지 않는다. failure_tags 복수(DATA/CLOCK/LEAKAGE/COST/EXECUTION/STAT_NULL/FRAGILITY/ECONOMIC_THRESHOLD_NOT_MET/INSUFFICIENT_EVIDENCE 등; 구 UNDERPOWERED는 INSUFFICIENT_EVIDENCE로 통합).

**경제적 기각과 통계적 반증을 구분한다.** 예:
```yaml
execution_status: VALID
evidence_status: INCONCLUSIVE
decision: REJECT
failure_tags: [ECONOMIC_THRESHOLD_NOT_MET, INSUFFICIENT_EVIDENCE]
```
여기서 INCONCLUSIVE는 전략을 보존하라는 뜻이 아니라 "통계적으로 반증되었다고 주장할 수 없다"는 기록상 구분이다. `REFUTED_IN_SCOPE`는 사전 정의된 가설 또는 최소 경제적 효과를 반증할 충분한 증거가 있을 때만 쓴다(예: 사전등록한 신뢰구간 상한이 사전등록 최소 경제 효과보다 작음). 검정력을 확보했다는 사실 자체는 반증 근거가 아니다. historical pass=단계 상태, evidence scope 별도. 부진과 오류 구분. V4.1 세 필드 구조 호환 adapter 필요.

Symmetric Autopsy: 거래 전체와 미거래 가능한 기회를 사전에 정의하고 손실·수익·중립·놓친 이익·회피 손실을 대칭 분석. Ex-post 분류와 Ex-ante 신호를 구분하고 새 filter는 parent lineage와 새로운 사전등록. Avoided Loss vs Missed Profit/추가 비용 비교. 기존 `archive_v4_1/03` §4 사례 및 구체 유형 유지. 무제한 사후 레짐 구제 금지. Finite Regime Bank(외생 baseline 5종은 참고) 및 사전등록 ALWAYS_ON / CONDITIONAL_STRESS / EVENT_WINDOW. Alpha Momentum은 별도 가설, 자동 적용 안 함. DD Ladder는 외부 Risk 시스템의 승인 정책, tail hedge도 hard risk limit 면제 없음.

### 6.2 [V4.3.1-E1] Own Lifecycle 상태와 판정 매핑 (정본, UD-03)
Lifecycle state는 후보가 "어디에 있는가", decision은 "판정이 무엇인가"다. 두 enum을 섞지 않는다. 개념 흐름:

`PROPOSED → TRIAGED → REGISTERED → IMPLEMENTED → IS_EVALUATED → (FREEZE_PENDING → FROZEN) → OOS_EVALUATED → LIVE_PILOT_READY → REPORTED → NEXT_RESEARCH`

Stage 대응: IMPLEMENTED 후 Stage 0–3을 실행(내부적으로 RUNNING)해 IS_EVALUATED에 이른다. Stage 4 = 사전등록 OOS 평가 → OOS_EVALUATED. 기존 Stage 번호와 중복되는 상태를 따로 만들지 않는다. 여기서 "IS"는 mandate가 허용한 Discovery·Dev 구간의 평가를 말한다.

| 상황 | execution_status | evidence_status | decision | 다음 lifecycle state |
|---|---|---|---|---|
| Stage 0–2 통과 | VALID | SUPPORTED_IN_SCOPE | ADVANCE | 다음 Stage |
| Stage 3 통과(IS 경제성·위험 기준 충족) | VALID | SUPPORTED_IN_SCOPE | ADVANCE | IS_EVALUATED → FREEZE_PENDING(인간 승인) → FROZEN |
| 수정 후 재시험(같은 root, 09 §3.6 상한 내) | VALID | INCONCLUSIVE | REVISE | REFINED → REGISTERED |
| 사전등록 경제·통계 기준 미달, 반증 증거는 불충분 | VALID | INCONCLUSIVE | REJECT [ECONOMIC_THRESHOLD_NOT_MET, INSUFFICIENT_EVIDENCE 등] | REJECTED(보존 큐 없음) |
| 사전 정의 가설·최소 경제 효과를 반증할 충분한 증거 | VALID | REFUTED_IN_SCOPE | REJECT | REJECTED(CLOSED_SCOPE lesson) |
| 검정력·표본 부족으로 결론 불가 | VALID | INCONCLUSIVE | REJECT [INSUFFICIENT_EVIDENCE] | REJECTED(EVIDENCE_GAP lesson, 재연구 큐 없음) |
| 코드·데이터 결함 | INVALID | — | — | INVALID(재실행은 새 attempt) |
| OOM/timeout 등 | INVALID(TECHNICAL_FAILURE) | — | — | 같은 spec 새 attempt |
| 데이터·capability·정책·실행 불가 | BLOCKED | — | DEFER | BLOCKED_DATA / BLOCKED_CAPABILITY / BLOCKED_POLICY / BLOCKED_EXECUTION(큐 없음) |
| Triage 정확 중복 / 낮은 우선·검증 불가 | — | — | — | EXACT_DUPLICATE(저장 결과 재사용) / DEFERRED(큐 없음, 09 §3.4) |
| Stage 4 OOS 기준 충족 | VALID | SUPPORTED_IN_SCOPE + `evidence_class` | ADVANCE | OOS_EVALUATED → LIVE_PILOT_READY |
| Stage 4 OOS 기준 미달 | VALID | INCONCLUSIVE 또는 REFUTED_IN_SCOPE(위 규칙) | REJECT | REJECTED |
| Candidate Report 전달 | — | — | — | REPORTED → NEXT_RESEARCH |
| Lesson에서 새 가설 | — | — | — | 새 Card PROPOSED(DERIVED 행위, parent 기록) |

- **OOS 명칭과 evidence_class.** OOS 평가 결과에는 `evidence_class`를 붙인다. `INDEPENDENT_OOS`: 평가 구간이 동결 이후 새로 관측되었거나, 동결 이전 어떤 연구·평가·peer·인간 지시 경로로도 노출되지 않았음이 기록으로 확인됨. `HISTORICAL_PASS`: 노출·적응 가능성이 있는 역사 구간(예: Legacy 2024 Internal Gate, 감사 전 2025+). 노출 불명은 HISTORICAL_PASS로 취급한다. 노출된 역사 데이터를 새로운 분할·동결 절차로 순수 OOS로 만들지 않는다. 독립 OOS가 부족하면 HISTORICAL_PASS로 LIVE_PILOT_READY 보고를 할 수 있으나 "독립 OOS 통과"로 기록하지 않는다.
- evidence_status는 **사전등록 primary estimand** 기준이다(§6.1의 경제적 기각·통계적 반증 구분, 07 §3 예시).
- 동결과 OOS 평가 개시는 인간 승인(R-12). OOS 결과의 연구 영역 release는 04 §4.

### 6.3 [V4.3.1-E1] LIVE_PILOT_READY 판정과 Candidate Report (UD-03)
- **판정 조건(전부)**: (a) IS Stage 0–3 사전등록 기준 충족(실행 방식별 비관 비용, MaxDD·Calmar 등 위험 기준 포함); (b) Stage 4 사전등록 OOS 기준 충족과 evidence_class 기록; (c) MVS hard 결함 없음(누출·비용 누락·회계 오류·시행 기록 누락); (d) Candidate Report 작성.
- **Candidate Report 필수 항목**: 가설 Card와 lineage, 코드·spec hash, 파라미터, 데이터 의존성·manifest·PIT 조건, 실행 방식과 비용 가정(기본·비관), IS·OOS 결과(evidence_class, 불확실성, 시행 수·노출, 적용한 선택 편향 보정 또는 그 한계), 성과지수 기준 MaxDD·Calmar·Sharpe·ES·회복기간, 연도별·Stress Episode 표, 노출(gross/net, 가용 시 주요 요인 beta), hedge·leg·margin 제약, 사이징 overlay(채택 시), 재현 방법(가능하면 batch vs streaming·warmup 재현 결과), 알려진 한계.
- **LIVE_PILOT_READY의 의미**: 사용자가 별도 시스템에서 파일럿 적합성을 검토할 수 있는 연구 후보가 확보되었다는 뜻이다. 실거래 승인, 파일럿 성공, 독립적인 prospective 수익성 입증, 자본 배분 승인, 자동 배포를 뜻하지 않는다.
- 보고 후 연구 OS는 다음 연구로 넘어간다. 실제 파일럿·트레이딩 시스템 이전 여부는 사용자가 판단한다. 초기에는 LIVE_PILOT 실행 추적, 목적별 Export lifecycle, SHADOW_ONLY → LIVE_PILOT → LIVE_CANDIDATE 전이, 외부 ACK 자동화, 실거래 성과 자동 수집, 자동 decay 대응, 실시간 kill switch, 자동 position netting을 구현하지 않는다.
- 사용자가 외부에서 얻은 결과를 연구 OS에 기록하면 그것은 평가 노출이다(04 §3). 그 결과를 보고 전략을 고치면 새 Card·새 동결이다.
- Evidence 분류(참고): E0 Dev → E1 `HISTORICAL_PASS` / `INDEPENDENT_OOS`(연구 OS) → E2 Shadow · E3 LIVE_PILOT · E4 확대(외부 시스템·사용자 판단, 참고 정의). V4.3·V4.3.1의 LIVE_PILOT Export 요건 원문은 `history/v4_3_1/03_…` §6.3에 보존하며 실운용 연동 설계 때 재검토한다.

### 6.4 [V4.3] Sizing Overlay (06 B02·B12)
- 실무자 사이징 규칙(레짐별 Sharpe에 따른 미사용/1배/2배, 최근 승률에 따른 0.7/1.0/1.5배 등; 퀀트팀선만 Q&A Q1·Q10)은 **사전등록 C1 가설**로만 검정한다: 레벨·lookback·레짐 정의 사전 고정, $t-1$ 정보만 사용, walk-forward ΔJ>0 및 Avoided Loss > Missed Profit일 때 채택, 모든 변형은 trials로 계수.
- 채택된 overlay는 Candidate Report(§6.3)의 policy 일부로 보고한다. DD Ladder·자본 배분은 외부 시스템 정책으로 유지한다(R-07).

### 6.5 [V4.3.1] Strategy Risk Fingerprint (P19, V03) — [E1 UD-03] 참고 계약: 초기에는 §6.3 Candidate Report의 위험 항목만 필수, 아래 전체 표는 실운용 연동 시
- 목적: 표현식 다양성·변형 수·평균 상관으로는 공통 경제 위험의 집중을 판단할 수 없다. Portfolio optimizer·Barra·netting은 여전히 보류하고 전략 단위 최소 노출표만 만든다.
- 산출(가용 데이터만, 없으면 UNKNOWN):

| 항목 | 내용 |
|---|---|
| 수익 | 시점 정렬 net return(계좌 NAV 기준) |
| 포지션 | position·leg group, gross/net exposure, 방향 편향 |
| 요인 노출 | 주요 시장 요인 beta. Crypto: BTC·ETH·시장 평균, 실현 변동성, 유동성·거래대금, funding. Korea: KOSPI200, USDKRW, KTB 등. 추정 창·불확실성 표기 |
| 비용·회전 | 회전율, 비관·중앙 비용, c* |
| Tail | Stress Episode 손익(06 B13), ES, 손실 집중(상위 일·종목·시간대 기여) |
| 중첩 | 공통 거래 시간대·종목 |
| 구조 | return source, activation regime, venue·collateral·hedge 제약 |

- 높은 상관·beta는 기각 사유가 아니다(R-05). 변형이 많아도 independent alpha count로 집계하지 않는다(R-23). 표본이 적으면 tail 상관·beta 추정 불안정을 표시한다(Appendix A §A.3.6의 N_eff·Conditional Tail Beta 정의 참고).
- 추가 전략 Export 시: 연구 OS는 후보의 fingerprint와 자체 Export 후보들 간 연구 시점 비교(return·position·stress 중첩)를 제공한다. 실제 운용 전략과의 노출 비교·집계는 외부 시스템이 하며, 외부가 승인된 운용 요약을 release하면 그것과도 비교한다(release는 노출로 기록, 04 §4).
- 연구 OS에서 단순 net sum 위험 집계를 구현하지 않는다(R-26). joint portfolio·leg-aware risk 연구는 별도 승인 후.
- 검수: 두 전략이 같은 요인에서 동시에 손실 나는 합성 fixture에서 공통 노출이 표에 드러난다. hedge group이 깨지는 사례에서 leg group 표시가 유지된다.

### 6.6 [V4.3.1] Export 이후: Decay·비용 drift·중단의 경계 (P19, V04) — [E1 UD-03] 참고 계약(초기 범위 밖)
- 연구 OS는 실시간 운용 엔진·kill switch·청산을 구현하지 않는다. 중단·청산·재가동 권한과 절차는 ExportRiskContract(05 §6)로 외부 시스템에 둔다.
- **Post-export review**: 외부 시스템이 제공하는 승인된 운용 요약(실제 net PnL, 비용·fill·slippage, exposure drift, 운영 incident, kill status)만 사전 지정 주기로 검토한다. 악화 원인을 cost / implementation / market shift / variance로 나누되 노이즈로도 생길 수 있음을 표시한다.
- 실측 비용이 계약의 비용 가정을 넘으면 연구 OS는 갱신된 Factsheet 비관치로 같은 전략의 Stage 3 비용 재판정을 하고 결과를 외부에 보고한다. 이것은 비용 가정 갱신이며 새 cohort 증거가 아니다.
- 손실 구간을 피하도록 사후에 조건을 최적화하지 않는다. 운용 요약·중단·검토 결과는 평가 노출로 기록하고(04 §3), 전략을 수정하면 새 동결·새 미래 증거다. 재가동은 외부 승인.

## 7. WQ Commercial Judge (별도 상태 머신, [E1] UD-04 개정)
`GENERATED → SYNTAX_VALID → SIMULATED → METRIC_CHECKED → SUBMISSION_CHECKED → SUBMITTABLE → REPORTED → NEXT_RESEARCH`. 사용자가 BRAIN에서 직접 제출한 뒤 `SUBMITTED`를 수동 기록한다. 실패/요청 오류/쿼터/보류/중복은 명시 상태와 이유로 저장한다: `CHECKS_PENDING`, `CHECK_UNVERIFIED`(scrape 실패·요약 지표 fallback·통신 오류·ERROR), `UNVERIFIABLE_WITHOUT_SUBMIT`(제출해야만 확인되는 검사), `CHECKS_FAIL`, `CORR_BLOCKED`(상관 사유와 대상 ID). Check snapshot: official account/region/universe/delay/alpha type/settings, Sharpe, Return, Fitness, Drawdown, Turnover, Weight/Sub-universe/Correlation 및 기타 실제 필수 check, check timestamp/version, response IDs. 필수 조건은 공식 계정별 결과를 정본; 누락/오류/미확인 상태는 pass 아님. 수치 경계 하드코드하지 않고 정책 version/플랫폼 응답 기록. 상관 test와 제출 상태는 계정별로 분리, 공유 알파가 모든 계정에서 제출 가능하다고 가정하지 않는다.

- **METRIC_CHECKED**: Sharpe·Fitness·Return·Turnover 등 성과 검사 결과를 확보함. **SUBMISSION_CHECKED**: 해당 계정의 공식 제출 검사(sub-universe·weight·correlation 등) 결과를 확보함. **SUBMITTABLE**: 해당 계정에 적용되는 공식 제출 검사와 확인 가능한 최종 상관 조건까지 충족함. PENDING·ERROR·통신 오류·불완전 scrape는 SUBMITTABLE이 아니다.
- **SUBMITTABLE은 영구 속성이 아니다.** 다른 알파의 제출로 상관 조건이 바뀔 수 있으므로 `account`와 `checked_at`에 종속된 상태로 기록한다.
- **제출 권한**: LLM·Scheduler·GA·Adapter·기타 worker 어디에도 실제 제출 권한이 없다. GenomicWQB 자동 제출 기능은 비활성화하거나 연구 OS의 호출 가능 경로에서 완전히 제거한다(D-16). 시스템이 적격성을 확인하려고 제출하는 것도 금지한다.
- **보고**: SUBMITTABLE 후보가 나오면 수식, 설정, 계정, check snapshot, 확인 시점을 사용자에게 보고하고 다른 알파 연구로 넘어간다. 사용자는 목록을 검토해 BRAIN에서 직접 제출하고 config·간단한 CLI·수동 기록으로 상태를 바꾼다. 수동 변경도 원장을 덮어쓰지 않고 상태 변경 이력으로 남긴다:
```yaml
alpha_id: recorded_alpha_id
submission_status: SUBMITTED
submission_method: MANUAL
recorded_by: HUMAN
submission_verification: USER_REPORTED   # 플랫폼에서 따로 확인했다면 PLATFORM_CONFIRMED를 추가 기록
```
  사용자 기록만으로 플랫폼 확인까지 완료했다고 주장하지 않는다.
- **초기 범위 제외**: 자동 제출 승인, 제출 batch approval, submit action gateway, 제출 직전 자동 재검증, 제출 후 자동 재확인(R-28).
- WQ 알파의 연구자 간 공유 허용 전제는 유지하며, 같은 알파가 여러 계정에서 제출 가능한지는 각 계정의 실제 검사 결과를 따른다.

목적은 $E[\Delta compensation]-C_{AI}-C_{compute}$; 실제 수령 보상 전 proxy: metric pass/submittable yield, nonduplicate families, cost per submittable/submitted alpha, simulation failures, correlation fail, reward per dollar. 공식 정책이 기준이며 실제 제출은 사용자가 계정 권한 안에서 직접 한다. HAC/Time Under Water/Prospective/Own Calmar gate는 기본 생략. 개발용 성과 개선·강건성 분석은 보상/적격성 증분 가치가 있을 때만. WQ 자체 결과를 Own evidence로 이전하지 않는다.

**[V4.3.1]** WQ 생성·탐색 절차는 `06 §8`이 정본이다(기존 GenomicWQB 재사용, D-16·D-18). WQ는 commercial 목적상 플랫폼의 허용 피드백에 적응하는 탐색을 허용하지만 이는 Own의 시장 근거·순수 OOS가 아니며, eligibility proxy는 실제 보상을 보장하지 않는다(V06). 실수령 보상과 기존 GenomicWQB baseline 대비 비용을 계측한다(06 §8.5). 공식 검사 외의 우회를 하지 않는다.

## 8. Portfolio는 후속 연구
단독 전략 없는 시점에는 PM 최적화 구현 안 함. 향후 동일 시계/NAV 기준 net returns, positions/legs, exposure, turnover, margin, costs를 저장하여 공동 최적화·swap·Shapley(평균 한계 기여, 최적 보장 아님) 등을 별도 코호트에서 비교. 순차 선택 $\Delta J_i=J(P+i)-J(P)$는 P에 의존. 단순 상품 합산은 총 delta 수학 자체를 바꾸지 않지만 실행/청산/마진 단계에서 B/C hedge group 깨질 수 있음. multi-leg group/virtual book/venue+account+instrument/atomicity/legging/hedge 제약 보존; Netting 구현은 외부 Trading System. 단일 Sharpe 최적화·2차 조합 스누핑 금지.
