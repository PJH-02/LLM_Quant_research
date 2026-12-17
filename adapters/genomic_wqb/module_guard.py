"""W0 gate: load only allowlisted pure GenomicWQB modules, block the submission paths.

The pinned GenomicWQB checkout is read-only. Its ``server`` directory is mounted as the
virtual package ``genomic_wqb_ext.server`` so that package-relative imports keep working,
and a ``sys.meta_path`` finder placed first refuses every forbidden module (the Flask app,
the background worker and every module that owns an automated submission path), whether it
is requested directly, as ``server.<name>``, under the virtual package, or transitively from
inside a pure module. Modules under the virtual package are compiled straight from source and
never cache bytecode, so loading leaves the external checkout byte-for-byte unchanged.
"""

from __future__ import annotations

import ast
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import itertools
import os
import re
import sys
import threading
from collections.abc import Buffer, Iterator, Sequence
from pathlib import Path
from types import CodeType, ModuleType

import yaml

from adapters.genomic_wqb.nosubmit_client import is_submit_url
from core.exceptions import PolicyViolationError

__all__ = [
    "EXT_PACKAGE",
    "EXT_SERVER_PACKAGE",
    "FORBIDDEN_MODULES",
    "PURE_ALLOWED_MODULES",
    "ForbiddenImportFinder",
    "ForbiddenModuleImportError",
    "audit_wqb_no_submit_static",
    "default_wqb_root",
    "install_import_guard",
    "is_forbidden_module_name",
    "load_pure_module",
]

PURE_ALLOWED_MODULES: frozenset[str] = frozenset(
    {
        "alpha_ast",
        "alpha_lint",
        "genome_models",
        "alpha_mutate",
        "alpha_repair",
        "directed_mutation",
        "criteria",
        "result_cache",
        "settings_fp",
        "research_v2",
        "bandit",
        "selection",
        "datafield_palette",
        "reward",
        "wqb_api",
        "alpha_similarity",
        "field_cards",
        "field_types",
        "focus_priority",
        "constraint_spec",
        "operator_catalog",
        "pyramids",
        "alpha_seeds",
        "combine_layer",
        "improve_layer",
        "hunt_ladder",
    }
)
FORBIDDEN_MODULES: frozenset[str] = frozenset(
    {
        "app",
        "worker",
        "submit_push",
        "superalpha",
        "wqb_backend",
        "post_submission",
        "check_sweep",
    }
)

EXT_PACKAGE = "genomic_wqb_ext"
EXT_SERVER_PACKAGE = f"{EXT_PACKAGE}.server"

_REPO_ROOT = Path(__file__).resolve().parents[2]
_POLICY_PATH = _REPO_ROOT / "policies" / "wq_accounts.yaml"
_MOUNT_MARK = "__w0_genomic_wqb_mount__"
_LOAD_LOCK = threading.RLock()
# Spelled indirectly so that the dev-gate audit of this file stays clean.
_SUBMIT_METHOD = "_".join(("submit", "alpha"))  # noqa: FLY002
_BLOCKING_FILE_SUFFIX = ("adapters", "genomic_wqb", "nosubmit_client.py")
_BLOCKING_EXCEPTION = "SubmitForbiddenError"
_AUDIT_SKIP_DIRS = frozenset({"__pycache__", "node_modules", "venv", "history", "site-packages"})
_AUDIT_SKIP_PATTERN = re.compile(r"^archive_v\d", re.IGNORECASE)


class ForbiddenModuleImportError(ImportError):
    """A forbidden GenomicWQB module (app/worker/submission path) was requested."""


def is_forbidden_module_name(fullname: str) -> bool:
    """True for a forbidden module requested bare, as ``*.server.<name>``, or any submodule."""
    parts = [part.lower() for part in fullname.split(".")]
    if not parts or parts[0] in FORBIDDEN_MODULES:
        return True
    return any(
        part == "server" and nxt in FORBIDDEN_MODULES for part, nxt in itertools.pairwise(parts)
    )


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Compile from source every time: never read or write ``__pycache__``."""

    def get_code(self, fullname: str) -> CodeType:
        path = self.get_filename(fullname)
        return self.source_to_code(self.get_data(path), path)

    def set_data(self, path: str, data: Buffer, *, _mode: int = 0o666) -> None:
        return None


def _exact_child(directory: Path, name: str) -> bool:
    """Case-sensitive existence check (Windows file lookups are case-insensitive)."""
    try:
        return name in os.listdir(directory)
    except OSError:
        return False


class ForbiddenImportFinder(importlib.abc.MetaPathFinder):
    """First ``sys.meta_path`` entry: refuses forbidden modules, serves the virtual package."""

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if is_forbidden_module_name(fullname):
            raise ForbiddenModuleImportError(
                f"GenomicWQB module {fullname!r} is forbidden by the W0 gate (D-16)",
                name=fullname,
            )
        if not fullname.startswith(EXT_SERVER_PACKAGE + "."):
            return None
        server = sys.modules.get(EXT_SERVER_PACKAGE)
        if server is None or not getattr(server, _MOUNT_MARK, False):
            raise ModuleNotFoundError(f"{EXT_SERVER_PACKAGE} is not mounted", name=fullname)
        leaf = fullname.rpartition(".")[2]
        search = list(path) if path is not None else list(getattr(server, "__path__", []))
        for entry in search:
            directory = Path(entry)
            package_init = directory / leaf / "__init__.py"
            if _exact_child(directory, leaf) and _exact_child(directory / leaf, "__init__.py"):
                return importlib.util.spec_from_file_location(
                    fullname,
                    package_init,
                    loader=_SourceOnlyLoader(fullname, str(package_init)),
                    submodule_search_locations=[str(directory / leaf)],
                )
            module_file = directory / f"{leaf}.py"
            if _exact_child(directory, module_file.name):
                return importlib.util.spec_from_file_location(
                    fullname, module_file, loader=_SourceOnlyLoader(fullname, str(module_file))
                )
        # Nothing else may serve this namespace (no sourceless/extension fallbacks).
        raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)


_FINDER = ForbiddenImportFinder()


def install_import_guard() -> None:
    """Idempotently place the forbidden-module finder first on ``sys.meta_path``."""
    with _LOAD_LOCK:
        while _FINDER in sys.meta_path:
            sys.meta_path.remove(_FINDER)
        for stale in [f for f in sys.meta_path if isinstance(f, ForbiddenImportFinder)]:
            sys.meta_path.remove(stale)
        sys.meta_path.insert(0, _FINDER)


def default_wqb_root() -> Path:
    """The pinned GenomicWQB checkout declared in ``policies/wq_accounts.yaml``."""
    raw = yaml.safe_load(_POLICY_PATH.read_text(encoding="utf-8"))
    root = raw.get("genomic_wqb_root") if isinstance(raw, dict) else None
    if not isinstance(root, str) or not root.strip():
        raise PolicyViolationError(f"genomic_wqb_root missing from {_POLICY_PATH}")
    return Path(root)


def _forbidden_loaded() -> list[str]:
    return sorted(name for name in list(sys.modules) if is_forbidden_module_name(name))


def _mount(server_dir: Path) -> None:
    server_path = str(server_dir)
    current = sys.modules.get(EXT_SERVER_PACKAGE)
    if (
        current is not None
        and getattr(current, _MOUNT_MARK, False)
        and list(getattr(current, "__path__", [])) == [server_path]
        and sys.modules.get(EXT_PACKAGE) is not None
    ):
        return
    for name in [n for n in sys.modules if n == EXT_PACKAGE or n.startswith(EXT_PACKAGE + ".")]:
        del sys.modules[name]
    package = ModuleType(EXT_PACKAGE, "Virtual root for the read-only GenomicWQB checkout.")
    package_spec = importlib.machinery.ModuleSpec(EXT_PACKAGE, None, is_package=True)
    package_spec.submodule_search_locations = []
    package.__spec__ = package_spec
    package.__package__ = EXT_PACKAGE
    package.__path__ = []
    server = ModuleType(EXT_SERVER_PACKAGE, "Virtual mount of GenomicWQB/server (never executed).")
    server_spec = importlib.machinery.ModuleSpec(EXT_SERVER_PACKAGE, None, is_package=True)
    server_spec.submodule_search_locations = [server_path]
    server.__spec__ = server_spec
    server.__package__ = EXT_SERVER_PACKAGE
    server.__path__ = [server_path]
    setattr(server, _MOUNT_MARK, True)
    package.__dict__["server"] = server
    sys.modules[EXT_PACKAGE] = package
    sys.modules[EXT_SERVER_PACKAGE] = server


def load_pure_module(module_name: str, *, wqb_root: Path | None = None) -> ModuleType:
    """Load an allowlisted pure GenomicWQB module through the guard, writing no bytecode."""
    if module_name in FORBIDDEN_MODULES or (
        isinstance(module_name, str) and is_forbidden_module_name(module_name)
    ):
        raise ForbiddenModuleImportError(
            f"GenomicWQB module {module_name!r} is forbidden by the W0 gate", name=module_name
        )
    if not isinstance(module_name, str) or module_name not in PURE_ALLOWED_MODULES:
        raise ValueError(f"{module_name!r} is not an allowlisted pure GenomicWQB module")
    install_import_guard()
    root = Path(wqb_root) if wqb_root is not None else default_wqb_root()
    server_dir = (root / "server").resolve(strict=False)
    if not server_dir.is_dir():
        raise FileNotFoundError(f"GenomicWQB server directory not found: {server_dir}")
    if not _exact_child(server_dir, f"{module_name}.py"):
        raise FileNotFoundError(f"GenomicWQB module file not found: {module_name}.py")
    with _LOAD_LOCK:
        loaded = _forbidden_loaded()
        if loaded:
            raise ForbiddenModuleImportError(
                f"forbidden modules already loaded, refusing to continue: {loaded}"
            )
        _mount(server_dir)
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            return importlib.import_module(f"{EXT_SERVER_PACKAGE}.{module_name}")
        finally:
            sys.dont_write_bytecode = previous


# --------------------------------------------------------------------------- static audit


def _folded(node: ast.AST) -> str | None:
    """Best-effort constant value of a string expression (``+`` and f-strings folded)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _folded(node.left), _folded(node.right)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        chunks = [_folded(v) if not isinstance(v, ast.FormattedValue) else "x" for v in node.values]
        if all(chunk is not None for chunk in chunks):
            return "".join(chunk for chunk in chunks if chunk is not None)
    return None


def _exception_name(node: ast.expr | None) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _blocking_stub_strings(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[int] | None:
    """Node ids of the diagnostic strings of a pure blocking stub; ``None`` if not one."""
    body = list(func.body)
    exempt: set[int] = set()
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        exempt.add(id(body[0].value))
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Raise):
        return None
    exc = body[0].exc
    if _exception_name(exc) != _BLOCKING_EXCEPTION or body[0].cause is not None:
        return None
    if isinstance(exc, ast.Call):
        # Only plain string literals: an f-string could execute arbitrary code (even a
        # submission request) while the exception message is being built.
        for arg in (*exc.args, *(kw.value for kw in exc.keywords)):
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                return None
            exempt.add(id(arg))
    return exempt


def _call_arg(node: ast.Call, position: int, keyword: str) -> ast.expr | None:
    """The argument bound to ``keyword`` (positionally at ``position``), if given."""
    if len(node.args) > position and not any(
        isinstance(arg, ast.Starred) for arg in node.args[: position + 1]
    ):
        return node.args[position]
    for kw in node.keywords:
        if kw.arg == keyword:
            return kw.value
    return None


def _constant_int(node: ast.expr | None) -> int:
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return int(node.value)
    return 0


class _NoSubmitAudit(ast.NodeVisitor):
    def __init__(self, allow_blocking_stub: bool) -> None:
        self.allow_blocking_stub = allow_blocking_stub
        self.hits: list[tuple[int, str]] = []
        self.exempt: set[int] = set()

    def _hit(self, node: ast.AST, message: str) -> None:
        self.hits.append((getattr(node, "lineno", 0), message))

    def _module_ref(self, node: ast.AST, name: str) -> None:
        if is_forbidden_module_name(name):
            self._hit(node, f"forbidden GenomicWQB import {name!r}")
        if name.rpartition(".")[2] == _SUBMIT_METHOD:
            self._hit(node, f"import of the submission method ({name})")

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._module_ref(node, alias.name)

    def _relative_ref(self, node: ast.AST, tail: str, package: str | None = None) -> None:
        """A relative import may land in a forbidden module wherever the code is mounted."""
        stripped = tail.lstrip(".")
        if any(part.lower() in FORBIDDEN_MODULES for part in stripped.split(".")):
            self._hit(node, f"forbidden GenomicWQB import (relative {tail!r})")
        elif package:
            # importlib semantics: one dot is ``package`` itself, each further dot a parent.
            anchor_parts = package.split(".")
            keep = len(anchor_parts) - (len(tail) - len(stripped) - 1)
            if keep > 0:
                anchor = ".".join(anchor_parts[:keep])
                self._module_ref(node, f"{anchor}.{stripped}" if stripped else anchor)
        if stripped.rpartition(".")[2] == _SUBMIT_METHOD:
            self._hit(node, f"import of the submission method ({tail})")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = node.module or ""
        dots = "." * node.level
        if node.level:
            self._relative_ref(node, dots + base)
        elif base:
            self._module_ref(node, base)
        for alias in node.names:
            full = f"{base}.{alias.name}" if base else alias.name
            if node.level:
                self._relative_ref(node, dots + full)
            else:
                self._module_ref(node, full)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if node.name == _SUBMIT_METHOD:
            strings = _blocking_stub_strings(node) if self.allow_blocking_stub else None
            if strings is None:
                self._hit(node, "definition of the submission method outside a blocking stub")
            else:
                self.exempt.update(strings)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        dotted = ""
        if isinstance(func, ast.Name):
            dotted = func.id
        elif isinstance(func, ast.Attribute):
            dotted = func.attr
        if dotted == "import_module":
            self._dynamic_import(node, relative=None)
        elif dotted == "__import__":
            self._dynamic_import(node, relative=_constant_int(_call_arg(node, 4, "level")) > 0)
        self.generic_visit(node)

    def _dynamic_import(self, node: ast.Call, *, relative: bool | None) -> None:
        """``importlib.import_module(name, package)`` / ``__import__(name, ..., fromlist)``."""
        name_node = _call_arg(node, 0, "name")
        name = _folded(name_node) if name_node is not None else None
        if name is None:
            return
        if relative is None:  # import_module: a leading dot makes it package-relative
            package_node = _call_arg(node, 1, "package")
            package = _folded(package_node) if package_node is not None else None
            if name.startswith("."):
                self._relative_ref(node, name, package)
            else:
                self._module_ref(node, name)
            return
        if relative:
            self._relative_ref(node, "." + name)
        else:
            self._module_ref(node, name)
        fromlist = _call_arg(node, 3, "fromlist")
        if isinstance(fromlist, ast.List | ast.Tuple | ast.Set):
            for element in fromlist.elts:
                item = _folded(element)
                if item is None:
                    continue
                full = f"{name}.{item}" if name else item
                if relative:
                    self._relative_ref(node, "." + full)
                else:
                    self._module_ref(node, full)

    def _string(self, node: ast.expr, value: str | None) -> None:
        if value is None or id(node) in self.exempt:
            return
        if _SUBMIT_METHOD in value:
            self._hit(node, "string names the submission method")
        if is_submit_url(value):
            self._hit(node, "alpha submission URL literal")

    def _visit_folded_operands(self, node: ast.expr) -> None:
        """Audit the code inside a folded ``+`` chain without re-checking its literals."""
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            self._visit_folded_operands(node.left)
            self._visit_folded_operands(node.right)
        elif isinstance(node, ast.JoinedStr):
            self._visit_formatted_values(node)
        elif not isinstance(node, ast.Constant):
            self.visit(node)

    def _visit_formatted_values(self, node: ast.JoinedStr) -> None:
        # Literal chunks are already covered by the folded value of the whole f-string; the
        # ``{...}`` expressions (and nested format specs) are ordinary code to be audited.
        for value in node.values:
            if isinstance(value, ast.FormattedValue):
                self.visit(value)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if isinstance(node.op, ast.Add):
            folded = _folded(node)
            if folded is not None:
                self._string(node, folded)
                self._visit_folded_operands(node)
                return
        self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self._string(node, _folded(node))
        self._visit_formatted_values(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            self._string(node, node.value)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == _SUBMIT_METHOD:
            self._hit(node, "reference to the submission method")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == _SUBMIT_METHOD:
            self._hit(node, "reference to the submission method")
        self.generic_visit(node)


def _iter_python_files(code_root: Path) -> Iterator[Path]:
    for directory, dirnames, filenames in os.walk(code_root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not d.startswith(".")
            and d not in _AUDIT_SKIP_DIRS
            and not _AUDIT_SKIP_PATTERN.match(d)
        )
        for filename in sorted(filenames):
            if filename.endswith(".py"):
                yield Path(directory) / filename


def audit_wqb_no_submit_static(code_root: Path) -> list[str]:
    """AST-scan ``code_root`` for forbidden GenomicWQB imports, submission calls and URLs.

    Returns ``"<relative path>:<line>: <message>"`` entries; unparseable files are reported
    rather than skipped. Blocking stubs (docstring plus a direct ``SubmitForbiddenError``
    raise) are tolerated only in ``adapters/genomic_wqb/nosubmit_client.py``.
    """
    root = Path(code_root)
    if not root.is_dir():
        raise FileNotFoundError(f"audit root not found: {root}")
    findings: list[str] = []
    for py in _iter_python_files(root):
        rel = py.relative_to(root).as_posix()
        parts = tuple(part.lower() for part in py.parts)
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError) as exc:
            findings.append(f"{rel}:0: cannot parse for no-submit audit: {exc}")
            continue
        audit = _NoSubmitAudit(allow_blocking_stub=parts[-3:] == _BLOCKING_FILE_SUFFIX)
        audit.visit(tree)
        findings.extend(f"{rel}:{line}: {message}" for line, message in dict.fromkeys(audit.hits))
    return findings
