"""TDD tests for T0_01 dev-loop gate tools (spec §7)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tools import dev_gate, review_attest, validate_dag

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV = {**os.environ, "PYTHONUTF8": "1"}


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=ENV,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "tester")
    _git(path, "config", "commit.gpgsign", "false")
    (path / "base.txt").write_text("base\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "base")
    return path


def _task(
    owned: list[str],
    depends_on: list[str] | None = None,
    family: str = "anthropic",
    reviewer_family: str = "openai",
) -> dict:
    return {
        "phase": "P0",
        "spec_file": "plans/tasks/x.md",
        "depends_on": depends_on or [],
        "primary_agent": {"agent": "a", "model": "m", "effort": "medium", "family": family},
        "reviewer_candidates": [
            {"agent": "r", "model": "m", "effort": "high", "family": reviewer_family}
        ],
        "owned_paths": owned,
    }


def _write_dag(root: Path, tasks: dict[str, dict]) -> Path:
    (root / "plans" / "tasks").mkdir(parents=True, exist_ok=True)
    for t in tasks.values():
        (root / t["spec_file"]).write_text("# spec\n", encoding="utf-8")
    dag = root / "plans" / "TASK_DAG.yaml"
    dag.write_text(yaml.safe_dump({"version": "1.0", "tasks": tasks}), encoding="utf-8")
    return dag


def test_validate_dag_passes_canonical_dag() -> None:
    result = validate_dag.validate_dag(REPO_ROOT / "plans" / "TASK_DAG.yaml", REPO_ROOT)
    assert result.errors == []
    assert result.ok
    assert result.task_count == 32


def test_validate_dag_rejects_parallel_path_overlap(tmp_path: Path) -> None:
    tasks = {
        "A": _task(["core/"]),
        "B": _task(["core/x.py"]),
    }
    for i, t in enumerate(tasks.values()):
        t["spec_file"] = f"plans/tasks/t{i}.md"
    dag = _write_dag(tmp_path, tasks)
    result = validate_dag.validate_dag(dag, tmp_path)
    assert not result.ok
    assert any("overlap" in e for e in result.errors)

    # Ancestor/descendant pairs may share paths.
    tasks["B"]["depends_on"] = ["A"]
    dag = _write_dag(tmp_path, tasks)
    assert validate_dag.validate_dag(dag, tmp_path).ok


def test_validate_dag_detects_cycle_and_same_family_reviewer(tmp_path: Path) -> None:
    tasks = {
        "A": _task(["a.py"], depends_on=["B"]),
        "B": _task(["b.py"], depends_on=["A"], reviewer_family="anthropic"),
    }
    for i, t in enumerate(tasks.values()):
        t["spec_file"] = f"plans/tasks/t{i}.md"
    result = validate_dag.validate_dag(_write_dag(tmp_path, tasks), tmp_path)
    assert any("cycle" in e for e in result.errors)
    assert any("reviewer" in e for e in result.errors)


def _make_review(path: Path, task_id: str, impl: str, rev: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"task_id: {task_id}\n"
        f"implementer_family: {impl}\n"
        f"reviewer_family: {rev}\n"
        "reviewer_agent: codex\n"
        "reviewer_model: gpt\n"
        "verdict: PASS\n"
        "blocker_count: 0\n"
        "major_count: 0\n"
        "---\n## Findings\n- none\n",
        encoding="utf-8",
    )


def test_review_attest_rejects_same_family(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    review = repo / "reviews" / "T9_review.md"
    _make_review(review, "T9", "anthropic", "anthropic")
    out = repo / "reviews" / "T9.attest.json"
    with pytest.raises(ValueError):
        review_attest.create_attestation(
            "T9", "anthropic", "anthropic", review, out, repo, base_ref="main"
        )
    assert not out.exists()
    rc = review_attest.main(
        [
            "--task", "T9",
            "--implementer-family", "anthropic",
            "--reviewer-family", "anthropic",
            "--review-file", str(review),
            "--repo-root", str(repo),
        ]
    )  # fmt: skip
    assert rc != 0
    assert not out.exists()


def test_review_attest_detects_post_review_code_edit(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    dag = _write_dag(repo, {"T9": _task(["code.py"])})
    _git(repo, "checkout", "-q", "-b", "task/T9")
    (repo / "code.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "impl")
    review = repo / "reviews" / "T9_review.md"
    _make_review(review, "T9", "anthropic", "openai")
    out = repo / "reviews" / "T9.attest.json"
    payload = review_attest.create_attestation(
        "T9", "anthropic", "openai", review, out, repo, base_ref="main"
    )
    assert payload.blocker_count == 0 and out.exists()
    ok, errors = review_attest.verify_attestation("T9", out, repo, dag, base_ref="main")
    assert ok, errors
    (repo / "code.py").write_text("x = 2\n", encoding="utf-8")
    ok, errors = review_attest.verify_attestation("T9", out, repo, dag, base_ref="main")
    assert not ok and errors


def test_dev_gate_rejects_unowned_path_edit(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "checkout", "-q", "-b", "task/T9")
    (repo / "owned.py").write_text("a = 1\n", encoding="utf-8")
    (repo / "stray.py").write_text("b = 1\n", encoding="utf-8")
    dag = {"tasks": {"T9": _task(["owned.py"])}}
    errors = dev_gate.check_owned_paths("T9", dag, repo, "main")
    assert any("stray.py" in e for e in errors)
    assert not any("owned.py" in e for e in errors)
    (repo / "stray.py").unlink()
    assert dev_gate.check_owned_paths("T9", dag, repo, "main") == []


def test_scan_forbidden_ast_catches_submit_push_and_archive(tmp_path: Path) -> None:
    (tmp_path / "adapters").mkdir()
    (tmp_path / "core").mkdir()
    (tmp_path / "adapters" / "bad.py").write_text(
        "from GenomicWQB.server import submit_push\n", encoding="utf-8"
    )
    (tmp_path / "core" / "bad2.py").write_text('PATH = "archive_v4_1/foo.md"\n', encoding="utf-8")
    (tmp_path / "core" / "bad3.py").write_text(
        "def f(c):\n    return c.submit_alpha(1)\n", encoding="utf-8"
    )
    (tmp_path / "core" / "good.py").write_text("x = 1\n", encoding="utf-8")
    errors = dev_gate.scan_forbidden_ast(tmp_path)
    joined = "\n".join(errors)
    assert "bad.py" in joined and "bad2.py" in joined and "bad3.py" in joined
    assert "good.py" not in joined


def test_doc_manifest_marks_archive_unindexable() -> None:
    manifest = yaml.safe_load(
        (REPO_ROOT / "policies" / "doc_manifest.yaml").read_text(encoding="utf-8")
    )
    entries = manifest["entries"]
    archives = [e for e in entries if e["doc_type"] == "ARCHIVE"]
    assert len(archives) >= 6
    assert all(e["researcher_indexable"] is False for e in archives)
    assert {e["doc_type"] for e in entries} >= {
        "ARCHIVE",
        "ACTIVE_SPEC",
        "RUNTIME_POLICY",
        "PROMPT",
        "KNOWLEDGE_ATOM",
    }


# --------------------------------------------------------------------------- #
# Regression tests for the codex review findings (attempt 2)
# --------------------------------------------------------------------------- #


def _scan(tmp_path: Path, rel: str, source: str) -> list[str]:
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    return dev_gate.scan_forbidden_ast(tmp_path)


def test_blocker1_nosubmit_client_only_exempts_blocking_def(tmp_path: Path) -> None:
    rel = "adapters/genomic_wqb/nosubmit_client.py"
    clean = (
        "class NoSubmitWqbClient:\n"
        "    def submit_alpha(self, *a: object) -> None:\n"
        '        raise RuntimeError("submit_alpha is blocked")\n'
    )
    assert _scan(tmp_path, rel, clean) == []
    bad = clean + (
        "from GenomicWQB.server import worker\ndef go(client):\n    client.submit_alpha(1)\n"
    )
    joined = "\n".join(_scan(tmp_path, rel, bad))
    assert "forbidden WQB import" in joined
    assert "reference to submit_alpha" in joined


def test_blocker1_aliased_imports_and_nested_calls(tmp_path: Path) -> None:
    src = (
        "from pkg import submit_alpha as fn\n"
        "from GenomicWQB.server import worker as w\n"
        "from GenomicWQB.server import check_sweep, wqb_backend\n"
        "class C:\n"
        "    def m(self):\n"
        "        return fn()\n"
    )
    joined = "\n".join(_scan(tmp_path, "research/x.py", src))
    assert "import of submit_alpha" in joined
    assert "GenomicWQB.server.worker" in joined
    assert "check_sweep" in joined and "wqb_backend" in joined


@pytest.mark.parametrize(
    "src",
    [
        "import os\nos.environ.update({'ALPHA_UNSEAL': '1'})\n",
        "import os\nos.environ.setdefault('ALPHA_UNSEAL', '1')\n",
        "import os\nos.environ.update(ALPHA_UNSEAL='1')\n",
        "import os\nos.environ['ALPHA_UNSEAL'] = '1'\n",
        "import os\nos.putenv('ALPHA_UNSEAL', '1')\n",
        "import os\nos.environ |= {'ALPHA_UNSEAL': '1'}\n",
    ],
)
def test_blocker2_alpha_unseal_writes_detected(tmp_path: Path, src: str) -> None:
    assert any("ALPHA_UNSEAL" in e for e in _scan(tmp_path, "core/u.py", src))


@pytest.mark.parametrize("literal", [r"r'history\example.md'", "'archive_v4_1\\\\foo.md'"])
def test_blocker2_windows_archive_paths_detected(tmp_path: Path, literal: str) -> None:
    errors = _scan(tmp_path, "core/w.py", f"P = {literal}\n")
    assert any("archive path" in e for e in errors)


def test_blocker3_committed_rename_of_unowned_file_is_caught(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "checkout", "-q", "-b", "task/T9")
    _git(repo, "mv", "base.txt", "owned.txt")
    _git(repo, "commit", "-q", "-m", "rename")
    dag = {"tasks": {"T9": _task(["owned.txt"])}}
    errors = dev_gate.check_owned_paths("T9", dag, repo, "main")
    assert any("base.txt" in e for e in errors)


def test_blocker4_verify_rereads_review_frontmatter(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    dag = _write_dag(repo, {"T9": _task(["code.py"])})
    _git(repo, "checkout", "-q", "-b", "task/T9")
    (repo / "code.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "impl")
    review = repo / "reviews" / "T9_review.md"
    _make_review(review, "T9", "anthropic", "openai")
    out = repo / "reviews" / "T9.attest.json"
    review_attest.create_attestation("T9", "anthropic", "openai", review, out, repo)
    # Flip the review to FAIL, then forge the stored digest in the JSON.
    review.write_text(
        review.read_text(encoding="utf-8")
        .replace("verdict: PASS", "verdict: FAIL")
        .replace("blocker_count: 0", "blocker_count: 1"),
        encoding="utf-8",
    )
    data = json.loads(out.read_text(encoding="utf-8"))
    data["review_sha256"] = hashlib.sha256(review.read_bytes()).hexdigest()
    out.write_text(json.dumps(data), encoding="utf-8")
    ok, errors = review_attest.verify_attestation("T9", out, repo, dag)
    assert not ok
    assert any("not PASS" in e for e in errors)


def test_blocker4_verify_rejects_identity_mismatch_and_bool_blockers(tmp_path: Path) -> None:
    fm = {
        "task_id": "T9",
        "implementer_family": "anthropic",
        "reviewer_family": "openai",
        "verdict": "PASS",
        "blocker_count": False,
    }
    with pytest.raises(ValueError):
        review_attest.validate_review_frontmatter(fm, "T9", "anthropic", "openai")
    fm["blocker_count"] = 0
    review_attest.validate_review_frontmatter(fm, "T9", "anthropic", "openai")
    with pytest.raises(ValueError):
        review_attest.validate_review_frontmatter(fm, "T9", "anthropic", "google")


def test_major1_shared_spec_and_invalid_family_rejected(tmp_path: Path) -> None:
    tasks = {"A": _task(["a.py"]), "B": _task(["b.py"], depends_on=["A"])}
    tasks["B"]["reviewer_candidates"][0].pop("family")
    result = validate_dag.validate_dag(_write_dag(tmp_path, tasks), tmp_path)  # same spec_file
    assert any("already used" in e for e in result.errors)
    assert any("invalid family" in e for e in result.errors)


def test_major2_path_normalization_and_escape() -> None:
    assert validate_dag.paths_overlap("Core/", "core/a.py")
    assert validate_dag.paths_overlap("core/a.py", "core/./a.py")
    assert validate_dag.paths_overlap("core\\a.py", "CORE/A.PY")
    assert not validate_dag.paths_overlap("core/a.py", "core/b.py")
    for bad in ("../x", "core/../../x", "/abs/x", "C:/x"):
        with pytest.raises(ValueError):
            validate_dag.normalize_repo_path(bad)


def test_major2_ownership_gate_is_case_insensitive(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "checkout", "-q", "-b", "task/T9")
    (repo / "Core").mkdir()
    (repo / "Core" / "a.py").write_text("a = 1\n", encoding="utf-8")
    dag = {"tasks": {"T9": _task(["core/"])}}
    assert dev_gate.check_owned_paths("T9", dag, repo, "main") == []


def _pin_dag(path: Path, commit: str, branch: str = "main") -> dict:
    return {
        "metadata": {
            "external_pins": {"ext": {"path": str(path), "branch": branch, "commit": commit}}
        }
    }


def test_major3_external_repo_branch_head_and_dirty(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "ext")
    head = _git(repo, "rev-parse", "HEAD").strip()
    dag = _pin_dag(repo, head[:7])
    assert dev_gate.check_external_repos_clean(dag) == []
    # Wrong checked-out branch while local main still matches the pin.
    _git(repo, "checkout", "-q", "-b", "other")
    assert any("branch" in e for e in dev_gate.check_external_repos_clean(dag))
    _git(repo, "checkout", "-q", "main")
    # Wrong commit.
    assert any(
        "pinned commit" in e for e in dev_gate.check_external_repos_clean(_pin_dag(repo, "deadbee"))
    )
    # Dirty tree fails by default, passes against a pre-run snapshot, fails again on new dirt.
    (repo / "dirty.txt").write_text("x", encoding="utf-8")
    assert any("new changes" in e for e in dev_gate.check_external_repos_clean(dag))
    snap = dev_gate.external_snapshot(dag)
    assert dev_gate.check_external_repos_clean(dag, snapshot=snap) == []
    (repo / "more.txt").write_text("y", encoding="utf-8")
    assert dev_gate.check_external_repos_clean(dag, snapshot=snap)
    # Missing repo fails unless explicitly allowed.
    missing = _pin_dag(tmp_path / "nope", "abc")
    assert dev_gate.check_external_repos_clean(missing)
    assert dev_gate.check_external_repos_clean(missing, allow_missing=True) == []


def test_major4_phase_selection_and_docker_marker_injection() -> None:
    dag = validate_dag.load_dag(REPO_ROOT / "plans" / "TASK_DAG.yaml")
    _, errors = dev_gate.select_phase_tasks(dag, "P9")
    assert errors
    p0, _ = dev_gate.select_phase_tasks(dag, "P0")
    p1a, _ = dev_gate.select_phase_tasks(dag, "P1A")
    assert set(p0) < set(p1a) and "T2_01" not in p1a
    cmds, _ = dev_gate.build_test_commands(dag, ["T0_01"], skip_docker=True)
    pytest_cmds = [c for c in cmds if "pytest" in c]
    assert pytest_cmds and all("-m" in c and "not docker" in c for c in pytest_cmds)
    cmds, _ = dev_gate.build_test_commands(dag, ["T0_01"], skip_docker=False)
    assert all("not docker" not in c for c in cmds)
    docker_tasks = [t for t, s in dag["tasks"].items() if s.get("requires_docker")]
    assert docker_tasks
    assert dev_gate.build_test_commands(dag, docker_tasks[:1], skip_docker=False)[1]
    assert not dev_gate.build_test_commands(dag, ["T0_01"], skip_docker=False)[1]


def test_major5_changed_python_files_join_static_checks(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "checkout", "-q", "-b", "task/T9")
    (repo / "knowledge").mkdir()
    (repo / "knowledge" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_x.py").write_text("", encoding="utf-8")
    lint, types = dev_gate._static_targets(repo, "main")
    assert "knowledge/__init__.py" in lint and "knowledge/__init__.py" in types
    assert "tests" in lint and not any(t.startswith("tests") for t in types)
