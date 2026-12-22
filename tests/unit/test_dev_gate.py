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


def test_validate_dag_passes_synthetic_multi_phase_dag(tmp_path: Path) -> None:
    t0 = _task(["core/a.py"])
    t0["spec_file"] = "plans/tasks/T0_01.md"
    t1 = _task(["research/b.py"], depends_on=["T0_01"], family="openai", reviewer_family="google")
    t1["phase"] = "P1"
    t1["spec_file"] = "plans/tasks/T1_01.md"
    dag = _write_dag(tmp_path, {"T0_01": t0, "T1_01": t1})
    result = validate_dag.validate_dag(dag, tmp_path)
    assert result.errors == []
    assert result.ok
    assert result.task_count == 2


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
    (tmp_path / "src" / "adapters").mkdir(parents=True)
    (tmp_path / "src" / "core").mkdir(parents=True)
    (tmp_path / "src" / "adapters" / "bad.py").write_text(
        "from GenomicWQB.server import submit_push\n", encoding="utf-8"
    )
    (tmp_path / "src" / "core" / "bad2.py").write_text(
        'PATH = "archive_v4_1/foo.md"\n', encoding="utf-8"
    )
    (tmp_path / "src" / "core" / "bad3.py").write_text(
        "def f(c):\n    return c.submit_alpha(1)\n", encoding="utf-8"
    )
    (tmp_path / "src" / "core" / "good.py").write_text("x = 1\n", encoding="utf-8")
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
    rel = "src/adapters/genomic_wqb/nosubmit_client.py"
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
    joined = "\n".join(_scan(tmp_path, "src/research/x.py", src))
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
    assert any("ALPHA_UNSEAL" in e for e in _scan(tmp_path, "src/core/u.py", src))


@pytest.mark.parametrize("literal", [r"r'history\example.md'", "'archive_v4_1\\\\foo.md'"])
def test_blocker2_windows_archive_paths_detected(tmp_path: Path, literal: str) -> None:
    errors = _scan(tmp_path, "src/core/w.py", f"P = {literal}\n")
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


def test_major4_phase_selection_and_docker_marker_injection(tmp_path: Path) -> None:
    t0 = _task(["core/a.py"])
    t0["phase"] = "P0"
    t0["spec_file"] = "plans/tasks/T0_01.md"
    t0["acceptance_cmd"] = "pytest -q tests/unit/test_a.py"
    t1 = _task(["adapters/b.py"], depends_on=["T0_01"])
    t1["phase"] = "P1A"
    t1["spec_file"] = "plans/tasks/T1A_01.md"
    t2 = _task(["evaluation/c.py"], depends_on=["T1A_01"])
    t2["phase"] = "P2"
    t2["spec_file"] = "plans/tasks/T2_01.md"
    t2["requires_docker"] = True
    dag_path = _write_dag(tmp_path, {"T0_01": t0, "T1A_01": t1, "T2_01": t2})
    dag_data = yaml.safe_load(dag_path.read_text(encoding="utf-8"))
    dag_data["phases"] = {
        "P0": {"tasks": ["T0_01"]},
        "P1A": {"tasks": ["T1A_01"]},
        "P2": {"tasks": ["T2_01"]},
    }
    dag_path.write_text(yaml.safe_dump(dag_data), encoding="utf-8")
    dag = validate_dag.load_dag(dag_path)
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


def test_runtime_dirs_exist_and_are_scanned() -> None:
    for directory in dev_gate.RUNTIME_DIRS:
        runtime_dir = REPO_ROOT / directory
        assert runtime_dir.is_dir(), directory
        assert next(runtime_dir.rglob("*.py"), None) is not None, directory
    assert (REPO_ROOT / dev_gate.SUBMIT_BLOCK_FILE).is_file()


def test_repo_check_runs_without_plans_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The child's working directory is inside the outer pytest basetemp.
    monkeypatch.setenv("PYTEST_ADDOPTS", f'--basetemp="{(tmp_path / "pytest").as_posix()}"')
    (tmp_path / "src" / "core").mkdir(parents=True)
    (tmp_path / "src" / "core" / "ok.py").write_text("VALUE: int = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text(
        "def test_ok() -> None:\n    assert True\n", encoding="utf-8"
    )
    assert not (tmp_path / "plans").exists()
    assert dev_gate.main(["--repo-check", "--skip-docker", "--repo-root", str(tmp_path)]) == 0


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


@pytest.mark.parametrize(
    "statement",
    [
        "return getattr(c, 'submit_alpha')()",
        "return submit_alpha()",
        "return super().submit_alpha()",
        "raise RuntimeError(getattr(c, 'submit_alpha')())",
        "raise getattr(c, 'submit_alpha')()",
        "message = 'submit_alpha'",
    ],
)
def test_blocking_override_still_audits_executable_code(tmp_path: Path, statement: str) -> None:
    source = f"def submit_alpha(c):\n    {statement}\n"
    assert _scan(tmp_path, dev_gate.SUBMIT_BLOCK_FILE, source)


def test_blocking_override_allows_docstring_and_exception_message(tmp_path: Path) -> None:
    source = (
        "def submit_alpha(c):\n"
        "    '''submit_alpha is blocked.'''\n"
        "    raise RuntimeError('submit_alpha is blocked')\n"
    )
    assert _scan(tmp_path, dev_gate.SUBMIT_BLOCK_FILE, source) == []


@pytest.mark.parametrize(
    "source",
    [
        "import importlib\nimportlib.import_module('GenomicWQB.server.app')",
        "from importlib import import_module as load\nload('GenomicWQB.server.worker')",
        "import importlib as il\nil.import_module('GenomicWQB.server.submit_push.api')",
        "def f():\n    target = 'GenomicWQB.server.superalpha'\n    __import__(target)",
        (
            "from importlib import import_module as load\n"
            "def f():\n    target = 'GenomicWQB.server.worker'\n    load(name=target)"
        ),
    ],
)
def test_dynamic_forbidden_imports(tmp_path: Path, source: str) -> None:
    assert any("forbidden WQB import" in e for e in _scan(tmp_path, "src/core/dynamic.py", source))


@pytest.mark.parametrize(
    "expr",
    [
        "f'/alphas/{ident}/submit'",
        "'/alphas/{}/submit'.format(ident)",
        "'/alphas/%s/submit' % ident",
        "'/alphas/' + ident + '/submit'",
        "'https://example.test/alphas/123/submit'",
    ],
)
def test_submission_url_expressions(tmp_path: Path, expr: str) -> None:
    assert any(
        "submission URL" in e for e in _scan(tmp_path, "src/core/urls.py", f"session.post({expr})")
    )


def test_gate_audits_changed_python_across_repo(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "checkout", "-q", "-b", "task/T9")
    for directory in ("knowledge", "scripts", "skills", "tests", "tools"):
        sub = repo / directory
        sub.mkdir()
        name = "dev_gate.py" if directory == "tools" else "plugin.py"
        (sub / name).write_text("from GenomicWQB.server import worker\n", encoding="utf-8")
    _git(repo, "add", "knowledge")
    _git(repo, "commit", "-q", "-m", "plugin")
    _git(repo, "add", "skills")
    findings = "\n".join(dev_gate.scan_forbidden_ast(repo))
    for path in (
        "knowledge/plugin.py",
        "scripts/plugin.py",
        "skills/plugin.py",
        "tools/dev_gate.py",
    ):
        assert path in findings
    assert "tests/plugin.py" not in findings


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.environ['alpha_unseal'] = '1'",
        "import os\nos.environb.__setitem__(b'alpha_unseal', b'1')",
        "from os import environ as env\nkey = 'alpha_unseal'\nenv.setdefault(key, '1')",
        "import os as operating\noperating.environ.update(alpha_unseal='1')",
        "import os\npayload = dict(alpha_unseal='1')\nos.environ.update(payload)",
        "import os\ndata = [(b'alpha_unseal', b'1')]\nos.environb.update(dict(data))",
        "import os\nkey, value = ('alpha_unseal', '1')\nos.putenv(key, value)",
        "import os\npayload = {'ALPHA_UNSEAL': '1'}\nos.environ.update(payload)",
        "from os import environb as env\npairs = [(b'alpha_unseal', b'1')]\nenv.update(pairs)",
        "import os\npayload = {'alpha_unseal': '1'}\nos.environ.update(**payload)",
        "from os import environ as env\npayload = {'alpha_unseal': '1'}\nenv |= payload",
        "from os import putenv as put\nkey = b'alpha_unseal'\nput(key, b'1')",
        "import os\nos.putenv('alpha_unseal', '1')",
        "from os import putenv\nputenv('alpha_unseal', '1')",
    ],
)
def test_windows_environment_write_variants(tmp_path: Path, source: str) -> None:
    assert any("ALPHA_UNSEAL" in e for e in _scan(tmp_path, "src/core/env.py", source))


def test_audit_ignores_unrelated_receivers_values_and_prose(tmp_path: Path) -> None:
    source = (
        "import os\n"
        "metadata.update({'note': 'ALPHA_UNSEAL'})\n"
        "metadata['ALPHA_UNSEAL'] = '1'\n"
        "other.environ.update(ALPHA_UNSEAL='1')\n"
        "os.environ.update({'note': 'ALPHA_UNSEAL'})\n"
        "os.environ.update([('note', 'ALPHA_UNSEAL')])\n"
        "note = 'This sentence mentions history and archive_v4_1/foo.md.'\n"
        "label = 'history'\n"
        "def f(os):\n    os.environ['ALPHA_UNSEAL'] = '1'\n"
    )
    assert _scan(tmp_path, "src/core/ordinary.py", source) == []


@pytest.mark.parametrize(
    "expr",
    [
        "Path('HISTORY') / 'example.md'",
        "PurePath('history', 'example.md')",
        "os.path.join('ARCHIVE_V4_1', 'example.md')",
        "Path('archive_v4_1') / 'example.md'",
        "Path('folder with space', 'history', 'example.md')",
        "root / 'history' / 'example.md'",
        "'somewhere/HISTORY/example.md'",
        "'HISTORY\\\\example.md'",
    ],
)
def test_archive_path_components(tmp_path: Path, expr: str) -> None:
    source = f"from pathlib import Path, PurePath\nimport os\npath = {expr}"
    assert any("archive path" in e for e in _scan(tmp_path, "src/core/paths.py", source))


@pytest.mark.parametrize("kind", ["untracked", "staged rename", "committed rename"])
def test_owned_paths_preserve_whitespace_in_git_filenames(tmp_path: Path, kind: str) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / " owned.txt").write_text("contents\n", encoding="utf-8")
    if kind != "untracked":
        _git(repo, "add", "--", " owned.txt")
        _git(repo, "commit", "-q", "-m", "add path with leading space")
        _git(repo, "checkout", "-q", "-b", "task/T9")
        _git(repo, "mv", "--", " owned.txt", "new.txt")
        if kind == "committed rename":
            _git(repo, "commit", "-q", "-m", "rename")
    dag = {"tasks": {"T9": _task(["owned.txt", "new.txt"])}}
    errors = dev_gate.check_owned_paths("T9", dag, repo, "main")
    assert len(errors) == 1 and errors[0].endswith(":  owned.txt")
    assert validate_dag.normalize_repo_path(" owned.txt ") == " owned.txt "


def test_dag_spec_paths_are_canonical_and_confined(tmp_path: Path) -> None:
    a, b = _task(["a.py"]), _task(["b.py"])
    a["spec_file"] = "plans/tasks/T1.md"
    b["spec_file"] = "plans/tasks/./T1.md"
    dag = _write_dag(tmp_path, {"A": a, "B": b})
    result = validate_dag.validate_dag(dag, tmp_path)
    assert len(result.errors) == 1 and "already used" in result.errors[0]
    a["spec_file"] = r"plans\tasks\sub\..\T1.md"
    dag.write_text(yaml.safe_dump({"tasks": {"A": a}}), encoding="utf-8")
    assert validate_dag.validate_dag(dag, tmp_path).ok
    a["spec_file"] = "../T1.md"
    dag.write_text(yaml.safe_dump({"tasks": {"A": a}}), encoding="utf-8")
    errors = validate_dag.validate_dag(dag, tmp_path).errors
    assert any("escapes repository root" in e for e in errors)
    assert any("unregistered task spec" in e for e in errors)


def _reviewed_change(
    tmp_path: Path, impl: str = "anthropic", rev: str = "openai"
) -> tuple[Path, Path, Path, Path]:
    repo = _init_repo(tmp_path / "repo")
    dag = _write_dag(repo, {"T9": _task(["code.py"])})
    _git(repo, "checkout", "-q", "-b", "task/T9")
    (repo / "code.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "implementation")
    review = repo / "reviews" / "T9_review.md"
    _make_review(review, "T9", impl, rev)
    out = repo / "reviews" / "T9.attest.json"
    review_attest.create_attestation("T9", impl, rev, review, out, repo)
    return repo, dag, review, out


def test_attestation_locks_index_and_worktree_even_with_refreshed_hash(tmp_path: Path) -> None:
    repo, dag, _, out = _reviewed_change(tmp_path)
    _git(repo, "add", "--", "reviews")
    _git(repo, "commit", "-q", "-m", "review only")
    ok, errors = review_attest.verify_attestation("T9", out, repo, dag)
    assert ok, errors
    before = review_attest.compute_worktree_diff_sha256(repo)
    code = repo / "code.py"
    code.write_text("x = 2\n", encoding="utf-8")
    _git(repo, "add", "--", "code.py")
    code.write_text("x = 1\n", encoding="utf-8")
    assert _git(repo, "status", "--porcelain").startswith("MM code.py")
    assert _git(repo, "show", ":code.py") == "x = 2\n"
    after = review_attest.compute_worktree_diff_sha256(repo)
    assert before != after
    data = json.loads(out.read_text(encoding="utf-8"))
    data["diff_sha256"] = after
    out.write_text(json.dumps(data), encoding="utf-8")
    ok, errors = review_attest.verify_attestation("T9", out, repo, dag)
    assert not ok and any("index or worktree" in e for e in errors)


def test_attestation_rejects_forged_digest_for_old_implementation_head(tmp_path: Path) -> None:
    repo, dag, _, out = _reviewed_change(tmp_path)
    (repo / "code.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "add", "--", "code.py")
    _git(repo, "commit", "-q", "-m", "unreviewed implementation")
    data = json.loads(out.read_text(encoding="utf-8"))
    data["diff_sha256"] = review_attest.compute_worktree_diff_sha256(repo)
    out.write_text(json.dumps(data), encoding="utf-8")
    ok, errors = review_attest.verify_attestation("T9", out, repo, dag)
    assert not ok
    assert any("attested implementation tree" in e for e in errors)
    assert any("diff_sha256 mismatch at attested" in e for e in errors)


@pytest.mark.parametrize("kind", ["unstaged", "staged", "untracked"])
def test_attestation_requires_clean_implementation_with_matching_digest(
    tmp_path: Path, kind: str
) -> None:
    repo, dag, review, out = _reviewed_change(tmp_path)
    name = "new.py" if kind == "untracked" else "code.py"
    (repo / name).write_text("x = 2\n", encoding="utf-8")
    if kind == "staged":
        _git(repo, "add", "--", name)
    review_attest.create_attestation("T9", "anthropic", "openai", review, out, repo)
    ok, errors = review_attest.verify_attestation("T9", out, repo, dag)
    assert not ok and any("index or worktree" in e for e in errors)


def test_attestation_requires_a_commit_sha(tmp_path: Path) -> None:
    repo, dag, _, out = _reviewed_change(tmp_path)
    data = json.loads(out.read_text(encoding="utf-8"))
    data["git_head_sha"] = "HEAD"
    out.write_text(json.dumps(data), encoding="utf-8")
    assert not review_attest.verify_attestation("T9", out, repo, dag)[0]


def test_clean_attestation_keeps_original_digest_format(tmp_path: Path) -> None:
    repo, dag, _, out = _reviewed_change(tmp_path)
    committed = review_attest.git_bytes(
        repo, "diff", "--binary", "main..HEAD", "--", ".", ":(exclude)reviews"
    ).stdout
    expected = hashlib.sha256(b"COMMITTED\0" + committed + b"PENDING\0").hexdigest()
    assert json.loads(out.read_text(encoding="utf-8"))["diff_sha256"] == expected
    assert review_attest.verify_attestation("T9", out, repo, dag)[0]


def test_review_frontmatter_rejects_duplicate_keys_on_create_and_verify(tmp_path: Path) -> None:
    repo, dag, review, out = _reviewed_change(tmp_path)
    text = review.read_text(encoding="utf-8").replace(
        "verdict: PASS", "verdict: FAIL\nverdict: PASS"
    )
    review.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        review_attest.create_attestation("T9", "anthropic", "openai", review, out, repo)
    data = json.loads(out.read_text(encoding="utf-8"))
    data["review_sha256"] = hashlib.sha256(review.read_bytes()).hexdigest()
    out.write_text(json.dumps(data), encoding="utf-8")
    ok, errors = review_attest.verify_attestation("T9", out, repo, dag)
    assert not ok and any("duplicate" in e for e in errors)


@pytest.mark.parametrize(
    ("impl", "rev", "matrix_family", "expected"),
    [
        ("openai", "google", "google", True),
        ("openai", "google", None, True),
        ("openai", "google", "anthropic", False),
        ("google", "anthropic", "anthropic", True),
        ("anthropic", "google", "google", False),
        ("anthropic", "openai", "google", False),
        ("anthropic", "openai", "openai", True),
    ],
)
def test_attestation_applies_actual_implementer_family_policy(
    tmp_path: Path, impl: str, rev: str, matrix_family: str | None, expected: bool
) -> None:
    repo = _init_repo(tmp_path / "repo")
    spec = _task(["code.py"])
    spec["fallback_agent"] = {"family": "google"}
    dag = _write_dag(repo, {"T9": spec})
    data = yaml.safe_load(dag.read_text(encoding="utf-8"))
    data["review_matrix"] = {} if matrix_family is None else {impl: [{"family": matrix_family}]}
    dag.write_text(yaml.safe_dump(data), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "task policy")
    review = repo / "reviews" / "T9_review.md"
    _make_review(review, "T9", impl, rev)
    out = repo / "reviews" / "T9.attest.json"
    review_attest.create_attestation("T9", impl, rev, review, out, repo)
    ok, errors = review_attest.verify_attestation("T9", out, repo, dag)
    assert ok is expected, errors


@pytest.mark.parametrize("change", ["tracked", "index", "untracked edit", "untracked add"])
def test_external_snapshot_detects_content_changes(tmp_path: Path, change: str) -> None:
    repo = _init_repo(tmp_path / "external")
    dag = _pin_dag(repo, _git(repo, "rev-parse", "HEAD").strip())
    folder = repo / "untracked"
    folder.mkdir()
    tracked = repo / "base.txt"
    tracked.write_text("first\n", encoding="utf-8")
    if change == "index":
        _git(repo, "add", "--", "base.txt")
    (folder / "x").write_text("first\n", encoding="utf-8")
    snap = dev_gate.external_snapshot(dag)
    assert dev_gate.check_external_repos_clean(dag, snapshot=snap) == []
    target = {"tracked": tracked, "index": tracked, "untracked edit": folder / "x"}.get(
        change, folder / "y"
    )
    target.write_text("second\n", encoding="utf-8")
    if change == "index":
        _git(repo, "add", "--", "base.txt")
    assert any("new changes" in e for e in dev_gate.check_external_repos_clean(dag, snapshot=snap))


@pytest.mark.parametrize("kind", ["status", "rev-parse"])
def test_external_snapshot_fails_closed_for_git_errors(tmp_path: Path, kind: str) -> None:
    repo = tmp_path / "external"
    repo.mkdir()
    if kind == "rev-parse":
        _git(repo, "init", "-q", "-b", "main")
        assert _git(repo, "status", "--porcelain") == ""
    dag = _pin_dag(repo, "abc")
    with pytest.raises(RuntimeError, match=f"git .*{kind}.* failed"):
        dev_gate.external_snapshot(dag)
    assert any(kind in e for e in dev_gate.check_external_repos_clean(dag))


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("uv run pytest -m docker", ["uv", "run", "pytest", "-m", "(docker) and not docker"]),
        (
            "uv run pytest -q -m'slow or docker' tests",
            ["uv", "run", "pytest", "-q", "-m", "(slow or docker) and not docker", "tests"],
        ),
        (
            "uv run python -m pytest tests",
            ["uv", "run", "python", "-m", "pytest", "tests", "-m", "not docker"],
        ),
        (
            "python -m pytest -m docker tests",
            ["python", "-m", "pytest", "-m", "(docker) and not docker", "tests"],
        ),
        ("python tools.py pytest", ["python", "tools.py", "pytest"]),
        ("pytest -m=docker", ["pytest", "-m", "(docker) and not docker"]),
        ("pytest -- tests", ["pytest", "-m", "not docker", "--", "tests"]),
    ],
)
def test_skip_docker_rewrites_pytest_arguments_only(command: str, expected: list[str]) -> None:
    dag = {"tasks": {"T9": {"acceptance_cmd": command}}}
    assert dev_gate.build_test_commands(dag, ["T9"], skip_docker=True)[0] == [expected]
