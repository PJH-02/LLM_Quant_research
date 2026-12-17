# Quant Research OS (V4.3.1-E1) — Universal Coding Agent Rules (`AGENTS.md`)

이 문서는 `C:\Users\박제형\Desktop\LLM_Quant_research` 저장소에서 작업하는 모든 코딩 에이전트(`agy`, `claude`, `codex`)와 오케스트레이터가 반드시 준수해야 하는 최상위 규칙이다.

---

## 1. 프로젝트 개요 및 정본 위치
- 본 저장소는 **V4.3.1-E1 Quant Research OS**의 개발 계획(`plans/`)과 신규 Python 코드(`core/`, `research/`, `skills/`, `evaluation/`, `adapters/`, `silos/`, `registry/`, `collaboration/`, `policies/`, `knowledge/`, `scripts/`, `tools/`, `tests/`)를 함께 호스팅한다.
- **실행 호스트**: Windows 11 Education 네이티브 (`DESKTOP-REUS64B`, 15.7GB RAM, 12 논리 코어, Python 3.12.2 + `uv`, Docker Desktop Tier A 샌드박스).
- **외부 고정(Read-Only) 저장소** — 절대 수정 금지:
  - `C:\Users\박제형\Desktop\crypto_research` (`main` 커밋 `59e13d6` 고정)
  - `C:\Users\박제형\Desktop\GenomicWQB` (`main` 커밋 `2f57dd2` 고정)

---

## 2. 필수 읽기 순서 및 컨텍스트 제한 (Token & Context Hygiene)
1. **오케스트레이터 (`agy / Gemini Neon`)**: `plans/00_MASTER_ORCHESTRATOR.md` → `plans/01_MODEL_AND_ORCHESTRATION_POLICY.md` → `plans/02_DEV_LOOP_ENGINEERING.md` → `plans/TASK_DAG.yaml` → 현재 Phase 파일(`plans/phases/P*.md`).
2. **구현/리뷰 워커**: 저장소 전체를 읽지 않는다. 반드시 **자신에게 할당된 3종 문서**만 읽는다:
   - `AGENTS.md` (본 파일)
   - 해당 Phase 계획서 (`plans/phases/P*.md`)
   - 할당된 단일 작업 명세 (`plans/tasks/T*.md`) 및 그 안의 `readonly_refs` 목록
3. 필요 시 정본 확인은 `README.md`, `00`~`09`, `11`의 해당 절만 부분 읽기(`StartLine`/`EndLine`)한다.

---

## 3. 절대 읽기·인용·수정 금지 경로 (`FORBIDDEN`)
다음 경로는 폐기 규칙, 중복 통합 사본, 또는 봉인/원본 자산이므로 **코딩 워커와 런타임 검색 인덱스 모두에서 읽기·인용·실행을 금지**한다:
- `V4.3.1_Canonical_Research_OS.md` (정본 통합 사본)
- `archive_v4_1/` (폐기된 V4.1 원본)
- `history/` (폐기·이전 정본 이력 및 diff)
- `A_appendix_archive_v4_1_reference_v4_3_1.md` (아카이브 발췌)
- `10_changelog_v4_3_1.md` (변경 이력; 정본 규칙이 아님)
- `V4.3.1_Freeze_Report.md` (검수 보고서; 워커는 읽지 않음)
- `C:\Users\박제형\Desktop\crypto_research\data\sealed\` 및 `2025+` 미승인 시장 데이터
- `C:\Users\박제형\Desktop\crypto_research` 및 `C:\Users\박제형\Desktop\GenomicWQB` 내 파일 생성/수정/삭제/체크아웃
- `GenomicWQB/server/{app,worker,submit_push,superalpha}.py` 런타임 import 및 `WqbApiClient.submit_alpha` / `POST /alphas/*/submit` 경로 호출

---

## 4. 불변 설계 원칙 (V4.3.1-E1 & 사용자 확정 결정)
모든 코드는 아래 원칙을 코드/테스트 레벨에서 강제해야 하며 재논쟁하지 않는다:
1. **`UD-01` 불확실·기준 미달 전략 기각**: `INCONCLUSIVE + REJECT`(`ECONOMIC_THRESHOLD_NOT_MET`, `INSUFFICIENT_EVIDENCE`)와 `REFUTED_IN_SCOPE`를 분리한다. `SIGNAL_POOL`, `DORMANT_UNLOVED`, `PILOT_ELIGIBLE`, `NEAR_MISS` 보존·재활성화 큐를 만들지 않는다.
2. **`UD-02` 연구자별 로컬 평가**: 중앙 Evaluation Authority, 전역 SQLite, 분산 lock, 실시간 전역 Evidence 예약을 만들지 않는다. 모든 평가·노출·cohort는 연구자 로컬에 기록하고 공유 Export로만 사후 집계한다.
3. **`UD-03` Own 종착점**: `LIVE_PILOT_READY → REPORTED(Candidate Report) → NEXT_RESEARCH`에서 종료한다. 자동 실거래 배포, `LIVE_PILOT` 추적, kill switch, netting을 구현하지 않는다.
4. **`UD-04` / `D-16` / `R-28` WQ 수동 제출**: `SUBMITTABLE → REPORTED → NEXT_RESEARCH`. 어떤 LLM·스케줄러·어댑터·워커도 BRAIN 제출 호출을 할 수 없다. `PENDING`/`ERROR`/미확인/fallback 결과는 절대 `SUBMITTABLE`로 기록하지 않는다.
5. **AI 실행 및 예산**: 런타임 LLM은 **구독 CLI (`agy`, `claude`, `codex`) 전용**이며 월간 USD API 예산을 두지 않는다. 일 호출 수·세션 시간·쿼터 소진 서킷브레이커로 제어하고 전체 CLI 소진 시 체크포인트 저장 후 중단한다.
6. **Own Crypto 비용·구간**: Stage 3 primary 비관 비용은 `perp:stress/robust_1`(왕복 수수료 10bp + 2틱 슬리피지)이며 `0% fee`는 참고 열로만 병기한다. Campaign 1 구간은 `Discovery = 2020-01-01 ~ 2021-12-31`(2020년 저유동 경고 태그), `IS = 2022-01-01 ~ 2024-12-31`, `OOS = 2025-01-01~`이다.
7. **WQ 2계층 계정 라우팅**: 1차 시뮬·핵심 지표(`METRIC_CHECKED`)는 다계정 풀, 2차 공식 검사·상관 검증(`SUBMISSION_CHECKED`~`SUBMITTABLE`)은 `research_consultant` 계정 전용으로 제한한다.
8. **Append-Only & Zero Mock**: 모든 원장 테이블은 SQLite `BEFORE UPDATE`/`BEFORE DELETE` 트리거로 수정을 차단한다. 조용한 fallback, 예외 삼킴, 하드코딩된 가짜 수치, 테스트 허용오차 완화를 금지한다.

---

## 5. Windows 11 / 16GB RAM / PowerShell 5.1 개발 규칙
1. **비ASCII 경로 대응**: 저장소 경로에 `박제형`이 포함되므로 `pyproject.toml`은 반드시 `[tool.hatch.build.targets.wheel] dev-mode-exact = true`와 `editables>=0.6`을 유지한다.
2. **UTF-8 강제**: 모든 파일 I/O는 `encoding="utf-8"`을 명시하고 subprocess 호출 시 `PYTHONUTF8=1`을 주입한다.
3. **PowerShell 5.1 호환**: 쉘 명령은 `&&` 대신 `;` + `$LASTEXITCODE` 검사를 사용하며, `<<` heredoc을 쓰지 않고 `--spec-file` 등 파일 인자를 사용한다.
4. **리소스 상한**: `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`, Docker Tier A 컨테이너는 `--memory=3g --cpus=2 --pids-limit=128 --network none --read-only`를 기본으로 한다.
5. **파일 잠금**: OS 파일 락 유틸(`core/file_lock.py`)은 `sys.platform == "win32"`에서 `msvcrt.locking`, POSIX에서 `fcntl.flock`을 사용한다.

---

## 6. Dev-Loop 및 교차 계열 리뷰 규칙
1. **소유 경로 제한 (`owned_paths`)**: 워커는 `plans/TASK_DAG.yaml`에 명시된 자신의 `owned_paths`만 생성·수정한다. 외부 파일 수정 시 `tools/dev_gate.py`가 즉시 실패한다.
2. **TDD 우선**: 구현 전 실패하는 테스트(`tests/...`)를 먼저 작성하고 구현 후 통과시킨다.
3. **로컬 검증 게이트**: 작업 완료 전 반드시 아래 명령이 exit code `0`으로 통과해야 한다:
   ```powershell
   uv run python tools/dev_gate.py --task <TASK_ID>
   ```
4. **교차 계열 코드 리뷰 (Mandatory Cross-Family Attestation)**:
   - 모든 태스크는 구현자와 **반드시 다른 모델 계열** (`google` / `anthropic` / `openai`)의 리뷰어가 `reviews/<TASK_ID>_review.md`와 `reviews/<TASK_ID>.attest.json`을 생성해야 병합할 수 있다.
   - 구현자는 자신의 작업에 대해 리뷰 파일이나 `.attest.json`을 생성·수정할 수 없다.

---

## 7. Zero-Human-Question 프로토콜
- **구현/리뷰 워커는 사용자에게 직접 질문하지 않는다.**
- 모든 설계·인터페이스 결정은 `plans/tasks/T*.md`와 `plans/00_MASTER_ORCHESTRATOR.md` §6 Fallback Table을 따른다.
- 명세 상 모순 또는 실제 환경 차단으로 진행 불가한 경우에만 `orca orchestration ask`로 오케스트레이터(`agy / Gemini Neon`)에게 질의한다. 오케스트레이터는 정본·Fallback Table로 즉시 해결하거나 필요 시 설계 담당(`claude / Opus 5.5 medium`)에게 국소 명세 보완을 위임한다.
