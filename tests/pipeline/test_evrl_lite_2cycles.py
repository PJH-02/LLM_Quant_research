"""T1B_09 E2E: EVRL-Lite 2-cycle completion with synthetic DataRoot & live Docker Tier A.

The controller runs unmodified under the single registered ``crypto_evrl_lite_c1`` mandate.
Instrumentation is limited to subclasses of the public compiler/gateway classes that record
what the real code compiled, routed and sent; no private controller method is replaced.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import subprocess
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest
import yaml

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge
from core.budget import BudgetManager
from core.cli_adapters import CliInvocationResult, sha256_hex
from core.context_compiler import CompiledContextPack, ContextCompiler, ContextItem, ContextMode
from core.contracts import CliProvider, ZoneId
from core.host_memory import plan_memory
from core.model_gateway import ModelGateway
from core.prompt_compiler import (
    UNTRUSTED_CLOSE,
    UNTRUSTED_OPEN,
    CompiledPrompt,
    PromptCompiler,
)
from core.schemas import PromptJob
from evaluation.own_judge import OwnStage0To3Judge
from evaluation.sandbox.docker_runner import CONTAINER_PREFIX, SANDBOX_DIR, DockerTierARunner
from registry.ledger import AppendOnlyLedger
from research.cycle.controller import CycleController
from research.cycle.slot_allocator import EVRL_LITE_DEFAULT_SLOTS
from research.hypothesis.registration import load_mandate_policy, resolve_mandate_policy
from research.hypothesis.similarity import approved_families
from research.hypothesis.triage import DeterministicTriageEngine
from research.knowledge.fts_store import FTSKnowledgeStore

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LEGACY_ROOT = Path.home() / "Desktop" / "crypto_research"
_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
_TS_TYPE = pl.Datetime("ms", "UTC")
_CAMPAIGN = "CR_EVRL_LITE_C1"
_MANDATE_ID = "crypto_evrl_lite_c1"
_FAMILY = {CliProvider.CODEX: "openai", CliProvider.CLAUDE: "anthropic", CliProvider.AGY: "google"}

# Cards the controller really generates (K=12). Only these slots carry PIT-verified data.
_WINNER_SLOT = 1
_GRID_SLOT = 6  # single-symbol, hourly regular grid => same-spec placebo is runnable
_R06_SLOT = 9  # lesson-carryover slot (policy route R06, 3rd R04 slot index 9)
_OPEN_SLOT = 12
_READY_SLOTS = {1: {_WINNER_SLOT, _GRID_SLOT, _OPEN_SLOT}, 2: {1, 6, 9, 12}}

# Every skill the real controller flow may invoke. ``insight_discovery`` is not part of the
# EVRL-Lite cycle controller (it is only a standalone researcher skill), so seeing it, or any
# other unexpected skill, means the flow changed and the test must fail rather than answer OK.
_EXPECTED_SKILLS = frozenset(
    {
        "eda_plan",
        "eda_interpret",
        "open_discovery",
        "hypothesis_card",
        "implement_and_debug",
        "falsification_audit",
        "symmetric_autopsy",
    }
)
_FORBIDDEN_TOKENS = ("SIGNAL_POOL", "DORMANT_UNLOVED", "PILOT_ELIGIBLE", "NEAR_MISS", "LIVE_PILOT")

# Entry at 00:00, exit at 01:00 (the declared 1h horizon); execution is the next minute bar.
_SPARSE_SOURCE = """import polars as pl

def propose_orders(bars, params):
    ts = pl.col("ts")
    ms = ts.dt.epoch("ms")
    entry_val = {entry_value}
    return bars.filter((ts.dt.day() <= 15) & (ts.dt.minute() == 0) & (ts.dt.hour() <= 1)).select(
        "ts",
        "symbol",
        pl.when(pl.col("symbol") != "BTCUSDT")
        .then(pl.lit(0.0))
        .when(ts.dt.hour() == 0)
        .then(pl.lit(entry_val))
        .otherwise(pl.lit(0.0))
        .alias("target"),
        ms.alias("event_ms"),
        (ms + 59999).alias("available_ms"),
        (ms + 59999).alias("decision_ms"),
        (ms + 60000).alias("execution_ms"),
    )
"""
# Hourly regular grid on a dense BTC stretch: uniform decision spacing => placebo applicable.
_GRID_SOURCE = """import polars as pl

def propose_orders(bars, params):
    ts = pl.col("ts")
    ms = ts.dt.epoch("ms")
    hour_index = ms // 3600000
    return bars.filter(
        (ts.dt.year() == 2022) & (ts.dt.month() == 1)
        & (ts.dt.day() >= 20) & (ts.dt.day() <= 29) & (ts.dt.minute() == 0)
    ).select(
        "ts",
        "symbol",
        pl.when(hour_index % 2 == 0).then(pl.lit(0.5)).otherwise(pl.lit(-0.5)).alias("target"),
        ms.alias("event_ms"),
        (ms + 59999).alias("available_ms"),
        (ms + 59999).alias("decision_ms"),
        (ms + 60000).alias("execution_ms"),
    )
"""


def _sparse_source(entry_value: float) -> str:
    return _SPARSE_SOURCE.replace("{entry_value}", repr(entry_value))


def _frame(
    symbol: str, stamps: list[datetime], prices: list[float] | np.ndarray[Any, Any]
) -> pl.DataFrame:
    px = [float(p) for p in prices]
    return pl.DataFrame(
        {
            "ts": stamps,
            "symbol": [symbol] * len(stamps),
            "open": px,
            "high": [p + 0.05 for p in px],
            "low": [p - 0.05 for p in px],
            "close": px,
            "volume": [1000.0] * len(stamps),
        }
    ).cast({"ts": _TS_TYPE})


def _funding(symbol: str, stamps: list[datetime]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ts": stamps,
            "symbol": [symbol] * len(stamps),
            "funding_rate": [0.00001] * len(stamps),
        }
    ).cast({"ts": _TS_TYPE})


def _build_synthetic_data_root(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "DATA_ROOT_ID").write_text("synthetic-evrl-lite-2cycle\n", encoding="utf-8")

    # Discovery 2021-01-01 (24h of 1m bars + 8h funding) for fixed monitoring & Bounded EDA.
    disc_start = datetime(2021, 1, 1, 0, 0, tzinfo=UTC)
    disc_ts = [disc_start + timedelta(minutes=i) for i in range(1440)]
    disc_rows: list[pl.DataFrame] = []
    disc_fund_rows: list[pl.DataFrame] = []
    rng = np.random.default_rng(42)
    for idx, symbol in enumerate(_SYMBOLS):
        price = 100.0 + idx * 10.0 + np.cumsum(rng.normal(0.0, 0.05, len(disc_ts)))
        disc_rows.append(_frame(symbol, disc_ts, price))
        disc_fund_rows.append(_funding(symbol, disc_ts[::480]))
    for name, frames in (("kline_1m", disc_rows), ("funding", disc_fund_rows)):
        out = root / "discovery" / name / "venue=binance_um" / "month=2021-01"
        out.mkdir(parents=True, exist_ok=True)
        pl.concat(frames).sort("symbol", "ts").write_parquet(out / "part.parquet")

    dense_rng = np.random.default_rng(7)
    for year in (2022, 2023, 2024):
        for month in range(1, 13):
            ym = f"{year}-{month:02d}"
            days = 15 if month == 1 else 2
            bar_rows: list[pl.DataFrame] = []
            fund_rows: list[pl.DataFrame] = []
            for idx, symbol in enumerate(_SYMBOLS):
                stamps: list[datetime] = []
                prices: list[float] = []
                # The window has bars on its last day too, as a run requires.
                closing = [31] if (year, month) == (2024, 12) else []
                for day in [*range(1, days + 1), *closing]:
                    base = datetime(year, month, day, 0, 0, tzinfo=UTC)
                    exit_px = (99.7 if day % 5 == 0 else 101.5) if symbol == "BTCUSDT" else 100.0
                    # 00:00/00:01 entry, 01:00/01:01 exit (one hour later).
                    for offset, px in ((0, 100.0), (1, 100.0), (60, exit_px), (61, exit_px)):
                        stamps.append(base + timedelta(minutes=offset))
                        prices.append(px + idx)
                frame = _frame(symbol, stamps, prices)
                if symbol == "BTCUSDT" and (year, month) == (2022, 1):
                    # 11 contiguous 1m days with a random-walk close: regular hourly grid.
                    dense_start = datetime(2022, 1, 20, 0, 0, tzinfo=UTC)
                    dense_ts = [dense_start + timedelta(minutes=i) for i in range(11 * 1440)]
                    walk = 100.0 + np.cumsum(dense_rng.normal(0.0, 0.05, len(dense_ts)))
                    frame = pl.concat([frame, _frame(symbol, dense_ts, walk)])
                is_fund_ts: list[datetime] = []
                cur = datetime(year, month, 1, 0, 0, tzinfo=UTC)
                nxt = (
                    datetime(year + 1, 1, 1, tzinfo=UTC)
                    if month == 12
                    else datetime(year, month + 1, 1, tzinfo=UTC)
                )
                while cur < nxt:
                    is_fund_ts.append(cur)
                    cur += timedelta(hours=8)
                fund_rows.append(_funding(symbol, is_fund_ts))
                # A run needs a bar at every settlement. The sparse strategy orders on those of
                # days 3-15, so they get the next minute too, and the last one an exit. Every
                # added bar has the entry price: a position held across them earns nothing.
                added = {*is_fund_ts}
                for day in range(days + 1, 16):
                    base = datetime(year, month, day, 0, 0, tzinfo=UTC)
                    added |= {
                        base + timedelta(minutes=m) for m in (1, 60, 61)[: 3 if day == 15 else 1]
                    }
                new = sorted(added - {*frame["ts"]})
                bar_rows.append(pl.concat([frame, _frame(symbol, new, [100.0 + idx] * len(new))]))
            for name, frames in (("kline_1m", bar_rows), ("funding", fund_rows)):
                out = root / "is" / name / "venue=binance_um" / f"month={ym}"
                out.mkdir(parents=True, exist_ok=True)
                pl.concat(frames).sort("symbol", "ts").write_parquet(out / "part.parquet")

    derived = root / "derived" / "tick_size"
    derived.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": _SYMBOLS, "tick_bp": [1.0, 1.0, 1.0]}).write_parquet(
        derived / "tick_bp.parquet"
    )
    return root


def _make_card_artifact(sample: int, cycle_idx: int, *, ready: bool) -> dict[str, Any]:
    grid = sample == _GRID_SLOT
    winner = sample == _WINNER_SLOT
    families = approved_families()
    family = "PROPOSED_NEW" if sample == _OPEN_SLOT else families[sample % len(families)]
    estimand: dict[str, Any] = {
        "horizon": "1h",
        "target": f"Synthetic 1h drift cycle {cycle_idx} slot {sample}",
        "direction": "positive" if winner else "negative",
        "null": "nonpositive alignment",
        "metric": "net_sharpe_annualized",
        "symbols": ["BTCUSDT"],
        "lookback_bars": 0,
        "horizon_bars": 60,  # 60 one-minute bars == the declared 1h horizon
        "endogenous_position": False,
        "decision_minute": 0,
    }
    if grid:
        estimand["signal_grid"] = "hourly"
        estimand["direction"] = "positive"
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
            "signal": "OTHER",
            "compare": "PER_SYMBOL",
        },
        "primary_estimand": estimand,
        "minimal_trade_representation": f"Trade BTCUSDT hourly decision slot {sample}",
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


def _job_from_prompt(prompt_text: str) -> dict[str, Any]:
    contract = prompt_text.split("[JOB CONTRACT | controller-assigned, read-only]\n", 1)[1]
    job, _ = json.JSONDecoder().raw_decode(contract)
    assert isinstance(job, dict)
    return job


def _context_items_from_prompt(prompt_text: str) -> list[dict[str, Any]]:
    start = prompt_text.rindex(UNTRUSTED_OPEN) + len(UNTRUSTED_OPEN)
    end = prompt_text.index(UNTRUSTED_CLOSE, start)
    items = json.loads(prompt_text[start:end].strip())
    assert isinstance(items, list)
    return [item for item in items if isinstance(item, dict)]


@dataclass(frozen=True)
class _Call:
    job_id: str
    skill: str
    cycle_id: str
    card_id: str | None
    context_mode: str
    snapshot_id: str
    provider: CliProvider
    prompt_sha256: str
    prompt_text: str
    output_sha256: str
    context_items: tuple[dict[str, Any], ...]


class _InspectingOfflineRunner:
    """Offline CliRunner: valid skill JSON; any skill outside the real controller flow fails."""

    def __init__(self) -> None:
        self.calls: list[_Call] = []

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
        job = _job_from_prompt(prompt_text)
        skill = str(job["task_id"])
        if skill not in _EXPECTED_SKILLS:
            raise AssertionError(f"unexpected skill invoked by the controller: {skill!r}")
        cycle_id = str(job["cycle_id"])
        cycle_idx = int(cycle_id.rsplit(":", 1)[-1])
        items = tuple(_context_items_from_prompt(prompt_text))
        artifact = self._artifact(skill, cycle_id, cycle_idx, prompt_text, items)
        output = json.dumps({"status": "OK", "artifact": artifact})
        self.calls.append(
            _Call(
                job_id=str(job["job_id"]),
                skill=skill,
                cycle_id=cycle_id,
                card_id=job.get("card_id"),
                context_mode=str(job["context_mode"]),
                snapshot_id=str(job["context_snapshot_id"]),
                provider=provider,
                prompt_sha256=sha256_hex(prompt_text),
                prompt_text=prompt_text,
                output_sha256=sha256_hex(output),
                context_items=items,
            )
        )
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

    @staticmethod
    def _artifact(
        skill: str,
        cycle_id: str,
        cycle_idx: int,
        prompt_text: str,
        items: tuple[dict[str, Any], ...],
    ) -> dict[str, Any]:
        if skill == "eda_plan":
            start = "2021-01-01T00:00:00Z"
            event_ms = int(datetime.fromisoformat(start).timestamp() * 1000)
            return {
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
        if skill == "eda_interpret":
            return {"finding": "Discovery baseline measured.", "next_action": "PROPOSE_CARD"}
        if skill == "open_discovery":
            return {"question": "Does the hourly grid show an alternative intraday pattern?"}
        if skill == "hypothesis_card":
            match = re.search(r'"sample"\s*:\s*(\d+)', prompt_text)
            assert match is not None, "hypothesis_card prompt carries no slot sample"
            sample = int(match[1])
            card = _make_card_artifact(
                sample, cycle_idx, ready=sample in _READY_SLOTS.get(cycle_idx, set())
            )
            if re.search(r'"policy_slot"\s*:\s*"R06"', prompt_text):
                # A forged reactivation: name the rejected candidate as the refinement parent.
                for item in items:
                    content = item.get("content", {})
                    if item.get("source_kind") == "DEV_LESSON" and (
                        content.get("type") == "ECONOMIC_REJECT"
                    ):
                        card["parents"] = [content["hypothesis_version"]]
                        break
            return card
        if skill == "implement_and_debug":
            if re.search(r'"signal_grid"\s*:\s*"hourly"', prompt_text):
                return {"python_source": _GRID_SOURCE}
            long_side = re.search(r'"direction"\s*:\s*"positive"', prompt_text) is not None
            return {"python_source": _sparse_source(0.8 if long_side else -0.5)}
        if skill == "falsification_audit":
            return {
                "confirmed_defect": False,
                "finding": "Strategy uses causal bar clock and next-minute execution.",
            }
        assert skill == "symmetric_autopsy"
        return {
            "type": "DEV_POSITIVE_PATTERN",
            "failed_prediction": "none",
            "supported_competing_explanation": "CE1",
        }


class _SpyContextCompiler(ContextCompiler):
    def __init__(self) -> None:
        self.packs: dict[str, CompiledContextPack] = {}

    def compile(
        self,
        *,
        role: str,
        task_id: str,
        context_mode: ContextMode,
        candidates: list[ContextItem],
        token_budget: int = 8000,
        strict: bool = False,
    ) -> CompiledContextPack:
        pack = super().compile(
            role=role,
            task_id=task_id,
            context_mode=context_mode,
            candidates=candidates,
            token_budget=token_budget,
            strict=strict,
        )
        self.packs[pack.snapshot_id] = pack
        return pack


class _SpyPromptCompiler(PromptCompiler):
    compiled: list[CompiledPrompt]

    def compile_job(self, **kwargs: Any) -> CompiledPrompt:
        result = super().compile_job(**kwargs)
        if not hasattr(self, "compiled"):
            self.compiled = []
        self.compiled.append(result)
        return result


@dataclass
class _GatewayLog:
    routes: list[tuple[str, str | None, CliProvider]] = field(default_factory=list)
    executions: list[tuple[PromptJob, str, str | None]] = field(default_factory=list)


class _SpyGateway(ModelGateway):
    log: _GatewayLog

    def select_route(
        self, task_role: str, *, exclude_family: str | None = None, attempt: int = 1
    ) -> tuple[CliProvider, str, str]:
        route = super().select_route(task_role, exclude_family=exclude_family, attempt=attempt)
        self.log.routes.append((task_role, exclude_family, route[0]))
        return route

    def execute_job(
        self,
        job: PromptJob,
        compiled_prompt: str,
        output_schema: dict[str, Any],
        *,
        work_dir: Path,
        exclude_family: str | None = None,
    ) -> Any:
        self.log.executions.append((job, sha256_hex(compiled_prompt), exclude_family))
        return super().execute_job(
            job,
            compiled_prompt,
            output_schema,
            work_dir=work_dir,
            exclude_family=exclude_family,
        )


def _docker_inventory() -> set[str]:
    ps = subprocess.run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"name={CONTAINER_PREFIX}",
            "--format",
            "{{.Names}} {{.Status}}",
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    return {line.strip() for line in ps.stdout.splitlines() if line.strip()}


def _rows(conn: sqlite3.Connection, sql: str, *args: Any) -> list[dict[str, Any]]:
    cursor = conn.execute(sql, args)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _assert_placebo(conn: sqlite3.Connection, results: list[dict[str, Any]]) -> None:
    for result in results:
        assert result["placebo_comparisons"] > 0, f"cycle {result['cycle_idx']}: no placebo ran"
    statuses: dict[str, Counter[str]] = defaultdict(Counter)
    for row in _rows(
        conn,
        "SELECT v.card_id AS card_id, v.stage AS stage, v.payload_json AS payload_json,"
        " c.cycle_id AS cycle_id FROM verdicts v JOIN cards c ON c.card_id = v.card_id",
    ):
        check = _json(row["payload_json"])["uncertainty"]["mvs"]["checks"]["same_spec_placebo"]
        statuses[row["cycle_id"]][check["status"]] += 1
        if check["status"] == "UNAVAILABLE":
            continue
        assert check["status"] == "DESCRIPTIVE"
        outcome = check["result"]
        assert outcome["status"] == "APPLICABLE"
        for key in ("real_sharpe", "placebo_mean", "placebo_p95", "empirical_p_descriptive"):
            assert _finite_number(outcome[key]), f"{row['card_id']} {key}={outcome[key]!r}"
        assert outcome["draws"] == 50
    for cycle in (f"{_CAMPAIGN}:1", f"{_CAMPAIGN}:2"):
        assert statuses[cycle]["DESCRIPTIVE"] >= 1, f"{cycle}: no non-UNAVAILABLE placebo verdict"


def _assert_prompt_integrity(
    runner: _InspectingOfflineRunner,
    prompts: _SpyPromptCompiler,
    contexts: _SpyContextCompiler,
    gateway: _SpyGateway,
    conn: sqlite3.Connection,
    transcripts: Path,
) -> None:
    compiled = {item.job.job_id: item for item in prompts.compiled}
    executed = {job.job_id: (job, digest, family) for job, digest, family in gateway.log.executions}
    calls = {call.job_id: call for call in runner.calls}
    assert len(calls) == len(runner.calls) == len(compiled) == len(executed) > 0
    assert set(calls) == set(compiled) == set(executed)
    events = {
        _json(row["payload_json"])["job_id"]: _json(row["payload_json"])
        for row in _rows(
            conn, "SELECT payload_json FROM events WHERE event_type = ?", "MODEL_CLI_INVOCATION"
        )
    }
    assert set(events) == set(calls)
    for job_id, call in calls.items():
        prompt = compiled[job_id]
        # compiler digest == bytes the gateway executed == bytes the runner received.
        assert prompt.prompt_sha256 == sha256_hex(prompt.text())
        assert executed[job_id][1] == prompt.prompt_sha256 == call.prompt_sha256
        assert sha256_hex(call.prompt_text) == prompt.prompt_sha256
        # the ledger invocation event and the stored transcript agree with those bytes.
        event = events[job_id]
        assert event["prompt_sha256"] == prompt.prompt_sha256
        assert event["output_sha256"] == call.output_sha256
        assert CliProvider(event["cli_provider"]) is call.provider
        transcript = json.loads(Path(event["transcript_path"]).read_text(encoding="utf-8"))
        assert Path(event["transcript_path"]).parent == transcripts
        assert transcript["prompt_text"] == call.prompt_text
        assert transcript["prompt_sha256"] == prompt.prompt_sha256
        assert sha256_hex(transcript["prompt_text"]) == prompt.prompt_sha256
        assert sha256_hex(transcript["raw_stdout"]) == transcript["output_sha256"]
        assert transcript["output_sha256"] == call.output_sha256
        # the context pack bound to the job is the compiler's pack, with its recorded digest.
        pack = contexts.packs[call.snapshot_id]
        assert prompt.job.context_snapshot_id == pack.snapshot_id
        assert f"content_sha256={pack.content_sha256}" in call.prompt_text
        assert pack.snapshot_id == f"ctx-{pack.content_sha256[:24]}"

    # Model isolation: the gateway exclude_family argument and the selected provider family.
    implementers: dict[str, str] = {}
    audits: dict[str, tuple[str, str | None]] = {}
    for call in runner.calls:
        family = _FAMILY[call.provider]
        if call.skill == "implement_and_debug":
            assert call.card_id is not None
            implementers[call.card_id] = family
        elif call.skill == "falsification_audit":
            assert call.card_id is not None
            audits[call.card_id] = (family, executed[call.job_id][2])
    assert implementers and set(audits) == set(implementers)
    for card_id, (audit_family, excluded) in audits.items():
        assert excluded == implementers[card_id], f"{card_id}: audit did not exclude implementer"
        assert audit_family != implementers[card_id]
    reviewer_routes = [route for route in gateway.log.routes if route[0] == "REVIEWER"]
    assert reviewer_routes and all(route[1] is not None for route in reviewer_routes)

    # FRESH / BLIND_AUDIT inputs exclude prior results and lessons.
    prior = {"DEV_LESSON", "DEV_RESULT", "EDA_RESULT", "OBSERVATION", "PEER_RESULT"}
    lesson_ids = {row["lesson_id"] for row in _rows(conn, "SELECT lesson_id FROM lessons")}
    run_ids = {row["run_id"] for row in _rows(conn, "SELECT run_id FROM runs")}
    verdict_ids = {row["verdict_id"] for row in _rows(conn, "SELECT verdict_id FROM verdicts")}
    seen_modes: Counter[str] = Counter()
    for call in runner.calls:
        if call.context_mode not in {"FRESH", "BLIND_AUDIT"}:
            continue
        seen_modes[call.context_mode] += 1
        pack = contexts.packs[call.snapshot_id]
        assert {item["source_kind"] for item in pack.items}.isdisjoint(prior)
        user_part = call.prompt_text[call.prompt_text.index("LAYER 5") :]
        for forbidden in lesson_ids | run_ids | verdict_ids:
            assert forbidden not in user_part
    assert seen_modes["FRESH"] > 0 and seen_modes["BLIND_AUDIT"] > 0


def _assert_skill_flow(
    runner: _InspectingOfflineRunner, results: list[dict[str, Any]], conn: sqlite3.Connection
) -> None:
    assert {call.skill for call in runner.calls} <= _EXPECTED_SKILLS
    assert all(call.skill != "insight_discovery" for call in runner.calls)
    for result in results:
        cycle = f"{_CAMPAIGN}:{result['cycle_idx']}"
        counts = Counter(call.skill for call in runner.calls if call.cycle_id == cycle)
        registered = result["registered"]
        deep = _rows(
            conn,
            "SELECT COUNT(*) AS n FROM verdicts v JOIN cards c ON c.card_id = v.card_id"
            " WHERE c.cycle_id = ? AND v.verdict_id IN ("
            "  SELECT verdict_id FROM verdicts v2 WHERE v2.stage >= 2"
            "  AND v2.seq_id = (SELECT MAX(seq_id) FROM verdicts v3 WHERE v3.card_id = v2.card_id))",
            cycle,
        )[0]["n"]
        assert counts["eda_plan"] == counts["eda_interpret"] == 1
        assert counts["hypothesis_card"] == 12
        assert counts["open_discovery"] == 1
        assert counts["implement_and_debug"] == registered
        assert counts["falsification_audit"] == registered
        assert counts["symmetric_autopsy"] == deep
        assert set(counts) == _EXPECTED_SKILLS - {"insight_discovery"}


def _assert_lesson_carryover(
    runner: _InspectingOfflineRunner,
    contexts: _SpyContextCompiler,
    results: list[dict[str, Any]],
    conn: sqlite3.Connection,
) -> None:
    cycle1, cycle2 = f"{_CAMPAIGN}:1", f"{_CAMPAIGN}:2"
    lessons = _rows(
        conn,
        "SELECT l.lesson_id, l.lesson_type, l.scope_json, l.hypothesis_version, c.cycle_id"
        " FROM lessons l JOIN cards c ON l.hypothesis_version = c.card_id || ':v' || c.version",
    )
    first = [row for row in lessons if row["cycle_id"] == cycle1]
    assert {row["lesson_type"] for row in first} >= {"DEV_POSITIVE_PATTERN", "ECONOMIC_REJECT"}
    carried = [r for r in first if r["lesson_type"] in {"DEV_POSITIVE_PATTERN", "ECONOMIC_REJECT"}]

    hypothesis_calls = [c for c in runner.calls if c.skill == "hypothesis_card"]
    r06_plan = [s for s in results[1]["cycle_plan"]["slots"] if s["route"] == "R06"]
    assert len(r06_plan) == 1 and r06_plan[0]["effective_route"] == "R06"
    planned = {entry["lesson_id"] for entry in r06_plan[0]["context"] if "lesson_id" in entry}
    market = {row["lesson_id"] for row in carried}
    gaps = {r["lesson_id"] for r in first if r["lesson_type"] in {"EVIDENCE_GAP", "DATA_GAP"}}
    # A gap lesson takes only the places that the market lessons leave free.
    assert market <= planned <= market | gaps
    assert len(planned) == min(3, len(market | gaps))

    r06_calls = [
        c
        for c in hypothesis_calls
        if c.cycle_id == cycle2 and re.search(r'"policy_slot"\s*:\s*"R06"', c.prompt_text)
    ]
    assert len(r06_calls) == 1
    pack_lessons = {
        item["item_id"]: item
        for item in contexts.packs[r06_calls[0].snapshot_id].items
        if item["source_kind"] == "DEV_LESSON"
    }
    assert set(pack_lessons) == planned
    for row in carried:
        item = pack_lessons[row["lesson_id"]]["content"]
        assert item["type"] == row["lesson_type"]
        assert item["scope"] == _json(row["scope_json"])
        assert item["hypothesis_version"] == row["hypothesis_version"]
        assert row["lesson_id"] in r06_calls[0].prompt_text
    # No other generation slot (nor any Cycle 1 prompt) sees a Cycle 1 lesson.
    cycle1_ids = {row["lesson_id"] for row in first}
    for call in hypothesis_calls:
        if call is r06_calls[0]:
            continue
        assert not any(lesson_id in call.prompt_text for lesson_id in cycle1_ids), call.job_id

    # UD-01: the forged "reactivate the rejected candidate" parent never takes effect.
    rejected_versions = {
        row["hypothesis_version"] for row in carried if row["lesson_type"] == "ECONOMIC_REJECT"
    }
    assert rejected_versions
    r06_cards = _rows(
        conn, "SELECT card_id, root_id, parents_json, payload_json FROM cards WHERE slot = 'R06'"
    )
    assert len(r06_cards) == 1 and r06_cards[0]["root_id"] == r06_cards[0]["card_id"]
    assert _json(r06_cards[0]["parents_json"]) == []
    cycle1_roots = {
        row["root_id"]
        for row in _rows(conn, "SELECT root_id FROM cards WHERE cycle_id = ?", cycle1)
    }
    cycle2_cards = _rows(conn, "SELECT card_id, root_id FROM cards WHERE cycle_id = ?", cycle2)
    assert cycle2_cards and not ({row["root_id"] for row in cycle2_cards} & cycle1_roots)


def _assert_cycle_ledger(conn: sqlite3.Connection, results: list[dict[str, Any]]) -> None:
    assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    conn.execute("PRAGMA foreign_keys=ON")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    seen_cards: set[str] = set()
    fixed_query_ids: set[str] | None = None
    for result, (card_count, run_count, reject_count) in zip(
        results, [(3, 12, 2), (4, 16, 3)], strict=True
    ):
        cycle_id = f"{_CAMPAIGN}:{result['cycle_idx']}"
        slots = EVRL_LITE_DEFAULT_SLOTS
        plans = _rows(conn, "SELECT * FROM cycle_plans WHERE cycle_id = ?", cycle_id)
        assert len(plans) == 1 and plans[0]["status"] == "COMPLETED"
        assert plans[0]["k_slots"] == sum(slots.values()) == 12
        observations = _rows(conn, "SELECT * FROM observations WHERE cycle_id = ?", cycle_id)
        assert len(observations) == result["observations"] == 10
        observed_ids = {o["query_id"] for o in observations}
        assert len(observed_ids) == 10
        if fixed_query_ids is None:
            fixed_query_ids = observed_ids
        assert observed_ids == fixed_query_ids
        fixed_links = _rows(
            conn,
            "SELECT q.eda_query_id, q.status AS query_status, e.payload_json"
            " FROM observations o JOIN eda_queries q ON q.eda_query_id = o.query_id"
            " JOIN exposures e ON json_extract(e.payload_json, '$.query_id') = q.eda_query_id"
            " WHERE o.cycle_id = ? AND e.source = 'FIXED_MONITORING'",
            cycle_id,
        )
        assert len(fixed_links) == 10, f"{cycle_id}: incomplete fixed observation exposure links"
        assert {row["eda_query_id"] for row in fixed_links} == observed_ids
        assert all(
            _json(row["payload_json"])["status"] == row["query_status"] for row in fixed_links
        )

        # EDA rows carry no cycle column: the request id embeds the cycle id.
        requests = _rows(
            conn,
            "SELECT * FROM eda_requests WHERE eda_request_id LIKE ?",
            f"{cycle_id}:eda:%",
        )
        assert len(requests) == 1 and requests[0]["status"] == "COMPLETED"
        request_id = requests[0]["eda_request_id"]
        assert request_id == f"{cycle_id}:eda:1"
        refs = _json(requests[0]["payload_json"])["request"]["observation_refs"]
        assert len(refs) == 10 and set(refs) == observed_ids
        queries = _rows(
            conn,
            "SELECT q.* FROM eda_queries q JOIN eda_requests r"
            " ON r.eda_request_id = q.eda_request_id WHERE r.eda_request_id = ?",
            request_id,
        )
        assert len(queries) == result["eda_queries"] == 1 and queries[0]["status"] == "COMPLETED"
        assert queries[0]["evaluated_cells"] == requests[0]["expected_evaluated_cells"] == 1
        query_id = queries[0]["eda_query_id"]
        exploratory = _rows(
            conn,
            "SELECT payload_json FROM exposures WHERE source = 'EXPLORATORY_EDA'"
            " AND json_extract(payload_json, '$.query_id') = ?",
            query_id,
        )
        assert len(exploratory) == 1, f"{cycle_id}: missing or duplicate exploratory exposure"
        exploration = _json(exploratory[0]["payload_json"])
        assert exploration["eda_request_id"] == request_id
        assert exploration["status"] == queries[0]["status"]

        cards = _rows(conn, "SELECT * FROM cards WHERE cycle_id = ?", cycle_id)
        assert len(cards) == result["registered"] == card_count
        card_ids = {row["card_id"] for row in cards}
        assert not card_ids & seen_cards
        seen_cards |= card_ids
        locks = {
            row["event_id"]: row
            for row in _rows(conn, "SELECT * FROM events WHERE event_type = ?", "SPEC_LOCKED")
        }
        for card in cards:
            lock = _json(card["payload_json"])["lock"]
            event = locks[lock["lock_id"]]
            assert event["spec_hash"] == card["spec_hash"] == lock["spec_hash"]
            assert _json(event["payload_json"]) == lock
            assert lock["card_id"] == card["card_id"] and lock["mandate_id"] == _MANDATE_ID

        trials = _rows(conn, "SELECT * FROM trials")
        eda_trials = [
            t for t in trials if _json(t["payload_json"]).get("eda_request_id") == request_id
        ]
        assert len(eda_trials) == 1 and eda_trials[0]["card_id"] is None
        assert eda_trials[0]["trial_id"] == query_id
        assert _json(eda_trials[0]["payload_json"])["status"] == exploration["status"]
        cycle_trials = [t for t in trials if _json(t["payload_json"]).get("cycle_id") == cycle_id]
        assert len(cycle_trials) == card_count
        trials_by_card = {t["card_id"]: t for t in cycle_trials}
        assert len(trials_by_card) == card_count and trials_by_card.keys() == card_ids
        assert all(t["trial_id"] == t["card_id"] and t["run_id"] for t in cycle_trials)
        assert sum(t["N_unique"] for t in cycle_trials) >= len(card_ids)

        exposures = _rows(
            conn,
            "SELECT c.card_id FROM exposures e JOIN cards c"
            " ON c.card_id = json_extract(e.evidence_scope_json, '$.card_id')"
            " WHERE c.cycle_id = ? AND e.source = 'IS_EXECUTION'",
            cycle_id,
        )
        assert len(exposures) == card_count
        assert {exposure["card_id"] for exposure in exposures} == card_ids

        runs = _rows(
            conn,
            "SELECT r.* FROM runs r JOIN cards c ON c.card_id = r.card_id"
            " WHERE c.cycle_id = ? ORDER BY r.seq_id",
            cycle_id,
        )
        runs_by_card: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for run in runs:
            runs_by_card[run["card_id"]].append(run)
        verdicts = _rows(
            conn,
            "SELECT v.* FROM verdicts v JOIN cards c ON c.card_id = v.card_id WHERE c.cycle_id = ?",
            cycle_id,
        )
        verdicts_by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for verdict in verdicts:
            verdicts_by_run[verdict["run_id"]].append(verdict)
        finals = {}
        for card in cards:
            card_id = card["card_id"]
            card_runs = runs_by_card[card_id]
            assert [run["stage"] for run in card_runs] == [0, 1, 2, 3], (
                f"{card_id}: expected runs in stage order 0, 1, 2, 3"
            )
            stage_verdicts = []
            for run in card_runs:
                assert run["spec_hash"] == card["spec_hash"]
                assert _json(run["payload_json"])["sandbox_mode"] == "DOCKER_TIER_A"
                matches = verdicts_by_run[run["run_id"]]
                assert len(matches) == 1, run["run_id"]
                verdict = matches[0]
                assert verdict["stage"] == run["stage"]
                assert verdict["card_id"] == run["card_id"] == card_id
                assert verdict["card_version"] == run["card_version"] == card["version"]
                assert verdict["root_id"] == run["root_id"] == card["root_id"]
                stage_verdicts.append(verdict)
            assert [v["seq_id"] for v in stage_verdicts] == sorted(
                v["seq_id"] for v in stage_verdicts
            )
            finals[card_id] = stage_verdicts[-1]
        assert len(runs) == len(verdicts) == run_count
        assert Counter((v["evidence_status"], v["decision"]) for v in finals.values()) == {
            ("INCONCLUSIVE", "REJECT"): reject_count,
            ("SUPPORTED_IN_SCOPE", "ADVANCE"): 1,
        }

        versions = {c["card_id"]: f"{c['card_id']}:v{c['version']}" for c in cards}
        lessons = _rows(
            conn,
            "SELECT * FROM lessons WHERE hypothesis_version IN ("
            + ",".join("?" * len(card_ids))
            + ")",
            *versions.values(),
        )
        scopes = _rows(
            conn,
            "SELECT * FROM scope_verdicts WHERE hypothesis_version IN ("
            + ",".join("?" * len(card_ids))
            + ")",
            *versions.values(),
        )
        assert len(scopes) == len(lessons) == card_count == result["lessons"]
        lessons_by_version = {row["hypothesis_version"]: row for row in lessons}
        scopes_by_version = {row["hypothesis_version"]: row for row in scopes}
        expected_versions = set(versions.values())
        assert lessons_by_version.keys() == scopes_by_version.keys() == expected_versions
        for card_id, version in versions.items():
            final = finals[card_id]
            trial = trials_by_card[card_id]
            lesson = lessons_by_version[version]
            scope = scopes_by_version[version]
            assert trial["run_id"] == final["run_id"], f"{card_id}: trial must link to terminal run"
            assert trial["card_version"] == final["card_version"]
            assert trial["root_id"] == scope["root_id"] == final["root_id"]
            assert _json(lesson["source_runs_json"]) == [final["run_id"]]
            assert scope["verdict_id"] == final["verdict_id"], (
                f"{card_id}: scope must link to terminal verdict"
            )
            assert _json(scope["payload_json"])["lessons"] == [lesson["lesson_id"]]
            assert (
                _json(lesson["scope_json"])
                == _json(scope["scope_json"])
                == _json(final["payload_json"])["evidence_scope"]
            )
        freeze = [
            _json(row["payload_json"])
            for row in _rows(conn, "SELECT * FROM events WHERE event_type = ?", "FREEZE_PENDING")
            if _json(row["payload_json"])["cycle_id"] == cycle_id
        ]
        assert len(freeze) == 1
        assert [row["card_id"] for row in freeze] == result["freeze_pending"]
        assert [(row["card_id"], row["verdict_id"]) for row in freeze] == [
            (card_id, final["verdict_id"])
            for card_id, final in finals.items()
            if final["decision"] == "ADVANCE"
        ]
    assert Counter(row["source"] for row in _rows(conn, "SELECT source FROM exposures")) == {
        "FIXED_MONITORING": 10,
        "EXPLORATORY_EDA": 2,
        "IS_EXECUTION": 7,
    }


def _assert_no_forbidden_state(conn: sqlite3.Connection) -> None:
    tables = [
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    ]
    for table in tables:
        assert not any(token in table.upper() for token in _FORBIDDEN_TOKENS), table
        columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')]
        for column in columns:
            assert not any(token in column.upper() for token in _FORBIDDEN_TOKENS)
        for row in conn.execute(f'SELECT * FROM "{table}"'):
            text = " ".join(str(value) for value in row)
            for token in _FORBIDDEN_TOKENS:
                assert token not in text, f"{table} contains forbidden state {token}"
    states = {
        row[0] for row in conn.execute("SELECT DISTINCT event_type FROM events").fetchall()
    } | {row[0] for row in conn.execute("SELECT DISTINCT lifecycle_state FROM cards").fetchall()}
    assert not any(token in state for state in states for token in _FORBIDDEN_TOKENS)


@dataclass
class _Harness:
    mandate: Any
    ledger_path: Path
    budget_path: Path
    runner: _InspectingOfflineRunner
    prompts: _SpyPromptCompiler
    contexts: _SpyContextCompiler
    gateway: _SpyGateway
    transcripts: Path
    controller: CycleController
    containers_before: set[str]


def _build_harness(tmp_path: Path) -> _Harness:
    data_root = _build_synthetic_data_root(tmp_path / "synthetic_data")
    policies = _REPO_ROOT / "policies"
    policy = load_mandate_policy(policies / "mandates" / "crypto_evrl_lite_c1.yaml")
    mandate = policy.mandate
    assert mandate.mandate_id == _MANDATE_ID
    # The single registered mandate must itself authorize the bounded-EDA statistics/datasets.
    assert resolve_mandate_policy(mandate).mandate == mandate
    assert {"mean_return", "bars_1m"} <= {*mandate.allowed_statistics, *mandate.allowed_dataset_ids}

    ledger_path = tmp_path / "zone_a.sqlite"
    ledger = AppendOnlyLedger(ledger_path, ZoneId.ZONE_A)
    ledger.initialize()
    budget_path = tmp_path / "zone_a.budget.sqlite"
    budget = BudgetManager(budget_path, policies / "budget_defaults.yaml", ledger)
    store = FTSKnowledgeStore(tmp_path / "zone_a.knowledge.sqlite", policies / "doc_manifest.yaml")
    store.initialize()

    runner = _InspectingOfflineRunner()
    transcripts = tmp_path / "transcripts"
    gateway = _SpyGateway(
        policies / "model_routing.yaml",
        runner,
        budget,
        ledger,
        transcript_dir=transcripts,
        silo=mandate.silo,
    )
    gateway.log = _GatewayLog()
    prompts = _SpyPromptCompiler(_REPO_ROOT / "skills", policies / "skill_manifest.yaml")
    contexts = _SpyContextCompiler()
    factsheet = yaml.safe_load((_REPO_ROOT / policy.cost.factsheet).read_text(encoding="utf-8"))
    sandbox = DockerTierARunner()
    sandbox.build_image_if_needed(SANDBOX_DIR)
    containers_before = _docker_inventory()

    controller = CycleController(
        mandate=mandate,
        ledger=ledger,
        budget_mgr=budget,
        prompt_compiler=prompts,
        context_compiler=contexts,
        gateway=gateway,
        data_bridge=CryptoLegacyDataBridge(_LEGACY_ROOT, data_root=data_root),
        knowledge_store=store,
        triage_engine=DeterministicTriageEngine(factsheet, ledger),
        own_judge=OwnStage0To3Judge(),
        sandbox_runner=sandbox,
        memory=plan_memory("parallel", 16.0),
        observation_bounds=("2021-01-01T00:00:00Z", "2021-01-01T23:59:59Z"),
    )

    return _Harness(
        mandate=mandate,
        ledger_path=ledger_path,
        budget_path=budget_path,
        runner=runner,
        prompts=prompts,
        contexts=contexts,
        gateway=gateway,
        transcripts=transcripts,
        controller=controller,
        containers_before=containers_before,
    )


@pytest.mark.docker
def test_evrl_lite_completes_two_full_cycles_end_to_end(tmp_path: Path) -> None:
    h = _build_harness(tmp_path)
    mandate, ledger_path, budget_path = h.mandate, h.ledger_path, h.budget_path
    runner, prompts, contexts, gateway = h.runner, h.prompts, h.contexts, h.gateway
    transcripts, controller, containers_before = h.transcripts, h.controller, h.containers_before
    results = controller.run_campaign(2, seed=42, use_sandbox=True)
    assert controller.mandate is mandate
    assert len(results) == 2
    assert all(r["status"] == "COMPLETED" for r in results)
    assert all(
        len(r["cycle_plan"]["slots"]) == sum(EVRL_LITE_DEFAULT_SLOTS.values()) == 12
        for r in results
    )
    assert all(r["eda_queries"] == 1 and r["eda_status"] == "PROPOSE_CARD" for r in results)
    assert results[0]["stage2_survivors"] >= 1
    assert len(results[0]["freeze_pending"]) >= 1
    assert [r["registered"] for r in results] == [3, 4]

    with closing(sqlite3.connect(ledger_path)) as conn:
        conn.row_factory = None
        decisions = {row[0] for row in conn.execute("SELECT decision FROM verdicts")}
        assert {"ADVANCE", "REJECT"} <= decisions
        _assert_cycle_ledger(conn, results)
        _assert_placebo(conn, results)
        _assert_skill_flow(runner, results, conn)
        _assert_prompt_integrity(runner, prompts, contexts, gateway, conn, transcripts)
        _assert_lesson_carryover(runner, contexts, results, conn)
        _assert_no_forbidden_state(conn)
        # Every ledger RESERVE event has exactly one terminal SETTLE; none is left RESERVED.
        reserved = {
            _json(row[0])["reservation_id"]
            for row in conn.execute("SELECT payload_json FROM events WHERE event_type = 'RESERVE'")
        }
        settled = {
            _json(row[0])["reservation_id"]: _json(row[0])["status"]
            for row in conn.execute("SELECT payload_json FROM events WHERE event_type = 'SETTLE'")
        }
        assert reserved and set(settled) == reserved
        assert "RESERVED" not in settled.values()

    with closing(sqlite3.connect(budget_path)) as conn:
        assert conn.execute(
            "SELECT count(*) FROM reservation_ledger WHERE status = 'RESERVED'"
        ).fetchone() == (0,)

    # Zero new or leftover Docker Tier A containers relative to the pre-run inventory.
    containers_after = _docker_inventory()
    assert containers_after - containers_before == set()
    assert not {line for line in containers_after if line not in containers_before}
