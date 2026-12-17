# 00. Master Orchestrator Plan — Quant Research OS (V4.3.1-E1)

- **문서 계층**: Layer 1 — 메인 오케스트레이터 총괄 지침 (`agy / Gemini Neon` 전용)
- **목표**: `LLM_Quant_research` 저장소 내에 V4.3.1-E1 정본 기반의 **Quant Research OS** 전체 코드베이스(Phase 0 ~ Phase 3, 총 32개 원자 태스크)를 **사용자에게 추가 질문을 하지 않고(Zero-Human-Question)** 자율 오케스트레이션으로 완성한다.

---

## 1. 확정된 아키텍처 및 사용자 결정 레지스터 (`Q1`~`Q11`)
모든 하위 Phase 계획(`plans/phases/`)과 워커 명세(`plans/tasks/`)는 다음 11개 확정 결정을 절대 불변 전제로 삼는다:

| ID | 확정 항목 | 결정 내용 |
|---|---|---|
| **Q1** | 저장소 토폴로지 | 계획(`plans/`)과 신규 OS 코드 모두 `C:\Users\박제형\Desktop\LLM_Quant_research`에 구축. 기존 V4.3.1 정본 문서는 유지하고 `policies/doc_manifest.yaml`로 계층 분리(`D04`). `crypto_research`와 `GenomicWQB`는 외부 Read-Only 핀 어댑터로만 연동. |
| **Q2** | 호스트 및 격리 | **Windows 11 Education 네이티브 올인원** (`DESKTOP-REUS64B`, 15.7GB RAM, 12코어, Python 3.12.2 + `uv`, Docker Desktop 29.7.2). 원격 Linux/ARM 서버 없음(`aarch64` 스모크 테스트는 N/A). Zone A(`quant_dev`), Zone B(`quant_eval`), Zone C(`wq_user`)는 Windows 로컬 계정 + NTFS ACL + 분리된 SQLite/Vault 경로로 격리. Tier A 샌드박스는 Docker Desktop(`--network none --read-only --memory=3g --cpus=2`) 사용. |
| **Q3** | `crypto_research` 연동 및 비용 | `main`(`59e13d6`) 수정 0(Read-Only). 어댑터가 `alpha.data.*`, `alpha.bt.*`, `alpha.stats.*`를 직접 호출(`alpha.explore` 프로세스 격리 주의). 비용 충돌 해소: **Stage 3 primary 비관 비용 = `perp:stress/robust_1`(왕복 10bp + 2틱)**, 기본 참고 = `perp:stress/base`(왕복 10bp + 1틱), `0% fee`는 참고 열로만 병기. `crypto_research_ag` 이력은 사전 `ExposureEvent`로 임포트. |
| **Q4** | `GenomicWQB` 연동 및 W0 차단 | `Desktop/GenomicWQB`(`2f57dd2`) 및 Flask/worker 서버는 불변. Zone C 헤드리스 러너는 순수 모듈(`alpha_ast`, `alpha_lint`, `genome_models`, `alpha_mutate`, `alpha_repair`, `directed_mutation`, `criteria`, `result_cache`, `settings_fp`, `research_v2`, `bandit`, `selection`, `datafield_palette`, `reward`)만 import. `NoSubmitWqbClient`가 `submit_alpha`와 `/alphas/*/submit` HTTP 경로를 물리 차단. `app`/`worker`/`submit_push`/`superalpha` import 전면 금지. |
| **Q5** | 구현 마일스톤 범위 | Phase 0(Day-1), Phase 1A(WQ W0~W1), Phase 1B(Own O0~O1 EVRL-Lite), Phase 2(Own O2 Zone B), Phase 3(Full EVRL, W2 비교, Korea 활성화, Git 협업 & rclone Drive 5TB) **전체**를 32개 원자 태스크로 구현. |
| **Q6** | 예산 및 Own Crypto 구간 | **런타임 AI는 구독 CLI(`agy`, `claude`, `codex`) 전용** — 월간 USD API 예산 없음. CLI별 일 호출 수·세션 시간·쿼터 서킷브레이커로 관리. Own Crypto Campaign 1: `>=1h` 방향성·횡단면(`A3`)·펀딩 캐리(`A2`), **Discovery = `2020-01-01~2021-12-31`**(2020년 저종목 경고), **IS = `2022-01-01~2024-12-31`**, **OOS = `2025-01-01~`**. |
| **Q7** | Prospective & Korea 승격 | Binance USD-M 1m·funding·OI 매일 수집 → `G:` Zone B vault (`tmp → fsync → NUL-byte 검사 → SHA-256 → atomic replace`), 용량 한도 초과 시 알림 및 Google Drive 오프로드. Korea는 보유 데이터 PIT 실사 통과 + `policies/silo_backlog.yaml` 외부 실행 확인 플래그 설정 시 `ACTIVE` 승격. |
| **Q8** | WQ 2계층 계정 라우팅 | `policies/wq_accounts.yaml` 다계정 지원(비밀은 Zone C Fernet/DPAPI 볼트). **Tier-1(`SIMULATED → METRIC_CHECKED`)**: 전체 계정 분산. **Tier-2(`SUBMISSION_CHECKED → SUBMITTABLE`)**: `research_consultant` 계정 전용. 실패/PENDING/ERROR/fallback은 절대 `SUBMITTABLE` 불가. W0.5 0-LLM GA baseline 즉시 가동, W1은 공통 구독 CLI 게이트웨이 사용. |
| **Q9** | Phase 3 협업 & Drive 5TB | 솔로 독립 세션(`node_a`/`node_b` + commit-reveal) 파일럿 우선, 외부 동료는 `policies/peer_acl.yaml` + 권리 합의 게이트 통과 후 허용. Own/WQ 교환용 비공개 Git 저장소 분리. Google Drive 5TB는 Windows 네이티브 `rclone` CLI copy + SHA-256 로컬 캐시(FUSE 마운트 미사용), Zone별 토큰 분리. |
| **Q10** | 개발 오케스트레이션 모델 배정 | `agy/Gemini Neon`(오케스트레이터, 구현 금지), `claude/Opus 5.5 medium`(설계·명세), `claude/Opus 5.5`·`codex/6.2 Sol`(고난도), `claude/Sonnet`·`agy/Hydrogen`(중간), `codex/GPT Luna`·`agy/Hydrogen`(저난도), `opencode` 제외. 리뷰는 반드시 구현자와 **다른 계열**(`Opus 5.5` / `Gemini Neon` / `6.3 Sol`). |
| **Q11** | 계획 문서 계층 및 실행 방식 | `AGENTS.md` + `CLAUDE.md` + `plans/`(총괄 5종 + Phase 5종 + 원자 태스크 32종) 완성 후, 후속 오케스트레이션 세션에서 본 계획을 실행한다. |

---

## 2. 목표 디렉터리 구조 (`LLM_Quant_research`)

```text
LLM_Quant_research/
  AGENTS.md
  CLAUDE.md
  pyproject.toml                     # dev-mode-exact = true, editables>=0.6
  README_OS.md                       # 신규 OS 런타임 운영 안내
  plans/
    00_MASTER_ORCHESTRATOR.md
    01_MODEL_AND_ORCHESTRATION_POLICY.md
    02_DEV_LOOP_ENGINEERING.md
    TASK_DAG.yaml
    BOOTSTRAP_RUNBOOK.md
    phases/ (P0, P1A, P1B, P2, P3)
    tasks/  (T0_01 .. T3_07, 32개)
  core/
    contracts.py, schemas.py, exceptions.py, file_lock.py, zones.py
    budget.py, model_gateway.py, cli_adapters.py
    prompt_compiler.py, context_compiler.py
  registry/
    ledger.py, migrations/001_init.sql
  adapters/
    crypto_legacy/ (data_bridge, bt_bridge, exposure_importer, o0_inventory)
    genomic_wqb/   (nosubmit_client, module_guard, vault, headless_runner)
  silos/
    crypto/     (factsheet.yaml)
    worldquant/ (judge, account_router, ledger_mirror, manual_submit_cli, w05_baseline, w1_seeder, failure_diagnosis, w2_benchmark, w2_report)
    korea/      (pit_audit, data_adapter, factsheet.yaml, panels)
  research/
    knowledge/   (fts_store, atom_loader)
    observation/ (fixed_panels, cross_eda, eda_runner)
    hypothesis/  (card_validator, triage, registration)
    cycle/       (controller, slot_allocator, autopsy, cli, adaptive_slots, reopen_audit, process_stats)
    map/         (research_map)
    diagnosis/   (retrospective, skill_lifecycle)
  evaluation/
    prospective/ (binance_ingestor, vault_storage)
    sandbox/     (Dockerfile.tier_a, entrypoint, docker_runner, leakage_checks)
    statistics/  (nav_accounting, cost_models, hac_ablation, same_spec_placebo, mvs)
    parity/      (batch_stream)
    own_judge.py, cohort.py, exposure.py, freeze.py, candidate_report.py
    templates/   (candidate_report.md.j2)
    zone_b/      (trusted_runner, trusted_judge, release_filter)
    synthetic/   (dgp, full_pipeline_replay)
  collaboration/
    schema/export_models.py, export/{exporter,commit_reveal}.py
    ingest/importer.py, matcher/fts_matcher.py
    storage/{rclone_client,ssd_cache,vault_offload}.py
  skills/
    global_policy_digest.md, roles/*, common/*, wq/*, model_adapters/*
  policies/
    doc_manifest.yaml, zones.yaml, budget_defaults.yaml, prospective_vault.yaml,
    model_routing.yaml, wq_accounts.yaml, silo_backlog.yaml, mechanism_families.yaml,
    skill_manifest.yaml, observation_panels.yaml, release_policy.yaml,
    peer_acl.yaml, drive_storage.yaml, mandates/crypto_evrl_lite_c1.yaml
  knowledge/{atoms/, corpus/}
  scripts/ (bootstrap_zones_windows.ps1, verify_zone_acl.ps1, register_prospective_task.ps1, setup_rclone_zones.ps1)
  tools/   (dev_gate.py, review_attest.py, validate_dag.py)
  reviews/ (<TASK_ID>_review.md, <TASK_ID>.attest.json — 런타임 생성물)
  tests/   (unit/, invariants/, security/, pipeline/, fixtures/, prompt_fixtures/, attack_fixtures/)
```

---

## 3. Phase 진행 맵 및 병렬 오케스트레이션 흐름

```mermaid
flowchart LR
  P0["Phase 0: Day-1 Foundation (T0_01..T0_07)"] --> P1A["Phase 1A: WQ W0 -> W0.5 -> W1 (T1A_01..T1A_05)"]
  P0 --> P1B["Phase 1B: Own O0 -> O1 EVRL-Lite (T1B_01..T1B_09)"]
  P1B --> P2["Phase 2: Own O2 Zone B Protected Eval (T2_01..T2_04)"]
  P1A --> P3["Phase 3: Full EVRL, W2, Korea, Collab, Drive (T3_01..T3_07)"]
  P2 --> P3
```

- **동시 실행 상한 (16GB RAM)**: 호스트 메모리 고갈 방지를 위해 **활성 코딩 워커는 최대 2~3개**, **Docker 동시 빌드/실행은 최대 1~2개**로 제한한다.
- **Wave 실행 규칙**: 오케스트레이터는 `plans/TASK_DAG.yaml`의 `depends_on`이 모두 `MERGED` 상태인 태스크만 Ready Queue에 올린다. `P1A`와 `P1B`는 파일 소유권이 완전히 분리되어 있으므로 Phase 0 완료 후 교차 병렬 진행이 가능하다.
- **Phase Exit Gate**: 각 Phase의 마지막 태스크(`T0_07` 등 Phase 전체)가 병합되면 오케스트레이터는 메인 브랜치에서 `uv run python tools/dev_gate.py --phase-gate <PHASE>`를 실행해 회귀 테스트와 통합 불변식을 통과한 뒤 다음 Phase를 개시한다.

---

## 4. 오케스트레이터 체크포인트 상태 스키마 (`plans/.orchestrator_state.json`)
오케스트레이터는 1개 태스크 완료·실패·쿼터 소진마다 다음 JSON 파일을 원자적으로 갱신한다(Git에는 `.gitignore` 또는 전용 상태 브랜치에 기록해 태스크 `owned_paths`와 충돌하지 않게 관리):

```json
{
  "schema_version": "1.0",
  "run_id": "orch_20261217_001",
  "current_phase": "P0",
  "last_merged_sha": "abcdef123456",
  "completed_tasks": ["T0_01"],
  "in_progress": {
    "T0_02": {
      "worktree": "task/T0_02-core-contracts",
      "agent": "codex",
      "model": "6.2 Sol",
      "family": "openai",
      "attempt": 1,
      "escalated": false
    }
  },
  "blocked_tasks": {},
  "cli_quota_status": {
    "agy": {"status": "OK", "cooldown_until": null},
    "claude": {"status": "OK", "cooldown_until": null},
    "codex": {"status": "OK", "cooldown_until": null}
  },
  "pending_human_bootstrap": []
}
```

---

## 5. 금지 경로 및 정본 충돌 해결 규칙
- **원본 훼손 금지**: `C:\Users\박제형\Desktop\LLM_Quant_research` 내 기존 V4.3.1 마크다운 파일(`00*`~`11*`, `README.md`, `V4.3.1_*`, `archive_v4_1/`, `history/`, `A_appendix*`)은 단 한 바이트도 수정하지 않는다.
- **비용표 우선순위**: `crypto_research/config/cost_table.yaml`의 `fees.base=0.0` 대신 본 계획의 `Q3`(Stage 3 primary = `perp:stress/robust_1`, 기본 참고 = `perp:stress/base`)을 적용한다.
- **Playwright 미사용**: `GenomicWQB` `README.md`의 Playwright 서술은 이미 REST API(`wqb_api.py`)로 대체되었음을 확인했으므로, 모든 WQ 어댑터는 REST API + `NoSubmitWqbClient` 계약으로 구현한다.

---

## 6. Zero-Human-Question 결정 및 폴백 테이블 (100% 자율 대응 규칙)
개발 진행 중 아래 상황이 발생해도 **절대 사용자에게 질문하지 말고** 표에 지정된 결정론적 행동만 수행한다:

| 발생 상황 | 원인 | 오케스트레이터/워커 즉시 대응 규칙 (No Human Question) |
|---|---|---|
| **1. 라이브러리 버전 핀 충돌** | `uv lock`/`uv sync` 시 특정 패키지 버전 미호환 | `pyproject.toml`의 `>=` 하한을 유지한 채 `crypto_research/pyproject.toml` 핀(`polars>=2.2.0`, `pyarrow>=26.0.1`, `statsmodels>=0.15.0`, `scipy>=1.17.1`, `numpy>=2.4.6`, `pyyaml>=6.0.4`, `jsonschema>=4.26.0`)에 맞추어 호환 최신 릴리스를 선택. |
| **2. 테스트 시 Docker 데몬 중지됨** | `docker info` 실패 (`requires_docker: true` 태스크) | 단위/계약 테스트는 `pytest -m "not docker"`로 먼저 검증하되 `dev_gate`의 Docker 필수 단계에서는 Docker Desktop CLI 기동 시도(`Start-Process` 불가/권한 부족 시 해당 태스크를 `WAITING_DOCKER_DAEMON` 상태로 보류하고 Docker 불필요 병렬 태스크로 우회; 모든 태스크가 Docker 대기면 체크포인트 저장 후 상태 보고). |
| **3. `G:` 드라이브 또는 `$ALPHA_DATA_ROOT` 미연결** | 오프라인/샌드박스 환경에서 외장/실데이터 경로 부재 | 모든 단위·파이프라인 CI 테스트(`T0_06`, `T1B_01`, `T3_05` 등)는 `pytest` `tmp_path` 합성 Parquet/CSV 픽스처로 100% 통과하도록 작성한다. 실제 경로 검증은 `BOOTSTRAP_RUNBOOK.md` 라이브 스모크 단계에서만 요구한다. |
| **4. BRAIN 계정·rclone OAuth 자격증명 부재** | CI·코딩 단계에서 실서비스 로그인/OAuth 불가 | 모든 WQ/rclone 코드는 의존성 주입(Protocol/Mock HTTP/Mock Subprocess)으로 100% 오프라인 테스트를 통과한다. 실계정·OAuth 등록 작업만 `plans/BOOTSTRAP_RUNBOOK.md` 체크리스트에 기록하고 넘긴다. |
| **5. 특정 구독 CLI 쿼터/사용량 한도 도달** | `agy`, `claude`, `codex` 중 1~2개 일시 차단 | `plans/01_MODEL_AND_ORCHESTRATOR_POLICY.md` §5에 따라 해당 CLI를 `EXHAUSTED` 마킹하고 동급 대체 계열 CLI로 자동 우회한다. **단, 구현자와 동일 계열 리뷰는 절대 허용하지 않는다.** |
| **6. 3대 CLI(`agy`, `claude`, `codex`) 모두 한도 도달** | 전체 구독 한도 소진 | `plans/.orchestrator_state.json`에 진행 중인 worktree와 상태를 저장하고, 실행 중인 워커를 안전 종료(`worker-release`)한 뒤 사용자에게 "구독 한도 소진으로 체크포인트 중단" 요약만 출력하고 종료한다. |
| **7. 테스트 또는 리뷰 2회 연속 실패** | 구현 로직 결함 또는 티어 한계 | 동일 모델 2회 실패 시 상위 티어(`LOW→MEDIUM→HIGH`)로 1회 자동 승격(`escalation`). 승격 후에도 실패하거나 설계 자체 결함이면 `claude / Opus 5.5 medium`에 **국소 명세 보완(Mini-Spec Amendment)** 을 요청해 `T*.md`를 패치한 뒤 재실행한다. |
| **8. Git 병합 충돌** | 두 태스크가 공통 설정 파일을 건드림 | `validate_dag.py`가 사전 차단하나 예외 발생 시, 오케스트레이터가 `owned_paths` 위반 태스크의 변경을 거절하고 원 소유자 기준으로 rebase 재실행한다. |
| **9. `claude` 또는 CLI 실행 바이너리 PATH 미탐지** | 로컬 환경 변수 PATH 누락 | `orca orchestration worker-start --agent claude ...`는 Orca 내장 런처로 실행되며, `core/cli_adapters.py`는 절대 경로·환경변수(`CLAUDE_CLI_BIN`, `CODEX_CLI_BIN`, `GEMINI_CLI_BIN`) 탐색 및 Orca/WSL 폴백 순서를 내장한다. |
| **10. Windows `박제형` 경로 인코딩 예외** | editable install `.pth` cp949 오류 | `pyproject.toml`에 `dev-mode-exact = true`와 `editables>=0.6`을 고정하고 `PYTHONUTF8=1`로 실행한다. |
