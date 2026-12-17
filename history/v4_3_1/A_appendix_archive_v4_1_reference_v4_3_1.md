# Appendix A. V4.1 Archive 위임 항목 — 원문 보존 부록 (V4.3.1)

- 작성: 2026-12-15. 대상: V4.2·V4.3 정본이 `archive_v4_1`에 위임했던 정의·카탈로그·사례.
- 원문은 바이트 그대로 발췌했다(§A.3). 각 발췌의 SHA-256과 원 파일 줄 범위를 기록한다. 원 파일 8개 자체도 패키지의 `archive_v4_1/`에 그대로 동봉한다.
- **본 부록은 REFERENCE ONLY다.** 발췌 안의 수치 gate, "0-bit" 류 주장, 실운용·PM·Canary·Kill Switch·중앙 헤지 정책은 현재 규칙이 아니다. 현재 효력은 §A.2 표가 정한다.
- 우선순위: canonical V4.3.1 본문(00~11) > 본 부록 §A.2 판정 > 발췌 원문. 발췌 원문과 본문이 충돌하면 본문을 따른다. `crypto_research` 레포의 동결·승인·Legacy gate는 그 레포의 정본이며 본 부록이 바꾸지 않는다.
- 원문에 적힌 레포 경로·함수·파일(예: `server/strategy_spec.py`)은 **실제 checkout 전 미검증**이다. 특히 GenomicWQB README의 디렉터리 목록과 V4.1 05 §1.2 모듈 목록이 일치하지 않는다(05 §1, 08 §2).

## A.1 원 파일 해시
| 원 파일 | SHA-256 | 바이트 |
|---|---|---|
| `00_project_context_and_v4_1_canonical_brief.md` | `889c1a23b3847c5d2edc25cac013aa6faaa9cc68e9d1a85ca434f491873345da` | 20227 |
| `00_decision_log_and_fixed_premises_v4_1.md` | `91bd763c0036929fead310d323a6e6710b63217fa10e6c19f3318fe85daf8c47` | 8601 |
| `01_global_research_constitution_v4_1.md` | `4d6fb53e400da3f5d515b1d2f8f5aebae9c5519f112100df733c6c7d04b1a4be` | 13630 |
| `02_silo_and_research_profile_mandates_v4_1.md` | `e84a8f2dc711b0f3e3c15c4843ddaa069bbd01324e2e9e1777a661cfa5bf15de` | 11706 |
| `03_alpha_research_framework_defense_engine_v4_1.md` | `8859ab2bc26573f8446966a43fbed9f33eb6f33839a73927347ed3f627fd9176` | 19454 |
| `04_knowledge_and_evaluation_governance_v4_1.md` | `21610ef1ca9aa84de74768e6ce6b148927f099bc60f2d38e929ddacad49dbdc2` | 12910 |
| `05_system_architecture_and_migration_v4_1.md` | `836311d5f1f42412d8dd27794b17ddb80a3621fbfd7e48afee31b47eb396c90d` | 18727 |
| `06_alpha_ideation_and_knowledge_engine_v4_1.md` | `5b17a997e4af6d080714fc06bfff0474e7998e01fa1d6fd4ff9b1c9bbd475425` | 24913 |

## A.2 효력 판정표 (발췌 항목 → 현재 지위)
| 원문 위치 | 항목 | 현재 지위 | 현행 정본 위치 |
|---|---|---|---|
| 03 §1.2 | C0~C6 복잡도 계층 정의 | **ACTIVE 정의**. 단 "C4~C6 초기 MVP 금지·CIO 승인"은 "고비용 ML은 증분 가치·예산 승인 후, 단순 Bayesian/Kalman 일괄 금지 아님"으로 대체 | 03 §1 |
| 03 §1.1 | Forecast/Position 분리, 표준 변환 체인 강제 | 분리 개념은 유지(대표 표현별 함수), Winsorize→Vol→EMA→Buffer **강제는 폐기**(선택 변환) | 03 §1 |
| 03 §2 Stage 표, Lane 차이 | Stage 0~6 | Stage 0~5 연구 정의는 03 §2가 대체. Stage 6 Canary/Production은 **연구 OS 범위 밖**(외부 시스템) | 03 §2, §6.3 |
| 03 §3.1 | Stage별 정량 통과 조건(p<.05, RPT≥2×, 2/3년 부호, plateau 50%, Block-Shuffle 200, LCB>0, Breakeven 1.5x, Sharpe 유지 40%, 30~90일 등) | **CATALOG(선택 진단)**. 공통 gate 아님. 신규 threshold는 Lane별 사전등록 | 03 §2, §2.1, §4 |
| 03 §3.1 Stage 0 | N_events ≥30/100 | 폐기(V4.2) | 03 §2 |
| 03 §3.2 | Holm 가족 = (campaign_id, hypothesis_root_id) | **대체**: 임의 root 분할로 가족 축소 금지, cohort·confirmatory family 정책 | 03 §5, §5.1 |
| 03 §3.3 | 6종 시행 지표, Null/Alternative synthetic suite | **ACTIVE**(정의·카탈로그). full-pipeline replay의 DGP 원천 | 03 §5, 09 §3.5b |
| 03 §4 | 3필드 판정, Symmetric Autopsy | **ACTIVE**(V4.2 enum 확장 포함) | 03 §6 |
| 03 §5.1 Track 1 | Finite Regime Bank REG-01~05, 최대 1개 선택, 단계 사이징 조건 | **ACTIVE 정의** | 03 §6, §6.4 |
| 03 §5.1 Track 2, DIVERSIFIER_SLEEVE | Alpha Momentum·Pod DD Ladder·보험형 슬리브 | 연구 OS에서 **비활성**. 사이징 overlay는 사전등록 C1 가설로만, DD Ladder는 외부 | 03 §6.4, R-07 |
| 03 §5.2 | N_eff 식, Pre-trade Netting, Center Book, Tail Beta, Decay Observatory, Champion/Challenger | N_eff·Tail Beta는 **Strategy Risk Fingerprint 참고 정의**. Netting·Center Book·Decay Observatory는 **외부/보류** | 03 §6.5, §8 |
| 03 §6 | M01~M07 Meta-Research | **CATALOG**, 순차 실행. M07(AI PM) 보류 | 06 §6, 07 §4 |
| 03 Stage 4, 04 §4.3, §6 | "0-bit 역류 차단", "0건 유출" | **폐기**: 0-bit 주장 금지, 테스트는 정의된 경로 검증일 뿐 | 04 §4, §5 |
| 04 §1 | 8대 누출 경로 | **ACTIVE**(V4.2·V4.3.1 추가 경로 포함) | 04 §1, §3 |
| 04 §2 | 3 구역 × M0~M5, Role 매트릭스 | 구역은 ACTIVE. Role 명칭(Ideator/Developer/Red Team 등)은 4개 논리 Role로 **대체** | 04 §1, 11 §4 |
| 04 §3 | Memory Dial, 고정 5~6 atom 레시피 | 모드는 ACTIVE, 슬롯 수는 **예시** | 04 §2, 11 §8 |
| 04 §4.1 | Crypto 4분할 | **ACTIVE(Legacy)** | 04 §3 |
| 04 §4.2 | Frozen 13항목 | **ACTIVE** + V4.2·V4.3.1 추가 항목 | 04 §4 |
| 04 §5.3 | 8대 사고 대응표 | **ACTIVE** | 04 §5 |
| 05 §1.1 | crypto_research 매핑·기술 부채 | REFERENCE(checkout 전 미검증) | 05 §1 |
| 05 §1.2 | GenomicWQB 모듈 매핑 | REFERENCE, **README와 불일치** → checkout이 정본 | 05 §1, 06 §8 |
| 05 §2, §3.2, §6 | Repo 트리, 상태도, Sprint·12 검수 | **대체** | 05 §2, 03 §6.2, 05 §7 |
| 05 §4 | Two-Tier Sandbox, Cache Key, Profiling | **ACTIVE** | 05 §4–5 |
| 05 §5 | Prospective Vault, 조건부 Shadow, Shortfall 분해 | **ACTIVE**(Canary 연결 제외) | 05 §5, 03 §6.3 |
| 06 §1 | 30~50→8~12→3~5 | **예시** | 06 §1 |
| 06 §5 | Hard/Soft Triage, Audit Sample, knowledge_gaps | **ACTIVE**(09 §3.4가 실행 순서 정본) | 09 §3.4 |
| 06 §6 | 긍정 구조 6·함정 6, Recall/Precision | **ACTIVE CATALOG**(regression·replay fixture) | 06 §6, 09 §3.5b |
| 06 §7, 00 §6 | 워크스루, Bellman 사례 | 개념 예시·자기보고(감사된 실적 아님) | 06 §7, 00 §4 |
| 01 §4.2 | 4계층 목적함수, J(P), LCB, DIVERSIFIER_SLEEVE | REFERENCE. 현행은 다지표 종합·단일 score 최적화 금지, Portfolio 보류 | 01 §4, 03 §3, §8 |
| 01 §4.3 | Kill Switch | **외부 시스템 책임** | 03 §6.3, 05 §6 |
| 01 §5.2 | Envelope 자율 범위, 제한적 수정 max 2회 | 자율 범위는 V4.2 01 §6. **max 2는 D-13으로 hypothesis root 단위 복원** | 09 §3.6 |
| 01 §5.3 | 정책 수명주기 PROPOSED→…→RETIRED, Fail-Fast | **ACTIVE**(00A §5와 정합) | 01 §6, 00A §5 |
| 02 §3–6 | Desk·Pod 카탈로그, 시장 해부도, 잠정 비용·시계 | **CATALOG**. "Korea Sprint 2 활성"은 P2·D-02가 대체. 슬리피지 1.5~2.0x는 비관 비용 Factsheet가 대체. 아시아 시계는 FACT_CHECK_REQUIRED 유지 | 02 §4, 03 §3.1, 06 B14 |
| 02 §6 | WQ Thompson Beta(1,1), 3모듈 | REFERENCE. 현행은 GenomicWQB 기존 기능 baseline(06 §8) | 06 §8 |
| 00A(V4.1) | P1~P6, R-01~R-12 원 사유 | REFERENCE(기각 사유 원문). 현행 전제는 00A | 00A |

## A.3 원문 발췌
### A.3.1 V4.1 00 §4 핵심 이론
- 원 파일: `00_project_context_and_v4_1_canonical_brief.md` 줄 54–61 / 발췌 SHA-256 `ad2b137a8c9762e05d54ba3f8fca94b7acc8fa03829e68a40d7a3f79fcee790c` / 지위: REFERENCE (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
## 4. 핵심 이론: 지식 공간의 한계비용과 데이터 증거의 희소성

Bellman의 출발점: 전통적인 퀀트 리서치 틀에서 연구자 비용만 낮추는 것과 연구자 비용이 거의 0인 환경에서 연구 프레임워크 자체를 재설계하는 것은 다르다. 전통적인 횡단면 MFT 연구가 편의상 선형/대칭/상대수익에 의존하는 경우가 있지만, 이 제약들은 필수적이지 않다.

그러나 **지식 공간(Idea Space)의 탐색 효율**과 **데이터 공간(Evidence Space)의 희소성**을 구분해야 한다.
- **지식 공간:** 외부 논문, 실무자 팁, 시장 제도 해부도를 조합·변형하여 가설 초안을 생성하고 무데이터 Triage를 수행하는 과정은 새로운 평가 데이터에 대한 직접 조회가 없다($I(H; D_{\text{eval}} \mid K) = 0$). 단, 선행 지식 $K$ 자체에 과거 시장 결과나 LLM 사전학습 지식이 포함되어 있으므로 이를 완벽한 무오염 독립성으로 과장하지 않고 조건부 탐색으로 다룬다.
- **데이터 공간:** 같은 과거 데이터에서 후보 1,000개를 검정하면, 모두 귀무가설이 참이고 개별 유의수준이 5%일 때 독립 가정 하 기대 거짓 양성 수는 50이다. 실제 전략은 의존적이며 후보가 적응적으로 선택되므로 더 심각하다. 따라서 AI의 생산성은 무제한 백테스트가 아니라 (i) 지식 공간의 구조적 발산과 아카데믹 확장, (ii) 경쟁 가설과 반증 실험, (iii) 전체 거래 기회의 대칭적 해부, (iv) 데이터 기회 발견에 투입한다.
````

### A.3.2 V4.1 00 §6–7 참고자료·보유 자산
- 원 파일: `00_project_context_and_v4_1_canonical_brief.md` 줄 95–137 / 발췌 SHA-256 `614ad4d4f698f6bf252e252ca8e4f6ae59a45930c5640c98b765df270d576118` / 지위: REFERENCE (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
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
````

### A.3.3 V4.1 00-A 확정 전제·기각 대안 원문
- 원 파일: `00_decision_log_and_fixed_premises_v4_1.md` 줄 8–47 / 발췌 SHA-256 `68c82aeb7032c61369eb969add41d521cbf4db3f769e1db96ebbcf440ae4b4bd` / 지위: REFERENCE (현행은 00A) (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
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
````

### A.3.4 V4.1 01 §4–6 평가·리스크 철학, Envelope, 정책 수명주기, 책임 분리
- 원 파일: `01_global_research_constitution_v4_1.md` 줄 52–102 / 발췌 SHA-256 `04bc7cf6ea022a99110f431ac09f84ad1635310ee3294b8b7b0628501282b766` / 지위: MIXED (A.2 참조) (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
## 4. 평가와 리스크 철학: 다층 목적함수 · 회계 규율 · Line-Item Risk 방어

### 4.1 순수익 회계 및 보고 규율

공통 계좌 수익률의 정의, 자본·통화·연율화·무위험수익률·비용 회계·Benchmark를 명시한다. 순수익은 가격손익, 배당/Carry/Funding, 수수료, 스프레드/슬리피지, 시장충격, 차입·롤 비용을 중복 없이 반영한다. 마진 대비 수익률만 보고 계좌 자본 대비 리스크를 생략하지 않는다. 비정규성·Fat Tail·시계열 의존성을 기본 전제로 하여 신뢰구간과 VaR/ES(손실 분포·시간축·부호·표본 명시)를 보고한다.

### 4.2 4계층 다층 목적함수

단일 지표(예: IS Calmar 또는 단순 Sharpe)의 직접 최대화는 Tail-Hacking과 과적합을 유발한다. 신규 OS는 다음 **4계층 평가 체계**를 적용한다.

| 계층 | 명칭 | 핵심 평가 항목 | 역할 |
|---|---|---|---|
| **Layer 1** | Hard Constraints | 데이터/4-시각 무결성, Sandbox Audit 통과, 보수 비용 바닥선(`Cost Floor`), 계좌 자본 기준 MaxDD 캡 | 미달 시 즉시 기각 |
| **Layer 2** | Economic Evidence | Stage 1 순수 시그널 예측력 및 RPT(회전율당 기대총수익), Stage 3 순기대수익 하한 $\mathrm{LCB}_{95}(\hat{\mu}_{\text{net}})$, Breakeven Cost & Latency Surface | 거래 가능 엣지 판정 |
| **Layer 3** | Robustness | 작동 레짐 조건에 부합하는 기간별/사건별 일관성, 이웃 파라미터 고원(Plateau) 중앙 안정성, 위약/셔플 검정, 극단일 제거 감사 | 과적합·우연 배제 |
| **Layer 4** | Portfolio Utility | HAC-조정 Net Sharpe, Calmar, ES/VaR, 기존 포트폴리오 대비 증분 효용 $\Delta J = J(P \oplus B) - J(P)$, Conditional Tail Beta(표본 충분 시) | 최종 선별 및 배분 |

- **포트폴리오 효용 함수 기준식:**
  $$J(P) = \text{SR}_{\text{net}}(P) - \lambda_{\text{ES}} \cdot \max\!\left(0, \frac{\text{ES}_{95}(P)}{\text{ES}_{\text{limit}}} - 1\right)$$
- **Line-Item Risk 방어 (`DIVERSIFIER_SLEEVE`):** 다른 전략이 '지그(zig)'할 때 '재그(zag)'하는 진정한 분산투자 수단은 단독 성과표(Line-item)로 보면 지루하거나 손실 구간이 길어 조기 폐기되기 쉽다. 기존 포트폴리오 $P$의 최악 10% 손실 구간에서 방어력을 보이거나 $\Delta J(P \oplus B) > 0$에 크게 기여하는 전략은 단독 Sharpe 컷을 완화하는 전용 `DIVERSIFIER_SLEEVE` 경로로 보존한다.
- **기존 Crypto 목표 보존:** `Calmar >= 2 또는 Sharpe >= 1`은 Legacy `crypto_research` Stage 3 기준으로 보존하고, `Calmar >= 5` (Crypto MDD $\le 30\%$, KOSDAQ MDD $< 8\%$)는 장기 포트폴리오·실운용 희망 목표로 유지한다.

### 4.3 독립적인 리스크 관리 및 Kill Switch

위험 계산은 결정론적 엔진이 수행하고 LLM은 설명·제안만 한다. 초기 실거래는 금지하며, 별도 승인된 Shadow/Canary에서 데이터 지연, 포지션 불일치, API 장애, 비정상 가격, 마진, 비용, 한도 위반을 감시한다. **Kill Switch는 연구 에이전트가 해제할 수 없으며, 모든 Kill Switch는 주문 정지·취소·헤지/청산 절차를 상품별로 정의한다**(무조건 시장가 청산이 안전하다고 가정하지 않는다).

## 5. 승인 경계 · Campaign Envelope 자율 권한 · 정책 수명주기

### 5.1 기존 `crypto_research` 레포 승인 규칙 (보존)

원본 `crypto_research/AGENTS.md`의 규칙을 그대로 유지한다: `spec lock`, `Stage 2→3`, `Stage 3→4`, OOS 개봉, 대량 다운로드, 새 의존성, 구조 변경, `main` 병합은 사용자 승인. `Stage 0→1` 및 `1→2` 자체 전환에는 승인 불필요하나 lock 및 근거 검토 조건 적용.

### 5.2 신규 OS: Campaign Envelope 자율 권한 vs 인간 필수 승인

| 구분 | 업무 범위 | 결정 권한 |
|---|---|---|
| **자율 허용 구역**<br>*(Campaign Envelope 내부)* | 3-Pool 자유 발산, Hard/Soft Triage + Audit Sample, Discovery Cross-EDA, Observation/Hypothesis 등록, 결정론적 Spec Lock, Stage 0~3(IS) 실행, Symmetric Autopsy, 사전 범위 내 제한적 수정(max 2회) 및 파생 | **AI 자율 실행** (사전 승인된 예산·정책·Fail-Fast 규칙 내) |
| **인간 필수 승인 구역**<br>*(Hard Promotion Gates)* | ① 신규 캠페인 생성 및 총예산/정책 승인<br>② 평가 기준·통과 Gate·비용 모델 변경<br>③ Stage 3 → Stage 4 (Internal Gate 배치 평가 / Frozen Shadow 승격)<br>④ Stage 5 → Stage 6 (Canary·실자본 투입 및 Risk Limit 변경)<br>⑤ 대량 신규 데이터 수집 및 원본 `crypto_research` 레포 수정 | **Human CIO 단독 승인** |

### 5.3 정책 수명주기 및 Fail-Fast 중단 조건

- **정책 수명주기:** 모든 연구 정책(통계 Gate, 비용 모델, 레짐 정의, 평가 기간, 보상 정책) 변경은 `PROPOSED → REVIEWED → APPROVED → ACTIVE → RETIRED` 상태와 정책 해시를 사용한다. 변경자는 자기 변경을 단독 승인하지 않는다. 실험 결과를 본 이후의 정책 변경은 반드시 새 버전으로 등록한다.
- **Fail-Fast 중단 조건 (과정 결함 중심):** 유효한 가설의 연속 통계적 기각은 정상 결과로 기록하며 중단하지 않는다. 다음 **과정 결함** 시에만 자동 일시정지/중단한다: ① 동일 구현 오류(`INVALID`) 3회 연속, ② 데이터 무결성 또는 4-시각 `Market Clock` 위반, ③ 실질적 중복 조합 반복, ④ 4종 예산 소진, ⑤ 권한 경계/봉인 데이터 접근 시도(즉시 캠페인 격리 및 Incident 기록).

## 6. 책임 분리 및 사고 대응

- **Human CIO:** 헌장, 캠페인 예산, 정책 버전 승인, Shadow/Canary/실운용 최종 승인.
- **Own-Quant Dev Worker (`quant-dev`):** 발산, EDA, 구현, IS 실행, Symmetric Autopsy. Zone B·C 및 라이브 웹 검색 접근 불가.
- **Independent Evaluator & Shadow (`quant-eval`):** 동결된 후보의 Tier B Trusted Runner 평가, Prospective Vault 적재, Frozen Shadow 운영.
- **WQ Commercial Worker (`wq-user`):** GenomicWQB 기반 수식 탐색·보상 원장 운영. 자체 투자 영역과 완전 분리.
- **사고 대응:** OOS 누출, 결과 조작, 권한 위반, 비용 오류는 `Incident Registry`에 기록하고 영향받은 Lineage·모델·Wiki 스냅샷을 즉시 격리한다. 사후 보정으로 누출이 없었던 것처럼 주장하지 않는다.
````

### A.3.5 V4.1 02 §3–6 사일로 Desk·Pod 카탈로그·시장 해부도
- 원 파일: `02_silo_and_research_profile_mandates_v4_1.md` 줄 41–94 / 발췌 SHA-256 `109651b9c956642364258bc66a461a1ee68d5643a73febb79d7f08a3fb14b0ce` / 지위: CATALOG (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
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
````

### A.3.6 V4.1 03 전체: 표현·C0~C6·Stage·Judge 정량표·6종 시행 지표·synthetic suite·Autopsy·Regime·Portfolio·Meta-Research
- 원 파일: `03_alpha_research_framework_defense_engine_v4_1.md` 줄 6–152 / 발췌 SHA-256 `ee7c5c1cb4c87b77f219dad4958c28da0e025494749a5e296316061c87b52798` / 지위: MIXED (A.2 참조) (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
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
````

### A.3.7 V4.1 04 전체: 8대 누출 경로·구역·Memory Dial·데이터 구간·Frozen 13항목·사고 대응표·수용 테스트
- 원 파일: `04_knowledge_and_evaluation_governance_v4_1.md` 줄 6–129 / 발췌 SHA-256 `031fa767c0d0db405f5d7fd0489f5354846521fbe542164626dc2be2968b8517` / 지위: MIXED (A.2 참조) (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
## 1. 핵심 위협 모델 (8대 누출 경로)

Holdout 원본을 읽지 못하게 하는 것만으로 충분하지 않다. 연구자가 $f_k$를 생성하고 Holdout 평가 $Q_H(f_k)$를 메모리에 추가하면, 이후 $f_{k+1}$은 해당 평가에 적응한다. PASS/FAIL 1비트도 반복되면 정보를 누출한다.

| 누출 유형 | 예시 및 경로 |
|---|---|
| **1. Data Leakage** | 미래 시점 정보, 수정된 재무제표(revised fundamentals), 미래 유니버스, 비동기 Join, 봉인 파일 직접 접근 |
| **2. Evaluation Feedback** | Stage 4 / Shadow의 Sharpe, PASS/FAIL, 탈락 이유, 성공 전략 identity 역류 |
| **3. Policy Leakage (2차 과적합)** | PM/CIO가 평가 결과를 본 뒤 프롬프트·Gate·전략 선정 정책을 변경하고 동일 구간으로 재평가 |
| **4. LLM Pretraining Temporal Leakage** | 2025~2026년 컷오프 LLM이 사전학습으로 알고 있는 역사적 사건(FTX 붕괴, 2022 금리 충격 등)을 가설 선택에 반영 |
| **5. Live Web Temporal Leakage** | 과거 데이터(2021~2024) 연구 중 실시간 웹/논문 검색을 호출해 2024~2026년 사후 시장 회고·성과 서술을 컨텍스트로 유입 |
| **6. Knowledge Contamination & False Refutation** | 불완전한 구현 실패를 일반 법칙(`REFUTED`)으로 박제해 유망 영역을 영구 폐쇄하거나, 출처·증거 수준 없는 AI 추론을 확인된 사실로 승격 |
| **7. Cross-Silo & WQ Contamination** | BRAIN 성과·수식·메모리를 자체 투자 사일로에 이전, 공통 시기 충격을 독립 증거로 중복 계산 |
| **8. Infrastructure Leakage** | 공용 모델 세션, vector/FTS index, Git/worktree, cache, 로그, 백업, 오류 메시지를 통한 간접 유출 |

## 2. 3개 물리적 보안 구역 × 6계층 논리적 지식 구조

6개의 물리적 서버나 DB를 구축하지 않고, **3개의 물리적 OS 권한 구역(별도 Linux 유저 + 파일 퍼미션 `0600/0700` + 물리 분리 SQLite 파일)** 안에 6계층 논리 분류(`M0~M5`)를 매핑한다.

| 물리적 보안 구역 (OS User) | 포함되는 논리 계층 | 저장 내용 및 기본 접근 제어 |
|---|---|---|
| **Zone A: Own Research**<br>(`quant-dev`) | `M0` Constitution<br>`M1` Global Corpus & Atoms<br>`M2` Silo Factsheet & Wiki<br>`M3` Pod Research Memory | 전사 헌장, 3-Pool 지식 원자(`Pool A/B/C`), SQLite Research Ledger(SSOT), 파생 경량 LLM Wiki. **Zone B·C 읽기 및 라이브 외부 웹 검색 전면 차단.** |
| **Zone B: Independent Evaluation**<br>(`quant-eval`) | `M4` Own Evaluation Vault<br>`M5` Audit Archive | Stage 4 Internal Gate 산출물, **Prospective Data Vault**, **Frozen Strategy Shadow** Write-Only 해시 로그, 전체 접근·정책 감사 로그. 연구 워커 접근 불가. |
| **Zone C: WQ Commercial**<br>(`wq-user`) | `M4` WQ Vault<br>WQ Wiki & Ledger | GenomicWQB 상태, BRAIN 필드·수식·캐시·제출·보상 원장. Zone A·B와 DB·Wiki·인덱스·세션·자격증명 완전 단절. |

### Role × Memory 접근 권한 매트릭스 (R=읽기, W=권한 범위 쓰기)

| 영역 | Ideator | Developer | Red Team | Validator (`quant-eval`) | Batch Wiki Builder | PM / Risk |
|---|---|---|---|---|---|---|
| `M0 / M1` 공개 | R | R | R | R | R | R |
| 해당 `M2` Factsheet/Wiki | R | R | R | R | R/W (승인 후) | R |
| 현재 가설 / Spec | R/W (draft) | R | R | R | 승인된 요약 R | R |
| `M3` 개발 결과 | 모드별 R | R | 제한 R | R | 허용분 R | R |
| Pod 실패·Autopsy 로그 | 범위 제한 R | R | R | R | R/W (배치) | R |
| **Sealed Raw / Vault** | **DENY** | **DENY** | **DENY** | **Worker 한정** | **DENY** | **DENY** |
| **Sealed / Shadow Result** | **DENY** | **DENY** | **DENY** | 제한 R/W | **DENY** | 허용 Release만 |
| **Live PnL** | **DENY** | **DENY** | **DENY** | 제한 R | **DENY** | 권한 범위 R |
| **타 Silo 전략 원본** | **DENY** | **DENY** | **DENY** | 승인 범위 | **DENY** | 위험집계 최소정보 |
| **WQ 전용 정보** | WQ role only | WQ role only | WQ role only | WQ 검토 권한 | WQ 전용 | 투자 PM **DENY** |

## 3. SQL SSOT + Market Factsheet + 파생 경량 LLM Wiki + Memory Dial

1. **SQLite Research Ledger (단일 진실 원천, SSOT):** `observations`, `hypotheses`, `experiments`, `eda_queries`, `knowledge_gaps`, `data_opportunities`, `exposure_events`, `lineage` 테이블에 모든 수치·6종 시행수·3필드 실패 상태·계보를 정형 기록한다.
2. **Market Factsheet (인간 검증 정본):** 거래소 수수료, 호가 단위, 경매 시각, 데이터 PIT 지연 등 객관적 사실(`DOCUMENTED_FACT`)과 미확인 잠정 수치(`provisional_assumption`: `instrument_scope`, `cost_unit`, `cost_basis`, `effective_from`, `source_type`, `account_specific`, `requires_verification` 포함)를 버전별로 관리한다. LLM 자동 쓰기 금지(PR 제안 $\to$ 인간 승인).
3. **LLM Wiki (배치 파생 지식 계층):** 상시 실행 Curator를 두지 않고, **캠페인 종료 또는 신규 소스 입수 시 배치 작업**으로 SQL Ledger와 Raw Corpus에서 파생 생성한다. 오류가 발견되면 원본 SQL/Corpus로부터 언제든 재생성할 수 있다.
   - **Wiki Write Pipeline & Lint:** `원본/개발 실험 ingest → Claim 추출(증거 수준 포함) → 중복·모순·권한·시점 검사 → 배치 commit → FTS5 인덱스 갱신`. Lint는 출처 부재, 정책 만료, 중복 근거, 사후 성공 서사, AI 추론의 사실 승격, 권한 오염을 점검한다. 실패 기록을 삭제하지 않고 상충 근거와 조건을 보존한다.

### Claim 단위 증거 수준 메타데이터 (`MUST`)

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

### Memory Dial & Scoped Context Builder 레시피

`Scoped Context Builder`는 고정 슬롯 레시피(**총 5~6개 원자, 3,000~5,000토큰 상한:** `[직접 관련 Pool A 1~2개] + [타시장 구조 유추 Pool A 1개] + [반대 증거/실패 사례 1개] + [Pool B 실무 연산자 1~2개] + [타깃 Pool C 해부도 1개]`)로 컨텍스트를 조립하며, 세션별로 기억 다이얼을 다르게 설정한다.

| 모드 | 제공되는 정보 | 목적 |
|---|---|---|
| `Fresh Explorer` | 헌장, `Pool C` 시장 사실, 데이터 스키마만 | 명시적 내부 연구 메모리로 인한 앵커링 감소 |
| `Knowledge Explorer` | `Pool A/B` 원자, 관련 원문 섹션, 반대 증거 1건 | 외부 지식 조합·아카데믹 확장·타시장 유추 |
| `Empirical Explorer` | Discovery EDA 관측표 (`Blind / Semi-blind / Context-aware`) | 데이터 기반 이상 현상 발견 |
| `Failure Researcher` | 범위 한정 실패 로그 + Symmetric Autopsy 표 | 실패 원인 분해 및 레짐/경쟁 가설 파생 |
| `Exploitation Researcher` | 동일 연구 가족의 상세 개발 결과 | `C0` $\to$ `C1/C2` 제한적 정교화 |

## 4. 데이터 구간 정책 · Frozen Evaluation Contract · Exposure Inheritance

### 4.1 데이터 구간 상태 및 Crypto 4분할 정책

| 구간 상태 | 목적 및 허용 범위 | Crypto 구체 매핑 |
|---|---|---|
| `DISCOVERY` | 자유 EDA 및 가설 생성 전용 (Confirm 통계량 포함 금지) | **2020** |
| `DEVELOPMENT` | 적응적 연구, `C0`$\to$`C1/C2` 정교화, Symmetric Autopsy | **2021~2023** |
| `INTERNAL_ROBUSTNESS_GATE` | 고정 후보 배치 평가용 강건성 필터 (직접 튜닝 금지; 기존 노출 시 독립 OOS 주장 금지) | **2024** |
| `AUDIT_PENDING` | Sprint 0 노출 감사 결과에 따라 Development 또는 역사적 평가로 분류 | **2025 ~ 동결 이전** *(과거 타 가족 열람 기록 감사 대상)* |
| **`PROSPECTIVE`** | **유일한 순수 OOS.** 전략·정책 동결 시각($t_{\text{freeze},k}$) 이후의 실시간 관측치 | **$t > t_{\text{freeze},k}$** |

*(Korea TNIC의 기존 `2013~17 / 2018~20 / 2021~25` 분할 역시 과거 노출 이력이 있으므로 신규 정책의 미관측 평가기간으로 자동 재사용하지 않는다.)*

### 4.2 Frozen Evaluation Contract (Stage 4 / Shadow 동결 13개 항목)

독립 평가 전 반드시 동결해야 할 13개 항목: ① `hypothesis_version`, ② `code_commit_hash`, ③ `spec_hash`, ④ `data_manifest & window`, ⑤ `transformation/fit_policy`, ⑥ `risk & cost_model`, ⑦ `candidate_cohort`, ⑧ `selection/PM_rules`, ⑨ `evaluation_statistics & thresholds`, ⑩ `multiplicity_policy`, ⑪ `access/release_policy`, ⑫ `evaluator_identity`, ⑬ `budget`.

### 4.3 Exposure Inheritance · 정보 역류 최소화 · 정책 재평가

- **Exposure Inheritance:** 모든 전략과 파생 가설은 `lineage` 테이블을 통해 원천 Observation, 사용한 데이터 구간, 조회한 개발/평가 결과, 참고한 Wiki 버전, 모델/정책 버전을 자동 상속한다.
- **정보 역류 최소화:** Stage 4 성과 수치와 PASS/FAIL은 연구 영역(`quant-dev`)에 비공개한다. 운영상 Shadow 목록이나 CIO의 평가 결과 기반 정책 변경($t_p$)이 연구 방향에 간접 영향을 미친 경우, **해당 정책 변경을 새 버전으로 등록하고 `Exposure Ledger`에 기록하여 $t_p$ 이전 구간으로 재평가할 때 독립 검증으로 주장하지 않는다.**

## 5. Cross-Silo Knowledge Transfer · 레거시 Guard 한계 · 운영 사고 대응

### 5.1 Cross-Silo Knowledge Transfer & IP Firewall

공개 금융 이론, 일반 수학·통계, 출처 공개 제도 지식은 `M1` 공유. 특정 사일로의 개발 결과·전략 수식·파라미터·승자 목록은 기본 격리한다. 타시장 이전 시 절차: `transfer proposal → source provenance/권한 검사 → 성과·수식 제거 → recipient scope 및 공통 데이터 노출 검사 → 추상 Mechanism Card 발행 → 신규 시장에서 별도 가설·실험`. 원천 시장의 증거를 목표 시장의 독립 통계 증거에 합산하지 않는다.

### 5.2 기존 `alpha.oos` (`ALPHA_UNSEAL`) 한계와 신규 물리 격리

기존 `crypto_research`의 `alpha.oos`는 spec lock hash를 `ALPHA_UNSEAL` 환경변수로 받아 확인하고 로그를 남기는 실수 방지 guard이며, 강한 보안 경계가 아니다. 신규 OS는 기존 레포를 임의 수정하지 않으면서, 별도 OS 유저(`quant-dev` vs `quant-eval` vs `wq-user`), 파일 마운트/퍼미션 분리, DB 파일 분리로 물리적 보안 경계를 강제한다.

### 5.3 운영상 공격·실패 대응표 (8대 시나리오)

| 상황 | 대응 절차 |
|---|---|
| 1. 봉인 데이터 접근 시도 | OS 레벨 거부(`EACCES`), Audit Event 기록, Worker 종료/격리, 영향 Lineage 조사 |
| 2. 잘못된 평가 결과 공개 | Release 즉시 중단, `Exposure Ledger` 기록, 영향 정책 및 Wiki Revision 격리 |
| 3. Wiki/외부 문서 Prompt Injection | 문서를 Untrusted Data 처리, 도구 권한·정책 Override 원천 차단 |
| 4. 라이브 웹 검색을 통한 미래 누출 시도 | 연구 워커 Egress 차단, `knowledge_gaps` 오프라인 큐로만 이관 |
| 5. WQ 자료의 자체 투자 혼입 | Zone C 물리 분리 유지, Incident 등록 및 오염 스냅샷 격리 |
| 6. 결과 로그 삭제·수정 시도 | Write 권한 분리, Append-only 저장, Artifact/Spec 해시 검증 |
| 7. 데이터·정책 변경 후 Stale Cache | Cache Key 불일치로 자동 Miss 처리, 기존 기록 보존 |
| 8. 동일 평가 기간의 반복 질의 | Evidence Budget 및 승인 검사, 해당 구간 노출 상태 갱신 |

## 6. 수용 테스트 (Governance Acceptance Tests)

- `quant-dev` OS 유저가 Zone B(Sealed/Shadow) 또는 Zone C(WQ) 경로·SQLite 파일에 접근 시 `EACCES` 거부, 라이브 외부 웹 요청 차단.
- 연구 에이전트 프롬프트 로그, FTS5 검색 인덱스, 오류 메시지에 Stage 4 / Shadow 수치가 0건 포함됨을 자동 스캔 검증.
- 외부 문서/Wiki 내 악성 지시가 도구 권한이나 정책 상태를 변경하지 못함을 검증.
- 동일 실행의 장애 재시도는 `attempt_id`만 증가하고 독립 통계 시행 수($N_{\text{unique}}$)를 중복 집계하지 않음.
````

### A.3.8 V4.1 05 §1–6: Legacy/GenomicWQB mapping·Repo·Contracts·State machine·Sandbox·Vault·로드맵
- 원 파일: `05_system_architecture_and_migration_v4_1.md` 줄 7–193 / 발췌 SHA-256 `bb6ce2d03ca988acbbae02f519e921c79914f6fe0624f1ac1f1e8695a242091a` / 지위: MIXED (A.2 참조) (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
## 1. 핵심 아키텍처 결정: Twin-Runtime + Shared Stateless Utilities

1. **공통 무상태 유틸리티 공유:** Model Gateway(라우팅·Prompt Caching·토큰 예산), Hashing, Budget Accounting, Structured Logging 등 **전략·성과 정보가 전혀 없는 순수 기술 유틸리티**만 공유한다.
2. **이중 런타임 물리 격리:**
   - **Own-Quant Runtime (`quant-dev` / `quant-eval`):** 자체 투자 4개 사일로(`Crypto`, `Korea`, `US Equity`, `FX`). SQLite Research Ledger(SSOT), Discovery Cross-EDA, 2-Tier Sandbox, Prospective Vault & Shadow.
   - **WQ Commercial Runtime (`wq-user`):** `GenomicWQB` 연동, BRAIN 수식 탐색·GA·보상 원장. 자체 투자와 DB·Wiki·캐시·상태머신·자격증명 완전 분리.

### 1.1 기존 `crypto_research` 매핑 및 기술 부채 보존

[PJH-02/crypto_research](https://github.com/PJH-02/crypto_research) `main` commit `f41d3e90d41bc3a2b6c4461df337a3cff71ebe67`의 동결을 준수하며, 기존 `registry.py`를 레거시 실행의 **단일 진실 원천(SSOT)**으로 유지하고 신규 OS는 이를 **읽기 전용 인덱스**로 동기화한다.

| 기존 구성 (`crypto_research`) | 관측 내용 | 신규 V4.1 설계 방침 |
|---|---|---|
| `src/alpha/spec.py` | YAML schema, normalized JSON SHA256, lock, review 검증 | 공통 계약에서 기존 spec 그대로 읽는 adapter 우선 |
| `src/alpha/run.py` | 정식 실험 실행 경로 | 기존 CLI wrapping + 승인된 신규 캠페인 워크스페이스 호환 계층 |
| `src/alpha/judge.py` | 가족별 시행 수와 Holm·효과 기준 | Crypto Legacy 정책 유지, 신규 OS는 `03 §3` 결정론적 Judge 사용 |
| `src/alpha/review.py` | Codex CLI 교차 검토, attest 기록 | 독립 검토 서비스 설계, 기존 승인 유지 |
| `src/alpha/registry.py` | append 성격의 run 기록 | 레거시 실행 SSOT 유지, 전사 campaign/lineage ID와 읽기 전용 동기화 |
| `src/alpha/oos.py` | `ALPHA_UNSEAL`=lock hash 확인 및 접근 기록 | 실수 방지 guard로 유지하되, 신규 OS는 별도 OS 유저·마운트로 물리 격리 |
| `src/alpha/stats/` | HAC, bootstrap, DSR, ECM, FM, multitest, calibration | 검증된 통계 코드 재사용, 프로파일별 size/power 재보정 |
| `src/alpha/data/` | PIT universe, QC, manifest, ingest, lineage, delisting | Crypto 전용 provider 유지, 공통 `MarketDataContract` 매핑 |
| `src/alpha/bt/engine.py` | 분봉, 다음 실행 open, taker fill, stop/take, 다리 그룹, funding | Crypto bar engine 유지 (공통 백테스터로 무리하게 승격 금지) |
| `src/alpha/data/paths.py` | 날짜 hard-code 및 data root identity | 신규 시장별 DataWindowPolicy 분리, 기존 Crypto 경로 변경 금지 |
| `docs/lanes.md` | research/fast (`F0~F3`) | 실행 Lane `L3`(Observable Edge)와 매핑 |
| `docs/improvement_protocol.md`, `live.py` | 운영 개선안·prospective challenger·사용자 승인 | Stage 5~6 배포 및 Champion/Challenger governance 참고 |
| `docs/lessons.md`, `incidents.md`, `ledger_v2.md` | 연구 기록·교훈·가설 | 허용된 개발 지식만 배치 파생 Wiki seed로 ingest |
| `tests/` 및 canary | invariants, calibration, pipeline, review/OOS guards | Sprint 0 baseline regression test 실행 후 기준선 확보 |

- **확인된 레거시 기술 부채 (타 사일로 전파 금지):** 비용 스키마 `spot/perp`, 고정 IS/Discovery 날짜, 1분봉/펀딩·상폐 처리·단일 Taker 모델, signed attestation 미구현, Romano–Wolf 및 maker 체결 gate 일부 수동 처리, 현재 tick snapshot의 역사적 적용 한계.

### 1.2 `GenomicWQB` 활용 및 격리 매핑

[Arcosium/GenomicWQB](https://github.com/Arcosium/GenomicWQB)의 모듈은 **WQ Commercial Runtime(`Zone C`) 내부에서만** 활용한다.

| `GenomicWQB` 구성 | V4.1 WQ 런타임 활용 방침 |
|---|---|
| `server/strategy_spec.py` (Genome/AST/typed rendering) | BRAIN 전용 수식 탐색 표현 및 타입 유효성 검증 |
| `server/research_v2.py` (Canonical ID/cache/concentration) | 탐색 중복 제거, 계보 추적, 집중도 제한 |
| `server/reward.py` (적격성 및 보상 지표 최적화) | 플랫폼 적격성 및 기대 순보상 $E[\Delta \text{Compensation}] - \text{Cost}$ 평가 |
| `server/auto_ideation.py` (Elite/실패/정향변이) | WQ 전용 개발 피드백 (자체 투자 사일로로 역류 금지) |
| `server/retrospect.py` & API/submission | 승인된 요청 및 제출 원장 기록 (자동 제출 기본 OFF) |

## 2. Repository 논리 구조 (최소화 확정)

```text
quant-research-os/
├── AGENTS.md
├── pyproject.toml
├── core/
│   ├── contracts.py           # 8대 Pydantic 계약 (3-직교축 포함)
│   ├── scheduler.py           # asyncio + bounded process worker, 재시작/장애 복구
│   ├── budget.py              # 4종 예산(Compute, Model, Search, Evidence) 강제
│   └── model_gateway.py       # 멀티 모델 라우팅, Prompt Caching, 분류/권한 검사
├── research/
│   ├── discovery/
│   │   ├── market_clock.py    # 4-시각(event/available/decision/execution) 정합성 정책
│   │   └── cross_eda.py       # 3대 공통 연산: extract_state, scan_response(2x2 포함), compare_relationship
│   ├── hypothesis/
│   │   ├── ideation.py        # 3-Pool 자유 조합, Academic 4-Axis, 4-Step 현지화, Hard/Soft Triage
│   │   └── red_team.py        # Code-to-Claim 감사, 실행 가능 반박 강제
│   ├── diagnosis/
│   │   └── autopsy.py         # 3필드 실패 판정, Symmetric Strategy Autopsy
│   └── knowledge/
│       └── retrieval.py       # SQL/FTS5, Markdown 섹션 검색, 배치 파생 Wiki, Knowledge Gap 큐
├── silos/                     # 활성 사일로만 코드 유지 (US/FX는 빈 디렉터리 금지)
│   ├── crypto/
│   ├── korea/                 # Sprint 2 활성화
│   └── worldquant/            # 독립 런타임 진입점
├── adapters/
│   ├── crypto_legacy/         # Frozen crypto_research CLI 래퍼 + Read-Only Registry Sync
│   └── genomic_wqb/           # GenomicWQB 연동 및 보상 원장
├── registry/
│   └── ledger.py              # 구역별 물리 분리 SQLite (observations, hypotheses, experiments, eda_queries, knowledge_gaps, data_opportunities, exposure, lineage)
├── evaluation/
│   ├── sandbox/               # Two-tier Execution Sandbox + Prefix-Truncation/Perturbation 감사
│   ├── statistics/            # 결정론적 Judge, HAC/Bootstrap/DSR, Cost/Latency Surface, Plateau Audit
│   └── prospective/           # Day-1 Prospective Data Vault + Frozen Shadow + Implementation Shortfall 분해기
├── policies/
│   ├── silo_backlog.yaml      # 5개 사일로 상태 (ACTIVE / STAGED / BLOCKED_DATA)
│   ├── cost_floors.yaml       # 사일로별 잠정 비용 바닥선 (provisional_assumption 태그 포함)
│   ├── regime_bank.yaml       # Track 1 공용 외생 레짐 5종 (REG-01 ~ REG-05)
│   ├── research_profiles.yaml # Multi-label 검증 프로파일 (A1~A4, L1~L4)
│   └── transmission_graphs/   # crypto.yaml, korea.yaml
├── knowledge/
│   ├── corpus/                # Markdown 분할 원문 + 메타데이터 (초기 PageIndex 트리 제거, FTS5 사용)
│   └── atoms/                 # pool_a_mechanisms/, pool_b_craft_tips/, pool_c_market_anatomy/
└── tests/
```

## 3. 8대 공통 Contracts · `SimulatorCapabilities` · Event State Machine

### 3.1 8대 Core Contracts (`core/contracts.py`)

| Contract | 핵심 필드 및 역할 |
|---|---|
| `MarketDataContract` | `instrument_id, venue, event_time, available_time, frequency, data_version, entitlement, window, currency, calendar, lineage` |
| `ObservationContract` | `obs_id, query_id, raw_vs_residual_metrics, contrast_2x2, regime_breakdown, competing_explanations, data_window` |
| `HypothesisContract` | `hypothesis_id, version, parent_ids, silo, research_profiles(multi-label), execution_lane(L1~L4), entry_mode, activation_regime, return_source, predictions, falsification, complexity_level(C0~C6)` |
| `ExperimentContract` | `experiment_id, hypothesis_id, attempt_id, spec_hash, data_manifest, code_commit, window, seed, costs, tests, trials_6metrics, policy_version, budget` |
| `StrategyContract` | `representation_discriminator(TargetPositionPolicy / OrderEventPolicy / MultiLegPolicy / BrainExpression), forecast_fn, position_fn, required_capabilities` |
| `SimulationContract` | `backend, immutable_spec, job_id, status, result_schema, observed_capabilities, idempotency_key` |
| `EvaluationContract` | `frozen_cohort_13items, policy_hash, decision_3fields, metrics, uncertainty, missing_capabilities, release_policy` |
| `KnowledgeContract` | `atom_id, pool(A/B/C), claim_type, source_locator, evidence_scope, transfer_status, contradictory_evidence, visibility` |

- **`SimulatorCapabilities` 검사:** 각 백엔드는 지원 상품, 해상도, 주문 종류, funding/dividends/borrow/roll, margin, multi-leg, fill/queue를 선언한다. 요구 조건 불충족 시 즉시 `BLOCKED_CAPABILITY` 또는 `NOT_OBSERVABLE`을 반환한다.

### 3.2 Event-Driven State Machine & 장애 복구

```mermaid
stateDiagram-v2
  [*] --> Proposed
  Proposed --> Triaged: Hard/Soft Gate + Audit Sample
  Triaged --> Rejected
  Triaged --> Deferred: BLOCKED_DATA / Data Opportunity Queue
  Triaged --> Registered
  Registered --> ApprovedLocked: Campaign Envelope Deterministic Lock
  ApprovedLocked --> Implemented: compute_forecast + signal_to_position
  Implemented --> Running
  Running --> Diagnosed
  Running --> TechnicalFailure
  TechnicalFailure --> Running: bounded retry (same spec_hash, new attempt_id)
  TechnicalFailure --> Deferred
  Diagnosed --> Rejected
  Diagnosed --> Derived: new hypothesis lineage (exposure inherited)
  Derived --> Proposed
  Diagnosed --> Registered: bounded refinement (max 2, new version)
  Diagnosed --> Frozen: Stage 3 Pass + CIO Approval
  Frozen --> IndependentEvaluation: Tier B Trusted Runner (Stage 4)
  Frozen --> Shadow: ActivateShadow = Frozen ∧ Audited ∧ Approved
  IndependentEvaluation --> Archived
  IndependentEvaluation --> Shadow: CIO Approval
  Shadow --> Canary: Operational Pass + CIO Approval
  Shadow --> Archived
  Canary --> Production: Prospective Evidence + CIO Approval
  Production --> Suspended: Kill Switch / DD Ladder / Decay
  Suspended --> Archived
```

- **이벤트 메타데이터 및 멱등성:** 모든 이벤트(`hypothesis.proposed`, `spec.locked`, `trial.finished`, `candidate.frozen`, `evaluation.completed`, `policy.changed` 등)에 `event_id, timestamp, actor_identity, silo, campaign_id, spec_hash, policy_version, visibility, causation_id, correlation_id`를 기록한다. SQLite Ledger에 `attempt_id`와 `spec_hash`를 분리 기록하여 LLM 요청 실패, OOM, 서버 재시작 시 동일 실험 재시도가 독립 통계 시행 수($N_{\text{unique}}$)에 중복 집계되지 않도록 보장한다.

## 4. Two-Tier Execution Sandbox · Performance Budget · Cache Key

Python AST 화이트리스트만으로는 보안 경계가 될 수 없으며, 1분봉 약 $8.88 \times 10^8$행 전체를 Bar-by-Bar 파이썬 콜백으로 돌리면 $O(T^2)$ 성능 절벽이 발생한다. 따라서 **신뢰 수준과 속도를 분리한 2계층 실행 구조**를 채택한다.

| 계층 | 적용 구간 | 실행 및 보안 방식 |
|---|---|---|
| **Tier A: Fast Research Execution** | Discovery / Development (Stage 0~3) | • Polars Lazy / NumPy / Numba **벡터화 고속 실행** (`compute_forecast` + `signal_to_position`)<br>• **OS 프로세스 격리** (`quant-dev`, 네트워크 차단, 읽기 전용 데이터 마운트, CPU/RAM cgroup 제한)<br>• 정적 AST 검사(구현 오류 방지) + 동적 **Prefix-Truncation & Future-Perturbation 감사** (무작위 5지점 + Rolling/리밸런싱/상폐/다중시간축 Join 경계점) |
| **Tier B: Trusted Evaluation** | Internal Gate (Stage 4) / Prospective Shadow (Stage 5) | • **검토되지 않은 임의 AI 생성 코드 실행 금지**<br>• Stage 4+ 승격 후보에 대해 간결하게 축약된 순수 함수의 **인간 CIO 코드 감사 서명(Commit Hash Pinning)** 후 별도 OS 유저(`quant-eval`) 격리 환경에서 증분/청크 리플레이 실행 |

### Performance Budget · Cache Key · Profiling

- **Resource Control (4 OCPU / 16~24GB RAM 기준):** Parquet Predicate/Projection Pushdown, 공통 피처 캐싱, **동시 Worker 수와 내부 Polars/OpenMP Thread 수 동시 제한**(Thrashing 방지), wall-clock deadline, max reasoning turns, Fail-Fast 회로 차단기.
- **Cache Key 공식:** `canonical_spec_hash + settings + code_commit + data_manifest_version + window + cost_model + simulator + policy_version + seed`. 데이터·설정·정책 변경 시 자동 Miss 처리하며, 캐시 조회 이력 역시 정보 노출(`Exposure Ledger`)로 기록한다.
- **Profiling 분해:** 실행 시간을 `data_read / feature_compute / simulator / model_call / queue_wait / review / artifact_write`로 분해 측정하고 Peak RSS·IO·Token Cost를 기록해 병목 확인 전 인프라를 과잉 확장하지 않는다.

## 5. Prospective Data Vault & 조건부 Shadow 아키텍처

- **Prospective Data Vault (Sprint 0 즉시 가동):** 후보 전략이 없어도 프로젝트 첫날부터 Crypto/Korea 실시간 시세·펀딩·거래량 데이터를 Zone B(`quant-eval`)에 Append-only로 축적한다.
- **Frozen Strategy Shadow (조건부 즉시 활성화):** 개발 일정에 묶지 않고, 다음 조건이 충족되는 즉시 가동한다.
  $$\mathrm{ActivateShadow} = \mathrm{Frozen} \land \mathrm{Audited} \land \mathrm{Approved}$$
- **Implementation Shortfall 분해기:** 동일 기간 Live Shadow PnL과 사후 Backtest Replay PnL의 차이를 $\Delta_{\text{data}} + \Delta_{\text{timing}} + \Delta_{\text{slippage}} + \Delta_{\text{carry}}$ 4개 항목으로 자동 분해해 운영 안정성(`Operational Pass`)과 알파 생존(`Prospective Evidence`)을 분리 판정한다.

## 6. 단계별 구현 로드맵 및 12개 Migration Acceptance Criteria

| 단계 | 핵심 작업 | 완료 기준 (Exit Gate) |
|---|---|---|
| **Sprint 0**<br>*(사전 실사 & Vault)* | • `crypto_research` 테스트 실행, 2024~2025+ 및 Wiki 노출 감사, 실행 시간/메모리 기준선 측정<br>• Korea 보유 데이터 PIT 실사 및 1호 데이터셋 확정<br>• **Prospective Data Vault 가동**<br>• 초기 `Pool A/B/C` 핵심 원자 20~30장 컴파일 (임진철 선배님 세션 병합본 + `다양한 알파 팁.md` + 핵심 논문) | 기존 테스트 통과, 노출 감사표, Vault 수집 로그, 초기 Atom 카드(Claim 수준 메타데이터 포함) 확보 |
| **Sprint 1**<br>*(Twin MVP & 첫 자율 캠페인)* | • **Own-Quant:** Campaign Runner, SQLite Ledger, Market Clock, Crypto Transmission Graph, Cross-EDA 3연산(`2×2` 대비 포함), 3-Pool 자유 조합 + Hard/Soft Triage(Audit Sample 포함), `Forecast/Position` 분리, Tier-A Sandbox + 자동 감사, 결정론적 Stage 0~3 Judge, Legacy Crypto 어댑터<br>• **WQ Commercial:** GenomicWQB 기반 독립 런타임 및 보상 원장 (공통 유틸 외 병렬 작업) | Crypto 레거시 Parity 100%, 합성 Null/Look-ahead 감사 통과, **인간 가설 공급 없이 Crypto 자율 캠페인 1회 완주** + WQ 1회 탐색 완주 |
| **Sprint 2**<br>*(Shadow · Korea · 경량 Wiki)* | • 최초 동결 후보 확보 시 **Frozen Shadow** + Implementation Shortfall 분해기 가동<br>• **Korea 1호 엔진** + Korea Transmission Graph + 4-Step 현지화 연결<br>• 배치형 파생 LLM Wiki, Markdown FTS5 원문 탐색, Memory Dial, `Symmetric Strategy Autopsy`, `Knowledge Gap` / `Data Opportunity` 큐<br>• 순차 Meta-Research `M01` (Text-only vs Empirical/3-Pool) 및 소규모 `Hidden Mechanism Test` | Korea 1호 자율 캠페인 완주, Shadow 무중단 해시 로그, M01 비교 리포트 |
| **Sprint 3+**<br>*(실증 기반 확장)* | • US Equity / FX PIT 데이터 확보 시 플러그인 활성화<br>• 순차 Meta-Research (`M02`~`M07`), 결정론적 포트폴리오(`Pre-Trade Signal Netting`, `Diversifier Sleeve`, `Center Book 베타 헤지`, `Pod DD Ladder & Track 2 Sizing`)<br>• Shadow Operational Pass 및 표본 축적 후 소액 Canary 별도 승인 | 실증 생존 데이터 기반 확장 |

### 12개 검수 기준 (Migration & System Acceptance Criteria)

| # | 검수 항목 | 통과 조건 |
|---|---|---|
| 1 | **Legacy Parity** | 동일 frozen spec/data/seed/code에서 legacy vs adapter 산출물 일치 |
| 2 | **Existing Freeze** | 원본 `crypto_research` `main` 및 lock/runs/registry 변경 0건 |
| 3 | **Data & Clock Contracts** | 4-시각(`event/available/decision/execution`), 통화/승수, PIT/상폐 불변조건 통과 |
| 4 | **Profile & Lane Selection** | Multi-label 프로파일 및 실행 Lane(`L1~L4`) 매핑, 미지원 기능 시 명시적 `BLOCKED_CAPABILITY` |
| 5 | **Time & Prefix Leakage** | 미래 데이터·Prefix-Truncation·Future-Perturbation 테스트 100% 적발 |
| 6 | **Reproducibility** | `experiment_id`에서 데이터/코드/정책 해시 + 저장된 LLM 응답·컨텍스트·Spec 스냅샷 복원 |
| 7 | **4-Budget Control** | Compute/Model/Search/Evidence 예산 및 Fail-Fast 회로 차단기 실제 강제 |
| 8 | **Evaluation Isolation** | Zone B/C OS 권한 거부(`EACCES`), 프롬프트·로그·FTS 인덱스 내 평가 결과 0건 유출 |
| 9 | **WQ Isolation** | Zone C 독립 DB/Wiki/세션, 자동 제출 OFF, 자체 투자 증거 혼입 0건 |
| 10 | **Idempotent Recovery** | 장애·재시작 후 상태 복구 및 `attempt_id` 분리로 중복 시행 집계 0건 |
| 11 | **Knowledge Integrity** | Claim 단위 증거 수준, 상충 근거 보존, Wiki Prompt Injection 차단 |
| 12 | **Operational Safety** | 승인 없는 실거래 주문 불가, Kill Switch 및 Shadow Shortfall 분해기 정상 작동 |
````

### A.3.9 V4.1 06 §1 4-단계 파이프라인
- 원 파일: `06_alpha_ideation_and_knowledge_engine_v4_1.md` 줄 9–21 / 발췌 SHA-256 `d9397fa1ec4d9d195b275ee4214a6c90a7253cdcc4894160b0d45ae4b3092c7b` / 지위: CATALOG (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
## 1. 연구 파이프라인 구조: 4-단계 발산·선별·현지화·검증

지식 공간에서의 자유 발산과 데이터 공간에서의 통계적 증거 소모를 분리하여, 데이터에 직접 닿지 않는 초기 단계에서 창의성과 다양성을 최대한 보존한다.

| 단계 | 수행 작업 | 데이터 접근 | 통제 및 예산 원칙 |
|---|---|---|---|
| **1. Idea Space**<br>*(자유 발산)* | `Pool A × Pool B × Pool C` 자유 조합, 강제 충돌, 빼기 연산, 아카데믹 4축 확장, 제약 역도출 초안 **30~50개** 생성 | **없음** ($I(H; D_{\text{eval}} \mid K) = 0$, 단 선행 지식 $K$의 사전학습/과거 노출 조건부) | **Wide Generation:** 지식 원자 개수 하드캡 폐지. 핵심 연구 질문은 1개로 좁히되 참조 원자 수는 토큰 예산 내에서 자유 |
| **2. Hard / Soft Triage**<br>*(무데이터 선별 + Audit Sample)* | 객관적 실행 불가만 **Hard Gate**로 탈락시키고, 나머지는 **Soft Gate**로 우선순위 배정 (**8~12개**) + **Audit Sample 1~2슬롯** 강제 포함 | **없음** | LLM 선호도 편향으로 희소한 비정형 알파(Recall)를 잃지 않도록 보류군에서 1~2슬롯 의무 통과 |
| **3. Discovery EDA & Localization**<br>*(형태 변형 및 관측)* | **Discovery 구간 전용** Cross-EDA(`2×2` 상호작용 포함), 4-축 현지화, 좌표계 변환, Classic Behavior Audit (**3~5개**) | **Discovery Split 전용** (예: Crypto 2020) | `Query Budget` + `Search-cell Budget`(`evaluated_cells`) 분리 기록. 작동 레짐 유형(`ALWAYS_ON` vs `STRESS/EVENT`)별 맞춤 기준 적용 |
| **4. Confirm / Validation**<br>*(방어 엔진 `03`)* | 확정된 소수 가설 + 경쟁 가설 + 반증 실험을 사전등록 투입 | **Dev / Gate / Prospective** | `Forecast/Position` 2-함수 분리, 결정론적 Judge 계약, 2-Tier Sandbox, Exposure Inheritance |

---
````

### A.3.10 V4.1 06 §5–7 Triage·지식 획득·공정 평가 suite·워크스루
- 원 파일: `06_alpha_ideation_and_knowledge_engine_v4_1.md` 줄 170–201 / 발췌 SHA-256 `41b357302d51d78eceaeff2d5d9bd0d26727c333bbc9a6f51d7b78f3339a6512` / 지위: MIXED (A.2 참조) (§A.2)
- 아래 블록은 원문 그대로이며 REFERENCE ONLY다. 블록 안의 제목 번호는 V4.1 원문의 번호다.

````markdown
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
````

