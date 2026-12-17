# 05. System Architecture and Migration — Twin-Runtime · Two-Tier Sandbox · 구현 로드맵 (V4.1)

- 버전: V4.1-final-canonical | 기준일: 2026-12-15
- 전제: 설계 정본 확정 단계. 신규 Repository 생성, 기존 GitHub 파일 변경, BRAIN 제출, 실제 백테스트 실행은 수행하지 않았다.
- 목표: 16~24GB RAM / 4 OCPU 개인 환경에서 1인 개발자가 유지보수할 수 있는 최소 복잡도의 **Twin-Runtime Modular Monolith**를 구축하되, 평가 무결성과 5개 사일로 확장성을 확보한다.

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