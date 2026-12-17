"""Unit tests for Day-1 Prospective Vault Ingestor (T0_06)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from collections import namedtuple
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from core.contracts import SiloId, ZoneId
from core.exceptions import ZoneAccessDeniedError
from core.schemas import LedgerEvent
from core.zones import ZonePaths, load_zone_config
from evaluation.prospective.binance_ingestor import (
    HttpBinanceFetcher,
    ProspectiveIngestor,
)
from evaluation.prospective.vault_storage import (
    DiskCapacityStatus,
    VaultCorruptionError,
    atomic_write_parquet_to_vault,
    check_vault_capacity,
    scan_for_nul_corruption,
)


class _StubFetcher:
    """In-memory mock of BinancePublicFetcher for deterministic tests."""

    def __init__(
        self,
        klines: list[dict[str, Any]] | None = None,
        funding: list[dict[str, Any]] | None = None,
        oi: list[dict[str, Any]] | None = None,
    ) -> None:
        self._klines = klines if klines is not None else []
        self._funding = funding if funding is not None else []
        self._oi = oi if oi is not None else []

    def fetch_klines_1m(self, symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
        return list(self._klines)

    def fetch_funding_rate(self, symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
        return list(self._funding)

    def fetch_open_interest(
        self, symbol: str, period: str, start_ms: int, end_ms: int
    ) -> list[dict[str, Any]]:
        return list(self._oi)


class _RecordingLedger:
    """Minimal LedgerProtocol stub that records appended LedgerEvent instances."""

    def __init__(self) -> None:
        self.events: list[LedgerEvent] = []

    def append_event(self, event: LedgerEvent) -> str:
        self.events.append(event)
        return event.event_id

    def query_events(
        self, *, table: str, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        return []


def test_atomic_write_and_sha256_verify(tmp_path: Path) -> None:
    df = pl.DataFrame(
        {
            "open_time": [1735689600000, 1735689660000],
            "close": [95000.5, 95010.0],
            "volume": [12.3, 4.5],
        }
    )
    target = tmp_path / "klines_1m" / "symbol=BTCUSDT" / "date=2025-01-01" / "part-000.parquet"
    receipt = atomic_write_parquet_to_vault(df, target)

    assert receipt.target_path == target
    assert receipt.row_count == 2
    assert receipt.bytes_written == target.stat().st_size
    assert receipt.captured_at_utc.endswith("Z")

    expected_sha = hashlib.sha256(target.read_bytes()).hexdigest()
    assert receipt.sha256 == expected_sha

    # Verify ZSTD Parquet readability via both Polars and PyArrow
    read_df = pl.read_parquet(target)
    assert read_df.height == 2
    assert read_df["open_time"].to_list() == [1735689600000, 1735689660000]
    meta = pq.read_metadata(target)
    assert meta.num_rows == 2
    assert not target.with_name(f"{target.name}.tmp.{os.getpid()}").exists()


def test_nul_corruption_detector_catches_zero_filled_file(tmp_path: Path) -> None:
    corrupt_file = tmp_path / "zero_filled.parquet"
    corrupt_file.write_bytes(b"\x00" * 1024)

    with pytest.raises(VaultCorruptionError):
        scan_for_nul_corruption(corrupt_file, threshold_bytes=512)


def test_nul_corruption_detector_catches_chunk_boundary_nul_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Build a file larger than a 64 KiB chunk where a 512-byte NUL run spans 65536
    prefix = b"PAR1" + b"\x01" * (65536 - 4 - 200)
    nul_run = b"\x00" * 512
    suffix = b"\x02" * 100 + b"PAR1"
    boundary_file = tmp_path / "boundary.parquet"
    boundary_file.write_bytes(prefix + nul_run + suffix)

    with pytest.raises(VaultCorruptionError):
        scan_for_nul_corruption(boundary_file, threshold_bytes=512)


def test_corrupt_non_parquet_without_nuls_raises_vault_corruption(tmp_path: Path) -> None:
    bad_file = tmp_path / "not_parquet.parquet"
    bad_file.write_bytes(b"NOT_A_PARQUET_FILE_" * 20)

    with pytest.raises(VaultCorruptionError):
        scan_for_nul_corruption(bad_file, threshold_bytes=512)


def test_scan_for_nul_corruption_rejects_invalid_threshold(tmp_path: Path) -> None:
    dummy = tmp_path / "dummy.parquet"
    dummy.write_bytes(b"abc")

    with pytest.raises(TypeError):
        scan_for_nul_corruption(dummy, threshold_bytes=True)
    with pytest.raises(ValueError):
        scan_for_nul_corruption(dummy, threshold_bytes=0)


def test_atomic_write_cleans_up_temp_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    df = pl.DataFrame({"a": [1, 2, 3]})
    target = tmp_path / "fail.parquet"
    expected_tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")

    def _boom(file_path: Path, threshold_bytes: int = 512) -> None:
        raise VaultCorruptionError("simulated NUL corruption")

    monkeypatch.setattr("evaluation.prospective.vault_storage.scan_for_nul_corruption", _boom)

    with pytest.raises(VaultCorruptionError, match="simulated NUL corruption"):
        atomic_write_parquet_to_vault(df, target)

    assert not expected_tmp.exists()
    assert not target.exists()


def test_disk_capacity_alert_and_offload_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    gib = 1024**3
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: DiskUsage(total=100 * gib, used=90 * gib, free=10 * gib),
    )

    status: DiskCapacityStatus = check_vault_capacity(tmp_path, min_free_gb=20.0, max_used_pct=85.0)
    assert status.alert_triggered is True
    assert status.free_gb == pytest.approx(10.0)
    assert status.used_pct == pytest.approx(90.0)

    offload_calls: list[Path] = []
    ledger = _RecordingLedger()
    fetcher = _StubFetcher(
        klines=[
            {
                "open_time": 1735689600000,
                "open": 95000.0,
                "high": 95100.0,
                "low": 94900.0,
                "close": 95050.0,
                "volume": 10.0,
                "close_time": 1735689659999,
            }
        ],
        funding=[],
        oi=[],
    )

    ingestor = ProspectiveIngestor(
        vault_root=tmp_path,
        fetcher=fetcher,
        ledger=ledger,
        min_free_gb=20.0,
        max_used_pct=85.0,
        offload_callback=offload_calls.append,
    )
    ingestor.ingest_date(["BTCUSDT"], "2025-01-01")

    assert offload_calls == [tmp_path]
    assert len(ledger.events) == 1
    ev = ledger.events[0]
    assert isinstance(ev, LedgerEvent)
    assert ev.event_type == "VAULT_CAPACITY_ALERT"
    assert ev.silo == SiloId.CR
    assert ev.visibility == "ZONE_B"
    assert ev.payload["free_gb"] == pytest.approx(10.0)
    assert ev.payload["used_pct"] == pytest.approx(90.0)


def test_ingestor_records_captured_timestamp_with_mock_fetcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    gib = 1024**3
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: DiskUsage(total=200 * gib, used=50 * gib, free=150 * gib),
    )

    fetcher = _StubFetcher(
        klines=[
            {
                "open_time": 1735689600000,
                "open": 95000.0,
                "high": 95100.0,
                "low": 94900.0,
                "close": 95050.0,
                "volume": 10.0,
                "close_time": 1735689659999,
            },
            {
                "open_time": 1735689660000,
                "open": 95050.0,
                "high": 95200.0,
                "low": 95000.0,
                "close": 95150.0,
                "volume": 15.0,
                "close_time": 1735689719999,
            },
        ],
        funding=[
            {"symbol": "BTCUSDT", "fundingTime": 1735689600000, "fundingRate": "0.0001"},
        ],
        oi=[
            {"symbol": "BTCUSDT", "sumOpenInterest": "12345.6", "timestamp": 1735689600000},
        ],
    )

    ingestor = ProspectiveIngestor(vault_root=tmp_path, fetcher=fetcher)
    summary = ingestor.ingest_date(["BTCUSDT"], "2025-01-01")

    assert summary["date_utc"] == "2025-01-01"
    assert summary["partitions_written"] == 3

    manifest_path = tmp_path / "prospective_manifest.jsonl"
    assert manifest_path.exists()
    entries = [
        json.loads(line) for line in manifest_path.read_text(encoding="utf-8").splitlines() if line
    ]
    assert len(entries) == 3

    by_endpoint = {e["endpoint"]: e for e in entries}
    assert by_endpoint["klines_1m"]["data_min_event_time_ms"] == 1735689600000
    assert by_endpoint["klines_1m"]["data_max_event_time_ms"] == 1735689719999
    assert by_endpoint["klines_1m"]["captured_at_utc"].endswith("Z")
    assert by_endpoint["funding_rate"]["data_min_event_time_ms"] == 1735689600000
    assert by_endpoint["open_interest_hist"]["data_min_event_time_ms"] == 1735689600000

    parquet_path = Path(by_endpoint["klines_1m"]["target_path"])
    assert pq.read_table(parquet_path).num_rows == 2
    assert pl.read_parquet(parquet_path).height == 2


def test_empty_endpoint_records_missing_remote_data_without_parquet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    gib = 1024**3
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: DiskUsage(total=200 * gib, used=50 * gib, free=150 * gib),
    )

    fetcher = _StubFetcher(klines=[], funding=[], oi=[])
    ingestor = ProspectiveIngestor(vault_root=tmp_path, fetcher=fetcher)
    summary = ingestor.ingest_date(["NEWCOINUSDT"], "2025-01-01")

    assert summary["partitions_written"] == 0
    assert summary["missing_remote_data"] == 3
    assert list(tmp_path.rglob("*.parquet")) == []

    manifest_path = tmp_path / "prospective_manifest.jsonl"
    entries = [
        json.loads(line) for line in manifest_path.read_text(encoding="utf-8").splitlines() if line
    ]
    assert len(entries) == 3
    assert all(e["status"] == "MISSING_REMOTE_DATA" for e in entries)
    assert all(e["reason"] == "MISSING_REMOTE_DATA" for e in entries)
    assert all(e["row_count"] == 0 for e in entries)


def test_path_traversal_and_zone_boundary_enforced(tmp_path: Path) -> None:
    zone_map: dict[ZoneId, ZonePaths] = load_zone_config(
        Path("policies/zones.yaml"), override_root=tmp_path / "zones"
    )
    zone_b_root = zone_map[ZoneId.ZONE_B].root
    zone_a_root = zone_map[ZoneId.ZONE_A].root

    fetcher = _StubFetcher()

    # Zone A path must be rejected by Zone B boundary check
    bad_ingestor = ProspectiveIngestor(
        vault_root=zone_a_root / "escape",
        fetcher=fetcher,
        zone_map=zone_map,
    )
    with pytest.raises(ZoneAccessDeniedError):
        bad_ingestor.ingest_date(["BTCUSDT"], "2025-01-01")

    # Path traversal symbol inside valid Zone B root must be rejected
    good_ingestor = ProspectiveIngestor(
        vault_root=zone_b_root / "prospective",
        fetcher=fetcher,
        zone_map=zone_map,
    )
    with pytest.raises(ValueError):
        good_ingestor.ingest_date(["../escape"], "2025-01-01")
    with pytest.raises(ValueError):
        good_ingestor.ingest_date(["BTCUSDT"], "2025-02-30")


def test_no_api_key_headers_in_http_fetcher(monkeypatch: pytest.MonkeyPatch) -> None:
    fetcher = HttpBinanceFetcher(base_url="https://fapi.binance.com")
    header_keys = {k.upper() for k in fetcher.session.headers}
    assert "X-MBX-APIKEY" not in header_keys
    assert "AUTHORIZATION" not in header_keys

    captured_requests: list[dict[str, Any]] = []

    class _FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> list[Any]:
            return []

    def _fake_get(
        url: str, *, params: dict[str, Any] | None = None, timeout: float = 0.0, **kwargs: Any
    ) -> _FakeResponse:
        captured_requests.append(
            {
                "url": url,
                "params": params,
                "timeout": timeout,
                "headers": dict(fetcher.session.headers),
                "kwargs": kwargs,
            }
        )
        return _FakeResponse()

    monkeypatch.setattr(fetcher.session, "get", _fake_get)
    fetcher.fetch_klines_1m("BTCUSDT", 1735689600000, 1735689660000)

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req["url"].startswith("https://fapi.binance.com/fapi/v1/klines")
    assert "signature" not in (req["params"] or {})
    assert "X-MBX-APIKEY" not in {k.upper() for k in req["headers"]}
    assert "/order" not in req["url"]

    with pytest.raises(ValueError):
        HttpBinanceFetcher(base_url="http://fapi.binance.com")


def test_register_prospective_task_ps1_parses_cleanly_in_powershell_5_1() -> None:
    ps1_path = Path("scripts/register_prospective_task.ps1").resolve()
    assert ps1_path.exists()
    ps_cmd = (
        "$errors = $null; $tokens = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{ps1_path}', [ref]$tokens, [ref]$errors); "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 }"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"PowerShell parse errors: {proc.stderr}"
