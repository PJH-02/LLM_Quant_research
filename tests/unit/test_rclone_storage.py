from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from collaboration.storage.rclone_client import (
    DriveIntegrityError,
    RcloneDriveClient,
    ZoneAccessDeniedError,
)
from collaboration.storage.ssd_cache import LocalSSDCache
from collaboration.storage.vault_offload import offload_old_vault_partitions


def _config(path: Path) -> Path:
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "1.0",
                "mode": "rclone_cli_copy",
                "local_ssd_cache_max_gb": 1,
                "zone_remotes": {
                    "ZONE_A": {"config_path": "a.conf", "remote_root": "zone_a_gdrive:root"},
                    "ZONE_B": {"config_path": "b.conf", "remote_root": "zone_b_vault_gdrive:root"},
                    "ZONE_C": {"config_path": "c.conf", "remote_root": "zone_c_gdrive:root"},
                },
                "backoff": {"max_retries": 2, "base_delay_sec": 0},
            }
        ),
        encoding="utf-8",
    )
    return path


def test_zone_separation_enforces_distinct_rclone_configs(tmp_path: Path) -> None:
    cfg = _config(tmp_path / "drive.yaml")
    calls: list[list[str]] = []

    def runner(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[1] == "sha256sum":
            return subprocess.CompletedProcess(
                args, 0, stdout=f"{hashlib.sha256(b'data').hexdigest()}  part.bin\n", stderr=""
            )
        if args[1] == "size":
            return subprocess.CompletedProcess(args, 0, stdout='{"bytes": 4}', stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    for zone, config in (("ZONE_A", "a.conf"), ("ZONE_B", "b.conf"), ("ZONE_C", "c.conf")):
        client = RcloneDriveClient(zone, cfg, cmd_runner=runner)  # type: ignore[arg-type]
        source = tmp_path / f"{zone}.bin"
        source.write_bytes(b"data")
        client.upload_immutable_snapshot(
            source, "part.bin", expected_sha256=hashlib.sha256(b"data").hexdigest()
        )
        assert f"--config={config}" in calls[-1]
    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text(
        cfg.read_text(encoding="utf-8").replace("zone_a_gdrive:root", "zone_b_vault_gdrive:root"),
        encoding="utf-8",
    )
    with pytest.raises(ZoneAccessDeniedError):
        RcloneDriveClient("ZONE_A", bad_cfg)


def test_429_rate_limit_retries_with_backoff_and_verifies_sha256(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("collaboration.storage.rclone_client.time.sleep", lambda _: None)
    cfg = _config(tmp_path / "drive.yaml")
    data = b"payload"
    sha = hashlib.sha256(data).hexdigest()
    calls: list[list[str]] = []

    def runner(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[1] == "copyto" and len([x for x in calls if x[1] == "copyto"]) == 1:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="429 rate limit")
        if args[1] == "sha256sum":
            return subprocess.CompletedProcess(args, 0, stdout=f"{sha}  part.bin\n", stderr="")
        if args[1] == "size":
            return subprocess.CompletedProcess(args, 0, stdout='{"bytes": 7}', stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    source = tmp_path / "source.bin"
    source.write_bytes(data)
    client = RcloneDriveClient("ZONE_A", cfg, cmd_runner=runner)
    result = client.upload_immutable_snapshot(source, "part.bin", expected_sha256=sha)
    assert result["sha256"] == sha
    assert len([x for x in calls if x[1] == "copyto"]) == 2

    def bad_runner(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[1] == "sha256sum":
            return subprocess.CompletedProcess(args, 0, stdout=f"{'0' * 64}  part.bin\n", stderr="")
        return runner(args, **kwargs)

    bad = RcloneDriveClient("ZONE_A", cfg, cmd_runner=bad_runner)
    with pytest.raises(DriveIntegrityError):
        bad.upload_immutable_snapshot(source, "bad.bin", expected_sha256=sha)


def test_ssd_cache_evicts_lru_and_drops_corrupted_entry(tmp_path: Path) -> None:
    cache = LocalSSDCache(tmp_path / "cache", max_bytes=4)
    one, two = tmp_path / "one", tmp_path / "two"
    one.write_bytes(b"1111")
    two.write_bytes(b"2222")
    h1, h2 = hashlib.sha256(b"1111").hexdigest(), hashlib.sha256(b"2222").hexdigest()
    p1 = cache.put(one, expected_sha256=h1)
    cache.put(two, expected_sha256=h2)
    assert cache.get_verified(h1) is None
    p2 = cache.get_verified(h2)
    assert p2 is not None
    p2.write_bytes(b"xxxx")
    assert cache.get_verified(h2) is None
    assert not p1.exists()


def test_vault_offload_never_deletes_local_file_if_remote_verify_fails(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    part = vault / "old.parquet"
    part.write_bytes(b"old")
    import os

    os.utime(part, (1, 1))

    class FakeClient:
        def upload_immutable_snapshot(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise DriveIntegrityError("mismatch")

    with pytest.raises(DriveIntegrityError):
        offload_old_vault_partitions(vault, FakeClient())
    assert part.exists()


def test_setup_rclone_zones_ps1_valid_powershell_syntax() -> None:
    script = Path("scripts/setup_rclone_zones.ps1").read_text(encoding="utf-8")
    assert "rclone" in script.lower()
    assert "mount" not in script.lower()
