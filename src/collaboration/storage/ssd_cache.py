"""Content-addressed, bounded local SSD cache."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import time
from pathlib import Path


class LocalSSDCache:
    def __init__(self, cache_root: Path, *, max_bytes: int) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
            raise ValueError("max_bytes must be a non-negative integer")
        self.cache_root = Path(cache_root)
        self.max_bytes = max_bytes
        self.cache_root.mkdir(parents=True, exist_ok=True)

    def _path(self, digest: str) -> Path:
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest.lower()):
            raise ValueError("content_sha256 must be a hexadecimal SHA-256 digest")
        return self.cache_root / digest.lower()

    @staticmethod
    def _hash(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            while chunk := fh.read(1024 * 1024):
                h.update(chunk)
        return h.hexdigest()

    def _touch(self, target: Path) -> None:
        entries = [
            path
            for path in self.cache_root.iterdir()
            if path.is_file() and re.fullmatch(r"[0-9a-f]{64}", path.name)
        ]
        latest = max((path.stat().st_atime_ns for path in entries), default=0)
        stamp = max(time.time_ns(), latest + 1_000_000)
        os.utime(target, ns=(stamp, stamp))

    def get_verified(self, content_sha256: str) -> Path | None:
        target = self._path(content_sha256)
        if not target.exists():
            return None
        if not target.is_file() or self._hash(target) != content_sha256.lower():
            target.unlink(missing_ok=True)
            return None
        self._touch(target)
        return target

    def put(self, source_file: Path, *, expected_sha256: str) -> Path:
        if not source_file.is_file():
            raise FileNotFoundError(source_file)
        if self._hash(source_file) != expected_sha256.lower():
            raise ValueError("Source does not match expected SHA-256")
        target = self._path(expected_sha256)
        size = source_file.stat().st_size
        if size > self.max_bytes:
            raise ValueError("Cache entry exceeds configured capacity")
        if target.exists():
            if self._hash(target) == expected_sha256.lower():
                self._touch(target)
                return target
            target.unlink()
        fd, temporary_name = tempfile.mkstemp(
            prefix=f"{target.name}.tmp.{os.getpid()}.", dir=self.cache_root
        )
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            shutil.copyfile(source_file, temporary)
            if self._hash(temporary) != expected_sha256.lower():
                raise ValueError("Copied cache entry failed SHA-256 verification")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        entries = [
            p
            for p in self.cache_root.iterdir()
            if p.is_file() and re.fullmatch(r"[0-9a-f]{64}", p.name)
        ]
        self._touch(target)
        total = sum(p.stat().st_size for p in entries)
        for old in sorted((p for p in entries if p != target), key=lambda p: p.stat().st_atime_ns):
            if total <= self.max_bytes:
                break
            amount = old.stat().st_size
            old.unlink()
            total -= amount
        return target
