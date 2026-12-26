# 01. 최신 설계 (Architecture — V4.3.1-E1)

> 기준일: 2026-12-25 (`main` 32/32 태스크 완료 + Astra 적대적 리뷰 P0/P1 하드닝 및 Full EVRL/Zone B 통합 완료)
> 이전 상세 설계 정본(`00`~`11`), Phase/Task 계획(`plans/`), 리뷰 이력(`reviews/`)은 모두 Git 이력(`b0e3cf0`)에 보존되어 있습니다.

---

## 1. 전체 시스템 구조 (3개 권한 Zone + 외부 고정 자산)

본 시스템은 **권한이 분리된 3개의 로컬 Zone**과 **읽기 전용 외부 고정 저장소 2개**로 구성됩니다. 코드 저장소(`LLM_Quant_research`)는 팀원과 공유하는 순수 소스·정책·스킬 저장소이며, Zone B·C의 원장·비밀키·데이터는 OS 계정 및 NTFS ACL로 격리된 `C:/QuantResearchOS/zones` 아래에 둡니다. Own 연구(Zone A) 원장은 일반 셸에서 쓰는 저장소의 `local/`에 둡니다. 이 구성은 **프로그램을 나눌 뿐 사람을 나누지 않습니다**: 관리자 권한이 있는 같은 사용자는 모든 Zone을 열 수 있습니다. 실행 순서는 `docs/03`의 Own 절차를 따릅니다. Zone B의 OOS 평가용 봉인 디렉토리는 `zone_b/sealed_vault`입니다.

```mermaid
flowchart TB
  H["Human Research Director<br/>예산·정책·Ed25519 동결 승인·수동 BRAIN 제출"]

  subgraph GW["공통 기반 (src/core / src/registry / policies)"]
    MG["Model Gateway<br/>구독 CLI 전용: agy · claude · codex<br/>유료 API 키 제거 · 쿼터 서킷브레이커"]
    PC["Prompt / Context Compiler<br/>6계층 프롬프트 · SHA-256 핀 · provenance"]
    LED[("Append-Only SQLite Ledger<br/>BEFORE UPDATE/DELETE 트리거 차단")]
    BUD["Budget Manager<br/>일 호출 수 · 세션 시간 예약/해제/정산"]
  end

  subgraph ZA["Zone A — Own 연구 (quant_dev)"]
    CYC["EVRL Cycle Controller<br/>ORIENT → UPDATE · Full EVRL"]
    OBS["Fixed Monitoring + Bounded EDA"]
    HYP["Hypothesis Card · Triage · Spec Lock"]
    SBX["Docker Tier A Sandbox<br/>--network none · read-only · 3g/2cpu"]
    JDG["Own Judge Stage 0–3<br/>NAV 회계 · 비관 비용 · HAC · Placebo · MVS"]
    KN["Knowledge FTS5 · Lessons · Research Map"]
  end

  subgraph ZB["Zone B — 보호 평가 (quant_eval)"]
    TR["Trusted Simulation Runner"]
    TJ["Trusted Judge"]
    RF["Release Filter"]
  end

  subgraph ZC["Zone C — WQ 전용 (wq_user)"]
    NS["NoSubmitWqbClient<br/>HTTP·메서드·AST 제출 물리 차단"]
    W05["W0.5 0-LLM GA Baseline"]
    W1["W1 공개 문헌 시딩 · 실패 진단"]
    W2["W2 GA vs LLM 비교 벤치마크"]
    WJ["2계층 Judge<br/>다계정 METRIC_CHECKED → RC 전용 SUBMITTABLE"]
  end

  CR[("crypto_research<br/>read-only pin 59e13d6")]
  GW_REPO[("GenomicWQB<br/>순수 모듈만 import · pin 2f57dd2")]

  H --> CYC
  CYC --> OBS --> HYP --> SBX --> JDG --> KN --> CYC
  CYC -. LLM 호출 .-> MG
  MG --- PC
  CYC --> LED
  CYC --> BUD
  CR -->|"src/adapters/crypto_legacy"| OBS
  CR -->|"alpha.bt · alpha.stats"| JDG
  JDG -->|"IS 통과 후보 · 인간 Ed25519 동결 승인"| TR --> TJ --> RF
  RF -->|"허용된 집계 정보만"| KN
  RF --> REP1["Candidate Report<br/>LIVE_PILOT_READY"]
  GW_REPO -->|"src/adapters/genomic_wqb"| NS
  NS --> W05 --> WJ
  W1 --> WJ
  W2 --> WJ
  W1 -. LLM 호출 .-> MG
  WJ --> REP2["SUBMITTABLE Report"]
  REP1 --> H
  REP2 -->|"사용자 수동 제출"| H
```

---

## 2. Own Research 파이프라인 (EVRL 11단계 + Full EVRL)

```mermaid
flowchart LR
  O1["1 ORIENT<br/>Map·Lesson·예산 → cycle_plan"] --> O2["2 OBSERVE-FIXED<br/>결정론 패널"]
  O2 --> O3["3 OBSERVE-EXPLORE<br/>EDA_PLAN → 승인 runner → EDA_INTERPRET"]
  O3 --> G["4 GENERATE<br/>Hypothesis Card (LLM)"]
  G --> T["5 TRIAGE<br/>HARD_BLOCK / READY / PROBE /<br/>REPLICATION / DEFERRED"]
  T --> R["6 REGISTER<br/>spec_hash lock"]
  R --> I["7 IMPLEMENT<br/>Docker Tier A Sandbox"]
  I --> TS["8 TEST (IS)<br/>Stage 0–3 · MVS · same-spec placebo<br/>+ FALSIFICATION_AUDIT"]
  TS --> A["9 AUTOPSY<br/>교차 계열 Reviewer → Lesson"]
  A --> U["10 UPDATE<br/>Map · scope_verdict · process stats"]
  U --> O1
  TS -->|"IS 통과 후보만"| F["11 FREEZE → Zone B OOS → REPORT"]
```

- **구간·비용 기준 (Own Crypto Campaign 1)**:
  - `Discovery`: `2020-01-01 ~ 2021-12-31` (2020년 저유동 경고 태그 부여)
  - `IS`: `2022-01-01 ~ 2024-12-31`
  - `OOS`: `2025-01-01 ~` (Zone B 격리; Zone A 경로 및 `crypto_research/data/sealed` 접근 차단)
  - Stage 3 기본 비관 비용: `perp:stress/robust_1` (왕복 수수료 10bp + 2틱 슬리피지). `0% fee`는 참고 열로만 병기.
- **Full EVRL (`--mode full`)이 지금 하는 일**: Full 프롬프트를 쓰고 절차 교훈(`IMPL_DEFECT`)을 동기화합니다. 나머지는 `lite`와 같습니다.
  - **부품만 있고 연결되지 않은 것**: 적응형 슬롯(`cycle/adaptive_slots.py`), 재개방 감사(`cycle/reopen_audit.py`), 프로세스 통계(`cycle/process_stats.py`). 사이클은 고정 슬롯을 씁니다.
- **한 사이클이 다음 사이클에 넘기는 것** (`lite`·`full` 공통, 같은 원장을 계속 쓸 때):
  - **교훈**: `R06` 슬롯이 최대 3개를 받습니다. 시장에 대한 교훈이 먼저이고, 남는 자리에 `EVIDENCE_GAP`·`DATA_GAP`이 들어갑니다. `IMPL_DEFECT`는 여기가 아니라 서명이 필요한 스킬 개선(절차 회고)으로 갑니다.
  - **연구 지도**: 사이클이 끝나면 `map/research_map.py`가 판정을 지도에 씁니다. 한 번도 시도하지 않은 승인 계열은 `UNEXPLORED`로 `RANDOM` 슬롯에 들어갑니다. 봉으로 시험할 수 없는 펀딩 캐리는 제외합니다.
  - **비슷한 가설 거르기**: 신호 방향(`map_cell.signal`)과 비교 방식(`map_cell.compare`)이 같고 `lookback_bars`·`horizon_bars`가 모두 2배 이내인 카드는 `NEAR_DUPLICATE`로 실행하지 않습니다(`hypothesis/similarity.py`). 같은 뿌리의 개선판과 재현 선언은 예외입니다. 글로는 달라 보여도 IS 일간 순수익의 상관이 0.9 이상이면 `BEHAVIORAL_OVERLAP`으로 기록되어 지도에 `CROWDED`로 반영됩니다.
  - **시도 횟수**: 3단계 판정은 그때까지 등록된 카드 수만큼의 행운을 뺀 Sharpe(Deflated Sharpe, `statistics/selection_bias.py`)를 요구합니다. 확률이 `selection_confidence`(0.80)에 못 미치면 통과하지 못합니다.
  - `reopen-audit`은 지금 항상 대상이 없습니다. `REFUTED` 판정에는 사전 등록된 반증 한계가 필요한데 이를 계산하는 코드가 없기 때문입니다. 명령 출력의 `reason`이 이유를 알려 줍니다.
- **진단·동결·평가 모듈**:
  - `src/research/diagnosis/`: OOS 격리 절차 회고(`retrospective.py`), `IMPL_DEFECT` 핸드오프(`procedural_handoff.py`), 단일 파일 무-퍼즈 패치(`skill_patch.py`), Ed25519 서명 기반 스킬 승인/롤백 및 원장 마이그레이션(`skill_authorization.py`, `skill_lifecycle.py`, `002_skill_proposals_append_only.sql`).
  - `src/evaluation/freeze.py` + `src/evaluation/zone_b/`: Ed25519 동결 승인, `TrustedRunner`, `TrustedJudge`, `ReleaseFilter`, 서명 핸드오프, `Candidate Report`.
  - `src/evaluation/synthetic/full_pipeline_replay.py`: 합성 DGP 기반 전체 파이프라인 재현 및 회귀 픽스처 검증.

---

## 3. WorldQuant BRAIN 파이프라인 (Zone C)

- **물리적 무제출 가드 (`src/adapters/genomic_wqb/nosubmit_client.py`)**:
  - `module_guard.py`가 `GenomicWQB`의 순수 lint/canonicalisation 모듈만 허용(`server/{app,worker,submit_push,superalpha}.py` 등 import 금지).
  - `NoSubmitWqbClient`와 `SafeWqbSessionFacade`가 메서드·HTTP 세션·URL 정규화 계층 모두에서 `/alphas/*/submit` 경로를 차단합니다.
- **2계층 계정 라우팅 (`src/silos/worldquant/account_router.py`, `judge.py`)**:
  - 1차 시뮬레이션 및 핵심 지표(`METRIC_CHECKED`): 다계정 풀(`standard` + `research_consultant`).
  - 2차 공식 검사·상관 검증(`SUBMISSION_CHECKED` ~ `SUBMITTABLE`): `research_consultant` 계정 전용.
  - `PENDING`/`ERROR`/미확인/summary fallback 응답은 절대 `SUBMITTABLE`로 승격하지 않습니다.
  - 필수 검사 이름은 `policies/wq_required_checks.yaml`에 있습니다. 실제 응답을 확인한 USA/TOP3000/delay 1만 등록되어 있고, 다른 지역, universe, delay는 `SUBMITTABLE`이 될 수 없습니다. `LOW_2Y_SHARPE`와 `IS_LADDER_SHARPE`는 정확히 하나만 있고 `PASS`여야 합니다. 정보용 검사는 두 번 나올 수 있으며, 모든 항목을 남기고 가장 나쁜 결과로 판정합니다. 다른 검사가 두 번 나오면 확인되지 않은 응답입니다. 어떤 증거가 더 필요한지도 이 파일에 적혀 있습니다.
- **모듈 구성 (`src/silos/worldquant/` 및 `src/adapters/genomic_wqb/`)**:
  - `cli.py`: Zone C 통합 실행 CLI (`status`, `login`, `check`, `correlation`, `recover`, `catalog`, `w05`, `evolve`, `w1`, `w2` — 무제출·Zone C 경계 강제).
  - `check_response.py`: `/check` 응답을 한 번에 검증하고, 애매하면 이유와 함께 거부합니다. `judge.py`는 검증된 결과만 보고 판정합니다.
  - `catalog_collect.py`: 계정에서 쓸 수 있는 연산자, 데이터 필드, 시뮬레이션 설정값 수집(`catalog.py` 형식).
  - `sim_settings.py`: 시뮬레이션 설정의 이름, 형식, 기본값, BRAIN이 허용하는 값. 모르는 이름과 허용되지 않은 값은 보내기 전에 거절합니다.
  - `headless_runner.py`, `sim_slots.py`: 스레드 하나로 시뮬레이션 여러 개를 번갈아 확인합니다. 동시 상한은 `policies/wq_accounts.yaml`의 `max_concurrent_sims`이고, HTTP 429를 받으면 BRAIN이 받아 준 수로 낮췄다가 나중에 다시 올려 봅니다.
  - `w05_baseline.py`: 0-LLM GA 베이스라인(W2 비교의 대조군이므로 탐색 방식을 바꾸지 않음).
  - `reports.py`: `w05`와 `evolve`의 후보 보고서 이름·형식, campaign과 실행 방식(live/offline) 확인.
  - `grammar.py`, `evolve_policy.py`, `evolve.py`: 수집한 카탈로그만으로 수식을 만드는 가설 기반 다양성 탐색. 설계 이유와 한계, 실행법은 `02_DESIGN_INTENT.md` 4절.
  - `w1_seeder.py`: 공개 문헌(Pool A)만 허용하는 지식 시딩 및 실패 진단.
  - `w2_benchmark.py`: GA vs LLM 비교 벤치마크.
  - `manual_submit_cli.py`: 사용자가 BRAIN UI에서 수동 제출한 뒤 Zone C 원장에 기록하는 CLI.
  - `adapters/genomic_wqb/vault.py`: Zone C Fernet 자격증명 볼트 CLI (`init-key`, `add-account`, `list-accounts`, `verify` — argv 비밀번호 금지).

---

## 4. 디렉토리 및 모듈 맵

| 경로 | 역할 |
|---|---|
| `src/` | 런타임 Python 패키지 및 패키지 데이터 |
| `src/core/` | 공통 계약(`contracts.py`), 스키마(`schemas.py`), 예외(`exceptions.py`), 예산(`budget.py`), 구독 CLI 어댑터(`cli_adapters.py`), 모델 게이트웨이(`model_gateway.py`), 6계층 프롬프트·컨텍스트 컴파일러(`prompt_compiler.py`, `context_compiler.py`), 파일 락(`file_lock.py`), RAM별 메모리 모드(`host_memory.py`), Zone 경계(`zones.py`) |
| `src/registry/` | Append-only SQLite 원장(`ledger.py`) 및 스키마 마이그레이션(`migrations/001_init.sql`, `002_skill_proposals_append_only.sql`, `003_eda_append_only.sql`, `004_cohorts_append_only.sql`) |
| `src/adapters/` | `crypto_legacy/` (읽기 전용 데이터 브리지, O0 인벤토리, 기존 노출 임포터), `genomic_wqb/` (no-submit 가드, 모듈 허용목록, Fernet 볼트, headless runner) |
| `src/research/` | `knowledge/` (FTS5 + 원자 로더 + 자동 시딩 `seed_default_atoms()`), `observation/` (고정 패널 `observation_kind`/`secondary_cells`, Bounded EDA), `hypothesis/` (카드 검증, triage 우선순위 완화, 행동 중복 `behavioral_overlap.py`, spec lock), `map/` (Research Map), `cycle/` (Controller, 구간 분할 실행 `pieces.py`, Autopsy, Full EVRL + Zone B 통합 CLI), `diagnosis/` (절차 회고, 스킬 패치/서명/라이프사이클) |
| `src/evaluation/` | `sandbox/` (Docker Tier A 이미지·러너·누수 점검), `simulator.py` (IS/OOS 통합 `A1`/`A3` + funding 시뮬레이터), `funding_coverage.py` (빠진 펀딩 정산 검사, 두 Zone 공용), `statistics/` (`mvs.py` `CheckStatus`, `walk_forward.py`, `sample_sufficiency.py`, `bootstrap.py`, `hac_ablation.py`, `cost_models.py` 1.5x/2.0x·`cost_margin`, `nav_accounting.py`, `same_spec_placebo.py`), `own_judge.py` (`required_checks` 게이팅), `cohort.py`, `exposure.py`, `freeze.py`, `freeze_trust.py` (`evidence_grade` H/P), `candidate_report.py`, `zone_b/` (CSPRNG 컷 무작위화·노출 원장 고정·`A1`/`A3` 실행), `synthetic/` |
| `src/silos/` | `crypto/factsheet.yaml`, `worldquant/` (2계층 Judge·라우터·W0.5/W1/W2·수동 제출 CLI), `korea/` (PIT 감사·활성화 대기) |
| `src/collaboration/` | `schema/` (Export/Import 스키마), `export/` (commit-reveal), `ingest/` (검증·격리·매처), `storage/` (Windows rclone Drive 클라이언트·SSD 캐시·Zone B 원격 백업 — 실연동 보류) |
| `strategies/` | `research.backtest`로 돌리는 전략 파일. 파일 하나에 함수 `compute_forecast` 하나 |
| `skills/` | 런타임 프롬프트 템플릿(20개 `.md`, `policies/skill_manifest.yaml`로 SHA-256 고정 — 위치 변경 금지) |
| `policies/` | 런타임 정책 YAML (`model_routing.yaml`, `zones.yaml`, `doc_manifest.yaml`, `trust_anchors.yaml`, `wq_accounts.yaml`, `peer_acl.yaml`, `silo_backlog.yaml`, `drive_storage.yaml`, `mandates/*.yaml` 등) |
| `knowledge/` | Pool A/B/C 지식 원자(`knowledge/atoms/*.yaml`) 및 코퍼스 매니페스트(`knowledge/corpus/`) |
| `scripts/` | Windows 부트스트랩/운영 스크립트 (`bootstrap_zones_windows.ps1`, `verify_zone_acl.ps1`, `setup_rclone_zones.ps1`) |
| `tools/` | 개발 품질 게이트 (`dev_gate.py`, `review_attest.py`, `validate_dag.py`) |
| `tests/` | `unit/`, `invariants/`, `security/`, `pipeline/`, `prompt_fixtures/` (`test_*.py` 테스트 파일) |

---

## 5. 현재 구현된 CLI 진입점

| 모듈 | 실행 방식 | 용도 |
|---|---|---|
| `research.cycle.cli` | `uv run python -m research.cycle.cli {run --mode lite\|full --memory-mode split\|parallel, retrospective, reopen-audit, freeze-request, freeze-approve, zone-b-eval, finalize-report} [...]` | Own Zone A EVRL-Lite/Full 실행(시작 시 `knowledge/atoms/*.yaml` 자동 시딩, 메모리 모드는 실행 전 필수 선택 — `docs/04` 2.1절), 동결 요청/승인, Zone B 보호 평가(`exposure_ledger` 고정, 평가 시 `--bars-parquet`·`--funding-parquet`·`--handoff-out` 필수, `--bar-interval-ms` 기본값은 1분봉 `60000`, `release_at` 전에는 `RELEASE_PENDING`만 출력하므로 이후 같은 명령을 다시 실행), `Candidate Report`(`Evidence grade: H\|P`) 발행 |
| `research.backtest` | `uv run python -m research.backtest {prepare, run <전략 파일>...} --data-root G:/ALPHA_DATA` | 전략 파일 하나만 바꿔 빠르게 돌려 보는 모의 백테스트. 사용법은 `docs/04` 2.2절 |
| `evaluation.freeze` | `uv run python -m evaluation.freeze sign --request ... --key ... --out ...` | 인간 오프라인 Ed25519 동결 요청 서명(TTY + 암호화된 개인키 필수) |
| `evaluation.trust_setup` | `uv run python -m evaluation.trust_setup --approver-id human:... --display-name ...` | Zone B 핸드오프 키와 암호화된 인간 승인자 키를 1회 생성하고 `policies/trust_anchors.yaml`에 등록(관리자 셸 + TTY 필수, 실패 시 롤백) |
| `evaluation.sandbox.entrypoint` | Docker Tier A 컨테이너 `ENTRYPOINT` | 샌드박스 내부 전략 격리 실행 |
| `silos.worldquant.cli` | `uv run python -m silos.worldquant.cli {status, login, check, correlation, recover, catalog, w05, evolve, w1, w2} [...]` | Zone C 상태와 수집된 카탈로그 확인, Persona 로그인, 단일 수식 검사, 기존 알파 상관·판정 재확인(시뮬레이션 0회), 결과를 받지 못한 시뮬레이션 다시 읽기(시뮬레이션 0회), 연산자·필드 카탈로그 수집, W0.5 GA, 가설 기반 다양성 탐색, W1 공개 문헌 시딩, W2 비교 벤치마크 |
| `adapters.genomic_wqb.vault` | `uv run python -m adapters.genomic_wqb.vault {init-key, add-account, list-accounts, verify} [...]` | Zone C Fernet 자격증명 볼트 초기화·계정 등록(`getpass`/`--password-stdin` 전용, argv 비밀번호 금지)·목록·검증 |
| `silos.worldquant.manual_submit_cli` | `uv run python -m silos.worldquant.manual_submit_cli ...` | 수동 BRAIN 제출 결과 Zone C 원장 기록 |
| `tools.dev_gate` | `uv run python tools/dev_gate.py --repo-check [--skip-docker]` | 정적 분석·금지 AST 스캔·전체 테스트 게이트 |

### BRAIN 최초 실행

Zone C 구축 후 저장소와 구독 CLI 로그인이 있는 **본인 계정의 관리자 권한 PowerShell 5.1**에서 저장소 루트를 연다. `wq_user`로 전환하거나 ACL을 변경하지 않는다. 실제 Research Consultant 계정에만 `wq_rc_main`을 사용한다. 한 줄씩 실행하고 오류가 나면 중단한다.

```powershell
$env:PYTHONUTF8 = "1"
uv run python -m adapters.genomic_wqb.vault init-key
uv run python -m adapters.genomic_wqb.vault add-account --alias wq_rc_main
uv run python -m silos.worldquant.cli login --account wq_rc_main
uv run python -m silos.worldquant.cli check --live --account wq_rc_main
uv run python -m silos.worldquant.cli w1 --live --campaign-id wq_first --check-account wq_rc_main
```

등록 시 이메일과 비밀번호를 숨김 프롬프트에 입력한다. Persona 요청 시 터미널에 표시된 비공개 링크를 직접 열고 얼굴 인증을 마친 뒤 같은 터미널에서 Enter를 누른다. 인증 중 링크를 다시 발급하거나 화면을 공유하지 않는다. 세션이 만료되면 `login`부터 다시 실행한다.

`check`는 `rank(-returns)`(USA/TOP3000, delay 1)를 한 번 시뮬레이션한다. 다른 수식은 같은 명령에 `--expression 'rank(ts_delta(close, 5))'`를 추가한다. 마지막 명령을 실행하기 전에 `policies/model_routing.yaml`의 `RESEARCHER` 경로에 지정된 구독 CLI에 로그인한다. `check`, `evolve`, `w1`은 `--setting decay=4`처럼 설정을 받는다. 기본값이 아닌 설정이나 다른 universe를 쓰려면 허용값이 든 카탈로그를 `--catalog-file`로 넘긴다. 마지막 명령은 기본 공개 문헌·카탈로그를 사용하고 첫 후보 한 건만 추가 검사한다. `--check-account`를 빼면 후보만 생성한다. 지표·공식 검사·상관 결과는 Zone C 원장에 기록하며 제출은 항상 BRAIN UI에서 사용자가 직접 한다.

이미 만든 알파를 다시 판정하거나 카탈로그를 수집할 때는 다음 명령을 쓴다. 처음 실행하는 전체 순서는 `docs/03_REMAINING_WORK.md` P0 2번에 있다. 결과는 표준 출력에 JSON으로, 진행 상황은 표준 오류에 나온다. 실패하면 종료 코드가 0이 아니고 표준 출력은 비어 있다. 예외가 둘 있다. `catalog`에서 일부 데이터셋이 실패하면 종료 코드는 1이지만 JSON이 나오고 `path`의 파일도 쓸 수 있다. `evolve`가 도중에 멈추거나 보고서를 저장하지 못하면 종료 코드는 1이지만, 끝난 시도가 하나라도 있으면 JSON이 나온다(`run_error`, `report_error`). `w05`도 저장할 성공이나 끝난 라운드가 있으면 같다.

```powershell
uv run python -m silos.worldquant.cli correlation --live --account wq_rc_main --alpha-id <알파 ID>
uv run python -m silos.worldquant.cli recover --live --account wq_rc_main
uv run python -m silos.worldquant.cli catalog --live --account wq_rc_main
uv run python -m silos.worldquant.cli catalog --live --account wq_rc_main --add-settings-to <카탈로그.json>
```

`catalog`는 허용되는 설정값도 함께 읽는다. 읽지 못하면 이유를 `settings_error`에 적고, 그 카탈로그로는 기본 설정만 쓸 수 있다. 전에 만든 카탈로그에는 `--add-settings-to`로 설정값만 더한 새 파일을 만든다(요청 한 번).

`recover`는 BRAIN이 받아들였지만 원장에 최종 결과가 없는 시뮬레이션을 모두 읽고, 끝난 것은 판정해 기록한다. 새 시뮬레이션은 하지 않는다. BRAIN의 수식과 모든 설정이 보낸 것과 같아야 판정한다. 보낸 수식이나 설정이 다 기록되지 않은 예전 행은 읽어서 보여 주지만 `SUBMITTABLE`이 되지 않는다. `UNKNOWN`은 답을 받지 못한 요청이다. 주소가 없어 읽을 수 없으므로 한 번만 보여 준다. `status`가 `RUNNING`(아직 계산 중), `PENDING`(검사가 끝나지 않음), `INCOMPLETE`(판정 자료를 다 읽지 못함), `NOT_READ`, `NOT_READABLE`(위치를 읽을 수 없음)이면 목록에 남아 다음에 다시 읽는다. `check`, `evolve`, `w05`가 실행 중일 때는 쓰지 않는다. 그 실행이 아직 기다리는 시뮬레이션도 결과가 없는 것으로 보이기 때문이다.

| 판정 | 뜻 |
|---|---|
| `SUBMITTABLE` | 필수 검사가 모두 공식 `PASS`다. |
| `CHECKS_FAIL` | 공식 `FAIL`이 있다. 다른 검사가 계산 중이어도 바뀌지 않는다. `failed_names`에 이름이 모두 나온다. |
| `CORR_BLOCKED` | 상관 검사가 `FAIL`이다. 또는 `/check`는 아직 계산 중인데 상관 조회값이 기준 이상이다. 어느 쪽인지 `reason`에 나온다. |
| `CHECKS_PENDING` | `FAIL`은 없지만 BRAIN이 계산을 끝내지 않았다. 나중에 `recover`나 `correlation`으로 다시 확인한다. |
| `CHECK_UNVERIFIED` | 필수 검사가 빠졌거나, 응답의 지역·유니버스·delay가 요청과 다르거나, 값의 형식이 이상하거나, 응답끼리 모순된다. 필수 검사는 모두 통과했지만 뜻이 확인되지 않은 경고가 남은 경우도 여기에 속한다. 이유는 `reason`에 나온다. |
