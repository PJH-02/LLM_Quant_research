"""Temporary directories that a child process or container may hold briefly after it ended."""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_LOG = logging.getLogger(__name__)
_CLEANUP_RETRY_SEC = 30.0


def _is_gone(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False  # Inaccessible is not absent.
    return False


def _remove(path: Path) -> None:
    deadline = time.monotonic() + _CLEANUP_RETRY_SEC
    while True:
        try:
            shutil.rmtree(path)
            return
        except OSError as exc:
            if _is_gone(path):
                return
            if time.monotonic() >= deadline:
                # The work itself is done: a leftover directory must not discard its result.
                _LOG.warning("left %s behind: %s", path, exc)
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
