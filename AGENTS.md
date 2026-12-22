# Quant Research OS (V4.3.1-E1) — Universal Coding Agent Rules (`AGENTS.md`)

이 문서는 `C:\Users\박제형\Desktop\LLM_Quant_research` 저장소에서 작업하는 모든 코딩 에이전트(`agy`, `claude`, `codex`)와 오케스트레이터가 반드시 준수해야 하는 최상위 규칙이다.

---

## 1. 프로젝트 개요 및 외부 고정 자산
- 본 저장소는 **V4.3.1-E1 Quant Research OS** 코드, 런타임 정책(`policies/`), 스킬 프롬프트(`skills/`), 지식 원자(`knowledge/`), 통합 문서(`docs/`)를 호스팅한다.
- **실행 호스트**: Windows 11 Education 네이티브 (`DESKTOP-REUS64B`, 15.7GB RAM, 12 논리 코어, Python 3.12.2 + `uv`, Docker Desktop Tier A 샌드박스).
- **외부 고정(Read-Only) 저장소** — 절대 수정 금지:
  - `C:\Users\박제형\Desktop\crypto_research` (`main` 커밋 `59e13d6` 고정)
  - `C:\Users\박제형\Desktop\GenomicWQB` (`main` 커밋 `2f57dd2` 고정)

---

## 2. 문서 읽기 순서 (Context Hygiene)
- 저장소 전체를 무작정 읽지 않는다. 작업 전 필요한 문서만 읽는다:
  1. `AGENTS.md` (본 파일) 및 `README.md`
  2. `docs/01_ARCHITECTURE.md` (최신 설계·디렉토리 맵·CLI 진입점)
  3. `docs/02_DESIGN_INTENT.md` (구현 의도·불변 가드)
  4. `docs/03_REMAINING_WORK.md` (실운영 Blocker·후속 하드닝)
  5. `docs/04_TEAM_COLLABORATION.md` (협업·온보딩·3계열 에이전트 역할)
- 이전 설계 정본(`00`~`11`), `plans/`, `reviews/`, 아카이브는 작업 트리에서 제거되었으며 Git 이력(`b0e3cf0`)에만 존재한다. 에이전트는 이를 복원·인용·인덱싱하지 않는다.

---

## 3. 절대 읽기·인용·수정·호출 금지 (`FORBIDDEN`)
- `C:\Users\박제형\Desktop\crypto_research\data\sealed\` 및 `2025+` 미승인 시장 데이터
- `C:\Users\박제형\Desktop\crypto_research` 및 `C:\Users\박제형\Desktop\GenomicWQB` 내 파일 생성/수정/삭제/체크아웃
- `GenomicWQB/server/{app,worker,submit_push,superalpha}.py` 런타임 import 및 `WqbApiClient.submit_alpha` / `POST /alphas/*/submit` 경로 호출
- 폐기 아카이브 경로 패턴(`policies/doc_manifest.yaml` `ARCHIVE` 항목)을 런타임 검색 인덱스나 소스 코드에 참조·추가하는 행위
- `skills/**/*.md`를 Ed25519 승인 절차 없이 임의 수정·이동하는 행위 (`policies/skill_manifest.yaml` SHA-256 고정)

---

## 4. 불변 설계 원칙 (V4.3.1-E1 & 사용자 확정 결정)
모든 코드는 아래 원칙을 코드/테스트 레벨에서 강제해야 하며 재논쟁하지 않는다:
1. **`UD-01` 불확실·기준 미달 전략 기각**: `INCONCLUSIVE + REJECT`와 `REFUTED_IN_SCOPE`를 분리한다. `SIGNAL_POOL`, `DORMANT_UNLOVED`, `PILOT_ELIGIBLE`, `NEAR_MISS` 보존·재활성화 큐를 만들지 않는다.
2. **`UD-02` 연구자별 로컬 평가**: 중앙 Evaluation Authority, 전역 SQLite, 분산 lock, 실시간 전역 Evidence 예약을 만들지 않는다. 모든 평가·노출·cohort는 연구자 로컬에 기록하고 공유 Export로만 사후 집계한다.
3. **`UD-03` Own 종착점**: `LIVE_PILOT_READY → REPORTED(Candidate Report) → NEXT_RESEARCH`에서 종료한다. 자동 실거래 배포, `LIVE_PILOT` 추적, kill switch, netting을 구현하지 않는다.
4. **`UD-04` / `D-16` / `R-28` WQ 수동 제출**: `SUBMITTABLE → REPORTED → NEXT_RESEARCH`. 어떤 LLM·스케줄러·어댑터·워커도 BRAIN 제출 호출을 할 수 없다. `PENDING`/`ERROR`/미확인/fallback 결과는 절대 `SUBMITTABLE`로 기록하지 않는다.
5. **AI 실행 및 예산**: 런타임 LLM은 **구독 CLI (`agy`, `claude`, `codex`) 전용**이며 월간 USD API 예산을 두지 않는다. 유료 API 키 환경변수를 제거하고 일 호출 수·세션 시간·쿼터 소진 서킷브레이커로 제어한다.
6. **Own Crypto 비용·구간**: Stage 3 primary 비관 비용은 `perp:stress/robust_1`(왕복 수수료 10bp + 2틱 슬리피지)이며 `0% fee`는 참고 열로만 병기한다. Campaign 1 구간은 `Discovery = 2020-01-01 ~ 2021-12-31`(2020년 저유동 경고 태그), `IS = 2022-01-01 ~ 2024-12-31`, `OOS = 2025-01-01~`이다.
7. **WQ 2계층 계정 라우팅**: 1차 시뮬·핵심 지표(`METRIC_CHECKED`)는 다계정 풀, 2차 공식 검사·상관 검증(`SUBMISSION_CHECKED`~`SUBMITTABLE`)은 `research_consultant` 계정 전용으로 제한한다.
8. **Append-Only & Zero Mock**: 모든 원장 테이블은 SQLite `BEFORE UPDATE`/`BEFORE DELETE` 트리거로 수정을 차단한다. 조용한 fallback, 예외 삼킴, 하드코딩된 가짜 수치, 테스트 허용오차 완화를 금지한다.

---

## 5. Windows 11 / 16GB RAM / PowerShell 5.1 개발 규칙
1. **비ASCII 경로 대응**: 저장소 경로에 `박제형`이 포함되므로 `pyproject.toml`은 반드시 `[tool.hatch.build.targets.wheel] dev-mode-exact = true`와 `editables>=0.6`을 유지한다.
2. **UTF-8 강제**: 모든 파일 I/O는 `encoding="utf-8"`을 명시하고 subprocess 호출 시 `PYTHONUTF8=1`을 주입한다.
3. **PowerShell 5.1 호환**: 쉘 명령은 `&&` 대신 `;` + `$LASTEXITCODE` 검사를 사용하며, `<<` heredoc을 쓰지 않고 `--spec-file` 등 파일 인자를 사용한다.
4. **리소스 상한**: `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`, Docker Tier A 컨테이너는 `--memory=3g --cpus=2 --pids-limit=128 --network none --read-only`를 기본으로 한다.
5. **파일 잠금**: OS 파일 락 유틸(`src/core/file_lock.py`)은 `sys.platform == "win32"`에서 `msvcrt.locking`, POSIX에서 `fcntl.flock`을 사용한다.

---

## 6. 검증 게이트 및 3계열 교차 리뷰
1. **로컬 검증 게이트**: 코드 수정 완료 전 아래 명령이 exit code `0`으로 통과해야 한다:
   ```powershell
   uv run python tools/dev_gate.py --repo-check --skip-docker
   ```
   (Docker 기동 시 `--skip-docker` 제외.)
2. **교차 계열 코드 리뷰 (Mandatory Cross-Family Validation)**:
   - 오케스트레이터(`google / gemini-4-neon`), 설계(`anthropic / claude-opus-5-5 medium`), 구현(`openai` / `anthropic` / `google`), 리뷰어(구현자와 **다른 모델 계열**) 역할을 분리한다.
   - 구현자는 자신의 코드 변경을 승인·병합하지 않는다.
3. **명시적 승인 없는 외부 반영 금지**: 사용자의 명시적 지시 없이 `git push`, 원격 저장소 변경, 라이브 BRAIN/Drive 접근을 수행하지 않는다.
