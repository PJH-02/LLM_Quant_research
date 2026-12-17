# 00. AI-native Multi-Silo Quant Research OS — 프로젝트 배경 및 V4.1 최종 정본 개요

- 문서 버전: V4.1-final-canonical | 기준일: 2026-12-15
- 목적: 1인 퀀트 연구자의 제한된 데이터·컴퓨트·예산 환경에서 AI가 독립적으로 시장을 관측하고, 학술·실무 지식을 조합·확장·현지화하여 비자명한 알파를 발굴·검증·운용하는 연구 OS의 **최종 확정 개발 명세(7개 정본 패키지)**.
- 상태: 5차례의 교차 독립 감사(인프라 단순화, 공격 엔진 고도화, 실무자 리소스 컴파일, Anti-Slop 과잉 차단 교정, 아카데믹 알파·실무 Pod·2-Track 레짐 통합)를 마친 **구현 착수 정본**. 아직 기존 저장소 코드를 변경하거나 신규 실험을 실행하지 않았다.
- 읽는 순서: `00` → `01` → `02` → `03` → `04` → `05` → `06`
  - `00_PROJECT_CONTEXT_AND_REVIEW_BRIEF.md`: 프로젝트 배경, V1→V4.1 진화, 참고자료, 기존 자산 인벤토리
  - `01_GLOBAL_RESEARCH_CONSTITUTION.md`: 전사 연구 헌장, 4종 예산, Hard/Soft Gate 분리, Campaign Envelope 자율 권한, 정책 수명주기
  - `02_SILO_AND_POD_MANDATES.md`: 5개 사일로, 3-직교축 전문화, 30개 Pod 참고 카탈로그, 실행 Lane(`L1~L4`), 실무 시장 해부도
  - `03_ALPHA_RESEARCH_FRAMEWORK.md`: **방어 엔진** — `Forecast/Position` 분리, `C0~C6` 복잡도, Stage 0~6 결정론적 Judge 계약, Symmetric Autopsy, 2-Track 레짐, 포트폴리오
  - `04_KNOWLEDGE_AND_EVALUATION_GOVERNANCE.md`: 정보 격리(3 물리 구역 × 6 논리 계층), Role 권한 매트릭스, SQL SSOT + 파생 Wiki, Frozen Contract, 8대 사고 대응
  - `05_SYSTEM_ARCHITECTURE_AND_MIGRATION.md`: Twin-Runtime 아키텍처, `crypto_research` & `GenomicWQB` 상세 매핑, 8대 Core Contract, 2-Tier Sandbox, Sprint 0~3 로드맵
  - `06_ALPHA_IDEATION_AND_KNOWLEDGE_ENGINE.md`: **공격 엔진** — 3-Pool 지식 공간, 아카데믹 알파 4축 확장, `2×2` Cross-EDA, 4-Step 현지화, Hard/Soft Triage + Audit Sample, End-to-End 워크스루

## 1. 사용자 문제의식 및 장기 목표

사용자는 지금까지 자신의 경제적 직관, 시장 관찰, 논문 리서치를 토대로 직접 전략 가설을 만들고 AI에게 코딩·검증을 맡겼다. 목표는 이 방식에서 벗어나 **AI가 스스로 시장을 조사·관측하고 가설을 생성하며, 데이터 스누핑·생존편향·미래참조·적응적 과적합·AI Slop을 통제하면서 검증하고, 전체 거래 기회의 대칭적 해부를 통해 개선·폐기·새 가설 파생까지 자율 수행하는 퀀트펌 형태의 연구 루프**를 구축하는 것이다.

경험상 AI에게 ideation을 전적으로 맡기면 기존 모멘텀, 평균회귀, 단순 팩터의 재조합이나 이미 소멸한 알파, 혹은 화려한 서사 뒤에 조잡한 수식을 숨긴 AI Slop이 반복되었다. 반대로 AI Slop을 막겠다고 사전 차단 규칙(Hard Gate)을 지나치게 걸면 LLM이 설득력 있게 설명할 수 있는 익숙한 전략만 살아남는 역설이 발생한다. 따라서 본 V4.1 정본은 다음 두 축의 균형을 확립한다.

1. **대담한 발산과 정교한 신호 공학 (`06`, 공격 엔진):** 데이터에 직접 닿지 않는 지식 공간(3-Pool: 학술 메커니즘 × 실무 크래프트 팁 × 시장 해부도)에서 자유로운 조합·충돌·빼기·아카데믹 알파 4축 확장·EDA 현지화를 수행하되, `Hard Gate`(객관적 실행 불가·미래참조·논리 모순)와 `Soft Gate`(우선순위 배정 + Disagreement Audit Sample)를 분리해 연구 다양성과 희소한 유효 알파의 Recall을 보존한다.
2. **보수적인 증거 해석과 결정론적 방어 (`01`, `03`, `04`, `05`, 방어 엔진):** `Forecast`와 `Position`의 2-함수 분리, Stage 1(Signal)과 Stage 3(Executable Policy) 분리, 결정론적 통계 Judge 계약, 2-Tier Execution Sandbox, Exposure Inheritance, 그리고 **Day-1 Prospective Data Vault 및 조건부 Frozen Shadow**로 통계적 무결성을 강제한다.

장기 목표는 개인이 보유한 데이터·인프라로 실제 운용 가능한 독립 알파들을 꾸준히 발견하고, 전략별 위험과 공통 위험 요인을 관리하며, 필요할 경우 PM 및 CIO 계층까지 확장하는 것이다. 연구 성과는 통과한 백테스트 수가 아니라 새로운 미래 데이터(Prospective)에서도 생존하는 수익 메커니즘으로 판단한다. 인프라와 지식베이스가 특정 자산군이나 외부 시뮬레이션 플랫폼에 종속되지 않아야 한다.

## 2. 설계가 변화한 과정 (V1 → V4.1)

| 버전 | 변경 사항 | 변경 이유 |
|---|---|---|
| V1 | BRAIN을 최초 미국 주식 연구 환경으로, 이후 다른 시장으로 확장 | 개인의 데이터·컴퓨트 제약을 줄이고 AI 연구 자동화에 집중 |
| V2 | WorldQuant 보상 최적화와 자체 퀀트 연구를 별개 엔진으로 분리 | 사용자는 현 Research Consultant이며 실제 제출 보상도 필요. 보상 산식과 실거래 수익은 다른 목표 |
| V3 | Crypto / Korea(주식·선물) / US Equity / FX / WorldQuant BRAIN 전용 5개 사일로를 처음부터 확정 | BRAIN의 표현·평가·포트폴리오 제약을 자체 미국 주식 전략 공간에 전이하면 안 됨. 기존 `crypto_research`를 토대로 확장 |
| V4.0 | Twin-Runtime + Shared Utils, 데이터 준비도 기반 단계적 사일로 활성화, Campaign Envelope 자율 권한, SQL SSOT + 파생 Wiki, 2-Tier Sandbox, Prospective Vault/Shadow 전진 배치, 공격 엔진(`06`) 신설 | V3 엔터프라이즈 과설계 제거, 인간 승인 병목 해소, 미래 시간 자원 확보, 중빈도 아이데이션 체계화 |
| **V4.1 (최종 정본)** | ① **Hard/Soft Gate 분리** (`Code-to-Claim`, `Return Source`, Dumb-Baseline 발견유형 태깅, Audit Sample)<br>② **3-직교축 분류** (`Silo × Multi-label Research Profile × Entry Mode`), 복잡도 `C0~C6`와 실행 Lane `L1~L4` 기호 분리<br>③ **Cross-EDA `2×2 Contrast`** 및 `eda_queries` 탐색 셀 기록<br>④ **Symmetric Strategy Autopsy** (손실일+수익일+미거래 기회 대칭 분석)<br>⑤ **Stage 0~6 결정론적 Judge 계약** 및 **Forecast/Position 2-함수 분리**<br>⑥ **Academic Alpha 4-Axis Extension**, **`DORMANT_UNLOVED`(퀀트 윈터)**, **`SIGNAL_POOL_CANDIDATE`(Pre-trade Netting)**, **`DIVERSIFIER_SLEEVE`(Line-item Risk 방어)**, **`2-Track Regime Architecture`** 통합 | V4.0 과잉 Hard Gate로 인한 유효 알파 조기 사살 방지, 통계 Judge 구현 모호성 해소, 실제 퀀트펌 Pod 운용·신호 공학·아카데믹 알파 부활 메커니즘 반영 |

## 3. 확정 요구사항과 기존 자산 보존 범위

### 3.1 사용자 확정 요구사항

- AI가 독립적으로 `관측 → 발산/조합 → Triage/감사 → 검증 → 대칭 해부 → 개선/폐기/파생`의 연구 루프를 자율 수행할 수 있어야 한다.
- 이미 알려진 무가치한 알파를 반복 생성하는 문제를 해결하고 장기 강건한 알파(독점·구조적 알파 및 정제된 아카데믹 알파)를 연구한다.
- 5개 사일로: **Crypto, Korea(주식·선물·ETF 포함), US Equity, FX, WorldQuant BRAIN 전용**.
- BRAIN 사일로는 Research Consultant 보상 최적화를 수행하며, 자체 투자 연구(4개 사일로)와 목적·평가 정책·런타임·DB·메모리를 분리한다. (본 V4.1에서는 WQ 이용약관·계약·GenomicWQB 라이선스 활용 가능성을 전제로 하되 기술적·통계적 격리는 엄격히 유지한다.)
- 기존 `crypto_research` 하네스 및 `GenomicWQB`를 참고/활용하되, 기존 하네스의 동결·검증·연구 규율을 훼손하지 않는다.
- Cross-sectional, 선형성, 롱숏 대칭성, 상시 투자 같은 제약을 연구 전체에 강제하지 않는다. 비선형성·비대칭성·조건부 거래·선별적 현금 보유(Flat)를 허용한다.
- **핵심 개발 원칙:** 시스템의 구현 복잡도는 최소화하되, AI가 탐색할 수 있는 시장·가설·연구 방법의 다양성은 최소화하지 않는다.

### 3.2 기존 `crypto_research` 레포에서 확인된 사용자 결정 (보존 범위)

- `AGENTS.md`에는 **2026-12-11 하네스 동결 결정**이 있다. 실제 run을 막는 버그 및 검정의 통계적 정당성 문제 외에는 새로운 게이트·검사·문서 체계를 임의로 추가하지 않는다. 이 동결은 기존 Crypto 레포에 적용되는 규칙이며, 신규 상위 프로젝트는 기존 레포 `main`을 수정하지 않고 어댑터로 연동한다.
- `docs/constitution.md`에는 실거래 가능성, 경제적 메커니즘, Primitive Alpha, 비용 차감 성과, 개인 트레이더의 현실적 제약이 명시되어 있다. 원형 Gate는 **비용 차감 $\text{Calmar} \ge 2$ 또는 $\text{Sharpe} \ge 1$**, 최종 희망 **$\text{Calmar} \ge 5$**, **Crypto MDD 약 30% 이내**, **KOSDAQ MDD < 8%**다.
- `docs/ledger_v2.md`는 Stage 0~4의 세부 판정 및 이후 사용자 결정(펀딩비 수취 포함 갱신 등)을 반영한다. 위 수치들은 기존 전략 연구의 규칙/장기 희망 목표로서 보존하되, 신규 OS의 직접 최적화 목적함수로는 다층 평가 체계(`01 §4`, `03 §3`)를 적용한다.

## 4. 핵심 이론: 지식 공간의 한계비용과 데이터 증거의 희소성

Bellman의 출발점: 전통적인 퀀트 리서치 틀에서 연구자 비용만 낮추는 것과 연구자 비용이 거의 0인 환경에서 연구 프레임워크 자체를 재설계하는 것은 다르다. 전통적인 횡단면 MFT 연구가 편의상 선형/대칭/상대수익에 의존하는 경우가 있지만, 이 제약들은 필수적이지 않다.

그러나 **지식 공간(Idea Space)의 탐색 효율**과 **데이터 공간(Evidence Space)의 희소성**을 구분해야 한다.
- **지식 공간:** 외부 논문, 실무자 팁, 시장 제도 해부도를 조합·변형하여 가설 초안을 생성하고 무데이터 Triage를 수행하는 과정은 새로운 평가 데이터에 대한 직접 조회가 없다($I(H; D_{\text{eval}} \mid K) = 0$). 단, 선행 지식 $K$ 자체에 과거 시장 결과나 LLM 사전학습 지식이 포함되어 있으므로 이를 완벽한 무오염 독립성으로 과장하지 않고 조건부 탐색으로 다룬다.
- **데이터 공간:** 같은 과거 데이터에서 후보 1,000개를 검정하면, 모두 귀무가설이 참이고 개별 유의수준이 5%일 때 독립 가정 하 기대 거짓 양성 수는 50이다. 실제 전략은 의존적이며 후보가 적응적으로 선택되므로 더 심각하다. 따라서 AI의 생산성은 무제한 백테스트가 아니라 (i) 지식 공간의 구조적 발산과 아카데믹 확장, (ii) 경쟁 가설과 반증 실험, (iii) 전체 거래 기회의 대칭적 해부, (iv) 데이터 기회 발견에 투입한다.

## 5. V4.1 최종 전체 구조

```mermaid
flowchart TD
  CIO[Human CIO / Research Director<br/>Campaign 승인 · Stage 3→4 / Shadow / Canary / Live 승격 · 정책 승인]
  CP[Shared Stateless Utilities & Control Plane<br/>Model Gateway · 4종 Budget · Hashing · Audit Logging]

  subgraph OWN["Own Quant Runtime — 4 Investment Silos (Crypto ACTIVE · Korea STAGED · US/FX BACKLOG)"]
    ATK[Attack Engine 06<br/>3-Pool Knowledge Atoms · Academic 4-Axis Extension · Cross-EDA 2x2 · Hard/Soft Triage + Audit Sample]
    DEF[Defense Engine 03<br/>Forecast/Position 2-함수 분리 · 결정론적 Stage 0~3 Judge · 2-Tier Sandbox · Symmetric Autopsy]
    SSOT[(Zone A SQLite SSOT + Derived Lightweight LLM Wiki + Memory Dial)]
    ATK --> DEF --> SSOT
  end

  subgraph EVAL["Zone B: Independent Evaluation Vault (OS 권한 물리 격리)"]
    GATE[Stage 4 Internal Robustness Gate / Tier B Trusted Runner]
    VAULT[Day-1 Prospective Data Vault]
    SHAD[Condition-Triggered Frozen Strategy Shadow + Implementation Shortfall 분해기]
  end

  subgraph WQ["Zone C: WQ Commercial Runtime (1 Commercial Silo — 독립 DB · Wiki · State Machine)"]
    WQL[GenomicWQB 연동 · Field Explorer · LLM/GA · Submission & Compensation Ledger]
  end

  PORT[Portfolio & Risk Engine — 후기 활성화<br/>Pre-Trade Signal Netting · Diversifier Sleeve · Center Book 베타 헤지 · Pod DD Ladder & Track 2 Sizing]

  CIO --> CP
  CP --> OWN
  CP --> WQ
  DEF -->|Stage 3 통과 & CIO 승인| EVAL
  EVAL --> PORT --> CIO
```

## 6. 참고자료: 원천 및 활용 목적

### 6.1 Bellman (허예찬) — 프로젝트 직접적 출발점

1. [Managing Real-Life Portfolio based on Multi-Agent LLMs](https://www.linkedin.com/pulse/en-managing-real-life-portfolio-based-multi-agent-llms-yeachan-heo-morgc/) — 초기 성공과 연구 조직 구성.
2. [AI-driven automated alpha search: powerful but also fragile](https://www.linkedin.com/pulse/ai-driven-automated-alpha-search-powerful-also-fragile-yeachan-heo-ih3dc/) — 2026-12-03 회고.
3. [1년반동안 잘벌던 북 접고 다시 시작하는거 준비하는 과정에서 하는 생각 (LinkedIn / Medium)](https://bellman-h.medium.com/1%EB%85%84%EB%B0%98%EB%8F%99%EC%95%88-%EC%9E%98%EB%B2%8C%EB%8D%98-%EB%B6%81-%EC%A0%91%EA%B3%A0-%EB%8B%A4%EC%8B%9C-%EC%8B%9C%EC%9E%91%ED%95%98%EB%8A%94-%EA%B1%B0-%EC%A4%80%EB%B9%84%ED%95%98%EB%8A%94-%EA%B3%BC%EC%A0%95%EC%97%90%EC%84%9C-%ED%95%98%EB%8A%94-%EC%83%9D%EA%B0%81-1f2a8c0d12ac)

- **초기 구조 및 성과 (저자의 자기보고, 감사된 실적 아님):** 2025년 5월 30일 실운용 시작. `Backtest Agent → Research Agent → Team Lead → Insight Agent → Memory/HR Agent`로 병목을 제거. 초기 보고 당시 실거래 Sharpe 약 3.5(최근 구간 4 이상), Binance Futures 월간 명목 거래대금 `$50M` 이상(별도 글에 누적 거래대금 약 `$1B` 언급, 거래대금은 수익이나 AUM이 아님), 월 15~30만 거래, 약 3개월간 LLM·클라우드·하드웨어 `$30K~40K` 투입, 1,000개 이상의 저상관 알파를 목표로 했다. 이후 회고에서는 2026년 6월 말까지 좋은 수익을 기록했으나 비용·Fat Tail·레짐 변화로 악화, 11월 중순 북을 중단하면서 2026년 수익의 약 2/3를 반납했다고 밝혔다.
- **실패 분석:** 원본 Holdout이 격리되어도 성과·통과 여부가 메모리를 통해 다음 연구로 전달되면 적응적 과적합 발생. 포트폴리오 최적화도 추가적인 데이터 스누핑. 서로 다른 수백 알파의 넷팅 이후 실제 수익 구조는 소수 패턴에 집중. 알파가 왜 돈을 버는지에 대한 검토와 리스크 관리가 약화.

### 6.2 WorldQuant의 연구 방법론 (*Finding Alphas*)

- Igor Tulchinsky et al. (eds.), *Finding Alphas: A Quantitative Approach to Building Trading Strategies*, 2nd ed., Wiley, 2020 (ISBN 9781119571216, 321 PDF pages).
  - Ch.1~2: 알파의 정의, 단순성, 여러 유니버스, 파라미터 강건성.
  - Ch.4~6: Alpha Design, 사례연구, Data-first 연구. Ch.7~8: Turnover 및 Correlation.
  - Ch.9~10: Backtest, Overfitting, Biases. Ch.11: **Triple-Axis Plan** (Ideas & Datasets / Performance Parameters / Regions & Universes; Figure 11.1, 인쇄 페이지 85).
  - Ch.12~14: Robustness, Risk Factors, Drawdowns. Ch.15: Automated Search의 계산비용·과적합 통제. Ch.17~30: 가격·거래량, 재무, 뉴스, 옵션, 이벤트, ETF, 선물 등.
- [WorldQuant BRAIN 공식 플랫폼](https://platform.worldquantbrain.com/) — 책의 WebSim 설명과 현재 BRAIN은 동일한 권한·규칙이라고 가정하지 않고 계정 정책을 기준으로 삼는다.

### 6.3 AQR *Academic Alpha* (스타일 프리미아 및 신호 확장)

- [AQR Insights — Academic Alpha](https://www.aqr.com/Insights/Research/White-Papers/Academic-Alpha) 및 Ilmanen & Maloney (2025).
- **핵심 통찰:** ① 잘 알려진 학술 팩터(Value, Momentum, Carry, Defensive)라도 행동 편향·위험 이전·비이윤 목적의 '반대편(other side)'이 상존하는 한 수익이 지속된다. ② '퀀트 윈터(2018~2020)' 같은 손실기는 과밀화 해소 및 스타일 스프레드 확대로 이어져 이후 강한 회복을 만든다. ③ 원 논문을 그대로 쓰지 않고 **4축(측정 정교화·모달리티 전환·네트워크 크로스 모멘텀·멀티에셋 스필오버)**으로 확장해야 한다. ④ 진정한 분산투자 수단은 '라인 아이템 리스크(Line-item Risk)' 때문에 단독 평가에서 조기 폐기되기 쉬우므로 포트폴리오 관점에서 보존해야 한다.

### 6.4 GitHub 기반 구현 자산

- **[PJH-02/crypto_research](https://github.com/PJH-02/crypto_research)** — 사용자 소유 비공개 저장소. `main` commit `f41d3e90d41bc3a2b6c4461df337a3cff71ebe67` 기준. Spec lock, run registry, Stage judge, Codex 교차 검토, OOS guard, HAC/Bootstrap/Holm/DSR, data lineage, bar backtest 제공. 우선 참조 문서: `AGENTS.md`, `docs/constitution.md`, `docs/ledger_v2.md`, `docs/status.md`, `docs/data_rules.md`, `docs/lanes.md`, `docs/improvement_protocol.md`.
- **[Arcosium/GenomicWQB](https://github.com/Arcosium/GenomicWQB)** — GA, typed genome, AST, mutation, bandit, LLM ideation, submission 및 reward 최적화. 확인된 주요 코드: `server/strategy_spec.py`, `server/reward.py`, `server/research_v2.py`, `server/auto_ideation.py`, `server/retrospect.py`.

### 6.5 핵심 학술 문헌 및 실무 자료

- **통계·방법론:** Dwork et al. (2015, *The Reusable Holdout*), Bailey & López de Prado (*Deflated Sharpe Ratio*), Harvey, Liu & Zhu (2016), Skalse et al. (2022, *Reward Gaming*), Mouret & Clune (2015, *MAP-Elites*), AlphaAgent (2025), Microsoft RD-Agent, Karpathy (*LLM Wiki*), Gentner (*Structure-Mapping Theory of Analogy*).
- **중빈도(MFT) 및 시장 구조 문헌 (`06` `Pool A` 상세):** Lou·Polk·Skouras (2019), Gao·Han·Li·Zhou (2018), Heston·Korajczyk·Sadka (2010), Bogousslavsky (2021), Avellaneda·Lee (2010), Nagel (2012), Cont·Kukanov·Stoikov (2014), Easley·López de Prado·O'Hara (2012), Cheng·Madhavan (2009), Baltussen et al. (2021), Haddad·Moreira·Muir (2021), Makarov·Schoar (2020), Huth·Abergel (2014), Moreira·Muir (2017), Corsi (2009), Koijen et al. (2018), Hoberg·Phillips (TNIC), Menkhoff et al. (FX).
- **실무자 인터뷰 및 알파 팁 (`06` `Pool B/C` 상세):** 임진철 선배님 세션(2026-11-23 필기·녹취 정리본 병합 1개 Source Family + 한화투자증권 MM 정리본), `다양한 알파 팁.md`.
- **퀀트펌 조직 참고 원칙:** WorldQuant(분산 연구·신호 결합), Point72/Cubist(독립 팀·중앙 기술), Citadel/GQS(중앙 위험관리·Center Book), Man Group(전략별 전문화·공통 플랫폼).

## 7. 보유 자산 및 인프라 제약 (Sprint 0 실사 대상)

- **Crypto (`crypto_research/docs/status.md` 기준):** Binance USD-M 2020~2024 1분봉 최대 422종목(이론적 최대 약 $8.88 \times 10^8$행), 동일 기간 Funding(일부 결측), IS 기반 상폐·`tick_bp` 표, 현물 일봉은 별도 worktree 미커밋 상태로 기록. OOS `2025~`은 해당 하네스에 미수집이며, 장부(`ledger_v2.md`)상 과거 다른 연구 가족에서 일부 기간을 이미 관찰한 기록이 있다. Sprint 0에서 실제 파일 무결성과 2024~2025+ 노출 이력을 정밀 감사한다.
- **Korea:** 기존 TNIC(2013~2025 DART 사업보고서 기반, 과거 `2013~17 / 2018~20 / 2021~25` 분할 이력 존재), DataGuide 재무/가격 자료, ETF iNAV/바스켓, KOSPI200/KOSDAQ150 선물, USD/KRW, KTB 10년물 연구. 파일별 PIT·상폐·롤오버 정합성은 Sprint 0 인벤토리 검사 대상이다.
- **US Equity / FX:** PIT 및 거래 가능 데이터 보유 여부 미확인. BRAIN으로 대체하지 않으며 `policies/silo_backlog.yaml`에서 `BLOCKED_DATA`로 관리한다.
- **하드웨어 제약:** 과거 환경 기준 Oracle Tokyo ARM VM (`4 OCPU / 24GB RAM`), 로컬 Windows/WSL2 (`16GB RAM`). 대규모 상시 서버군·GPU·K8s·전용 Vector DB를 전제로 하지 않으며, Parquet + Polars Lazy / DuckDB 스트리밍 + Worker/Thread 동시 제한을 기본으로 한다.