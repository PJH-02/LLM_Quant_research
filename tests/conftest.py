"""Shared pytest fixtures: resource caps and UTF-8 enforcement (AGENTS.md §5)."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any

import pytest

_LOCAL = {None, "", "localhost", "127.0.0.1", "::1", "0.0.0.0", "::"}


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


@pytest.fixture(scope="session", autouse=True)
def _no_network() -> Iterator[None]:
    """No test may reach a real server. Child processes are not covered: give them a fake server."""
    mp = pytest.MonkeyPatch()
    lookup, connect = socket.getaddrinfo, socket.socket.connect

    def refuse(host: object) -> None:
        name = host.decode() if isinstance(host, bytes) else host
        if name not in _LOCAL:
            pytest.fail(f"a test tried to reach {name}", pytrace=True)

    def guarded_lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        refuse(host)
        return lookup(host, *args, **kwargs)

    def guarded_connect(self: socket.socket, address: Any) -> None:
        if isinstance(address, tuple):
            refuse(address[0])
        connect(self, address)

    mp.setattr(socket, "getaddrinfo", guarded_lookup)
    mp.setattr(socket.socket, "connect", guarded_connect)
    try:
        yield
    finally:
        mp.undo()
