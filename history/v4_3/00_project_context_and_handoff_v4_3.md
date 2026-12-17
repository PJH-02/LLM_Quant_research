# 00. Revenue-First Multi-Model Collaborative Quant Research OS — 프로젝트 개요 및 인계

- 버전: V4.3 / 2026-12-15 / 구현 착수용 기준 명세(V4.2에 대한 독립 Due Diligence 반영, 구현·수익성 미검증). V4.2 대비 모든 변경은 `10_changelog_v4_3.md`에 위치·근거와 함께 기록한다.
- 대상: 공동 개발자, 독립 연구자 및 코딩 AI. 사용자(프로젝트 책임자)의 기존 연구 및 V4.1 결정에 기반한다.
- 읽는 순서: 본 문서 → `00A_decision_log_v4_3.md` → `09_research_cycle_and_learning_loop_v4_3.md`(실행 루프 정본) → `01`~`07` → `08_external_materials_and_bootstrap_v4_3.md` → `10_changelog_v4_3.md`.
- `archive_v4_1/`에는 V4.1 정본 7개 및 기존 Decision Log 원본을 바이트 그대로 보존한다. 역사적 배경, 상세 연구 카탈로그, 사례 및 코드 매핑을 확인하기 위한 자료이며 **현재 실행 정책은 canonical V4.3이 정본**이다. 충돌 시 V4.3 우선(V4.2 원문은 변경 대조용). V4.1의 명시적 재사용 항목만 해당 범위에서 인용한다. 기존 `crypto_research`의 동결·실행 규칙은 별도이며 본 OS가 변경하지 않는다.

## 1. 문제의식
사용자는 그동안 경제적 직관과 시장 관찰, 논문으로 직접 아이디어를 만들고 AI에 검증을 맡겼다. 이제 AI가 시장을 관측하고 독자적으로 연구할 수 있어야 한다. 단순 모멘텀/평균회귀 재조합, 설명은 그럴듯하나 구현이 다른 AI Slop, 이미 소멸한 알파, 데이터 스누핑, 적응적 평가 과적합을 피한다. 반대로 참신성 또는 설명의 유창함만으로 초기 기각하지 않는다. 단순하더라도 실제 돈이 되면 유효한 후보이며, 고상관 신호라도 비용·타이밍·Tail 개선에 가치가 있을 수 있다.

현재 IS/OOS 기준을 모두 통과한 수익성 전략이 없다는 것이 사용자의 현황 설명이다. 실제 실현 수익도 본 패키지에서 검증하지 않았다. 초기 최우선은 거래 가능한 수익성 후보 또는 BRAIN 제출 적격 알파를 확보하고 실현 수익을 AI·데이터·컴퓨트에 재투자하는 것이다. 절대 확실한 미래 수익은 보장할 수 없다. 수익이 나기 전 연구비는 유한하고, 과잉 설계 및 끝없는 검정은 비용이다.

## 2. 범위 및 목표
- Own Investment: Crypto / Korea(주식·선물·ETF) / US Equity / FX. 비용 후 순수익, CAGR, Calmar, Sharpe, MaxDD, 회복기간과 구현 가능성을 평가한다.
- Commercial: WQ BRAIN. 공식 계정별 제출 조건, Fitness·Sharpe·Return·Turnover·Correlation 등과 보상에 최적화. 자체 투자 연구의 HAC/Shadow 등의 절차를 강제하지 않는다.
- 실운용 서버 및 트레이딩 시스템은 별도 존재한다(사용자 확정). 신규 OS는 전략 발견, 검증, 동결, 검토, Export 및 연구 목적 Shadow까지 담당한다. OMS, 실주문, 실시간 포트폴리오 관리, Production Risk, 집행 엔진은 구현 범위 밖. 실제 배포 및 자본 승인도 외부 시스템에서 수행한다.
- 포트폴리오 연구는 유효 전략이 확보된 뒤 진행. 전략별 위험 및 계좌 수익률 회계는 초기부터 필수. 포지션·거래·수익률 산출물은 나중의 포트폴리오 연구를 위해 저장한다.
- 여러 연구자는 동일 자산군/전략 공간에 중첩 접근한다. 같은 과제에서 모델/세션별 결과 차이를 이용하고 상시 Push/Pull로 교차 재현·파생한다. 배타적 사일로 분담은 금지하지는 않지만 기본 운영 방식으로 채택하지 않는다.
- 모델 선택은 Role × Task × Model × Skill × Context의 조합. 특정 모델이 특정 업무에 우월하다는 가정은 검증하지 않았다.

## 3. 핵심 흐름
```mermaid
flowchart TD
 H[Human Research Director: 예산/정책/승인] --> R[로컬 연구 노드 A/B/C: 공통 OS, 독립 세션]
 R --> A[Zone A: Own 연구/공격/개발검증]
 R --> C[Zone C: WQ 전용 탐색/제출 적격성]
 A --> B[Zone B: 제한된 독립 평가/Prospective]
 B --> E[Strategy Export: 별도 Trading System]
 C --> W[승인된 BRAIN 제출]
 A <--> G[Own Git Ledger + Drive 개발 데이터/산출물]
 C <--> J[WQ 전용 Git Ledger + Drive 영역]
 E --> T[Research Treasury: 실제 순손익/비용 집계]
 W --> T
 T --> H
```

A/B/C는 연구자 이름이 아닌 권한 구역. 한 노드에 여러 Role이 존재할 수 있으며 Zone B는 책임자 통제 별도 계정/호스트로 운영할 수 있다. 동료의 로컬 관리자 권한까지 OS 유저만으로 통제할 수 없으므로 비공개 평가 데이터는 공유하지 않는다.

## 4. 설계의 역사 및 참고자산
V1: BRAIN 중심 시작 → V2: 상업 연구와 투자 분리 → V3: 5 사일로 확정 → V4.0: Twin Runtime·SQLite·Sandbox·공격 엔진 → V4.1: 과잉 Hard Gate 제거, 3축 분류, 2×2 EDA, Symmetric Autopsy, Academic Alpha 확장, 평가 거버넌스 → V4.2: Revenue-first, 경량 검증, 모델별 Skill, 중첩 협업, Drive 공유, 범위 축소. → V4.3: 실행 루프(Research Cycle)와 결정론적 학습 갱신 규칙, 상시 시장 관측(Observation Scan), Hypothesis Card 보조예측, 프로세스 수준 placebo, 최소 검증 세트(MVS), Evidence Ladder·LIVE_PILOT, WQ Attack Engine, Earliest Viable Research Loop(EVRL)로 선행 구축 축소.

V4.1의 상세 자료(`archive_v4_1/00_project_context...` §6~7)는 Bellman 사례 3편, Finding Alphas, AQR Academic Alpha, 논문·선배 면담, 기존 레포 및 데이터 인벤토리를 보존한다. Bellman의 수익/거래량은 자기보고로서 감사된 실적이 아니며, 중요한 교훈은 holdout feedback/정책 적응, 위험 집중, 비용·레짐 변동이다. 과거의 투자 성과를 이 프로젝트의 기대수익 근거로 사용하지 않는다.

## 5. 우선순위 및 확정 범위
P0: 기존 자산 보호, 적법한 데이터 접근, 경량 자율 캠페인, Own/WQ Judge 분리, 시행 회계, 최소 Model Gateway, 독립 평가/미래 수집 기반, Export 계약. P1: 모델별 Skill 및 비교, 공동 Export/Import·교차 비교, Wiki, 비용 원장, 데이터 기회, Korea 활성화. P2: 충분한 유효 전략 이후 포트폴리오, 고비용 Meta-Research/모델, US/FX 활성화. 일부 기능의 스키마는 P0에서 정하되, 전체 구현이 최초 연구의 전제는 아니다.

**[V4.3] 우선순위 재정의.** P0 = EVRL: Research Cycle Controller(09), Observation Scan v0, Hypothesis Card, Stage 0–3 + MVS + 비관 비용, Same-spec Placebo, 최소 Research Map/Lesson, Sandbox Tier A, Budget throttle, WQ Attack Engine v0(06 §8)와 batch approval, Legacy 보호, Prospective 수집 시작. P1 = 학습 갱신 전체(Near-miss·SUSPECT 전파·Reopen Audit), Stage 4 Zone B 실행, Export(SHADOW_ONLY·LIVE_PILOT), Korea 활성, commit-reveal 협업 pilot, skill 제안. P2/Deferred = 2nd provider 비교 실험, semantic matcher, Drive mount, Wiki, Portfolio, TSFM. 수익 경로 순서의 구현 기본값은 **WQ-first**(가장 짧은 실현 경로)이며, Own은 Crypto의 비용 감당 가능한 horizon(≥1h·횡단면·carry)과 Korea 데이터 실사를 병행한다(00A D-01, D-02).

## 6. 이 패키지의 상태
이번 작업은 설계·문서 생성만 수행했다. 기존 레포, 실제 Drive, BRAIN 계정, 실거래 시스템 변경 없음. 수치·배분·모델별 역량·성능·데이터 보유량은 운영 가정으로 표시한다. `08`의 운영 실사는 필요한 기능 활성화 전 해결할 조건이며 아키텍처 전체를 재논의할 이유가 아니다.

**[V4.3]** V4.3은 V4.2에 대한 독립 검토(`V4.3_Due_Diligence_Review.md`)에서 채택한 결정만 반영했다. 검토 시 archive_v4_1·README·Alpha_Research_Guideline은 수령하지 못했으므로, V4.2가 archive에 위임한 정의(C0~C6 카탈로그, Finite Regime Bank 5종, synthetic null/alternative suite, 사고 대응표, legacy mapping)를 `부록 A`로 원문 그대로 이관하는 것을 운영 조건으로 둔다(08 §1, §5).
