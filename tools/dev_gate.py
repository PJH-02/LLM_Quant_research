"""Deterministic dev-loop gate (02_DEV_LOOP_ENGINEERING §2).

Usage: uv run python tools/dev_gate.py --task <TASK_ID> [--phase-gate P] [--skip-docker]
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools.review_attest import git_bytes, git_text, resolve_base
from tools.validate_dag import load_dag, paths_overlap, validate_dag

FORBIDDEN_ARCHIVE_REFS: tuple[str, ...] = (
    "V4.3.1_Canonical_Research_OS.md",
    "archive_v4_1",
    "history/",
    "A_appendix_archive_v4_1_reference_v4_3_1.md",
    "10_changelog_v4_3_1.md",
)
FORBIDDEN_WQB_MODULES: tuple[str, ...] = ("app", "worker", "submit_push", "superalpha")

RUNTIME_DIRS: tuple[str, ...] = (
    "core",
    "research",
    "evaluation",
    "adapters",
    "silos",
    "registry",
    "collaboration",
)
LINT_DIRS: tuple[str, ...] = (*RUNTIME_DIRS, "tools", "tests")
TYPE_DIRS: tuple[str, ...] = (*RUNTIME_DIRS, "tools")
# Definition site of the submit block; the only runtime file allowed to name submit_alpha.
SUBMIT_BLOCK_FILE = "adapters/genomic_wqb/nosubmit_client.py"
ENV_WRITERS = frozenset({"putenv", "setdefault", "update"})


def _env() -> dict[str, str]:
    return {**os.environ, "PYTHONUTF8": "1"}


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _owned(path: str, owned_paths: list[str], extra: tuple[str, ...]) -> bool:
    for pattern in (*owned_paths, *extra):
        norm = pattern.replace("\\", "/")
        if any(c in norm for c in "*?["):
            if fnmatch.fnmatch(path, norm):
                return True
        elif paths_overlap(path, norm) and (path == norm.rstrip("/") or norm.endswith("/")):
            return True
    return False


def _changed_files(repo_root: Path, base_ref: str) -> set[str]:
    """Committed diff vs merge-base, plus working-tree and untracked changes."""
    files: set[str] = set()
    base = resolve_base(repo_root, base_ref)
    diff = git_bytes(repo_root, "diff", "--name-only", "-z", f"{base}..HEAD").stdout
    files.update(n for n in diff.decode("utf-8").split("\0") if n)
    status = git_bytes(repo_root, "status", "--porcelain", "-z", "-uall").stdout
    entries = status.decode("utf-8").split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        files.add(entry[3:])
        if entry[0] in "RC":  # rename/copy: the next entry is the original path
            if i < len(entries) and entries[i]:
                files.add(entries[i])
            i += 1
    return files


def check_owned_paths(
    task_id: str, dag: dict[str, Any], repo_root: Path, base_ref: str
) -> list[str]:
    spec = dag["tasks"].get(task_id)
    if spec is None:
        return [f"unknown task {task_id}"]
    owned: list[str] = list(spec.get("owned_paths") or [])
    extra = (f"reviews/{task_id}_review.md", f"reviews/{task_id}.attest.json")
    return [
        f"path outside owned_paths of {task_id}: {f}"
        for f in sorted(_changed_files(repo_root, base_ref))
        if not _owned(f, owned, extra)
    ]


def _const_str(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _audit_tree(tree: ast.AST) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            bases = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                bases = [f"{node.module or ''}.{a.name}" for a in node.names]
            for full in bases:
                parts = full.split(".")
                if "server" in parts:
                    after = parts[parts.index("server") + 1 :]
                    if after and after[0] in FORBIDDEN_WQB_MODULES:
                        hits.append((line, f"forbidden WQB import {full}"))
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "submit_alpha"
            or isinstance(node, ast.Name)
            and node.id == "submit_alpha"
        ):
            hits.append((line, "reference to submit_alpha"))
        elif (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "submit_alpha"
        ):
            hits.append((line, "definition of submit_alpha"))
        text = _const_str(node)
        if text is not None:
            if "submit_alpha" in text:
                hits.append((line, "string mentions submit_alpha"))
            for ref in FORBIDDEN_ARCHIVE_REFS:
                if ref in text:
                    hits.append((line, f"hardcoded archive path {ref!r}"))
        # ALPHA_UNSEAL env writes
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Store)
            and _const_str(node.slice) == "ALPHA_UNSEAL"
        ):
            hits.append((line, "ALPHA_UNSEAL environment write"))
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ENV_WRITERS
        ):
            args: list[ast.AST] = [*node.args, *(k.value for k in node.keywords)]
            keys = [k.arg for k in node.keywords]
            if any(_const_str(a) == "ALPHA_UNSEAL" for a in args) or "ALPHA_UNSEAL" in keys:
                hits.append((line, "ALPHA_UNSEAL environment write"))
    return hits


def scan_forbidden_ast(repo_root: Path) -> list[str]:
    errors: list[str] = []
    for d in RUNTIME_DIRS:
        base = repo_root / d
        if not base.is_dir():
            continue
        for py in sorted(base.rglob("*.py")):
            rel = py.relative_to(repo_root).as_posix()
            if rel == SUBMIT_BLOCK_FILE:
                continue
            try:
                tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
            except (SyntaxError, UnicodeDecodeError) as exc:
                errors.append(f"{rel}: cannot parse for audit: {exc}")
                continue
            errors.extend(f"{rel}:{ln}: {msg}" for ln, msg in _audit_tree(tree))
    return errors


def check_external_repos_clean(dag: dict[str, Any], allow_missing: bool = False) -> list[str]:
    errors: list[str] = []
    pins = (dag.get("metadata") or {}).get("external_pins") or {}
    for name, pin in pins.items():
        path = Path(pin["path"])
        if not path.is_dir():
            if not allow_missing:
                errors.append(
                    f"external repo {name} missing: {path} (use --allow-missing-external)"
                )
            continue
        head = git_text(
            path, "--no-optional-locks", "rev-parse", pin["branch"], check=False
        ).strip()
        if not head.startswith(str(pin["commit"])):
            errors.append(f"{name}: {pin['branch']} HEAD {head[:12]!r} != pinned {pin['commit']}")
        status = git_text(path, "--no-optional-locks", "status", "--porcelain", check=False)
        if status.strip():
            errors.append(f"{name}: working tree not clean")
    return errors


def _step(name: str, errors: list[str]) -> bool:
    if errors:
        print(f"[FAIL] {name}")
        for e in errors:
            print(f"       {e}")
        return False
    print(f"[ OK ] {name}")
    return True


def _tool_step(name: str, cmd: list[str], repo_root: Path) -> bool:
    proc = _run(cmd, repo_root)
    errors = (
        []
        if proc.returncode == 0
        else [(proc.stdout + proc.stderr).strip() or f"exit {proc.returncode}"]
    )
    return _step(name, errors)


def run_gate(
    task_id: str | None,
    phase_gate: str | None,
    skip_docker: bool,
    base_ref: str,
    repo_root: Path,
    allow_missing_external: bool = False,
) -> int:
    dag_path = repo_root / "plans" / "TASK_DAG.yaml"
    ok = True
    result = validate_dag(dag_path, repo_root)
    ok &= _step("1. validate_dag", result.errors)
    if not result.ok:
        return 1
    dag = load_dag(dag_path)
    spec: dict[str, Any] | None = None
    if task_id is not None:
        spec = dag["tasks"].get(task_id)
        if spec is None:
            print(f"[FAIL] unknown task {task_id}")
            return 1
        ok &= _step("2. owned_paths boundary", check_owned_paths(task_id, dag, repo_root, base_ref))

    lint = [d for d in LINT_DIRS if (repo_root / d).is_dir()]
    types = [d for d in TYPE_DIRS if (repo_root / d).is_dir()]
    py = sys.executable
    ok &= _tool_step("3a. ruff check", [py, "-m", "ruff", "check", *lint], repo_root)
    ok &= _tool_step(
        "3b. ruff format --check", [py, "-m", "ruff", "format", "--check", *lint], repo_root
    )
    ok &= _tool_step("4. mypy", [py, "-m", "mypy", *types], repo_root)
    ok &= _step("5. forbidden path/import AST audit", scan_forbidden_ast(repo_root))
    ok &= _step("6. external repos clean", check_external_repos_clean(dag, allow_missing_external))

    errors7: list[str] = []
    needs_docker = bool(spec and spec.get("requires_docker")) or phase_gate is not None
    if needs_docker and not skip_docker and _run(["docker", "info"], repo_root).returncode != 0:
        errors7.append("docker daemon unavailable (use --skip-docker)")
    if not errors7:
        cmds: list[list[str]] = []
        if spec and spec.get("acceptance_cmd"):
            for part in str(spec["acceptance_cmd"]).split(";"):
                if part.strip():
                    cmds.append(shlex.split(part.strip()))
        if phase_gate is not None:
            marker = "not docker" if skip_docker else "docker or not docker"
            cmds.append(["uv", "run", "pytest", "-q", "-m", marker])
        for cmd in cmds:
            proc = _run(cmd, repo_root)
            if proc.returncode != 0:
                errors7.append(
                    f"{' '.join(cmd)} -> exit {proc.returncode}\n{proc.stdout}{proc.stderr}"
                )
                break
    ok &= _step("7. acceptance / invariant tests", errors7)
    print("GATE PASSED" if ok else "GATE FAILED")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run the dev-loop gate")
    p.add_argument("--task")
    p.add_argument("--phase-gate")
    p.add_argument("--skip-docker", action="store_true")
    p.add_argument("--base-ref", default="main")
    p.add_argument("--allow-missing-external", action="store_true")
    p.add_argument("--repo-root", type=Path, default=_ROOT)
    args = p.parse_args(argv)
    if not args.task and not args.phase_gate:
        p.error("--task or --phase-gate is required")
    return run_gate(
        args.task,
        args.phase_gate,
        args.skip_docker,
        args.base_ref,
        args.repo_root,
        args.allow_missing_external,
    )


if __name__ == "__main__":
    sys.exit(main())
