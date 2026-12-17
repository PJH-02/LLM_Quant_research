# 01. Model Allocation & Orca Orchestration Policy

- **목적**: 개발 오케스트레이션 과정에서 어떤 에이전트/모델이 어떤 역할을 맡고, 어떤 교차 리뷰·에스컬레이션·쿼터 폴백·Orca 디스패치 규칙을 따르는지 결정론적으로 정의한다.

---

## 1. 모델-역할 배정 매트릭스 (확정판 — Q10)

런타임과 개발 오케스트레이션 모두 **3대 구독 CLI(`agy`, `claude`, `codex`)**만 사용한다. `opencode`는 에이전트 CLI 혼동 및 관리 분산을 막기 위해 **공식 제외**한다.

| 역할 | 에이전트 CLI | 모델 | 계열 (`family`) | 책임 범위 및 제약 |
|---|---|---|---|---|
| **오케스트레이터 (순수 조율)** | `agy` | `Gemini Neon` | `google` | DAG 스케줄링, 워크트리 생성, 워커 디스패치, 리뷰 게이트 검증, 머지/회귀. **직접 소스 코드 작성 금지.** |
| **설계 및 명세 보완** | `claude` | `Opus 5.5 medium` | `anthropic` | 아키텍처 설계, `T*.md` 명세 보강, 모순 해결(Mini-Spec Amendment). |
| **고난도 구현 (`HIGH`)** | `claude` 또는 `codex` | `Opus 5.5` / `6.2 Sol` | `anthropic` / `openai` | 금융 불변식, 보안 경계, 샌드박스, Judge, 상태 머신, 코어 통계/어댑터. (`agy/Gemini Neon`은 두 계열 모두 한도 소진 시에만 격리 워커로 투입) |
| **중간 난이도 구현 (`MEDIUM`)** | `claude` 또는 `agy` | `Sonnet` / `Hydrogen` | `anthropic` / `google` | 표준 CRUD, 프롬프트/컨텍스트 컴파일러, CLI 래퍼, 벤치마크 리포트, 회고 파이프라인. |
| **저난도 구현 (`LOW`)** | `codex` 또는 `agy` | `GPT Luna` / `Hydrogen` | `openai` / `google` | 정형 YAML/JSON 픽스처 생성, 스모크/E2E 래퍼, PowerShell 보조 스크립트. |
| **코드 리뷰 (교차 계열 강제)** | `claude` / `agy` / `codex` | `Opus 5.5` / `Gemini Neon` / `6.3 Sol` | 구현자와 **다른 계열** | 적대적 스펙/보안/회계 감사 및 `reviews/<TASK_ID>.attest.json` 발급. |

> **오케스트레이터 쿼터 보호 원칙**: `agy / Gemini Neon`은 오케스트레이터 역할의 가용성을 최우선 보존하기 위해 평상시 `HIGH` 구현에 투입하지 않는다. `Opus 5.5`와 `6.2 Sol`이 모두 쿼터 소진일 때만 최후 폴백 구현자로 투입한다.

### 검증된 Orca CLI `--agent` / `--model` ID 매핑 (`orca agent installed` & `orca agent models` 실측)
| 논리 역할/모델명 | Orca `--agent` | Orca `--model` | 계열 (`family`) |
|---|---|---|---|
| Gemini Neon | `antigravity` | `gemini-4-neon` | `google` |
| Hydrogen | `antigravity` | `gemini-4-hydrogen` | `google` |
| Opus 5.5 medium / Opus 5.5 | `claude` | `claude-opus-5-5` | `anthropic` |
| Sonnet | `claude` | `claude-sonnet-5-5` | `anthropic` |
| 6.3 Sol (리뷰어) | `codex` | `gpt-6.3-astra` | `openai` |
| 6.2 Sol (고난도 구현) | `codex` | `gpt-6.2-sol` | `openai` |
| GPT Luna (저난도 구현) | `codex` | `gpt-6-luna` | `openai` |

---

## 2. 난이도 분류 기준 (`HIGH` / `MEDIUM` / `LOW`)
태스크 티어는 `plans/TASK_DAG.yaml`에 고정되어 있으며 다음 기준을 따른다:
- **`HIGH`**:
  - PIT/누출/비용/회계/통계 불변식 포함 (`T0_02`, `T1B_01`, `T1B_05`, `T1B_06`, `T1B_07`, `T1B_08`, `T3_01`, `T3_03`, `T3_05`)
  - OS 권한, SQLite append-only, 예산 동시성, Zone B 신뢰 경계, No-Submit 물리 차단 (`T0_03`, `T0_04`, `T1A_01`, `T1A_04`, `T2_01`, `T2_02`, `T3_06`)
  - 다중 모듈 비동기/실패 복구 상태 머신 (`T1B_03`, `T1B_04`)
- **`MEDIUM`**:
  - 스캐폴드/게이트 CLI, Zone 스크립트, Ingestor, CLI 게이트웨이, FTS5 스토어, Baseline 러너, 리포트/회고/벤치마크 (`T0_01`, `T0_05`, `T0_06`, `T0_07`, `T1A_02`, `T1A_03`, `T1B_02`, `T1B_09`, `T2_03`, `T3_02`, `T3_04`)
- **`LOW`**:
  - 픽스처 스위트 및 오케스트레이션 스모크/카나리/rclone 래퍼 (`T1A_05`, `T2_04`, `T3_07`)

---

## 3. 교차 계열 코드 리뷰 매트릭스 (Hard Cross-Family Matrix)

모든 태스크는 **실제 구현을 수행한 모델 계열(`actual_implementer_family`)**과 리뷰어 계열(`reviewer_family`)이 달라야 한다. `HIGH` 태스크는 가능하면 **설계자(`anthropic`)·구현자·리뷰어 3자 분리**를 우선한다.

| 실제 구현자 (`actual_implementer_family`) | 1순위 리뷰어 (`primary_reviewer`) | 2순위 리뷰어 (`fallback_reviewer`) | 금지되는 리뷰어 |
|---|---|---|---|
| `anthropic` (`Opus 5.5` / `Sonnet`) | `codex` / `6.3 Sol` (`openai`) | `agy` / `Gemini Neon` (`google`) | 모든 `anthropic` 모델 |
| `openai` (`6.2 Sol` / `GPT Luna`) | `claude` / `Opus 5.5` (`anthropic`) | `agy` / `Gemini Neon` (`google`) | 모든 `openai` 모델 |
| `google` (`Hydrogen` / `Gemini Neon`) | `codex` / `6.3 Sol` (`openai`) | `claude` / `Opus 5.5` (`anthropic`) | 모든 `google` 모델 |

- **3자 분리 예시 (`HIGH` 태스크)**: 설계 `anthropic (Opus 5.5 medium)` → 구현 `openai (6.2 Sol)` → 리뷰 `google (Gemini Neon)` 또는 반대로 구현 `anthropic (Opus 5.5)` → 리뷰 `openai (6.3 Sol)`.
- `tools/review_attest.py`는 `implementer_family == reviewer_family`이면 무조건 exit code `1`로 attestation 발급을 거부한다.

---

## 4. Orca 오케스트레이션 디스패치 규약 (Windows PowerShell 5.1)

1. **실행 파일 해석**: 모든 명령은 `$env:ORCA_CLI_COMMAND` (`C:\Users\박제형\AppData\Local\Programs\orca\resources\bin\orca.exe`)를 사용한다.
2. **Run 초기화 (세션 시작 1회)**:
   ```powershell
   $ORCA = $env:ORCA_CLI_COMMAND
   & $ORCA orchestration run-create --environment local --objective "Quant Research OS V4.3.1-E1 Phase 0-3 Build" --json
   ```
3. **워커 브리프 파일 생성**: PowerShell 5.1에서 `<<` heredoc을 금지한다. 오케스트레이터는 `scratch/<TASK_ID>_brief.md` 파일을 생성한 뒤 `--spec-file`로 전달한다.
4. **워커 실행 (독립 Git Worktree + 동시 최대 2~3개)**:
   ```powershell
   & $ORCA orchestration worker-start --environment local --task-title "<TASK_ID>" --worktree new-child --name "<TASK_ID>" --agent "<agent>" --model "<model>" --effort "<effort>" --spec-file "scratch\<TASK_ID>_brief.md" --json
   ```
   - 병렬 Wave 내 최대 **3개**(Docker 포함 시 **2개**)까지만 동시 기동하고 턴을 종료해 Orca 리액티브 웨이크업을 대기한다.
5. **워커 브리프 필수 포함 항목**:
   - 읽어야 할 3문서: `AGENTS.md`, `plans/phases/<PHASE>.md`, `plans/tasks/<TASK_ID>.md`
   - 쓰기 허용 `owned_paths` 목록 (다른 파일 수정 절대 금지)
   - 금지 경로 리마인더 (`V4.3.1_Canonical_Research_OS.md`, `archive_v4_1/`, `history/`, `A_appendix*`, `10_changelog*`, `crypto_research`, `GenomicWQB`)
   - 종료 전 필수 명령: `uv run python tools/dev_gate.py --task <TASK_ID>`
6. **리뷰 워커 디스패치 (구현 워커의 동일 worktree 재사용)**:
   - 구현 워커 완료 후 `--worktree name:<TASK_ID>`로 리뷰 워커(`--agent`/`--model` 교차 계열)를 띄워 `reviews/<TASK_ID>_review.md`와 `reviews/<TASK_ID>.attest.json`을 생성하게 한다.
7. **정리**: 머지 완료 후 `& $ORCA orchestration worker-release --dispatch <id>`로 터미널을 해제한다.

---

## 5. 에스컬레이션 및 구독 CLI 쿼터 폴백 상태 머신

### 5.1 실패 에스컬레이션 (`R-16` 무한 루프 금지)
- **Attempt 1 (`Primary`)**: `TASK_DAG.yaml`의 `primary_agent` 실행.
- **Attempt 2 (`Retry`)**: 테스트 또는 리뷰 `BLOCKER`로 실패 시 동일 워커에게 실패 로그를 전달해 1회 수정 시도.
- **Attempt 3 (`Escalate`, 최대 1회)**: 2회 연속 실패 시 티어 상향(`LOW → MEDIUM → HIGH` 중 타 계열 모델)으로 새 워커를 1회 에스컬레이션한다.
  - `HIGH` 태스크가 2회 연속 실패하면 즉시 `claude / Opus 5.5 medium`에 원인 분석 및 **Mini-Spec Amendment**(`plans/tasks/<TASK_ID>.md` 국소 보완)를 먼저 요청한 후, 1회 재구현한다.
- **종료 한도**: 에스컬레이션 후에도 실패하면 무한 재시도하지 않고 `plans/.orchestrator_state.json`의 `blocked_tasks`에 실패 로그를 기록한다.

### 5.2 구독 CLI 쿼터 소진 서킷브레이커
워커 응답이나 stderr에 `rate limit`, `quota exceeded`, `usage limit`, `429`, `session limit`이 감지되면:
1. 오케스트레이터는 `plans/.orchestrator_state.json`의 `cli_quota_status.<agent>`를 `EXHAUSTED`로 마킹한다 (기본 쿨다운 `3600`초 또는 CLI가 반환한 리셋 시각).
2. 해당 태스크는 `TASK_DAG.yaml`의 `fallback_agent`로 재라우팅한다.
   - 만약 `fallback_agent`의 CLI도 `EXHAUSTED`이면 같은 티어의 **남은 가용 계열**을 선택한다 (단, `agy / Gemini Neon`은 오케스트레이터 자신과 리뷰어 용량을 위해 최후 보루로만 사용).
3. 리뷰 단계에서 1순위 리뷰어 CLI가 `EXHAUSTED`면 **구현자와 다른 계열인 2순위 리뷰어**로 즉시 전환한다.
4. 만약 `agy`, `claude`, `codex` **3개 CLI 모두 `EXHAUSTED`**이거나(또는 가용 계열이 구현자 계열뿐이라 교차 리뷰가 불가능하면), 즉시 모든 신규 디스패치를 정지하고 `plans/.orchestrator_state.json`을 저장한 뒤 종료한다.

---

## 6. Day-1 CLI Pre-Flight Check (오케스트레이션 시작 직전 필수 확인)
현재 Windows 호스트 환경 조사 결과 `codex`와 `gemini` 바이너리는 npm 경로에서 확인되었으나 `claude` CLI는 기본 PATH에서 확인되지 않았다(Orca 내부 설정 또는 별도 경로 가능). 따라서 메인 오케스트레이터는 `T0_01` 실행 직전 다음 Pre-Flight를 1회 수행한다:
1. `orca status --json` 및 `orca host list --json` 확인.
2. `claude`, `codex`, `agy` 에이전트에 대해 각각 최소 1회 read-only readiness probe(`"Reply OK"`) 또는 Orca 설정 확인.
3. 만약 `claude` CLI가 로컬 호스트에서 미설치/인증 미완료 상태라면 즉시 `plans/.orchestrator_state.json`에 `cli_quota_status.claude = "UNAVAILABLE"`로 기록하고:
   - `BOOTSTRAP_RUNBOOK.md` §1 안내에 따라 사용자에게 1회 설치/로그인을 요청하거나(설계/구현을 진행해야 할 경우),
   - 사용자의 명시적 사전 허가가 있는 경우에만 `codex`/`agy` 교차 매트릭스로 진행 가능한 태스크부터 착수한다.
