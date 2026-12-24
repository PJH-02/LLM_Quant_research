"""Temporary directories that a child process or container may hold briefly after it ended."""

from __future__ import annotations

import shutil
import tempfile
import time
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_CLEANUP_RETRY_SEC = 30.0


def _remove(path: Path) -> None:
    deadline = time.monotonic() + _CLEANUP_RETRY_SEC
    while True:
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            if not path.exists():
                return
        except OSError as exc:
            if time.monotonic() >= deadline:
                # The work itself is done: a leftover directory must not discard its result.
                warnings.warn(f"left {path} behind: {exc}", RuntimeWarning, stacklevel=2)
                return
        time.sleep(0.2)


@contextmanager
def process_work_dir(prefix: str, *, parent: Path | None = None) -> Iterator[Path]:
    """Yield a new directory for a subprocess or container and remove it afterwards.

    On Windows a directory cannot be removed while any process uses it as its working
    directory. The model CLIs leave helper processes that outlive the CLI for a moment.
    """
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    try:
        yield path
    finally:
        _remove(path)
