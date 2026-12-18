"""T1B_09 E2E: EVRL-Lite 2-cycle completion with synthetic DataRoot & live Docker Tier A."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import yaml

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge
from core.budget import BudgetManager
from core.cli_adapters import CliInvocationResult, sha256_hex
from core.context_compiler import ContextCompiler
from core.contracts import CliProvider, ZoneId
from core.model_gateway import ModelGateway
from core.prompt_compiler import PromptCompiler
from evaluation.own_judge import OwnStage0To3Judge
from evaluation.sandbox.docker_runner import DockerTierARunner
from registry.ledger import AppendOnlyLedger
from research.cycle.controller import CycleController
from research.cycle.slot_allocator import EVRL_LITE_DEFAULT_SLOTS
from research.hypothesis.registration import load_mandate_policy
from research.hypothesis.triage import DeterministicTriageEngine
from research.knowledge.fts_store import FTSKnowledgeStore
from research.observation.cross_eda import ALLOWED_STATISTICS

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MANDATE_PATH = _REPO_ROOT / "policies" / "mandates" / "crypto_evrl_lite_c1.yaml"
_LEGACY_ROOT = Path.home() / "Desktop" / "crypto_research"
_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
_TS_TYPE = pl.Datetime("ms", "UTC")

_STRATEGY_SOURCE = """import polars as pl

def propose_orders(bars, params):
    ms = pl.col("ts").dt.epoch("ms")
    minute_of_hour = (ms // 60000) % 60
    entry_min = params["decision_minute"]
    exit_min = entry_min + 5
    entry_val = 0.8 if entry_min == 0 else -0.5
    return bars.filter(minute_of_hour.is_in([entry_min, exit_min])).select(
        "ts",
        "symbol",
        pl.when((pl.col("symbol") == "BTCUSDT") & (minute_of_hour == entry_min))
        .then(pl.lit(entry_val))
        .otherwise(pl.lit(0.0))
        .alias("target"),
        ms.alias("event_ms"),
        (ms + 59999).alias("available_ms"),
        (ms + 59999).alias("decision_ms"),
        (ms + 60000).alias("execution_ms"),
    )
"""


def _build_synthetic_data_root(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "DATA_ROOT_ID").write_text("synthetic-evrl-lite-2cycle\n", encoding="utf-8")

    # Discovery 2021-01 (24h of 1m bars + 8h funding) for fixed monitoring & Bounded EDA.
    disc_start = datetime(2021, 1, 1, 0, 0, tzinfo=UTC)
    disc_ts = [disc_start + timedelta(minutes=i) for i in range(1440)]
    disc_rows: list[pl.DataFrame] = []
    disc_fund_rows: list[pl.DataFrame] = []
    rng = np.random.default_rng(42)
    for idx, symbol in enumerate(_SYMBOLS):
        price = 100.0 + idx * 10.0 + np.cumsum(rng.normal(0.0, 0.05, len(disc_ts)))
        disc_rows.append(
            pl.DataFrame(
                {
                    "ts": disc_ts,
                    "symbol": [symbol] * len(disc_ts),
                    "open": price,
                    "high": price + 0.05,
                    "low": price - 0.05,
                    "close": price,
                    "volume": [1000.0] * len(disc_ts),
                }
            ).cast({"ts": _TS_TYPE})
        )
        fund_ts = disc_ts[::480]
        disc_fund_rows.append(
            pl.DataFrame(
                {
                    "ts": fund_ts,
                    "symbol": [symbol] * len(fund_ts),
                    "funding_rate": [0.00001] * len(fund_ts),
                }
            ).cast({"ts": _TS_TYPE})
        )
    disc_bars_dir = root / "discovery" / "bars_1m" / "venue=perp" / "month=2021-01"
    disc_bars_dir.mkdir(parents=True, exist_ok=True)
    pl.concat(disc_rows).sort("symbol", "ts").write_parquet(disc_bars_dir / "part.parquet")
    disc_fund_dir = root / "discovery" / "funding" / "venue=perp" / "month=2021-01"
    disc_fund_dir.mkdir(parents=True, exist_ok=True)
    pl.concat(disc_fund_rows).sort("symbol", "ts").write_parquet(disc_fund_dir / "part.parquet")

    # IS 2022-01..2024-12: dense positive-drift intraday windows in 2022-01 + 2023-01..2024-12
    # so both folds have clear positive signal at minute=0 and negative/flat at minute=5.
    for year in (2022, 2023, 2024):
        for month in range(1, 13):
            ym = f"{year}-{month:02d}"
            days = 15 if month == 1 else 2
            bar_rows: list[pl.DataFrame] = []
            fund_rows: list[pl.DataFrame] = []
            for idx, symbol in enumerate(_SYMBOLS):
                ts_list: list[datetime] = []
                opens: list[float] = []
                closes: list[float] = []
                for day in range(1, days + 1):
                    base = datetime(year, month, day, 0, 0, tzinfo=UTC)
                    mid_px = (99.7 if day % 5 == 0 else 101.5) if symbol == "BTCUSDT" else 100.0
                    end_px = 102.0 if symbol == "BTCUSDT" else 100.0
                    # Minute 0 -> 1 -> 5 -> 6 -> 10 -> 11
                    for offset, px in (
                        (0, 100.0),
                        (1, 100.0),
                        (5, mid_px),
                        (6, mid_px),
                        (10, end_px),
                        (11, end_px),
                    ):
                        ts_list.append(base + timedelta(minutes=offset))
                        opens.append(px + idx)
                        closes.append(px + idx)
                bar_rows.append(
                    pl.DataFrame(
                        {
                            "ts": ts_list,
                            "symbol": [symbol] * len(ts_list),
                            "open": opens,
                            "high": [o + 0.05 for o in opens],
                            "low": [o - 0.05 for o in opens],
                            "close": closes,
                            "volume": [1000.0] * len(ts_list),
                        }
                    ).cast({"ts": _TS_TYPE})
                )
                month_start = datetime(year, month, 1, 0, 0, tzinfo=UTC)
                next_month = (
                    datetime(year + 1, 1, 1, 0, 0, tzinfo=UTC)
                    if month == 12
                    else datetime(year, month + 1, 1, 0, 0, tzinfo=UTC)
                )
                is_fund_ts: list[datetime] = []
                cur = month_start
                while cur < next_month:
                    is_fund_ts.append(cur)
                    cur += timedelta(hours=8)
                fund_rows.append(
                    pl.DataFrame(
                        {
                            "ts": is_fund_ts,
                            "symbol": [symbol] * len(is_fund_ts),
                            "funding_rate": [0.00001] * len(is_fund_ts),
                        }
                    ).cast({"ts": _TS_TYPE})
                )
            is_bars_dir = root / "is" / "bars_1m" / "venue=perp" / f"month={ym}"
            is_bars_dir.mkdir(parents=True, exist_ok=True)
            pl.concat(bar_rows).sort("symbol", "ts").write_parquet(is_bars_dir / "part.parquet")
            is_fund_dir = root / "is" / "funding" / "venue=perp" / f"month={ym}"
            is_fund_dir.mkdir(parents=True, exist_ok=True)
            pl.concat(fund_rows).sort("symbol", "ts").write_parquet(is_fund_dir / "part.parquet")

    derived = root / "derived"
    derived.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": _SYMBOLS, "tick_bp": [1.0, 1.0, 1.0]}).write_parquet(
        derived / "tick_bp.parquet"
    )
    return root


def _make_card_artifact(sample: int, cycle_idx: int, proposed_new: bool) -> dict[str, Any]:
    # Slots 1 (winner minute=0), 6 (loser minute=5), 12 (OPEN_DISCOVERY minute=5) are READY.
    # Remaining 9 slots are marked UNAVAILABLE so they hit BLOCKED_DATA cleanly in triage.
    ready = sample in {1, 6, 12}
    decision_minute = 0 if sample == 1 else 5
    family = "PROPOSED_NEW" if proposed_new else f"SYNTH_CLOCK_C{cycle_idx}_S{sample}"
    return {
        "card_id": "draft",
        "root_id": "draft",
        "silo": "CR",
        "lane": "L1",
        "profiles": ["A1"],
        "entry_mode": "DATA_DRIVEN",
        "representation": "TargetPositionPolicy",
        "mechanism_claim": "UNRESOLVED",
        "map_cell": {
            "mechanism_family": family,
            "data_category": "BARS",
            "horizon_bucket": "INTRADAY",
            "representation": "TargetPositionPolicy",
        },
        "primary_estimand": {
            "horizon": "1h",
            "target": f"Synthetic intraday drift cycle {cycle_idx} slot {sample}",
            "direction": "positive",
            "null": "nonpositive alignment",
            "metric": "net_sharpe_annualized",
            "symbols": ["BTCUSDT"],
            "lookback_bars": 0,
            "horizon_bars": 5,
            "endogenous_position": False,
            "decision_minute": decision_minute,
        },
        "minimal_trade_representation": f"Trade BTCUSDT at minute {decision_minute}",
        "auxiliary_predictions": [
            {
                "observable": "intraday return",
                "expected": "directional",
                "distinguishes_from": "CE1",
                "status": "TESTABLE",
                "basis": "synthetic market construction",
            }
        ],
        "competing_explanations": [
            {"id": "CE1", "text": "Null alignment", "kind": "NON_MECHANISM"}
        ],
        "falsification": "Net Sharpe CI upper bound below 1.0 on the IS window.",
        "cost_feasibility": {
            "method": "UNCONDITIONAL",
            "basis": {"period": "2021-01-01", "order_type": "TAKER", "capital_base": "NAV"},
            "items": [
                {
                    "name": "gross_move",
                    "value": 0.015,
                    "unit": "return_decimal",
                    "provenance": "MEASURED",
                    "source": "discovery_panel",
                },
                {
                    "name": "cost_round_trip",
                    "value": 0.0012,
                    "unit": "return_decimal",
                    "provenance": "ASSUMPTION",
                    "source": "factsheet",
                },
                {
                    "name": "taker_fee",
                    "value": 5.0,
                    "unit": "bp_one_way",
                    "provenance": "MEASURED",
                    "source": "factsheet",
                },
            ],
        },
        "data_requirements": [
            {
                "dataset": "crypto_legacy_campaign_1",
                "fields": ["close"],
                "availability_status": "PIT_VERIFIED" if ready else "UNAVAILABLE",
            }
        ],
        "activation_regime": "ALWAYS_ON",
        "complexity": "C0",
        "budget_estimate": {"compute": 1.0, "search_cells": 1, "tokens": 100},
    }


class _InspectingOfflineRunner:
    """Offline CliRunner that inspects PromptCompiler prompts and emits valid skill JSON."""

    def __init__(self) -> None:
        self.seen_skills: list[str] = []
        self.cycle2_prompts_with_lessons: int = 0
        self.eda_calls: int = 0

    def invoke(
        self,
        provider: CliProvider,
        model_name: str,
        prompt_text: str,
        *,
        timeout_sec: float,
        work_dir: Path,
        effort: str = "medium",
    ) -> CliInvocationResult:
        contract = prompt_text.split("[JOB CONTRACT | controller-assigned, read-only]\n", 1)[1]
        job, _ = json.JSONDecoder().raw_decode(contract)
        skill = str(job["task_id"])
        cycle_id = str(job["cycle_id"])
        cycle_idx = int(cycle_id.rsplit(":", 1)[-1])
        self.seen_skills.append(skill)

        if cycle_idx == 2 and ("DEV_POSITIVE_PATTERN" in prompt_text or "lesson_id" in prompt_text):
            self.cycle2_prompts_with_lessons += 1

        artifact: dict[str, Any]
        if skill == "eda_plan":
            self.eda_calls += 1
            start = "2021-01-01T00:00:00Z"
            event_ms = int(datetime.fromisoformat(start).timestamp() * 1000)
            artifact = {
                "eda_request_id": f"{cycle_id}:eda:1",
                "question_id": f"{cycle_id}:question",
                "observation_refs": ["obs"],
                "research_question": "What is the discovery mean return on bars_1m?",
                "dataset_ids": ["bars_1m"],
                "window": {
                    "start": start,
                    "end": "2021-01-01T06:00:00Z",
                    "zone_label": "DISCOVERY",
                },
                "time_alignment": {
                    "event_ms": event_ms,
                    "available_ms": event_ms,
                    "decision_ms": event_ms,
                    "execution_ms": event_ms + 60_000,
                },
                "operation": "extract_state",
                "variables": ["return"],
                "statistic": "mean_return",
                "expected_direction": "positive",
                "competing_result": "nonpositive mean return",
                "expected_evaluated_cells": 1,
                "information_value": "Measure discovery baseline.",
                "adaptive_flag": True,
            }
        elif skill == "eda_interpret":
            artifact = {
                "finding": "Discovery baseline measured.",
                "next_action": "PROPOSE_CARD",
            }
        elif skill == "open_discovery":
            artifact = {"question": "Does minute-5 alignment show an alternative intraday pattern?"}
        elif skill == "hypothesis_card":
            match = re.search(r'"sample"\s*:\s*(\d+)', prompt_text)
            sample = int(match[1]) if match else 1
            artifact = _make_card_artifact(sample, cycle_idx, sample == 12)
        elif skill == "implement_and_debug":
            artifact = {"python_source": _STRATEGY_SOURCE}
        elif skill == "falsification_audit":
            artifact = {
                "confirmed_defect": False,
                "finding": "Strategy uses causal bar clock and next-minute execution.",
            }
        elif skill == "symmetric_autopsy":
            artifact = {
                "type": "DEV_POSITIVE_PATTERN",
                "failed_prediction": "none",
                "supported_competing_explanation": "CE1",
            }
        else:
            artifact = {"status": "OK"}

        output = json.dumps({"status": "OK", "artifact": artifact})
        return CliInvocationResult(
            provider,
            f"fixture/{provider.value}",
            output,
            "",
            0,
            0.0,
            sha256_hex(prompt_text),
            sha256_hex(output),
            False,
        )


def test_evrl_lite_completes_two_full_cycles_end_to_end(tmp_path: Path) -> None:
    data_root = _build_synthetic_data_root(tmp_path / "synthetic_data")
    policies = _REPO_ROOT / "policies"
    policy = load_mandate_policy(policies / "mandates" / "crypto_evrl_lite_c1.yaml")
    mandate = policy.mandate
    eda_mandate = mandate.model_copy(
        update={
            "allowed_statistics": sorted(ALLOWED_STATISTICS),
            "allowed_dataset_ids": [
                *mandate.allowed_dataset_ids,
                "bars_1m",
                "funding",
            ],
        }
    )

    ledger_path = tmp_path / "zone_a.sqlite"
    ledger = AppendOnlyLedger(ledger_path, ZoneId.ZONE_A)
    ledger.initialize()
    budget = BudgetManager(
        tmp_path / "zone_a.budget.sqlite",
        policies / "budget_defaults.yaml",
        ledger,
    )
    store = FTSKnowledgeStore(tmp_path / "zone_a.knowledge.sqlite", policies / "doc_manifest.yaml")
    store.initialize()

    runner = _InspectingOfflineRunner()
    gateway = ModelGateway(
        policies / "model_routing.yaml",
        runner,
        budget,
        ledger,
        transcript_dir=tmp_path / "transcripts",
        silo=mandate.silo,
    )
    factsheet = yaml.safe_load((_REPO_ROOT / policy.cost.factsheet).read_text(encoding="utf-8"))
    sandbox = DockerTierARunner()
    sandbox.build_image_if_needed(_REPO_ROOT / "evaluation" / "sandbox")

    controller = CycleController(
        mandate=mandate,
        ledger=ledger,
        budget_mgr=budget,
        prompt_compiler=PromptCompiler(_REPO_ROOT / "skills", policies / "skill_manifest.yaml"),
        context_compiler=ContextCompiler(),
        gateway=gateway,
        data_bridge=CryptoLegacyDataBridge(_LEGACY_ROOT, data_root=data_root),
        knowledge_store=store,
        triage_engine=DeterministicTriageEngine(factsheet, ledger),
        own_judge=OwnStage0To3Judge(),
        sandbox_runner=sandbox,
        observation_bounds=("2021-01-01T00:00:00Z", "2021-01-01T23:59:59Z"),
    )

    orig_explore = controller._explore

    def _explore_with_eda_alignment(
        cycle_id: str, observations: list[Any]
    ) -> tuple[list[Any], str]:
        controller.mandate = eda_mandate
        try:
            return orig_explore(cycle_id, observations)
        finally:
            controller.mandate = mandate

    controller._explore = _explore_with_eda_alignment  # type: ignore[method-assign]

    results = controller.run_campaign(2, seed=42, use_sandbox=True)
    assert len(results) == 2
    assert all(r["status"] == "COMPLETED" for r in results)
    assert all(
        len(r["cycle_plan"]["slots"]) == sum(EVRL_LITE_DEFAULT_SLOTS.values()) == 12
        for r in results
    )
    assert runner.eda_calls >= 2
    assert results[0]["stage2_survivors"] >= 1
    assert len(results[0]["freeze_pending"]) >= 1
    assert runner.cycle2_prompts_with_lessons >= 1

    # Verify Zone A ledger tables are populated & hash-consistent.
    for table in (
        "cycle_plans",
        "cards",
        "trials",
        "exposures",
        "runs",
        "verdicts",
        "lessons",
        "scope_verdicts",
        "eda_requests",
        "eda_queries",
    ):
        assert len(ledger.query_events(table=table)) >= 1, f"expected rows in {table}"

    verdicts = ledger.query_events(table="verdicts")
    decisions = {row["decision"] for row in verdicts}
    assert "ADVANCE" in decisions
    assert "REJECT" in decisions
    assert len(ledger.query_events(filters={"event_type": "SPEC_LOCKED"})) >= 6
    assert len(ledger.query_events(filters={"event_type": "FREEZE_PENDING"})) >= 2

    run_modes = {
        json.loads(r["payload_json"])["sandbox_mode"] for r in ledger.query_events(table="runs")
    }
    assert run_modes == {"DOCKER_TIER_A"}

    # UD-01: Zero preservation / resurrection queues.
    with closing(sqlite3.connect(ledger_path)) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert not (tables & {"SIGNAL_POOL", "DORMANT_UNLOVED", "PILOT_ELIGIBLE", "NEAR_MISS"})

    # Zero RESERVED budget rows leaked.
    with closing(sqlite3.connect(tmp_path / "zone_a.budget.sqlite")) as conn:
        assert conn.execute(
            "SELECT count(*) FROM reservation_ledger WHERE status = 'RESERVED'"
        ).fetchone() == (0,)

    # Zero leftover Docker Tier A containers.
    ps = subprocess.run(
        ["docker", "ps", "-a", "--filter", "name=tier_a", "--format", "{{.Names}}"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    assert ps.stdout.strip() == ""
