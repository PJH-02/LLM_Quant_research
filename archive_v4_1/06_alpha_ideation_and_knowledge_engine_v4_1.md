# 06. Alpha Ideation and Knowledge Engine — 공격 엔진 최종 정본 명세 (V4.1)

- 문서 버전: V4.1-final-canonical | 기준일: 2026-12-15
- 역할: **공격 엔진(Attack Engine)** 정본. 방어 엔진(`03_ALPHA_RESEARCH_FRAMEWORK.md`)이 가설 생성 이후의 검증·통계·대칭 해부를 담당한다면, 본 문서는 **AI가 기존 팩터 재조합과 과잉 Hard Gate의 역설을 동시에 피하면서 비자명한 중빈도(Mid-frequency) 알파와 아카데믹 알파 확장을 발굴·변형·현지화하는 전 과정**을 규정한다.
- 핵심 철학: **"가설은 대담하게 발산하고, 증거는 보수적으로 해석하며, 자본은 가장 엄격하게 배분한다."**

---

## 1. 연구 파이프라인 구조: 4-단계 발산·선별·현지화·검증

지식 공간에서의 자유 발산과 데이터 공간에서의 통계적 증거 소모를 분리하여, 데이터에 직접 닿지 않는 초기 단계에서 창의성과 다양성을 최대한 보존한다.

| 단계 | 수행 작업 | 데이터 접근 | 통제 및 예산 원칙 |
|---|---|---|---|
| **1. Idea Space**<br>*(자유 발산)* | `Pool A × Pool B × Pool C` 자유 조합, 강제 충돌, 빼기 연산, 아카데믹 4축 확장, 제약 역도출 초안 **30~50개** 생성 | **없음** ($I(H; D_{\text{eval}} \mid K) = 0$, 단 선행 지식 $K$의 사전학습/과거 노출 조건부) | **Wide Generation:** 지식 원자 개수 하드캡 폐지. 핵심 연구 질문은 1개로 좁히되 참조 원자 수는 토큰 예산 내에서 자유 |
| **2. Hard / Soft Triage**<br>*(무데이터 선별 + Audit Sample)* | 객관적 실행 불가만 **Hard Gate**로 탈락시키고, 나머지는 **Soft Gate**로 우선순위 배정 (**8~12개**) + **Audit Sample 1~2슬롯** 강제 포함 | **없음** | LLM 선호도 편향으로 희소한 비정형 알파(Recall)를 잃지 않도록 보류군에서 1~2슬롯 의무 통과 |
| **3. Discovery EDA & Localization**<br>*(형태 변형 및 관측)* | **Discovery 구간 전용** Cross-EDA(`2×2` 상호작용 포함), 4-축 현지화, 좌표계 변환, Classic Behavior Audit (**3~5개**) | **Discovery Split 전용** (예: Crypto 2020) | `Query Budget` + `Search-cell Budget`(`evaluated_cells`) 분리 기록. 작동 레짐 유형(`ALWAYS_ON` vs `STRESS/EVENT`)별 맞춤 기준 적용 |
| **4. Confirm / Validation**<br>*(방어 엔진 `03`)* | 확정된 소수 가설 + 경쟁 가설 + 반증 실험을 사전등록 투입 | **Dev / Gate / Prospective** | `Forecast/Position` 2-함수 분리, 결정론적 Judge 계약, 2-Tier Sandbox, Exposure Inheritance |

---

## 2. 3-Pool 지식 공간 (Knowledge Atoms) 및 증거 수준 관리

초기 코퍼스(20~40편) 단계에서는 전용 Vector DB나 복잡한 `PageIndex` JSON 트리 파이프라인을 구축하지 않고, **Markdown 섹션 분할 + SQLite FTS5**와 **3-Pool 정형 원자 카드**로 운영한다.

### 2.1 모든 지식 원자의 필수 증거 수준 메타데이터 (`MUST`)

출처만 적으면 AI가 논문의 추론이나 자신의 상상을 확인된 경제 법칙으로 착각한다. 모든 원자 카드에는 반드시 **주장 단위 증거 수준**을 포함한다.

```yaml
claim_type: empirical_finding   # documented_fact | theoretical | empirical_finding | practitioner_heuristic | ai_inference
source_locator: "Haddad et al. (2021), Sec 3.2, p.18"
evidence_scope:
  market: us_bond_market
  sample_period: "2008-2020"
  identification: observational
transfer_status: untested       # untested | dev_supported | contested | refuted_in_scope
contradictory_evidence: []
```

### 2.2 `Pool A` — 학술 메커니즘 원자 (`(A, C, E, B, T, F)` + `Return Source`)

외부 논문에서 추출할 것은 원문의 진입 파라미터가 아니라 **어떤 제약이 어떤 참여자 행동을 유발하는가**($M = (A, C, E, B, T, F)$)와 **수익 원천(`Return Source`)**이다. 모든 거래에 금전적 패배자(`Alpha Payer`)를 억지로 특정하지 않고, 위험 프리미엄·유동성 공급 보상·보험 수요·제약 차이를 포괄한다.

```yaml
mechanism_id: M-FORCED-FLOW-001
name: constrained_intermediation
claim_type: empirical_finding
source_locator: "Haddad, Moreira & Muir (2021), Sec 3.2"
evidence_scope: {market: us_bond_market, sample_period: "2008-2020", identification: observational}
actor: [liquidity_seeking_investors, constrained_dealers]
constraint: [limited_intermediation_capacity, balance_sheet_cap]
trigger: [urgent_cash_demand, volatility_spike]
behavior: [persistent_asset_sales, limited_absorption]
transmission: [selling_pressure, liquidity_deterioration, dislocation]
failure_conditions: [abundant_dealer_liquidity, central_bank_backstop]
return_source:
  type: constrained_flow_and_liquidity_provision
  plausible_participants: [liquidity_seeking_investors, constrained_dealers]
  evidence_strength: indirect
  compensation_for: [liquidity_risk, inventory_risk]
  why_edge_may_persist: [recurring_position_adjustment, limited_intermediation_capacity]
  alternative_explanations: [common_risk_premium, measurement_artifact]
observable_proxy_candidates:
  crypto: [forced_liquidation_vol, perp_basis_dislocation, bid_ask_proxy]
  korea: [etf_rebal_flow, foreign_futures_sell_burst, usdkrw_excess_gap]
not_established: [universal_price_reversal, crypto_profitability, optimal_horizon]
transfer_status: untested
```

#### 초기 우선 투입 코퍼스 (30편 구성 예시)
- **개인 연구·실무 면담 (8편, 최우선):** 임진철 선배님 세션(2026-11-23 필기·녹취 병합 1개 Source Family + 한화투자증권 MM 정리), `다양한 알파 팁.md`, 기존 `crypto_research` Ledger, CEX/DEX·AMM 연구, 국내 지수·선물·환율 연구, ETF Fair Value/iNAV 연구, TNIC 연구, Bellman 회고.
- **핵심 학술 문헌 (10~15편):**
  - *장중 시간성·투자자 이질성:* Lou·Polk·Skouras(2019), Gao·Han·Li·Zhou(2018), Heston·Korajczyk·Sadka(2010), Bogousslavsky(2021)
  - *강제 수급·헤징·분절:* Cheng·Madhavan(2009), Baltussen et al.(2021), Etula et al.(2020), Haddad·Moreira·Muir(2021), Makarov·Schoar(2020)
  - *유동성·미시구조·리드래그:* Nagel(2012), Avellaneda·Lee(2010), Cont·Kukanov·Stoikov(2014), Easley·López de Prado·O'Hara(2012), Huth·Abergel(2014)
  - *스타일 프리미아·변동성·캐리·네트워크:* Jegadeesh·Titman(1993), Asness·Moskowitz·Pedersen(2013), Koijen et al.(2018), Moreira·Muir(2017), Corsi(2009), Hoberg·Phillips(TNIC), Menkhoff et al.(FX), Ilmanen·Maloney(2025, Academic Alpha)
- **거래소·시장 제도 (6편):** Binance/OKX/Hyperliquid API·펀딩·청산 규정, KRX 호가단위·경매·선물·NXT 규정, 한국은행 ECOS, OpenDART, SEC EDGAR, BIS/CLS.
- **실무 블로그·AI 방법론 (6편):** Man Institute, Alpha Architect, Robert Carver, Hudson & Thames, AlphaAgent(2025), Gentner(Structure-Mapping).

### 2.3 `Pool B` — 실무 크래프트 & 변환 연산자 (`practitioner_heuristic`)

실무자 인터뷰 및 알파 팁을 일반 텍스트가 아닌 **1급 연구 연산자**로 컴파일하되, 보편 법칙이 아닌 **연구 휴리스틱(`claim_type: practitioner_heuristic`)**으로 명시하여 대안과 함께 검증한다.

| ID | 실무 크래프트 연산자 | 핵심 기능 및 실무 근거 | AI 과적합 방지를 위한 시스템 번역 규칙 |
|---|---|---|---|
| **`B01`** | **Multi-Asset OLS Fair-Value** | 현물 단독이 아닌 연동 자산 전체(지수·ETF·레버리지 ETF 헤지 물량·선물·옵션·미장)를 롤링 OLS로 프라이싱해 이론가 괴리 추출 | 롤링 추정 시점 $t-1$ 엄수; OLS 적합값이 참 가격이라는 보장 없으므로 잔차 안정성 검정 |
| **`B02`** | **Regime-as-Sizing** | 레짐 자체로 매매하지 않고, 유효 원형 전략을 `Finite Regime Bank` 국면으로 분할해 단계 사이징(`0x / 0.5x / 1.0x / 1.5x`) 적용 | `C0` 통과 후 `C2`에서 $t-1$ 기준 Walk-Forward 증분 효용 $\Delta J > 0$ 및 `Avoided Loss > Missed Profit`일 때만 채택 |
| **`B03`** | **Clock-Anchored Time-Cut** | 타시장 개폐장·동시호가·펀딩 정산 시각 등 유동성 경계에서 기계적 청산 적용 | 강제 규칙이 아닌 세션 전이 가설의 표준 `C0` 후보 (익절 0개·7중 손절은 원문 그대로 강제하지 않고 `C0` 우선 + `C1` 사전 인과 손절 최대 1~2개로 제한) |
| **`B04`** | **Correlation-Break Detector** | KTB–코스피–달러 등 기존 상관관계 붕괴 시 평균회귀를 0x 중단하고 붕괴 방향·변동성 레짐으로 전환 | 상관 붕괴 자체는 매매 방향을 주지 않으므로 방향 규칙 별도 명시 |
| **`B05`** | **Forced Institutional Flow** | 국내·홍콩 레버리지 ETF 종가 TWAP 리밸런싱·자사주 매입 등 기관의 가격 불문 강제 물량 선취매 | 단순 장중 모멘텀 대비 AUM/수급 비중 반증 실험 필수 |
| **`B06`** | **Capacity-Saturation Scanner** | 증권사 북 한도 포화 등으로 평소 불가능한 차익 괴리가 벌어지는 예외 마비 구간 포착 | 실제 북 한도 직접 관측 불가 시 스프레드·거래대금 극단 프록시로 명시 |
| **`B07`** | **Tick-Size Regime Filter** | KRX 주가 구간별 호가 단위 변경(예: 20만 원 경계 500원 25bp vs 100원)에 따른 경쟁 밀도·예측 난이도 변화 분리 | KRX 공식 호가 단위표 Factsheet 연동 |
| **`B08`** | **Parameter Plateau Selector** | 파라미터 공간의 뾰족한 피크 대신, 인접 파라미터 변화에 둔감한 등고선 고원(Plateau) 정중앙 선택 | 고원 역시 표본 내 과적합 가능하므로 Walk-Forward 확인 |
| **`B09`** | **Scale-Normalized Concave Transform** | 호가·수급 불균형의 체감 반응을 반영하되, 단위 의존성을 없애기 위해 과거 정보만으로 추정한 스케일 $s_t > 0$로 무차원화: $f(x_t) = \operatorname{sign}(x_t)\log(1 + \lvert x_t \rvert / s_t)$ | 선형·로그·Binning 중 우월성은 실험으로 비교 |
| **`B10`** | **Coordinate Switching** | 고정 시간봉 대신 **거래량/달러 시계(Volume Clock)**, **시간대별 Z-Score**, **장중 경로 요약량(CLV/반분산/왜도)**, **횡단면 분산**으로 좌표계 치환 | 좌표계 변환도 1개 탐색 시행으로 기록 |

### 2.4 `Pool C` — 4-시각 Market Clock & Transmission Hypothesis Graph

- **4-시각 Market Clock (`market_clock.py`):** 모든 데이터와 신호는 다음 불변조건을 충족해야 한다.
  $$t_{\text{event}} \le t_{\text{available}} \le t_{\text{decision}} < t_{\text{execution}}$$
- **Transmission Hypothesis Graph (`policies/transmission_graphs/*.yaml`):** 확정 인과 지도가 아니라 검증해야 할 전이 가설 지도다(`expected_direction: unknown` 기본). AI가 인간이 등록한 관계에만 갇히지 않도록 Discovery 탐색 예산을 4분할한다: `Known-edge Exploration(40%) / Graph Extension(25%) / Relationship Contradiction(20%) / Unconstrained Discovery(15%)`.

## 3. 6대 발상 경로 · 12개 연산자 상세 · 아카데믹 알파 4축 확장

### 3.1 6개 독립 Ideation 경로 (`Memory Dial` 연동)

| 경로 | 출발점 | 진행 방식 | 초기 활성화 |
|---|---|---|---|
| **`R01` Empirical-first** | Discovery 시장 데이터 | Cross-EDA 관측 $\to$ 이상 현상 $\to$ 경쟁 가설 | **Sprint 1** |
| **`R02` Mechanism-first** | 논문·금융 이론 (`Pool A`) | 경제적 메커니즘 $\to$ 관측 가능 예측 (Discovery 미통과 시에도 이론 근거 강하면 사전등록 허용) | Sprint 2 |
| **`R03` Constraint-first** | 제도·참여자 제약 (`Pool C`) | *"누가 가격 불문 거래해야 하는가?"* $\to$ 비자발적 행동 $\to$ `Return Source` 역도출 | **Sprint 1** |
| **`R04` Analogy & Academic-first** | 타시장 메커니즘 & 스타일 프리미아 | 구조적 유추(`Structure-Mapping`) + **아카데믹 알파 4축 확장** $\to$ EDA 현지화 | **Sprint 1** |
| **`R05` Contradiction-first** | 이론-관측 불일치·상관 붕괴 | 기존 관계 붕괴 조건 탐색 $\to$ 새로운 설명 | Sprint 2 |
| **`R06` Failure-first** | 과거 실패·Symmetric Autopsy | 실패 원인 분해 $\to$ 경쟁 설명 및 레짐 가설 파생 | Sprint 2 |

### 3.2 12개 논리적 Ideation 연산자 (프롬프트 카탈로그)

- **Mechanism Mutation (새 연구 가족 생성):**
  - `O01` **Cross-Market Transfer:** 타시장의 구조적 메커니즘 $(A,C,E,B,T,F)$을 `Structure-Mapping`으로 현지 시장에 이전.
  - `O06` **Mechanism Inversion:** 평상시 동행하던 관계가 특정 시장 스트레스·참여자 제약에서 반전되는 조건 발굴.
  - `O07` **Missing Response (반응 부재):** 충격 발생 시 과거 민감도가 높던 자산이 반응하지 않는 현상 자체를 정보로 활용(지연 수렴 vs 관계 무효화 구별).
  - `O08` **Sequence Transformation (순서 변환):** 동일한 변수 조합이라도 발생 순서($\text{FX}\to\text{Equity}$ vs $\text{Equity}\to\text{FX}$)에 따른 가격발견 경로 차이를 구분.
  - `O09` **Constraint Substitution (제약 치환):** 채권 펀드의 현금 확보 압력을 파생상품 증거금 압력 등 다른 참여자의 유사 제약으로 치환.
  - `O11` **Failure Decomposition:** `Symmetric Autopsy`에서 드러난 실패·기회비용 원인을 새 경쟁 가설로 분해.
  - `O12` **Structural Change:** 제도·거래소 구조 변화(예: KRX 넥스트레이드 NXT 도입, 호가 단위 변경) 전후 비효율 생성·소멸 연구.
- **Refinement / Transformation Mutation (구현·표현 변형):**
  - `O02` **Residualization:** 공통 요인을 회귀 차감한 순수 잔차 충격 분리(Raw/Standardized 충격과 병렬 비교).
  - `O03` **Cross-Asset Conditioning:** 외부 자산 상태 $Z$에 따른 기존 신호 $X$의 조건부 작동 탐색.
  - `O04` **Clock Splitting:** 경제적 의미가 다른 세션·경매·정산 시간창 분리.
  - `O05` **Asymmetry & Horizon Decoupling:** 상승·하락 충격 및 롱·숏의 진입·보유기간·청산 비대칭 분리.
  - `O10` **Proxy Substitution:** 직접 관측 불가능한 현상의 대체 관측 프록시 및 `Data Opportunity` 도출.

### 3.3 4대 기계적 생성 프로토콜

1. **강제 충돌 합성 (Forced Structural Collision):** SQLite가 이질적인 `Pool A` 카드 2장을 강제 조인해 투입한다: ① 실패-트리거 결합($F_1 \to E_2$: 전략 1이 깨지는 조건을 전략 2의 진입 조건으로 전환), ② 동일 제약·이종 시장 충돌($C_1 = C_2$), ③ 모순 해결 합성($B_1 = -B_2 \implies$ 두 이론이 갈리는 경계 상태 변수 $Z$ 1개 도출).
2. **3단계 빼기 연산 (Subtraction & Stripping):** ① 암묵적 가정 삭제(상시 투자, 롱숏 대칭, 동일 보유기간 중 1개 삭제), ② 주성분 차감(예: `거래량 급증 + 가격 돌파`에서 가격 돌파를 빼고 '흡수/유동성 충돌' 추출), ③ 과밀 알파의 진입 삭제 $\to$ 참여자 손절·청산 트랩 구간 추출.
3. **Slow-Context $\times$ Fast-Trigger:** 하루 1회 확정되는 느린 맥락($Z_{\text{daily/overnight}}$)과 5~60분 장중 트리거($X_{\text{intraday}}$)의 교차 결합.
4. **Classic Alpha Behavior Audit (재사용 벤치마크 스위트):** 유명 논문 원형 15~20개를 재사용 가능한 벤치마크 스위트로 관리한다. 부진한 성과를 곧바로 "Crowding 사망"으로 단정하지 않고, `Execution / Regime / Measurement / Transfer 실패`를 구분해 경쟁 가설을 생성한다.

### 3.4 Academic Alpha 4-Axis Extension & Quant Winter 모니터

AQR 프레임워크를 반영하여, 검증된 학술 기둥(모멘텀, 단기반전/유동성 공급, 캐리, 밸류/상대저평가, 저위험/변동성 관리)을 단순 복제하지 않고 **4개 축으로 확장**하는 전용 트랙을 운영한다.
- **축 1 (Measurement Refinement):** 시장조정·변동성조정·오버나이트/인트라데이 분리로 SNR 개선.
- **축 2 (Modality Shift):** 가격 신호를 펀더멘털·공시·파생(펀딩/OI/옵션) 모멘텀으로 전환.
- **축 3 (Cross-Signal / Network):** TNIC 동적 Peer, 공급망, ETF 구성종목↔지주사/선물 등 경제적 연결망 간접 충격 포착.
- **축 4 (Cross-Asset & Spillover):** 주식 논문을 선물·채권(KTB)·FX·크립토로 이식하고 자산군 간 모멘텀 스필오버 탐색.
- **스타일 스프레드 & 퀀트 윈터 보존:** 스타일 스프레드(펀딩 스프레드, 밸류/모멘텀 분산)가 넓어졌는데 최근 구간 손실로 대중이 이탈 중인 전략은 영구 폐기(`RETIRED_STRUCTURAL`) 대신 **`DORMANT_UNLOVED`**로 보존하여 스프레드·크라우딩 완화 시 재활성화 후보로 관리한다.

## 4. Cross-EDA (`2×2` 상호작용 대비) & 4-Step EDA 현지화

### 4.1 6대 Cross-EDA 유형 & `2×2 Conditional Contrast` (`cross_eda.py`)

3개의 공통 Python 연산(`extract_state()`, `scan_response()`, `compare_relationship()`)으로 6대 연구 유형(`Conditional Path`, `Conditional Signal`, `Relationship Breakdown`, `Missing Response`, `Sequence Dependency`, `Propagation Network`)을 실행한다.

외부 상태 $Z$가 독립적인 가산 효과($Y = X + Z + \epsilon$)만 내는지, 실제로 $X$의 예측력을 바꾸는 상호작용($h(X, Z)$)이 있는지를 구별하기 위해 **`scan_response()`는 반드시 `2×2 Conditional Contrast`와 4종 베이스라인 비교를 기본 출력**한다.

$$\Delta_{\text{interaction}} = (\mu_{11} - \mu_{01}) - (\mu_{10} - \mu_{00})$$

- **필수 4종 병렬 비교:** `No Signal` (자연 시장 방향) / `X-only` (원래 신호 단독) / `Z-only` (외부 상태 단독) / `X conditioned on Z` (결합 증분 가치).
- **EDA Search Accounting (`eda_queries` 테이블):** 호출 횟수(`Query Budget`)뿐 아니라 `requested_dimensions`, `evaluated_cells`(내부 격자 크기), `visible_cells`, `selection_rule`을 모두 기록하여 내부 탐색 규모를 투명하게 추적한다.

### 4.2 4-Step EDA-Guided Localization Protocol

1. **Step 1 — Deconstruct:** 원 논문의 미국 파라미터를 박리하고 핵심 메커니즘만 추출.
2. **Step 2 — Institutional Re-mapping:** `Pool C`에서 현지 참여자·제도·이벤트로 치환.
3. **Step 3 — 4-Axis Localization EDA (Discovery 전용):** ① `Driver Split`(Raw vs Standardized vs Multi-Asset OLS Residual 병렬 비교), ② `Clock Morph`(전체 세션 히트맵), ③ `Symmetry & Condition Morph`(상승/하락 충격 및 변동성 국면 분리), ④ `Clock/Decay Morph`(시간봉 vs Volume Clock, IC-by-Lag 반감기).
4. **Step 4 — 작동 레짐 맞춤 진단 & Baseline Lock:** 모든 가설에 반기 부호 일관성을 일률 강제하지 않고 작동 레짐(`ALWAYS_ON`은 기간별 안정성, `CONDITIONAL_STRESS`/`EVENT_WINDOW`는 사전 사건군 반응, 표본 부족 시 `UNDERPOWERED`)에 맞춰 평가한다. Confirm IS에서는 반드시 **원 논문의 순진한 복제(Naive Baseline)와 현지화 버전(Localized Variant)을 병렬 검증**한다.

## 5. Hard Gate vs Soft Gate Triage & Audit Sample 정책

LLM의 선호도 편향이 희소한 비정형 알파의 Recall을 죽이지 않도록 **객관적 Hard Gate**와 **우선순위 Soft Gate**를 엄격히 분리한다.

| 구분 | 기준 항목 | 처리 방식 |
|---|---|---|
| **Hard Gate**<br>*(즉시 탈락 / 격리)* | • 데이터 미래 참조 또는 4-시각 `Market Clock` 위반<br>• 거래 불가능한 시각·체결 가정 또는 권한 위반<br>• 명백한 회계·수식·논리 모순<br>• 필요 데이터 미보유 (`BLOCKED_DATA` + **`Data Opportunity Queue`**에 기대 연구 가치·대리변수·수집비용 기록) | 예외 없이 즉시 차단. 단, 데이터 부족은 영구 폐기가 아니라 확보 우선순위 큐로 이관 |
| **Soft Gate**<br>*(우선순위 배정)* | • `Code-to-Claim Consistency Audit`: 선언한 피처·방향·시차 구현은 Hard Gate로 검증하되, 이종 모델 Red Team이 다른 경제적 해석을 내놓으면 기각(`SLOP_MISMATCH`)하지 않고 **경쟁 가설 추가 및 반증 실험 신호**로 전환<br>• `Proxy Binding 등급`(`DIRECT` / `INDIRECT_PROXY` / `STRETCH`): `STRETCH`는 기각이 아니라 서사를 제거한 순수 통계/탐색 가설로 강등<br>• `Dumb-Baseline 발견 유형 태깅`: $R^2$/상관계수 자동 기각 폐기 $\to$ `DUPLICATE`, `FACTOR_ENHANCEMENT`, `CONDITIONAL_TIMING`, `EXECUTION_ENHANCEMENT`, `MECHANISM_NOVELTY`, `INCONCLUSIVE`로 분류해 증분 효용 $\Delta J$ 검증<br>• `Return Source` 명확성, 실행 가능 반박(`Executable Objection`) 충실도 | 가중 점수로 `Priority Candidates` (상위 8~12개) 배정 |
| **Audit Sample**<br>*(Recall 보존 장치)* | Hard Gate는 통과했으나 Soft Gate에서 보류된 후보 중 **모델 간 평가가 엇갈리거나(Disagreement) 비정형·저서사로 분류된 후보** | **캠페인당 1~2슬롯(`audit_slot=True`)을 강제 통과**시켜 Soft Gate가 놓치는 유효 알파 비율(False Negative)을 실측 교정 |

### Research-Driven Knowledge Acquisition (비동기 외부 지식 획득)

연구 중 설명되지 않는 `Observation`이나 이론 공백이 발생하면, 실행 중인 캠페인 워커는 라이브 웹 검색을 직접 호출하지 않고 SQLite `knowledge_gaps` 테이블에 구조화된 요청서(`missing_question`, `target_domain`, `required_as_of_cutoff`)를 기록한다. 캠페인 종료 후 오프라인 수집 세션이 `Exploitation Search`(현재 가설 반증/보완)와 `Exploration Search`(신규 메커니즘 탐색)를 수행하고 발행일·노출 검증 후 `Pool A/C`에 적재한다.

## 6. 공격 엔진의 공정한 평가 (Benchmark Overfitting 방지)

공격 엔진이 스스로 유리한 패턴만 잘 찾는지 검증하기 위해, **긍정 구조(6종)와 반대 사례(6종)를 균형 있게 포함한 합성 환경 스위트**에서 Recall과 Precision을 교정한다.

- **긍정 구조:** ① 외부 충격 Tail 효과, ② 상승·하락 비대칭 시간축, ③ 상태 의존적 상관관계 반전, ④ 특정 시각·참여자 지연 반응, ⑤ 고상관 팩터의 타이밍/실행 개선(`FACTOR_ENHANCEMENT`), ⑥ 경제적 서사가 불명확한 순수 통계 예측 구조.
- **반대 사례 (함정):** ① 공통 Factor로 인한 가짜 선후행, ② 순수 GARCH 의존 노이즈, ③ 단순 모멘텀만 유효한 시장(Soft Gate의 과잉 기각 점검), ④ Discovery 구간에 나타나지 않는 희귀 스트레스 알파, ⑤ Gross 효과는 있으나 모든 비용 차감 후 음수인 알파, ⑥ 수익률 방향 예측 없이 분산만 예측 가능한 구조.
- **핵심 평가 지표:**
  $$\mathrm{Recall}_{\mathrm{mechanism}} = \frac{\text{발견한 실제 유효 메커니즘 수}}{\text{존재하는 유효 메커니즘 수}}, \qquad \mathrm{Precision}_{\mathrm{discovery}} = \frac{\text{실제로 유효한 발견 수}}{\text{유효하다고 주장한 발견 수}}$$
  *(결정론적 EDA·통계 엔진은 대규모 합성 시드에서 pytest로 교정하고, 전체 LLM 공격 루프는 핵심 시나리오 3~4종에 대해 비용 대비 발견 효율을 측정한다.)*

## 7. End-to-End 실행 워크스루 예시 (초독자 이해용 개념 시나리오)

아래는 실제 시장 성과가 아닌, 공격 엔진(`06`)에서 방어 엔진(`03`)으로 데이터가 흐르는 방식을 보여주는 개념 워크스루다.

1. **Step 1 (지식 조합 — `R04 Analogy & Academic-first`):** `Scoped Context Builder`가 `Pool A`(Lou et al. 오버나이트/인트라데이 이질성 + Gao et al. 장중 모멘텀) + `Pool B`(`B01` Multi-Asset OLS Fair-Value + `B03` Clock-Anchored Time-Cut + 빼기 연산 '상시 투자 삭제') + `Pool C`(Korea 09:00 USD/KRW 갭 & 아시아 교차 시계)를 조합해 초안 생성.
2. **Step 2 (Hard/Soft Triage):** 4-시각 `Market Clock` 통과(`09:00` 갭 관측 $\le$ `09:05` 결정 $<$ `09:06` 체결). Red Team이 경쟁 가설 추가(*"단순 나스닥 야간장 지연 반영인가?"*, *"시초가 호가 공백 착시인가?"*).
3. **Step 3 (Discovery Cross-EDA & 4-Step 현지화):** Discovery 구간에서 `Driver Split`(원시 갭 vs NDX·DXY 통제 OLS 잔차 갭) + `2×2 Conditional Contrast` + `Clock Morph` 실행. `eda_queries`에 `evaluated_cells` 기록 후 결과를 **`Observation Card`**로 저장.
4. **Step 4 (Hypothesis Registration & Defense Engine 진입):** `Observation`을 바탕으로 `HypothesisContract` 등록(`silo: korea`, `research_profiles: [A1, A4]`, `execution_lane: L1`, `activation_regime: CONDITIONAL_STRESS`, `complexity_level: C0`). 이후 `compute_forecast` / `signal_to_position` 분리 구현을 거쳐 Stage 0~3 결정론적 Judge(`03 §3`)로 진입한다.