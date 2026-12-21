"""Zone-isolated rclone CLI access with verified immutable transfers."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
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
        if not self.remote_root.startswith(
            {
                "ZONE_A": "zone_a_gdrive:",
                "ZONE_B": "zone_b_vault_gdrive:",
                "ZONE_C": "zone_c_gdrive:",
            }[zone]
        ):
            raise ZoneAccessDeniedError(f"Remote root is not permitted for {zone}")
        backoff = config.get("backoff", {})
        self.max_retries = int(backoff.get("max_retries", 4))
        self.base_delay_sec = float(backoff.get("base_delay_sec", 2.0))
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
            check=False,
            env={"PYTHONUTF8": "1"},
        )

    def _remote(self, rel_path: str) -> str:
        candidate = Path(rel_path)
        if candidate.is_absolute() or ".." in candidate.parts or not rel_path:
            raise ValueError("remote_rel_path must be a non-empty relative path")
        if candidate.suffix.lower() in {".sqlite", ".db"}:
            raise ValueError("Remote SQLite files are prohibited")
        return f"{self.remote_root.rstrip('/')}/{rel_path.replace(chr(92), '/')}"

    def _retry(self, command: str, *args: str) -> subprocess.CompletedProcess[str]:
        for attempt in range(self.max_retries + 1):
            result = self._run(command, *args)
            if result.returncode == 0:
                return result
            error = f"{result.stderr}\n{result.stdout}"
            if attempt >= self.max_retries or not any(code in error for code in ("429", "403")):
                raise RuntimeError(f"rclone {command} failed: {error.strip()}")
            self._sleep(self.base_delay_sec * (2**attempt))
        raise RuntimeError("unreachable retry state")

    def upload_immutable_snapshot(
        self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
    ) -> dict[str, Any]:
        if not local_file.is_file():
            raise FileNotFoundError(local_file)
        local_hash = hashlib.sha256(local_file.read_bytes()).hexdigest()
        if local_hash != expected_sha256:
            raise DriveIntegrityError("Local snapshot does not match expected SHA-256")
        remote = self._remote(remote_rel_path)
        self._retry("copyto", str(local_file), remote)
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

    def selective_download(
        self, remote_rel_path: str, local_dest: Path, *, expected_sha256: str
    ) -> Path:
        remote = self._remote(remote_rel_path)
        local_dest.parent.mkdir(parents=True, exist_ok=True)
        self._retry("copyto", remote, str(local_dest))
        actual = hashlib.sha256(local_dest.read_bytes()).hexdigest()
        if actual != expected_sha256.lower():
            local_dest.unlink(missing_ok=True)
            raise DriveIntegrityError("Downloaded snapshot SHA-256 mismatch")
        return local_dest
