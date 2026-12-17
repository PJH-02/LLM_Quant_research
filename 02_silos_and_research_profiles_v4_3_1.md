# 02. Silo / Research Profile / Execution Lane Mandates

사일로는 연구 대상과 데이터·비용·시계 정책을 구분한다. 연구자에 대한 배타적 배정이 아니다. 공동 연구자는 동일 시장 및 동일 Mandate에서 반복 탐색 가능. 30개 Pod는 참고 카탈로그만 보존. 아래 V4.1 분류와 카탈로그는 유효하되 성과 Gate 및 Sprint 시점은 V4.3.1-E1 03/05/09/11 우선.
## 1. 조직 구조: 3-직교축 선언적 매트릭스 & 실행 Lane (`L1~L4`)

중첩 분류로 인한 프롬프트 희석과 배타적 분류의 충돌을 막기 위해, 모든 연구 캠페인과 전략 Spec은 다음 **3개의 직교 축**만 필수 스키마로 가진다.

1. **`Silo` (어디서 거래하는가):** 시장·플랫폼, 데이터 카탈로그, 시장 시계(`Market Clock`), 비용 바닥선(`Cost Floor`), 제도 해부도(`Pool C`)를 소유한다.
2. **`Research Profile` (어떤 구조로 수익을 내는가 — Multi-label 허용):** 전략의 수익 구조에 따라 복수 태그를 허용하며, 이에 맞춰 최소 검증 세트와 추가 진단 Trigger(`03 §2.1`, `03 §4`)가 매핑된다(V4.3: 기존 `03 §3` 참조 오류 정정).
   - `A1 Causal/Mechanism`: 참여자 제약·제도·정보 전이 기반 (작동 레짐 `ALWAYS_ON` / `CONDITIONAL_STRESS` / `EVENT_WINDOW` 명시)
   - `A2 StatArb/RV`: 스프레드·공적분·리드래그·상관 붕괴 기반 (반감기·구조 변화·소멸 속도 중심)
   - `A3 Cross-Sectional`: 다종목 횡단면 랭킹·Breadth 기반 (IC-by-Lag·직교성·회전율 중심)
   - `A4 Single-Asset Path`: 단일/소수 자산 장중 경로·비대칭·선별적 Flat 기반 (MFE/MAE·극단일 제거·고원 안정성 중심)
3. **`Entry Mode` (어디서 출발했는가):** `DATA_DRIVEN` (Discovery Cross-EDA 출발), `KNOWLEDGE_DRIVEN` (Pool A/B 학술·아카데믹 확장·유추 출발), `CONSTRAINT_DRIVEN` (Pool C 제도·참여자 제약 출발).

### 실행 및 검증 Lane (`L1~L4`) 정의

*(주의: 모델 복잡도 계층은 `03 §1.2`에서 `C0~C6`로 표기하여 `L1~L4`와 기호 충돌을 원천 차단한다.)*

| Lane ID | 명칭 | 증거 유형 및 적용 대상 | 핵심 검증 프로파일 |
|---|---|---|---|
| **`L1`** | **Predictive & Event** | 조건부 미래 수익률 예측, 방향성, 횡단면 팩터, 공시/청산/거시 이벤트 | 시계열 HAC / 날짜별 횡단면 HAC / Event-Date Cluster Bootstrap; [V4.3] 2×2는 상호작용 주장 시만, RPT는 diagnostic(03 §2.1) |
| **`L2`** | **Relative Value** | 페어, Peer, 베이시스, 현선·상대가격 괴리, 상관 붕괴 | 스프레드 정상성(ADF+KPSS) / 공적분, OOS Rolling 또는 이론적 고정 헤지, 반감기 $\tau$, CUSUM Break |
| **`L3`** | **Execution-Critical** | 사전 관측 차익거래(Observable Edge: `F0~F3`), Market Making, AMM | 실행 가능 가격 괴리, 동시 체결·Legging Risk, 체결 조건부 Markout, Queue/Inventory (백테스트 한계 시 소액 라이브 검증) |
| **`L4`** | **Commercial (WQ)** | WorldQuant BRAIN 수식 적격성 및 컨설턴트 보상 | 공식 플랫폼 규칙, 기존 제출 풀 상관 필터, 예상/실제 순보상 및 비용 회계 (자체 투자 독립 증거 아님) |

## 2. 5개 사일로 활성화 등급 및 초기 상태 (`policies/silo_backlog.yaml`)

모든 사일로·연구 영역은 6개 상태 중 하나를 갖는다: `ACTIVE` / `STAGED` / `BLOCKED_DATA` / `BLOCKED_EXECUTION` / `DORMANT_UNLOVED` / `DORMANT`. 데이터가 확보되지 않은 사일로의 빈 어댑터나 가짜 백테스터는 개발하지 않는다. *[E1 UD-01] `DORMANT_UNLOVED`·`DORMANT`는 사일로·연구 영역의 상태 표기이며 개별 전략의 보존·자동 재활성화 큐를 뜻하지 않는다.*

| ID | 사일로 | 초기 상태 | 런타임 | 초기 최우선 연구 대상 |
|---|---|---|---|---|
| **CR** | **Crypto** | **`ACTIVE`** | Own Quant | Binance 1분봉~일봉 기반 방향성·비대칭·청산 이벤트(`A1/A4`), 메이저-알트 상대가치·펀딩 캐리(`A2/A3`) |
| **WQ** | **WorldQuant BRAIN** | **`ACTIVE`** | WQ Commercial | GenomicWQB 기반 Typed AST/GA + LLM 수식 탐색, 상관 필터, 컨설턴트 순보상 최적화 |
| **KR** | **Korea (주식·선물·ETF)** | **`STAGED`** | Own Quant | 보유 데이터 PIT 실사 완료 즉시 활성화([V4.3] 실사는 Sprint 0 병행, D-02). KOSPI200/KOSDAQ150 선물, USD/KRW, KTB 10년물 교차(`A1/A2/A4`), TNIC(`A3`) |
| **US** | **US Equity** | **`BLOCKED_DATA`** | Own Quant | PIT 재무·상폐·배당·차입 데이터 확보 후 플러그인 편입 (BRAIN으로 대체 금지) |
| **FX** | **FX** | **`BLOCKED_DATA`** | Own Quant | 실제 거래 가능 브로커의 Bid/Ask + Swap 히스토리 확보 후 플러그인 편입 |
## 3. 각 사일로의 초기 연구 우선순위 및 데이터 현실
| Silo | 상태 | 초기 목표 |
|---|---|---|
| Crypto | ACTIVE | 중빈도 방향성·조건부 반전·추세·상대가치·캐리; 수수료/슬리피지·funding/상폐·PIT. 기존 1m 2020~24 Legacy 데이터 및 사용자 진술 2020~26 추가 데이터 실제 범위 감사. |
| WQ | ACTIVE | GenomicWQB typed AST/GA/LLM, 필드 탐색, 제출 적격성·상관 확인과 보고(실제 제출은 사용자 수동, UD-04), 보상 기록. |
| Korea | STAGED | KOSPI200/KOSDAQ150 futures, USDKRW/KTB, ETF·TNIC 주식. 데이터 정합성과 접근권한 확인 후 첫 엔진. |
| US Equity | BLOCKED_DATA | PIT fundamentals/상폐/배당/borrow 등 확보 후. BRAIN 결과를 자체 거래용 데이터로 대체하지 않음. |
| FX | BLOCKED_DATA | 거래 가능한 bid/ask, swap, 계약/시간대 확인 후. |

Crypto 초기 비용 가정은 왕복 taker 8~10bp 이상 및 슬리피지/funding/상폐 등을 별도 반영, 계정 및 시장별 확인. 0% fee, 리베이트, maker 체결 가능성, AMM/거래소 간 latency를 실제 사용 가능하다고 가정하지 않는다. L3 고빈도/MM은 실행 인프라·데이터 부족 시 BLOCKED_EXECUTION/DATA. 사용자 기존 CEX/DEX·AMM 연구를 참고하되, 신규 프로젝트에서 HFT 우선 개발하지 않는다.

**[V4.3.1 수정] Crypto 수익 경로 기본값.** 무조건부 Cost-to-Move(09 §3.1 P8)는 soft 진단이며, 조건부 이벤트·횡단면·carry·차익 후보는 09 §3.4의 유형별 비용 타당성 진단으로 본다. 실무자 증언상 BTC 단기 가격 예측폭이 taker 왕복 수수료를 넘기 어렵다(퀀트선만 Q11, 크립토 Q1). 따라서 Own Crypto 초기 캠페인의 기본 초점은 ≥1h 방향성·횡단면(A3)·funding carry(A2, MultiLegPolicy)이며, 1분봉은 신호 관측·청산 시점 정밀화에 쓰고, sub-hour taker 방향성은 조건부 비용 진단에 근거가 있을 때 우선순위를 받는다(금지 아님). 비관 비용 Stage 3 primary 판정은 그대로다. 메이커 리베이트·MM은 BLOCKED_EXECUTION 유지. Korea는 외부 실행 시스템의 KRX 선물·USDKRW 실행 지원이 확인되어야 수익 경로가 된다(08 §5).

## 4. Pod 및 시장 해부도 (참고 자료)
`archive_v4_1/02_silo_and_research_profile_mandates_v4_1.md` §3~6의 Crypto 6개, Korea 8개, US/FX 및 WQ Pod 카탈로그를 연구 질문 목록으로 사용한다. 해당 문서의 실운용 위험/스케줄·고정 통과 규칙은 신규 실행 의무가 아니다. 각 시장 factsheet의 비용·시계·제도는 as-of/출처와 함께 현황 검증한다. Korea TNIC 2013~25 및 과거 분할 이력, ETF iNAV, 선물 cross-asset 연구 등은 동일 역사적 구간의 노출을 상속한다.

## 5. Lane / representation 적용 원칙
A1~A4는 multi-label profile, L1~L4는 주 검증 Lane. L1 Predictive/Event, L2 RV, L3 Execution-critical, L4 Commercial. A1/A2/A3/A4가 중첩되면 가설의 primary estimand와 필요한 보조 진단만 채택. Lane이 다르면 공통 Sharpe/p-value를 강제하지 않는다. 단순 예측은 TargetPositionPolicy, quote/이벤트는 OrderEventPolicy, carry/arb는 MultiLegPolicy, WQ는 BrainExpression. 비용·실행 정책과 예측/edge를 분리한다(03).
