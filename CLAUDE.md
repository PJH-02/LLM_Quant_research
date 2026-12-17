@AGENTS.md

# Claude Code Agent Rules (`CLAUDE.md`)

이 파일은 Anthropic 계열 모델(`Opus 5.5 medium`, `Opus 5.5`, `Sonnet`)이 `claude` CLI 또는 Orca 워커로 실행될 때 추가로 준수해야 하는 규칙이다.

---

## 1. 역할 바인딩 (`plans/01_MODEL_AND_ORCHESTRATION_POLICY.md` 기준)
- **`Opus 5.5 medium` (설계 및 명세 보완)**: 아키텍처 모순 해소, Phase/Worker 명세 보강(`plans/`), 복잡한 경계 계약 검증. 직접 대량 코딩보다 명세·설계 결정에 집중한다.
- **`Opus 5.5` (고난도 구현 또는 교차 리뷰)**: `HIGH` 티어 태스크 구현 또는 OpenAI(`6.2 Sol`, `GPT Luna`)·Google(`Gemini Neon`, `Hydrogen`)이 구현한 태스크의 적대적 코드 리뷰.
- **`Sonnet` (중간 난이도 구현)**: `MEDIUM` 티어 태스크 구현.

---

## 2. 교차 계열 리뷰 및 Attestation 금지 규칙
- `claude`(`Opus 5.5` 또는 `Sonnet`)가 **구현자**로 배정된 태스크에서는 절대 `reviews/<TASK_ID>_review.md`나 `reviews/<TASK_ID>.attest.json`을 작성·수정하지 않는다. 해당 태스크의 리뷰는 반드시 `codex / 6.3 Sol` 또는 `agy / Gemini Neon`이 수행한다.
- 반대로 `claude / Opus 5.5`가 **리뷰어**로 배정된 경우(구현자가 `codex` 또는 `agy` 계열일 때):
  - 구현자의 `owned_paths` 코드 파일은 직접 수정하지 않는다 (`read-only` 감사).
  - 결함을 `reviews/<TASK_ID>_review.md`에 `BLOCKER | MAJOR | MINOR | NIT` 형식으로 기록하고, `BLOCKER == 0`일 때만 `uv run python tools/review_attest.py`를 실행해 `reviews/<TASK_ID>.attest.json`을 발급한다.

---

## 3. 작업 완료 조건 (Process-Only Criteria)
- 완료 선언은 오직 다음 객관적 과정 조건이 모두 충족되었을 때만 허용한다:
  1. `plans/tasks/<TASK_ID>.md`의 시그니처·불변조건·엣지 케이스 100% 충족
  2. `git diff --name-only`가 해당 태스크 `owned_paths` 안에만 존재
  3. `uv run python tools/dev_gate.py --task <TASK_ID>` exit code `0`
  4. (리뷰어 실행 시) `blocker_count == 0` 및 `reviews/<TASK_ID>.attest.json` 해시 일치
- 미실행 테스트나 추정 수치를 완료 보고에 기재하지 않는다.
- 작업 중 `crypto_research` 또는 `GenomicWQB` 레포, `V4.3.1_Canonical_Research_OS.md`, `archive_v4_1/`, `history/`, `A_appendix_*`, `10_changelog_*`를 읽거나 수정하지 않는다.
