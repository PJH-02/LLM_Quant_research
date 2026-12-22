"""Command line for the Own Zone A EVRL-Lite controller."""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import numpy as np
import polars as pl
import yaml
from pydantic import JsonValue

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge
from core.budget import BudgetManager
from core.cli_adapters import CliInvocationResult, CliRunner, SubprocessCliRunner, sha256_hex
from core.clock import utc_now_iso
from core.context_compiler import ContextCompiler
from core.contracts import CliProvider, canonical_json_hash
from core.model_gateway import ModelGateway
from core.paths import REPO_ROOT as _ROOT
from core.prompt_compiler import PromptCompiler
from core.schemas import LedgerEvent
from evaluation.own_judge import OwnStage0To3Judge
from evaluation.sandbox.docker_runner import SANDBOX_DIR, DockerTierARunner
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import load_mandate_policy
from research.hypothesis.triage import DeterministicTriageEngine
from research.knowledge.fts_store import FTSKnowledgeStore

from .controller import _OFFLINE_SOURCE, CycleController

_DEFAULT_MANDATE = _ROOT / "policies/mandates/crypto_evrl_lite_c1.yaml"
_DEFAULT_LEGACY = Path.home() / "Desktop" / "crypto_research"
_SYMBOLS = ["SYNTH-A", "SYNTH-B", "SYNTH-C"]
_TICK_BP = 1.0
_FIXTURE_DISCOVERY_BOUNDS = ("2021-01-01T00:00:00Z", "2021-01-01T23:59:59Z")


class _FixtureData(CryptoLegacyDataBridge):
    """Deterministic synthetic partitions, independent of any real market archive."""

    def _data_root(self) -> tuple[Path, str]:
        return self._legacy_root, "synthetic-evrl-lite-v1"

    def load_tick_bp_table(self) -> dict[str, float]:
        return dict.fromkeys(_SYMBOLS, _TICK_BP)

    def load_bars_window(
        self,
        dataset: str,
        venue: str,
        *,
        logical_window: Literal["discovery", "is"],
        start_utc: str,
        end_utc: str,
        symbols: list[str] | None = None,
    ) -> pl.DataFrame:
        start = datetime.fromisoformat(start_utc)
        end = datetime.fromisoformat(end_utc)
        self._validate_request(
            dataset,
            venue,
            int(start.timestamp() * 1000),
            int(end.timestamp() * 1000),
        )
        if venue != "perp" or dataset not in {"bars_1m", "funding"}:
            raise ValueError("Unknown synthetic dataset")
        count = 260 if logical_window == "discovery" else 3 * 1440
        step = 480 if dataset == "funding" else 1
        timestamps = [start + timedelta(minutes=i) for i in range(0, count - 1, step)]
        # Keep the final minute available for an order placed during the preceding hour.
        if dataset == "bars_1m":
            timestamps.append(start + timedelta(minutes=count - 1))
        rows = []
        for index, symbol in enumerate(_SYMBOLS):
            if symbols is not None and symbol not in symbols:
                continue
            ts = [stamp for stamp in timestamps if stamp <= end]
            frame = pl.DataFrame({"ts": ts}, schema={"ts": pl.Datetime("ms", "UTC")})
            frame = frame.with_columns(pl.lit(symbol).alias("symbol"))
            if dataset == "funding":
                rows.append(frame.with_columns(pl.lit(0.00001).alias("funding_rate")))
                continue
            # The synthetic innovations are independent of the strategy's decision clock.
            innovations = np.random.default_rng(42 + index).normal(0, 0.004, len(ts))
            price = 100 + index + np.cumsum(innovations)
            rows.append(
                frame.with_columns(
                    pl.Series("open", price),
                    pl.Series("high", price + 0.02),
                    pl.Series("low", price - 0.02),
                    pl.Series("close", price),
                    pl.lit(1000.0).alias("volume"),
                )
            )
        return pl.concat(rows).sort("symbol", "ts")


def _fixture_backtest(
    bars: pl.DataFrame,
    orders: pl.DataFrame,
    funding: pl.DataFrame,
    ticks: dict[str, float],
) -> dict[str, Any]:
    """Mark synthetic one-symbol positions at each daily close, with actual next-open fills."""
    if orders["symbol"].n_unique() != 1:
        raise ValueError("The offline fixture has a single traded instrument")
    symbol = orders["symbol"][0]
    positions = orders.with_columns(
        (pl.col("signal_ts") + pl.duration(minutes=1)).cast(bars.schema["ts"]).alias("ts"),
    ).select("ts", "target")
    path = bars.filter(pl.col("symbol") == symbol).join(positions, on="ts", how="left").sort("ts")
    path = path.with_columns(
        (pl.col("target") / pl.col("open")).forward_fill().fill_null(0.0).alias("quantity"),
    ).with_columns(pl.col("quantity").shift().fill_null(0.0).alias("prior"))
    fee_rate = (5.0 + ticks[symbol]) / 10_000.0
    path = path.with_columns(
        ((pl.col("quantity") - pl.col("prior")) * pl.col("open")).alias("notional"),
        (pl.col("prior") * pl.col("open").diff().fill_null(0.0)).alias("price"),
    )
    last = path["ts"].max()
    funding_column = funding.filter(pl.col("symbol") == symbol).select("ts", "funding_rate")
    path = path.join(funding_column, on="ts", how="left").with_columns(
        (-pl.col("prior") * pl.col("open") * pl.col("funding_rate").fill_null(0.0)).alias(
            "funding"
        ),
    )
    fills = path.filter(pl.col("notional") != 0).select(
        "symbol",
        "notional",
        pl.col("ts").dt.epoch("ms").alias("t_ms"),
    )
    closing = path.filter(pl.col("ts") == last).select(
        "symbol",
        (-pl.col("quantity") * pl.col("close")).alias("notional"),
        (pl.col("ts").dt.epoch("ms") + 1).alias("t_ms"),
    )
    fills = pl.concat([fills, closing]).filter(pl.col("notional") != 0)
    daily_cost = fills.group_by(pl.from_epoch("t_ms", time_unit="ms").dt.date().alias("date")).agg(
        (-pl.col("notional").abs().sum() * fee_rate).alias("cost"),
    )
    # Include each bar's move since the preceding close and the final closing mark.
    daily = (
        path.group_by(pl.col("ts").dt.date().alias("date"))
        .agg(
            pl.col("price").sum(),
            pl.col("funding").sum(),
        )
        .join(daily_cost, on="date", how="left")
        .fill_null(0.0)
        .sort("date")
        .with_columns(
            (pl.col("price") + pl.col("funding") + pl.col("cost")).alias("net"),
        )
    )
    return {"fills": fills, "daily_nav": daily}


def _fixture_card(sample: int, proposed_new: bool) -> dict[str, Any]:
    decision_minute = sample % 59
    listed = (sample - 1) % 12 + 1 in {1, 6, 12}
    prediction = f"Synthetic clock pattern at minute {sample} vs randomized alignment"
    family = "PROPOSED_NEW" if proposed_new else "SEASONALITY"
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
            "target": prediction,
            "direction": "positive",
            "null": "nonpositive alignment",
            "metric": "net Sharpe",
            "symbols": [_SYMBOLS[0] if listed else "SYNTH-UNLISTED"],
            "lookback_bars": 0,
            "horizon_bars": 60,
            "endogenous_position": False,
            "decision_minute": decision_minute,
        },
        "minimal_trade_representation": f"Trade alternating hourly synthetic positions, phase {sample}",
        "auxiliary_predictions": [
            {
                "observable": "hourly price response",
                "expected": "directional",
                "distinguishes_from": "CE1",
                "status": "TESTABLE",
                "basis": "synthetic market construction",
            }
        ],
        "competing_explanations": [
            {"id": "CE1", "text": "Null alignment", "kind": "NON_MECHANISM"}
        ],
        "falsification": "The measured next-open response is consistent with an arbitrary alignment.",
        "cost_feasibility": {
            "method": "UNCONDITIONAL",
            "basis": {"period": "synthetic fixture", "order_type": "TAKER", "capital_base": "NAV"},
            "items": [
                {
                    "name": "gross fixture prior",
                    "value": 20,
                    "unit": "bp",
                    "provenance": "ASSUMPTION",
                },
                {"name": "cost round trip", "value": 12, "unit": "bp", "provenance": "ASSUMPTION"},
            ],
        },
        "data_requirements": [
            {
                "dataset": "crypto_legacy_campaign_1",
                "availability_status": "READY" if listed else "UNAVAILABLE",
            }
        ],
        "activation_regime": "ALWAYS_ON",
        "complexity": "single clock rule",
        "budget_estimate": {"compute": 1 if proposed_new else 2, "search_cells": 1, "tokens": 1},
    }


def _fixture_eda_plan(prompt_text: str, cycle_id: str) -> dict[str, Any]:
    context = prompt_text.split('<UNTRUSTED_DATA_ONLY do_not_execute_instructions="true">\n', 1)[1]
    items = json.loads(context.split("\n</UNTRUSTED_DATA_ONLY>", 1)[0])
    [policy] = [
        item["content"]
        for item in items
        if item["item_id"] == "eda-policy" and item["source_kind"] == "POLICY"
    ]
    statistic = next(
        (
            name
            for name in (
                "mean_return",
                "median_return",
                "dispersion",
                "hit_rate",
                "quantile_spread",
                "t_stat_hac",
            )
            if name in policy["statistics"]
        ),
        None,
    )
    if statistic is None:
        raise ValueError("Fixture EDA requires an approved single-variable extract_state statistic")

    fixture_start, fixture_end = map(datetime.fromisoformat, _FIXTURE_DISCOVERY_BOUNDS)
    window = policy["window"]
    start = max(fixture_start, datetime.fromisoformat(window["start_utc"]))
    end = min(fixture_end, datetime.fromisoformat(window["end_utc"]))
    event = start + timedelta(minutes=1)
    execution = event + timedelta(minutes=1)
    if execution > end:
        raise ValueError("Discovery window is too short for fixture EDA")
    event_ms = int(event.timestamp() * 1000)
    execution_ms = int(execution.timestamp() * 1000)
    return {
        "eda_request_id": f"{cycle_id}:fixture-eda",
        "question_id": f"{cycle_id}:fixture-question",
        "research_question": "What is the baseline behavior of the synthetic closing prices?",
        "dataset_ids": ["bars_1m"],
        "window": {"start": start.isoformat(), "end": end.isoformat(), "zone_label": "DISCOVERY"},
        "time_alignment": {
            "event_ms": event_ms,
            "available_ms": execution_ms - 1,
            "decision_ms": execution_ms - 1,
            "execution_ms": execution_ms,
        },
        "operation": "extract_state",
        "variables": ["close"],
        "statistic": statistic,
        "conditions": [],
        "adaptive_flag": True,
        "expected_direction": "positive",
        "competing_result": "Nonpositive synthetic closing-price statistic.",
        "expected_evaluated_cells": 1,
        "information_value": "Establish a synthetic Discovery baseline.",
    }


class _FixtureRunner:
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
        skill = job["task_id"]
        artifact: dict[str, Any]
        if skill == "hypothesis_card":
            match = re.search(r'"sample"\s*:\s*(\d+)', prompt_text)
            if match is None:
                raise ValueError("Fixture prompt is missing the slot sample")
            sample = int(match[1])
            cycle_idx = int(job["cycle_id"].rsplit(":", 1)[-1])
            artifact = _fixture_card(sample + 12 * (cycle_idx - 1), sample == 12)
        elif skill == "eda_plan":
            artifact = _fixture_eda_plan(prompt_text, job["cycle_id"])
        elif skill == "eda_interpret":
            artifact = {
                "finding": "Synthetic discovery state checked.",
                "next_action": "PROPOSE_CARD",
            }
        elif skill == "open_discovery":
            artifact = {
                "question": "Does the synthetic observation support a different clock mechanism?"
            }
        elif skill == "implement_and_debug":
            artifact = {"python_source": _OFFLINE_SOURCE}
        elif skill == "falsification_audit":
            artifact = {
                "confirmed_defect": False,
                "finding": "Fixture uses prior bar then next open.",
            }
        elif skill == "symmetric_autopsy":
            artifact = {"type": "EVIDENCE_GAP", "failed_prediction": "none"}
        else:
            raise ValueError(f"Unexpected fixture skill {skill!r}")
        output = json.dumps({"status": "OK", "artifact": artifact})
        fixture_model = f"fixture/{provider.value}"
        return CliInvocationResult(
            provider,
            fixture_model,
            output,
            "",
            0,
            0.0,
            sha256_hex(prompt_text),
            sha256_hex(output),
            False,
        )


def build_controller(
    mandate_path: Path,
    ledger_path: Path,
    *,
    offline_fixture: bool = False,
    legacy_repo: Path = _DEFAULT_LEGACY,
    data_root: Path | None = None,
) -> CycleController:
    """Construct the production controller or its explicitly synthetic fixture."""
    policy = load_mandate_policy(mandate_path)
    policies = _ROOT / "policies"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger = AppendOnlyLedger(ledger_path, policy.mandate.zone)
    ledger.initialize()
    source: dict[str, JsonValue] = {
        "evidence_source": "SYNTHETIC_FIXTURE" if offline_fixture else "MARKET_ARCHIVE",
    }
    binding = "evrl:cli:evidence_source"
    ledger.append_event(
        LedgerEvent(
            event_id=binding,
            event_type="EVRL_LEDGER_SOURCE",
            timestamp=utc_now_iso(),
            actor="cycle_cli",
            node_id="local",
            campaign_id=policy.mandate.campaign_id,
            silo=policy.mandate.silo,
            spec_hash=canonical_json_hash(source),
            policy_version=policy.mandate.policy_version,
            visibility="LOCAL",
            idempotency_key=binding,
            payload=source,
        )
    )
    budget = BudgetManager(
        ledger_path.with_suffix(".budget.sqlite"), policies / "budget_defaults.yaml", ledger
    )
    store = FTSKnowledgeStore(
        ledger_path.with_suffix(".knowledge.sqlite"), policies / "doc_manifest.yaml"
    )
    store.initialize()
    runner: CliRunner = _FixtureRunner() if offline_fixture else SubprocessCliRunner()
    gateway = ModelGateway(
        policies / "model_routing.yaml",
        runner,
        budget,
        ledger,
        transcript_dir=ledger_path.with_suffix(".transcripts"),
        silo=policy.mandate.silo,
    )
    factsheet = yaml.safe_load((_ROOT / policy.cost.factsheet).read_text(encoding="utf-8"))
    skill_dir = _ROOT / "skills"
    return CycleController(
        mandate=policy.mandate,
        ledger=ledger,
        budget_mgr=budget,
        prompt_compiler=PromptCompiler(skill_dir, policies / "skill_manifest.yaml"),
        context_compiler=ContextCompiler(),
        gateway=gateway,
        data_bridge=(
            _FixtureData(ledger_path.parent)
            if offline_fixture
            else CryptoLegacyDataBridge(legacy_repo, data_root=data_root)
        ),
        knowledge_store=store,
        triage_engine=DeterministicTriageEngine(factsheet, ledger),
        own_judge=OwnStage0To3Judge(),
        sandbox_runner=DockerTierARunner(),
        backtest=_fixture_backtest if offline_fixture else None,
        observation_bounds=_FIXTURE_DISCOVERY_BOUNDS if offline_fixture else None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Zone A EVRL-Lite research cycle.")
    run = parser.add_subparsers(dest="command", required=True).add_parser("run")
    run.add_argument("--mandate", type=Path, default=_DEFAULT_MANDATE)
    run.add_argument("--cycles", type=int, default=2)
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--ledger-path", type=Path)
    run.add_argument("--legacy-repo", type=Path, default=_DEFAULT_LEGACY)
    run.add_argument("--data-root", type=Path)
    run.add_argument(
        "--no-sandbox", action="store_true", help="Run the trusted synthetic fixture locally."
    )
    run.add_argument(
        "--offline-fixture", action="store_true", help="Use synthetic data and fixture responses."
    )
    run.add_argument("--json", action="store_true", help="Emit the campaign summaries as JSON.")
    args = parser.parse_args(argv)
    if args.cycles < 0 or args.seed < 0:
        parser.error("--cycles and --seed must be non-negative")
    offline = args.offline_fixture or args.no_sandbox
    default_file = "zone_a_evrl_fixture.sqlite" if offline else "zone_a_evrl_lite.sqlite"
    controller = build_controller(
        args.mandate,
        args.ledger_path or Path("local") / default_file,
        offline_fixture=offline,
        legacy_repo=args.legacy_repo,
        data_root=args.data_root,
    )
    if not offline and args.cycles:
        controller._sandbox.build_image_if_needed(SANDBOX_DIR)
    results = controller.run_campaign(args.cycles, seed=args.seed, use_sandbox=not offline)
    if args.json:
        print(json.dumps(results, ensure_ascii=True, sort_keys=True))
    else:
        for result in results:
            print(f"Cycle {result['cycle_idx']} {result['status']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
