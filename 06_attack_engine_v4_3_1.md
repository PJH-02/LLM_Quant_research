# 06. Alpha Ideation & Knowledge Engine — 공격 엔진

## 1. 목적과 실행 순서
기존 V4.1의 3-Pool, 6개 발상 경로, 12개 연산자, 4축 Academic Alpha, 6개 EDA 유형, 4-step localization, 4개 기계적 생성 프로토콜을 보존한다. 모두 필수 pipeline으로 실행하지 않고 Task Skill Catalog로 제공. 목표는 경제적 가치가 있는 비자명한 연구뿐 아니라 단순하지만 실제 비용 후 유효한 전략. 연구자별 독립/교차 연구와 연결한다.

Research Mandate → Theory/Data/Constraint-driven 발산(무데이터/제한 discovery) → Hard/Soft triage → 허용 Discovery Cross-EDA/현지화 → 사전등록 → cheap signal/economic viability → 단계 검증/대칭 해부 → 개선/기각/새 hypothesis. 30~50→8~12→3~5는 V4.1 초기 예시이며 고정 숫자 아님. 데이터·시간·토큰·탐색 비용에 따라 조정. 지식 공간에서 새 평가 데이터 직접 조회 없음, 이미 아는 역사/LLM training/peer context 조건부 독립성만 인정. Hard gate는 명백한 불가·오류·권한·PIT 위반; 데이터 부족 BLOCKED/queue. Soft gate는 novelty, 경제 메커니즘, proxy, 기존 알파와 유사성, 실행 가능한 반박 등을 연구 우선순위로 사용. 이야기나 단순성만으로 기각 금지. Random Audit와 Disagreement Audit을 별도로 예산화(초기 각 1 슬롯 가능, 표본/선택확률 기록); 무작위 표본만 적절한 모집단의 추정에 사용. 소수 샘플로 전체 false-negative rate 정확 추정 주장 금지.

아래 §2~4는 V4.1에서 가져온 구체적 연구 방법론·카탈로그로, 사용 가능한 Skill을 보존한 것이다. 기계적인 전체 실행 의무가 아니며 새 캠페인의 승인된 방법론과 03의 검증 계약 우선.

**[V4.3] 실행 루프와 생성 기본값.** 이 카탈로그를 언제 어떤 입력으로 호출하는지는 `09 Research Cycle`이 정한다(P13). 각 Card는 `route`(R01~R06/RANDOM/OPEN_DISCOVERY)와 `operators`(O01~O12, B01~B14, 프로토콜 1~4) 태그를 가진다. 생성 방식의 적용 조건: 실무자는 "데이터부터 보지 않는다"고 했고(퀀트팀선만 Q&A Q6), Finding Alphas는 데이터의 변화에서 알파를 설계한다(Ch.1). Own은 검정 표본이 적고 비용이 크므로 메커니즘 우선을 기본으로 하며, Discovery 관측(09 §3.1)은 Card 작성 재료로만 쓰고 관측 통계를 직접 신호로 승격하지 않는다. WQ는 플랫폼이 평가하고 sim 비용이 낮으므로 탐색 우선을 허용하되 batch yield 통제(§8)를 붙인다. **[V4.3.1]** 관측은 Fixed Monitoring과 Exploratory Observation(09 §3.1b) 두 경로로 들어오며, 각 Task Skill의 실제 프롬프트는 11 §5–7이 정본이다.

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

#### 초기 우선 투입 코퍼스 (30편 구성 예시; 실제 원문 확인 필요)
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
| **`B11`** | **Pessimistic Cost Backtest** [V4.3] | 백테스트 비용을 실제 스프레드보다 크게 가정해 라이브 괴리를 흡수(예: 코스닥 선물 3–4틱 스프레드를 왕복 12틱, 달러 선물 3.2틱; 퀀트선만 크립토 Q1) | 03 §3.1 비관 비용 primary로 구현. 시장별 비관치는 Factsheet에 사전 지정, 일률 배수 금지 |
| **`B12`** | **Recent-Performance Sizing Overlay** [V4.3] | 최근 n개월 승률·레짐별 Sharpe로 비중 조절(예: 승률 40%대 0.7·50%대 1.0·60%대 1.5; 레짐 Sharpe 높음 2배·약 1이면 1배·약 0.5면 미사용; Q&A Q1·Q10) | 03 §6.4 사전등록 C1 가설, $t-1$ 정보, walk-forward, trials 계수. DD Ladder·자본 배분은 외부 |
| **`B13`** | **Year & Stress-Episode Consistency Table** [V4.3] | 연도별 수익·손실·거래 수·회전율이 일정한지, 큰 충격장(예: 2020-03 팬데믹 급락, 2022 러시아–우크라이나 전쟁 개전기)에서 생존하는지 확인(퀀트선만 Q6, MM 노트) | Stage 2 MVS 산출물(판정 gate 아님). Stress Episode 목록은 Factsheet에 사전 등록, 결과를 본 뒤 추가 금지. 원 노트의 "2021 러우전쟁"은 2022 개전으로 정정 |
| **`B14`** | **Session Clock Map (KST)** [V4.3] | 한국장과 연동 시장의 개장·점심·마감 시각에 괴리·반등이 생긴다는 관찰(퀀트선만 Q5, 알파 팁 g): 대만 개장, 중국·홍콩 개장, 일본 점심 11:30–12:30, 대만 마감 등 | 자료 간 시각 불일치(노트 "10시 대만", 녹취 "10시/11시 홍콩", 팁 "중국 10:30·대만 2시 마감") → 거래소 공식 시간표로 Factsheet 확정 후 사용. B03 Time-Cut·O04 Clock Splitting의 시각 후보 |

### 2.4 `Pool C` — 4-시각 Market Clock & Transmission Hypothesis Graph

- **4-시각 Market Clock (`market_clock.py`):** 모든 데이터와 신호는 다음 불변조건을 충족해야 한다.
  $$t_{\text{event}} \le t_{\text{available}} \le t_{\text{decision}} < t_{\text{execution}}$$
- **Transmission Hypothesis Graph (`policies/transmission_graphs/*.yaml`):** 확정 인과 지도가 아니라 검증해야 할 전이 가설 지도다(`expected_direction: unknown` 기본). AI가 인간이 등록한 관계에만 갇히지 않도록 Discovery 탐색 예산의 초기 예시(고정 의무 아님): `Known-edge Exploration(40%) / Graph Extension(25%) / Relationship Contradiction(20%) / Unconstrained Discovery(15%)`.
- **[V4.3]** 사이클 수준 배분은 09 §3.3 슬롯 규칙이 정한다. 위 비율은 R01·R05 슬롯 안에서 Transmission Graph 관계를 탐색할 때의 내부 배분 예시로만 남긴다.

## 3. 6대 발상 경로 · 12개 연산자 상세 · 아카데믹 알파 4축 확장

### 3.1 6개 독립 Ideation 경로 (`Memory Dial` 연동)

| 경로 | 출발점 | 진행 방식 | 초기 활성화 |
|---|---|---|---|
| **`R01` Empirical-first** | Discovery 시장 데이터 | Cross-EDA 관측 $\to$ 이상 현상 $\to$ 경쟁 가설 | **Sprint 1** |
| **`R02` Mechanism-first** | 논문·금융 이론 (`Pool A`) | 경제적 메커니즘 $\to$ 관측 가능 예측 (Discovery 미통과 시에도 이론 근거 강하면 사전등록 허용) | **Sprint 1** (09 슬롯 R02/R03) |
| **`R03` Constraint-first** | 제도·참여자 제약 (`Pool C`) | *"누가 가격 불문 거래해야 하는가?"* $\to$ 비자발적 행동 $\to$ `Return Source` 역도출 | **Sprint 1** |
| **`R04` Analogy & Academic-first** | 타시장 메커니즘 & 스타일 프리미아 | 구조적 유추(`Structure-Mapping`) + **아카데믹 알파 4축 확장** $\to$ EDA 현지화 | **Sprint 1** |
| **`R05` Contradiction-first** | 이론-관측 불일치·상관 붕괴 | 기존 관계 붕괴 조건 탐색 $\to$ 새로운 설명 | **Sprint 1** (09 슬롯, 대상 없으면 R03) |
| **`R06` Failure-first** | 과거 실패·Symmetric Autopsy | 실패 원인 분해 $\to$ 경쟁 설명 및 레짐 가설 파생 | **Sprint 1** (Lesson 기반, 새 데이터·실질적으로 다른 가설 필요, 09 슬롯) |

*[V4.3] 활성 시점과 배분은 09 §3.3 슬롯 규칙이 정한다(V4.2: R02/R05/R06 Sprint 2). RANDOM(미탐색 셀) 슬롯을 추가했다. [E1] 분류체계 밖 현상을 위한 OPEN_DISCOVERY 슬롯을 추가했다(09 §3.3).*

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
- **스타일 스프레드 & 퀀트 윈터 보존:** 스타일 스프레드(펀딩 스프레드, 밸류/모멘텀 분산)가 넓어졌는데 최근 구간 손실로 대중이 이탈 중인 전략도 **[E1 UD-01]** 별도 보존·재활성화 큐로 관리하지 않는다. 스타일 스프레드 확대·크라우딩 완화 자체를 새 관측 데이터로 삼아 새 가설(R04·OPEN_DISCOVERY)로 연구할 수 있다. `DORMANT_UNLOVED`는 역사 기록 태그로만 남는다.

## 4. Cross-EDA (`2×2` 상호작용 대비) & 4-Step EDA 현지화

### 4.1 6대 Cross-EDA 유형 & `2×2 Conditional Contrast` (`cross_eda.py`)

3개의 공통 Python 연산(`extract_state()`, `scan_response()`, `compare_relationship()`)으로 6대 연구 유형(`Conditional Path`, `Conditional Signal`, `Relationship Breakdown`, `Missing Response`, `Sequence Dependency`, `Propagation Network`)을 실행한다.

외부 상태 $Z$가 독립적인 가산 효과($Y = X + Z + \epsilon$)만 내는지, 실제로 $X$의 예측력을 바꾸는 상호작용($h(X, Z)$)이 있는지를 구별하기 위해 **상호작용을 주장하는 경우 `scan_response()`는 `2×2 Conditional Contrast`와 4종 베이스라인 비교를 출력**한다.

$$\Delta_{\text{interaction}} = (\mu_{11} - \mu_{01}) - (\mu_{10} - \mu_{00})$$

- **상호작용 연구의 4종 병렬 비교:** `No Signal` (자연 시장 방향) / `X-only` (원래 신호 단독) / `Z-only` (외부 상태 단독) / `X conditioned on Z` (결합 증분 가치).
- **EDA Search Accounting (`eda_queries` 테이블):** 호출 횟수(`Query Budget`)뿐 아니라 `requested_dimensions`, `evaluated_cells`(내부 격자 크기), `visible_cells`, `selection_rule`을 모두 기록하여 내부 탐색 규모를 투명하게 추적한다.
- **[V4.3.1] Fixed Monitoring + Exploratory Observation:** 위 세 연산을 고정 패널로 주기 실행하는 결정론 루틴(09 §3.1)과, Researcher가 제안하고 Controller가 검증해 실행하는 bounded EDA sub-loop(09 §3.1b). 둘 다 선택 규칙과 evaluated/visible cells를 같은 방식으로 기록한다. 패널에 없는 관계도 탐색할 수 있다.

### 4.2 4-Step EDA-Guided Localization Protocol

1. **Step 1 — Deconstruct:** 원 논문의 미국 파라미터를 박리하고 핵심 메커니즘만 추출.
2. **Step 2 — Institutional Re-mapping:** `Pool C`에서 현지 참여자·제도·이벤트로 치환.
3. **Step 3 — 4-Axis Localization EDA (Discovery 전용):** ① `Driver Split`(Raw vs Standardized vs Multi-Asset OLS Residual 병렬 비교), ② `Clock Morph`(전체 세션 히트맵), ③ `Symmetry & Condition Morph`(상승/하락 충격 및 변동성 국면 분리), ④ `Clock/Decay Morph`(시간봉 vs Volume Clock, IC-by-Lag 반감기).
4. **Step 4 — 작동 레짐 맞춤 진단 & Baseline Lock:** 모든 가설에 반기 부호 일관성을 일률 강제하지 않고 작동 레짐(`ALWAYS_ON`은 기간별 안정성, `CONDITIONAL_STRESS`/`EVENT_WINDOW`는 사전 사건군 반응, 표본 부족 시 `INSUFFICIENT_EVIDENCE`로 기록하고 기각, UD-01)에 맞춰 평가한다. 현지화의 증분 효과를 주장하는 경우에는 **원 논문의 순진한 복제(Naive Baseline)와 현지화 버전(Localized Variant)을 병렬 검증**한다.

## 5. Triage, Data Discovery & Skill
Code-to-Claim consistency: 코드가 명시한 변수/방향/시차를 구현했는지 객관 검사. 다른 해석은 경쟁 가설/반증. Proxy binding DIRECT/INDIRECT_PROXY/STRETCH, STRETCH는 서사 제거 또는 실증 필요. 발견 유형 DUPLICATE/FACTOR_ENHANCEMENT/CONDITIONAL_TIMING/EXECUTION_ENHANCEMENT/MECHANISM_NOVELTY/INCONCLUSIVE. 고상관 자체로 기각 금지. 동일 spec/data/policy/cost 캐시 재사용(의도적 replication은 별도 기록). 경제적 mechanism, information, transformation, time, position, execution, returns를 기반으로 유사성 분석. peer hypothesis matcher와 연동.

**[V4.3] Triage 추가 gate와 Generator Grammar.** (1) 지연 경쟁 edge(뉴스·공시·지표 발표 직후 ms~초 단위 반응, 거래소 간 지연 차익 등)는 개인 인프라 기준 `BLOCKED_EXECUTION`(R-19). 실무자 근거: LLM 관련 우위는 속도로 갈리고, DART API를 0.1초 간격으로 호출해도 늦었다(Q&A 크립토 Q2). (2) [V4.3.1] 비용 타당성은 전략 유형별 soft 진단이다(09 §3.4). 무조건부 변동 대비 비용으로 이벤트·횡단면·carry·차익 후보를 제거하지 않으며, 객관적 비용 하한 위반만 hard gate다. (3) **Generator Grammar 규칙**(Own 자동 변형·WQ 공통, Finding Alphas Ch.15): 입력은 무단위(비율·순위·z-score·자기 과거 대비)로 정규화, 한 표현에 섞는 데이터 범주는 기본 2개 이하, 식 깊이 제한과 breadth 우선(깊은 합성보다 새 입력·함수 공간 확장), 분모가 0 근처로 갈 수 있는 비율은 역수 사용(예: P/E 대신 E/P).

Data Discovery를 단순 미보유 queue가 아니라 독립 연구 유형으로 운영. availability/PIT, semantics, 기존 정보 대비 증분, 비용/권한/저장/유지 가치. 신규 dataset 없이 가능한 proxy 비교, 비용 전후 경제성의 변화 기록. 데이터 확보의 금전 비용과 효용 단위가 다르면 임의 차감하지 않음. 연구 중 이론 gap은 queue 후 별도 수집 session, as-of/출처 검증. Dynamic knowledge retrieval는 04 정책 준수. **[E1 P1-01] DATA_OPPORTUNITY task**(11 §5.12): 기존 가설에 부족한 데이터를 요청하는 DATA_GAP과 달리, 새 데이터가 가능하게 만드는 연구 질문·시장 참여자 행동·증분 정보 자체를 조사한다. 산출물: 데이터의 경제적 의미, 기존 데이터에 없는 정보, 관측 가능 시점·PIT 조건, 수집 난이도·비용, 보유 가능 기간·표본 범위, 거래 가능성과 예상 연구 활용, 검증할 수 있는 새 연구 질문. Director·Researcher의 task로 호출하며 상시 Agent나 데이터 구매 시스템은 만들지 않는다.

## 6. 공정한 공격 엔진 평가
archive `06 §6`의 6가지 positive mechanisms와 6가지 traps, synthetic recall/precision 정의, `03 §3.3`의 null/alternative suite는 regression catalog로 보존. 작은 deterministic tests 우선, 비용 높은 LLM campaign calibration은 대표 과제 몇 개로 시작. 전체 시장에서 true mechanism 수는 알 수 없으므로 실데이터 recall을 정확한 수치로 주장하지 않음. 순차 Meta-Research(M01~M07 원래 카탈로그는 archive `03 §6`): 우선 text-only vs 3-Pool/EDA, single vs cross-model audit, fresh vs memory, single vs repeated sampling, peer exchange. 동등한 예산/과제 block 및 별도 cohort, 모델/skill/selection rule 사전 고정. 7-arm 동시 실행 금지.

**[V4.3.1] 프로세스 수준 평가(P14 정정).** Finding Alphas Ch.15의 batch 원칙(자동 탐색 결과는 batch 단위로 판단하고, noise 입력으로 같은 파이프라인을 돌렸을 때보다 yield가 뚜렷하게 높지 않으면 clean batch도 노이즈일 가능성이 높다)을 full-pipeline synthetic replay(09 §3.5b)로 점검한다. 1~2회 실행은 `PIPELINE_SMOKE_TEST`이며 batch 수준 오발견률 판단에는 충분한 반복과 적절한 DGP가 필요하다([E1 T06]). **[E1 P1-04]** 공격 엔진의 연구 능력은 attack capability fixture(약한 조건부 신호, horizon별 방향 전환, 연구자 간 상충 판별 실험, 조건부 효과, 신규 데이터 증분 정보, 경제적으로 같은 전략의 다른 표현 식별; 11 §13)로 선택적으로 점검하며, 통과는 실제 시장 수익성의 증명이 아니다. same-spec placebo(09 §3.5)는 고정 전략 진단일 뿐이다. 상시 계측은 경로·모델별 Stage 2 생존/비용·중복률·구현 결함률(09 §4.3)이며, 위 순차 Meta-Research 비교는 같은 과제·예산에서 이 지표와 replay로 한다.

## 7. 사례
archive `06 §7`의 Korea USDKRW gap/OLS fair value/clock/비대칭 연구 walkthrough는 실제 성과가 아닌 개념 예시. 새 연구에 사용 가능하지만 검증된 알파가 아님. MiroFish의 참여자 관점 시나리오도 경쟁 가설 생성에만 사용; 합성 LLM 시장의 결과를 경제적 증거로 취급하지 않는다.

## 8. [V4.3.1] WQ Commercial Attack Engine — 기존 GenomicWQB 재사용 + 신규 연구 능력
목적: 계정별 제출 적격 알파를 AI·sim 비용 대비 효율적으로 생산하고 실수령 보상으로 연결한다. 평가는 03 §7(WQ Judge)이며 Own Judge를 적용하지 않는다. V4.3의 §8(독자 GA·random-grammar arm 설계)은 기존 기능 재개발 위험 때문에 대체했다(원문은 `history/v4_3/`).

### 8.0 기존 기능 (사용자 제공 README 기준, 소스 미감사)
typed genome(필드·변환·lookback·결합·중립화·decay·truncation), 연속 적합도(Sharpe·Fitness·Turnover·Returns·IS 통과율), elite seed, crossover, 수치·연산자·필드 변이와 실패 지표별 정향 변이, 신규성 압력·Thompson sampling, 구조·연산자·필드 lint, Playwright 병렬 시뮬레이션, IS 8개 검사 scrape(PASS/FAIL/ERROR/PENDING), 결과 cache, auto-resume, 사용자별 격리, Gemini 기반 후보 생성과 anti-correlation 프롬프트, 자동 Submit(임계 PASS 수 충족 시)과 제출 후 재scrape. README 디렉터리 목록과 V4.1 archive의 모듈 목록이 다르므로(05 §1) 실제 기능은 checkout pin으로 확정한다.

### 8.1 재사용·추가 경계
| 기능 | 처리 |
|---|---|
| GA·genome·AST·lint·sim·cache·복구·elite·novelty·Thompson | **재사용**. 재개발 금지(R-22). checkout에서 구체적 한계가 확인된 부분만 교체 |
| 자동 Submit | **[E1 D-16, UD-04]** 비활성화하거나 연구 OS의 호출 가능 경로에서 제거. 어떤 worker에도 제출 권한 없음. W0에서 차단을 확인하기 전 baseline(W0.5) 실행 금지 |
| IS check scrape | 재사용 + 상태 매핑(§8.2). PENDING ≠ PASS. scrape 실패 후 요약 지표로 대체된 결과(README의 "PASS 6 capping" 증상)는 `CHECK_UNVERIFIED`로 기록하고 SUBMITTABLE 판정에 쓰지 않는다 |
| Gemini 후보 생성 | 재사용(baseline의 일부). 모델·호출·비용을 WQ Model 예산과 ModelManifest에 기록 |
| **신규** knowledge-driven seeding | 11 `WQ_TEMPLATE`: Finding Alphas 아이디어 계열과 공개 문헌 Pool A atom 사본(04 §2)으로 경제 가설·typed template·parameter slot 생성. Generator Grammar 규칙(§5) 적용. 기존 생성에 **추가** seeding 원천으로 투입 |
| **신규** 실패 진단 | 11 `WQ_FAILURE_DIAGNOSIS`: 기존 정향 변이로 처리 가능한 실패는 GA에 넘기고, 새 정보·표현이 필요할 때만 새 template |
| **신규** 원장·계보 | adapter가 lineage·family·시도 수·비용·실수령 보상을 연구 OS 원장(Zone C)과 Treasury에 미러링, peer WQ export/import |
| **신규** SUBMITTABLE 보고·수동 기록 | 계정별 SUBMITTABLE 후보(수식·설정·계정·check snapshot·확인 시점)를 사용자에게 보고. 사용자가 BRAIN에서 직접 제출 후 SUBMITTED를 수동 기록(03 §7). batch approval·submit gateway 없음(R-28) |
| MAP-Elites archive | **보류**. 기존 novelty·Thompson 대비 편익을 §8.5 방식으로 확인한 뒤 |

### 8.2 상태 매핑 (03 §7과 정합, [E1] UD-04 개정)
`GENERATED → SYNTAX_VALID(lint) → SIMULATED → METRIC_CHECKED → SUBMISSION_CHECKED → SUBMITTABLE → REPORTED → NEXT_RESEARCH`. 사용자 수동 제출 후 `SUBMITTED`(수동 기록, `submission_verification: USER_REPORTED`).
- 확보 실패·미확정 상태: `CHECKS_PENDING`, `CHECK_UNVERIFIED`(scrape 실패·README의 "PASS 6 capping" 같은 요약 지표 fallback·통신 오류·ERROR), `UNVERIFIABLE_WITHOUT_SUBMIT`(예: 제출 시점에만 판정되는 검사). 어느 것도 SUBMITTABLE이 아니며 시스템이 확인을 위해 제출하지 않는다.
- SUBMITTABLE은 `account`·`checked_at`에 종속된다. 상관 사유 실패는 `CORR_BLOCKED` 태그와 상관 대상 ID를 남긴다.
- 수치 경계(예: README에 적힌 self-correlation 0.7)는 하드코드하지 않고 계정별 플랫폼 응답과 정책 snapshot을 따른다.

### 8.3 Check 실패 → 다음 생성 (결정론, F09 수정)
| 실패 | 다음 행동 |
|---|---|
| Turnover 초과 | GenomicWQB 정향 변이(decay·smoothing·보유기간) 우선 |
| Sharpe/Fitness 미달 | 같은 family 이웃 1라운드 후에도 미달이면 family 휴면 |
| Correlation 실패 | 다른 niche 이동을 **제안**. 같은 niche에서도 새 측정·행동·데이터를 가진 시도는 막지 않는다 |
| Weight/Sub-universe 실패 | neutralization·universe 설정 변이 |
| 같은 check 연속 N회 실패(기본 5) | family `DORMANT`, 변이 클래스 변경 시 재개 |
| ERROR·CHECK_UNVERIFIED | 기술 문제로 분리, 공식 검사 결과를 다시 확보한 뒤 판단(제출로 확인하지 않음). 적격성 학습 입력에서 제외 |

### 8.4 Elite·선택 목표 (F09)
- 공식 적격성 gate 이후 elite 기준은 최저 self-correlation 하나가 아니다. Fitness·Sharpe·Return·correlation 여유·family 다양성·sim 비용·실제 보상 관찰을 함께 보존한다.
- 기존 GenomicWQB 적합도·선택 함수를 baseline으로 유지하고, 바꾸려면 §8.5 비교를 거친다.
- 예상 보상은 실수령 금액으로 취급하지 않는다.

### 8.5 비교 설계 (F06, D-18)
- **Control**: checkout에 있는 정상 탐색 흐름(기존 Gemini seeding 포함 가능).
- **Treatment 1**: Control + knowledge-driven seeding. **Treatment 2**: Treatment 1 + 실패·peer 학습. 순차로 검증한다.
- **Random grammar**: 진단용 대조군(소량, 선택). 단독 비교 대상이 아니다.
- 사전 고정(또는 차이 명시): 계정·region·universe·delay 설정, 필드 집합, 동등 sim quota와 AI 예산, cache·공유 초기 상태, 중복 정의.
- Confounding: 계정의 제출 풀이 바뀌면 이후 correlation 결과가 바뀐다. 실행 순서·시점·계정 상태를 기록하고, 가능하면 사용자의 수동 제출 전에 비교하거나 시점 block으로 나눈다. 소규모 실험은 서술적이다.
- 지표: 기존 대비 증분 eligible/sim, eligible/$, 신규 family 수, CORR_BLOCKED 비율, 실수령 보상. 실수령 보상이 없으면 ROI로 표기하지 않는다. 모든 arm을 동시에 돌릴 의무는 없다.

### 8.6 batch 판단 규칙·적응 위험·예산
- 개별 알파를 추가 기간 성과로 골라 채택하지 않는다(R-18). SUBMITTABLE 판정은 플랫폼 공식 check 결과로만 하며 제출은 사용자가 직접 한다.
- 같은 플랫폼 평가 구간에 대한 반복 시도도 적응적이므로 family별 시도 수를 기록한다.
- WQ 적응 위험(V06): 공식 check 통과율에만 적응해 실제 보상이 낮을 수 있으므로 reward/$를 함께 추적한다. 공식 검사 우회 금지. WQ 결과를 Own으로 역류시키지 않는다.
- 4대 예산과 예약·throttle(01 §2)을 따르며 플랫폼 sim quota는 별도 hard limit이다. 계정별 적격성·상관은 독립이고 공유 알파가 모든 계정에서 제출 가능하다고 가정하지 않는다(03 §7).

### 8.7 Zone C 운영 조건
- 연구 OS와의 연동은 localhost·파일 기반으로 한다. README의 공개 터널(Cloudflare) 운용은 이 OS의 범위가 아니며, 쓰는 경우 접근 통제를 별도 확인한다(서버에 WQB 자격증명과 API 키가 암호화 저장됨).
- 자격증명·API 키·chromium 프로필은 Zone C 사용자 전용이며 Zone A에서 읽을 수 없다.
