from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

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

ROOT = Path(__file__).resolve().parents[2]
LEGACY = Path.home() / "Desktop" / "crypto_research"
START, END = "2021-01-01", "2021-01-02"
DATASET = "bars_1m"


@pytest.fixture
def bridge(tmp_path: Path) -> CryptoLegacyDataBridge:
    data_root = tmp_path / "market"
    partition = data_root / "discovery" / DATASET / "venue=perp" / "month=2021-01"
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
    ticks = data_root / "derived"
    ticks.mkdir()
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
