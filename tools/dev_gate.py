"""Deterministic dev-loop gate (02_DEV_LOOP_ENGINEERING §2).

Usage: uv run python tools/dev_gate.py --task <TASK_ID> [--phase-gate P] [--skip-docker]
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools.review_attest import git_bytes, resolve_base
from tools.validate_dag import load_dag, normalize_repo_path, validate_dag

FORBIDDEN_ARCHIVE_REFS: tuple[str, ...] = (
    "V4.3.1_Canonical_Research_OS.md",
    "archive_v4_1",
    "history/",
    "A_appendix_archive_v4_1_reference_v4_3_1.md",
    "10_changelog_v4_3_1.md",
)
FORBIDDEN_WQB_MODULES: tuple[str, ...] = (
    "app",
    "worker",
    "submit_push",
    "superalpha",
    "wqb_backend",
    "post_submission",
    "check_sweep",
)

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
UNSEAL = "ALPHA_UNSEAL"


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
    """Case-insensitive, normalized ownership match (exact file, directory or glob)."""
    try:
        target = normalize_repo_path(path)
    except ValueError:
        return False
    for pattern in (*owned_paths, *extra):
        raw = pattern.strip().replace("\\", "/")
        try:
            norm = normalize_repo_path(raw)
        except ValueError:
            continue
        if any(c in raw for c in "*?["):
            if fnmatch.fnmatch(target, posixpath_lower(raw)):
                return True
        elif raw.endswith("/"):
            if target == norm or target.startswith(norm + "/"):
                return True
        elif target == norm:
            return True
    return False


def posixpath_lower(raw: str) -> str:
    return re.sub(r"^(\./)+", "", raw).lower()


def _split_z(raw: bytes) -> list[str]:
    return [n for n in raw.decode("utf-8").split("\0") if n]


def _changed_files(repo_root: Path, base_ref: str) -> set[str]:
    """Committed diff vs merge-base (renames split), plus working-tree and untracked changes."""
    base = resolve_base(repo_root, base_ref)
    diff = git_bytes(repo_root, "diff", "--no-renames", "--name-only", "-z", f"{base}..HEAD")
    files = set(_split_z(diff.stdout))
    status = git_bytes(repo_root, "status", "--porcelain", "-z", "-uall", "--no-renames")
    files.update(e[3:] for e in _split_z(status.stdout) if len(e) > 3)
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


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _contains_unseal(nodes: list[ast.AST]) -> bool:
    return any(_const_str(sub) == UNSEAL for n in nodes for sub in ast.walk(n))


def _is_environ(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "environ") or (
        isinstance(node, ast.Name) and node.id == "environ"
    )


def _wqb_import_hits(node: ast.Import | ast.ImportFrom) -> list[str]:
    """Checks original (pre-alias) imported names."""
    fulls: list[str] = []
    if isinstance(node, ast.Import):
        fulls = [a.name for a in node.names]
    else:
        base = "." * node.level + (node.module or "")
        fulls = [f"{base}.{a.name}" for a in node.names]
    hits: list[str] = []
    for full in fulls:
        parts = full.split(".")
        if "server" in parts:
            after = parts[parts.index("server") + 1 :]
            if after and after[0] in FORBIDDEN_WQB_MODULES:
                hits.append(f"forbidden WQB import {full}")
        if parts[-1] == "submit_alpha":
            hits.append(f"import of submit_alpha ({full})")
    return hits


def _audit_tree(tree: ast.AST, allow_submit_def: bool = False) -> list[tuple[int, str]]:
    """Return (line, message) findings.

    ``allow_submit_def`` exempts only the ``def submit_alpha`` blocking override itself
    (its name and the strings inside it); calls and other references are still flagged.
    """
    exempt_nodes: set[int] = set()
    if allow_submit_def:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                node.name == "submit_alpha"
            ):
                exempt_nodes.add(id(node))
                exempt_nodes.update(
                    id(sub) for sub in ast.walk(node) if isinstance(sub, ast.Constant)
                )
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if id(node) in exempt_nodes:
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            hits.extend((line, m) for m in _wqb_import_hits(node))
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "submit_alpha"
            or isinstance(node, ast.Name)
            and node.id == "submit_alpha"
        ):
            hits.append((line, "reference to submit_alpha"))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            node.name == "submit_alpha"
        ):
            hits.append((line, "definition of submit_alpha"))
        text = _const_str(node)
        if text is not None:
            if "submit_alpha" in text:
                hits.append((line, "string mentions submit_alpha"))
            normalized = text.replace("\\", "/").lower()
            hits.extend(
                (line, f"hardcoded archive path {ref!r}")
                for ref in FORBIDDEN_ARCHIVE_REFS
                if ref.lower() in normalized
            )
        # ALPHA_UNSEAL environment writes
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Store)
            and _const_str(node.slice) == UNSEAL
        ):
            hits.append((line, f"{UNSEAL} environment write"))
        if isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else ""
            )
            if name in ENV_WRITERS:
                payload: list[ast.AST] = [*node.args, *(k.value for k in node.keywords)]
                if _contains_unseal(payload) or any(k.arg == UNSEAL for k in node.keywords):
                    hits.append((line, f"{UNSEAL} environment write"))
        if (
            isinstance(node, ast.AugAssign)
            and _is_environ(node.target)
            and _contains_unseal([node.value])
        ):
            hits.append((line, f"{UNSEAL} environment write"))
    return hits


def scan_forbidden_ast(repo_root: Path) -> list[str]:
    errors: list[str] = []
    for d in RUNTIME_DIRS:
        base = repo_root / d
        if not base.is_dir():
            continue
        for py in sorted(base.rglob("*.py")):
            rel = py.relative_to(repo_root).as_posix()
            try:
                tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
            except (SyntaxError, UnicodeDecodeError) as exc:
                errors.append(f"{rel}: cannot parse for audit: {exc}")
                continue
            hits = _audit_tree(tree, allow_submit_def=rel.lower() == SUBMIT_BLOCK_FILE)
            errors.extend(f"{rel}:{ln}: {msg}" for ln, msg in hits)
    return errors


def _porcelain(path: Path) -> tuple[list[str], str | None]:
    proc = git_bytes(path, "--no-optional-locks", "status", "--porcelain", check=False)
    if proc.returncode != 0:
        return [], f"git status failed (exit {proc.returncode})"
    lines = proc.stdout.decode("utf-8", errors="replace").splitlines()
    return sorted(line for line in lines if line.strip()), None


def external_snapshot(dag: dict[str, Any]) -> dict[str, list[str]]:
    """Porcelain status lines of every existing external repo (for --pre-run-snapshot)."""
    pins = (dag.get("metadata") or {}).get("external_pins") or {}
    snap: dict[str, list[str]] = {}
    for name, pin in pins.items():
        path = Path(pin["path"])
        if path.is_dir():
            snap[name] = _porcelain(path)[0]
    return snap


def check_external_repos_clean(
    dag: dict[str, Any],
    allow_missing: bool = False,
    snapshot: dict[str, list[str]] | None = None,
) -> list[str]:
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
        branch = git_bytes(
            path, "--no-optional-locks", "symbolic-ref", "--short", "HEAD", check=False
        )
        if branch.returncode != 0:
            errors.append(f"{name}: cannot read checked-out branch (detached HEAD or git error)")
        elif branch.stdout.decode("utf-8").strip() != pin["branch"]:
            got = branch.stdout.decode("utf-8").strip()
            errors.append(f"{name}: checked-out branch {got!r} != pinned {pin['branch']!r}")
        head = git_bytes(path, "--no-optional-locks", "rev-parse", "HEAD", check=False)
        if head.returncode != 0:
            errors.append(f"{name}: git rev-parse HEAD failed (exit {head.returncode})")
        elif not head.stdout.decode("utf-8").strip().startswith(str(pin["commit"])):
            got = head.stdout.decode("utf-8").strip()[:12]
            errors.append(f"{name}: HEAD {got!r} != pinned commit {pin['commit']}")
        lines, err = _porcelain(path)
        if err:
            errors.append(f"{name}: {err}")
            continue
        allowed = set(snapshot.get(name, [])) if snapshot is not None else set()
        new = [line for line in lines if line not in allowed]
        if new:
            errors.append(f"{name}: working tree has new changes: {new[:5]}")
    return errors


def _phase_rank(phase: str) -> int | None:
    m = re.fullmatch(r"P(\d+)[A-Z]?", phase)
    return int(m.group(1)) if m else None


def select_phase_tasks(dag: dict[str, Any], phase: str) -> tuple[list[str], list[str]]:
    """Task ids of every phase up through ``phase`` (P1A/P1B share a level); (tasks, errors)."""
    phases: dict[str, Any] = dag.get("phases") or {}
    if phase not in phases:
        return [], [f"unknown phase {phase!r}; expected one of {sorted(phases)}"]
    target = _phase_rank(phase)
    if target is None:
        return [], [f"cannot rank phase {phase!r}"]
    selected: list[str] = []
    for name, info in phases.items():
        rank = _phase_rank(name)
        if rank is not None and rank <= target:
            selected.extend(info.get("tasks") or [])
    return selected, []


def build_test_commands(
    dag: dict[str, Any], task_ids: list[str], skip_docker: bool
) -> tuple[list[list[str]], bool]:
    """Acceptance commands (deduped, order kept) and whether any selected task needs Docker."""
    cmds: list[list[str]] = []
    needs_docker = False
    for tid in task_ids:
        spec = dag["tasks"][tid]
        needs_docker = needs_docker or bool(spec.get("requires_docker"))
        for part in str(spec.get("acceptance_cmd") or "").split(";"):
            if not part.strip():
                continue
            cmd = shlex.split(part.strip())
            if skip_docker and "pytest" in cmd and "-m" not in cmd:
                cmd = [
                    *cmd[: cmd.index("pytest") + 1],
                    "-m",
                    "not docker",
                    *cmd[cmd.index("pytest") + 1 :],
                ]
            if cmd not in cmds:
                cmds.append(cmd)
    return cmds, needs_docker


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


def _static_targets(repo_root: Path, base_ref: str) -> tuple[list[str], list[str]]:
    """Lint targets (dirs + every changed .py) and mypy targets (production .py only)."""
    changed = sorted(
        f
        for f in _changed_files(repo_root, base_ref)
        if f.endswith(".py") and (repo_root / f).is_file()
    )
    lint = [d for d in LINT_DIRS if (repo_root / d).is_dir()]
    types = [d for d in TYPE_DIRS if (repo_root / d).is_dir()]

    def covered(f: str, dirs: list[str]) -> bool:
        return any(f.startswith(d + "/") for d in dirs)

    lint += [f for f in changed if not covered(f, lint)]
    types += [f for f in changed if not f.startswith("tests/") and not covered(f, types)]
    return lint, types


def run_gate(
    task_id: str | None,
    phase_gate: str | None,
    skip_docker: bool,
    base_ref: str,
    repo_root: Path,
    allow_missing_external: bool = False,
    pre_run_snapshot: dict[str, list[str]] | None = None,
) -> int:
    dag_path = repo_root / "plans" / "TASK_DAG.yaml"
    ok = True
    result = validate_dag(dag_path, repo_root)
    ok &= _step("1. validate_dag", result.errors)
    if not result.ok:
        return 1
    dag = load_dag(dag_path)
    selected: list[str] = []
    if task_id is not None:
        if task_id not in dag["tasks"]:
            print(f"[FAIL] unknown task {task_id}")
            return 1
        ok &= _step("2. owned_paths boundary", check_owned_paths(task_id, dag, repo_root, base_ref))
        selected.append(task_id)
    if phase_gate is not None:
        phase_tasks, phase_errors = select_phase_tasks(dag, phase_gate)
        if phase_errors:
            _step("0. phase selection", phase_errors)
            return 1
        selected.extend(t for t in phase_tasks if t not in selected)

    lint, types = _static_targets(repo_root, base_ref)
    py = sys.executable
    ok &= _tool_step("3a. ruff check", [py, "-m", "ruff", "check", *lint], repo_root)
    ok &= _tool_step(
        "3b. ruff format --check", [py, "-m", "ruff", "format", "--check", *lint], repo_root
    )
    ok &= _tool_step("4. mypy", [py, "-m", "mypy", *types], repo_root)
    ok &= _step("5. forbidden path/import AST audit", scan_forbidden_ast(repo_root))
    ok &= _step(
        "6. external repos clean",
        check_external_repos_clean(dag, allow_missing_external, pre_run_snapshot),
    )

    errors7: list[str] = []
    cmds, needs_docker = build_test_commands(dag, selected, skip_docker)
    if needs_docker and not skip_docker and _run(["docker", "info"], repo_root).returncode != 0:
        errors7.append("docker daemon unavailable (use --skip-docker)")
    if not errors7:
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
    p.add_argument("--pre-run-snapshot", type=Path, help="JSON snapshot of pre-existing dirtiness")
    p.add_argument("--write-pre-run-snapshot", type=Path, help="write the snapshot and exit")
    args = p.parse_args(argv)
    if args.write_pre_run_snapshot:
        dag = load_dag(args.repo_root / "plans" / "TASK_DAG.yaml")
        args.write_pre_run_snapshot.write_text(
            json.dumps(external_snapshot(dag), indent=2), encoding="utf-8"
        )
        return 0
    snapshot = None
    if args.pre_run_snapshot:
        snapshot = json.loads(args.pre_run_snapshot.read_text(encoding="utf-8"))
    if not args.task and not args.phase_gate:
        p.error("--task or --phase-gate is required")
    return run_gate(
        args.task,
        args.phase_gate,
        args.skip_docker,
        args.base_ref,
        args.repo_root,
        args.allow_missing_external,
        snapshot,
    )


if __name__ == "__main__":
    sys.exit(main())
