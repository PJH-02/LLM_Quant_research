"""Deterministic dev-loop gate (02_DEV_LOOP_ENGINEERING §2).

Usage: uv run python tools/dev_gate.py --task <TASK_ID> [--phase-gate P] [--skip-docker]
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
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

from tools.review_attest import git_bytes, git_file_bytes, resolve_base
from tools.validate_dag import load_dag, normalize_repo_path, validate_dag

FORBIDDEN_ARCHIVE_REFS: tuple[str, ...] = (
    "V4.3.1_Canonical_Research_OS.md",
    "archive_v4_1",
    "history/",
    "A_appendix_archive_v4_1_reference_v4_3_1.md",
    "10_changelog_v4_3_1.md",
    "V4.3.1_Freeze_Report.md",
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
    "src/core",
    "src/research",
    "src/evaluation",
    "src/adapters",
    "src/silos",
    "src/registry",
    "src/collaboration",
)
LINT_DIRS: tuple[str, ...] = (*RUNTIME_DIRS, "tools", "tests")
TYPE_DIRS: tuple[str, ...] = (*RUNTIME_DIRS, "tools")
SUBMIT_BLOCK_FILE = "src/adapters/genomic_wqb/nosubmit_client.py"
SUBMIT_METHOD = "submit_alpha"
SUBMISSION_URL = re.compile(r"/alphas/(?:[^/\s]+/)+submit(?:[/?#\s]|$)")
UNSEAL = "ALPHA_UNSEAL"
ENVIRONMENTS = {"os.environ", "os.environb"}
PATH_FACTORIES = {
    "pathlib.Path",
    "pathlib.PurePath",
    "pathlib.PurePosixPath",
    "pathlib.PureWindowsPath",
    "pathlib.PosixPath",
    "pathlib.WindowsPath",
    "os.path.join",
}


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
        raw = pattern.replace("\\", "/")
        try:
            norm = normalize_repo_path(raw)
        except ValueError:
            continue
        if any(c in raw for c in "*?["):
            if fnmatch.fnmatchcase(target, norm):
                return True
        elif raw.endswith("/"):
            if target == norm or target.startswith(norm + "/"):
                return True
        elif target == norm:
            return True
    return False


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


type Literal = str | bytes | dict[str | bytes, Literal] | list[Literal] | None


def _call_arg(call: ast.Call, position: int, keyword: str = "") -> ast.expr | None:
    if position < len(call.args):
        return call.args[position]
    return next((kw.value for kw in call.keywords if kw.arg == keyword), None)


def _unseal_key(value: Literal) -> bool:
    return (isinstance(value, str) and value.upper() == UNSEAL) or (
        isinstance(value, bytes) and value.upper() == UNSEAL.encode("ascii")
    )


def _update_keys(value: Literal) -> list[Literal]:
    if isinstance(value, dict):
        return list(value)
    if isinstance(value, list):
        return [pair[0] for pair in value if isinstance(pair, list) and len(pair) == 2]
    return []


class _Audit(ast.NodeVisitor):
    """Inspect syntax and simple bindings without importing or evaluating the audited code."""

    def __init__(self, allow_submit_def: bool, audit_gate: bool) -> None:
        self.allow_submit_def = allow_submit_def
        self.audit_gate = audit_gate
        self.hits: list[tuple[int, str]] = []
        self.literals: list[dict[str, Literal]] = [{}]
        self.references: list[dict[str, str]] = [{}]
        self.diagnostics: set[ast.AST] = set()
        self.in_blocking_method = False

    def _hit(self, node: ast.AST, msg: str) -> None:
        self.hits.append((getattr(node, "lineno", 0), msg))

    def _bind(self, name: str, literal: Literal = None, reference: str = "") -> None:
        self.literals[-1][name] = literal
        self.references[-1][name] = reference

    def _reference(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            for scope in reversed(self.references):
                if node.id in scope:
                    return scope[node.id]
            if node.id in {"dict", "__import__", "os", "importlib", "pathlib"}:
                return node.id
        if isinstance(node, ast.Attribute):
            base = self._reference(node.value)
            if base:
                return f"{base}.{node.attr}"
        return ""

    def _literal(self, node: ast.expr | None) -> Literal:
        if isinstance(node, ast.Name):
            for scope in reversed(self.literals):
                if node.id in scope:
                    return scope[node.id]
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            return node.value
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self._literal(item) for item in node.elts]
        if isinstance(node, ast.Dict):
            mapping: dict[str | bytes, Literal] = {}
            for key, value in zip(node.keys, node.values, strict=True):
                literal_key = self._literal(key)
                literal_value = self._literal(value)
                if isinstance(literal_key, (str, bytes)):
                    mapping[literal_key] = literal_value
                elif key is None and isinstance(literal_value, dict):
                    mapping.update(literal_value)
            return mapping
        if isinstance(node, ast.Call) and self._reference(node.func) == "dict":
            initial = self._literal(_call_arg(node, 0))
            entries: dict[str | bytes, Literal] = {}
            if isinstance(initial, dict):
                entries.update(initial)
            elif isinstance(initial, list):
                for pair in initial:
                    if (
                        isinstance(pair, list)
                        and len(pair) == 2
                        and isinstance(pair[0], (str, bytes))
                    ):
                        entries[pair[0]] = pair[1]
            for kw in node.keywords:
                keyword_value = self._literal(kw.value)
                if kw.arg is not None:
                    entries[kw.arg] = keyword_value
                elif isinstance(keyword_value, dict):
                    entries.update(keyword_value)
            return entries
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self._literal(node.left), self._literal(node.right)
            if isinstance(left, str) and isinstance(right, str):
                return left + right
            if isinstance(left, bytes) and isinstance(right, bytes):
                return left + right
            if isinstance(left, list) and isinstance(right, list):
                return left + right
        return None

    def _template(self, node: ast.expr) -> str:
        value = self._literal(node)
        if isinstance(value, str):
            return value
        if isinstance(node, ast.JoinedStr):
            return "".join(self._template(chunk) for chunk in node.values)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "format"
        ):
            return self._template(node.func.value)
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Mod):
                return self._template(node.left)
            if isinstance(node.op, ast.Add):
                return self._template(node.left) + self._template(node.right)
        return "{value}"

    def _archive(self, node: ast.AST, value: Literal, *, component: bool = False) -> None:
        if not isinstance(value, str) or not value or (not component and value != value.strip()):
            return
        path = value.replace("\\", "/").lower()
        parts = path.split("/")
        for ref in FORBIDDEN_ARCHIVE_REFS:
            name = ref.lower().rstrip("/")
            if name == "history" and len(parts) == 1 and not component:
                continue
            if name in parts and (
                component
                or all(re.fullmatch(r"[\w.:-]*", part) for part in parts[: parts.index(name)])
            ):
                self._hit(node, f"hardcoded archive path {ref!r}")

    def _import_hit(self, node: ast.AST, full: str) -> None:
        parts = full.split(".")
        if "server" in parts:
            after = parts[parts.index("server") + 1 :]
            if after and after[0] in FORBIDDEN_WQB_MODULES:
                self._hit(node, f"forbidden WQB import {full}")
        if parts[-1] == SUBMIT_METHOD:
            self._hit(node, f"import of {SUBMIT_METHOD} ({full})")

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._import_hit(node, alias.name)
            root = alias.name.split(".")[0]
            self._bind(alias.asname or root, reference=alias.name if alias.asname else root)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = "." * node.level + (node.module or "")
        for alias in node.names:
            full = f"{base}.{alias.name}"
            self._import_hit(node, full)
            self._bind(alias.asname or alias.name, reference=full)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        literal, reference = self._literal(node.value), self._reference(node.value)
        for target in node.targets:
            self._bind_target(target, literal, reference)

    def _bind_target(self, target: ast.expr, literal: Literal, reference: str) -> None:
        if isinstance(target, ast.Name):
            self._bind(target.id, literal, reference)
        elif isinstance(target, (ast.Tuple, ast.List)):
            values = (
                literal
                if isinstance(literal, list) and len(literal) == len(target.elts)
                else ([None] * len(target.elts))
            )
            for item, value in zip(target.elts, values, strict=True):
                self._bind_target(item, value, "")

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        if isinstance(node.target, ast.Name) and node.value is not None:
            self._bind(node.target.id, self._literal(node.value), self._reference(node.value))

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for child in ast.iter_child_nodes(node):
            if child not in node.body:
                self.visit(child)
        self.literals.append({})
        self.references.append({})
        for stmt in node.body:
            self.visit(stmt)
        self.literals.pop()
        self.references.pop()
        self._bind(node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        blocking = self.allow_submit_def and node.name == SUBMIT_METHOD
        if node.name == SUBMIT_METHOD and not blocking:
            self._hit(node, f"definition of {SUBMIT_METHOD}")
        for child in ast.iter_child_nodes(node):
            if child not in node.body:
                self.visit(child)
        previous = self.in_blocking_method
        self.in_blocking_method = blocking
        if blocking and isinstance(node.body[0], ast.Expr):
            docstring = node.body[0].value
            if isinstance(docstring, ast.Constant) and isinstance(docstring.value, str):
                self.diagnostics.add(docstring)
        self._bind(node.name)
        self.literals.append({})
        self.references.append({})
        args = node.args
        for param in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if param is not None:
                self._bind(param.arg)
        for stmt in node.body:
            self.visit(stmt)
        self.references.pop()
        self.literals.pop()
        self.in_blocking_method = previous

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Raise(self, node: ast.Raise) -> None:
        if self.in_blocking_method and isinstance(node.exc, ast.Call):
            func = node.exc.func
            name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else ""
            )
            # Only direct, literal messages to an exception constructor are diagnostic.
            if name[:1].isupper():
                for arg in (*node.exc.args, *(kw.value for kw in node.exc.keywords)):
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        self.diagnostics.add(arg)
                    elif isinstance(arg, ast.JoinedStr):
                        self.diagnostics.update(
                            chunk for chunk in arg.values if isinstance(chunk, ast.Constant)
                        )
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if (
            isinstance(node.ctx, ast.Store)
            and self._reference(node.value) in ENVIRONMENTS
            and _unseal_key(self._literal(node.slice))
        ):
            self._hit(node, f"{UNSEAL} environment write")
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if (
            isinstance(node.op, ast.BitOr)
            and self._reference(node.target) in ENVIRONMENTS
            and any(_unseal_key(key) for key in _update_keys(self._literal(node.value)))
        ):
            self._hit(node, f"{UNSEAL} environment write")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        reference = self._reference(node.func)
        if reference in {"importlib.import_module", "__import__", "builtins.__import__"}:
            name = self._literal(_call_arg(node, 0, "name"))
            if isinstance(name, str):
                self._import_hit(node, name)
                if reference != "importlib.import_module":
                    members = self._literal(_call_arg(node, 3, "fromlist"))
                    if isinstance(members, list):
                        for member in members:
                            if isinstance(member, str):
                                self._import_hit(node, f"{name}.{member}")
        method = reference.rpartition(".")[2]
        receiver = reference.rpartition(".")[0]
        keys: list[Literal] = []
        if reference == "os.putenv" or (
            receiver in ENVIRONMENTS and method in {"__setitem__", "setdefault"}
        ):
            keys = [self._literal(_call_arg(node, 0, "key"))]
        elif receiver in ENVIRONMENTS and method == "update":
            keys = _update_keys(self._literal(_call_arg(node, 0)))
            for kw in node.keywords:
                keys.extend(_update_keys(self._literal(kw.value)) if kw.arg is None else [kw.arg])
        if any(_unseal_key(key) for key in keys):
            self._hit(node, f"{UNSEAL} environment write")
        if reference in PATH_FACTORIES:
            for arg in node.args:
                self._archive(arg, self._literal(arg), component=True)
        if isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            self._check_url(node)
        self.generic_visit(node)

    def _check_url(self, node: ast.expr) -> None:
        if SUBMISSION_URL.search(self._template(node)):
            self._hit(node, "forbidden submission URL")

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if isinstance(node.op, ast.Div):
            for operand in (node.left, node.right):
                self._archive(operand, self._literal(operand), component=True)
        elif isinstance(node.op, (ast.Mod, ast.Add)):
            self._check_url(node)
            self._archive(node, self._literal(node))
        self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self._check_url(node)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            if node not in self.diagnostics and SUBMIT_METHOD in node.value:
                self._hit(node, f"string mentions {SUBMIT_METHOD}")
            self._check_url(node)
            self._archive(node, node.value)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == SUBMIT_METHOD:
            self._hit(node, f"reference to {SUBMIT_METHOD}")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == SUBMIT_METHOD:
            self._hit(node, f"reference to {SUBMIT_METHOD}")
        self.generic_visit(node)

    def visit_Module(self, node: ast.Module) -> None:
        # The gate declares its own policy strings. Audit every other statement normally.
        for stmt in node.body:
            value = None
            name = ""
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                name, value = stmt.target.id, stmt.value
            elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target = stmt.targets[0]
                if isinstance(target, ast.Name):
                    name, value = target.id, stmt.value
            if self.audit_gate and value is not None:
                if (
                    name == "FORBIDDEN_ARCHIVE_REFS"
                    and isinstance(value, ast.Tuple)
                    and all(
                        isinstance(item, ast.Constant) and item.value in FORBIDDEN_ARCHIVE_REFS
                        for item in value.elts
                    )
                ):
                    continue
                if (
                    name == "SUBMIT_METHOD"
                    and isinstance(value, ast.Constant)
                    and value.value == SUBMIT_METHOD
                ):
                    continue
            self.visit(stmt)


def scan_forbidden_ast(repo_root: Path, base_ref: str = "main") -> list[str]:
    errors: list[str] = []
    paths = {
        py.relative_to(repo_root).as_posix()
        for directory in RUNTIME_DIRS
        for py in (repo_root / directory).rglob("*.py")
    }
    if (repo_root / ".git").exists():
        paths.update(_changed_files(repo_root, base_ref))
    archive_roots = {p.rstrip("/").lower() for p in FORBIDDEN_ARCHIVE_REFS}
    for rel in sorted(paths):
        key = rel.lower()
        py = repo_root / rel
        if (
            not key.endswith(".py")
            or key.startswith("tests/")
            or key.split("/")[0] in archive_roots
            or not py.is_file()
        ):
            continue
        try:
            resolved = py.resolve().relative_to(repo_root.resolve())
            if resolved.parts[0].lower() in archive_roots:
                raise ValueError("resolves to an archive path")
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError, ValueError) as exc:
            errors.append(f"{rel}: cannot parse for audit: {exc}")
            continue
        audit = _Audit(
            allow_submit_def=key == SUBMIT_BLOCK_FILE, audit_gate=key == "tools/dev_gate.py"
        )
        audit.visit(tree)
        errors.extend(f"{rel}:{line}: {msg}" for line, msg in dict.fromkeys(audit.hits))
    return errors


def _external_git(path: Path, *args: str) -> bytes:
    return git_bytes(path, "--no-optional-locks", *args).stdout


def _external_state(path: Path) -> tuple[str, str, list[str]]:
    status = _split_z(
        _external_git(
            path,
            "status",
            "--porcelain=v1",
            "-uall",
            "-z",
            "--no-renames",
            "--ignore-submodules=none",
        )
    )
    head = _external_git(path, "rev-parse", "--verify", "HEAD^{commit}").decode("utf-8").strip()
    branch = _external_git(path, "symbolic-ref", "--short", "HEAD").decode("utf-8").strip()
    state = list(status)
    diff_args = ("diff", "--binary", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none")
    if any(not entry.startswith("?? ") for entry in status):
        for label, args in (("staged", ("--cached",)), ("unstaged", ())):
            diff = _external_git(path, *diff_args, *args, "--")
            state.append(f"{label} SHA-256 {hashlib.sha256(diff).hexdigest()}")
    for entry in status:
        if entry.startswith("?? "):
            name = entry[3:]
            content = git_file_bytes(path / name)
            state.append(f"untracked SHA-256 {hashlib.sha256(content).hexdigest()} {name}")
    return branch, head, sorted(state)


def external_snapshot(dag: dict[str, Any]) -> dict[str, list[str]]:
    """Capture status and content fingerprints for existing external repos."""
    pins = (dag.get("metadata") or {}).get("external_pins") or {}
    snap: dict[str, list[str]] = {}
    for name, pin in pins.items():
        path = Path(pin["path"])
        if path.is_dir():
            _, _, snap[name] = _external_state(path)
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
        try:
            branch, head, state = _external_state(path)
        except (OSError, RuntimeError, UnicodeError) as exc:
            errors.append(f"{name}: {exc}")
            continue
        if branch != pin["branch"]:
            errors.append(f"{name}: checked-out branch {branch!r} != pinned {pin['branch']!r}")
        if not head.startswith(str(pin["commit"])):
            errors.append(f"{name}: HEAD {head[:12]!r} != pinned commit {pin['commit']}")
        allowed = set(snapshot.get(name, [])) if snapshot is not None else set()
        changes = sorted(set(state).symmetric_difference(allowed))
        if changes:
            errors.append(
                f"{name}: working tree has new changes relative to snapshot: {changes[:5]}"
            )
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


def _executable(token: str) -> str:
    return token.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")


def _pytest_args_start(cmd: list[str]) -> int | None:
    index = 0
    if len(cmd) > 2 and _executable(cmd[0]) == "uv" and cmd[1] == "run":
        index = 2
        uv_value_options = {
            "--project",
            "--directory",
            "--python",
            "-p",
            "--with",
            "--with-editable",
            "--with-requirements",
            "--group",
            "--no-group",
            "--only-group",
            "--extra",
            "--env-file",
            "--index",
            "--default-index",
            "--index-url",
            "--extra-index-url",
            "--find-links",
            "-f",
        }
        while index < len(cmd) and cmd[index].startswith("-"):
            option = cmd[index]
            index += 2 if option in uv_value_options else 1
            if option == "--":
                break
    if index >= len(cmd):
        return None
    executable = _executable(cmd[index])
    if executable == "pytest":
        return index + 1
    if not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?|py", executable):
        return None
    index += 1
    while index < len(cmd) and cmd[index].startswith("-"):
        option = cmd[index]
        if option == "-m":
            return index + 2 if cmd[index + 1 : index + 2] == ["pytest"] else None
        if option in {"-c", "-", "--"}:
            break
        index += 2 if option in {"-W", "-X", "--check-hash-based-pycs"} else 1
    return None


def _exclude_docker(cmd: list[str]) -> list[str]:
    start = _pytest_args_start(cmd)
    if start is None:
        return cmd
    end = cmd.index("--", start) if "--" in cmd[start:] else len(cmd)
    # Pytest honors the last marker selection if several are provided.
    for index in range(end - 1, start - 1, -1):
        option = cmd[index]
        if option == "-m":
            if index + 1 == end:
                return cmd  # pytest will report the missing expression
            return [*cmd[: index + 1], f"({cmd[index + 1]}) and not docker", *cmd[index + 2 :]]
        if option.startswith("-m"):
            expression = option[2:].removeprefix("=")
            return [*cmd[:index], "-m", f"({expression}) and not docker", *cmd[index + 1 :]]
    return [*cmd[:end], "-m", "not docker", *cmd[end:]]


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
            if skip_docker:
                cmd = _exclude_docker(cmd)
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
    changed = (
        sorted(
            f
            for f in _changed_files(repo_root, base_ref)
            if f.endswith(".py") and (repo_root / f).is_file()
        )
        if (repo_root / ".git").exists()
        else []
    )
    lint = [d for d in LINT_DIRS if (repo_root / d).is_dir()]
    types = [d for d in TYPE_DIRS if (repo_root / d).is_dir()]

    def covered(f: str, dirs: list[str]) -> bool:
        return any(f.startswith(d + "/") for d in dirs)

    lint += [f for f in changed if not covered(f, lint)]
    types += [f for f in changed if not f.startswith("tests/") and not covered(f, types)]
    return lint, types


def run_repo_check(skip_docker: bool, base_ref: str, repo_root: Path) -> int:
    """Run repository-wide checks without requiring ``plans/TASK_DAG.yaml``."""
    lint, types = _static_targets(repo_root, base_ref)
    py = sys.executable
    ok = True
    ok &= _tool_step("1a. ruff check", [py, "-m", "ruff", "check", *lint], repo_root)
    ok &= _tool_step(
        "1b. ruff format --check", [py, "-m", "ruff", "format", "--check", *lint], repo_root
    )
    ok &= _tool_step("2. mypy", [py, "-m", "mypy", *types], repo_root)
    ok &= _step("3. forbidden path/import AST audit", scan_forbidden_ast(repo_root, base_ref))
    pytest_cmd = [py, "-m", "pytest", "-q"]
    if skip_docker:
        pytest_cmd = _exclude_docker(pytest_cmd)
    ok &= _tool_step("4. pytest", pytest_cmd, repo_root)
    print("GATE PASSED" if ok else "GATE FAILED")
    return 0 if ok else 1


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
    ok &= _step("5. forbidden path/import AST audit", scan_forbidden_ast(repo_root, base_ref))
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
    p.add_argument("--repo-check", action="store_true")
    p.add_argument("--skip-docker", action="store_true")
    p.add_argument("--base-ref", default="main")
    p.add_argument("--allow-missing-external", action="store_true")
    p.add_argument("--repo-root", type=Path, default=_ROOT)
    p.add_argument("--pre-run-snapshot", type=Path, help="JSON snapshot of pre-existing dirtiness")
    p.add_argument("--write-pre-run-snapshot", type=Path, help="write the snapshot and exit")
    args = p.parse_args(argv)
    if args.write_pre_run_snapshot:
        dag = load_dag(args.repo_root / "plans" / "TASK_DAG.yaml")
        try:
            snap = external_snapshot(dag)
            args.write_pre_run_snapshot.write_text(json.dumps(snap, indent=2), encoding="utf-8")
        except (OSError, RuntimeError, UnicodeError) as exc:
            print(f"[FAIL] external snapshot: {exc}", file=sys.stderr)
            return 1
        return 0
    snapshot = None
    if args.pre_run_snapshot:
        snapshot = json.loads(args.pre_run_snapshot.read_text(encoding="utf-8"))
    if args.repo_check:
        if args.task or args.phase_gate:
            p.error("--repo-check cannot be combined with --task or --phase-gate")
        return run_repo_check(args.skip_docker, args.base_ref, args.repo_root)
    if not args.task and not args.phase_gate:
        p.error("--task, --phase-gate, or --repo-check is required")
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
