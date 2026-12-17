"""TDD tests for T0_01 dev-loop gate tools (spec §7)."""

from __future__ import annotations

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
