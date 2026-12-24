from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import polars as pl
import pytest
import yaml

from adapters.crypto_legacy.bt_bridge import (
    LEGACY_STATS_CALIBRATION,
    build_cost_model,
    check_no_lookahead_and_causality,
    run_legacy_backtest,
    stats_calibration_metadata,
)
from adapters.crypto_legacy.data_bridge import (
    CryptoLegacyDataBridge,
    LowBreadthWarning,
    MissingPartitionError,
)
from adapters.crypto_legacy.exposure_importer import import_legacy_exposures
from adapters.crypto_legacy.o0_inventory import build_o0_inventory
from core.contracts import ZoneId
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.schemas import LedgerEvent

TS = pl.Datetime("ms", "UTC")
EPOCH_2024 = 1704067200000
REPO = Path(__file__).resolve().parents[2]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", str(root), *args],
        check=True,
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"},
    ).stdout.strip()


def _bytecode_snapshot(root: Path) -> list[tuple[str, int, int]]:
    paths = _git(root, "ls-files", "-o", "-i", "--exclude-standard", "--", "src/**/*.pyc")
    return [
        (name, info.st_size, info.st_mtime_ns)
        for name in paths.splitlines()
        for info in [(root / name).stat()]
    ]


@pytest.fixture(scope="module")
def legacy_root() -> Iterator[Path]:
    root = Path.home() / "Desktop" / "crypto_research"
    assert _git(root, "rev-parse", "--short=7", "HEAD") == "59e13d6"
    assert _git(root, "status", "--porcelain") == ""
    baseline = _bytecode_snapshot(root)
    yield root
    assert _git(root, "status", "--porcelain") == ""
    assert _bytecode_snapshot(root) == baseline


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    root.mkdir()
    (root / "DATA_ROOT_ID").write_text("synthetic-crypto\n", encoding="utf-8")
    for year, month, symbol in (
        (2020, 12, "BTCUSDT"),
        (2021, 1, "ETHUSDT"),
        (2021, 12, "ETHUSDT"),
        (2022, 1, "SOLUSDT"),
        (2024, 12, "XRPUSDT"),
    ):
        store = "discovery" if year < 2022 else "is"
        partition = root / store / "kline_1m" / "venue=binance_um" / f"month={year}-{month:02}"
        partition.mkdir(parents=True)
        time = datetime.fromisoformat(f"{year}-{month:02}-01T00:00:00+00:00")
        pl.DataFrame({"ts": [time], "symbol": [symbol], "close": [100.0]}).cast(
            {"ts": TS}
        ).write_parquet(partition / "part.parquet")
    # Complete the 2020/2021 boundary test with a bar at the end of December.
    partition = root / "discovery/kline_1m/venue=binance_um/month=2020-12/part.parquet"
    pl.concat(
        [
            pl.read_parquet(partition),
            pl.DataFrame(
                {
                    "ts": [datetime.fromisoformat("2020-12-31T23:59:00+00:00")],
                    "symbol": ["BTCUSDT"],
                    "close": [100.0],
                }
            ).cast({"ts": TS}),
        ]
    ).write_parquet(partition)
    derived = root / "derived" / "tick_size"
    derived.mkdir(parents=True)
    # The archive prices a symbol it has no snapshot for as null ("unavailable").
    pl.DataFrame({"symbol": ["BTCUSDT", "GONEUSDT"], "tick_bp": [2.0, None]}).write_parquet(
        derived / "tick_bp.parquet"
    )
    return root


def test_zone_a_blocks_2025_or_sealed_access(tmp_path: Path) -> None:
    bridge = CryptoLegacyDataBridge(tmp_path, data_root=tmp_path / "absent")
    with pytest.raises(ZoneAccessDeniedError):
        bridge.load_bars_window(
            "kline_1m",
            "binance_um",
            logical_window="is",
            start_utc="2024-12-31T23:59:59.999Z",
            end_utc="2025-01-01T00:00:00Z",
        )
    with pytest.raises(ZoneAccessDeniedError):
        bridge.get_pit_universe("kline_1m", "binance_um", "2025-01-01", "2024-12-31")
    with pytest.raises(ZoneAccessDeniedError):
        CryptoLegacyDataBridge(tmp_path, data_root=tmp_path / "SeAlEd").load_tick_bp_table()
    with pytest.raises(ZoneAccessDeniedError):
        bridge.load_bars_window(
            "../sealed/bars_1m",
            "binance_um",
            logical_window="is",
            start_utc="2024-12-01",
            end_utc="2024-12-01",
        )


def test_discovery_2020_2021_and_is_2022_2024_window_split(
    legacy_root: Path, data_root: Path
) -> None:
    bridge = CryptoLegacyDataBridge(legacy_root, data_root=data_root)
    with pytest.warns(LowBreadthWarning, match="2020"):
        discovery = bridge.load_bars_window(
            "kline_1m",
            "binance_um",
            logical_window="discovery",
            start_utc="2020-12-31T23:59:00Z",
            end_utc="2021-01-01",
        )
    assert discovery["symbol"].to_list() == ["BTCUSDT", "ETHUSDT"]
    for year, month, symbol in ((2022, 1, "SOLUSDT"), (2024, 12, "XRPUSDT")):
        day = f"{year}-{month:02}-01"
        frame = bridge.load_bars_window(
            "kline_1m",
            "binance_um",
            logical_window="is",
            start_utc=day,
            end_utc=day,
        )
        assert frame["symbol"].to_list() == [symbol]
    with pytest.raises(ValueError, match="is window"):
        bridge.load_bars_window(
            "kline_1m",
            "binance_um",
            logical_window="is",
            start_utc="2021-12-01",
            end_utc="2022-01-01",
        )
    assert bridge.get_pit_universe("kline_1m", "binance_um", "2022-01-01", "2021-12-01") == [
        "ETHUSDT",
        "SOLUSDT",
    ]
    assert bridge.load_tick_bp_table() == {"BTCUSDT": 2.0}


def test_factsheet_primary_cost_is_pessimistic_not_zero_fee() -> None:
    facts = yaml.safe_load((REPO / "src/silos/crypto/factsheet.yaml").read_text(encoding="utf-8"))
    models = facts["cost_models"]
    assert facts["stage_3_primary"] == "perp_taker_pessimistic"
    assert models["perp_taker_pessimistic"]["scenario"] == "perp:stress/robust_1"
    assert models["perp_taker_pessimistic"]["round_trip_fee_bp"] == 10.0
    assert models["perp_taker_pessimistic"]["round_trip_slippage_ticks"] == 2.0
    assert models["perp_zero_fee_info"]["decision_eligible"] is False
    assert facts["campaign_1"]["oos"]["zone_a_allowed"] is False
    backlog = yaml.safe_load((REPO / "policies/silo_backlog.yaml").read_text(encoding="utf-8"))
    assert backlog == {
        "schema_version": "1.0",
        "silos": {
            "CR": {"status": "ACTIVE", "runtime": "own_quant", "primary_clocks": ["UTC"]},
            "WQ": {"status": "ACTIVE", "runtime": "wq_commercial"},
            "KR": {
                "status": "STAGED",
                "runtime": "own_quant",
                "pit_audit_passed": False,
                "external_execution_confirmed": False,
            },
            "US": {"status": "BLOCKED_DATA", "runtime": "own_quant"},
            "FX": {"status": "BLOCKED_DATA", "runtime": "own_quant"},
        },
    }


@pytest.mark.parametrize("scenario", ["MAKER", "maker"])
def test_maker_capability_blocked(tmp_path: Path, scenario: str) -> None:
    with pytest.raises(PolicyViolationError, match="BLOCKED_CAPABILITY"):
        build_cost_model(scenario, {}, tmp_path)


def test_bt_bridge_runs_backtest_with_crypto_research_engine(legacy_root: Path) -> None:
    times = [EPOCH_2024 + i * 60_000 for i in range(4)]
    bars = pl.DataFrame(
        {
            "symbol": ["BTCUSDT"] * 4,
            "ts": times,
            "open": [100.0] * 4,
            "high": [101.0] * 4,
            "low": [99.0] * 4,
            "close": [100.0] * 4,
        }
    ).cast({"ts": TS})
    orders = pl.DataFrame(
        {"symbol": ["BTCUSDT"] * 2, "signal_ts": [times[0], times[1]], "target": [1000.0, 0.0]}
    ).cast({"signal_ts": TS})
    funding = pl.DataFrame({"symbol": ["BTCUSDT"], "ts": [times[2]], "funding_rate": [0.001]}).cast(
        {"ts": TS}
    )
    model = build_cost_model("perp:stress/robust_1", {"BTCUSDT": 2.0}, legacy_root)
    out = run_legacy_backtest(bars, orders, model, funding)
    assert out["fills"]["t_ms"].to_list() == times[1:3]
    assert out["summary"]["pnl_cost"] == pytest.approx(-1.4)
    assert out["summary"]["pnl_funding"] == pytest.approx(-1.0)
    assert out["daily_nav"]["net"].to_list() == pytest.approx([-2.4])
    assert out["skipped"].is_empty()
    assert build_cost_model("spot:stress/robust_1", {"BTCUSDT": 2.0}, legacy_root).fill_bp(
        "BTCUSDT"
    ) == pytest.approx(12.0)

    def signals(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select("ts", "close")

    def fills(frame: pl.DataFrame) -> pl.DataFrame:
        result: pl.DataFrame = run_legacy_backtest(frame, orders, model, funding)["fills"]
        return result

    check_no_lookahead_and_causality(signals, fills, bars, [times[1], times[2]], 60_000)
    with pytest.raises(PolicyViolationError, match="BLOCKED_CAPABILITY"):
        run_legacy_backtest(bars, orders.with_columns(pl.lit("MAKER").alias("order_type")), model)


class RecordingLedger:
    def __init__(self) -> None:
        self.events: dict[str, LedgerEvent] = {}

    def append_event(self, event: LedgerEvent) -> str:
        self.events.setdefault(event.idempotency_key, event)
        return event.event_id

    def query_events(
        self, *, table: str, filters: dict[str, object] | None = None
    ) -> list[dict[str, object]]:
        return [event.model_dump() for event in self.events.values()]


def _registry(root: Path, rows: list[dict[str, object]]) -> None:
    (root / "registry").mkdir(parents=True)
    (root / "registry/runs.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
    )


def test_exposure_importer_records_legacy_runs_and_ag_history(tmp_path: Path) -> None:
    legacy, ag = tmp_path / "legacy", tmp_path / "ag"
    run = {
        "event": "run",
        "run_id": "main-1",
        "family": "carry",
        "symbols": ["BTCUSDT"],
        "start": "2022-01-01",
        "end": "2024-12-31",
        "logged_at": "2026-12-09T16:36:50.755+00:00",
    }
    _registry(
        legacy,
        [
            {**run, "status": "started"},
            {"event": "run", "run_id": "main-1", "status": "ok"},
            {**run, "run_id": "oos", "end": "2025-01-01"},
            {**run, "run_id": "sealed", "spec": "research/sealed/spec.yaml"},
        ],
    )
    _registry(ag, [{**run, "run_id": "ag-1", "family": "basis"}])
    _git(ag, "init")
    _git(
        ag,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--allow-empty",
        "-m",
        "docs(explore): log E-AG-27 Cycle 39 ag_oi_blowoff audit",
    )
    ledger = RecordingLedger()
    exposures = import_legacy_exposures(legacy, ag, ledger)
    assert len(exposures) == len(ledger.events) == 3
    assert all(event.source == "LEGACY_IMPORT" for event in exposures)
    assert exposures[0].evidence_scope["symbols"] == ["BTCUSDT"]
    assert exposures[0].evidence_scope["family"] == "carry"
    assert exposures[0].evidence_scope["end"] == "2024-12-31"
    assert exposures[0].exposed_at == "2026-12-09T16:36:50.755000Z"
    assert any(event.evidence_scope.get("cycle") == 39 for event in exposures)
    assert import_legacy_exposures(legacy, ag, ledger) == exposures
    assert len(ledger.events) == 3


def test_logical_perp_names_resolve_to_the_archive_layout(
    legacy_root: Path, data_root: Path
) -> None:
    """The controller, panels and mandate say ``bars_1m``/``perp``; the archive does not."""
    partition = data_root / "is/funding/venue=binance_um/month=2022-01"
    partition.mkdir(parents=True)
    pl.DataFrame(
        {
            "ts": [datetime.fromisoformat("2022-01-01T00:00:00+00:00")],
            "symbol": ["SOLUSDT"],
            "funding_rate": [0.0001],
        }
    ).cast({"ts": TS}).write_parquet(partition / "part.parquet")
    bridge = CryptoLegacyDataBridge(legacy_root, data_root=data_root)

    def load(dataset: str, venue: str) -> pl.DataFrame:
        return bridge.load_bars_window(
            dataset, venue, logical_window="is", start_utc="2022-01-01", end_utc="2022-01-01"
        )

    assert load("bars_1m", "perp").equals(load("kline_1m", "binance_um"))
    assert load("funding", "perp")["funding_rate"].to_list() == [0.0001]
    assert bridge.get_pit_universe("bars_1m", "perp", "2022-01-01", "2022-01-01") == ["SOLUSDT"]
    # Only the declared pairs are translated: another market never falls back to perp data.
    with pytest.raises(FileNotFoundError):
        load("bars_1m", "spot")


@pytest.mark.parametrize("method", ["fama_macbeth", "ecm", "event_bootstrap", "panel_bootstrap"])
def test_uncalibrated_stats_warning(method: str) -> None:
    assert LEGACY_STATS_CALIBRATION[method] is False
    warning = stats_calibration_metadata(method)["uncalibrated_warning"]
    assert isinstance(warning, str) and method in warning
    assert "uncalibrated_warning" not in stats_calibration_metadata("holm")


def test_alpha_unseal_rejected_even_if_value_is_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bridge = CryptoLegacyDataBridge(tmp_path, data_root=tmp_path)
    monkeypatch.setenv("ALPHA_UNSEAL", "")
    with pytest.raises(ZoneAccessDeniedError, match="ALPHA_UNSEAL"):
        bridge.load_tick_bp_table()
    with pytest.raises(ZoneAccessDeniedError, match="ALPHA_UNSEAL"):
        build_o0_inventory(tmp_path, tmp_path)


def test_missing_ag_root_warns_and_main_import_continues(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _registry(tmp_path, [{"event": "run", "run_id": "one", "family": "carry"}])
    (event,) = import_legacy_exposures(tmp_path, tmp_path / "missing", RecordingLedger())
    assert event.evidence_scope["run_id"] == "one"
    assert event.evidence_warnings
    assert "crypto_research_ag" in caplog.text


def test_o0_inventory_only_records_approved_partitions(legacy_root: Path, data_root: Path) -> None:
    outside = data_root / "is/kline_1m/venue=binance_um/month=2025-01"
    outside.mkdir()
    (outside / "part.parquet").write_text("out of scope", encoding="utf-8")
    manifest = build_o0_inventory(legacy_root, data_root)
    assert manifest.zone is ZoneId.ZONE_A
    assert manifest.data_version == "synthetic-crypto"
    assert any("2020" in entry and "low_breadth_warning" in entry for entry in manifest.lineage)
    assert any("BTCST" in entry and "JUP" in entry for entry in manifest.lineage)
    assert any("symbol" in entry and "ts" in entry for entry in manifest.lineage)
    assert len(manifest.artifact_refs) == 5
    assert all("2025" not in ref for ref in manifest.artifact_refs)


def test_a_missing_month_is_told_from_a_missing_archive(legacy_root: Path, data_root: Path) -> None:
    def load(root: Path) -> pl.DataFrame:
        return CryptoLegacyDataBridge(legacy_root, data_root=root).load_bars_window(
            "kline_1m",
            "binance_um",
            logical_window="is",
            start_utc="2022-01-01",
            end_utc="2022-03-01",
        )

    with pytest.raises(MissingPartitionError, match=r"for 2 of 3 months, first month=2022-02"):
        load(data_root)
    (data_root / "DATA_ROOT_ID").unlink()
    with pytest.raises(FileNotFoundError) as raised:
        load(data_root)
    assert not isinstance(raised.value, MissingPartitionError)
