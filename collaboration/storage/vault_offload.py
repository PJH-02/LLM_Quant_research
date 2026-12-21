"""Verified cold partition offload from a local vault."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol


class SnapshotClient(Protocol):
    def upload_immutable_snapshot(
        self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
    ) -> dict[str, Any]: ...


def offload_old_vault_partitions(
    vault_root: Path,
    rclone_zone_b: SnapshotClient,
    *,
    min_age_days: int = 14,
    ledger: Any | None = None,
) -> list[str]:
    if isinstance(min_age_days, bool) or min_age_days < 0:
        raise ValueError("min_age_days must be a non-negative integer")
    root = Path(vault_root)
    cutoff = datetime.now(UTC) - timedelta(days=min_age_days)
    manifest = root / "offload_manifest.jsonl"
    offloaded: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path == manifest or path.name.endswith(".tmp"):
            continue
        if datetime.fromtimestamp(path.stat().st_mtime, UTC) > cutoff:
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        receipt = rclone_zone_b.upload_immutable_snapshot(
            path, path.relative_to(root).as_posix(), expected_sha256=digest
        )
        if (
            receipt.get("sha256") != digest
            or receipt.get("bytes") != path.stat().st_size
            or receipt.get("complete") is not True
        ):
            raise RuntimeError("Remote verification receipt is incomplete")
        entry = {
            "path": path.relative_to(root).as_posix(),
            "sha256": digest,
            "bytes": path.stat().st_size,
            "offloaded_at_utc": datetime.now(UTC).isoformat(),
        }
        with manifest.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True, allow_nan=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        if ledger is not None:
            append = getattr(ledger, "append", None)
            if append is None:
                raise TypeError("ledger must provide append(record)")
            append(entry)
        path.unlink()
        offloaded.append(str(path))
    return offloaded
