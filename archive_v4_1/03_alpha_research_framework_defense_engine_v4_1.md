# 03. Alpha Research Framework — 방어 엔진: 신호 공학·결정론적 Judge·대칭 해부·포트폴리오 (V4.1)

- 버전: V4.1-final-canonical | 기준일: 2026-12-15
- 역할: **방어 엔진(Defense Engine)** 정본. 공격 엔진(`06_ALPHA_IDEATION_AND_KNOWLEDGE_ENGINE.md`)이 생성한 Observation과 Hypothesis를 사전등록, 신호 공학 분리, Stage 0~6 결정론적 통계 Judge, Null/Alternative Calibration, 대칭 거래 해부(Symmetric Strategy Autopsy), 2-Track 레짐 제어, 그리고 포트폴리오 결합으로 연결한다.

## 1. 표현 계층 · `Forecast` vs `Position` 2-함수 분리 · 복잡도 계층 (`C0~C6`)

Cross-sectional, 선형성, 롱숏 대칭성, 상시 투자는 서로 독립이며 필수 가정이 아니다. 모든 전략은 관측 피처 $X_t$, 시장 상태 $Z_t$, 계좌·포지션 상태 $S_t$에 대한 조건부 행동 정책으로 표현한다.

$$(X_t, Z_t, S_t) \to \text{conditional forecast/distribution} \to \text{feasible action set} \to \text{decision policy} \to \text{orders}$$

$$a_t^* = \arg\max_{a \in \mathcal{A}_t} E[U(\Delta W_a) \mid X_t, Z_t, S_t], \qquad \mathcal{A}_t \subseteq \{\text{Long, Short, Flat, Hold, Reduce, Hedge, Quote}\}$$

### 1.1 코드 구조 강제: `compute_forecast`와 `signal_to_position` 분리

LLM에게 신호 생성과 진입·청산·사이징·필터를 한 함수에 섞어 짜게 두면, 시그널의 예측력이 좋은 것인지 우연한 매매 규칙이 맞은 것인지 분리가 안 되고 AI Slop이 급증한다. 모든 전략 구현은 반드시 두 함수로 분리한다.

1. **`compute_forecast(data) -> signal` (Stage 1~2 평가 대상):** 순수 예측 신호 또는 상태 지표를 산출한다.
2. **`signal_to_position(signal, vol, cost_profile) -> target_weight` (Stage 3 평가 대상):** 표준화된 결정론적 변환 라이브러리(**Winsorizing $\to$ Vol Scaling $\to$ EMA Decay Smoothing $\to$ No-Trade Buffer**로 미세 진동 턴오버 억제) 또는 가설 본질에 명시된 최소 청산·헤지 규칙을 적용한다.

### 1.2 `C0` Primitive-First와 복잡도 계층 (`C0~C6`)

*(주의: 실행 Lane `L1~L4`와의 기호 충돌을 피하기 위해 모델 복잡도 계층은 `C0~C6`로 표기한다.)*

- **`C0` Primitive 정의:** `C0`는 "선형 모델"이나 "특정 코드 줄 수(100~200줄) 제한"이 아니라 **해당 가설의 경제적 메커니즘을 충실히 표현하는 최소 자유도 원형(Minimal Policy)**이다.
  - 세션 기반 정보 전이 $\to$ 고정 진입 + 시장 시계 타임컷
  - Spread Reversion (`A2`) $\to$ 괴리 진입 + 수렴 시점 청산 (이론적으로 안정적인 고정 헤지 비율 허용)
  - Volatility Breakout / Carry $\to$ 조건 충족 진입 + 상태 기반 종료
  - Cross-sectional Factor (`A3`) $\to$ 고정 랭킹 + 주기적 리밸런싱
- **복잡도 계층 (`C0~C6`):**

| 계층 | 방법 | 도입 및 증분 검증 조건 |
|---|---|---|
| **`C0`** | 가설 최소 원형 (규칙, 임계값, 단순 선형/비대칭/양극단 원형) | 모든 신규 가설의 출발점 |
| **`C1`** | Binning, 무차원 로그 변환($\operatorname{sign}(x_t)\log(1+\lvert x_t \rvert / s_t)$), 사전등록 인과 붕괴 손절(최대 1~2개) | `C0` 대비 증분 효과 및 시행 수 등록 |
| **`C2`** | Piecewise, Spline, GAM, `Finite Regime Bank` 기반 단계 사이징 | Walk-Forward 증분 효용 $\Delta J > 0$ |
| **`C3`** | Quantile / Distributional Regression | 비대칭 Tail 및 불확실성 모델링 필요 시 |
| **`C4~C6`** | Tree/Boosting(`C4`), State-space/HMM/Bayesian(`C5`), NN/RL(`C6`) | **초기 MVP 금지.** 충분한 데이터·비용·검정력 확보 후 인간 CIO 별도 승인 |

- 복잡도는 코드 줄 수가 아니라 **조정한 파라미터 수, 조건 분기 수, 선택한 피처 수, 유효 자유도($df_{\text{model}}$)**로 관리한다.

## 2. Stage 0 ~ 6 연구 라이프사이클 (Signal Evidence vs Policy Evidence 분리)

| Stage | 검증 대상 | 핵심 작업 및 산출물 |
|---|---|---|
| **Stage 0** Feasibility | 실행·데이터 가능성 | PIT 가용성, 4-시각 `Market Clock` 무결성, 기대 독립 사건 수, 최소 검출 가능 효과(MDE) 확인 후 사전등록 |
| **Stage 1** Primitive Signal | **순수 시그널 예측력** *(포지션 전)* | `compute_forecast`의 조건부 예측력, **Horizon & Autocorrelation Term-Structure**($h \in \{15\text{m}, 1\text{h}, 4\text{h}, 1\text{d}, 5\text{d}, 20\text{d}\}$), 회전율당 기대총수익(**RPT**), `2×2` 상호작용, 덤 베이스라인 분류, 인과 감사 |
| **Stage 2** Signal Robustness | **시그널 강건성** | 작동 레짐(`ALWAYS_ON` / `CONDITIONAL_STRESS` / `EVENT_WINDOW`)별 기간 일관성, 이웃 파라미터 고원(Plateau) 중앙 안정성, Block-Shuffle Null, Top-5 극단일 제거 감사 |
| **Stage 3** Executable Policy | **실제 거래 정책** *(자본·비용·체결)* | `signal_to_position` 결합 후 실제 중첩·펀딩·롤오버·보수 비용 반영 순손익, **Breakeven Cost & Latency Surface**, **Symmetric Autopsy**, 다층 목적함수 판정 |
| **Stage 4** Frozen Robustness | **내부 배치 평가** *(Tier B)* | 동결된 코드·파라미터·유니버스·비용의 배치 평가 (노출 이력 태깅된 구간; `INTERNAL_GATE_PASS` 기록, 0-bit 역류 차단) |
| **Stage 5** Prospective | **미래 실시간 검증** *($t > t_{\text{freeze}}$)* | ① `Operational Pass`(시세·신호·가상체결·Implementation Shortfall 분해) + ② `Prospective Evidence`(미래 순손익) |
| **Stage 6** Canary / Production | **실자본 운용** | 소액 Canary 실체결 마찰 검증 후 인간 CIO 별도 승인으로 자본 투입. 결정론적 Kill Switch, Pod Drawdown Ladder, Decay Observatory 가동 |

### 실행 Lane (`L1~L4`)별 검증 차이

- **`L1` Predictive & Event:** forward return의 조건부 예측력과 RPT. 종목 동시 움직임을 독립 표본으로 보지 않으며, 이벤트 전략은 사건 군집(Cluster)과 `available_time` 이후 실행을 강제한다.
- **`L2` Relative Value:** 스프레드 정의와 헤지 비율의 사전 추정(또는 이론적 고정 헤지), `ADF + KPSS` / 공적분, 반감기 $\tau$, 롤링 구조 변화(`CUSUM`), 잔차·베이시스·헤지 비용을 검증한다.
- **`L3` Execution-Critical (Observable Edge & MM):** Observable Edge는 $e_t = \text{executable gap}_t - \text{total cost}_t$의 의사결정 시점 관측, 지속시간, Legging Risk를 기존 Fast Lane(`F0 측정 → F1 shadow → F2 소액 → F3 확대`)으로 검증한다. Market Making은 단순 OHLC 고저 접촉을 체결로 간주하지 않으며, 체결 조건부 Markout, Queue, Inventory, 0% fee/리베이트 구조 확인 및 소액 라이브 검증을 사용한다.
- **`L4` Commercial (WQ):** `02 §6` 및 별도 WQ 런타임 정책을 따른다. BRAIN 시뮬레이션 결과를 자체 투자 사일로의 독립 OOS 증거로 승격하지 않는다.

## 3. 결정론적 통계 Judge 계약 (`judge.py` 구현 명세)

모든 Stage 전환은 아래 **결정론적 계약(Estimand, Null, Dependence, Multiple Testing Family, Decision Rule)**에 따라 `ADVANCE / REVISE / DEFER / REJECT`를 판정한다.

### 3.1 Stage 0 ~ 6 정량 통과 조건

| Stage | 필수 Estimand & 검정 | 기계적 통과 기준 (`ADVANCE`) |
|---|---|---|
| **Stage 0** | 기대 독립 사건 수 $N_{\text{events}}$, 4-시각 정합성 | Hard Gate 위반 0건 + $N_{\text{events}} \ge N_{\min}$ (기본값: 일간/이벤트 $\ge 30$, 장중 $\ge 100$) |
| **Stage 1** *(Signal)* | • **A1/A4:** 조건부 수익 평균 $\hat{\mu}_h$ 및 `2×2` 대비 $\Delta_{\text{interaction}}$<br>• **A2:** Spread 정상성(`ADF` 기각 $\land$ `KPSS` 비기각) 또는 공적분 + AR/OU 반감기 $\tau$<br>• **A3:** 날짜별 Rank IC 평균<br>• **공통 RPT:** $\text{RPT} = \frac{\mathbb{E}[\tilde{s}_t \cdot r_{t \to t+h}]}{\mathbb{E}[\lvert \tilde{s}_t - \tilde{s}_{t-1} \rvert]}$ | ① 지정 표준오차 및 가족 내 보정 $p_{\text{adj}} < 0.05$ (단측 사전등록 방향)<br>② $\text{RPT} \ge 2.0 \times c_{\text{oneway}}$ (Legacy Crypto 경로는 기존 `≥ 3×` 보존)<br>③ `Prefix-Truncation` + `Future-Perturbation` 통과 |
| **Stage 2** *(Robustness)* | 기간별 부호, 이웃 파라미터 고원, Block-Shuffle Null 200회+, Top-5 극단일 제거 | ① `ALWAYS_ON`: 연도 $\ge 2/3$ 동일 부호 & 유의한 반대 연도 0개 (`CONDITIONAL_STRESS`/`EVENT_WINDOW`: 사전 사건군 $\ge 60\%$ 동일 부호)<br>② 이웃 파라미터 셀 중앙값이 원시 효과의 $\ge 50\%$ 유지<br>③ Top-5 극단일 제거 후 부호 유지<br>④ Block-Shuffle Null 대비 경험적 $p < 0.05$ |
| **Stage 3** *(Policy)* | 순수익률 평균 HAC 하한 $\text{LCB}_{95}(\hat{\mu}_{\text{net}})$, `Breakeven Cost Multiplier`, 계좌 기준 IS MaxDD | ① 기준 보수 비용에서 $\text{LCB}_{95}(\hat{\mu}_{\text{net}}) > 0$ (Legacy Crypto: `Calmar ≥ 2 or Sharpe ≥ 1` 병행 보고)<br>② `Breakeven Cost Multiplier ≥ 1.5x` (저마진 프로파일은 `cost_floors.yaml` 지정 배수)<br>③ IS MaxDD $\le$ 사일로 하드 캡<br>④ `Symmetric Autopsy` 생성 완료<br>*(예외 1: Stage 1~2 통과 후 비용에서만 탈락 시 `SIGNAL_POOL_CANDIDATE` 보존 / 예외 2: 기존 포트폴리오 최악 10% 방어 시 `DIVERSIFIER_SLEEVE` 경로 평가)* |
| **Stage 4** *(Gate)* | 동결 후보 배치 평가 순수익 및 IS 대비 감쇠율 | 사전등록 방향 순수익 $> 0$ 및 Sharpe 유지율 $\ge 40\%$ (`INTERNAL_GATE_PASS`로 기록; 노출 구간이면 독립 OOS 표기 금지) |
| **Stage 5** *(Prospective)* | `Operational Pass` + `Prospective Performance` | • `Canary Eligibility`: Operational Pass 30~90일 무결함 + Implementation Shortfall 허용 범위 내 (인간 CIO 승인; 실체결 마찰 검증 목적)<br>• `Production Eligibility`: 누적 독립 표본과 위험조정 성과가 사전등록 기준 충족 시 별도 승인 |
| **Stage 6** *(Canary / Live)* | 실체결 슬리피지, 계좌 위험 한도, `CUSUM` Decay 감시 | • **유지:** 실체결 오차 허용 내 + Pod DD Ladder 100% 미만<br>• **축소/중단:** DD Ladder 도달, Kill Switch 발동, 또는 `Decay Observatory` 경보(`REDUCE / SUSPEND / RETIRE / DORMANT_UNLOVED`) |

### 3.2 검정 방법 및 Multiple Testing Family 고정

- **Multiple Testing Family 경계:** Holm-Bonferroni의 가족 크기 $m_{\text{dev}}$는 **`(campaign_id, hypothesis_root_id)` 내에서 Confirm/Dev에 등록된 모든 변형 수**로 고정한다. Discovery의 `evaluated_cells`는 별도 예산으로 기록하되, Stage 3 DSR 계산 시 캠페인 전체 $N_{\text{unique}}$ 및 `high_eda_breadth` 경고 플래그로 반영한다.
- **프로파일별 기본 검정 매핑:**
  - *시계열 중첩 수익률 (`A1/A4`):* Newey–West HAC ($\text{lag} \ge \lceil h / \Delta t \rceil$) + 보조 Stationary Block Bootstrap ($\text{block} \ge 2h/\Delta t$) + 가족 내 Holm.
  - *횡단면 패널 (`A3`):* 날짜별 횡단면 IC/Fama–MacBeth 산출 후 시계열 Newey–West HAC + 가족 내 Holm + Stage 3 DSR.
  - *사건 기반 (`Event/Stress`):* Event-Date Cluster Bootstrap + 가족 내 Holm.
  - *상대가치 (`A2`):* ADF + KPSS 병행 + OOS Rolling(또는 이론적 고정) 헤지 잔차 Block Bootstrap + CUSUM 구조변화 진단 + Stage 3 DSR.
  - *다수 후보 벤치마크 비교 (`Sprint 2+`):* Romano–Wolf 또는 Hansen SPA Test.

### 3.3 다중 시행 회계 (6종 지표) 및 Null + Alternative Calibration 스위트

SQLite Ledger에 다음 6종 지표를 모두 분리 기록한다: $N_{\text{raw}}$(실제 실행 수), $N_{\text{unique}}$(고유 데이터·설정·수식 수), $N_{\text{hypothesis}}$(검정 가설·변형 수), $N_{\text{exposure}}$(평가 조회 횟수), $df_{\text{model}}$(모형 유효 자유도), $N_{\text{eff}}$(의존성 고려 유효 검정 수 추정치).

- **Calibration 원칙:** 모든 전략을 기각하는 시스템은 위양성률이 0%이지만 쓸모가 없다. 또한 독립 Null 캠페인 50회에서 거짓 양성 0건을 관측해도 단측 95% 정확 신뢰상한은 약 `5.82%`다. 따라서 결정론적 통계 엔진은 대규모 합성 시드에서 **Null(Size)과 Alternative(Power)를 동시 교정**한다.

| 합성 환경 | 테스트 대상 (Size vs Power) |
|---|---|
| `White noise` | 기본 거짓 양성률 (Size) |
| `GARCH · Fat-tailed noise` | 변동성 군집 및 극단값에서의 위양성 통제 |
| `공통 Factor + 종목별 noise` | 횡단면 의존성 하에서의 오검출 통제 |
| `구조 변화 · 레짐 전환` | 비정상성 및 레짐 필터 과적합 통제 |
| `알려진 약한 선형 알파` | 기본 검정력 (Power) |
| `알려진 비선형 · 비대칭 알파` | `C0` 비선형 원형 및 `2×2` 대비의 발견 능력 |
| `의도적 미래 참조 (1-bar look-ahead)` | `Prefix-Truncation` / `Future-Perturbation` 적발률 100% |
| `비용 차감 후 사라지는 알파` | `RPT` 및 `Breakeven Cost Surface` 판정 정확도 |

## 4. 3필드 실패 분류 및 Symmetric Strategy Autopsy

단일 열거형 대신 **3개의 독립 필드 + 복수 실패 태그**로 판정을 기록한다.

```yaml
execution_status: VALID        # VALID | INVALID | BLOCKED
evidence_status: SUPPORTED     # SUPPORTED | INCONCLUSIVE | REFUTED_IN_SCOPE
decision: REJECT               # ADVANCE | REVISE | DEFER | REJECT | SIGNAL_POOL | DORMANT_UNLOVED
failure_tags: [COST, FRAGILITY] # DATA, IMPL, STAT_NULL, UNDERPOWERED, COST, FRAGILITY, REDUNDANT, REGIME, RISK
```

### Symmetric Strategy Autopsy (대칭적 거래 기회 해부)

손실일만 뽑아 사후 레짐 필터를 피팅하는 선택 편향을 막기 위해, Stage 3/Dev 종료 시 **전체 거래 기회 5개 구간(큰 손실일 · 일반 손실일 · 일반 수익일 · 큰 수익일 · 미거래 Flat 기회)**을 대칭 분석한다.

- **시간적 인과 분리:** 진단 변수는 반드시 **진입 의사결정 이전 관측 가능 변수(Ex-ante)**와 **진입 이후 결과 설명용 변수(Ex-post)**를 분리한다. Ex-post 변수는 레짐 필터 후보로 절대 사용할 수 없다.
- **필수 상충 지표 보고:** 어떤 레짐 조건 $I_t \in \{0, 1\}$을 제안할 때는 반드시 `Avoided Loss`(회피한 손실), `Missed Profit`(함께 포기한 수익), 순기대수익 변화 $\Delta r_t = -(1 - I_t)r_t$, `Exposure Reduction`, `Risk-adjusted Increment`를 함께 보고한다.
- **No Noise Rescue:** 전체 구간에서 통계적 생명력이 0인 노이즈(`STAT_NULL`)를 사후 레짐 필터로 구제하는 것을 금지한다.

## 5. 2-Track 레짐 아키텍처 · 포트폴리오 · Decay Observatory

### 5.1 2-Track 레짐 아키텍처 (무한 레짐 증식 및 과적합 차단)

1. **`DIVERSIFIER_SLEEVE` (Line-Item Risk 방어 — 타이밍 분류기 금지):** 위기·급변 국면은 전환 직후 며칠에 대부분의 수익이 집중되므로 지연 분류기를 달면 놓친다. 기존 포트폴리오 최악 10% 구간에서 방어력을 보이는 전략은 **항시 소량 변동성 예산으로 켜 두는 보험**으로 운용한다.
2. **Track 1 — `Finite Regime Bank` (`policies/regime_bank.yaml`, 외생 5종 고정):** 전략마다 새 레짐을 창작하지 않고, 거래 전(Ex-ante) 관측 가능한 공용 상태 5종(`REG-01 Trend`, `REG-02 Volatility`, `REG-03 Liquidity`, `REG-04 Correlation`, `REG-05 ExAnteSpread`) 중 **최대 1개**만 선택한다. `C0` 통과 후 `C2`에서 $t-1$까지 추정된 윈도우로 미래 $t$에 `0x / 0.5x / 1.0x / 1.5x` 단계 사이징을 적용해 전환비용 차감 후 $\Delta J > 0$이고 `Avoided Loss > Missed Profit`일 때만 채택한다. (제도 변화는 ML 분류기가 아니라 `Pool C` 이벤트 플래그 `O12`로 처리한다.)
3. **Track 2 — `Alpha Momentum & Pod Drawdown Ladder` (내생 성과 사이징, PM 일괄 적용):** 전략별 자유도 증가 0으로, 중앙 PM 계층에서 전략의 최근 롤링 성과에 따른 비중 조절 및 기계적 드로다운 계단(허용 DD의 50% 도달 시 0.5x, 75% 도달 시 0.25x, 100% 도달 시 강제 Flat)을 적용한다. 단, 평균회귀형 스타일(`Mean-Reverting / Quant Winter`)과 `DIVERSIFIER_SLEEVE`는 바닥 청산 역효과를 막기 위해 Track 2 적용 대상에서 제외한다.

### 5.2 포트폴리오 결합 · 실제 퀀트펌 Pod 메커니즘 · Decay Observatory

- **유효 독립 전략 수:** 동일 변동성·비중·쌍별 상관 $\rho$에서 $N_{\text{eff}} = \frac{N}{1 + (N-1)\rho}$. ($N=1000, \rho=0.1 \implies N_{\text{eff}} \approx 9.91$.) 명목 알파 수가 분산을 보장하지 않는다.
- **결정론적 베이스라인 우선:** 초기에는 변동성 타겟팅, Shrinkage Covariance, HRP, 위험 한도 기반 배분 등 단순 정책을 사용하고, AI 보조 PM은 `PMReadiness = f(유효 전략 수, 공통 위험, 관측 기간, 비중 추정 불확실성)`이 충족되고 단순 베이스라인보다 우월한 증거가 있을 때만 활성화한다.
- **Pre-Trade Signal Netting:** Stage 1~2를 통과했으나 단독 비용에서 탈락한 `SIGNAL_POOL_CANDIDATE` 신호들을 동일 자산군에서 중앙 결합·상계(Netting) + No-Trade Buffer를 적용해 순변화분만 주문한다.
- **Center Book Risk Overlay:** 개별 Pod의 표현 자유는 100% 보장하되, 전사 합산 노출(BTC/KOSPI/USDKRW/Vol Beta)이 한도를 초과할 때만 저비용 대표 선물 1개로 중앙 헤지한다.
- **Conditional Tail Beta:** $\beta_i^{\text{tail}} = \frac{\operatorname{Cov}(r_i, r_P \mid r_P \le q_{0.05})}{\operatorname{Var}(r_P \mid r_P \le q_{0.05})}$. 표본 부족 시 `INSUFFICIENT_TAIL_SAMPLE`로 기록하고 스트레스 시나리오 및 보수 한도로 보완한다.
- **Alpha Decay Observatory & Champion/Challenger:** 효과 크기, 신호 빈도, 비용, 체결, 유동성을 감시하며 `CUSUM`/변화점 경보로 `OBSERVE / REDUCE / SUSPEND / RETIRE / DORMANT_UNLOVED`를 판정한다. 실운용 개선안은 기존 `improvement_protocol.md`처럼 제안 시점 $t_p$ 이후의 새로운 Prospective 데이터에서 Champion/Challenger를 비교하며 인간 승인 없이 배포하지 않는다.

## 6. 순차 Meta-Research (`M01` ~ `M07`)

7개 군을 동시에 운영하지 않고, 동등한 예산과 독립 코호트에서 **한 번에 하나의 연구 요소만 순차 비교**한다.

| ID | Control (기준선) | Challenger (검증 대상) | 주요 판정 지표 |
|---|---|---|---|
| **`M01`** | Text-only Ideation | Empirical Cross-EDA + 3-Pool 추가 | 실행 가능 스펙률, 잔차 직교성, Stage 1~3 통과율, 비용/발견 |
| **`M02`** | 단일 LLM 검토 | 이종 모델 Red Team + Code-to-Claim 추가 | 감사/누출 적발률, 위양성 감소 |
| **`M03`** | Memory 없는 연구 (`Fresh`) | Scoped Derived Wiki 추가 | 중복률, 신규 메커니즘 커버리지 |
| **`M04`** | 일반 Wiki | Symmetric Autopsy + Failure Ledger 추가 | 파생 가설 생존율, 레짐 증분 효용 |
| **`M05`** | 기본 탐색 예산 | Coverage Quota / QD 탐색 추가 | 메커니즘 다양성, 독립 포트폴리오 기여 |
| **`M06`** | `C0` Primitive 고정 | `C1~C3` 비선형·비대칭 확장 | Walk-Forward 증분 효용 $\Delta J$ |
| **`M07`** | 결정론적 PM (Vol-Target/HRP) | AI 보조 PM | 독립 코호트 포트폴리오 효용 및 Tail Risk |