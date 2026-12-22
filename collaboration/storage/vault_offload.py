"""Verified cold partition offload from a local vault."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from core.contracts import SiloId, ZoneId
from core.schemas import LedgerEvent
from registry.ledger import AppendOnlyLedger


class SnapshotClient(Protocol):
    @property
    def zone(self) -> str | ZoneId: ...

    def upload_immutable_snapshot(
        self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
    ) -> dict[str, Any]: ...


def offload_old_vault_partitions(
    vault_root: Path,
    rclone_zone_b: SnapshotClient,
    *,
    min_age_days: int = 14,
    ledger: AppendOnlyLedger | None = None,
    timestamp: str | None = None,
    actor: str | None = None,
    node_id: str | None = None,
    campaign_id: str | None = None,
    silo: SiloId | None = None,
    policy_version: str | None = None,
    visibility: str | None = None,
) -> list[str]:
    """Offload cold partitions, aborting the whole run when any reparse point is present."""
    if isinstance(min_age_days, bool) or min_age_days < 0:
        raise ValueError("min_age_days must be a non-negative integer")
    client_zone = getattr(rclone_zone_b, "zone", None)
    if client_zone != ZoneId.ZONE_B:
        raise ValueError("vault offload requires a Zone B client")
    requested_root = Path(vault_root).absolute()
    if requested_root.is_symlink() or requested_root.is_junction() or not requested_root.is_dir():
        raise ValueError("vault_root must be a regular, non-reparse directory")
    root = requested_root.resolve(strict=True)
    if ledger is not None:
        if ledger.zone != ZoneId.ZONE_B:
            raise ValueError("vault offload ledger and client must both use Zone B")
        if any(
            value is None
            for value in (timestamp, actor, node_id, campaign_id, silo, policy_version, visibility)
        ):
            raise ValueError(
                "ledger offload requires timestamp, actor, node_id, campaign_id, silo, policy_version and visibility"
            )
    cutoff = datetime.now(UTC) - timedelta(days=min_age_days)
    manifest = root / "offload_manifest.jsonl"
    offloaded: list[str] = []
    candidates: list[Path] = []
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        safe_dirs: list[str] = []
        for dirname in dirs:
            entry = current_path / dirname
            if entry.is_symlink() or entry.is_junction() or stat.S_ISLNK(entry.lstat().st_mode):
                raise ValueError(f"vault contains a reparse directory: {entry}")
            safe_dirs.append(dirname)
        dirs[:] = safe_dirs
        for filename in files:
            path = current_path / filename
            if path.suffix.lower() != ".parquet":
                continue
            if path.is_symlink() or path.is_junction() or not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError(f"vault contains a reparse file: {path}")
            file_stat = path.lstat()
            if file_stat.st_nlink > 1:
                raise ValueError(f"vault contains a hard-linked file: {path}")
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root):
                raise ValueError(f"vault candidate resolves outside vault root: {path}")
            if datetime.fromtimestamp(path.stat().st_mtime, UTC) <= cutoff:
                candidates.append(path)
    for path in sorted(candidates):
        digest = _hash(path)
        provisional_event: LedgerEvent | None = None
        identity = ""
        if ledger is not None:
            assert timestamp is not None
            assert actor is not None
            assert node_id is not None
            assert campaign_id is not None
            assert silo is not None
            assert policy_version is not None
            assert visibility is not None
            relative_path = path.relative_to(root).as_posix()
            identity = f"VAULT_PARTITION_OFFLOADED|{campaign_id}|{silo}|{digest}|{relative_path}"
            event_id = f"vault-offload-{hashlib.sha256(identity.encode('utf-8')).hexdigest()}"
            provisional_event = LedgerEvent(
                event_id=event_id,
                event_type="VAULT_PARTITION_OFFLOADED",
                timestamp=timestamp,
                actor=actor,
                node_id=node_id,
                campaign_id=campaign_id,
                silo=silo,
                spec_hash=digest,
                policy_version=policy_version,
                visibility=visibility,
                idempotency_key=identity,
                payload={
                    "path": relative_path,
                    "bytes": path.stat().st_size,
                    "sha256": digest,
                },
            )
        receipt = rclone_zone_b.upload_immutable_snapshot(
            path, path.relative_to(root).as_posix(), expected_sha256=digest
        )
        if (
            receipt.get("sha256") != digest
            or receipt.get("bytes") != path.stat().st_size
            or receipt.get("complete") is not True
        ):
            raise RuntimeError("Remote verification receipt is incomplete")
        manifest_record = {
            "path": path.relative_to(root).as_posix(),
            "sha256": digest,
            "bytes": path.stat().st_size,
            "offloaded_at_utc": datetime.now(UTC).isoformat(),
            "remote_path": receipt.get("remote_path"),
            "remote_verification": dict(receipt),
        }
        if ledger is not None:
            assert provisional_event is not None
            event = LedgerEvent.model_validate(
                {
                    **provisional_event.model_dump(mode="python"),
                    "payload": {
                        "path": relative_path,
                        "bytes": path.stat().st_size,
                        "sha256": digest,
                        "remote_path": receipt.get("remote_path"),
                        "remote_verification": dict(receipt),
                    },
                }
            )
            ledger.append_event(event)
        already_recorded = False
        if manifest.exists():
            with manifest.open("r", encoding="utf-8") as existing:
                for line in existing:
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if (
                        isinstance(record, dict)
                        and record.get("path") == manifest_record["path"]
                        and record.get("sha256") == digest
                    ):
                        already_recorded = True
                        break
        if not already_recorded:
            needs_separator = manifest.exists() and manifest.stat().st_size > 0
            if needs_separator:
                with manifest.open("rb") as existing:
                    existing.seek(-1, os.SEEK_END)
                    needs_separator = existing.read(1) != b"\n"
            with manifest.open("a", encoding="utf-8") as fh:
                if needs_separator:
                    fh.write("\n")
                fh.write(json.dumps(manifest_record, sort_keys=True, allow_nan=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        path.unlink()
        offloaded.append(str(path))
    return offloaded


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()
