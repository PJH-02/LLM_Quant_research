# 02. Agentic Coding Dev-Loop Engineering Specification

- **목적**: 코딩 워커와 오케스트레이터가 매일 반복 실행하는 **6단계 자율 개발 루프**와, 이를 강제하는 결정론적 게이트 도구(`tools/dev_gate.py`, `tools/review_attest.py`, `tools/validate_dag.py`)의 정확한 사양을 정의한다.

---

## 1. 6단계 자율 개발 루프 (Autonomous Dev-Loop)

```mermaid
flowchart LR
  S1["1. Worktree Claim"] --> S2["2. Failing Test First (TDD)"]
  S2 --> S3["3. Minimal Implementation"]
  S3 --> S4["4. Local dev_gate.py (Exit 0)"]
  S4 --> S5["5. Cross-Family Review & Attest"]
  S5 --> S6["6. Rebase / Merge / Phase Gate"]
  S4 -- Fail --> S3
  S5 -- "BLOCKER > 0" --> S3
```

1. **Worktree Claim**: 오케스트레이터가 `main`의 최신 커밋에서 `task/<TASK_ID>-<slug>` 브랜치와 Orca worktree를 생성한다.
2. **Failing Test First (TDD)**: 구현 워커는 먼저 `plans/tasks/<TASK_ID>.md` §7의 테스트 파일을 작성해 실패를 확인한다.
3. **Minimal Implementation**: 오직 `owned_paths` 내부 파일만 작성해 테스트를 통과시킨다. 불필요한 주변 파일 리팩터링이나 스코프 외 파일 수정을 금지한다.
4. **Local `dev_gate.py`**: 구현 워커는 완료 전 반드시 `uv run python tools/dev_gate.py --task <TASK_ID>`를 실행해 exit code `0`을 획득한다.
5. **Cross-Family Review & Attestation**: 오케스트레이터가 동일 worktree에 **구현자와 다른 계열**의 리뷰어 워커를 투입한다. 리뷰어는 `reviews/<TASK_ID>_review.md`를 작성하고 `BLOCKER == 0`일 때 `uv run python tools/review_attest.py`로 `reviews/<TASK_ID>.attest.json`을 생성한다.
6. **Orchestrator Rebase, Attest Verify & Merge**:
   - 오케스트레이터는 worktree의 `git diff` SHA-256과 `.attest.json`의 `diff_sha256`·`implementer_family != reviewer_family`·`blocker_count == 0`을 검증한다.
   - `main`에 fast-forward 또는 `--no-ff`로 병합하고 전체 회귀 테스트(`uv run pytest -q -m "not docker"` 또는 Docker 포함 전체 게이트)를 통과시킨다.

---

## 2. `tools/dev_gate.py` 정밀 명세 (`T0_01`에서 구현)

### CLI 인터페이스
```text
uv run python tools/dev_gate.py --task <TASK_ID> [--phase-gate <PHASE>] [--skip-docker] [--base-ref main]
```

### 7대 결정론적 검사 항목 (하나라도 실패 시 Exit Code `1`)
1. **`validate_dag` 무결성 확인**: `plans/TASK_DAG.yaml` 스키마·사이클·병렬 `owned_paths` 비중복 검증 통과.
2. **Strict `owned_paths` 경계 검사**:
   - `git diff --name-only <base-ref>...HEAD` 및 untracked 파일(`git status --porcelain`)을 합산한다.
   - 모든 변경/추가 파일이 해당 태스크의 `owned_paths`(또는 리뷰 단계 예외 시 `reviews/<TASK_ID>_review.md`, `reviews/<TASK_ID>.attest.json`)에 매칭되어야 한다. 범위 밖 파일이 1건이라도 있으면 FAIL.
3. **정적 린트 및 포맷 검사**:
   - `uv run ruff check` (변경된 Python 파일 및 `core/ research/ evaluation/ adapters/ silos/ registry/ collaboration/ tools/`)
   - `uv run ruff format --check`
4. **엄격 타입 검사**:
   - `uv run mypy` (`--ignore-missing-imports`는 외부 `crypto_research`/`GenomicWQB` 동적 경로에만 제한 허용, 신규 코드는 엄격 타입)
5. **금지 경로·금지 Import AST 감사**:
   - 신규 `.py` 파일 전체의 AST를 파싱하여:
     - `GenomicWQB.server.{app, worker, submit_push, superalpha}` 또는 `submit_alpha` 문자열/호출이 `adapters/genomic_wqb/nosubmit_client.py`(차단 정의 자체)와 테스트 파일(`tests/`) 외부에 존재하면 FAIL.
     - `V4.3.1_Canonical_Research_OS.md`, `archive_v4_1`, `history`, `A_appendix_archive_v4_1_reference_v4_3_1.md`, `10_changelog_v4_3_1.md` 경로 문자열이 런타임 인덱서/로더 코드에 하드코딩되면 FAIL.
     - `ALPHA_UNSEAL` 환경변수 쓰기 코드가 `evaluation/zone_b/` 테스트 픽스처 외 런타임 에이전트/Researcher 경로에 있으면 FAIL.
6. **외부 고정 레포 무결성 확인**:
   - `C:\Users\박제형\Desktop\crypto_research`와 `C:\Users\박제형\Desktop\GenomicWQB`의 `git status --porcelain`에 신규 변경이 추가되지 않았음을 확인(단, 기존 `LLM_Quant_research` 외 레포의 읽기 전용 상태 보장; `crypto_research` `main` HEAD == `59e13d6`, `GenomicWQB` `main` HEAD == `2f57dd2` 확인, 만약 사용자가 사전에 로컬 미커밋 데이터를 보유한 경우 pre-run snapshot 대비 신규 diff 0건 확인).
7. **단위·불변식 테스트 실행**:
   - `TASK_DAG.yaml`의 `acceptance_cmd` 실행.
   - `requires_docker: true`이고 `--skip-docker` 미지정 시 `docker info` 확인 후 `@pytest.mark.docker` 포함 실행. (`--phase-gate` 지정 시 해당 Phase 이하 전체 테스트 실행).

---

## 3. `tools/review_attest.py` 정밀 명세 (`T0_01`에서 구현)

### 리뷰 문서 형식 (`reviews/<TASK_ID>_review.md`)
리뷰어 워커는 반드시 아래 YAML 프런트매터와 구조화 본문을 작성한다:
```markdown
---
task_id: T0_03
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: 6.3 Sol
verdict: PASS   # PASS | FAIL
blocker_count: 0
major_count: 0
---
## Findings
- (없으면 "No BLOCKER or MAJOR findings.")
## Verification Summary
- 실행한 명령 및 관찰 결과
```

### Attestation 생성 CLI
```text
uv run python tools/review_attest.py --task <TASK_ID> --implementer-family <fam> --reviewer-family <fam> --review-file reviews/<TASK_ID>_review.md [--base-ref main]
```
- **검증 규칙**:
  1. `implementer_family` != `reviewer_family` (`{"google", "anthropic", "openai"}` 중 서로 달라야 함).
  2. `review_file`의 YAML 프런트매터 `verdict == "PASS"` 및 `blocker_count == 0`.
  3. 현재 워크트리 diff 바이트의 SHA-256(`diff_sha256`), `HEAD` SHA(`git_head_sha`), `review_file` SHA-256(`review_sha256`) 계산.
  4. `reviews/<TASK_ID>.attest.json` 기록.
- **검증 모드 (`--verify`)**:
  - 오케스트레이터가 병합 직전 `uv run python tools/review_attest.py --verify --task <TASK_ID> --base-ref main`을 호출해 `diff_sha256` 일치 여부와 교차 계열 규칙을 재검증한다. 구현자가 리뷰 이후 코드를 수정하면 `diff_sha256` 불일치로 즉시 실패하며 재리뷰를 강제한다.

---

## 4. `tools/validate_dag.py` 정적 검증 규약 (`T0_01`에서 구현)
- `plans/TASK_DAG.yaml`과 `plans/tasks/*.md`를 읽어 다음 4가지를 검사한다:
  1. 모든 태스크의 `spec_file`이 실제 존재하고 역으로 `plans/tasks/T*.md`가 빠짐없이 등록됨.
  2. 위상 정렬(Topological Sort)로 순환 의존성(`cycle`) 0건 확인.
  3. 병렬 가능 태스크 쌍 `(A, B)`(서로 조상-자손 관계가 아닌 모든 쌍)에 대해 `owned_paths`의 경로 정규화 집합이 **완전 서로소(disjoint)** 인지 확인 (동일 경로 및 상위 디렉터리 접두사 충돌 금지).
  4. 모든 태스크의 `reviewer_candidates` 내 모든 후보가 `primary_agent.family`와 다른 계열인지 확인.

---

## 5. Windows 11 / 16GB RAM 개발 환경 체크리스트
- Python 패키지 관리는 **전적으로 `uv`** (`uv sync`, `uv run pytest`, `uv run ruff`, `uv run mypy`)만 사용한다.
- `pyproject.toml`에 `dev-mode-exact = true`가 없으면 `C:\Users\박제형` 비ASCII 경로에서 editable package import가 깨질 수 있으므로 절대 삭제하지 않는다.
- 16GB RAM 환경에서 OOM 방지를 위해 pytest 실행 시 `pytest-xdist` 병렬을 남용하지 않고(`-n 2` 이하 또는 직렬), Polars 테스트는 `POLARS_MAX_THREADS=4`로 제한한다.
- 모든 `reviews/` 산출물은 머지 이력 보존을 위해 Git에 커밋하거나, 오케스트레이터 병합 시 포함하여 감사 추적을 남긴다.
