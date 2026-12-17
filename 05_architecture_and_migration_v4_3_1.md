# 05. Architecture & Migration — Twin-Runtime Modular Monolith

## 1. 실행 구조
각 연구자의 저사양 로컬/VM에서 동일 OS 실행(기준: Oracle Tokyo ARM 4 OCPU/24GB, 로컬 WSL2 16GB; 다른 연구자 자원은 개별 실사). 중앙 서버 강제 없음. Zone A Own, B restricted evaluation, C WQ. B는 팀 공유 데이터 경계 밖. 실거래 시스템은 별도. OS/DB/credential boundaries 유지. 기존 `crypto_research` main commit `f41d3e90d41bc3a2b6c4461df337a3cff71ebe67` 기준 동결(기존 정본의 기록, 실제 checkout 확인 필요). `registry.py`가 레거시 run SSOT. CLI wrapping과 read-only sync 우선. 기존 권한/lock/OOS를 우회하지 않음. 정확한 legacy mapping/technical debt는 archive `05 §1.1`: spec/run/judge/review/registry/oos/stats/data/bt/paths/lanes/improvement/ledger/tests. GenomicWQB typed genome/AST, research_v2, reward, auto_ideation, retrospect 등은 archive `05 §1.2`대로 WQ 내부만 재사용. checkout과 테스트 먼저. **[V4.3]** Oracle ARM(aarch64)에서 polars·duckdb·pyarrow·statsmodels 설치 스모크 테스트를 Sprint 0에 포함한다. **[V4.3.1] GenomicWQB 현황(사용자 제공 README, 소스 미감사).** README는 typed genome, 연속 적합도(Sharpe·Fitness·Turnover·Returns·IS 통과율), elite seed, crossover, 수치·연산자·필드 변이와 실패 지표별 정향 변이, 신규성 압력·Thompson sampling, 구조·연산자·필드 lint, Playwright 병렬 시뮬레이션(동시 3), IS 8개 검사 scrape(PASS/FAIL/ERROR/PENDING), 결과 cache, auto-resume, 사용자별 chromium·DB·worker 격리, Gemini 기반 12개 후보 생성(제출 알파를 넣은 anti-correlation 프롬프트), Fernet 자격증명 저장, **임계 PASS 수 충족 시 자동 Submit**(기본 7, FAIL·ERROR 0, PENDING 허용)과 제출 후 재scrape를 기술한다. README의 디렉터리 목록(`app.py, auth.py, db.py, worker.py, wqb_browser.py, gemini_strategist.py, result_cache.py, alpha_lint.py`)은 V4.1 archive 05 §1.2의 모듈 목록(`strategy_spec.py, reward.py, research_v2.py, auto_ideation.py, retrospect.py`)과 다르다. 어느 쪽이 현행인지는 checkout pin으로 정한다. 재사용·추가 경계는 06 §8.

## 2. 최소 Repository (실제 구현되는 것만 생성)
```
quant-research-os/
  AGENTS.md
  core/{contracts,scheduler,budget,model_gateway}.py
  research/{cycle,observation,discovery,hypothesis,diagnosis,knowledge,allocation}/  # [V4.3] cycle=09 Controller, observation=09 §3.1
  skills/{common,model_adapters}/
  evaluation/{sandbox,statistics,parity,prospective}/
  adapters/{crypto_legacy,genomic_wqb}/
  silos/{crypto,worldquant}/  # Korea 등은 활성화 때 추가
  registry/ledger.py
  collaboration/{schema,ingest,export,matcher}/
  policies/
  knowledge/{corpus,atoms}/
  tests/
```
이는 목표 구조이며 첫 commit에 모든 폴더를 만들지 않는다. 개인 결과 Git 교환 저장소 및 Drive artifact는 코드 repo와 분리 가능(07). portfolio/risk/execution/OMS/Zone D 개발 안 함. dashboard, 중앙 task server, vector DB 불필요. **[V4.3.1] EVRL 최소 생성 범위(D-03):** `core/{contracts,budget,model_gateway,prompt_compiler}.py`, `research/{cycle,observation,hypothesis}/`, `evaluation/{sandbox,statistics}/`, `adapters/{crypto_legacy,genomic_wqb}/`, `silos/{crypto,worldquant}/`, `registry/ledger.py`, `skills/{global_policy_digest.md, roles/*, common/{insight_discovery,eda_plan,eda_interpret,hypothesis_card,implement_and_debug,falsification_audit,symmetric_autopsy}.md, wq/{template,failure_diagnosis}.md}`, `policies/{observation_panels,mechanism_families,skill_manifest}.yaml`, `tests/{prompt_fixtures,...}`. 호출하지 않는 Skill은 Markdown으로만 보존한다(11 §11). 나머지 폴더는 해당 기능 활성 시 생성한다. **[E1 D01·D04]** EVRL-Lite에서는 이 중 `core/{budget,prompt_compiler}`, `research/{cycle,hypothesis}`(단순 CLI), `evaluation/statistics`, `adapters/crypto_legacy`, `registry/ledger.py`, 최소 skills(`roles/*`, `common/{insight_discovery,eda_plan,eda_interpret,hypothesis_card,implement_and_debug,falsification_audit,symmetric_autopsy}`)만 먼저 만든다. `common/{open_discovery,data_opportunity,lesson_derivation}.md`는 Markdown으로 두고 슬롯 사용 시 연결한다. 문서 계층은 `policies/doc_manifest.yaml`(doc_type: ARCHIVE | ACTIVE_SPEC | RUNTIME_POLICY | PROMPT)로 구분한다(00 §7).

## 3. Contracts (기존 8개 중심 유지)
| 계약 | 필수 핵심 |
|---|---|
| MarketDataContract | instrument/venue/event_time/available_time/timezone/calendar/frequency/data_version/entitlement/currency/multiplier/lineage |
| Observation | query_id/raw/residual/contrast(if applicable)/regime/window/competing explanations |
| Hypothesis | id/version/parents/silo/profiles/entry/lane/activation_regime/return_source/predictions/falsification/complexity profile |
| Experiment | id/attempt/spec_hash/data_manifest/code/environment/seed/costs/window/trials/budget/policy/peer exposure |
| Strategy | representation discriminator + edge/action functions, state, required capabilities, costs, constraints |
| Simulation | backend/immutable spec/idempotency/status/result schema/capabilities |
| Evaluation | freeze contract/cohort/policy/decision fields/metrics/uncertainty/release |
| Knowledge | atom/pool/claim/source/evidence scope/transfer/contradictions/visibility |

추가 versioned records: ResearchMandate, ModelManifest, SkillVersion, ExposureEvent, ResearchExport, StrategyExport, WQCheck/Reward, DataManifest. Pydantic 또는 기존 스키마 재사용. **[V4.3.1] MVP 스키마(D-03):** ResearchMandate, HypothesisCard(09 §3.2), EDARequest(09 §3.1b), Run(=Experiment), Verdict·ScopeVerdict(=Evaluation 판정 필드), ExposureEvent(+artifact_refs), DataManifest, Observation·MapCell·Lesson, PromptJob·JobResult(11 §2), BudgetReservation(01 §2). WQCheck/Reward는 WQ adapter와 함께. Candidate Report(03 §6.3)는 첫 IS 통과 후보 전에, Strategy Risk Fingerprint 전체·ExportRiskContract·StrategyExport는 실운용 연동 시(초기 범위 밖, UD-03)에, Strategy·Simulation·Knowledge 전체 계약, ModelManifest 상세, SkillVersion, ResearchExport는 해당 기능 활성 시 추가한다. 추가 DB 서버 불필요. 모든 schema에는 version 및 migration. Null/missing과 zero를 구분. SimulatorCapabilities: 상품/해상도/주문/fill/queue/funding/dividend/borrow/roll/margin/multileg 등, 불충족 시 BLOCKED_CAPABILITY/NOT_OBSERVABLE. Market Clock은 event≤available≤decision<execution 순서를 보장, 동일 timestamp precision이면 sequence/거래 가능 시점 별도 증명. 다음 bar open이 거래 가능한 경우에만 사용.

## 4. Event state machine 및 비용 제어
Own [E1, 03 §6.2가 정본]: PROPOSED→TRIAGED→REGISTERED/LOCKED→IMPLEMENTED→(Stage 0–3 RUNNING)→IS_EVALUATED→FREEZE_PENDING→FROZEN→OOS_EVALUATED→LIVE_PILOT_READY→REPORTED→NEXT_RESEARCH. 종료 상태: REJECTED / INVALID / BLOCKED_* / EXACT_DUPLICATE / DEFERRED(모두 큐 없음, UD-01). Triage 분류는 09 §3.4. OBSERVE-EXPLORE의 EDA sub-loop(09 §3.1b)와 job 결과 상태(11 §2.1)는 Card lifecycle과 별개다. WQ lifecycle은 03 §7·06 §8.2. DERIVED는 상태가 아니라 parent를 가진 새 Card를 만드는 행위다. SHADOW·LIVE_PILOT·EXPORT 상태는 초기 범위 밖이다(UD-03; V4.3.1 상태열은 history/v4_3_1/). TECHNICAL_FAILURE는 제한 retry(same spec, new attempt)이며 경제적 기각과 구별한다. Derived/refined는 새로운 version/spec, parent/exposure 상속. 인간 승인은 01 §6·03 §6.2 준수. WQ는 03 별도 machine, 제출은 사용자 수동(UD-04).

Event: event_id, timestamp, actor/node, campaign, silo, spec_hash, policy_version, visibility, causation/correlation ids, attempt. SQLite transaction + idempotency key. 원본 결과 변경은 정정 event. N_unique 재시도 중복 제거하되 N_raw/비용은 기록. Cross-node exact replication은 evidence가 독립 아님을 표기. Worker concurrency 및 내부 BLAS/Polars threads 제한, model token/time caps, RSS/disk reserve, bounded queue. 초기 worker 1~2개는 가정. cache key spec+dataset content hash+code+cost+window+environment+seed+policy; cache read도 exposure. 시간 분해 data_read/feature/simulation/LLM/queue/review/artifact_write, RSS/I/O/tokens. Polars lazy/DuckDB projection/predicate pushdown, chunked Parquet. OOM은 부분 commit 금지.

## 5. Sandbox와 신뢰된 기록
Tier A controller만 허용 model gateway 호출. AI 생성 코드 실행은 별도 낮은 권한 sandbox(읽기 전용 dev 데이터, temp output만, 네트워크/secret/정책/원장 접근 거부, cgroup/resource limit). trusted ledger writer가 schema 검증 후 append. `quant-dev`와 동일 파일 write 권한 공유 금지. Tier B는 사람이 승인한 코드 hash와 trusted runner, sealed/prospective data, 외부 네트워크 차단(필요한 데이터 수집은 별도 trusted ingest). AST는 lint일 뿐 보안 경계 아님. **[V4.3] 최소 구현:** Tier A = 컨테이너 `--network none`, dev 데이터 read-only mount, tmp만 write, secret·토큰 미주입, cgroup 메모리/CPU/시간 한도, 결과는 파일로만 trusted ledger writer에 전달. Tier B = 별도 OS 사용자 + Zone B만 키를 가진 암호화 볼륨(sealed/prospective), 승인된 code hash만 실행. Full dataframe 벡터화 + 경계점 replay. event-driven 정책은 효율적인 제한 replay가 필요. 동적 Prefix-Truncation/Future-Perturbation/entry-exit 검사를 통해 미래 참조 탐지. finite tests의 적발률만 보고. **[E1 P0-05] Tier B 신뢰 경계.** 동결 코드의 hash는 변경 여부만 확인하며 안전성이나 평가 독립성을 보장하지 않는다. Tier B에서도 AI 생성 전략 코드를 신뢰하지 않는다. 기능을 나눈다: **Strategy Code**(승인된 입력에서 신호·거래 행동 산출) / **Trusted Simulation Runner**(데이터 시점, 체결, 비용, 계좌 회계) / **Trusted Judge**(사전등록 기준 평가) / **Release Filter**(승인된 평가 정보만 반환). 평가 구간 원본 데이터, 임의 로그, 오류 메시지, artifact, 네트워크, cache, 실행 시간 등을 통한 정보 역류를 고려해, 가능한 경우 전략 코드에는 승인된 Data View 또는 시점별 입력만 주고 로그·오류는 Release Filter를 거친다. 초기 구현은 기존 runner와 sandbox를 최대한 쓴다. 모든 부채널을 제거했다고 주장하지 않는다. 구현 시점: 보호 평가(OOS)를 실제로 활성화하기 전(05 §7 O2). 초기 Dev 연구의 선행조건이 아니다.

Parity: 같은 초기 상태에서 batch vs streaming, warmup/recursive indicator length, restart/checkpoint recovery, backtest vs shadow signal/action/order intent/cost/NAV. 사전 정의 tolerances 및 missing data handling. Freqtrade lookahead-analysis/recursive-analysis 참고, 전체 시스템 이식 금지. Shadow replay와 실제 가상 운용의 차이는 data/timing/execution assumption/carry 등으로 분해, residual 포함 및 비용 중복 금지. 실제 체결은 외부 시스템에서 별도 검증. [E1 UD-03] backtest vs shadow parity는 실운용 연동 시의 항목이다. 초기에는 가능한 경우 batch vs streaming·warmup 재현 결과를 Candidate Report에 넣는다.

## 6. Strategy Export 최소 계약 — [E1] 참고 계약(초기 범위 밖)
**[E1 UD-03]** 초기 연구 OS는 적격 후보를 Candidate Report(03 §6.3)로 사용자에게 보고하고 끝난다. 아래 Export bundle·용도 구분·ExportRiskContract는 실운용 시스템과 연동할 때 쓸 참고 계약이며 최초 연구 가동의 선행조건이 아니다. Candidate Report에는 bundle 항목 중 코드·spec hash·의존성·비용 가정·IS/OOS 결과·위험 정보가 이미 들어 있다.

Approved export bundle: strategy id/version, representation, immutable code/spec/hash, model/feature/data dependencies + required capabilities, runtime/env requirements, market clock/calendar, initial state/warmup/restart, target/action and order intent, multi-leg grouping/hedge/legging, cost/fill assumptions, capital/margin/leverage/maxDD/risk limits, IS/locked/historical/prospective evidence labels and metrics+uncertainty, exposure/limitations, test/parity report, policy approvals and rollback/deactivation conditions. Export 용도 `RESEARCH_REPLICATION | SHADOW_ONLY | LIVE_PILOT | LIVE_CANDIDATE` 구분([V4.3] LIVE_PILOT 요건은 03 §6.3이며 kill rule·자본 cap 필드가 필수). **[V4.3.1] ExportRiskContract(P19, V04).** LIVE_PILOT·LIVE_CANDIDATE 목적 Export는 다음 계약을 포함하고 외부 시스템이 수용(test/ack)해야 승인한다. 수치는 사용자·외부 시스템이 정하며 연구 OS나 LLM이 정하지 않는다. 필드: 전략 버전·시장·거래 상품, 자본·레버리지·허용 손실·DD, 위험 평가 기준, 비용·슬리피지 가정, 예상 거래 빈도·보유기간, hedge·legging·margin 제약, 데이터 stale·venue failure·parity 조건, 검토 시점, 중단·재가동 권한, 외부 증거 기록·release 정책, Strategy Risk Fingerprint(03 §6.5). 손실 cap 도달 시 자동 차단과 안전한 청산·헤지는 외부 시스템 책임이며 gap·slippage로 cap을 넘을 수 있음을 계약에 적는다. 연구 목적 package 저장(RESEARCH_REPLICATION)은 별개다. 검수(외부 simulator 또는 integration fixture): kill threshold, stale data, partial leg, ack 누락 시 Export 차단, 실거래 대비 예상 비용 차이 보고, 재가동 승인 경로. 실제 외부 시스템은 미검증이다. LIVE_CANDIDATE는 해당 승인/평가 기준 충족 필요, 실제 주문 승인은 외부 system. no API keys. 타 시스템 인터페이스는 실제 코드/계약 확인 후 adapter. 실제 시스템 확인 전 호환성 주장 금지.

## 7. Sprint 및 acceptance
**[V4.3.1-E1] 최소 구현 순서 (D01; V4.3.1 표를 대체, 원문은 `history/v4_3_1/`).** WQ와 Own은 독립 준비도를 가지며 준비된 경로부터 가동하고 서로 기다리지 않는다. 기간은 1인·주 20–25시간·코딩 AI 사용 가정의 범위 추정이며 실측이 아니다. 실제 레포·데이터·운영 환경은 확인하지 않았으므로 구현 가능성을 검증했다고 주장하지 않는다.

### 7.1 공통 Day-1 (3–7일)
예산 입력과 연구자 로컬 예약 원장(01 §2), Zone A/B/C OS 사용자·권한, append-only ledger, prospective 수집 시작(가능 시장, Zone B), Appendix A 해시 확인, 문서 계층 manifest(D04). 통과 조건: 권한 거부 테스트.

### 7.2 WQ 경로
| 단계 | 내용 | 선행 | 기간(추정) | 다음 단계 조건 |
|---|---|---|---|---|
| W0 실사 | 실제 repository checkout·버전 고정, 기존 기능 확인, **자동 제출 기능 비활성화 또는 호출 경로 제거(D-16)**, 계정별 공식 검사와 결과 기록 방식 확인, 실제 동시성·quota·비용 확인 | 7.1 | 3–7일 | 연구 OS 경로에서 제출 불가 확인 |
| **W0.5 Baseline 가동** | 기존 GenomicWQB 연구 방식 실행, SUBMITTABLE 발견 시 사용자 보고(03 §7), 비용·시행 수·알파·검사 결과 기록, 사용자 수동 제출과 SUBMITTED 수동 기록 | W0 | 즉시. **W1 완성을 기다리지 않음** | — |
| W1 신규 능력 | knowledge-driven template seeding, WQ Role·Task prompt(11 §7), 실패 학습, 최소 adapter(원장 미러링), 공동 연구 결과 활용 | W0.5와 병행 | 1–2주 | — |
| W2 증분 비교 | 기존 GenomicWQB 대비 효과(06 §8.5): 비교 가능한 sim budget, cost per submittable alpha, family 다양성, 실수령 보상 대비 연구 비용 | W1 | 진행형 | — |

- 자동 제출이 실제로 차단되었음이 확인되기 전에는 W0.5를 활성화하지 않는다.

### 7.3 Own 경로
| 단계 | 내용 | 선행 | 기간(추정) | 다음 단계 조건 |
|---|---|---|---|---|
| O0 준비 | Legacy checkout·테스트 baseline, 데이터 inventory manifest(Crypto, KR 병행), 실행 방식별 비용 Factsheet, aarch64 스모크 | 7.1 | 1–2주 | 캠페인 mandate 승인 |
| **O1 EVRL-Lite** | 아래 표의 Lite 열 | O0 | 2–4주 | Own ≥2 Cycle 완주(알파 성공 불요) |
| O2 보호 평가 최소형 | 로컬 Zone B Trusted Simulation Runner·Judge·Release Filter(05 §5), cohort 사전등록·release 기록(03 §5.1, 04 §4). **첫 OOS 평가 전 완료**, Dev 연구를 지연시키지 않음 | O1 진행 중 | 1–2주 | cohort 정책 테스트 통과 |
| O3 Full EVRL | 아래 표의 Full 열, Korea 활성, 순차 meta-research | 실제 연구 기록 | 진행형 | — |

| 기능 | EVRL-Lite | Full EVRL |
|---|---|---|
| 연구 질문 및 가설 생성 | 필수 | 확장 |
| Role Prompt | 최소 구현(4 Role + 핵심 skill) | 확장 |
| 단계적 EDA | 제한된 기본 기능(09 §3.1b 상한) | 자동화 |
| 기존 Backtest Engine 호출 | 필수 | 유지 |
| 데이터·비용·회계 검증 | 필수 | 유지 |
| IS/OOS 평가 | 실제 가용 증거 범위에서 수행(evidence_class 기록) | 확장 |
| 연구 Ledger | 최소 필수 기록(09 §5) | 상세 자동화 |
| Autopsy | 기본 분석 | 구조화 및 파생 |
| Research Map | 태그·검색 | 자동 갱신 |
| Slot Allocation | 고정(09 §3.3) | 제한적 적응 |
| Procedural Retrospective | 수동 또는 배치 | 자동 제안 |
| Multi-Model | 수동 배치 가능 | Adapter 및 평가 |
| 공동 연구 | 파일 교환 | 자동 Import·Matching |
| 전략 전달 | 적격 후보 보고(Candidate Report) | 필요 시 향후 연동 |

- EVRL-Lite는 연구 조율의 일부를 수동 또는 단순 CLI로 시작할 수 있다. 데이터 누출·비용 누락·백테스트 회계 오류·시행 횟수 누락을 허용하는 방향으로 검증 기준을 낮추지 않는다.
- EVRL-Lite는 개발 초기의 축소이지 AI 자율 연구 목표의 폐기가 아니다. 연구가 가동되면 인간의 중간 개입을 줄이고 Autopilot 루프로 확장한다.

### 7.4 선택·유예
- 선택: 수동 협업(개인 Git export·paired comparison, 07 §2), 이종 모델 수동 배치, Drive(필요 시).
- **최초 성과 이후로 유예**(삭제 아님, 근거·설계 기록 보존): 중앙 Evaluation Authority, 전역 Evidence Budget 예약, 복잡한 Portfolio Optimizer, 중앙 Netting Engine, 실시간 Risk Controller, 자동 실운용 배포, 실제 LIVE_PILOT 실행 및 상태 추적, WQ 자동 제출 및 제출 승인 시스템, 학습형 Model Router, 자동 Prompt Optimization, 대규모 Synthetic Market Simulator, 대규모 불확실 후보 보존 및 재활성화 시스템, 중앙 분산 연산 인프라.
- 첫날 필요한 것: 미래 데이터 수집·격리, WQ 제출 경로 차단·권한 통제.
- 유망 후보가 일찍 나오면 동결·검증을 지연하지 않는다. O2 최소형이 없으면 그 후보는 FREEZE_PENDING에 머문다.

### 7.5 검수 (acceptance)
검수: Legacy parity/원본 변경 0; clock/PIT/universe/회계/capability tests; synthetic leakage & null/alternative regression; 4 budgets 강제; sandbox 권한 거부; Zone A/B/C 및 peer isolation; idempotent recovery; traceability of LLM/experiment/release; WQ 계정별 check 기록과 연구 OS 제출 경로 부재; peer export/import integrity; immutable manifest/cache invalidation; reproducible Candidate Report and no order key. 모든 검사는 아직 미실행. 기준선 테스트/성능 수치를 측정한 뒤 확정한다. **[V4.3]** 09 §6 acceptance tests와 Sprint별 exit 조건을 추가한다. 4 budgets 강제에는 throttle 규칙이 포함된다. **[V4.3.1] 추가 검수:** 09 §6; 11 §10·§13; 03 §5.1(같은 cohort의 승인 없는 후보 추가·재시도·policy change 거부, 사전등록 후보만 평가, 노출된 결과의 OOS 승격 불가); (실운용 연동 시) 03 §6.5·§6.6, 05 §6 fixture; 04 §5 canary 경로; 06 §8(템플릿 재사용·cache·실패 복구·계정 격리, 연구 OS의 어떤 경로에서도 submit 불가, 공식 검사 누락·실패·PENDING·ERROR·fallback 결과는 SUBMITTABLE로 기록되지 않음, 수동 SUBMITTED 기록이 append-only); 01 §2 예산 종류별 예약. 모든 검사는 미실행이며 정의된 경로의 검증일 뿐이다. **[E1] 추가 검수:** 03 §6.1(경제적 기각 INCONCLUSIVE+REJECT와 REFUTED 기준 구분), 03 §6.2(LIVE_PILOT_READY 이후 자동 상태 없음, evidence_class 기록), 03 §5.1(새 cohort_id가 노출 구간 재검증을 독립 증거로 만들지 않음), 05 §5 Release Filter, 01 §2 예약·해제·정산 규칙, 09 §6 [P0-07]·[P1-02]·[UD-01], 11 §13 attack capability fixture.
