"""Unit tests for Day-1 Prospective Vault Ingestor (T0_06)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest
import requests

from core.contracts import SiloId, ZoneId
from core.exceptions import ZoneAccessDeniedError
from core.schemas import LedgerEvent
from core.zones import ZonePaths, load_zone_config
from evaluation.prospective.binance_ingestor import (
    HttpBinanceFetcher,
    ProspectiveIngestor,
    _check_writable,
    main,
)
from evaluation.prospective.vault_storage import (
    DiskCapacityStatus,
    VaultCorruptionError,
    atomic_write_parquet_to_vault,
    check_vault_capacity,
    scan_for_nul_corruption,
)
from registry.ledger import AppendOnlyLedger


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


def test_register_prospective_task_ps1_file_dryrun_and_action() -> None:
    """-File DryRun works on PS 5.1, computes 00:15 UTC, and its action arguments run."""
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(Path("scripts/register_prospective_task.ps1").resolve()),
            "-DryRun",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"DryRun -File failed: {proc.stderr}\n{proc.stdout}"
    stdout = proc.stdout.strip()
    utc_0015 = datetime.now(UTC).replace(hour=0, minute=15, second=0, microsecond=0)
    assert f"Time={utc_0015.astimezone().strftime('%H:%M')} (00:15 UTC)" in stdout

    match = re.search(r"Dir=(.+) Execute=(.+) Arguments=(.+)$", stdout)
    assert match is not None, stdout
    app, python, arguments = Path(match[1]), Path(match[2]), match[3].strip()
    # Zone B cannot read the developer profile: only the versioned deployment is referenced.
    root = Path(os.environ["ProgramFiles"]) / "QuantResearchOS"
    assert app.parent.parent == root and app.parent.name.startswith("runtime-")
    assert not app.parent.exists(), "DryRun must not deploy anything"
    assert python == app.parent / "venv/Scripts/python.exe"
    run = subprocess.run(
        [sys.executable, *arguments.replace("--date yesterday", "--help").split()],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert run.returncode == 0 and "RuntimeWarning" not in run.stderr, run.stderr


def _run_script_functions(body: str) -> subprocess.CompletedProcess[str]:
    """Define only the script's functions (never its main block) and run ``body``."""
    script = Path("scripts/register_prospective_task.ps1").resolve()
    command = (
        "$ErrorActionPreference = 'Stop'; $t = $null; $e = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$t, [ref]$e); "
        "$ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $false) "
        "| ForEach-Object { Invoke-Expression $_.Extent.Text }; " + body
    )
    return subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def test_register_task_native_failures_are_fatal() -> None:
    proc = _run_script_functions(
        "Invoke-Native 'cmd.exe' @('/c', 'echo progress 1>&2 & exit 7') -MaxOkExit 7; "
        "Write-Output 'tolerated'; "
        "foreach ($code in @(8, -1073741819)) { "
        "try { Invoke-Native 'cmd.exe' @('/c', \"exit $code\") -MaxOkExit 7; Write-Output 'missed' } "
        "catch { Write-Output 'caught' } }"
    )
    assert proc.stdout.split() == ["tolerated", "caught", "caught"], proc.stdout


def test_register_task_grants_the_right_without_rewriting_other_holders() -> None:
    script = Path("scripts/register_prospective_task.ps1").read_text(encoding="ascii")
    assert "secedit" not in script and "LsaAddAccountRights" in script
    # The interop type must compile; a malformed SID is rejected before any policy is opened.
    proc = _run_script_functions(
        "try { Grant-BatchLogonRight -Sid 'not-a-sid'; Write-Output 'missed' } "
        "catch { Write-Output $_.Exception.InnerException.GetType().Name }"
    )
    assert proc.stdout.split() == ["ArgumentException"], proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("result", "accepted"), [(0, True), (1, False), (0x41301, False), (0x41303, False)]
)
def test_register_task_first_run_uses_its_own_task(
    tmp_path: Path, result: int, accepted: bool
) -> None:
    """The daily task is neither started nor read, and the one-off task never survives."""
    proc = _run_script_functions(
        f"$TaskName = 'x'; $FirstRunTimeoutSec = 3; $script:used = @(); $VaultRoot = '{tmp_path}'; "
        "$PythonExe = 'p'; $AppRoot = 'a'; $CommandArgs = '--date yesterday'; "
        "function New-ScheduledTaskAction { param($Execute, $Argument, $WorkingDirectory) $Argument }; "
        "function Register-ScheduledTask { param($TaskName, $Action, $Principal, $Settings) "
        "$script:used += $TaskName; $vault = ($Action -split ' ')[3]; "
        "New-Item -ItemType Directory -Path $vault | Out-Null; "
        "Write-Host ($vault -like '*first-run-*') }; "
        "function Start-ScheduledTask { param($TaskName) $script:used += $TaskName }; "
        "function Stop-ScheduledTask { [CmdletBinding()] param($TaskName) }; "
        "function Get-ScheduledTask { param($TaskName) $script:used += $TaskName; "
        "[pscustomobject]@{ State = 'Ready' } }; "
        "function Get-ScheduledTaskInfo { param($TaskName) $script:used += $TaskName; "
        f"[pscustomobject]@{{ LastRunTime = Get-Date; LastTaskResult = {result} }} }}; "
        "function Unregister-ScheduledTask { [CmdletBinding(SupportsShouldProcess)] param($TaskName) "
        "$script:used += $TaskName; Write-Host 'removed' }; "
        "try { Invoke-FirstRun; Write-Host 'accepted' } catch { Write-Host 'refused' }; "
        "$names = @($script:used | Select-Object -Unique); "
        "Write-Host $names.Count ($names[0] -like 'x_FirstRun_*')"
    )
    verdict = "accepted" if accepted else "refused"
    assert proc.stdout.split() == ["True", "removed", verdict, "1", "True"], proc.stderr
    # The run wrote to a directory of its own inside the vault; nothing deletes it elevated.
    assert [path.name[:10] for path in tmp_path.iterdir()] == ["first-run-"]


def test_register_task_replaces_the_daily_task_only_after_the_first_run() -> None:
    script = Path("scripts/register_prospective_task.ps1").read_text(encoding="ascii")
    main = script[script.index("$replaced = $false") :]
    steps = [
        "Assert-OnlyWriter",
        "verify_zone_acl.ps1",
        "Initialize-DeployRoot",
        "Install-Runtime",
        "Assert-AdminOnly -Path $RuntimeRoot -Recurse",
        "Invoke-FirstRun",
        "Wait-NoIngestor",
        "Register-ScheduledTask `",
        "Start-ScheduledTask",
        "Wait-TaskSuccess -Name $TaskName",
    ]
    assert [main.index(step) for step in steps] == sorted(main.index(step) for step in steps)


def test_register_task_deletes_only_a_deployment_that_never_ran() -> None:
    script = Path("scripts/register_prospective_task.ps1").read_text(encoding="ascii")
    assert re.findall(r"Remove-Item (.+?) -Recurse", script) == ["-LiteralPath $RuntimeRoot"]
    main_block = script[script.index("$replaced = $false") :]
    order = ["$staged = $true", "Install-Runtime", "$staged = $false", "Invoke-FirstRun"]
    order += ["if ($staged -and -not $replaced)", "Remove-Item"]
    assert [main_block.index(s) for s in order] == sorted(main_block.index(s) for s in order)


@pytest.mark.parametrize(
    ("name", "arguments", "accepted"),
    [
        ("x", "-m evaluation.prospective.binance_ingestor", True),
        ("other", "-m something.else", True),
        ("other", '/c "python -m evaluation.prospective.binance_ingestor"', False),
    ],
)
def test_register_task_refuses_a_second_writer(name: str, arguments: str, accepted: bool) -> None:
    proc = _run_script_functions(
        "Set-StrictMode -Version Latest; $TaskName = 'x'; function Get-ScheduledTask { "
        "[pscustomobject]@{ TaskName = 'com'; TaskPath = '\\'; Actions = @([pscustomobject]@{ ClassId = 1 }) }; "
        f"[pscustomobject]@{{ TaskName = '{name}'; TaskPath = '\\'; "
        f"Actions = @([pscustomobject]@{{ Arguments = '{arguments}' }}) }} }}; "
        "try { Assert-OnlyWriter; 'accepted' } catch { 'refused' }"
    )
    assert proc.stdout.split() == ["accepted" if accepted else "refused"], proc.stderr


@pytest.mark.parametrize("previous", ["<Task/>", ""])
def test_register_task_restores_the_previous_daily_task(previous: str) -> None:
    proc = _run_script_functions(
        "$TaskName = 'x'; function Get-ScheduledTask { [pscustomobject]@{ State = 'Disabled' } }; "
        "function Stop-ScheduledTask { Write-Host 'stopped a writer' }; "
        "function Wait-NoIngestor { Write-Host 'drained'; throw 'still active' }; "
        "function Start-ScheduledTask { Write-Host 'started' }; "
        "function Register-ScheduledTask { param($TaskName, $Xml, [switch]$Force) "
        'Write-Host "put $TaskName $Xml $Force" }; '
        "function Unregister-ScheduledTask { [CmdletBinding(SupportsShouldProcess)] "
        'param($TaskName, $TaskPath) Write-Host "removed $TaskName" }; '
        f"Restore-PreviousTask -Xml '{previous}'"
    )
    lines = proc.stdout.splitlines()
    assert lines[0] == "drained" and lines[1].startswith("STILL ACTIVE: still active"), proc.stderr
    assert lines[2] == ("put x <Task/> True" if previous else "removed x")
    assert ("(state: Disabled)" in proc.stdout) == bool(previous)
    # Nothing is started behind the operator's back; the affected date is named.
    assert not any(line.startswith("start ") for line in lines)
    assert (
        f"PENDING: the capture of {datetime.now(UTC) - timedelta(days=1):%Y-%m-%d}" in proc.stdout
    )
    # The rollback is armed by the replacement itself and covers every later failure.
    script = Path("scripts/register_prospective_task.ps1").read_text(encoding="ascii")
    main_block = script[script.index('$previousTask = ""') :]
    order = ["Export-ScheduledTask", "Register-ScheduledTask `", "$replaced = $true"]
    order += ["Wait-TaskSuccess -Name $TaskName", "} catch {", "Restore-PreviousTask"]
    assert [main_block.index(s) for s in order] == sorted(main_block.index(s) for s in order)


def test_register_task_waits_for_the_new_daily_run() -> None:
    """The result of the run before the replacement is not the new deployment's result."""
    proc = _run_script_functions(
        "$FirstRunTimeoutSec = 3; $old = Get-Date; "
        "function Get-ScheduledTask { [pscustomobject]@{ State = 'Ready' } }; "
        "function Get-ScheduledTaskInfo { [pscustomobject]@{ LastRunTime = $last; LastTaskResult = 0 } }; "
        "foreach ($last in @($old, $old.AddSeconds(5))) { "
        "try { Wait-TaskSuccess -Name 'x' -PreviousRun $old; 'accepted' } catch { 'refused' } }"
    )
    assert proc.stdout.split() == ["refused", "accepted"], proc.stderr


@pytest.mark.parametrize("active", [True, False])
def test_register_task_waits_for_an_orphaned_ingestor(active: bool) -> None:
    line = "python -m evaluation.prospective.binance_ingestor" if active else "python -m other"
    proc = _run_script_functions(
        "$FirstRunTimeoutSec = 1; function Get-CimInstance { "
        f"[pscustomobject]@{{ ProcessId = 1; CommandLine = '{line}' }} }}; "
        "try { Wait-NoIngestor; 'free' } catch { 'busy' }"
    )
    assert proc.stdout.split() == ["busy" if active else "free"], proc.stderr


def test_configured_vault_check_covers_the_real_destinations(tmp_path: Path) -> None:
    target = (("klines_1m",), ["BTCUSDT"], "2025-01-01")
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text("{}\n", encoding="utf-8")
    _check_writable(tmp_path, manifest.name, *target)
    # An endpoint that is not configured is left alone.
    _check_writable(tmp_path, "funding_rate", *target)
    (tmp_path / "funding_rate").unlink()
    assert manifest.read_text(encoding="utf-8") == "{}\n"
    assert not [path for path in tmp_path.rglob("*") if path.is_file() and path != manifest][1:]
    (tmp_path / "klines_1m" / "symbol=ETHUSDT").write_text("", encoding="utf-8")
    with pytest.raises(OSError):
        _check_writable(tmp_path, manifest.name, target[0], ["ETHUSDT"], target[2])
    manifest.chmod(stat.S_IREAD)
    try:
        with pytest.raises(PermissionError):
            _check_writable(tmp_path, manifest.name, *target)
    finally:
        manifest.chmod(stat.S_IWRITE)


@pytest.mark.parametrize("name", [".locks", ".LOCKS", ".locks."])
def test_manifest_cannot_be_the_lock_directory(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="Unsafe manifest_file"):
        ProspectiveIngestor(vault_root=tmp_path, fetcher=_StubFetcher(), manifest_file=name)


@pytest.mark.parametrize("name", ["ingest.lock", "manifest.log"])
def test_any_plain_manifest_name_stays_readable(tmp_path: Path, name: str) -> None:
    fetcher = _StubFetcher(klines=[{"open_time": 1735689600000, "volume": 1.0}])
    ProspectiveIngestor(
        vault_root=tmp_path, fetcher=fetcher, manifest_file=name, endpoints=("klines_1m",)
    ).ingest_date(["BTCUSDT"], "2025-01-01")
    assert json.loads((tmp_path / name).read_text(encoding="utf-8"))["status"] == "OK"


def test_register_task_refuses_redirected_or_foreign_directories(tmp_path: Path) -> None:
    target, link = tmp_path / "target", tmp_path / "link"
    target.mkdir()
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)], check=True)
    # The junction counts wherever it is, also above directories that do not exist yet.
    proc = _run_script_functions(
        f"foreach ($d in @('{target}\\new\\deep', '{link}', '{link}\\new\\deep')) {{ "
        "try { Assert-PlainPath -Path $d; Write-Output 'plain' } catch { Write-Output 'refused' } }; "
        f"foreach ($d in @([Environment]::GetFolderPath('ProgramFiles'), '{target}')) {{ "
        "try { Assert-AdminOnly -Path $d -ErrorAction Stop; Write-Output 'protected' } "
        "catch { Write-Output 'open' } }"
    )
    assert proc.stdout.split() == ["plain", "refused", "refused", "protected", "open"], proc.stderr


def test_http_fetcher_rejects_non_finite_timeout_and_disables_netrc_auth() -> None:
    """m1 + n3: reject NaN/Inf timeout_sec and enforce trust_env=False and auth=None."""
    with pytest.raises(ValueError):
        HttpBinanceFetcher(timeout_sec=float("nan"))
    with pytest.raises(ValueError):
        HttpBinanceFetcher(timeout_sec=float("inf"))

    custom_session = requests.Session()
    custom_session.trust_env = True
    custom_session.auth = ("user", "secret")
    custom_session.headers["X-MBX-APIKEY"] = "leak"
    custom_session.headers["Authorization"] = "Bearer leak"

    fetcher = HttpBinanceFetcher(session=custom_session)
    assert fetcher.session.trust_env is False
    assert fetcher.session.auth is None
    assert "X-MBX-APIKEY" not in fetcher.session.headers
    assert "Authorization" not in fetcher.session.headers


def test_ingestor_rejects_out_of_window_rows_and_dedupes_overlapping_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """m2: reject out-of-window rows and deduplicate overlapping paginated responses."""
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    gib = 1024**3
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: DiskUsage(total=200 * gib, used=50 * gib, free=150 * gib),
    )

    # Out-of-window row must be rejected
    bad_fetcher = _StubFetcher(
        klines=[
            {
                "open_time": 1600000000000,  # 2020-09-13, outside 2025-01-01
                "open": 10000.0,
                "high": 10100.0,
                "low": 9900.0,
                "close": 10050.0,
                "volume": 1.0,
                "close_time": 1600000059999,
            }
        ]
    )
    bad_ingestor = ProspectiveIngestor(vault_root=tmp_path / "bad", fetcher=bad_fetcher)
    with pytest.raises(ValueError, match="Out-of-window"):
        bad_ingestor.ingest_date(["BTCUSDT"], "2025-01-01")

    # Duplicate overlapping rows across pages must be deduplicated
    dup_kline_1 = {
        "open_time": 1735689600000,
        "open": 95000.0,
        "high": 95100.0,
        "low": 94900.0,
        "close": 95050.0,
        "volume": 10.0,
        "close_time": 1735689659999,
    }
    dup_kline_2 = {
        "open_time": 1735689660000,
        "open": 95050.0,
        "high": 95200.0,
        "low": 95000.0,
        "close": 95150.0,
        "volume": 15.0,
        "close_time": 1735689719999,
    }
    dup_fetcher = _StubFetcher(
        klines=[dup_kline_1, dup_kline_2, dup_kline_1, dup_kline_2],
        funding=[
            {"symbol": "BTCUSDT", "fundingTime": 1735689600000, "fundingRate": "0.0001"},
            {"symbol": "BTCUSDT", "fundingTime": 1735689600000, "fundingRate": "0.0001"},
        ],
        oi=[],
    )
    vault = tmp_path / "dedupe"
    ingestor = ProspectiveIngestor(vault_root=vault, fetcher=dup_fetcher)
    ingestor.ingest_date(["BTCUSDT"], "2025-01-01")

    manifest_entries = [
        json.loads(line)
        for line in (vault / "prospective_manifest.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    by_ep = {e["endpoint"]: e for e in manifest_entries}
    assert by_ep["klines_1m"]["row_count"] == 2
    assert by_ep["funding_rate"]["row_count"] == 1
    assert pl.read_parquet(Path(by_ep["klines_1m"]["target_path"])).height == 2


def test_rerun_same_date_preserves_prior_partition_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """m4: rerunning same date writes part-001.parquet without overwriting part-000.parquet."""
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    gib = 1024**3
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: DiskUsage(total=200 * gib, used=50 * gib, free=150 * gib),
    )

    fetcher1 = _StubFetcher(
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
    )
    fetcher2 = _StubFetcher(
        klines=[
            {
                "open_time": 1735689660000,
                "open": 95050.0,
                "high": 95200.0,
                "low": 95000.0,
                "close": 95150.0,
                "volume": 15.0,
                "close_time": 1735689719999,
            }
        ],
    )

    ingestor1 = ProspectiveIngestor(vault_root=tmp_path, fetcher=fetcher1)
    ingestor1.ingest_date(["BTCUSDT"], "2025-01-01")

    part0 = tmp_path / "klines_1m" / "symbol=BTCUSDT" / "date=2025-01-01" / "part-000.parquet"
    assert part0.exists()
    part0_bytes = part0.read_bytes()
    part0_sha = hashlib.sha256(part0_bytes).hexdigest()

    ingestor2 = ProspectiveIngestor(vault_root=tmp_path, fetcher=fetcher2)
    ingestor2.ingest_date(["BTCUSDT"], "2025-01-01")

    part1 = tmp_path / "klines_1m" / "symbol=BTCUSDT" / "date=2025-01-01" / "part-001.parquet"
    assert part1.exists()
    assert part0.read_bytes() == part0_bytes

    manifest_entries = [
        json.loads(line)
        for line in (tmp_path / "prospective_manifest.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line
    ]
    kline_entries = [e for e in manifest_entries if e["endpoint"] == "klines_1m"]
    assert len(kline_entries) == 2
    assert Path(kline_entries[0]["target_path"]) == part0
    assert kline_entries[0]["sha256"] == part0_sha
    assert Path(kline_entries[1]["target_path"]) == part1


def test_concurrent_ingestion_of_one_date_keeps_every_partition(tmp_path: Path) -> None:
    """The first run of a new deployment may overlap the daily task."""
    runs = 4
    barrier = threading.Barrier(runs)

    class _Together(_StubFetcher):
        def fetch_klines_1m(self, symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
            barrier.wait(timeout=30)
            return super().fetch_klines_1m(symbol, start_ms, end_ms)

    def ingest(volume: int) -> None:
        fetcher = _Together(klines=[{"open_time": 1735689600000, "volume": float(volume)}])
        ProspectiveIngestor(
            vault_root=tmp_path, fetcher=fetcher, endpoints=("klines_1m",)
        ).ingest_date(["BTCUSDT"], "2025-01-01")

    with ThreadPoolExecutor(runs) as pool:
        list(pool.map(ingest, range(runs)))
    lines = (tmp_path / "prospective_manifest.jsonl").read_text(encoding="utf-8").splitlines()
    entries = [json.loads(line) for line in lines]
    assert len({entry["target_path"] for entry in entries}) == runs
    for entry in entries:
        data = Path(entry["target_path"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]


@pytest.mark.parametrize("released", [True, False])
def test_publish_waits_for_a_briefly_held_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, released: bool
) -> None:
    replace, calls = os.replace, 0

    def held(source: Path, target: Path) -> None:
        nonlocal calls
        calls += 1
        if calls < 3 or not released:
            raise PermissionError(13, "held by a scanner")
        replace(source, target)

    monkeypatch.setattr("evaluation.prospective.vault_storage.os.replace", held)
    monkeypatch.setattr("evaluation.prospective.vault_storage._PUBLISH_RETRY_SEC", 0.5)
    target = tmp_path / "part-000.parquet"
    if released:
        atomic_write_parquet_to_vault(pl.DataFrame({"a": [1]}), target)
        assert target.exists() and calls == 3
    else:
        with pytest.raises(PermissionError):
            atomic_write_parquet_to_vault(pl.DataFrame({"a": [1]}), target)
        assert list(tmp_path.iterdir()) == []


def test_atomic_write_cleans_tmp_on_keyboard_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """n4: BaseException (KeyboardInterrupt) also cleans up <target>.tmp.<pid>."""
    df = pl.DataFrame({"a": [1, 2]})
    target = tmp_path / "interrupt.parquet"
    expected_tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")

    def _interrupt(file_path: Path, threshold_bytes: int = 512) -> None:
        raise KeyboardInterrupt("simulated ctrl-c")

    monkeypatch.setattr("evaluation.prospective.vault_storage.scan_for_nul_corruption", _interrupt)

    with pytest.raises(KeyboardInterrupt):
        atomic_write_parquet_to_vault(df, target)

    assert not expected_tmp.exists()
    assert not target.exists()


def test_cli_main_enforces_zone_b_and_wires_ledger_capacity_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """M2 + M3 + n2: main() enforces Zone B, wires AppendOnlyLedger, and never drops alerts."""
    override_root = tmp_path / "zones"
    zone_map = load_zone_config(Path("policies/zones.yaml"), override_root=override_root)

    # M2: Zone A vault-root via CLI main() must raise ZoneAccessDeniedError
    with pytest.raises(ZoneAccessDeniedError):
        main(
            [
                "--date",
                "2025-01-01",
                "--symbols",
                "BTCUSDT",
                "--override-root",
                str(override_root),
                "--vault-root",
                str(zone_map[ZoneId.ZONE_A].root / "illegal"),
            ]
        )

    # n2: unknown endpoint in policy config must be rejected
    bad_cfg_path = tmp_path / "bad_policy.yaml"
    bad_cfg_path.write_text(
        'schema_version: "1.0"\n'
        'vault_root: "G:/QuantResearch_ZoneB_Vault"\n'
        'zone: "ZONE_B"\n'
        'binance_fapi_base: "https://fapi.binance.com"\n'
        "endpoints: [klines_1m, unknown_endpoint]\n"
        'manifest_file: "prospective_manifest.jsonl"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unsupported endpoint"):
        main(
            [
                "--date",
                "2025-01-01",
                "--config",
                str(bad_cfg_path),
                "--override-root",
                str(override_root),
            ]
        )

    # M3: main() with low disk space persists VAULT_CAPACITY_ALERT into real Zone B AppendOnlyLedger
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    gib = 1024**3
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: DiskUsage(total=100 * gib, used=90 * gib, free=10 * gib),
    )

    class _MockHttpFetcher(_StubFetcher):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(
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

    monkeypatch.setattr(
        "evaluation.prospective.binance_ingestor.HttpBinanceFetcher",
        _MockHttpFetcher,
    )

    rc = main(
        [
            "--date",
            "2025-01-01",
            "--symbols",
            "BTCUSDT",
            "--override-root",
            str(override_root),
        ]
    )
    assert rc == 0

    ledger = AppendOnlyLedger(zone_map[ZoneId.ZONE_B].ledger_db, ZoneId.ZONE_B)
    ledger.initialize()
    events = ledger.query_events(table="events", filters={"event_type": "VAULT_CAPACITY_ALERT"})
    assert len(events) == 1
    assert events[0]["silo"] == "CR"
    assert events[0]["visibility"] == "ZONE_B"

    # M3: direct library caller with ledger=None emits structured JSON alert to stderr
    direct_vault = tmp_path / "direct_no_ledger"
    direct_ingestor = ProspectiveIngestor(
        vault_root=direct_vault,
        fetcher=_StubFetcher(),
        ledger=None,
        min_free_gb=20.0,
        max_used_pct=85.0,
    )
    direct_ingestor.ingest_date(["BTCUSDT"], "2025-01-01")
    captured = capsys.readouterr()
    assert "VAULT_CAPACITY_ALERT" in captured.err
