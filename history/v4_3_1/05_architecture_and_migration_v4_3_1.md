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
이는 목표 구조이며 첫 commit에 모든 폴더를 만들지 않는다. 개인 결과 Git 교환 저장소 및 Drive artifact는 코드 repo와 분리 가능(07). portfolio/risk/execution/OMS/Zone D 개발 안 함. dashboard, 중앙 task server, vector DB 불필요. **[V4.3.1] EVRL 최소 생성 범위(D-03):** `core/{contracts,budget,model_gateway,prompt_compiler}.py`, `research/{cycle,observation,hypothesis}/`, `evaluation/{sandbox,statistics}/`, `adapters/{crypto_legacy,genomic_wqb}/`, `silos/{crypto,worldquant}/`, `registry/ledger.py`, `skills/{global_policy_digest.md, roles/*, common/{insight_discovery,eda_plan,eda_interpret,hypothesis_card,implement_and_debug,falsification_audit,symmetric_autopsy}.md, wq/{template,failure_diagnosis}.md}`, `policies/{observation_panels,mechanism_families,skill_manifest}.yaml`, `tests/{prompt_fixtures,...}`. 호출하지 않는 Skill은 Markdown으로만 보존한다(11 §11). 나머지 폴더는 해당 기능 활성 시 생성한다.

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

추가 versioned records: ResearchMandate, ModelManifest, SkillVersion, ExposureEvent, ResearchExport, StrategyExport, WQCheck/Reward, DataManifest. Pydantic 또는 기존 스키마 재사용. **[V4.3.1] MVP 스키마(D-03):** ResearchMandate, HypothesisCard(09 §3.2), EDARequest(09 §3.1b), Run(=Experiment), Verdict·ScopeVerdict(=Evaluation 판정 필드), ExposureEvent(+artifact_refs), DataManifest, Observation·MapCell·Lesson, PromptJob·JobResult(11 §2), BudgetReservation(01 §2). WQCheck/Reward는 WQ adapter와 함께. Strategy Risk Fingerprint(03 §6.5)·ExportRiskContract(05 §6)·StrategyExport는 첫 Export 전에, Strategy·Simulation·Knowledge 전체 계약, ModelManifest 상세, SkillVersion, ResearchExport는 해당 기능 활성 시 추가한다. 추가 DB 서버 불필요. 모든 schema에는 version 및 migration. Null/missing과 zero를 구분. SimulatorCapabilities: 상품/해상도/주문/fill/queue/funding/dividend/borrow/roll/margin/multileg 등, 불충족 시 BLOCKED_CAPABILITY/NOT_OBSERVABLE. Market Clock은 event≤available≤decision<execution 순서를 보장, 동일 timestamp precision이면 sequence/거래 가능 시점 별도 증명. 다음 bar open이 거래 가능한 경우에만 사용.

## 4. Event state machine 및 비용 제어
Own [V4.3, 03 §6.2가 정본]: PROPOSED→TRIAGED→REGISTERED/LOCKED→IMPLEMENTED→RUNNING→DIAGNOSED→{다음 Stage RUNNING | REFINED | REJECTED | DEFERRED | SIGNAL_POOL | DORMANT_UNLOVED | INVALID | BLOCKED_* | FREEZE_PENDING}→FROZEN→HISTORICAL_GATE→{SHADOW | LIVE_PILOT}→EXPORT_ELIGIBLE→EXPORTED. Triage 종료 상태로 EXACT_DUPLICATE·DEFERRED(COST_UNKNOWN)·BLOCKED_EXECUTION을 둔다. [V4.3.1] LIVE_PILOT 전이는 외부 ExportRiskContract ack가 필요하다(03 §6.3). OBSERVE-EXPLORE의 EDA sub-loop(09 §3.1b)와 job 결과 상태(11 §2.1)는 Card lifecycle과 별개다. WQ lifecycle은 03 §7·06 §8.2. DERIVED는 상태가 아니라 parent를 가진 새 Card를 만드는 행위다(V4.2의 `REJECT/DEFER/DERIVED/REFINED/FROZEN` 혼합 표기를 대체). Shadow는 조건 충족 시 Stage4와 병행/직행 가능하나 사전 승인 및 필수 평가 생략 금지. TECHNICAL_FAILURE는 제한 retry(same spec, new attempt), ECONOMIC_FAIL과 구별. Derived/refined는 새로운 version/spec, parent/exposure 상속. 인간 승격은 01/03 준수. WQ는 03 별도 machine, auto submit default OFF.

Event: event_id, timestamp, actor/node, campaign, silo, spec_hash, policy_version, visibility, causation/correlation ids, attempt. SQLite transaction + idempotency key. 원본 결과 변경은 정정 event. N_unique 재시도 중복 제거하되 N_raw/비용은 기록. Cross-node exact replication은 evidence가 독립 아님을 표기. Worker concurrency 및 내부 BLAS/Polars threads 제한, model token/time caps, RSS/disk reserve, bounded queue. 초기 worker 1~2개는 가정. cache key spec+dataset content hash+code+cost+window+environment+seed+policy; cache read도 exposure. 시간 분해 data_read/feature/simulation/LLM/queue/review/artifact_write, RSS/I/O/tokens. Polars lazy/DuckDB projection/predicate pushdown, chunked Parquet. OOM은 부분 commit 금지.

## 5. Sandbox와 신뢰된 기록
Tier A controller만 허용 model gateway 호출. AI 생성 코드 실행은 별도 낮은 권한 sandbox(읽기 전용 dev 데이터, temp output만, 네트워크/secret/정책/원장 접근 거부, cgroup/resource limit). trusted ledger writer가 schema 검증 후 append. `quant-dev`와 동일 파일 write 권한 공유 금지. Tier B는 사람이 승인한 코드 hash와 trusted runner, sealed/prospective data, 외부 네트워크 차단(필요한 데이터 수집은 별도 trusted ingest). AST는 lint일 뿐 보안 경계 아님. **[V4.3] 최소 구현:** Tier A = 컨테이너 `--network none`, dev 데이터 read-only mount, tmp만 write, secret·토큰 미주입, cgroup 메모리/CPU/시간 한도, 결과는 파일로만 trusted ledger writer에 전달. Tier B = 별도 OS 사용자 + Zone B만 키를 가진 암호화 볼륨(sealed/prospective), 승인된 code hash만 실행. Full dataframe 벡터화 + 경계점 replay. event-driven 정책은 효율적인 제한 replay가 필요. 동적 Prefix-Truncation/Future-Perturbation/entry-exit 검사를 통해 미래 참조 탐지. finite tests의 적발률만 보고.

Parity: 같은 초기 상태에서 batch vs streaming, warmup/recursive indicator length, restart/checkpoint recovery, backtest vs shadow signal/action/order intent/cost/NAV. 사전 정의 tolerances 및 missing data handling. Freqtrade lookahead-analysis/recursive-analysis 참고, 전체 시스템 이식 금지. Shadow replay와 실제 가상 운용의 차이는 data/timing/execution assumption/carry 등으로 분해, residual 포함 및 비용 중복 금지. 실제 체결은 외부 시스템에서 별도 검증.

## 6. Strategy Export 최소 계약
Approved export bundle: strategy id/version, representation, immutable code/spec/hash, model/feature/data dependencies + required capabilities, runtime/env requirements, market clock/calendar, initial state/warmup/restart, target/action and order intent, multi-leg grouping/hedge/legging, cost/fill assumptions, capital/margin/leverage/maxDD/risk limits, IS/locked/historical/prospective evidence labels and metrics+uncertainty, exposure/limitations, test/parity report, policy approvals and rollback/deactivation conditions. Export 용도 `RESEARCH_REPLICATION | SHADOW_ONLY | LIVE_PILOT | LIVE_CANDIDATE` 구분([V4.3] LIVE_PILOT 요건은 03 §6.3이며 kill rule·자본 cap 필드가 필수). **[V4.3.1] ExportRiskContract(P19, V04).** LIVE_PILOT·LIVE_CANDIDATE 목적 Export는 다음 계약을 포함하고 외부 시스템이 수용(test/ack)해야 승인한다. 수치는 사용자·외부 시스템이 정하며 연구 OS나 LLM이 정하지 않는다. 필드: 전략 버전·시장·거래 상품, 자본·레버리지·허용 손실·DD, 위험 평가 기준, 비용·슬리피지 가정, 예상 거래 빈도·보유기간, hedge·legging·margin 제약, 데이터 stale·venue failure·parity 조건, 검토 시점, 중단·재가동 권한, 외부 증거 기록·release 정책, Strategy Risk Fingerprint(03 §6.5). 손실 cap 도달 시 자동 차단과 안전한 청산·헤지는 외부 시스템 책임이며 gap·slippage로 cap을 넘을 수 있음을 계약에 적는다. 연구 목적 package 저장(RESEARCH_REPLICATION)은 별개다. 검수(외부 simulator 또는 integration fixture): kill threshold, stale data, partial leg, ack 누락 시 Export 차단, 실거래 대비 예상 비용 차이 보고, 재가동 승인 경로. 실제 외부 시스템은 미검증이다. LIVE_CANDIDATE는 해당 승인/평가 기준 충족 필요, 실제 주문 승인은 외부 system. no API keys. 타 시스템 인터페이스는 실제 코드/계약 확인 후 adapter. 실제 시스템 확인 전 호환성 주장 금지.

## 7. Sprint 및 acceptance
**[V4.3.1] 최소 구현 순서(V4.3 Sprint 계획을 대체, 원문은 `history/v4_3/` 및 `10_changelog_v4_3_1.md` Part II §B).** WQ 경로와 Own 경로는 독립 준비도를 가지며 먼저 준비된 경로부터 가동한다(D-01). 기간은 1인·주 20–25시간·코딩 AI 사용 가정의 범위 추정(미실측).

| 단계 | 내용 | 선행 | 기간(추정) | 다음 단계 조건 |
|---|---|---|---|---|
| (i) 공통 Day-1 | 예산 입력·reservation 원장(01 §2), Zone A/B/C OS 사용자·권한, append-only ledger, prospective 수집 시작(가능 시장, Zone B), Appendix A 해시 확인 | 사용자 예산·계정 | 3–7일 | 권한 거부 테스트 통과 |
| (W0) WQ 준비 | GenomicWQB checkout pin·기존 테스트, README 대비 기능 확인, **no-submit 확인 또는 batch approval gate 패치(D-16)**, 계정별 checks·quota·정책 snapshot, check 상태 파싱·fallback 표시 확인, read-only smoke | (i) | 3–7일 | 승인 없는 submit 불가 확인 |
| (W1) WQ 신규 능력 | adapter(lineage·비용·보상 원장 미러링), WQ_TEMPLATE·WQ_FAILURE_DIAGNOSIS skill, 계정별 batch approval, baseline 흐름 기록 | W0 | 1–2주 | baseline 기록 → 승인 제출 가동 가능 |
| (W2) WQ 비교 | Treatment 1·2 순차 비교(06 §8.5) | W1 | 진행형 | — |
| (O0) Own 준비 | Legacy checkout·테스트 baseline, 데이터 inventory manifest(Crypto, KR 병행), 비용 Factsheet(비관치), aarch64 스모크 | (i) | 1–2주 | 캠페인 mandate 승인 |
| (O1) EVRL | Controller, 4 Role 템플릿·Prompt/Context Compiler 최소형(11 §11), EDA sub-loop, Card validator, 등록, 기존 runner adapter, Stage 0–3 + MVS, same-spec 진단, Dev verdict·lesson·Map 최소형, Sandbox Tier A, budget reservation | O0 | 3–5주 | Own ≥2 Cycle 완주(알파 성공 불요) |
| (iii) 보호 평가 | Zone B Stage 4 runner, cohort 사전등록·release 기록(03 §5.1, 04 §4). **첫 동결 후보가 생기기 전 완료** | O1 진행 중 | 1–2주 | cohort 정책 테스트 통과 |
| (v) 첫 Export 전 | Strategy Risk Fingerprint(03 §6.5), ExportRiskContract·외부 ack(05 §6), SHADOW_ONLY → LIVE_PILOT | 외부 인터페이스 확인 | 1–2주 | 외부 ack |
| (iv) 선택 | 수동 협업(개인 Git export·paired comparison, 07 §2), 이종 모델 생성·감사, Drive(필요 시) | 권리·ACL 합의 | 필요 시 | — |
| (vi) 측정 후 | prompt·skill·GA·배분 증분 비교, full-pipeline replay(정책 변경 시), Korea 활성, 순차 meta-research | 실제 연구 기록 | 진행형 | — |

- 첫 연구의 선행조건이 아닌 것: 협업 자동화·matcher, model adapter 세트, Drive, Zone B 전체 자동화(첫 후보 전 최소형만), Portfolio·Barra·OMS·실시간 risk·중앙 netting·학습형 router·대규모 학습.
- 첫날 필요한 것: 미래 데이터 수집·격리, WQ no-submit·권한 통제.
- 유망 후보가 일찍 나오면 동결·검증을 지연하지 않는다. 이때 (iii)·(v)의 최소형이 없으면 그 후보는 FREEZE_PENDING 또는 SHADOW_ONLY에 머문다.

검수: Legacy parity/원본 변경 0; clock/PIT/universe/회계/capability tests; synthetic leakage & null/alternative regression; 4 budgets 강제; sandbox 권한 거부; Zone A/B/C 및 peer isolation; idempotent recovery; traceability of LLM/experiment/release; WQ 계정별 check/submit approval; peer export/import integrity; immutable manifest/cache invalidation; reproducible Strategy Export and no order key. 모든 검사는 아직 미실행. 기준선 테스트/성능 수치를 측정한 뒤 확정한다. **[V4.3]** 09 §6 acceptance tests와 Sprint별 exit 조건을 추가한다. 4 budgets 강제에는 throttle 규칙이 포함된다. **[V4.3.1] 추가 검수:** 09 §6; 11 §10·§13; 03 §5.1(같은 cohort의 승인 없는 후보 추가·재시도·policy change 거부, 사전등록 후보만 평가, 노출된 결과의 OOS 승격 불가); 03 §6.5·§6.6 fixture; 05 §6 ExportRiskContract fixture; 04 §5 canary 경로; 06 §8(템플릿 재사용·cache·실패 복구·계정 격리, 승인 없는 submit 불가, 공식 검사 누락·실패·PENDING·fallback 결과는 적격으로 기록되지 않음); 01 §2 예산 종류별 예약. 모든 검사는 미실행이며 정의된 경로의 검증일 뿐이다.
