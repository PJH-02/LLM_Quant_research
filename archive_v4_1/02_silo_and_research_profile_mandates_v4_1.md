# 02. Silo and Pod Mandates — 5개 사일로 · 3-직교축 · 실행 Lane · 30 Pod 카탈로그 (V4.1)

- 버전: V4.1-final-canonical | 기준일: 2026-12-15
- 확정: 5개 사일로 체계(자체 투자 4개 + 상업 연구 1개)는 최초 설계부터 유지한다. 단, 배타적인 30개 Pod 모듈이나 6중 분류 강제를 폐지하고 **3개의 직교 축(`Silo × Multi-label Research Profile × Entry Mode`)**과 **4개 실행 Lane(`L1~L4`)**, 그리고 **데이터 준비도 기반 활성화**로 구현 복잡도를 통제한다.

## 1. 조직 구조: 3-직교축 선언적 매트릭스 & 실행 Lane (`L1~L4`)

중첩 분류로 인한 프롬프트 희석과 배타적 분류의 충돌을 막기 위해, 모든 연구 캠페인과 전략 Spec은 다음 **3개의 직교 축**만 필수 스키마로 가진다.

1. **`Silo` (어디서 거래하는가):** 시장·플랫폼, 데이터 카탈로그, 시장 시계(`Market Clock`), 비용 바닥선(`Cost Floor`), 제도 해부도(`Pool C`)를 소유한다.
2. **`Research Profile` (어떤 구조로 수익을 내는가 — Multi-label 허용):** 전략의 수익 구조에 따라 복수 태그를 허용하며, 이에 맞춰 필수 통계 진단(`03 §3`)이 자동 매핑된다.
   - `A1 Causal/Mechanism`: 참여자 제약·제도·정보 전이 기반 (작동 레짐 `ALWAYS_ON` / `CONDITIONAL_STRESS` / `EVENT_WINDOW` 명시)
   - `A2 StatArb/RV`: 스프레드·공적분·리드래그·상관 붕괴 기반 (반감기·구조 변화·소멸 속도 중심)
   - `A3 Cross-Sectional`: 다종목 횡단면 랭킹·Breadth 기반 (IC-by-Lag·직교성·회전율 중심)
   - `A4 Single-Asset Path`: 단일/소수 자산 장중 경로·비대칭·선별적 Flat 기반 (MFE/MAE·극단일 제거·고원 안정성 중심)
3. **`Entry Mode` (어디서 출발했는가):** `DATA_DRIVEN` (Discovery Cross-EDA 출발), `KNOWLEDGE_DRIVEN` (Pool A/B 학술·아카데믹 확장·유추 출발), `CONSTRAINT_DRIVEN` (Pool C 제도·참여자 제약 출발).

### 실행 및 검증 Lane (`L1~L4`) 정의

*(주의: 모델 복잡도 계층은 `03 §1.2`에서 `C0~C6`로 표기하여 `L1~L4`와 기호 충돌을 원천 차단한다.)*

| Lane ID | 명칭 | 증거 유형 및 적용 대상 | 핵심 검증 프로파일 |
|---|---|---|---|
| **`L1`** | **Predictive & Event** | 조건부 미래 수익률 예측, 방향성, 횡단면 팩터, 공시/청산/거시 이벤트 | 시계열 HAC / 날짜별 횡단면 HAC / Event-Date Cluster Bootstrap, 2×2 상호작용, RPT |
| **`L2`** | **Relative Value** | 페어, Peer, 베이시스, 현선·상대가격 괴리, 상관 붕괴 | 스프레드 정상성(ADF+KPSS) / 공적분, OOS Rolling 또는 이론적 고정 헤지, 반감기 $\tau$, CUSUM Break |
| **`L3`** | **Execution-Critical** | 사전 관측 차익거래(Observable Edge: `F0~F3`), Market Making, AMM | 실행 가능 가격 괴리, 동시 체결·Legging Risk, 체결 조건부 Markout, Queue/Inventory (백테스트 한계 시 소액 라이브 검증) |
| **`L4`** | **Commercial (WQ)** | WorldQuant BRAIN 수식 적격성 및 컨설턴트 보상 | 공식 플랫폼 규칙, 기존 제출 풀 상관 필터, 예상/실제 순보상 및 비용 회계 (자체 투자 독립 증거 아님) |

## 2. 5개 사일로 활성화 등급 및 초기 상태 (`policies/silo_backlog.yaml`)

모든 사일로·연구 영역은 6개 상태 중 하나를 갖는다: `ACTIVE` / `STAGED` / `BLOCKED_DATA` / `BLOCKED_EXECUTION` / `DORMANT_UNLOVED` / `DORMANT`. 데이터가 확보되지 않은 사일로의 빈 어댑터나 가짜 백테스터는 개발하지 않는다.

| ID | 사일로 | 초기 상태 | 런타임 | 초기 최우선 연구 대상 |
|---|---|---|---|---|
| **CR** | **Crypto** | **`ACTIVE`** | Own Quant | Binance 1분봉~일봉 기반 방향성·비대칭·청산 이벤트(`A1/A4`), 메이저-알트 상대가치·펀딩 캐리(`A2/A3`) |
| **WQ** | **WorldQuant BRAIN** | **`ACTIVE`** | WQ Commercial | GenomicWQB 기반 Typed AST/GA + LLM 수식 탐색, 상관 필터, 컨설턴트 순보상 최적화 |
| **KR** | **Korea (주식·선물·ETF)** | **`STAGED`** | Own Quant | 보유 데이터 PIT 실사 완료 즉시 활성화. KOSPI200/KOSDAQ150 선물, USD/KRW, KTB 10년물 교차(`A1/A2/A4`), TNIC(`A3`) |
| **US** | **US Equity** | **`BLOCKED_DATA`** | Own Quant | PIT 재무·상폐·배당·차입 데이터 확보 후 플러그인 편입 (BRAIN으로 대체 금지) |
| **FX** | **FX** | **`BLOCKED_DATA`** | Own Quant | 실제 거래 가능 브로커의 Bid/Ask + Swap 히스토리 확보 후 플러그인 편입 |

## 3. S01 — Crypto Research Desk (`ACTIVE`)

- **Mandate:** 24/7 시장 분절, 레버리지, 펀딩비 정산, 강제 청산, 바이낸스 중심 가격발견, 거래소별 비용 구조를 연구한다. 일반 테이커 수수료(예: 왕복 8~10bp) 구조상 초단기 호가 예측은 구조적으로 불리하므로 **중빈도(수십 분~수일) 방향성·이벤트·상대가치·캐리**를 최우선한다.
- **데이터 및 기존 규칙:** Binance USD-M 2020~2024 1분봉(최대 422종목), Funding(일부 결측), 상폐/`tick_bp` 표. 기존 `constitution.md`의 펀딩 수취 제외는 더 최근 `ledger_v2.md`에서 **포함**으로 갱신되었으므로 후자를 우선한다. 2020 Discovery / 2021~2023 Dev / 2024 Internal Robustness Gate / 2025~ 노출 감사 후 분류 / $t > t_{\text{freeze}}$ Prospective.
- **잠정 비용 가정 (`provisional_assumption`):** 테이커 왕복 8~10bp 이상 + 슬리피지 스트레스(1.5x~2.0x). 0% fee 마켓(USDC/FDUSD) 및 VIP 리베이트(-1bp)는 별도 실행 환경 확보 시 적용.

### Crypto Pod 참고 카탈로그 (선언적 가이드)

| Pod ID | 연구 영역 | Primary Objective | 초기 상태 |
|---|---|---|---|
| `CR-P01` Directional | 큰 추세, 비대칭 반전, 조건부 돌파 | 계좌 Net Sharpe/LCB + MaxDD 캡 (Legacy: Calmar $\ge 2$) | **`ACTIVE`** |
| `CR-P02` StatArb | Peer/잔차, 메이저 롱/밈코인 숏, 리드래그 | Net Sharpe / 증분 잔차수익 | **`ACTIVE`** |
| `CR-P03` Carry & Basis | 펀딩비·선현물·거래소 간 베이시스 | 순 Carry, 자본효율, 담보·청산 여유 | **`ACTIVE`** (데이터 가용 시) |
| `CR-P04` Market Making | Quote, 체결확률, Queue, Markout | 기대 순 MM PnL (0% fee·리베이트·<100ms 전제) | `BLOCKED_EXECUTION` |
| `CR-P05` On-chain/AMM | AMM 가격발견, CEX/DEX 괴리 | 실행 가능 순 Spread (가스·실패 체결 포함) | `BLOCKED_DATA` |
| `CR-P06` Event & Regime | 청산 캐스케이드·상장·시장 구조 변화 | 조건부 기대 순수익 | **`ACTIVE`** |

## 4. S02 — Korea Research Desk (`STAGED` → Sprint 2 활성)

- **Mandate:** KOSPI200, KOSDAQ150, USD/KRW 선물, KTB 10년물 선물 등 **유동성과 슬리피지 흡수력이 높은 국내 핵심 자산**과 개별주식(TNIC/공시)을 연구한다.
- **데이터 및 과거 노출 이력:** 기존 사용자 연구(TNIC 2013~2025 DART 기반, DataGuide, ETF iNAV, 지수선물·Overnight, USD/KRW·KTB). **TNIC 프로젝트의 기존 `2013~17 / 2018~20 / 2021~25` 분할은 이미 노출된 이력이므로 신규 정책의 깨끗한 OOS로 자동 재사용하지 않는다.**
- **실무 시장 해부도 및 잠정 가정 (`provisional_assumption`, Sprint 0~2 공식 규정 재확인 필수):**
  - *비용 바닥선:* 코스닥150 선물 왕복 12틱(스프레드 3~4틱 보수 가정), 달러 선물 총 3.2틱(수수료 왕복 1,200원 + 스프레드 2틱 가정).
  - *제도 변화:* 넥스트레이드(NXT) 도입 전후 구간 분리(기존 무증락 갭상승 등 알파 소멸 사례 반영).
  - *KRX 주가 구간별 호가 단위표 (Factsheet 참조용):* 2,000원 미만(1원) / ~5,000원(5원) / ~20,000원(10원) / ~50,000원(50원) / ~200,000원(100원) / ~500,000원(500원) / 500,000원 이상(1,000원).
  - *아시아 교차 시계 (`FACT_CHECK_REQUIRED`):* 09:00 KRX 개장 및 USD/KRW 갭, 10:00~10:30 대만·중국·홍콩 개장, 11:30~12:30 일본 점심시간(니케이 정지 vs 코스피 하락 괴리), 14:00~14:30 대만 마감(TSMC↔알테오젠→코스닥), 15:20~15:30 동시호가(국내·홍콩 레버리지 ETF 종가 TWAP 리밸런싱), 18:00~06:00 야간선물 미스프라이싱.

### Korea Pod 참고 카탈로그 (선언적 가이드)

| Pod ID | 연구 영역 | Primary Objective | 초기 상태 |
|---|---|---|---|
| `KR-P01` Index & Futures | KOSPI200/KOSDAQ150 선물, OI, Basis, 야간선물 | Net Sharpe/LCB + KOSDAQ MDD $< 8\%$ | **`STAGED`** (1순위) |
| `KR-P02` Cross-Asset Flow | 주식·USD/KRW·KTB 10Y 삼각 관계 및 상관 붕괴 | 조건부 순수익 / 잔차 효과 | **`STAGED`** (1순위) |
| `KR-P03` Equity Multifactor | Value, Quality, Momentum, 아카데믹 확장 | Active IR + 절대 MaxDD·비용 제약 | `STAGED` (PIT 확인 후) |
| `KR-P04` Network & Info | TNIC 동적 Peer, 기업 충격 전이, 공시 | 증분 예측력 / 초과수익 | `STAGED` (PIT 확인 후) |
| `KR-P05` ETF & RV | 실시간 iNAV 차익 (LP 면세·DMA 열위) / 저속 NAV 괴리 | 순 가격 괴리 (예외적 북 포화 1.8~3% 구간만 감시) | `BLOCKED_EXECUTION` / `DORMANT` |
| `KR-P06` Event & Overnight | 오버나이트 퍼즐, 레버리지 ETF 마감 TWAP, 공시 | 조건부 순수익 | **`STAGED`** (1순위) |

## 5. S03 — US Equity & S04 — FX (`BLOCKED_DATA`)

데이터 확보 전까지 코드 어댑터를 작성하지 않으며 `Data Opportunity Queue`에서 PIT 데이터 확보 우선순위를 관리한다.

### US Equity Pod 참고 카탈로그 (`BLOCKED_DATA`)
- `US-P01` Fundamental (PIT 재무·Value/Quality) / `US-P02` Behavioral & Flow (지연·과잉 반응, ETF/기관 수급) / `US-P03` Event (실적·가이던스) / `US-P04` Network & RV (산업·공급망 Peer) / `US-P05` Directional & Regime (ETF·주식 방향성, 선별 Flat) / `US-P06` Short Alpha (부실·회계·차입 가능성 및 Squeeze 리스크).

### FX Pod 참고 카탈로그 (`BLOCKED_DATA`)
- `FX-P01` Macro & Rates (통화정책·금리 빈티지) / `FX-P02` Carry & Value (실제 Swap·Crash Risk) / `FX-P03` Cross-Currency RV (공통 달러 노출 환산 $e_{\text{currency}} = B^\top w_{\text{pair}}$) / `FX-P04` Intraday Flow (세션·Fixing·DST) / `FX-P05` Event & Reaction (거시 발표) / `FX-P06` Regime & Risk Transfer (Risk-on/off, Safe Haven). *(USD/KRW는 KR Desk와 자산 ID 및 노출을 중앙에서 중복 제거한다.)*

## 6. S05 — WorldQuant BRAIN Commercial Desk (`ACTIVE`, 독립 런타임)

- **Mandate:** Research Consultant의 기대 순보상 $E[\Delta \text{Compensation}_c \mid \text{account\_state}, \text{policy\_version}] - C_c$를 총 시뮬레이션·토큰·시간 제약 하에 최대화한다. 시뮬레이션당 비율($\frac{E[\Delta R]-C}{\text{sims}}$)은 운영 진단 지표로만 사용하며 절대 순수익과 탐색 기회를 왜곡하지 않도록 관리한다.
- **초기 탐색 기준선:** 연구 초반 제출 확률에 $\text{Beta}(1, 1)$ prior를 사용하는 Thompson Sampling을 단순 baseline으로 두고, 실제 보상 축적 후 지연된 연속 보상 및 contextual allocation으로 확장한다.
- **구현 파이프라인 (경량 3모듈):** ① `Field & Template Explorer`, ② `Expression Generator` (`GenomicWQB` 연동: Typed Genome/AST, Canonical ID, GA/Directed Mutation, LLM Ideation, 상관/집중도 필터), ③ `Submission & Compensation Ledger` (자동 제출 기본 OFF).
- **참고 Pod 카탈로그 (논리적 기능 분류):** `WQ-P01` Dataset Discovery / `WQ-P02` Formula Evolution (GA) / `WQ-P03` Semantic Ideation (LLM) / `WQ-P04` Decorrelation / `WQ-P05` SuperAlpha / `WQ-P06` Revenue Intelligence.