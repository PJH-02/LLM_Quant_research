# 00-A. Decision Log & Fixed Premises — 확정 전제 및 기각 대안 기록 (V4.1)

- 문서 버전: V4.1-final-canonical | 기준일: 2026-12-15
- 목적: `00`~`06` 정본 패키지를 처음 읽는 다른 AI 또는 협업자가 **이미 5차례의 독립 감사를 거쳐 확정된 전제와 의도적으로 기각한 대안**을 즉시 파악하여, 동일한 논쟁을 반복하거나 기각된 설계로 회귀(Regression)하는 것을 방지하기 위한 핸드오프 브리프.

---

## 1. 확정 전제 (Fixed Premises — 재논의 및 검토 제외 대상)

아래 6개 항목은 사용자(CIO) 및 설계 수렴을 통해 확정된 전제다. 후속 리뷰나 구현 단계에서 이를 전복하는 제안은 하지 않는다.

| # | 확정 전제 | 구체적 내용 및 경계 |
|---|---|---|
| **P1** | **WorldQuant 계약·라이선스 검토 제외** | WorldQuant BRAIN의 이용약관(ToS), Research Consultant 계약, API/외부 AI 활용 및 `GenomicWQB` 라이선스·코드 활용 가능성은 **문제가 없다는 전제하에 검토 대상에서 제외**한다. 단, WQ와 자체 투자 연구 간의 **기술적·통계적·메모리 물리 격리(Zone C)**는 엄격히 유지한다. |
| **P2** | **5개 사일로 유지 + 데이터 기반 단계적 활성화** | 5개 사일로(Crypto, Korea, US Equity, FX, WQ)는 최초 설계부터 유지하되, 구현은 데이터 준비도에 따라 차등화한다(`Crypto`·`WQ` ACTIVE $\to$ `Korea` STAGED $\to$ `US`·`FX` `silo_backlog.yaml`의 `BLOCKED_DATA`). 데이터 없는 사일로의 빈 어댑터나 가짜 백테스터는 작성하지 않는다. |
| **P3** | **1인 개발자·저사양 인프라 동결** | Oracle ARM VM(`4 OCPU / 24GB RAM`) 및 로컬(`16GB RAM`) 기준. **Twin-Runtime Modular Monolith + 구역별 물리 분리 SQLite + OS 유저 권한(`quant-dev` / `quant-eval` / `wq-user`)**으로 인프라를 동결한다. Kubernetes, Kafka, Redis, 전용 Vector DB, 마이크로서비스 확장을 금지한다. |
| **P4** | **기존 `crypto_research` 동결 보존** | `PJH-02/crypto_research` `main`의 2026-12-11 동결 결정을 존중한다. 원본 레포를 임의 수정하지 않으며, 기존 `registry.py`를 레거시 실행 결과의 **SSOT**로 두고 신규 OS는 읽기 전용 동기화 및 명시적 호환 계층으로만 연동한다. |
| **P5** | **과거 데이터 ≠ 순수 OOS** | LLM 사전학습 시간 누출(Temporal Leakage)과 과거 데이터 노출 이력을 인정한다. 2026년 이전 과거 데이터는 반증·강건성 필터(`2020 Discovery / 2021~2023 Dev / 2024 Internal Gate`)로만 사용하며, **유일한 순수 OOS는 전략·정책 동결 이후의 `Prospective` 데이터($t > t_{\text{freeze},k}$)**다. |
| **P6** | **공격은 대담하게, 검증은 보수적으로** | 지식 공간(3-Pool)에서는 자유로운 발산과 조합을 보장하고, 데이터 검증(Stage 0~6 결정론적 Judge)과 자본 배분은 보수적으로 통제한다. |

---

## 2. 이미 검토 후 기각된 대안 목록 (Rejected Alternatives — 회귀 금지)

아래 12개 대안은 V3.0~V4.1 검토 과정에서 통계적 오류, 과설계, 성능 절벽, 또는 유효 알파 조기 사살(False Negative) 위험이 입증되어 공식 기각되었다.

| ID | 기각된 대안 | 기각 사유 (입증된 결함) | V4.1 확정 대체안 |
|---|---|---|---|
| **R-01** | **5사일로×6Pod(30개) 물리 모듈 & 6중 강제 분류 동시 구축** | 1인 개발 규모에서 과설계(Architecture Paralysis) 및 LLM 프롬프트 컨텍스트 희석 유발 | **3-직교축 스키마**(`Silo × Multi-label Research Profile × Entry Mode`) + 4 실행 Lane(`L1~L4`). 30개 Pod는 선언적 참고 카탈로그로 유지 |
| **R-02** | **IS `Calmar` 직접 최대화 목적함수** | 3~4년 표본에서 MaxDD는 1~2개 극단일에 좌우되므로, AI가 과거 위기일만 피해 가는 Tail-Hacking 필터를 양산 | **4계층 다층 목적함수**(`01 §4.2`, `03 §3`). MaxDD는 하드 제약, Calmar는 Legacy 기준 및 장기 희망 목표로만 보존 |
| **R-03** | **전역 `Residual-first` 강제 & `L0 = 선형 모델` 강제** | 추세추종·변동성 타이밍·캐리·U자형·양극단 비대칭 가설처럼 팩터 자체나 비선형 구조가 본질인 알파를 원천 봉쇄 | `Residualization`은 선택 연산자(`O02`)로 배치. **`C0` = 해당 가설을 표현하는 최소 자유도 원형**으로 재정의 |
| **R-04** | **5연속 Stage 0/1 탈락 시 캠페인 자동 중단** | 유효 알파 기저율이 5%일 때 정상 탐색이 5연속 실패할 확률은 $0.95^5 \approx 77.4\%$로 정상 연구를 조기 중단시킴 | **과정 결함 중심 Fail-Fast** (동일 구현 오류 3회, 데이터/시각 위반, 중복 반복, 4종 예산 소진, 권한 위반 시에만 중단) |
| **R-05** | **과잉 Anti-Slop Hard Gate** (`Blind Code-to-Story` 자동 기각, `Dumb-Baseline` $R^2>0.5$ 자동 기각, `Alpha Payer` 미특정 시 기각) | 동일 수식의 다중 해석(Identification Problem) 무시, 고상관 고효율 개선 알파(`FACTOR_ENHANCEMENT`) 오기각, LLM 선호도 편향으로 비정형 알파 Recall 파괴 | **Hard Gate(객관적 실행 불가) vs Soft Gate(우선순위) 분리** + `Code-to-Claim Audit`, `Return Source`, 발견 유형 태깅 + **Audit Sample 1~2슬롯** 의무 통과 |
| **R-06** | **`Losing-Day Autopsy`** (손실일만 추출해 사후 레짐 필터 피팅) | 결과 변수 기준 표본 선택에 따른 사후 Feature Selection 편향 및 `Missed Profit`(포기한 수익) 은폐 | **`Symmetric Strategy Autopsy`** (전체 거래 기회 5구간 대칭 분석 + Ex-ante/Ex-post 분리 + `Avoided Loss vs Missed Profit` 필수 보고) |
| **R-07** | **전략별 무한 레짐 분류기 창작 & `STAT_NULL` 사후 구제** | 4년 데이터에 거시 국면 전환은 4~10회뿐이므로 전략별 레짐 창작은 $N \le 10$ 과적합 공장 유발. 랜덤 노이즈도 우연한 강세 구간으로 부활 | **2-Track 레짐 아키텍처**: Track 1 `Finite Regime Bank`(외생 5종 고정) + Track 2 중앙 `Alpha Momentum / DD Ladder` + `DIVERSIFIER_SLEEVE` 타이밍 금지 + `No Noise Rescue` |
| **R-08** | **상시 실행 LLM Wiki Curator + 초기 `PageIndex` JSON 트리 / 전용 Vector DB** | 초기 코퍼스 20~40편 규모에서 불필요한 검색 배관 및 Wiki 부패·앵커링 비용 폭증 | **SQLite SSOT + 배치 파생 경량 LLM Wiki + Markdown 섹션 분할/SQLite FTS5** (300편 초과 시 확장 재검토) |
| **R-09** | **1분봉 전체 Bar-by-Bar 파이썬 콜백 Sandbox** / **AST 화이트리스트 단독 보안** | 약 8.9억 행에 $O(T^2)$ 성능 절벽 발생. Python AST 제한만으로는 OS 레벨 파일/네트워크 보안 불가 | **Two-Tier Execution Sandbox**: Tier A(벡터화+OS 격리+경계점 Prefix/Perturbation 감사) / Tier B(인간 CIO 코드 감사 서명+`quant-eval` 격리) |
| **R-10** | **초기 멀티 AI PM 위원회 · 7-Arm 동시 Meta-Research · 자동 Component 재조합(P1)** | 전략 소수 단계에서 2차 과적합, 7-Arm 저검정력 API 낭비, $10^5$ 조합 과적합(Combinatorial Snooping) 유발 | 결정론적 PM 우선, **순차 Meta-Research (`M01~M07`)**, Component 자동 재조합은 P2 이후로 유예(Observation 중심 파생) |
| **R-11** | **캠페인 실행 중 실시간 외부 웹 검색(Live Web Retrieval)** | 2021~2024 과거 데이터 연구 중 2024~2026 사후 시장 회고가 컨텍스트로 유입되는 Live Web Temporal Leakage 발생 | 연구 워커 외부 웹 차단. **`knowledge_gaps` 오프라인 비동기 큐**에 기록 후 캠페인 종료 뒤 발행일 검증을 거쳐 수집 |
| **R-12** | **Stage별 인간 수동 승인 유지** vs **기존 안전장치의 조용한 우회** | 매 가설 Lock마다 인간 승인을 기다리면 자율 루프 마비. 반대로 환경변수로 기존 규칙을 우회하면 거버넌스 붕괴 | **Campaign Envelope 자율 권한**(Stage 0~3 무인 실행) + **인간 필수 승인**(Campaign 생성, Stage 3$\to$4/Shadow, Canary/Live) |

---

## 3. 핸드오프 시 함께 동봉할 자료 체크리스트

- **설계 검토·아키텍처 리뷰용:** 본 문서(`00_DECISION_LOG_AND_PREMISES.md`) + 정본 7개(`00`~`06`).
- **실제 코딩·Sprint 0~1 착수용:** 위 8개 문서 + `crypto_research/AGENTS.md` 및 `docs/` 핵심 파일 + 실무자 Q&A 원문(`퀀트팀선만 Q&A 답변 정리.pdf`, `다양한 알파 팁.md`) + Sprint 0 현실 제약값(월간 LLM 예산, 서버 경로, Korea 1호 PIT 데이터 파일 경로).