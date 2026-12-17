# 00. Revenue-First Multi-Model Collaborative Quant Research OS — 프로젝트 개요 및 인계

- 버전: **V4.3.1 Final Freeze + Errata 1 (V4.3.1-E1)** / 2026-12-16 / V4.3.1에 사용자 최종 결정 4건(UD-01~UD-04)과 국소 수정(P0-02·P0-05·P0-07, P1-01~P1-04, T01~T06, D01~D04)을 반영한 정오표판. 전면 개정(V4.4)이 아니다. 구현·수익성 미검증. 파일명은 V4.3.1과 같게 유지하고 정오표 이전 정본은 `history/v4_3_1/`에 보존한다. 변경은 `10_changelog_v4_3_1.md` Part III.
- 대상: 공동 개발자, 독립 연구자 및 코딩 AI. 사용자(프로젝트 책임자)의 기존 연구 및 V4.1 결정에 기반한다.
- 읽는 순서: 본 문서 → `00A_decision_log_v4_3_1.md` → `09_research_cycle_and_learning_loop_v4_3_1.md`(실행 루프) → `11_prompt_and_research_harness_v4_3_1.md`(Role·Prompt·Harness) → `01`~`08` → `A_appendix_archive_v4_1_reference_v4_3_1.md`(REFERENCE ONLY) → `10_changelog_v4_3_1.md`.
- `archive_v4_1/`에는 V4.1 정본 7개 및 기존 Decision Log 원본을 바이트 그대로 보존한다. 역사적 배경, 상세 연구 카탈로그, 사례 및 코드 매핑을 확인하기 위한 자료이며 **현재 실행 정책은 canonical V4.3.1이 정본**이다. 충돌 시 V4.3.1 본문 > Appendix A §A.2 판정 > archive 원문·V4.2·V4.3 이전 본문 순으로 따른다. V4.1의 명시적 재사용 항목만 해당 범위에서 인용한다. 기존 `crypto_research`의 동결·실행 규칙은 별도이며 본 OS가 변경하지 않는다.

## 1. 문제의식
사용자는 그동안 경제적 직관과 시장 관찰, 논문으로 직접 아이디어를 만들고 AI에 검증을 맡겼다. 이제 AI가 시장을 관측하고 독자적으로 연구할 수 있어야 한다. 단순 모멘텀/평균회귀 재조합, 설명은 그럴듯하나 구현이 다른 AI Slop, 이미 소멸한 알파, 데이터 스누핑, 적응적 평가 과적합을 피한다. 반대로 참신성 또는 설명의 유창함만으로 초기 기각하지 않는다. 단순하더라도 실제 돈이 되면 유효한 후보이며, 고상관 신호라도 비용·타이밍·Tail 개선에 가치가 있을 수 있다.

현재 IS/OOS 기준을 모두 통과한 수익성 전략이 없다는 것이 사용자의 현황 설명이다. 실제 실현 수익도 본 패키지에서 검증하지 않았다. 초기 최우선은 거래 가능한 수익성 후보 또는 BRAIN 제출 적격 알파를 확보하고 실현 수익을 AI·데이터·컴퓨트에 재투자하는 것이다. 절대 확실한 미래 수익은 보장할 수 없다. 수익이 나기 전 연구비는 유한하고, 과잉 설계 및 끝없는 검정은 비용이다.

## 2. 범위 및 목표
- Own Investment: Crypto / Korea(주식·선물·ETF) / US Equity / FX. 비용 후 순수익, CAGR, Calmar, Sharpe, MaxDD, 회복기간과 구현 가능성을 평가한다.
- Commercial: WQ BRAIN. 공식 계정별 제출 조건, Fitness·Sharpe·Return·Turnover·Correlation 등과 보상에 최적화. 자체 투자 연구의 HAC/Shadow 등의 절차를 강제하지 않는다. **[E1 UD-04]** 연구 OS는 알파 생성·시뮬레이션·계정별 제출 가능 여부(SUBMITTABLE) 판정과 보고까지 하며, 실제 제출은 사용자가 BRAIN에서 직접 한다.
- 실운용 서버 및 트레이딩 시스템은 별도 존재한다(사용자 확정). 신규 OS는 전략 발견, 검증, 동결, 검토를 담당한다. **[E1 UD-03]** 초기 책임은 시장 관측·가설 생성·구현·Dev/IS 검증·사전등록 OOS 검증·적격 판정·적격 전략과 연구 결과 보고(`LIVE_PILOT_READY` → REPORT → NEXT_RESEARCH)까지다. Strategy Export 자동화, 연구 목적 Shadow, LIVE_PILOT 실행 추적은 초기 범위 밖이며 참고 계약으로만 보존한다. OMS, 실주문, 실시간 포트폴리오 관리, Production Risk, 집행 엔진은 구현 범위 밖. 실제 배포 및 자본 승인도 외부 시스템에서 수행한다.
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
 B --> E[LIVE_PILOT_READY 후보 보고 → 사용자가 별도 Trading System 이전 판단]
 C --> W[SUBMITTABLE 보고 → 사용자 수동 BRAIN 제출]
 A <--> G[Own Git Ledger + Drive 개발 데이터/산출물]
 C <--> J[WQ 전용 Git Ledger + Drive 영역]
 E --> T[Research Treasury: 실제 순손익/비용 집계]
 W --> T
 T --> H
```

A/B/C는 연구자 이름이 아닌 권한 구역. 한 노드에 여러 Role이 존재할 수 있으며 Zone B는 책임자 통제 별도 계정/호스트로 운영할 수 있다. 동료의 로컬 관리자 권한까지 OS 유저만으로 통제할 수 없으므로 비공개 평가 데이터는 공유하지 않는다.

## 4. 설계의 역사 및 참고자산
V1: BRAIN 중심 시작 → V2: 상업 연구와 투자 분리 → V3: 5 사일로 확정 → V4.0: Twin Runtime·SQLite·Sandbox·공격 엔진 → V4.1: 과잉 Hard Gate 제거, 3축 분류, 2×2 EDA, Symmetric Autopsy, Academic Alpha 확장, 평가 거버넌스 → V4.2: Revenue-first, 경량 검증, 모델별 Skill, 중첩 협업, Drive 공유, 범위 축소. → V4.3: 실행 루프(Research Cycle)와 결정론적 학습 갱신 규칙, 상시 시장 관측(Observation Scan), Hypothesis Card 보조예측, 프로세스 수준 placebo, 최소 검증 세트(MVS), Evidence Ladder·LIVE_PILOT, WQ Attack Engine, Earliest Viable Research Loop(EVRL)로 선행 구축 축소. → V4.3.1: 증거 층위 구분(고정 전략 진단·full-pipeline replay·prospective), Exploratory EDA sub-loop, scope 단위 Map 판정, 유형별 비용 진단, GenomicWQB 재사용과 no-submit, 4 Role 프롬프트·Prompt/Context Compiler(11), 시스템 단위 노출 상속·cohort 사전등록, Strategy Risk Fingerprint·ExportRiskContract, 역할별 성공 기준, archive 원문 부록(Appendix A). → V4.3.1-E1: 사용자 결정(불확실 전략 보존 없음, 연구자별 로컬 평가, LIVE_PILOT_READY 보고 종료, WQ 수동 제출), Triage 경량 분류, OPEN_DISCOVERY·DATA_OPPORTUNITY, Lesson 유형 정비, 통계·비용 세부 교정, W0.5·EVRL-Lite, 문서 계층 분리.

V4.1의 상세 자료(`archive_v4_1/00_project_context...` §6~7)는 Bellman 사례 3편, Finding Alphas, AQR Academic Alpha, 논문·선배 면담, 기존 레포 및 데이터 인벤토리를 보존한다. Bellman의 수익/거래량은 자기보고로서 감사된 실적이 아니며, 중요한 교훈은 holdout feedback/정책 적응, 위험 집중, 비용·레짐 변동이다. 과거의 투자 성과를 이 프로젝트의 기대수익 근거로 사용하지 않는다.

## 5. 우선순위 및 확정 범위
P0: 기존 자산 보호, 적법한 데이터 접근, 경량 자율 캠페인, Own/WQ Judge 분리, 시행 회계, 최소 Model Gateway, 독립 평가/미래 수집 기반, Export 계약. P1: 모델별 Skill 및 비교, 공동 Export/Import·교차 비교, Wiki, 비용 원장, 데이터 기회, Korea 활성화. P2: 충분한 유효 전략 이후 포트폴리오, 고비용 Meta-Research/모델, US/FX 활성화. 일부 기능의 스키마는 P0에서 정하되, 전체 구현이 최초 연구의 전제는 아니다.

**[V4.3.1-E1] 우선순위.** P0 = (i) 공통 Day-1 통제(연구자 로컬 예산 예약, Zone 권한, append-only ledger, prospective 수집, WQ 제출 경로 차단) + 준비된 수익 경로: **WQ는 W0(실사·자동 제출 차단) → W0.5(기존 GenomicWQB baseline 가동, SUBMITTABLE 보고, 사용자 수동 제출)**, **Own은 O0 → EVRL-Lite**(05 §7). P1 = 첫 OOS 평가 전 로컬 보호 평가(Trusted Runner·Judge·Release Filter, cohort 사전등록), WQ W1 신규 능력, Full EVRL 확장, Korea 활성, 경량 협업(파일 교환). Deferred = 05 §7.4 유예 목록(중앙 Evaluation Authority, 전역 Evidence 예약, Portfolio Optimizer, 중앙 Netting, 실시간 Risk, 자동 배포, LIVE_PILOT 실행·추적, WQ 자동 제출·승인 시스템, 학습형 Router, 자동 Prompt Optimization, 대규모 Synthetic Simulator, 불확실 후보 보존·재활성화, 중앙 분산 연산). **WQ-first는 비용·보상에 관한 현재 가설인 구현 기본값이며 사용자 확정 순서나 WQ 수익 보장이 아니다.** WQ와 Own 중 준비된 경로부터 가동하고 다른 경로의 완료를 기다리지 않는다(00A D-01).

## 6. 이 패키지의 상태
이번 작업은 설계·문서 생성만 수행했다. 기존 레포, 실제 Drive, BRAIN 계정, 실거래 시스템 변경 없음. 수치·배분·모델별 역량·성능·데이터 보유량은 운영 가정으로 표시한다. `08`의 운영 실사는 필요한 기능 활성화 전 해결할 조건이며 아키텍처 전체를 재논의할 이유가 아니다.

**[V4.3.1]** V4.3.1은 V4.3에 대한 후속 재감사(F01~F12), Role·Prompt Harness 제안(H01~H06), VibeQuant 실패 방어 제안(V01~V06)을 독립 평가해 채택·수정·기각한 결과다(`V4.3.1_Freeze_Report.md`). V4.3에서 미수령이던 archive_v4_1은 이번에 수령해 Appendix A로 원문 이관했다. 설계상의 방어는 구현 검증이나 시장 성과가 아니며, 남은 위험은 Freeze Report §3에 있다.

**[V4.3.1-E1]** 정오표 1은 GPT의 추가 재감사와 사용자 최종 결정을 반영한 국소 수정이며 아키텍처를 재설계하지 않았다. 판정은 `V4.3.1_Freeze_Report.md`(E1판), 정오표 이전 보고서는 `history/v4_3_1/`.

## 7. [V4.3.1-E1] 문서 계층과 검색 범위 (D04)
| 계층 | 내용 | 위치(초기) | Researcher 자동 검색 |
|---|---|---|---|
| 1 Full Design Archive | 설계 역사·근거·기각 대안·V4.1 원문·이전 정본·changelog·리뷰·Freeze Report | `A_appendix_…`, `archive_v4_1/`, `history/`, `10_changelog_…`, `V4.3.1_Freeze_Report.md` | **제외** |
| 2 Active Specification | 현재 유효한 연구·구현 계약 | 정본 00~09, 11. 본문 중 `[V4.x]`·"원 문구"·"대체" 표기 문장은 근거 기록이며 규칙은 최신 표기를 따른다 | 기본 제외. 구현자·Director 참조용이며 필요한 규칙은 3·4층으로 컴파일 |
| 3 Runtime Policy | Controller·Judge·권한이 읽는 기계 판독 정책 | 구현 시 `policies/*.yaml`(버전·hash) | Controller만 |
| 4 Role/Task Prompt | LLM에 주입되는 최소 지침·context | `skills/`(11) + 승인된 policy digest | Prompt Compiler가 주입 |

- Researcher의 자동 검색 대상은 Knowledge Atom(Pool A/B/C), 승인된 Skill, 허용된 Dev 기록이다. Archive에 있는 과거 Hard Gate·0-bit 주장·Portfolio·실운용 정책이 현재 실행 규칙으로 검색되지 않게 한다.
- Archive의 유효한 학술 방법론·실무 노하우·알파 생성 방법론(예: V4.1 06 §6 synthetic suite, 02 Pod 카탈로그, 03 §3.3)은 검토 후 Knowledge Atom 또는 Skill로 추출해 쓴다. 역사 자료를 삭제하거나 유용한 지식을 차단하지 않는다.
- 별도 문서 관리 시스템은 만들지 않는다. 디렉터리, 문서 유형 태그(`doc_type: ARCHIVE | ACTIVE_SPEC | RUNTIME_POLICY | PROMPT`), 검색 범위, 승인된 정책 버전으로 구분한다(`policies/doc_manifest.yaml`, 05 §2).
