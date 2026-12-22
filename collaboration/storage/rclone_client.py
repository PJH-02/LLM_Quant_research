"""Zone-isolated rclone CLI access with verified immutable transfers."""

from __future__ import annotations

import hashlib
import json
import math
import ntpath
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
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
        raw_config_path = str(zone_cfg["config_path"])
        normalized_config_path = self._normalize_config_path(raw_config_path, zone)
        self.rclone_config = str(normalized_config_path)
        self.remote_root = str(zone_cfg["remote_root"])
        if not self.remote_root.startswith(
            {
                "ZONE_A": "zone_a_gdrive:",
                "ZONE_B": "zone_b_vault_gdrive:",
                "ZONE_C": "zone_c_gdrive:",
            }[zone]
        ):
            raise ZoneAccessDeniedError(f"Remote root is not permitted for {zone}")
        resolved_configs = []
        for candidate_zone, item in zones.items():
            if candidate_zone not in ("ZONE_A", "ZONE_B", "ZONE_C") or not isinstance(item, dict):
                continue
            try:
                candidate_path = self._normalize_config_path(
                    str(item.get("config_path", "")), candidate_zone
                )
            except ZoneAccessDeniedError as exc:
                if candidate_zone == zone:
                    raise
                raise ZoneAccessDeniedError(
                    f"storage config entry for {candidate_zone} is invalid"
                ) from exc
            resolved_configs.append(candidate_path)
        if len(resolved_configs) != len(set(resolved_configs)):
            # Defense in depth: retain uniqueness even if path rules change later.
            raise ZoneAccessDeniedError("Zone rclone config paths must be distinct")
        backoff = config.get("backoff", {})
        self.max_retries = int(backoff.get("max_retries", 4))
        self.base_delay_sec = float(backoff.get("base_delay_sec", 2.0))
        timeouts = config.get("timeouts")
        if not isinstance(timeouts, dict):
            raise TypeError("storage config requires a timeouts mapping")
        self.transfer_timeout_sec = float(timeouts["transfer_wall_sec"])
        self.metadata_timeout_sec = float(timeouts["metadata_wall_sec"])
        if (
            not math.isfinite(self.transfer_timeout_sec)
            or not math.isfinite(self.metadata_timeout_sec)
            or self.transfer_timeout_sec <= 0
            or self.metadata_timeout_sec <= 0
        ):
            raise ValueError("rclone wall-clock timeouts must be positive")
        duration_pattern = re.compile(r"^(?:\d+(?:\.\d+)?(?:ns|us|µs|ms|s|m|h))+$")
        for key in ("idle", "connect"):
            if key not in timeouts:
                raise ValueError(f"storage config timeouts missing required key: {key}")
            value = timeouts[key]
            if not isinstance(value, str) or duration_pattern.fullmatch(value) is None:
                raise ValueError(f"storage config timeout {key} must be a positive rclone duration")
            components = re.findall(r"(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h)", value)
            if not any(float(amount) > 0 for amount, _unit in components):
                raise ValueError(f"storage config timeout {key} must be a positive rclone duration")
        self.rclone_idle_timeout = timeouts["idle"]
        self.rclone_connect_timeout = timeouts["connect"]
        self._runner = cmd_runner
        self._sleep = time.sleep

    @staticmethod
    def _normalize_config_path(raw_path: str, zone: ZoneId) -> PureWindowsPath:
        path = PureWindowsPath(raw_path)
        if ".." in path.parts:
            raise ZoneAccessDeniedError("rclone config path cannot contain traversal components")
        normalized = PureWindowsPath(ntpath.normpath(raw_path.replace("/", "\\")))
        zone_dir = {"ZONE_A": "zone_a", "ZONE_B": "zone_b", "ZONE_C": "zone_c"}[zone]
        if (
            not normalized.is_absolute()
            or normalized.name.casefold() != f"rclone_{zone_dir}.conf"
            or normalized.parent.name.casefold() != zone_dir
            or normalized.parent.parent.name.casefold() != "zones"
        ):
            raise ZoneAccessDeniedError(f"rclone config is not permitted for {zone}")
        return normalized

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
        command_args = [executable, command, *args, f"--config={self.rclone_config}"]
        if command == "copyto":
            command_args.extend(
                [
                    f"--timeout={self.rclone_idle_timeout}",
                    f"--contimeout={self.rclone_connect_timeout}",
                ]
            )
        return runner(
            command_args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env={**os.environ, "PYTHONUTF8": "1"},
            timeout=(
                self.transfer_timeout_sec if command == "copyto" else self.metadata_timeout_sec
            ),
        )

    def _remote(self, rel_path: str) -> str:
        candidate = PureWindowsPath(rel_path)
        if (
            not rel_path
            or rel_path.startswith(("/", "\\"))
            or candidate.is_absolute()
            or candidate.drive
            or ".." in candidate.parts
        ):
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
