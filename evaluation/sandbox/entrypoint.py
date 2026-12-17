"""Tier A container entrypoint: run one untrusted strategy and write its signals (T1B_05).

Runs inside the sandbox image only. Inputs are read-only mounts:

* ``/input/data/bars.parquet`` (``/input/bars.parquet`` accepted as a fallback)
* ``/input/strategy.py`` defining ``compute_forecast(bars)`` or ``propose_orders(bars)``
* ``/input/spec.json``: optional ``entry_fn`` (one of the two names) and ``params`` (object,
  passed as a second positional argument when non-empty)

Outputs, written only under ``/output``: ``signals.parquet`` (atomically renamed into place)
followed by ``run_meta.json``. The returned frame must carry a non-null ``ts`` column of
Datetime or integer epoch-ms dtype (booleans rejected). Any failure raises, so the process exits non-zero and the
host runner discards whatever was written. Network, read-only filesystem and capability
restrictions are enforced by the container runtime, not by this script.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import platform
import random
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import polars as pl

INPUT_DIR = Path("/input")
BARS_CANDIDATES = (INPUT_DIR / "data" / "bars.parquet", INPUT_DIR / "bars.parquet")
STRATEGY_PATH = INPUT_DIR / "strategy.py"
SPEC_PATH = INPUT_DIR / "spec.json"
OUTPUT_DIR = Path("/output")
SIGNALS_PATH = OUTPUT_DIR / "signals.parquet"
META_PATH = OUTPUT_DIR / "run_meta.json"
ENTRY_FUNCTIONS = ("compute_forecast", "propose_orders")
ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "POLARS_MAX_THREADS",
        "OMP_NUM_THREADS",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONUTF8",
    }
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _scrub_environment() -> list[str]:
    """Drop everything but the runtime allowlist before strategy code is imported."""
    removed = sorted(k for k in os.environ if k not in ENV_ALLOWLIST)
    for key in removed:
        del os.environ[key]
    return removed


def _load_spec() -> dict[str, Any]:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise TypeError("spec.json must contain a JSON object")
    params = spec.get("params", {})
    if not isinstance(params, dict):
        raise TypeError("spec.json 'params' must be an object")
    entry = spec.get("entry_fn")
    if entry is not None and entry not in ENTRY_FUNCTIONS:
        raise ValueError(f"spec.json 'entry_fn' must be one of {ENTRY_FUNCTIONS}, got {entry!r}")
    return spec


def _bars_path() -> Path:
    for candidate in BARS_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"no bars parquet at {[str(c) for c in BARS_CANDIDATES]}")


def _load_entry(entry_name: str | None) -> tuple[str, Callable[..., object]]:
    module_spec = importlib.util.spec_from_file_location("sandbox_strategy", STRATEGY_PATH)
    if module_spec is None or module_spec.loader is None:
        raise ImportError(f"cannot load strategy from {STRATEGY_PATH}")
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    names = (entry_name,) if entry_name is not None else ENTRY_FUNCTIONS
    for name in names:
        fn = getattr(module, name, None)
        if callable(fn):
            return name, fn
    raise AttributeError(f"strategy defines no callable {' or '.join(names)}")


def _validated_signals(entry_name: str, signals: object) -> pl.DataFrame:
    """Reject outputs whose timestamps would silently vanish from downstream ts filters."""
    if not isinstance(signals, pl.DataFrame):
        raise TypeError(f"{entry_name} must return a polars DataFrame, got {type(signals)}")
    if "ts" not in signals.columns:
        raise ValueError(f"{entry_name} output must include a 'ts' column")
    dtype = signals.schema["ts"]
    if not (isinstance(dtype, pl.Datetime) or dtype.is_integer()):
        raise TypeError(f"{entry_name} output 'ts' must be Datetime or integer ms, got {dtype}")
    nulls = signals["ts"].null_count()
    if nulls:
        raise ValueError(f"{entry_name} output 'ts' contains {nulls} null timestamps")
    return signals


def main() -> int:
    started = time.monotonic()
    sys.dont_write_bytecode = True
    removed_env = _scrub_environment()
    spec = _load_spec()
    bars_path = _bars_path()
    bars = pl.read_parquet(bars_path)

    random.seed(0)
    entry_name, fn = _load_entry(spec.get("entry_fn"))
    params: dict[str, Any] = spec.get("params", {})
    signals = _validated_signals(entry_name, fn(bars, params) if params else fn(bars))

    partial = OUTPUT_DIR / ".signals.parquet.partial"
    signals.write_parquet(partial)
    os.replace(partial, SIGNALS_PATH)

    meta = {
        "status": "OK",
        "entry_fn": entry_name,
        "n_rows": signals.height,
        "columns": signals.columns,
        "bars_path": str(bars_path),
        "bars_rows": bars.height,
        "bars_sha256": _sha256(bars_path),
        "strategy_sha256": _sha256(STRATEGY_PATH),
        "spec_sha256": _sha256(SPEC_PATH),
        "signals_sha256": _sha256(SIGNALS_PATH),
        "scrubbed_env_count": len(removed_env),
        "python": platform.python_version(),
        "polars": pl.__version__,
        "uid": os.getuid() if hasattr(os, "getuid") else None,
        "wall_time_sec": round(time.monotonic() - started, 6),
    }
    META_PATH.write_text(json.dumps(meta, sort_keys=True, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
