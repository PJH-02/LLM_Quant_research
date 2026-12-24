"""Atomic Zone B vault storage, NUL-byte guard, capacity monitoring, and manifest logging."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from core.clock import utc_now_iso

_SCAN_CHUNK_BYTES = 65536
_PUBLISH_RETRY_SEC = 10.0
_GIB_BYTES = float(1024**3)
_MANIFEST_FILENAME = "prospective_manifest.jsonl"


@dataclass(frozen=True)
class VaultWriteReceipt:
    """Receipt returned after an atomic, verified Parquet write to the vault."""

    target_path: Path
    sha256: str
    row_count: int
    bytes_written: int
    captured_at_utc: str


@dataclass(frozen=True)
class DiskCapacityStatus:
    """Disk capacity snapshot and alert state for the prospective vault."""

    total_gb: float
    free_gb: float
    used_pct: float
    alert_triggered: bool
    message: str


class VaultCorruptionError(RuntimeError):
    """Raised when a vault file fails NUL-byte or Parquet integrity verification."""


def _validate_threshold(threshold_bytes: int) -> None:
    if isinstance(threshold_bytes, bool) or not isinstance(threshold_bytes, int):
        raise TypeError(f"threshold_bytes must be a positive integer, got {threshold_bytes!r}")
    if threshold_bytes < 1:
        raise ValueError(f"threshold_bytes must be >= 1, got {threshold_bytes}")


def _validate_capacity_bound(value: float, name: str, *, max_value: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite number, got {value!r}")
    val = float(value)
    if math.isnan(val) or math.isinf(val) or val < 0.0:
        raise ValueError(f"{name} must be finite and >= 0, got {value!r}")
    if max_value is not None and val > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {value!r}")
    return val


def scan_for_nul_corruption(file_path: Path, threshold_bytes: int = 512) -> None:
    """Verify file has no contiguous 0x00 run >= threshold_bytes and is valid Parquet."""
    _validate_threshold(threshold_bytes)
    if not file_path.exists() or not file_path.is_file():
        raise VaultCorruptionError(f"Vault file missing or not a regular file: {file_path}")
    if file_path.stat().st_size == 0:
        raise VaultCorruptionError(f"Vault file is empty (0 bytes): {file_path}")

    needle = b"\x00" * threshold_bytes
    trailing_nuls = 0
    with file_path.open("rb") as fh:
        while chunk := fh.read(_SCAN_CHUNK_BYTES):
            leading_nuls = len(chunk) - len(chunk.lstrip(b"\x00"))
            if leading_nuls == len(chunk):
                trailing_nuls += len(chunk)
                if trailing_nuls >= threshold_bytes:
                    raise VaultCorruptionError(
                        f"Detected >= {threshold_bytes} contiguous NUL bytes in {file_path}"
                    )
                continue

            if trailing_nuls + leading_nuls >= threshold_bytes or needle in chunk:
                raise VaultCorruptionError(
                    f"Detected >= {threshold_bytes} contiguous NUL bytes in {file_path}"
                )

            trailing_nuls = len(chunk) - len(chunk.rstrip(b"\x00"))
            if trailing_nuls >= threshold_bytes:
                raise VaultCorruptionError(
                    f"Detected >= {threshold_bytes} contiguous NUL bytes in {file_path}"
                )

    try:
        pq.read_metadata(file_path)
        pq.read_table(file_path)
    except Exception as exc:
        raise VaultCorruptionError(
            f"Parquet integrity verification failed for {file_path}: {exc}"
        ) from exc


def _compute_sha256(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while chunk := fh.read(_SCAN_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _publish(tmp_path: Path, target_path: Path) -> None:
    """Rename into place, waiting while a virus scanner or indexer holds the new file open."""
    deadline = time.monotonic() + _PUBLISH_RETRY_SEC
    while True:
        try:
            os.replace(tmp_path, target_path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def atomic_write_parquet_to_vault(
    df: pl.DataFrame, target_path: Path, *, nul_threshold: int = 512
) -> VaultWriteReceipt:
    """Write a Polars DataFrame as ZSTD Parquet atomically with NUL & PyArrow verification."""
    _validate_threshold(nul_threshold)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f"{target_path.name}.tmp.{os.getpid()}")

    try:
        with tmp_path.open("wb") as fh:
            df.write_parquet(fh, compression="zstd")
            fh.flush()
            os.fsync(fh.fileno())

        scan_for_nul_corruption(tmp_path, threshold_bytes=nul_threshold)
        table = pq.read_table(tmp_path)
        if table.num_rows != df.height:
            raise VaultCorruptionError(
                f"Parquet row count mismatch for {tmp_path}: expected {df.height}, "
                f"got {table.num_rows}"
            )

        sha256_hex = _compute_sha256(tmp_path)
        bytes_written = tmp_path.stat().st_size
        captured_at = utc_now_iso()
        _publish(tmp_path, target_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    return VaultWriteReceipt(
        target_path=target_path,
        sha256=sha256_hex,
        row_count=df.height,
        bytes_written=bytes_written,
        captured_at_utc=captured_at,
    )


def _resolve_existing_probe_path(vault_root: Path) -> Path:
    probe = vault_root
    while not probe.exists():
        parent = probe.parent
        if parent == probe:
            raise OSError(f"No existing ancestor directory found for vault_root: {vault_root}")
        probe = parent
    return probe


def check_vault_capacity(
    vault_root: Path, *, min_free_gb: float = 20.0, max_used_pct: float = 85.0
) -> DiskCapacityStatus:
    """Check free space and used percentage of the vault volume."""
    min_free = _validate_capacity_bound(min_free_gb, "min_free_gb")
    max_used = _validate_capacity_bound(max_used_pct, "max_used_pct", max_value=100.0)

    probe_path = _resolve_existing_probe_path(vault_root)
    usage = shutil.disk_usage(probe_path)

    total_gb = usage.total / _GIB_BYTES
    free_gb = usage.free / _GIB_BYTES
    used_pct = 100.0 if usage.total <= 0 else (usage.used / usage.total) * 100.0

    alert_triggered = free_gb < min_free or used_pct > max_used
    status_label = "ALERT" if alert_triggered else "OK"
    message = (
        f"Vault capacity {status_label}: free={free_gb:.2f} GiB (min={min_free:.2f} GiB), "
        f"used={used_pct:.2f}% (max={max_used:.2f}%)"
    )
    return DiskCapacityStatus(
        total_gb=total_gb,
        free_gb=free_gb,
        used_pct=used_pct,
        alert_triggered=alert_triggered,
        message=message,
    )


def append_manifest_entry(
    vault_root: Path, entry: dict[str, Any], *, manifest_file: str = _MANIFEST_FILENAME
) -> None:
    """Append a single JSONL record to the prospective vault manifest with fsync."""
    vault_root.mkdir(parents=True, exist_ok=True)
    manifest_path = vault_root / manifest_file
    line = json.dumps(entry, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    with manifest_path.open("a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())


def append_prospective_manifest(
    vault_root: Path,
    receipt: VaultWriteReceipt,
    metadata: dict[str, Any],
    *,
    manifest_file: str = _MANIFEST_FILENAME,
) -> None:
    """Append a verified partition write receipt and metadata to the prospective manifest."""
    entry: dict[str, Any] = {
        **metadata,
        "target_path": str(receipt.target_path),
        "sha256": receipt.sha256,
        "row_count": receipt.row_count,
        "bytes_written": receipt.bytes_written,
        "captured_at_utc": receipt.captured_at_utc,
    }
    append_manifest_entry(vault_root, entry, manifest_file=manifest_file)
