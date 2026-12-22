@AGENTS.md

# Claude Code Agent Rules (`CLAUDE.md`)

이 파일은 Anthropic 계열 모델(`Opus 5.5 medium`, `Opus 5.5`, `Sonnet`)이 `claude` CLI 또는 Orca 워커로 실행될 때 추가로 준수해야 하는 규칙이다.

---

## 1. 역할 바인딩 (`docs/04_TEAM_COLLABORATION.md` 기준)
- **`Opus 5.5 medium` (설계 및 명세)**: 아키텍처 정리, 리팩토링 명세 작성, 경계 계약 검증. 직접 대량 코딩보다 설계·명세 결정에 집중한다.
- **`Opus 5.5` (고난도 구현 또는 교차 리뷰)**: 고난도 태스크 구현 또는 OpenAI(`6.2 Sol`, `GPT Luna`, `6.3 Astra`)·Google(`Gemini Neon`, `Hydrogen`)이 구현한 변경의 read-only 적대적 코드 리뷰.
- **`Sonnet` (중간 난이도 구현)**: 제한된 범위의 기능·테스트·정리 작업 구현.

---

## 2. 교차 계열 리뷰 규칙
- `claude`(`Opus 5.5` 또는 `Sonnet`)가 **구현자**로 배정된 변경은 반드시 `codex` 또는 `agy / Gemini Neon`이 리뷰한다.
- 반대로 `claude / Opus 5.5`가 **리뷰어**로 배정된 경우:
  - 구현자의 소스 코드는 직접 수정하지 않는다 (`read-only` 감사).
  - 결함을 `BLOCKER | MAJOR | MINOR | NIT` 형식으로 근거 파일·라인과 함께 보고한다.

---

## 3. 작업 완료 조건
1. 할당된 명세의 범위·불변 원칙(`docs/02_DESIGN_INTENT.md`)·엣지 케이스 충족
2. 요청된 파일 범위 밖 수정 없음
3. `uv run python tools/dev_gate.py --repo-check --skip-docker` (코드 변경 시) exit code `0`
4. 미실행 테스트나 추정 수치를 완료 보고에 기재하지 않는다.
5. `crypto_research`, `GenomicWQB`, 봉인 데이터(`2025+`), 폐기 아카이브를 읽거나 수정하지 않는다.
