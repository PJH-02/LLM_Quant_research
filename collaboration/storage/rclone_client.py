"""Zone-isolated rclone CLI access with verified immutable transfers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import yaml

ZoneId = Literal["ZONE_A", "ZONE_B", "ZONE_C"]


class DriveIntegrityError(RuntimeError):
    """Remote content did not match the expected snapshot."""


class ZoneAccessDeniedError(PermissionError):
    """A caller attempted to route a zone through another zone's remote."""


class RcloneDriveClient:
    def __init__(
        self,
        zone: ZoneId,
        storage_cfg_path: Path,
        *,
        cmd_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        if zone not in ("ZONE_A", "ZONE_B", "ZONE_C"):
            raise ValueError(f"Unsupported zone: {zone}")
        self.zone = zone
        self.config_path = Path(storage_cfg_path)
        with self.config_path.open("r", encoding="utf-8") as fh:
            config = yaml.safe_load(fh)
        if not isinstance(config, dict) or config.get("mode") != "rclone_cli_copy":
            raise ValueError("storage config must use rclone_cli_copy mode")
        zones = config.get("zone_remotes")
        if not isinstance(zones, dict) or zone not in zones:
            raise ValueError(f"Missing storage configuration for {zone}")
        zone_cfg = zones[zone]
        self.rclone_config = str(zone_cfg["config_path"])
        self.remote_root = str(zone_cfg["remote_root"])
        expected_dir = {"ZONE_A": "zone_a", "ZONE_B": "zone_b", "ZONE_C": "zone_c"}[zone]
        normalized = self.rclone_config.replace("\\", "/").lower()
        if f"/zones/{expected_dir}/rclone_{expected_dir}.conf" not in normalized:
            raise ZoneAccessDeniedError(f"rclone config is not permitted for {zone}")
        if not self.remote_root.startswith(
            {
                "ZONE_A": "zone_a_gdrive:",
                "ZONE_B": "zone_b_vault_gdrive:",
                "ZONE_C": "zone_c_gdrive:",
            }[zone]
        ):
            raise ZoneAccessDeniedError(f"Remote root is not permitted for {zone}")
        resolved_configs = [
            Path(str(item.get("config_path", ""))).resolve()
            for item in zones.values()
            if isinstance(item, dict)
        ]
        if len(resolved_configs) != len(set(resolved_configs)):
            raise ZoneAccessDeniedError("Zone rclone config paths must be distinct")
        backoff = config.get("backoff", {})
        self.max_retries = int(backoff.get("max_retries", 4))
        self.base_delay_sec = float(backoff.get("base_delay_sec", 2.0))
        self.timeout_sec = float(config.get("timeout_sec", 60.0))
        self._runner = cmd_runner
        self._sleep = time.sleep

    def _run(self, command: str, *args: str) -> subprocess.CompletedProcess[str]:
        if command == "mount":
            raise ValueError("rclone mount is prohibited")
        runner = self._runner
        if runner is None:
            binary = shutil.which("rclone")
            if binary is None:
                raise FileNotFoundError(
                    'rclone was not found; install it with "winget install Rclone.Rclone"'
                )
            runner = subprocess.run
            executable = binary
        else:
            executable = "rclone"
        return runner(
            [executable, command, *args, f"--config={self.rclone_config}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env={**os.environ, "PYTHONUTF8": "1"},
            timeout=self.timeout_sec,
        )

    def _remote(self, rel_path: str) -> str:
        candidate = Path(rel_path)
        if candidate.is_absolute() or ".." in candidate.parts or not rel_path:
            raise ValueError("remote_rel_path must be a non-empty relative path")
        parts = [part.lower() for part in candidate.parts]
        if any(
            part.endswith(
                (
                    ".sqlite",
                    ".sqlite3",
                    ".db",
                    ".sqlite-wal",
                    ".sqlite-shm",
                    ".sqlite-journal",
                    ".db-wal",
                    ".db-shm",
                    ".db-journal",
                )
            )
            for part in parts
        ):
            raise ValueError("Remote SQLite files are prohibited")
        return f"{self.remote_root.rstrip('/')}/{rel_path.replace(chr(92), '/')}"

    def _retry(self, command: str, *args: str) -> subprocess.CompletedProcess[str]:
        for attempt in range(self.max_retries + 1):
            result = self._run(command, *args)
            if result.returncode == 0:
                return result
            error = f"{result.stderr}\n{result.stdout}"
            retryable = (
                re.search(
                    r"(?:Error\s+429\b|429\s+Too Many Requests|rateLimitExceeded|userRateLimitExceeded|Error\s+403:[^\n]*rate)",
                    error,
                    re.IGNORECASE,
                )
                is not None
            )
            if attempt >= self.max_retries or not retryable:
                raise RuntimeError(f"rclone {command} failed: {error.strip()}")
            self._sleep(self.base_delay_sec * (2**attempt))
        raise RuntimeError("unreachable retry state")

    def upload_immutable_snapshot(
        self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
    ) -> dict[str, Any]:
        remote = self._remote(remote_rel_path)
        if self._is_sqlite_path(local_file.name):
            raise ValueError("SQLite files are prohibited")
        if not local_file.is_file():
            raise FileNotFoundError(local_file)
        local_hash = self._hash(local_file)
        if local_hash != expected_sha256:
            raise DriveIntegrityError("Local snapshot does not match expected SHA-256")
        self._retry("copyto", str(local_file.resolve()), remote, "--immutable")
        checksum = self._retry("sha256sum", remote)
        parsed = checksum.stdout.strip().split()
        remote_hash = parsed[0] if parsed else ""
        size_result = self._retry("size", remote, "--json")
        try:
            remote_bytes = int(json.loads(size_result.stdout)["bytes"])
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise DriveIntegrityError("Could not verify remote byte size") from exc
        if (
            remote_hash.lower() != expected_sha256.lower()
            or remote_bytes != local_file.stat().st_size
        ):
            raise DriveIntegrityError("Remote snapshot SHA-256 or byte size mismatch")
        return {
            "remote_path": remote,
            "sha256": remote_hash.lower(),
            "bytes": remote_bytes,
            "complete": True,
        }

    @staticmethod
    def _is_sqlite_path(value: str) -> bool:
        parts = value.lower().replace("\\", "/").split("/")
        return any(
            part.endswith(
                (
                    ".sqlite",
                    ".sqlite3",
                    ".db",
                    ".sqlite-wal",
                    ".sqlite-shm",
                    ".sqlite-journal",
                    ".db-wal",
                    ".db-shm",
                    ".db-journal",
                )
            )
            for part in parts
        )

    def selective_download(
        self, remote_rel_path: str, local_dest: Path, *, expected_sha256: str
    ) -> Path:
        remote = self._remote(remote_rel_path)
        local_dest.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f"{local_dest.name}.tmp.", dir=local_dest.parent)
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            self._retry("copyto", remote, str(temp_path.resolve()))
            actual = self._hash(temp_path)
            if actual != expected_sha256.lower():
                raise DriveIntegrityError("Downloaded snapshot SHA-256 mismatch")
            os.replace(temp_path, local_dest)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
        return local_dest

    @staticmethod
    def _hash(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()
