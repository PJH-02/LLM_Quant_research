"""Read-only bridges to the pinned crypto research source."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from threading import RLock
from types import ModuleType

from core.exceptions import PolicyViolationError

_DEFAULT_REPO = Path.home() / "Desktop" / "crypto_research"
_IMPORT_LOCK = RLock()
_legacy_src: Path | None = None


def _legacy_module(name: str, repo_root: Path | None = None) -> ModuleType:
    """Bind the process to one legacy checkout and suppress import cache writes."""
    global _legacy_src
    with _IMPORT_LOCK:
        src = (
            _legacy_src
            if repo_root is None and _legacy_src is not None
            else ((repo_root if repo_root is not None else _DEFAULT_REPO) / "src").resolve()
        )
        if _legacy_src is not None and _legacy_src != src:
            raise PolicyViolationError("A different crypto_research source is already bound")
        package_file = src / "alpha" / "__init__.py"
        if not package_file.is_file():
            raise FileNotFoundError(package_file)
        for module_name, module in tuple(sys.modules.items()):
            if module_name == "alpha" or module_name.startswith("alpha."):
                location = getattr(module, "__file__", None)
                if location is None or not Path(location).resolve().is_relative_to(src):
                    raise PolicyViolationError(
                        f"Conflicting legacy module already loaded: {module_name}"
                    )
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(src))
        try:
            module = importlib.import_module(name)
        finally:
            sys.path.remove(str(src))
            sys.dont_write_bytecode = previous
        _legacy_src = src
        return module
