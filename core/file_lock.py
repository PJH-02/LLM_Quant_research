"""Cross-process exclusive lock on a dedicated ``.lock`` file.

Windows byte-range locks taken with ``msvcrt.locking`` are mandatory: locking the SQLite
database file itself would block concurrent readers. Callers therefore lock a separate,
one-byte sidecar file (for example ``ledger.sqlite`` -> ``ledger.lock``).

Locks belong to the open file handle, so two threads of one process that each enter
``exclusive_file_lock`` exclude each other exactly like two processes do.
"""

from __future__ import annotations

import errno
import math
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = ["exclusive_file_lock"]

_LOCK_BYTES = 1

if sys.platform == "win32":
    import msvcrt

    # LK_NBLCK reports a held region with EACCES or EDEADLOCK (errno 36 on the MS CRT).
    _CONTENDED = frozenset({errno.EACCES, errno.EDEADLK, getattr(errno, "EDEADLOCK", 36)})

    def _try_lock(fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, _LOCK_BYTES)
        except OSError as exc:
            if exc.errno in _CONTENDED:
                return False
            raise
        return True

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, _LOCK_BYTES)

else:
    import fcntl

    _CONTENDED = frozenset({errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES})

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in _CONTENDED:
                return False
            raise
        return True

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _validate(lock_path: Path, timeout_sec: float, poll_interval: float) -> Path:
    if not isinstance(lock_path, os.PathLike):
        raise TypeError(f"lock_path must be a path, got {type(lock_path).__name__}")
    for name, value in (("timeout_sec", timeout_sec), ("poll_interval", poll_interval)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{name} must be a real number, got {value!r}")
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite, got {value!r}")
    if timeout_sec < 0:
        raise ValueError(f"timeout_sec must be >= 0, got {timeout_sec!r}")
    if poll_interval <= 0:
        raise ValueError(f"poll_interval must be > 0, got {poll_interval!r}")
    return Path(lock_path)


def _open_lock_file(path: Path) -> int:
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
    fd = os.open(path, flags, 0o600)
    try:
        # msvcrt.locking needs an existing byte to lock; concurrent openers both write
        # the same byte at offset 0, so the file always ends up exactly one byte long.
        if os.fstat(fd).st_size < _LOCK_BYTES:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                os.write(fd, b"\x00")
            except PermissionError:
                # Windows: a concurrent opener wrote the byte first and already holds the
                # mandatory lock on it. Only that verified state is acceptable.
                if os.fstat(fd).st_size < _LOCK_BYTES:
                    raise
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def exclusive_file_lock(
    lock_path: Path, timeout_sec: float = 10.0, poll_interval: float = 0.05
) -> Iterator[None]:
    """Hold an exclusive lock on ``lock_path`` for the duration of the ``with`` block.

    Windows uses ``msvcrt.locking(LK_NBLCK)`` retries; POSIX uses
    ``fcntl.flock(LOCK_EX | LOCK_NB)`` retries. Raises ``TimeoutError`` when the lock is
    still held by another handle after ``timeout_sec`` seconds.
    """
    path = _validate(lock_path, timeout_sec, poll_interval)
    fd = _open_lock_file(path)
    try:
        deadline = time.monotonic() + timeout_sec
        while not _try_lock(fd):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"could not acquire exclusive lock on {path} within {timeout_sec}s"
                )
            time.sleep(min(poll_interval, remaining))
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)
