from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import polars as pl
import pytest
import yaml

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge, SealedAccessError
from core.budget import BudgetManager
from core.contracts import SiloId, ZoneId
from core.exceptions import BudgetExceededError, LookaheadViolationError, PolicyViolationError
from core.schemas import EDARequest, ResearchMandate
from registry.ledger import AppendOnlyLedger
from research.observation import (
    BoundedEDARunner,
    EDABoundExceededError,
    compare_relationship,
    extract_state,
    run_fixed_monitoring,
    scan_response,
)
from research.observation.fixed_panels import _policy, _split_by_symbol

ROOT = Path(__file__).resolve().parents[2]
LEGACY = Path.home() / "Desktop" / "crypto_research"
START, END = "2021-01-01", "2021-01-02"
DATASET = "bars_1m"


@pytest.fixture
def bridge(tmp_path: Path) -> CryptoLegacyDataBridge:
    data_root = tmp_path / "market"
    partition = data_root / "discovery" / "kline_1m" / "venue=binance_um" / "month=2021-01"
    partition.mkdir(parents=True)
    (data_root / "DATA_ROOT_ID").write_text("test-market-v1", encoding="utf-8")
    rows = []
    for number, symbol in enumerate(("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT")):
        for bar in range(360):
            minute = bar * 5
            ts = datetime(2021, 1, 1 + minute // 1440, minute // 60 % 24, minute % 60, tzinfo=UTC)
            price = 100 + number * 10 + (bar % (7 + number)) ** 2 / 10
            rows.append((ts, symbol, price, price + 2, price - 1, 50 + bar % 11, 0.001))
    bars = pl.DataFrame(
        rows,
        schema=["ts", "symbol", "close", "high", "low", "volume", "funding_rate"],
        orient="row",
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))
    bars.write_parquet(partition / "part.parquet")
    ticks = data_root / "derived" / "tick_size"
    ticks.mkdir(parents=True)
    pl.DataFrame(
        {"symbol": ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"], "tick_bp": [0.1, 0.2, 0.3, 0.4]}
    ).write_parquet(ticks / "tick_bp.parquet")
    return CryptoLegacyDataBridge(LEGACY, data_root=data_root)


@pytest.fixture
def ledger(tmp_path: Path) -> AppendOnlyLedger:
    result = AppendOnlyLedger(tmp_path / "ledger.sqlite", ZoneId.ZONE_A)
    result.initialize()
    return result


@pytest.fixture
def budget(tmp_path: Path, ledger: AppendOnlyLedger) -> BudgetManager:
    return BudgetManager(
        tmp_path / "budget.sqlite", ROOT / "policies" / "budget_defaults.yaml", ledger
    )


@pytest.fixture
def mandate() -> ResearchMandate:
    return ResearchMandate(
        mandate_id="mandate",
        campaign_id="campaign",
        silo=SiloId.CR,
        zone=ZoneId.ZONE_A,
        objective="Understand joint behavior",
        policy_version="v1",
        allowed_dataset_ids=[DATASET],
        allowed_windows=[{"start": START, "end": END, "zone_label": "DISCOVERY"}],
    )


def request(variant: int = 0) -> EDARequest:
    return EDARequest(
        eda_request_id=f"request-{variant}",
        question_id="question",
        research_question="Does volume affect the next close?",
        dataset_ids=[DATASET],
        window={"start": START, "end": END, "zone_label": "DISCOVERY"},
        time_alignment={"event_ms": 1, "available_ms": 2, "decision_ms": 2, "execution_ms": 3},
        operation="scan_response",
        variables=["volume", "close"],
        conditions=[f"volume > {50 + variant}"],
        statistic="mean_return",
        expected_direction="positive",
        competing_result="zero",
        expected_evaluated_cells=1,
        information_value="Select a question",
    )


def assert_rejection(ledger: AppendOnlyLedger, status: str = "REJECTED") -> None:
    for table in ("eda_requests", "eda_queries", "trials"):
        row = ledger.query_events(table=table)[-1]
        payload = json.loads(row["payload_json"])
        assert payload["rejection_reason"]
        assert payload["status"] == status


def test_fixed_panels_run_and_record_evaluated_visible_cells(
    bridge: CryptoLegacyDataBridge,
    ledger: AppendOnlyLedger,
) -> None:
    policy = ROOT / "policies" / "observation_panels.yaml"
    records = run_fixed_monitoring(bridge, policy, start_utc=START, end_utc=END, ledger=ledger)
    assert records == run_fixed_monitoring(
        bridge, policy, start_utc=START, end_utc=END, ledger=ledger
    )
    assert len(records) == 10
    assert sum(record.evaluated_cells for record in records) > len(records)
    assert all(row.evaluated_cells >= row.visible_cells for row in records)
    assert all(row.selection_rule == "top_k_abs_z(3)" for row in records)
    assert all(row.visible_cells <= 3 for row in records)
    missing = [row for row in records if row.payload["status"] == "DATA_UNAVAILABLE_IN_PERIOD"]
    assert {row.panel_id for row in missing} == {"P5_funding_oi_extreme", "P10_listing_delisting"}
    assert all(row.z_score is None and not row.is_notable for row in missing)
    cost_panel = next(row for row in records if row.panel_id.startswith("P8"))
    assert cost_panel.payload["soft_diagnostic_only"]
    assert cost_panel.payload["notable_cells"][0]["metrics"]["p75_over_cost"] > 0
    queries = ledger.query_events(table="eda_queries")
    assert len(queries) == 10
    assert all(
        json.loads(row["payload_json"])["selection_rule"] == "top_k_abs_z(3)" for row in queries
    )
    for row in ledger.query_events(table="exposures"):
        scope = json.loads(row["evidence_scope_json"])
        assert scope["month_bucket"] == "2021-01"
        assert scope["zone"] == "ZONE_A"
        assert scope["dataset_version"] and scope["instrument_set_hash"]
    with pytest.raises(SealedAccessError):
        run_fixed_monitoring(bridge, policy, start_utc=START, end_utc="2025-01-01", ledger=ledger)


def test_exploratory_eda_outside_panel_succeeds_within_window(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    mandate: ResearchMandate,
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    assert runner.validate_request(request(), mandate=mandate, current_question_attempts=0)[0]
    assert ledger.query_events(table="eda_requests") == []
    result = runner.execute_request(request(), mandate=mandate, current_question_attempts=0)
    assert result["statistic"] == "mean_return"
    assert result["sample_count"] > 0
    assert len(ledger.query_events(table="exposures")) == 1
    assert ledger.query_events(table="eda_queries")[0]["evaluated_cells"] == 1


@pytest.mark.parametrize("end", ["2021-01-03", "2025-01-01"])
def test_eda_outside_mandate_window_or_2025_rejected_and_logged(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    mandate: ResearchMandate,
    end: str,
) -> None:
    req = request().model_copy(
        update={"window": {"start": START, "end": end, "zone_label": "DISCOVERY"}}
    )
    with pytest.raises((PolicyViolationError, LookaheadViolationError)):
        BoundedEDARunner(bridge, budget, ledger).execute_request(
            req,
            mandate=mandate,
            current_question_attempts=0,
        )
    assert_rejection(ledger)
    row = ledger.query_events(table="exposures")[0]
    assert json.loads(row["evidence_scope_json"])["data_accessed"] is False


def test_eda_stops_at_max_3_per_question(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    mandate: ResearchMandate,
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    for attempt in range(3):
        runner.execute_request(request(attempt), mandate=mandate, current_question_attempts=attempt)
    with pytest.raises(EDABoundExceededError):
        runner.execute_request(request(3), mandate=mandate, current_question_attempts=3)
    assert_rejection(ledger)
    with pytest.raises(EDABoundExceededError):
        runner.execute_request(request(4), mandate=mandate, current_question_attempts=0)


def test_interaction_claim_outputs_2x2_contrast_and_4_baselines() -> None:
    bars = pl.DataFrame(
        {
            "x": [False, True, False, True, False],
            "z": [False, False, True, True, False],
            "close": [999, 1, 3, 5, 12],
        },
    )
    result = scan_response(bars, target_col="close", horizon_bars=1, is_interaction_claim=True)
    assert result["delta_interaction"] == 5.0
    assert result["baselines"] == {"No Signal": 1.0, "X-only": 3.0, "Z-only": 5.0, "X|Z": 12.0}


def test_response_is_shifted_within_instrument_only() -> None:
    bars = pl.DataFrame({"symbol": ["A", "B", "A", "B"], "ts": [0, 0, 1, 1], "close": [1, 2, 5, 8]})
    result = scan_response(bars, target_col="close", horizon_bars=1)
    assert result["sample_count"] == 2
    assert result["mean_return"] == 6.5
    with pytest.raises(ValueError):
        scan_response(bars, target_col="close", horizon_bars=True)
    with pytest.raises(ValueError):
        compare_relationship(bars, bars, window_bars=2, max_lag=True)


def test_percentile_state_matches_prefix_and_requires_available_data() -> None:
    bars = pl.DataFrame(
        {"ts": [1, 2, 3, 4], "available_ms": [2, 3, 4, 5], "volume": [1, 3, 2, 100]}
    )
    state = extract_state(bars, variable="volume", conditions=["volume >= percentile(75)"])
    assert state["state"].to_list() == [True, True, False, True]
    prefix = extract_state(bars.head(3), variable="volume", conditions=[">= p75"])
    assert prefix["state"].equals(state.head(3)["state"])
    with pytest.raises(LookaheadViolationError):
        extract_state(
            bars.with_columns(pl.col("ts").alias("decision_ms")),
            variable="volume",
            conditions=["is_not_null"],
        )


def test_relationship_lag_uses_past_b_on_its_availability_clock() -> None:
    left = pl.DataFrame({"ts": [2, 3, 4, 5], "close": [1, 3, 2, 4]})
    right = pl.DataFrame({"ts": [0, 1, 2, 3], "available_ms": [1, 2, 3, 4], "close": [1, 3, 2, 4]})
    result = compare_relationship(left, right, window_bars=3, max_lag=1)
    assert result["rolling_correlations"][1][-2:] == pytest.approx([1.0, 1.0])
    assert result["correlations"][0] != pytest.approx(1.0)


@pytest.mark.parametrize(
    "condition", ["volume > 0; DROP TABLE observations", "close > __import__('os')"]
)
def test_unsafe_conditions_rejected_and_logged(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    mandate: ResearchMandate,
    condition: str,
) -> None:
    with pytest.raises(PolicyViolationError):
        extract_state(
            pl.DataFrame({"volume": [1], "close": [2]}), variable="volume", conditions=[condition]
        )
    with pytest.raises(PolicyViolationError):
        BoundedEDARunner(bridge, budget, ledger).execute_request(
            request().model_copy(update={"conditions": [condition]}),
            mandate=mandate,
            current_question_attempts=0,
        )
    assert_rejection(ledger)


def test_bound_errors_and_runtime_failure_are_logged(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    mandate: ResearchMandate,
) -> None:
    budget.init_campaign_limits(mandate.campaign_id, {"eda_cells": 2})
    runner = BoundedEDARunner(bridge, budget, ledger)
    with pytest.raises(LookaheadViolationError):
        runner.execute_request(
            request().model_copy(
                update={
                    "time_alignment": {
                        "event_ms": True,
                        "available_ms": 2,
                        "decision_ms": 3,
                        "execution_ms": 4,
                    }
                }
            ),
            mandate=mandate,
            current_question_attempts=0,
        )
    assert_rejection(ledger)
    oversized = request(1).model_copy(update={"expected_evaluated_cells": 2})
    assert not runner.validate_request(oversized, mandate=mandate, current_question_attempts=1)[0]
    assert_rejection(ledger)
    with pytest.raises(BudgetExceededError):
        runner.execute_request(oversized, mandate=mandate, current_question_attempts=1)
    assert_rejection(ledger)
    with pytest.raises(PolicyViolationError):
        runner.execute_request(
            request(2).model_copy(
                update={
                    "variables": ["open_interest", "close"],
                    "conditions": [],
                    "question_id": "missing-data",
                }
            ),
            mandate=mandate,
            current_question_attempts=0,
        )
    assert_rejection(ledger, "FAILED")
    scope = json.loads(ledger.query_events(table="exposures")[-1]["evidence_scope_json"])
    assert scope["month_bucket"] == "2021-01"


CANONICAL_WINDOWS: list[dict[str, Any]] = [
    {
        "window": "discovery",
        "start_utc": "2020-01-01T00:00:00Z",
        "end_utc": "2021-12-31T23:59:59.999Z",
        "warning_tags": ["LOW_BREADTH_2020"],
    },
    {
        "window": "is",
        "start_utc": "2022-01-01T00:00:00Z",
        "end_utc": "2024-12-31T23:59:59.999Z",
        "warning_tags": [],
    },
]


def canonical_mandate(windows: list[dict[str, Any]] | None = None) -> ResearchMandate:
    return ResearchMandate(
        mandate_id="mandate",
        campaign_id="campaign",
        silo=SiloId.CR,
        zone=ZoneId.ZONE_A,
        objective="Understand joint behavior",
        policy_version="v1",
        allowed_dataset_ids=[DATASET],
        allowed_windows=CANONICAL_WINDOWS if windows is None else windows,
    )


def windowed(window: dict[str, Any]) -> EDARequest:
    return request().model_copy(update={"window": window})


@pytest.mark.parametrize(
    "window",
    [
        {"start": "2020-01-01", "end": "2021-12-31", "zone_label": "DISCOVERY"},
        {"start": START, "end": END, "zone_label": "DISCOVERY"},
        {
            "start_utc": "2021-01-01T00:00:00Z",
            "end_utc": "2021-01-02T23:59:59.999Z",
            "zone_label": "DISCOVERY",
        },
        {
            "start": "2021-01-01",
            "start_utc": "2021-01-01T00:00:00Z",
            "end": "2021-01-02",
            "end_utc": "2021-01-02T23:59:59.999Z",
            "zone_label": "DISCOVERY",
        },
        {"start": "2022-01-01", "end": "2024-12-31", "zone_label": "ADAPTIVE_DEV"},
        {
            "start_utc": "2023-03-01T00:00:00Z",
            "end_utc": "2023-06-30T12:00:00.000Z",
            "zone_label": "ADAPTIVE_DEV",
        },
    ],
)
def test_canonical_utc_mandate_windows_accept_matching_zone_requests(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    window: dict[str, Any],
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    assert runner.validate_request(
        windowed(window), mandate=canonical_mandate(), current_question_attempts=0
    ) == (True, "")
    assert ledger.query_events(table="eda_requests") == []


@pytest.mark.parametrize(
    "window",
    [
        {"start": "2022-01-01", "end": "2022-02-01", "zone_label": "DISCOVERY"},
        {"start": "2021-12-01", "end": "2022-01-01", "zone_label": "DISCOVERY"},
        {"start": "2021-01-01", "end": "2021-02-01", "zone_label": "ADAPTIVE_DEV"},
        {"start": "2021-12-31", "end": "2022-01-31", "zone_label": "ADAPTIVE_DEV"},
        {"start": "2024-12-01", "end": "2025-01-01", "zone_label": "ADAPTIVE_DEV"},
        {
            "start_utc": "2025-01-01T00:00:00Z",
            "end_utc": "2025-02-01T00:00:00Z",
            "zone_label": "RECENT_OBS",
        },
        {"start": "2019-12-31", "end": "2020-01-31", "zone_label": "DISCOVERY"},
        {"start": "2021-01-01", "end": "2021-02-01", "zone_label": "RECENT_OBS"},
    ],
)
def test_canonical_utc_mandate_windows_reject_wrong_zone_or_cutoff(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    window: dict[str, Any],
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    valid, reason = runner.validate_request(
        windowed(window), mandate=canonical_mandate(), current_question_attempts=0
    )
    assert not valid and reason
    assert_rejection(ledger)


@pytest.mark.parametrize(
    "window",
    [
        {"start": "2021-01-01", "start_utc": "2021-01-02T00:00:00Z", "end": END},
        {"start": START, "end": "2021-01-02", "end_utc": "2021-01-03T00:00:00Z"},
        {"start": START, "start_utc": "not-a-date", "end": END},
        {"start": START, "end": END, "end_utc": 7},
        {"start": START},
        {"end": END},
        {"start": "", "end": END},
        {"start_utc": "2021-01-01T00:00:00+09:00", "end": END},
        {"start": None, "start_utc": None, "end": END},
    ],
)
def test_conflicting_malformed_or_missing_request_endpoints_fail_closed(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    window: dict[str, Any],
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    valid, reason = runner.validate_request(
        windowed({**window, "zone_label": "DISCOVERY"}),
        mandate=canonical_mandate(),
        current_question_attempts=0,
    )
    assert not valid and reason
    assert_rejection(ledger)


@pytest.mark.parametrize(
    "mandate_window",
    [
        {
            "window": "discovery",
            "start": "2020-01-01",
            "start_utc": "2020-06-01T00:00:00Z",
            "end_utc": "2021-12-31T23:59:59.999Z",
        },
        {
            "window": "discovery",
            "start_utc": "2020-01-01T00:00:00Z",
            "end": "2021-06-30",
            "end_utc": "2021-12-31T23:59:59.999Z",
        },
        {"window": "discovery", "start_utc": "2020-01-01T00:00:00Z"},
        {"window": "discovery", "start_utc": "garbage", "end_utc": "2021-12-31T23:59:59.999Z"},
    ],
)
def test_conflicting_or_malformed_mandate_endpoints_fail_closed(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    mandate_window: dict[str, Any],
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    valid, reason = runner.validate_request(
        request(), mandate=canonical_mandate([mandate_window]), current_question_attempts=0
    )
    assert not valid and reason
    assert_rejection(ledger)


def test_equivalent_mandate_aliases_are_accepted(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
) -> None:
    window: dict[str, Any] = {
        "window": "discovery",
        "start": "2020-01-01",
        "start_utc": "2020-01-01T00:00:00Z",
        "end": "2021-12-31",
        "end_utc": "2021-12-31T23:59:59.999Z",
    }
    runner = BoundedEDARunner(bridge, budget, ledger)
    assert runner.validate_request(
        request(), mandate=canonical_mandate([window]), current_question_attempts=0
    ) == (True, "")


@pytest.mark.parametrize(
    ("label", "zone", "start", "end"),
    [
        ("DISCOVERY", "DISCOVERY", START, END),
        (" Discovery ", "DISCOVERY", START, END),
        ("IS", "ADAPTIVE_DEV", "2022-02-01", "2022-03-01"),
    ],
)
def test_window_label_maps_only_to_its_zone(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    label: str,
    zone: str,
    start: str,
    end: str,
) -> None:
    broad: dict[str, Any] = {
        "window": label,
        "start_utc": "2020-01-01T00:00:00Z",
        "end_utc": "2024-12-31T23:59:59.999Z",
    }
    runner = BoundedEDARunner(bridge, budget, ledger)
    mandate = canonical_mandate([broad])
    assert runner.validate_request(
        windowed({"start": start, "end": end, "zone_label": zone}),
        mandate=mandate,
        current_question_attempts=0,
    ) == (True, "")
    other_zone = "ADAPTIVE_DEV" if zone == "DISCOVERY" else "DISCOVERY"
    other_start, other_end = ("2022-02-01", "2022-03-01") if zone == "DISCOVERY" else (START, END)
    valid, _ = runner.validate_request(
        windowed({"start": other_start, "end": other_end, "zone_label": other_zone}),
        mandate=mandate,
        current_question_attempts=0,
    )
    assert not valid
    valid, _ = runner.validate_request(
        windowed({"start": START, "end": END, "zone_label": "RECENT_OBS"}),
        mandate=mandate,
        current_question_attempts=0,
    )
    assert not valid


@pytest.mark.parametrize("label", ["oos", "OOS", "recent", "", "discovery_2"])
def test_unknown_window_label_never_matches(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    label: str,
) -> None:
    broad: dict[str, Any] = {
        "window": label,
        "start_utc": "2020-01-01T00:00:00Z",
        "end_utc": "2024-12-31T23:59:59.999Z",
    }
    runner = BoundedEDARunner(bridge, budget, ledger)
    for zone, start, end in (
        ("DISCOVERY", START, END),
        ("ADAPTIVE_DEV", "2022-02-01", "2022-03-01"),
        ("RECENT_OBS", START, END),
    ):
        valid, reason = runner.validate_request(
            windowed({"start": start, "end": end, "zone_label": zone}),
            mandate=canonical_mandate([broad]),
            current_question_attempts=0,
        )
        assert not valid and reason


def test_explicit_zone_label_overrides_window_label(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
) -> None:
    window: dict[str, Any] = {
        "window": "is",
        "zone_label": "DISCOVERY",
        "start_utc": "2020-01-01T00:00:00Z",
        "end_utc": "2021-12-31T23:59:59.999Z",
    }
    runner = BoundedEDARunner(bridge, budget, ledger)
    assert runner.validate_request(
        request(), mandate=canonical_mandate([window]), current_question_attempts=0
    ) == (True, "")


def test_registered_mandate_yaml_windows_accept_campaign_requests(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
) -> None:
    text = (ROOT / "policies" / "mandates" / "crypto_evrl_lite_c1.yaml").read_text(encoding="utf-8")
    windows = yaml.safe_load(text)["mandate"]["allowed_windows"]
    assert [window["window"] for window in windows] == ["discovery", "is"]
    runner = BoundedEDARunner(bridge, budget, ledger)
    assert runner.validate_request(
        request(), mandate=canonical_mandate(windows), current_question_attempts=0
    ) == (True, "")


DISCOVERY_ENTRY: dict[str, Any] = CANONICAL_WINDOWS[0]
IS_END_UTC = "2024-12-31T23:59:59.999Z"

MALFORMED_ENTRIES: dict[str, dict[str, Any]] = {
    "malformed_timestamp": {"window": "is", "start_utc": "malformed", "end_utc": IS_END_UTC},
    "missing_endpoint": {"window": "is", "start_utc": "2022-01-01T00:00:00Z"},
    "conflicting_alias": {
        "window": "is",
        "start": "2022-02-01",
        "start_utc": "2022-01-01T00:00:00Z",
        "end_utc": IS_END_UTC,
    },
    "null_alias": {
        "window": "is",
        "start": None,
        "start_utc": "2022-01-01T00:00:00Z",
        "end_utc": IS_END_UTC,
    },
    "inverted_interval": {
        "window": "is",
        "start_utc": IS_END_UTC,
        "end_utc": "2022-01-01T00:00:00Z",
    },
    "unknown_label": {
        "window": "oos",
        "start_utc": "2025-01-01T00:00:00Z",
        "end_utc": "2025-12-31T23:59:59.999Z",
    },
    "non_string_label": {
        "window": 7,
        "start_utc": "2022-01-01T00:00:00Z",
        "end_utc": IS_END_UTC,
    },
    "unknown_zone_label": {
        "zone_label": "LIVE",
        "start_utc": "2022-01-01T00:00:00Z",
        "end_utc": IS_END_UTC,
    },
    "non_string_zone_label": {
        "zone_label": None,
        "start_utc": "2022-01-01T00:00:00Z",
        "end_utc": IS_END_UTC,
    },
}


def assert_no_eda_reservations(ledger: AppendOnlyLedger, budget_db: Path) -> None:
    assert ledger.query_events(table="budget_reservations") == []
    with sqlite3.connect(budget_db) as connection:
        count = connection.execute("SELECT COUNT(*) FROM budget_reservations").fetchone()[0]
    assert count == 0


def assert_audited_rejection_everywhere(
    runner: BoundedEDARunner,
    req: EDARequest,
    mandate: ResearchMandate,
    ledger: AppendOnlyLedger,
    budget_db: Path,
) -> None:
    valid, reason = runner.validate_request(req, mandate=mandate, current_question_attempts=0)
    assert not valid and reason
    assert_rejection(ledger)
    with pytest.raises(PolicyViolationError):
        runner.execute_request(req, mandate=mandate, current_question_attempts=0)
    assert_rejection(ledger)
    for table in ("eda_requests", "eda_queries"):
        assert all(row["status"] == "REJECTED" for row in ledger.query_events(table=table))
    queries = ledger.query_events(table="eda_queries")
    assert queries and all(row["evaluated_cells"] == 0 for row in queries)
    exposures = ledger.query_events(table="exposures")
    assert exposures
    for row in exposures:
        assert json.loads(row["evidence_scope_json"])["data_accessed"] is False
    assert_no_eda_reservations(ledger, budget_db)


@pytest.mark.parametrize("bad_first", [True, False], ids=["bad_first", "bad_trailing"])
@pytest.mark.parametrize("kind", sorted(MALFORMED_ENTRIES))
def test_every_mandate_entry_is_validated_regardless_of_order(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    tmp_path: Path,
    kind: str,
    bad_first: bool,
) -> None:
    bad = MALFORMED_ENTRIES[kind]
    windows = [bad, DISCOVERY_ENTRY] if bad_first else [DISCOVERY_ENTRY, bad]
    runner = BoundedEDARunner(bridge, budget, ledger)
    assert_audited_rejection_everywhere(
        runner,
        request().model_copy(update={"question_id": f"{kind}-{bad_first}"}),
        canonical_mandate(windows),
        ledger,
        tmp_path / "budget.sqlite",
    )


NULL_ALIAS_REQUESTS: list[dict[str, Any]] = [
    {"start": START, "start_utc": None, "end": END},
    {"start": None, "start_utc": "2021-01-01T00:00:00Z", "end": END},
    {"start": START, "end": END, "end_utc": None},
    {"start": START, "end": None, "end_utc": "2021-01-02T23:59:59.999Z"},
]


@pytest.mark.parametrize("window", NULL_ALIAS_REQUESTS)
def test_explicit_null_request_alias_is_rejected(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    tmp_path: Path,
    window: dict[str, Any],
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    assert_audited_rejection_everywhere(
        runner,
        windowed({**window, "zone_label": "DISCOVERY"}),
        canonical_mandate(),
        ledger,
        tmp_path / "budget.sqlite",
    )


NULL_ALIAS_MANDATES: list[dict[str, Any]] = [
    {
        "window": "discovery",
        "start": "2020-01-01",
        "start_utc": None,
        "end_utc": "2021-12-31T23:59:59.999Z",
    },
    {
        "window": "discovery",
        "start": None,
        "start_utc": "2020-01-01T00:00:00Z",
        "end_utc": "2021-12-31T23:59:59.999Z",
    },
    {
        "window": "discovery",
        "start_utc": "2020-01-01T00:00:00Z",
        "end": "2021-12-31",
        "end_utc": None,
    },
    {
        "window": "discovery",
        "start_utc": "2020-01-01T00:00:00Z",
        "end": None,
        "end_utc": "2021-12-31T23:59:59.999Z",
    },
]


@pytest.mark.parametrize("mandate_window", NULL_ALIAS_MANDATES)
def test_explicit_null_mandate_alias_is_rejected(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    tmp_path: Path,
    mandate_window: dict[str, Any],
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    assert_audited_rejection_everywhere(
        runner,
        request(),
        canonical_mandate([mandate_window]),
        ledger,
        tmp_path / "budget.sqlite",
    )


def test_all_valid_entries_still_grant_access_in_either_order(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    for windows in (CANONICAL_WINDOWS, list(reversed(CANONICAL_WINDOWS))):
        assert runner.validate_request(
            request(), mandate=canonical_mandate(windows), current_question_attempts=0
        ) == (True, "")
    result = runner.execute_request(
        request(), mandate=canonical_mandate(), current_question_attempts=0
    )
    assert result["sample_count"] > 0


DISCOVERY_END_UTC = "2021-01-02T23:59:59.999Z"
MIDNIGHT_UTC = "2021-01-01T00:00:00Z"
DISCOVERY_REQUEST = {"zone_label": "DISCOVERY", "start": START, "end": END}
DISCOVERY_MANDATE = {"window": "discovery", "end_utc": DISCOVERY_END_UTC}
IS_PRECISION_LOSS = {
    "window": "is",
    "start": "2022-01-01",
    "start_utc": "2022-01-01T00:00:00.0000001Z",
    "end_utc": IS_END_UTC,
}
SUBMICROSECOND_START = "2021-01-01T00:00:00.0000001Z"
FRACTIONAL_UTC_OFFSETS = ["-00:00:00.900", "+00:00:00.1", "-00:00:00,900"]


def assert_single_timestamp_rejection(ledger: AppendOnlyLedger, budget_db: Path) -> None:
    for table in ("eda_requests", "eda_queries", "trials", "exposures"):
        assert len(ledger.query_events(table=table)) == 1
    assert_rejection(ledger)
    query = ledger.query_events(table="eda_queries")[0]
    assert query["status"] == "REJECTED"
    assert query["evaluated_cells"] == json.loads(query["payload_json"])["visible_cells"] == 0
    exposure = ledger.query_events(table="exposures")[0]
    payload = json.loads(exposure["payload_json"])
    assert payload["status"] == "REJECTED" and payload["rejection_reason"]
    assert payload["evaluated_cells"] == payload["visible_cells"] == 0
    assert json.loads(exposure["evidence_scope_json"])["data_accessed"] is False
    assert_no_eda_reservations(ledger, budget_db)


@pytest.mark.parametrize(
    ("window", "allowed_windows"),
    [
        pytest.param(
            DISCOVERY_REQUEST,
            [{**DISCOVERY_MANDATE, "start_utc": SUBMICROSECOND_START}],
            id="single-mandate-start",
        ),
        pytest.param(
            DISCOVERY_REQUEST,
            [{**DISCOVERY_MANDATE, "start_utc": "2021-01-01T00:00:00,0000001Z"}],
            id="comma-fraction",
        ),
        pytest.param(
            {**DISCOVERY_REQUEST, "start_utc": SUBMICROSECOND_START},
            [DISCOVERY_ENTRY],
            id="aliased-request-start",
        ),
        pytest.param(
            DISCOVERY_REQUEST,
            [{**DISCOVERY_MANDATE, "start": START, "start_utc": SUBMICROSECOND_START}],
            id="aliased-mandate-start",
        ),
        pytest.param(DISCOVERY_REQUEST, [DISCOVERY_ENTRY, IS_PRECISION_LOSS], id="is-trailing"),
        pytest.param(DISCOVERY_REQUEST, [IS_PRECISION_LOSS, DISCOVERY_ENTRY], id="is-first"),
        pytest.param(
            {**DISCOVERY_REQUEST, "end": MIDNIGHT_UTC},
            [{**DISCOVERY_MANDATE, "start_utc": SUBMICROSECOND_START, "end_utc": MIDNIGHT_UTC}],
            id="inverted-midnight-mandate",
        ),
        *[
            pytest.param(
                {**DISCOVERY_REQUEST, "end": f"2021-01-02T23:59:59.999{offset}"},
                [DISCOVERY_ENTRY],
                id=f"request-offset-{offset}",
            )
            for offset in FRACTIONAL_UTC_OFFSETS
        ],
        *[
            pytest.param(
                DISCOVERY_REQUEST,
                [
                    {
                        **DISCOVERY_MANDATE,
                        "start": START,
                        "end_utc": f"2021-01-02T23:59:59.999{offset}",
                    }
                ],
                id=f"mandate-offset-{offset}",
            )
            for offset in FRACTIONAL_UTC_OFFSETS
        ],
        *[
            pytest.param({**DISCOVERY_REQUEST, "start": start}, [DISCOVERY_ENTRY], id=case)
            for case, start in (
                ("non-ascii-date", "\u0662\u0660\u0662\u0661-01-01"),
                ("non-ascii-fraction", "2021-01-01T00:00:00.\u0660Z"),
                ("week-date", "2020-W53-5"),
                ("ordinal-date", "2021-001"),
                ("compact-date", "20210101"),
                ("compact-datetime-date", "20210101T00:00:00Z"),
            )
        ],
    ],
)
@pytest.mark.parametrize("execute", [False, True], ids=["preflight", "execution"])
def test_invalid_raw_timestamps_rejected_before_access(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    window: dict[str, Any],
    allowed_windows: list[dict[str, Any]],
    execute: bool,
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    reserve = Mock(wraps=budget.reserve)
    load = Mock(wraps=runner._load)
    monkeypatch.setattr(budget, "reserve", reserve)
    monkeypatch.setattr(runner, "_load", load)
    req = windowed(window)
    scope = canonical_mandate(allowed_windows)

    if execute:
        with pytest.raises(PolicyViolationError, match="Invalid EDA window"):
            runner.execute_request(req, mandate=scope, current_question_attempts=0)
    else:
        valid, reason = runner.validate_request(req, mandate=scope, current_question_attempts=0)
        assert not valid and "Invalid EDA window" in reason

    reserve.assert_not_called()
    load.assert_not_called()
    assert_single_timestamp_rejection(ledger, tmp_path / "budget.sqlite")


@pytest.mark.parametrize("offset", FRACTIONAL_UTC_OFFSETS)
def test_fractional_utc_offset_rejected_in_cutoff_preflight(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    offset: str,
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    reserve = Mock(side_effect=AssertionError("Cutoff preflight must not reserve"))
    load = Mock(side_effect=AssertionError("Cutoff preflight must not load data"))
    monkeypatch.setattr(budget, "reserve", reserve)
    monkeypatch.setattr(runner, "_load", load)
    req = windowed(
        {
            "zone_label": "ADAPTIVE_DEV",
            "start": "2024-12-31",
            "end_utc": f"2024-12-31T23:59:59.999{offset}",
        }
    )
    valid, reason = runner.validate_request(
        req, mandate=canonical_mandate(), current_question_attempts=0
    )
    assert not valid and "Invalid EDA window" in reason
    reserve.assert_not_called()
    load.assert_not_called()
    assert_single_timestamp_rejection(ledger, tmp_path / "budget.sqlite")


@pytest.mark.parametrize(
    "start",
    [
        START,
        MIDNIGHT_UTC,
        "2021-01-01T00:00:00.000Z",
        "2021-01-01T00:00:00.000000Z",
        "2021-01-01T00:00:00+00:00",
        "2021-01-01T00:00:00-00:00:00.000",
        "2021-01-01t00:00z",
        "2021-01-01 00:00:00,0000000+000000,0",
    ],
)
def test_lossless_utc_timestamp_aliases_pass_preflight_and_execution(
    bridge: CryptoLegacyDataBridge,
    budget: BudgetManager,
    ledger: AppendOnlyLedger,
    start: str,
) -> None:
    runner = BoundedEDARunner(bridge, budget, ledger)
    req = windowed({**DISCOVERY_REQUEST, "start_utc": start, "end_utc": DISCOVERY_END_UTC})
    mandate = canonical_mandate([{**DISCOVERY_MANDATE, "start": START, "start_utc": start}])
    assert runner.validate_request(req, mandate=mandate, current_question_attempts=0) == (True, "")
    result = runner.execute_request(req, mandate=mandate, current_question_attempts=0)
    assert result["sample_count"] > 0


def test_symbol_split_matches_one_sorted_table_across_mixed_months() -> None:
    """A month without ``available_ms`` counts as unavailable, and unused columns are dropped."""
    stamp = pl.Series("ts", [0, 60_000, 120_000]).cast(pl.Datetime("ms", "UTC"))
    first = pl.DataFrame(
        {
            "symbol": ["B", "A", "A"],
            "ts": stamp,
            "close": [1.0, 2.0, 3.0],
            "available_ms": [0, 60_000, 10**15],
            "trades": [1, 1, 1],
        }
    )
    second = pl.DataFrame({"symbol": ["A"], "ts": stamp[2:] + timedelta(1), "close": [4]})
    end = datetime(2021, 1, 1, tzinfo=UTC)
    empty, split = _split_by_symbol(iter([first, second]), end)
    assert {symbol: frame["close"].to_list() for symbol, frame in split.items()} == {
        "A": [2.0],
        "B": [1.0],
    }
    assert empty.is_empty() and "trades" not in empty.columns
    _, both = _split_by_symbol(iter([second, first.drop("available_ms")]), end)
    assert both["A"]["close"].to_list() == [2.0, 3.0, 4.0]
    assert both["A"]["_return"].to_list() == [None, 0.5, 4.0 / 3.0 - 1]


@pytest.mark.parametrize(
    ("windows", "exc_type"),
    [
        ([60, "60"], ValueError),
        ([60, "060"], ValueError),
        ([60, "+60"], ValueError),
        ([" 60 ", 60], ValueError),
        ([True], TypeError),
        ([""], ValueError),
    ],
    ids=[
        "int_and_str_alias",
        "int_and_zero_padded_str_alias",
        "int_and_signed_str_alias",
        "padded_str_and_int",
        "bool_window",
        "blank_window",
    ],
)
def test_fixed_panel_policy_rejects_aliased_or_invalid_windows(
    tmp_path: Path, windows: list[Any], exc_type: type[Exception]
) -> None:
    path = tmp_path / "panels.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "dataset": "bars_1m",
                "venue": "perp",
                "panels": [
                    {
                        "name": "P_alias",
                        "instruments": "ALL",
                        "transform": "realized_volatility",
                        "window": windows,
                        "statistic": "quartile_transitions",
                        "notable_rule": {"top_k_abs_z": 3},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(exc_type):
        _policy(path)


def test_fixed_panels_preserve_canonical_integer_window_ids_on_replay(
    bridge: CryptoLegacyDataBridge,
    ledger: AppendOnlyLedger,
) -> None:
    # Literal query_ids and exposure_ids produced by the pre-normalization code (be62aae)
    # for the shipped policies/observation_panels.yaml on the bridge fixture.
    expected_query_ids = {
        "P1_session_clock": "e5aae496152e0edce8a6df2f0a6aa40d1d3f8bedda25ca2bf0067deb31c04a31",
        "P2_cross_sectional_dispersion": (
            "a2e1a1ed9fc01e29717334ae1e47304267ba918fa4a175aa8e5ef2e1a84c13db"
        ),
        "P3_corr_beta_break": "174b298a6ae04ce782ff8630a78f3a958ea7e4e3f9827bf69d20c22f8f1bc9d2",
        "P4_missing_response": "5d8f139001174c894f41feb50a90f8b30e86a93cf64069fc6a67a90737ec371c",
        "P5_funding_oi_extreme": (
            "926f0bc8e763aace8fc23b9cc4c3aa5ef1f4be8c30351601a1ed0e76431a1db5"
        ),
        "P6_liquidation_proxy": (
            "9855b899dc7a14d432f72d0f856e6a22231be1d5b29a0e43f18a8b587b44b07c"
        ),
        "P7_vol_regime_transition": (
            "dad5489ef15748cde3611d24e35e5d1fc82b3703567a6404b966456d4aec2b13"
        ),
        "P8_unconditional_cost_to_move": (
            "41634fa803f9f6eae5f6b40559f658983de0f4819c5b1f704a3849c81e7527af"
        ),
        "P9_lead_lag": "400a61703253b2b9e6f1083b49551be9b5b215a1a50dc5ffbd89b269d8d62cd9",
        "P10_listing_delisting": (
            "80fb8cd3baab9b89a6c6d8a30835e5be8ab9b5dfc0f9b2e5dc3f6519b09852a5"
        ),
    }
    expected_exposure_ids = {
        "P1_session_clock": "0841a11b54b6bb9c8f5dc15a0fc729e62bbac9df95b5a5074a2913662b4ddbb3",
        "P2_cross_sectional_dispersion": (
            "35fcb1e31cddb22396e9b5098d747c65a8b0cfcb3dc25dca4579a41c4264e97f"
        ),
        "P3_corr_beta_break": "4d6b394393b89555a33a14158f89846013c5c721cf6cf186ffc19ca279bf53fc",
        "P4_missing_response": "4636b2c80ed08c9ba0683254585365cad15bb7bac7e713ff1428b2cbeb998b6e",
        "P5_funding_oi_extreme": (
            "f8c5e96ef13391e5c7544c8db86801683a705943875e106cdb37573910f6e17a"
        ),
        "P6_liquidation_proxy": (
            "e8ee8c419c9dd9bc96629d5d3114bcbfb654f6b9a57bfa999985299e773c0baa"
        ),
        "P7_vol_regime_transition": (
            "3c4cc726b4e734139c825e58d0903fb483cb27d42d4b3cb3fda7caea10a97312"
        ),
        "P8_unconditional_cost_to_move": (
            "cd727c564b11aecbc6b9e06c18b609c420f8c7096fcb4321da345bc01b367b98"
        ),
        "P9_lead_lag": "d323a4d9e0d22485af5352552f5398c02712caeb19db4a4108a038bd5883b423",
        "P10_listing_delisting": (
            "947b621051eb1eb2bbc98f48b2a6ca7bb124e745568b6e672b93e7087259bd85"
        ),
    }
    policy = ROOT / "policies" / "observation_panels.yaml"
    records = run_fixed_monitoring(bridge, policy, start_utc=START, end_utc=END, ledger=ledger)
    assert {r.panel_id: r.query_id for r in records} == expected_query_ids
    queries = ledger.query_events(table="eda_queries")
    exposures = ledger.query_events(table="exposures")
    assert len(queries) == 10
    assert len(exposures) == 10
    assert {
        json.loads(row["payload_json"])["panel_id"]: row["exposure_id"] for row in exposures
    } == expected_exposure_ids
    for record in records:
        if record.panel_id.startswith(("P2_", "P3_", "P4_", "P5_", "P6_", "P7_")):
            windows = record.payload["requested_dimensions"]["windows"]
            assert windows == [60, 240]
            assert all(type(w) is int for w in windows)
            for cell in (*record.payload["notable_cells"], *record.payload["secondary_cells"]):
                assert type(cell["window"]) is int
    # Replaying on the same ledger produces zero additional queries or exposures.
    assert run_fixed_monitoring(bridge, policy, start_utc=START, end_utc=END, ledger=ledger) == (
        records
    )
    assert len(ledger.query_events(table="eda_queries")) == 10
    assert len(ledger.query_events(table="exposures")) == 10
