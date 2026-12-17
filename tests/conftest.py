"""Shared pytest fixtures: resource caps and UTF-8 enforcement (AGENTS.md §5)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(scope="session", autouse=True)
def _resource_env() -> Iterator[None]:
    """Apply Polars/OpenMP thread caps and PYTHONUTF8 for the whole session."""
    mp = pytest.MonkeyPatch()
    mp.setenv("POLARS_MAX_THREADS", "4")
    mp.setenv("OMP_NUM_THREADS", "2")
    mp.setenv("PYTHONUTF8", "1")
    try:
        yield
    finally:
        mp.undo()
