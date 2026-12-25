"""How much of a backtest this machine holds at once: the memory mode chosen before a run.

``parallel`` keeps the whole window in memory. ``split`` processes it in time pieces, all
symbols of a Card together in each piece. The symbol limits come from one policy table keyed
by RAM size (``policies/budget_defaults.yaml`` ``compute.memory_modes``).
"""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, get_args

import yaml

from core.paths import REPO_ROOT

__all__ = ["MemoryMode", "MemoryPlan", "detect_memory_gb", "plan_memory"]

MemoryMode = Literal["split", "parallel"]
_POLICY = REPO_ROOT / "policies" / "budget_defaults.yaml"
_GIB = 1024**3
# Outside Windows only the RAM the kernel can use is known, up to 5 % below the installed size.
_USABLE_SHARE = 0.95


@dataclass(frozen=True)
class MemoryPlan:
    """The chosen mode with the limits that apply to it on this machine."""

    mode: MemoryMode
    ram_gb: float  # installed
    tier_ram_gb: int
    max_symbols: int
    limit_basis: str  # "measured" or "estimate"
    piece_days: int  # longest piece of a split run
    overlap_days: int  # days before each boundary that two neighbouring runs both compute
    group_symbols: int  # symbols whose whole window a split run holds at a time to check itself

    def record(self) -> dict[str, Any]:
        return asdict(self)


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_ulong),
        ("load", ctypes.c_ulong),
        *((name, ctypes.c_ulonglong) for name in ("total", "available", "a", "b", "c", "d", "e")),
    ]


def detect_memory_gb() -> tuple[float, float]:
    """Installed and currently free physical memory in GB (GiB)."""
    if sys.platform == "win32":
        installed_kb = ctypes.c_ulonglong()
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if not kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(installed_kb)):
            raise ctypes.WinError(ctypes.get_last_error())
        status = _MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ctypes.WinError(ctypes.get_last_error())
        return installed_kb.value * 1024 / _GIB, status.available / _GIB
    page = os.sysconf("SC_PAGE_SIZE")
    return (
        os.sysconf("SC_PHYS_PAGES") * page / _GIB / _USABLE_SHARE,
        os.sysconf("SC_AVPHYS_PAGES") * page / _GIB,
    )


def _positive(value: object, label: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"memory_modes {label} must be a positive integer")
    return value


def plan_memory(mode: MemoryMode, ram_gb: float, *, policy_path: Path = _POLICY) -> MemoryPlan:
    """The limits of ``mode`` for the largest RAM size in the table that is installed."""
    if mode not in get_args(MemoryMode):
        raise ValueError(f"unknown memory mode {mode!r}")
    policy = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    table = policy["compute"]["memory_modes"]
    sizes = [_positive(size, "RAM size") for size in table["by_ram_gb"]]
    fitting = [size for size in sizes if size <= ram_gb]
    if not fitting:
        raise ValueError(f"{ram_gb:.1f} GB RAM is below the smallest size in memory_modes")
    tier = max(fitting)
    limit = table["by_ram_gb"][tier][mode]
    basis = limit["basis"]
    if basis not in ("measured", "estimate"):
        raise ValueError("memory_modes basis must be measured or estimate")
    return MemoryPlan(
        mode=mode,
        ram_gb=round(ram_gb, 1),
        tier_ram_gb=tier,
        max_symbols=_positive(limit["symbols"], "symbols"),
        limit_basis=basis,
        piece_days=_positive(table["split_piece_days"], "split_piece_days"),
        overlap_days=_positive(table["split_overlap_days"], "split_overlap_days"),
        group_symbols=_positive(table["by_ram_gb"][tier]["parallel"]["symbols"], "symbols"),
    )
