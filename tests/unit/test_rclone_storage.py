from __future__ import annotations

import hashlib
import json
import os
import shutil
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
from core.contracts import SiloId, ZoneId
from registry.ledger import AppendOnlyLedger


def _config(path: Path, *, retries: int = 2) -> Path:
    zones = {}
    for zone, leaf, remote in (
        ("ZONE_A", "zone_a", "zone_a_gdrive:root"),
        ("ZONE_B", "zone_b", "zone_b_vault_gdrive:root"),
        ("ZONE_C", "zone_c", "zone_c_gdrive:root"),
    ):
        zones[zone] = {
            "config_path": f"C:/QuantResearchOS/zones/{leaf}/rclone_{leaf}.conf",
            "remote_root": remote,
        }
    path.write_text(
        yaml.safe_dump(
            {
                "mode": "rclone_cli_copy",
                "zone_remotes": zones,
                "backoff": {"max_retries": retries, "base_delay_sec": 2.0},
            }
        ),
        encoding="utf-8",
    )
    return path


def _ok(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    if args[1] == "sha256sum":
        return subprocess.CompletedProcess(
            args, 0, stdout=f"{hashlib.sha256(b'data').hexdigest()}  part.bin\n", stderr=""
        )
    if args[1] == "size":
        return subprocess.CompletedProcess(args, 0, stdout='{"bytes": 4}', stderr="")
    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")


def test_zone_separation_checks_config_and_remote_paths(tmp_path: Path) -> None:
    cfg = _config(tmp_path / "drive.yaml")
    calls: list[list[str]] = []

    def runner(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return _ok(args, **kwargs)

    for zone in ("ZONE_A", "ZONE_B", "ZONE_C"):
        client = RcloneDriveClient(zone, cfg, cmd_runner=runner)
        source = tmp_path / f"{zone}.bin"
        source.write_bytes(b"data")
        client.upload_immutable_snapshot(
            source, "part.bin", expected_sha256=hashlib.sha256(b"data").hexdigest()
        )
        expected = zone.lower()
        assert all(
            any(
                f"--config=c:/quantresearchos/zones/{expected}/rclone_{expected}.conf"
                in arg.lower()
                for arg in call
            )
            for call in calls[-3:]
        )
        assert "--immutable" in calls[-3]
    raw = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    raw["zone_remotes"]["ZONE_A"]["config_path"] = (
        "C:/QuantResearchOS/zones/zone_b/rclone_zone_b.conf"
    )
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ZoneAccessDeniedError, match="rclone config is not permitted"):
        RcloneDriveClient("ZONE_A", bad)
    raw["zone_remotes"]["ZONE_A"]["config_path"] = (
        "C:/QuantResearchOS/zones/zone_a/rclone_zone_a.conf"
    )
    raw["zone_remotes"]["ZONE_A"]["remote_root"] = "zone_b_vault_gdrive:root"
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ZoneAccessDeniedError, match="Remote root"):
        RcloneDriveClient("ZONE_A", bad)
    raw["zone_remotes"]["ZONE_A"]["remote_root"] = "zone_a_gdrive:root"
    raw["zone_remotes"]["ZONE_A"]["config_path"] = (
        "C:/QuantResearchOS/zones/zone_a/rclone_zone_a.conf"
    )
    raw["zone_remotes"]["ZONE_B"]["config_path"] = (
        "C:/QuantResearchOS/zones/zone_a/rclone_zone_a.conf"
    )
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ZoneAccessDeniedError, match="distinct"):
        RcloneDriveClient("ZONE_A", bad)
    raw["zone_remotes"]["ZONE_A"]["config_path"] = (
        "C:/QuantResearchOS/zones/zone_a/rclone_zone_a.conf"
    )
    raw["zone_remotes"]["ZONE_B"]["config_path"] = (
        "C:/QuantResearchOS/zones/zone_a/rclone_zone_a.conf"
    )
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ZoneAccessDeniedError, match="distinct"):
        RcloneDriveClient("ZONE_A", bad)
    raw["zone_remotes"]["ZONE_B"]["config_path"] = (
        "C:/QuantResearchOS/zones/zone_b/rclone_zone_b.conf"
    )
    raw["mode"] = "fuse"
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="rclone_cli_copy"):
        RcloneDriveClient("ZONE_A", bad)
    raw["mode"] = "rclone_cli_copy"
    del raw["zone_remotes"]["ZONE_A"]
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="Missing storage configuration"):
        RcloneDriveClient("ZONE_A", bad)
    with pytest.raises(ValueError, match="Unsupported zone"):
        RcloneDriveClient("ZONE_D", bad)  # type: ignore[arg-type]


def test_429_backoff_and_upload_verification_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path / "drive.yaml")
    data = b"payload"
    sha = hashlib.sha256(data).hexdigest()
    source = tmp_path / "src"
    source.write_bytes(data)
    delays: list[float] = []
    monkeypatch.setattr("collaboration.storage.rclone_client.time.sleep", delays.append)
    calls = 0

    def runner(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        if args[1] == "copyto":
            calls += 1
            if calls == 1:
                return subprocess.CompletedProcess(
                    args, 1, stdout="", stderr="Error 429: rate limit"
                )
        if args[1] == "sha256sum":
            return subprocess.CompletedProcess(args, 0, stdout=f"{sha}  x\n", stderr="")
        if args[1] == "size":
            return subprocess.CompletedProcess(args, 0, stdout='{"bytes": 7}', stderr="")
        return _ok(args, **kwargs)

    client = RcloneDriveClient("ZONE_A", cfg, cmd_runner=runner)
    assert (
        client.upload_immutable_snapshot(source, "part.bin", expected_sha256=sha)["complete"]
        is True
    )
    assert delays == [2.0]
    assert calls == 2
    with pytest.raises(ValueError, match="mount"):
        client._run("mount")
    for rel in ("../escape", "", "x.sqlite", "x.sqlite3", "x.db-wal", "x.sqlite-journal"):
        with pytest.raises(ValueError):
            client._remote(rel)
    with pytest.raises(DriveIntegrityError, match="Local snapshot"):
        client.upload_immutable_snapshot(source, "part.bin", expected_sha256="0" * 64)

    def malformed_size(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[1] == "sha256sum":
            return subprocess.CompletedProcess(args, 0, f"{sha} x", "")
        return subprocess.CompletedProcess(args, 0, "not json", "")

    parsed = RcloneDriveClient("ZONE_A", cfg, cmd_runner=malformed_size)
    with pytest.raises(DriveIntegrityError, match="byte size"):
        parsed.upload_immutable_snapshot(source, "part.bin", expected_sha256=sha)
    wrong_size = RcloneDriveClient(
        "ZONE_A",
        cfg,
        cmd_runner=lambda args, **kwargs: subprocess.CompletedProcess(
            args, 0, f"{sha} x" if args[1] == "sha256sum" else '{"bytes": 6}', ""
        ),
    )
    with pytest.raises(DriveIntegrityError, match="byte size"):
        wrong_size.upload_immutable_snapshot(source, "part.bin", expected_sha256=sha)
    exhausted_delays: list[float] = []
    exhausted = RcloneDriveClient(
        "ZONE_A",
        cfg,
        cmd_runner=lambda args, **kwargs: subprocess.CompletedProcess(
            args, 1, "", "rateLimitExceeded"
        ),
    )

    def record_delay(delay: float) -> None:
        exhausted_delays.append(delay)

    monkeypatch.setattr(exhausted, "_sleep", record_delay)
    with pytest.raises(RuntimeError, match="rateLimitExceeded"):
        exhausted._retry("copyto", "a", "b")
    assert exhausted_delays == [2.0, 4.0]

    def mismatch(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[1] == "sha256sum":
            return subprocess.CompletedProcess(args, 0, stdout=f"{'0' * 64} x\n", stderr="")
        if args[1] == "size":
            return subprocess.CompletedProcess(
                args, 0, stdout=f'{{"bytes": {len(data)}}}', stderr=""
            )
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    with pytest.raises(DriveIntegrityError, match="SHA-256 or byte size"):
        RcloneDriveClient("ZONE_A", cfg, cmd_runner=mismatch).upload_immutable_snapshot(
            source, "x", expected_sha256=sha
        )


def test_default_runner_preserves_child_environment_and_missing_rclone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path / "drive.yaml")
    client = RcloneDriveClient("ZONE_A", cfg)
    monkeypatch.setattr("collaboration.storage.rclone_client.shutil.which", lambda _: None)
    with pytest.raises(FileNotFoundError, match="winget install Rclone.Rclone"):
        client._run("version")
    captured: dict[str, str] = {}
    monkeypatch.setattr("collaboration.storage.rclone_client.shutil.which", lambda _: "fake-rclone")

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        env = kwargs["env"]
        captured.update({key: env[key] for key in ("SYSTEMROOT", "PATH", "TEMP") if key in env})
        assert env["PYTHONUTF8"] == "1" and kwargs["encoding"] == "utf-8" and kwargs["timeout"] > 0
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr("collaboration.storage.rclone_client.subprocess.run", fake_run)
    client._run("version")
    for key in ("SYSTEMROOT", "PATH", "TEMP"):
        if key in os.environ:
            assert captured[key] == os.environ[key]


def test_rclone_timeout_is_configurable_and_surfaces_expiration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path / "drive.yaml")
    raw = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    raw["timeout_sec"] = 3.25
    cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
    client = RcloneDriveClient("ZONE_A", cfg)
    monkeypatch.setattr("collaboration.storage.rclone_client.shutil.which", lambda _: "fake-rclone")
    received: list[float] = []

    def expire(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        received.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr("collaboration.storage.rclone_client.subprocess.run", expire)
    with pytest.raises(subprocess.TimeoutExpired):
        client._run("version")
    assert received == [3.25]


def test_download_uses_verified_atomic_destination_and_sqlite_guards(tmp_path: Path) -> None:
    cfg = _config(tmp_path / "drive.yaml")
    target = tmp_path / "dest"
    target.write_bytes(b"keep")

    def partial(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[1] == "copyto":
            Path(args[3]).write_bytes(b"bad")
            return subprocess.CompletedProcess(args, 1, "", "connection reset")
        return _ok(args, **kwargs)

    with pytest.raises(RuntimeError, match="connection reset"):
        RcloneDriveClient("ZONE_A", cfg, cmd_runner=partial).selective_download(
            "ok.parquet", target, expected_sha256="0" * 64
        )
    assert target.read_bytes() == b"keep"
    assert not list(tmp_path.glob("dest.tmp.*"))

    def successful(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[1] == "copyto":
            Path(args[3]).write_bytes(b"verified")
        return subprocess.CompletedProcess(args, 0, "", "")

    downloaded = RcloneDriveClient("ZONE_A", cfg, cmd_runner=successful).selective_download(
        "ok.parquet", target, expected_sha256=hashlib.sha256(b"verified").hexdigest()
    )
    assert downloaded == target and target.read_bytes() == b"verified"
    assert not list(tmp_path.glob("dest.tmp.*"))
    for local, remote in (("x.sqlite", "x.bin"), ("x.bin", "x.db-wal")):
        f = tmp_path / local
        f.write_bytes(b"x")
        with pytest.raises(ValueError, match="SQLite"):
            RcloneDriveClient("ZONE_A", cfg, cmd_runner=_ok).upload_immutable_snapshot(
                f, remote, expected_sha256=hashlib.sha256(b"x").hexdigest()
            )


def test_ssd_cache_evicts_lru_and_drops_corrupted_entry(tmp_path: Path) -> None:
    cache = LocalSSDCache(tmp_path / "cache", max_bytes=8)
    foreign = cache.cache_root / "README"
    foreign.write_bytes(b"outside-cache-index")
    files = [tmp_path / name for name in ("one", "two", "three")]
    for path, content in zip(files, (b"1111", b"2222", b"3333"), strict=True):
        path.write_bytes(content)
    hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in files]
    first = cache.put(files[0], expected_sha256=hashes[0])
    second = cache.put(files[1], expected_sha256=hashes[1])
    assert cache.get_verified(hashes[0]) == first
    cache.put(files[2], expected_sha256=hashes[2])
    assert first.exists() and not second.exists()
    assert foreign.exists()
    first.write_bytes(b"xxxx")
    assert cache.get_verified(hashes[0]) is None and not first.exists()
    with pytest.raises(ValueError, match="hexadecimal"):
        cache.get_verified("bad")
    too_small = LocalSSDCache(tmp_path / "small", max_bytes=3)
    with pytest.raises(ValueError, match="capacity"):
        too_small.put(files[2], expected_sha256=hashes[2])


def test_ssd_cache_rejects_corrupt_atomic_copy_without_leaving_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = LocalSSDCache(tmp_path / "cache", max_bytes=16)
    source = tmp_path / "source.bin"
    source.write_bytes(b"known")
    digest = hashlib.sha256(b"known").hexdigest()

    def corrupt_copy(source_path: Path, target_path: Path) -> str:
        Path(target_path).write_bytes(b"wrong")
        return str(target_path)

    monkeypatch.setattr("collaboration.storage.ssd_cache.shutil.copyfile", corrupt_copy)
    with pytest.raises(ValueError, match="Copied cache entry failed SHA-256"):
        cache.put(source, expected_sha256=digest)
    assert not cache._path(digest).exists()
    assert not list(cache.cache_root.glob(f"{digest}.tmp.*"))


def _old(path: Path) -> None:
    os.utime(path, (1, 1))


def test_offload_success_writes_ledger_then_removes_only_allowlisted_snapshots(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    part = vault / "p.parquet"
    part.write_bytes(b"partition")
    _old(part)
    for name in (
        "prospective_manifest.jsonl",
        "offload_manifest.jsonl",
        "p.parquet.tmp.123",
        "note.txt",
        "x.sqlite",
    ):
        p = vault / name
        p.write_text("keep\n" if name == "offload_manifest.jsonl" else "keep", encoding="utf-8")
        _old(p)

    class Client:
        zone = ZoneId.ZONE_B

        def __init__(self) -> None:
            self.uploads: list[str] = []

        def upload_immutable_snapshot(
            self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
        ) -> dict[str, Any]:
            self.uploads.append(remote_rel_path)
            return {
                "sha256": expected_sha256,
                "bytes": local_file.stat().st_size,
                "remote_path": "zone_b_vault_gdrive:" + remote_rel_path,
                "complete": True,
            }

    ledger = AppendOnlyLedger(tmp_path / "ledger.sqlite3", ZoneId.ZONE_B)
    ledger.initialize()
    client = Client()
    with pytest.raises(ValueError, match="requires timestamp"):
        offload_old_vault_partitions(vault, client, ledger=ledger)
    assert client.uploads == [] and part.exists()
    result = offload_old_vault_partitions(
        vault,
        client,
        ledger=ledger,
        timestamp="2026-12-21T00:00:00Z",
        actor="test-actor",
        node_id="node-a",
        campaign_id="campaign-1",
        silo=SiloId.CR,
        policy_version="1",
        visibility="LOCAL",
    )
    assert result == [str(part)] and not part.exists()
    events = ledger.query_events(filters={"event_type": "VAULT_PARTITION_OFFLOADED"})
    assert len(events) == 1
    row = events[0]
    assert row["event_type"] == "VAULT_PARTITION_OFFLOADED"
    assert row["actor"] == "test-actor" and row["node_id"] == "node-a"
    assert row["campaign_id"] == "campaign-1" and row["silo"] == SiloId.CR.value
    assert row["policy_version"] == "1" and row["visibility"] == "LOCAL"
    assert row["spec_hash"] == hashlib.sha256(b"partition").hexdigest()
    payload = json.loads(row["payload_json"])
    assert payload["path"] == "p.parquet" and payload["bytes"] == len(b"partition")
    assert payload["remote_path"].endswith("p.parquet")
    assert all(
        (vault / name).exists()
        for name in (
            "prospective_manifest.jsonl",
            "offload_manifest.jsonl",
            "p.parquet.tmp.123",
            "note.txt",
            "x.sqlite",
        )
    )
    manifest_lines = (vault / "offload_manifest.jsonl").read_text(encoding="utf-8").splitlines()
    assert manifest_lines[0] == "keep" and len(manifest_lines) == 2
    recorded = json.loads(manifest_lines[1])
    assert (
        recorded["path"] == "p.parquet"
        and recorded["sha256"] == hashlib.sha256(b"partition").hexdigest()
    )


def test_offload_rejects_bad_receipt_age_and_ledger_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    part = vault / "p.parquet"
    part.write_bytes(b"p")
    _old(part)

    class Client:
        zone = ZoneId.ZONE_B

        def __init__(self, bad: bool = False) -> None:
            self.bad = bad

        def upload_immutable_snapshot(
            self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
        ) -> dict[str, Any]:
            return {
                "sha256": "0" * 64 if self.bad else expected_sha256,
                "bytes": local_file.stat().st_size,
                "complete": True,
                "remote_path": remote_rel_path,
            }

    real_ledger = AppendOnlyLedger(tmp_path / "broken.sqlite3", ZoneId.ZONE_B)
    real_ledger.initialize()

    def fail_append(self: AppendOnlyLedger, event: Any) -> str:
        raise RuntimeError("ledger down")

    monkeypatch.setattr(AppendOnlyLedger, "append_event", fail_append)
    with pytest.raises(RuntimeError, match="receipt"):
        offload_old_vault_partitions(vault, Client(True))
    assert part.exists()
    fresh = vault / "fresh.parquet"
    fresh.write_bytes(b"fresh")
    with pytest.raises(RuntimeError, match="ledger down"):
        offload_old_vault_partitions(
            vault,
            Client(),
            ledger=real_ledger,
            timestamp="2026-12-21T00:00:00Z",
            actor="a",
            node_id="n",
            campaign_id="c",
            silo=SiloId.CR,
            policy_version="1",
            visibility="LOCAL",
        )
    assert part.exists()
    with pytest.raises(ValueError, match="min_age_days"):
        offload_old_vault_partitions(vault, Client(), min_age_days=-1)
    assert fresh.exists()


def test_offload_ledger_idempotency_distinct_files_and_zone_guard(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    first = vault / "a.parquet"
    first.write_bytes(b"a")
    _old(first)
    second = vault / "b.parquet"
    second.write_bytes(b"a")
    _old(second)

    class Client:
        zone = ZoneId.ZONE_B

        def upload_immutable_snapshot(
            self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
        ) -> dict[str, Any]:
            return {
                "sha256": expected_sha256,
                "bytes": local_file.stat().st_size,
                "complete": True,
                "remote_path": remote_rel_path,
            }

    ledger = AppendOnlyLedger(tmp_path / "ledger.sqlite3", ZoneId.ZONE_B)
    ledger.initialize()
    kwargs = {
        "ledger": ledger,
        "timestamp": "2026-12-21T00:00:00Z",
        "actor": "a",
        "node_id": "n",
        "campaign_id": "c",
        "silo": SiloId.CR,
        "policy_version": "1",
        "visibility": "LOCAL",
    }
    offload_old_vault_partitions(vault, Client(), **kwargs)  # type: ignore[arg-type]
    assert len(ledger.query_events(filters={"event_type": "VAULT_PARTITION_OFFLOADED"})) == 2
    first.write_bytes(b"a")
    _old(first)
    offload_old_vault_partitions(vault, Client(), **kwargs)  # type: ignore[arg-type]
    assert len(ledger.query_events(filters={"event_type": "VAULT_PARTITION_OFFLOADED"})) == 2
    zone_a_ledger = AppendOnlyLedger(tmp_path / "ledger_a.sqlite3", ZoneId.ZONE_A)
    zone_a_ledger.initialize()
    with pytest.raises(ValueError, match="Zone B"):
        offload_old_vault_partitions(
            vault,
            Client(),
            ledger=zone_a_ledger,
            timestamp="2026-12-21T00:00:00Z",
            actor="a",
            node_id="n",
            campaign_id="c",
            silo=SiloId.CR,
            policy_version="1",
            visibility="LOCAL",
        )


def test_offload_order_is_upload_verify_ledger_manifest_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    part = vault / "ordered.parquet"
    part.write_bytes(b"ordered")
    _old(part)
    sequence: list[str] = []

    class Client:
        zone = ZoneId.ZONE_B

        def upload_immutable_snapshot(
            self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
        ) -> dict[str, Any]:
            sequence.append("upload_verified")
            return {
                "sha256": expected_sha256,
                "bytes": local_file.stat().st_size,
                "complete": True,
                "remote_path": remote_rel_path,
            }

    ledger = AppendOnlyLedger(tmp_path / "ordered.sqlite3", ZoneId.ZONE_B)
    ledger.initialize()
    real_append = AppendOnlyLedger.append_event

    def record_append(self: AppendOnlyLedger, event: Any) -> str:
        sequence.append("ledger")
        return real_append(self, event)

    real_open = Path.open

    def record_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == vault / "offload_manifest.jsonl":
            sequence.append("manifest")
        return real_open(self, *args, **kwargs)

    real_unlink = Path.unlink

    def record_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == part:
            sequence.append("delete")
        return real_unlink(self, *args, **kwargs)

    real_fsync = os.fsync

    def record_fsync(fd: int) -> None:
        sequence.append("manifest_fsync")
        real_fsync(fd)

    monkeypatch.setattr(AppendOnlyLedger, "append_event", record_append)
    monkeypatch.setattr(Path, "open", record_open)
    monkeypatch.setattr(Path, "unlink", record_unlink)
    monkeypatch.setattr("collaboration.storage.vault_offload.os.fsync", record_fsync)
    offload_old_vault_partitions(
        vault,
        Client(),
        ledger=ledger,
        timestamp="2026-12-21T00:00:00Z",
        actor="a",
        node_id="n",
        campaign_id="c",
        silo=SiloId.CR,
        policy_version="1",
        visibility="LOCAL",
    )
    assert sequence == ["upload_verified", "ledger", "manifest", "manifest_fsync", "delete"]


def test_cache_and_rclone_rejection_guards_are_explicit(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        LocalSSDCache(tmp_path / "invalid", max_bytes=-1)
    cfg = _config(tmp_path / "drive.yaml")
    source = tmp_path / "source"
    source.write_bytes(b"good")
    digest = hashlib.sha256(b"good").hexdigest()
    with pytest.raises(ValueError, match="Source"):
        LocalSSDCache(tmp_path / "cache", max_bytes=10).put(source, expected_sha256="0" * 64)

    class Failed:
        calls = 0

        def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            self.calls += 1
            return subprocess.CompletedProcess(args, 1, "", "ordinary missing file")

    failed = Failed()
    with pytest.raises(RuntimeError, match="ordinary missing file"):
        RcloneDriveClient("ZONE_A", cfg, cmd_runner=failed)._retry("copyto", "a", "b")
    assert failed.calls == 1
    cache = LocalSSDCache(tmp_path / "corrupt", max_bytes=8)
    entry = cache.put(source, expected_sha256=digest)
    entry.write_bytes(b"xxxx")
    assert cache.put(source, expected_sha256=digest).read_bytes() == b"good"


def test_offload_age_cutoff_and_download_hash_rejection(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    fresh = vault / "fresh.parquet"
    fresh.write_bytes(b"fresh")

    class Client:
        zone = ZoneId.ZONE_B

        def __init__(self) -> None:
            self.uploads: list[str] = []

        def upload_immutable_snapshot(
            self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
        ) -> dict[str, Any]:
            self.uploads.append(remote_rel_path)
            return {"sha256": expected_sha256, "bytes": local_file.stat().st_size, "complete": True}

    client = Client()
    assert offload_old_vault_partitions(vault, client) == []
    old = vault / "old.parquet"
    old.write_bytes(b"old")
    _old(old)
    assert offload_old_vault_partitions(vault, client) == [str(old)]
    assert client.uploads == ["old.parquet"] and fresh.exists()
    cfg = _config(tmp_path / "drive.yaml")

    def corrupt(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[1] == "copyto":
            Path(args[3]).write_bytes(b"bad")
        return subprocess.CompletedProcess(args, 0, "", "")

    dest = tmp_path / "dest"
    with pytest.raises(DriveIntegrityError, match="Downloaded snapshot SHA-256"):
        RcloneDriveClient("ZONE_A", cfg, cmd_runner=corrupt).selective_download(
            "remote", dest, expected_sha256=hashlib.sha256(b"good").hexdigest()
        )
    assert not dest.exists() and not list(tmp_path.glob("dest.tmp.*"))


def test_offload_does_not_follow_ntfs_junction(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    outside = tmp_path / "outside"
    vault.mkdir()
    outside.mkdir()
    secret = outside / "secret.parquet"
    secret.write_bytes(b"secret")
    _old(secret)
    junction = vault / "junction"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr

    class Client:
        zone = ZoneId.ZONE_B

        def __init__(self) -> None:
            self.uploads: list[str] = []

        def upload_immutable_snapshot(
            self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
        ) -> dict[str, Any]:
            self.uploads.append(remote_rel_path)
            return {"sha256": expected_sha256, "bytes": local_file.stat().st_size, "complete": True}

    client = Client()
    with pytest.raises(ValueError, match="reparse directory"):
        offload_old_vault_partitions(vault, client)
    with pytest.raises(ValueError, match="non-reparse"):
        offload_old_vault_partitions(junction, client)
    assert not client.uploads and secret.exists()


def test_offload_rejects_file_reparse_and_resolved_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    part = vault / "candidate.parquet"
    part.write_bytes(b"inside")
    _old(part)

    class Client:
        zone = ZoneId.ZONE_B

        def __init__(self) -> None:
            self.uploads: list[str] = []

        def upload_immutable_snapshot(
            self, local_file: Path, remote_rel_path: str, *, expected_sha256: str
        ) -> dict[str, Any]:
            self.uploads.append(remote_rel_path)
            return {"sha256": expected_sha256, "bytes": local_file.stat().st_size, "complete": True}

    client = Client()
    original_is_symlink = Path.is_symlink

    def fake_symlink(self: Path) -> bool:
        return self == part or original_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_symlink)
    with pytest.raises(ValueError, match="reparse file"):
        offload_old_vault_partitions(vault, client)
    assert client.uploads == [] and part.exists()
    monkeypatch.setattr(Path, "is_symlink", original_is_symlink)

    original_resolve = Path.resolve
    outside = tmp_path / "outside.parquet"

    def escaped_resolve(self: Path, *args: Any, **kwargs: Any) -> Path:
        if self == part:
            return outside
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", escaped_resolve)
    with pytest.raises(ValueError, match="resolves outside vault root"):
        offload_old_vault_partitions(vault, client)
    assert client.uploads == [] and part.exists()


def test_setup_rclone_zones_ps1_valid_powershell_syntax() -> None:
    script = str(Path("scripts/setup_rclone_zones.ps1").resolve())
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.fail("powershell.exe is required for PowerShell parser verification")
    command = "$e=$null; [System.Management.Automation.Language.Parser]::ParseFile($env:T3_SCRIPT,[ref]$null,[ref]$e) | Out-Null; if($e.Count){$e | ForEach-Object { Write-Error $_ }; exit 1}"
    env = {**os.environ, "T3_SCRIPT": script, "PYTHONUTF8": "1"}
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
