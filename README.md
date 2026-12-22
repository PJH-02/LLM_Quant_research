# LLM Quant Research OS (V4.3.1-E1)

AI 모델이 직접 시장을 관측하고, 가설을 세우고, 코드를 구현하고 검증해서 **거래할 만한 전략 후보**나 **WorldQuant BRAIN에 제출할 수 있는 알파**를 찾아 보고하는 로컬 연구 시스템입니다. 이 저장소에는 다음 세 가지가 함께 있습니다.

1. **설계 정본**: V4.3.1-E1 명세(`00`~`09`, `11`)
2. **개발 계획**: 여러 AI 코딩 에이전트가 사람에게 묻지 않고 자율로 개발하도록 쪼갠 계획(`plans/`)
3. **구현 코드**: 위 계획에 따라 Orca로 오케스트레이션해서 만드는 Python 코드베이스(`core/`, `research/`, `evaluation/` 등)

> 이 저장소의 어떤 결과도 수익을 보장하지 않습니다. 실거래 주문, 자동 배포, BRAIN 자동 제출은 **의도적으로 구현하지 않습니다**.

---

## 1. 목적

| 구분 | 내용 |
|---|---|
| 문제 | 아이디어는 사람이 내고 AI에게는 검증만 맡기던 방식에서, **AI가 스스로 관측하고 연구하는** 방식으로 넘어가려고 합니다. 그 과정에서 그럴듯한 설명만 있는 AI Slop, 데이터 스누핑, 적응적 평가 과적합, 이미 사라진 알파는 걸러내야 합니다. |
| 1순위 목표 | 비용을 차감한 뒤에도 수익이 나는 Own 전략 후보(`LIVE_PILOT_READY`)나, BRAIN 공식 검사를 통과한 알파(`SUBMITTABLE`)를 확보합니다. 여기서 실현한 수익은 AI·데이터·컴퓨트에 다시 투자합니다. |
| 연구 사일로 | **Own Investment**(Crypto가 1차, Korea는 PIT 실사를 통과한 뒤 활성화)와 **Commercial**(WQ BRAIN) |
| 범위 밖 | OMS, 실주문, 실시간 리스크, 포트폴리오 최적화, LIVE_PILOT 추적, 중앙 평가 서버. 실운용 시스템은 따로 있습니다. |

### 확정된 사용자 결정 (재논쟁하지 않음)
- **UD-01**: 기준에 못 미치거나 불확실한 전략은 `REJECT`합니다. 보존 풀이나 재활성화 큐는 만들지 않습니다. 경제적 기각(`INCONCLUSIVE + REJECT`)과 통계적 반증(`REFUTED_IN_SCOPE`)은 따로 기록합니다.
- **UD-02**: 평가는 연구자별 로컬에서 합니다. 중앙 Evaluation Authority나 전역 lock은 두지 않습니다.
- **UD-03**: Own 경로는 `LIVE_PILOT_READY → REPORTED → NEXT_RESEARCH`에서 끝납니다.
- **UD-04**: WQ 경로는 `SUBMITTABLE → REPORTED`에서 끝납니다. **실제 제출은 사용자가 BRAIN에서 직접 합니다.** 시스템의 어떤 경로도 submit을 호출할 수 없습니다.
- 런타임 LLM은 **구독 CLI**(`agy`, `claude`, `codex`)만 씁니다. USD API 예산 대신 호출 수, 세션 시간, 쿼터 서킷브레이커로 통제합니다.
- Own Crypto Campaign 1 구간: Discovery `2020-01-01~2021-12-31`, IS `2022-01-01~2024-12-31`, OOS `2025-01-01~`. Stage 3의 기본 비관 비용은 `perp:stress/robust_1`(왕복 10bp + 2틱)입니다.

---

## 2. 최종 AI 리서치 시스템 구조

### 2.1 전체 구조: 권한 Zone과 외부 자산

```mermaid
flowchart TB
  H["👤 Human Research Director<br/>예산·정책·동결 승인·수동 BRAIN 제출"]

  subgraph GW["공통 기반 (core / registry / policies)"]
    MG["Model Gateway<br/>구독 CLI: agy · claude · codex<br/>쿼터 서킷브레이커"]
    PC["Prompt / Context Compiler<br/>6계층 프롬프트 · provenance"]
    LED[("Append-Only SQLite Ledger<br/>UPDATE/DELETE 트리거 차단")]
    BUD["Budget Reservation<br/>예약 · 해제 · 정산"]
  end

  subgraph ZA["Zone A — Own 연구 (quant_dev)"]
    CYC["EVRL Cycle Controller<br/>ORIENT → UPDATE"]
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
    PV[("Prospective Vault<br/>Binance 1m · funding · OI 매일 수집")]
  end

  subgraph ZC["Zone C — WQ 전용 (wq_user)"]
    NS["NoSubmitWqbClient<br/>submit 경로 물리 차단"]
    W05["W0.5 0-LLM GA Baseline"]
    W1["W1 지식 시딩 · 실패 진단"]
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
  CR -->|"adapters/crypto_legacy"| OBS
  CR -->|"alpha.bt · alpha.stats"| JDG
  JDG -->|"IS 통과 후보 · 인간 동결 승인"| TR --> TJ --> RF
  PV --> TR
  RF -->|"승인된 정보만"| KN
  RF --> REP1["📄 Candidate Report<br/>LIVE_PILOT_READY"]
  GW_REPO -->|"adapters/genomic_wqb"| NS
  NS --> W05 --> WJ
  W1 --> WJ
  W1 -. LLM 호출 .-> MG
  WJ --> REP2["📄 SUBMITTABLE Report"]
  REP1 --> H
  REP2 -->|"사용자 수동 제출"| H
```

### 2.2 연구 루프: EVRL Research Cycle (`09` §2)

```mermaid
flowchart LR
  O1["1 ORIENT<br/>Map·Lesson·예산 → cycle_plan<br/>(K=12 슬롯)"] --> O2["2 OBSERVE-FIXED<br/>결정론 패널"]
  O2 --> O3["3 OBSERVE-EXPLORE<br/>EDA_PLAN → 승인 runner → EDA_INTERPRET"]
  O3 --> G["4 GENERATE<br/>Hypothesis Card (LLM)"]
  G --> T["5 TRIAGE<br/>HARD_BLOCK / READY / PROBE /<br/>REPLICATION / DEFERRED"]
  T --> R["6 REGISTER<br/>spec_hash lock"]
  R --> I["7 IMPLEMENT<br/>Engineer in Sandbox Tier A"]
  I --> TS["8 TEST (IS)<br/>Stage 0–3 · MVS · same-spec placebo<br/>+ FALSIFICATION_AUDIT"]
  TS --> A["9 AUTOPSY<br/>다른 계열 Reviewer → Lesson"]
  A --> U["10 UPDATE<br/>Map · scope_verdict · process stats"]
  U --> O1
  TS -->|"IS 통과 후보만"| F["11 FREEZE → Zone B OOS → REPORT"]
```

- 사이클마다 모든 노출(exposure), 실행(run), 판정(verdict), 교훈(lesson)을 append-only 원장에 기록합니다. 그래서 시행 횟수와 데이터 노출을 감출 수 없습니다.
- 다음 사이클의 가설 생성(GENERATE)은 이전 사이클의 Lesson과 Research Map을 컨텍스트로 받습니다. 기각된 전략을 재활성화하는 경로는 없습니다.
- 구현자 모델과 감사·부검 모델은 서로 다른 계열(`exclude_family`)로 배정합니다.

### 2.3 개발 오케스트레이션 구조

```mermaid
flowchart TB
  ORC["오케스트레이터<br/>plans/00 · 01 · 02 · TASK_DAG.yaml<br/>(.orchestrator_state.json 체크포인트)"]
  SPEC["설계·명세 보완<br/>claude / Opus 5.5 medium"]
  subgraph IMPL["구현 워커 (각자 git worktree)"]
    HI["HIGH: Opus 5.5 · codex 6.2 Sol"]
    MED["MEDIUM: Sonnet · Hydrogen"]
    LOW["LOW: GPT Luna · Hydrogen"]
  end
  REV["교차 계열 리뷰어<br/>Opus 5.5 / Gemini Neon / codex 6.3 Sol<br/>(구현자와 다른 계열 필수)"]
  GATE["tools/dev_gate.py<br/>owned_paths · ruff · mypy --strict · pytest"]
  ATT["tools/review_attest.py<br/>reviews/&lt;TASK&gt;.attest.json"]
  MAIN(["main 병합 → Phase Exit Gate"])

  ORC -->|"brief + spec-file"| IMPL
  ORC -. 명세 모순 · HIGH 2회 실패 .-> SPEC
  IMPL --> GATE --> REV
  REV -->|"BLOCKER = 0"| ATT --> ORC --> MAIN
  REV -->|"FAIL"| ORC
```

- **문서 계층**: `AGENTS.md`/`CLAUDE.md`(모든 에이전트 규칙) → `plans/00`~`02`(총괄·모델 정책·개발 루프) → `plans/phases/P*.md`(Phase 계획) → `plans/tasks/T*.md`(시그니처·불변조건·엣지 케이스까지 담은 원자 태스크 32개)
- **실패 에스컬레이션**: Attempt 1(primary) → Attempt 2(같은 워커가 리뷰 결과를 반영해 수정) → Attempt 3(티어를 올리고 다른 계열 모델로 교체, 1회만). 그래도 실패하면 `blocked_tasks`에 기록하고 무한 재시도하지 않습니다.

---

## 3. 저장소 구성

```text
LLM_Quant_research/
  AGENTS.md, CLAUDE.md        # 코딩 에이전트 최상위 규칙
  00_*.md ~ 09_*.md, 11_*.md  # V4.3.1-E1 설계 정본 (Active Specification)
  plans/                      # 개발 계획: 총괄 · Phase 5종 · Task 32종 · DAG · 런북
  core/                       # 계약·스키마·예산·모델 게이트웨이·프롬프트/컨텍스트 컴파일러·Zone
  registry/                   # append-only SQLite 원장 + 마이그레이션
  adapters/                   # crypto_legacy (read-only) · genomic_wqb (no-submit)
  research/                   # knowledge · observation · hypothesis · cycle
  evaluation/                 # sandbox(Docker Tier A) · statistics · prospective · own_judge
  silos/                      # crypto · worldquant (korea는 활성화 시)
  skills/                     # Role/Task 프롬프트 (global_policy_digest, roles, common, wq)
  policies/                   # 런타임 정책 YAML (mandate, panels, accounts, manifest 등)
  knowledge/                  # 지식 원자 · 코퍼스
  tools/                      # dev_gate.py · review_attest.py · validate_dag.py
  reviews/                    # 교차 계열 리뷰 + attestation
  tests/                      # unit · invariants · security · pipeline · prompt_fixtures
```

설계 문서 읽는 순서: `00_project_context` → `00A_decision_log` → `09_research_cycle` → `11_prompt_and_research_harness` → `01`~`08`.
`archive_v4_1/`, `history/`, 통합 사본(`V4.3.1_Canonical_Research_OS.md`), changelog, appendix, Freeze Report는 이력 보존용입니다. **코딩 에이전트와 런타임 검색 인덱스는 이 파일들을 읽지 않습니다**(`AGENTS.md` §3).

---

## 4. 진행 사항

<!-- PROGRESS:START -->
기준일 2026-12-22, `main` 기준. 완료된 태스크 수는 교차 계열 attestation을 받고 병합까지 끝난 태스크만 셉니다.

| Phase | 내용 | 태스크 | 상태 |
|---|---|---|---|
| **P0** Day-1 Foundation | 스캐폴드·dev gate, 계약/스키마, append-only 원장, 예산 예약, Zone ACL, Prospective Vault, 구독 CLI 게이트웨이 | T0_01–T0_07 | ✅ 7/7 · Exit Gate 통과 |
| **P1A** WQ W0→W0.5→W1 | No-Submit 클라이언트·모듈 가드, 2계층 Judge·계정 라우터, W0.5 GA baseline, W1 지식 시딩, Zone C 스모크 | T1A_01–T1A_05 | ✅ 5/5 |
| **P1B** Own O0→O1 EVRL-Lite | crypto 어댑터·O0 인벤토리, FTS5 지식, Prompt/Context Compiler, Fixed Monitoring·EDA, Docker Tier A, 통계·MVS, Triage·Own Judge, Cycle Controller, 15종 프롬프트 픽스처·2-Cycle E2E | T1B_01–T1B_09 | ✅ 9/9 · Exit Gate 통과 |
| **P2** Own O2 Zone B | Trusted Runner·Judge·Release Filter, cohort 사전등록·노출 상속, 동결·Candidate Report, 카나리 보안 테스트 | T2_01–T2_04 | ✅ 4/4 · Exit Gate 통과 |
| **P3** 확장 | Full EVRL, Procedural Retrospective, Synthetic Replay, WQ W2, Korea 활성화, Git 협업, rclone Drive | T3_01–T3_07 | ✅ 7/7 · P3 non-Docker 1,729 passed |

**전체 32/32 태스크 교차 계열 attestation 및 로컬 `main` 병합 완료.**
- `T0`–`T2` 기반 및 Zone B 보안/동결/카나리 태스크 25개와 `P3` 확장 태스크 7개(`T3_01` Full EVRL, `T3_02` Procedural Retrospective, `T3_03` Synthetic Replay, `T3_04` WQ W2, `T3_05` Korea 사일로, `T3_06` Git 협업, `T3_07` rclone Drive storage)를 모두 교차 계열(`google`/`anthropic`/`openai`) 검증·attestation 후 `main`에 병합했습니다.
- `T3_02`는 3계열 분리(설계 `claude / Opus 5.5 medium` → 구현 `codex / gpt-6.2-sol` → 검증 `antigravity / gemini-4-neon`)로 `§10` 보완안을 통과·병합했습니다.
- `T3_07`은 사용자 승인 5개 보완 항목(`A3-m1`, `A3-n1`, `A3-n3`, `A3-n4`, `A3-n5`)을 `codex / gpt-6-luna`가 수정하고 `antigravity / gemini-4-neon`이 교차 검증해 병합했습니다. 실제 rclone/Google Drive 연동(`A3-n2`, `A3-n6` 포함)은 데이터 수집 완료 후로 보류했습니다.
- `G:` 드라이브(`G:\ALPHA_DATA`) 연결은 확인됐으며(약 372.5 GB 여유), Docker Desktop 데몬은 현재 중지 상태입니다. `P3` Exit Gate는 non-Docker 기준으로 `1,729 passed, 3 skipped, 133 deselected`를 확인했습니다(Docker Desktop 기동 후 `--phase-gate P3` 재실행 필요).
- 실제 사용 전 직접 설정·구축 필요: `policies/trust_anchors.yaml`(동결 승인자·Zone B 공개키), `policies/wq_accounts.yaml` 및 Zone C Fernet Vault, `policies/peer_acl.yaml` 아티팩트 저장소 경로, `scripts/bootstrap_zones_windows.ps1` 실행.

남은 하드닝 메모(`plans/.orchestrator_state.json`의 `deferred_hardening_notes`):
- `eda_requests`/`eda_queries` 테이블에 append-only 트리거 추가 (T0_03 후속)
- `extract_json_text`에서 깊게 중첩된 JSON의 RecursionError 방어 (T0_07 후속)
- WQ judge의 `is.requires_submit_only_check` 중첩 플래그 점검 (T1A_02 후속)
- E2E 원장 검증에서 IS exposure의 `root_id`·`card_version`·`stage` 교차 확인 보강, `test_evrl_lite_completes_two_full_cycles_end_to_end`에 `@pytest.mark.docker` 마커 추가 (T1B_09 후속)
- cohort 등록 증명에 `record_idempotency.created_at_utc` 사용 및 cohort 트리거 마이그레이션 이관 (T2_02 후속)
- 룩어헤드 검사 지점이 고정돼 이를 피한 전략이 ADVANCE를 받을 수 있음: 검사 지점 무작위화 전까지 ADVANCE 판정에 의존 금지 (T2_01 MINOR-1)
- 무관한 노출 원장으로 INDEPENDENT_OOS 판정이 세탁될 수 있음, 감사 로그 경로 경쟁 조건 (T2_01 MINOR-2·3)
- `T2_03`(위조 `REPORTED` 재개·anchor 경로 고정), `T3_01`–`T3_07` MINOR/NIT 항목 및 `review_attest.py --verify`의 `core.autocrlf` 줄바꿈 차이 처리<!-- PROGRESS:END -->

---

## 5. 개발 환경 빠른 시작 (Windows 11 · PowerShell 5.1)

```powershell
uv sync --dev
uv run python tools/validate_dag.py
uv run python tools/dev_gate.py --task <TASK_ID>
uv run python tools/dev_gate.py --phase-gate <PHASE>
```

- 저장소 경로에 비ASCII 문자가 있어서 `pyproject.toml`의 `dev-mode-exact = true`와 `editables>=0.6`을 유지해야 합니다.
- 파일 I/O는 항상 `encoding="utf-8"`로 하고, subprocess에는 `PYTHONUTF8=1`을 넘깁니다. 리소스 상한은 `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`입니다.
- 런타임 운영 안내는 [`README_OS.md`](README_OS.md), 최초 부트스트랩 절차는 [`plans/BOOTSTRAP_RUNBOOK.md`](plans/BOOTSTRAP_RUNBOOK.md)에 있습니다.
- 외부 저장소 `crypto_research`(`59e13d6`)와 `GenomicWQB`(`2f57dd2`)는 고정된 read-only 의존성입니다. 이 저장소의 어떤 코드도 두 저장소를 수정하지 않습니다.
