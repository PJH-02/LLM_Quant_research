# Task Spec: T0_01 — Repo Scaffold, `doc_manifest.yaml` & Dev-Loop Gates

## 1. Header Metadata
- **Task ID**: `T0_01`
- **Phase**: `P0`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[]`
- **Primary Agent**: `claude` / `claude-sonnet-5-5` (`effort: medium`, `family: anthropic`)
- **Fallback Agent**: `antigravity` / `gemini-4-hydrogen` (`effort: medium`, `family: google`)
- **Cross-Family Reviewers**: `codex / gpt-6.3-astra` (`openai`), `antigravity / gemini-4-neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: Windows 11 비ASCII 경로(`박제형`)에 안전한 `pyproject.toml`, 패키지 네임스페이스 스캐폴드, 문서 4계층 분류 매니페스트(`policies/doc_manifest.yaml`), 오케스트레이션 Dev-Loop 검증 도구 3종(`tools/validate_dag.py`, `tools/dev_gate.py`, `tools/review_attest.py`)을 구현한다.
- **정본 근거**: `00 §7`(D04 문서 계층), `05 §2`(최소 레포 구조), `04 §2`(Archive 검색 제외), `plans/02_DEV_LOOP_ENGINEERING.md`.
- **기존 참조**: `C:\Users\박제형\Desktop\crypto_research\pyproject.toml` (`dev-mode-exact = true` 패턴).

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths (쓰기 허용 — 이외 경로 수정 금지)**:
  - `pyproject.toml`
  - `uv.lock`
  - `README_OS.md`
  - `core/__init__.py`
  - `research/__init__.py`
  - `evaluation/__init__.py`
  - `adapters/__init__.py`
  - `silos/__init__.py`
  - `registry/__init__.py`
  - `collaboration/__init__.py`
  - `knowledge/__init__.py`
  - `tools/__init__.py`
  - `tools/dev_gate.py`
  - `tools/review_attest.py`
  - `tools/validate_dag.py`
  - `policies/doc_manifest.yaml`
  - `tests/__init__.py`
  - `tests/conftest.py`
  - `tests/unit/__init__.py`
  - `tests/unit/test_dev_gate.py`
- **Read-Only References**:
  - `AGENTS.md`
  - `plans/02_DEV_LOOP_ENGINEERING.md`
  - `plans/TASK_DAG.yaml`
  - `00_project_context_and_handoff_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `pyproject.toml`
- `name = "quant-research-os"`, `version = "0.1.0"`, `requires-python = ">=3.12"`
- `dependencies`:
  - `pydantic>=2.9.0`, `pyyaml>=6.0.4`, `jsonschema>=4.26.0`, `polars>=2.2.0`, `pyarrow>=26.0.1`, `numpy>=2.4.6`, `scipy>=1.17.1`, `statsmodels>=0.15.0`, `arch>=9.0.0`, `jinja2>=3.1.6`, `cryptography>=43.0.0`, `requests>=2.32.0`, `editables>=0.6`
- `[dependency-groups] dev`: `pytest>=9.2.0`, `ruff>=0.8.0`, `mypy>=1.13.0`, `types-PyYAML`, `types-requests`
- `[build-system]`: `requires = ["hatchling"]`, `build-backend = "hatchling.build"`
- `[tool.hatch.build.targets.wheel]`: `packages = ["core", "research", "evaluation", "adapters", "silos", "registry", "collaboration", "tools"]`, **`dev-mode-exact = true`** (비ASCII 사용자 경로 cp949 `.pth` 실패 방지).
- `[tool.pytest.ini_options]`: `markers = ["docker: tests requiring Docker Desktop daemon", "live_data: tests requiring external drives or credentials"]`, `testpaths = ["tests"]`.
- `[tool.ruff]`: `line-length = 100`, `target-version = "py312"`.

### 4.2 `policies/doc_manifest.yaml`
```yaml
schema_version: "1.0"
entries:
  - path: "V4.3.1_Canonical_Research_OS.md"
    doc_type: "ARCHIVE"
    researcher_indexable: false
  - path: "archive_v4_1/"
    doc_type: "ARCHIVE"
    researcher_indexable: false
  - path: "history/"
    doc_type: "ARCHIVE"
    researcher_indexable: false
  - path: "A_appendix_archive_v4_1_reference_v4_3_1.md"
    doc_type: "ARCHIVE"
    researcher_indexable: false
  - path: "10_changelog_v4_3_1.md"
    doc_type: "ARCHIVE"
    researcher_indexable: false
  - path: "V4.3.1_Freeze_Report.md"
    doc_type: "ARCHIVE"
    researcher_indexable: false
  - path: "00_project_context_and_handoff_v4_3_1.md"
    doc_type: "ACTIVE_SPEC"
    researcher_indexable: false
  # 00A, 01~09, 11, README.md 동일 등록 -> ACTIVE_SPEC, researcher_indexable: false
  # policies/*.yaml -> RUNTIME_POLICY, researcher_indexable: false
  # skills/**/*.md -> PROMPT, researcher_indexable: false
  # knowledge/atoms/ -> KNOWLEDGE_ATOM, researcher_indexable: true
```

### 4.3 `tools/validate_dag.py`
```python
from pathlib import Path
from dataclasses import dataclass

@dataclass(frozen=True)
class DagValidationResult:
    ok: bool
    task_count: int
    errors: list[str]

def load_dag(dag_path: Path) -> dict: ...
def is_ancestor(ancestors_map: dict[str, set[str]], a: str, b: str) -> bool: ...
def paths_overlap(path_a: str, path_b: str) -> bool: ...
def validate_dag(dag_path: Path, repo_root: Path) -> DagValidationResult: ...
def main(argv: list[str] | None = None) -> int: ...
```

### 4.4 `tools/review_attest.py`
```python
from pathlib import Path
from dataclasses import dataclass

VALID_FAMILIES: frozenset[str] = frozenset({"google", "anthropic", "openai"})

@dataclass(frozen=True)
class AttestationPayload:
    task_id: str
    implementer_family: str
    reviewer_family: str
    reviewer_agent: str
    reviewer_model: str
    verdict: str
    blocker_count: int
    git_head_sha: str
    diff_sha256: str
    review_sha256: str
    created_at_utc: str

def compute_worktree_diff_sha256(repo_root: Path, base_ref: str = "main", exclude_prefixes: tuple[str, ...] = ("reviews/",)) -> str: ...
def parse_review_frontmatter(review_path: Path) -> dict: ...
def create_attestation(task_id: str, implementer_family: str, reviewer_family: str, review_file: Path, out_file: Path, repo_root: Path, base_ref: str = "main") -> AttestationPayload: ...
def verify_attestation(task_id: str, attest_file: Path, repo_root: Path, dag_path: Path, base_ref: str = "main") -> tuple[bool, list[str]]: ...
def main(argv: list[str] | None = None) -> int: ...
```

### 4.5 `tools/dev_gate.py`
```python
from pathlib import Path

FORBIDDEN_ARCHIVE_REFS: tuple[str, ...] = (
    "V4.3.1_Canonical_Research_OS.md",
    "archive_v4_1",
    "history/",
    "A_appendix_archive_v4_1_reference_v4_3_1.md",
    "10_changelog_v4_3_1.md",
)
FORBIDDEN_WQB_MODULES: tuple[str, ...] = ("app", "worker", "submit_push", "superalpha")

def check_owned_paths(task_id: str, dag: dict, repo_root: Path, base_ref: str) -> list[str]: ...
def scan_forbidden_ast(repo_root: Path) -> list[str]: ...
def check_external_repos_clean(dag: dict) -> list[str]: ...
def run_gate(task_id: str | None, phase_gate: str | None, skip_docker: bool, base_ref: str, repo_root: Path) -> int: ...
def main(argv: list[str] | None = None) -> int: ...
```

---

## 5. Behavioral Invariants & Edge Cases
- **Archive 경로 AST 차단 예외**: `policies/doc_manifest.yaml`(데이터), `tests/`(검증 테스트), `tools/dev_gate.py`(차단 목록 자체)는 제외하고, `core/`, `research/`, `evaluation/`, `adapters/`, `silos/`, `registry/`, `collaboration/` 내 런타임 Python 코드가 금지 문자열·금지 WQB 모듈(`app`, `worker`, `submit_push`, `superalpha`) 또는 `submit_alpha`를 참조하면 즉시 실패한다(`adapters/genomic_wqb/nosubmit_client.py`의 오버라이드 정의부만 예외 허용).
- **Review Attestation 위변조 방지**: `compute_worktree_diff_sha256`는 `git diff <base_ref>...HEAD` + untracked(`reviews/` 제외) 파일 내용을 정렬해 SHA-256으로 계산하므로, 리뷰 후 코드가 1바이트라도 변경되면 `--verify`가 실패한다.
- **`base_ref` 없는 단일 커밋/브랜치 처리**: 테스트용 임시 Git repo나 `main`이 현재 브랜치일 때 `git merge-base` 폴백으로 에러 없이 diff를 계산한다.
- **한글 경로 인코딩**: 모든 `subprocess.run` 호출 시 `env={"PYTHONUTF8": "1", ...}` 및 `encoding="utf-8"`을 강제한다.

---

## 6. Zero-Question Fallback Decisions
- `uv sync` 시 네트워크 또는 특정 최신 마이너 버전 충돌이 나면 `pyproject.toml`의 `>=` 하한을 유지하면서 호환 최신 버전을 해결한다.
- `external_pins` 체크 시 만약 로컬 테스트 환경에서 외부 레포 경로가 존재하지 않으면(CI 가상환경) skip이 아닌 명시적 경고 플래그 `--allow-missing-external` 옵션으로만 우회하며 기본값은 존재 및 `git status` clean 검증이다.
- `tests/conftest.py`는 `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`, `PYTHONUTF8=1`을 세션 autouse fixture로 자동 설정한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_dev_gate.py`
1. `test_validate_dag_passes_canonical_dag`: 실제 `plans/TASK_DAG.yaml` 검증 통과, 사이클 0건, 병렬 `owned_paths` 충돌 0건, 교차 계열 리뷰어 확인.
2. `test_validate_dag_rejects_parallel_path_overlap`: 임시 DAG에서 조상-자손 관계 없는 두 태스크가 동일 파일/상위 폴더를 소유할 때 실패 확인.
3. `test_review_attest_rejects_same_family`: `implementer_family == reviewer_family`이면 exit non-zero 및 `.attest.json` 미생성.
4. `test_review_attest_detects_post_review_code_edit`: `create_attestation` 후 임시 repo 파일 수정 시 `verify_attestation`이 `False` 반환.
5. `test_dev_gate_rejects_unowned_path_edit`: `owned_paths` 밖 파일 수정 시 `check_owned_paths`가 에러 반환.
6. `test_scan_forbidden_ast_catches_submit_push_and_archive`: `submit_push` import나 `archive_v4_1` 참조가 들어간 더미 `.py` 스캔 시 에러 검출.
7. `test_doc_manifest_marks_archive_unindexable`: `policies/doc_manifest.yaml` 로드 시 모든 Archive 항목이 `researcher_indexable is False`인지 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv sync --dev
uv run pytest tests/unit/test_dev_gate.py -q
uv run python tools/validate_dag.py
uv run python tools/dev_gate.py --task T0_01
```
- **예상 결과**: 모든 테스트 PASS, `validate_dag.py` `OK (32 tasks)`, `dev_gate.py --task T0_01` exit code `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 위 20개 `owned_paths` 생성 완료, 타 파일 변경 0.
- `uv run python tools/dev_gate.py --task T0_01` exit `0`.
- 교차 계열 리뷰어(`codex / gpt-6.3-astra` 또는 `antigravity / gemini-4-neon`)가 `reviews/T0_01_review.md` 및 `reviews/T0_01.attest.json` 발급 (`blocker_count == 0`).
