# 05. Architecture & Migration — Twin-Runtime Modular Monolith

## 1. 실행 구조
각 연구자의 저사양 로컬/VM에서 동일 OS 실행(기준: Oracle Tokyo ARM 4 OCPU/24GB, 로컬 WSL2 16GB; 다른 연구자 자원은 개별 실사). 중앙 서버 강제 없음. Zone A Own, B restricted evaluation, C WQ. B는 팀 공유 데이터 경계 밖. 실거래 시스템은 별도. OS/DB/credential boundaries 유지. 기존 `crypto_research` main commit `f41d3e90d41bc3a2b6c4461df337a3cff71ebe67` 기준 동결(기존 정본의 기록, 실제 checkout 확인 필요). `registry.py`가 레거시 run SSOT. CLI wrapping과 read-only sync 우선. 기존 권한/lock/OOS를 우회하지 않음. 정확한 legacy mapping/technical debt는 archive `05 §1.1`: spec/run/judge/review/registry/oos/stats/data/bt/paths/lanes/improvement/ledger/tests. GenomicWQB typed genome/AST, research_v2, reward, auto_ideation, retrospect 등은 archive `05 §1.2`대로 WQ 내부만 재사용. checkout과 테스트 먼저. **[V4.3]** Oracle ARM(aarch64)에서 polars·duckdb·pyarrow·statsmodels 설치 스모크 테스트를 Sprint 0에 포함한다.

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
이는 목표 구조이며 첫 commit에 모든 폴더를 만들지 않는다. 개인 결과 Git 교환 저장소 및 Drive artifact는 코드 repo와 분리 가능(07). portfolio/risk/execution/OMS/Zone D 개발 안 함. dashboard, 중앙 task server, vector DB 불필요. **[V4.3] EVRL 최소 생성 범위(D-03):** `core/{contracts,budget,model_gateway}.py`, `research/{cycle,observation,hypothesis}/`, `evaluation/{sandbox,statistics}/`, `adapters/{crypto_legacy,genomic_wqb}/`, `silos/{crypto,worldquant}/`, `registry/ledger.py`, `policies/`, `tests/`. 나머지 폴더는 해당 기능 활성 시 생성한다.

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

추가 versioned records: ResearchMandate, ModelManifest, SkillVersion, ExposureEvent, ResearchExport, StrategyExport, WQCheck/Reward, DataManifest. Pydantic 또는 기존 스키마 재사용. **[V4.3] MVP 스키마(D-03):** ResearchMandate, HypothesisCard(09 §3.2; Hypothesis 계약 확장), Run(=Experiment), Verdict(=Evaluation 판정 필드), ExposureEvent, DataManifest + Observation·MapCell·Lesson. WQCheck/Reward는 WQ Engine v0와 함께 Sprint 1. Strategy·Simulation·Knowledge 전체 계약, ModelManifest 상세, SkillVersion, ResearchExport, StrategyExport는 해당 기능 활성 시 추가한다. 추가 DB 서버 불필요. 모든 schema에는 version 및 migration. Null/missing과 zero를 구분. SimulatorCapabilities: 상품/해상도/주문/fill/queue/funding/dividend/borrow/roll/margin/multileg 등, 불충족 시 BLOCKED_CAPABILITY/NOT_OBSERVABLE. Market Clock은 event≤available≤decision<execution 순서를 보장, 동일 timestamp precision이면 sequence/거래 가능 시점 별도 증명. 다음 bar open이 거래 가능한 경우에만 사용.

## 4. Event state machine 및 비용 제어
Own [V4.3, 03 §6.2가 정본]: PROPOSED→TRIAGED→REGISTERED/LOCKED→IMPLEMENTED→RUNNING→DIAGNOSED→{다음 Stage RUNNING | REFINED | REJECTED | DEFERRED | SIGNAL_POOL | DORMANT_UNLOVED | INVALID | BLOCKED_* | FREEZE_PENDING}→FROZEN→HISTORICAL_GATE→{SHADOW | LIVE_PILOT}→EXPORT_ELIGIBLE→EXPORTED. Triage 종료 상태로 DUPLICATE·DEFERRED(COST)를 둔다. DERIVED는 상태가 아니라 parent를 가진 새 Card를 만드는 행위다(V4.2의 `REJECT/DEFER/DERIVED/REFINED/FROZEN` 혼합 표기를 대체). Shadow는 조건 충족 시 Stage4와 병행/직행 가능하나 사전 승인 및 필수 평가 생략 금지. TECHNICAL_FAILURE는 제한 retry(same spec, new attempt), ECONOMIC_FAIL과 구별. Derived/refined는 새로운 version/spec, parent/exposure 상속. 인간 승격은 01/03 준수. WQ는 03 별도 machine, auto submit default OFF.

Event: event_id, timestamp, actor/node, campaign, silo, spec_hash, policy_version, visibility, causation/correlation ids, attempt. SQLite transaction + idempotency key. 원본 결과 변경은 정정 event. N_unique 재시도 중복 제거하되 N_raw/비용은 기록. Cross-node exact replication은 evidence가 독립 아님을 표기. Worker concurrency 및 내부 BLAS/Polars threads 제한, model token/time caps, RSS/disk reserve, bounded queue. 초기 worker 1~2개는 가정. cache key spec+dataset content hash+code+cost+window+environment+seed+policy; cache read도 exposure. 시간 분해 data_read/feature/simulation/LLM/queue/review/artifact_write, RSS/I/O/tokens. Polars lazy/DuckDB projection/predicate pushdown, chunked Parquet. OOM은 부분 commit 금지.

## 5. Sandbox와 신뢰된 기록
Tier A controller만 허용 model gateway 호출. AI 생성 코드 실행은 별도 낮은 권한 sandbox(읽기 전용 dev 데이터, temp output만, 네트워크/secret/정책/원장 접근 거부, cgroup/resource limit). trusted ledger writer가 schema 검증 후 append. `quant-dev`와 동일 파일 write 권한 공유 금지. Tier B는 사람이 승인한 코드 hash와 trusted runner, sealed/prospective data, 외부 네트워크 차단(필요한 데이터 수집은 별도 trusted ingest). AST는 lint일 뿐 보안 경계 아님. **[V4.3] 최소 구현:** Tier A = 컨테이너 `--network none`, dev 데이터 read-only mount, tmp만 write, secret·토큰 미주입, cgroup 메모리/CPU/시간 한도, 결과는 파일로만 trusted ledger writer에 전달. Tier B = 별도 OS 사용자 + Zone B만 키를 가진 암호화 볼륨(sealed/prospective), 승인된 code hash만 실행. Full dataframe 벡터화 + 경계점 replay. event-driven 정책은 효율적인 제한 replay가 필요. 동적 Prefix-Truncation/Future-Perturbation/entry-exit 검사를 통해 미래 참조 탐지. finite tests의 적발률만 보고.

Parity: 같은 초기 상태에서 batch vs streaming, warmup/recursive indicator length, restart/checkpoint recovery, backtest vs shadow signal/action/order intent/cost/NAV. 사전 정의 tolerances 및 missing data handling. Freqtrade lookahead-analysis/recursive-analysis 참고, 전체 시스템 이식 금지. Shadow replay와 실제 가상 운용의 차이는 data/timing/execution assumption/carry 등으로 분해, residual 포함 및 비용 중복 금지. 실제 체결은 외부 시스템에서 별도 검증.

## 6. Strategy Export 최소 계약
Approved export bundle: strategy id/version, representation, immutable code/spec/hash, model/feature/data dependencies + required capabilities, runtime/env requirements, market clock/calendar, initial state/warmup/restart, target/action and order intent, multi-leg grouping/hedge/legging, cost/fill assumptions, capital/margin/leverage/maxDD/risk limits, IS/locked/historical/prospective evidence labels and metrics+uncertainty, exposure/limitations, test/parity report, policy approvals and rollback/deactivation conditions. Export 용도 `RESEARCH_REPLICATION | SHADOW_ONLY | LIVE_PILOT | LIVE_CANDIDATE` 구분([V4.3] LIVE_PILOT 요건은 03 §6.3이며 kill rule·자본 cap 필드가 필수). LIVE_CANDIDATE는 해당 승인/평가 기준 충족 필요, 실제 주문 승인은 외부 system. no API keys. 타 시스템 인터페이스는 실제 코드/계약 확인 후 adapter. 실제 시스템 확인 전 호환성 주장 금지.

## 7. Sprint 및 acceptance
**[V4.3] Sprint 계획(V4.2 Sprint 0~3+를 대체, 원문은 `10_changelog_v4_3.md` §B에 보존).** 기간은 1인·주 20–25시간·코딩 AI 사용 가정의 범위 추정이며 실측이 아니다.
- **Sprint 0 — 실사(1–2주):** Legacy checkout·테스트 baseline·frozen guard, Crypto·Korea 데이터 inventory manifest(D-02), 비용 Factsheet(비관치 포함), WQ 계정별 checks·quota·정책 snapshot과 GenomicWQB checkout, 월 예산·모델 접근(구독 CLI 약관 포함), 외부 실행 시스템의 실행 가능 시장·Export 인터페이스 확인, aarch64 스모크, Binance prospective 수집 시작(Zone B 사용자), archive 부록 A 이관. 산출: manifest와 승인된 Campaign Envelope.
- **Sprint 1 — EVRL(3–5주):** SQLite 11 테이블(09 §5), Cycle Controller, Observation Scan v0, Hypothesis Card validator, Stage 0–3 + MVS + 비관 비용, Same-spec Placebo, Sandbox Tier A, Budget throttle, static router + cli_worker transcript 캡처(07 §1), WQ Attack Engine v0(06 §8: 템플릿·constrained GA·dedupe·checks snapshot·batch approval·random-grammar arm). Exit: Own ≥2 Cycle 완주(모든 Card에 verdict 또는 사유·lesson, placebo gap 산출), WQ 1 캠페인의 eligible yield/sim·yield/$와 LLM vs random-grammar 비교 1회. 알파 성공은 exit 조건이 아니며, 유망 후보가 나오면 동결·검증을 지연하지 않는다.
- **Sprint 2 — Learning & Pilot(4–6주):** Map 전이 규칙 전체·Near-miss·SUSPECT 전파·Reopen Audit, process stats 기반 슬롯 조정 1회, Stage 4 Zone B 실행, Export bundle(SHADOW_ONLY·LIVE_PILOT), Korea 활성(실사 통과 시), skill_proposal, 동일인 독립 세션 commit-reveal pilot(07 §2), 필요한 parity/Shadow. 성과보다 비용·재현·유효 후보 수·gap 추이를 확인.
- **Sprint 3+ — Scale:** 승인된 Export/LIVE_PILOT 실적과 실수령 WQ reward로 재투자, 공동 연구자 온보딩(07 §6 합의 후), Drive 공유(D-08), 2nd provider 비교·순차 meta research, 필요 시장 확장. Portfolio/attribution/TSFM은 유효 후보 누적 후 별도 투자 연구. 실운용 개발 제외.

검수: Legacy parity/원본 변경 0; clock/PIT/universe/회계/capability tests; synthetic leakage & null/alternative regression; 4 budgets 강제; sandbox 권한 거부; Zone A/B/C 및 peer isolation; idempotent recovery; traceability of LLM/experiment/release; WQ 계정별 check/submit approval; peer export/import integrity; immutable manifest/cache invalidation; reproducible Strategy Export and no order key. 모든 검사는 아직 미실행. 기준선 테스트/성능 수치를 측정한 뒤 확정한다. **[V4.3]** 09 §6 acceptance tests와 Sprint별 exit 조건을 추가한다. 4 budgets 강제에는 throttle 규칙이 포함된다.
