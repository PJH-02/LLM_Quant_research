"""Command line for the Own Zone A EVRL controller and its human-gated freeze/Zone B steps.

``run`` executes EVRL cycles (``--mode lite|full``). The other subcommands chain one
candidate from ``FREEZE_PENDING`` to a Candidate Report, each step a separate, explicit
invocation: ``freeze-request`` (export the exact Stage 3 strategy bytes, lock the cohort,
build the request a human signs offline), ``freeze-approve`` (verify the signature and record
``FROZEN``), ``zone-b-eval`` (register the frozen cohort with the Zone A exposure ledger
pinned, run it in the sandbox, judge, release and issue the signed handoff) and
``finalize-report``. Nothing here submits anywhere or writes outside the given paths.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

import numpy as np
import polars as pl
import yaml
from pydantic import JsonValue, ValidationError

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge
from core.budget import BudgetManager
from core.cli_adapters import CliInvocationResult, CliRunner, SubprocessCliRunner, sha256_hex
from core.clock import utc_now_iso
from core.context_compiler import ContextCompiler
from core.contracts import CliProvider, OwnLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import QuantOSException, ZoneAccessDeniedError
from core.host_memory import MemoryMode, MemoryPlan, detect_memory_gb, plan_memory
from core.model_gateway import ModelGateway
from core.paths import REPO_ROOT as _ROOT
from core.prompt_compiler import EvrlMode, PromptCompiler
from core.schemas import BudgetDelta, CohortContract, HypothesisCard, LedgerEvent
from core.zones import ZonePaths, assert_zone_boundary, load_zone_config
from evaluation.candidate_report import (
    GRADE_PREFIX,
    CandidateReportInputs,
    build_candidate_report,
)
from evaluation.cohort import LocalCohortManager
from evaluation.freeze import (
    OUTCOME_EVENT_TYPE,
    FreezeApprovalError,
    FreezeWorkflow,
    FrozenBundle13,
    HumanFreezeAuthorization,
    build_freeze_authorization_request,
    bundle_digest,
    bundle_plain,
    read_frozen,
    require_oos_cohort,
    require_zone_a,
    versioned_events,
)
from evaluation.freeze_trust import load_trust_anchors
from evaluation.own_judge import OwnStage0To3Judge
from evaluation.sandbox.docker_runner import SANDBOX_DIR, DockerTierARunner
from evaluation.zone_b.freeze_handoff import issue_freeze_handoff, require_approved_terms
from evaluation.zone_b.trusted_judge import (
    ZoneBTrustedJudge,
    completion_event,
    recorded_verdict,
)
from evaluation.zone_b.trusted_runner import (
    RestrictedSubprocessRunner,
    ZoneBTrustedRunner,
    load_registration,
    recorded_result,
    register_frozen_cohort,
    require_registration,
    system_clock,
)
from registry.ledger import AppendOnlyLedger
from research.diagnosis.retrospective import ProceduralRetrospectiveEngine
from research.hypothesis.registration import MandatePolicy, load_mandate_policy
from research.hypothesis.triage import DeterministicTriageEngine
from research.knowledge.fts_store import FTSKnowledgeStore
from research.map import DeterministicResearchMap

from .controller import _OFFLINE_SOURCE, CycleController, _on_settlement_minutes
from .reopen_audit import ReopenAuditor

_DEFAULT_MANDATE = _ROOT / "policies/mandates/crypto_evrl_lite_c1.yaml"
_DEFAULT_ROUTING = _ROOT / "policies/model_routing.yaml"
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
        if dataset == "funding" and logical_window == "is":
            count = (end - start) // timedelta(minutes=1) + 1  # no settlement may be missing
        timestamps = [start + timedelta(minutes=i) for i in range(0, count - 1, step)]
        # Keep the final minute available for an order placed during the preceding hour.
        if dataset == "bars_1m":
            timestamps.append(start + timedelta(minutes=count - 1))
            if logical_window == "is":
                # Then one bar per funding settlement, and the last minute: a real run stops
                # when either is missing.
                closing = end.replace(second=0, microsecond=0)
                settled = range(count + -count % 480, (end - start) // timedelta(minutes=1), 480)
                timestamps.extend(start + timedelta(minutes=i) for i in settled)
                if closing > timestamps[-1]:
                    timestamps.append(closing)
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
    family = "PROPOSED_NEW" if proposed_new else "session_clock_transition"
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


@dataclass(frozen=True)
class _Parts:
    """The shared Zone A components one controller (or retrospective) is built from."""

    policy: MandatePolicy
    ledger: AppendOnlyLedger
    budget: BudgetManager
    store: FTSKnowledgeStore
    gateway: ModelGateway
    prompts: PromptCompiler
    contexts: ContextCompiler


def _parts(
    mandate_path: Path,
    ledger_path: Path,
    *,
    offline_fixture: bool,
    seed_knowledge: bool,
    evrl_mode: EvrlMode,
    routing_config: Path = _DEFAULT_ROUTING,
) -> _Parts:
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
    if seed_knowledge:
        # Idempotent: atoms already indexed are left untouched.
        store.seed_default_atoms()
    runner: CliRunner = _FixtureRunner() if offline_fixture else SubprocessCliRunner()
    gateway = ModelGateway(
        routing_config,
        runner,
        budget,
        ledger,
        transcript_dir=ledger_path.with_suffix(".transcripts"),
        silo=policy.mandate.silo,
    )
    prompts = PromptCompiler(
        _ROOT / "skills", policies / "skill_manifest.yaml", evrl_mode=evrl_mode
    )
    return _Parts(policy, ledger, budget, store, gateway, prompts, ContextCompiler())


def build_controller(
    mandate_path: Path,
    ledger_path: Path,
    *,
    memory: MemoryPlan,
    offline_fixture: bool = False,
    legacy_repo: Path = _DEFAULT_LEGACY,
    data_root: Path | None = None,
    seed_knowledge: bool | None = None,
    evrl_mode: EvrlMode = "LITE",
    routing_config: Path = _DEFAULT_ROUTING,
) -> CycleController:
    """Construct the production controller or its explicitly synthetic fixture.

    ``seed_knowledge`` defaults to ``not offline_fixture``: a production controller always
    indexes ``knowledge/atoms`` (idempotently), the synthetic fixture stays isolated unless
    asked. ``evrl_mode="FULL"`` compiles Full EVRL prompts and syncs procedural lessons.
    """
    if evrl_mode not in ("LITE", "FULL"):
        raise ValueError(f"unknown EVRL mode {evrl_mode!r}")
    parts = _parts(
        mandate_path,
        ledger_path,
        offline_fixture=offline_fixture,
        seed_knowledge=not offline_fixture if seed_knowledge is None else seed_knowledge,
        evrl_mode=evrl_mode,
        routing_config=routing_config,
    )
    policy = parts.policy
    factsheet = yaml.safe_load((_ROOT / policy.cost.factsheet).read_text(encoding="utf-8"))
    return CycleController(
        mandate=policy.mandate,
        ledger=parts.ledger,
        budget_mgr=parts.budget,
        prompt_compiler=parts.prompts,
        context_compiler=parts.contexts,
        gateway=parts.gateway,
        data_bridge=(
            _FixtureData(ledger_path.parent)
            if offline_fixture
            else CryptoLegacyDataBridge(legacy_repo, data_root=data_root)
        ),
        knowledge_store=parts.store,
        triage_engine=DeterministicTriageEngine(factsheet, parts.ledger),
        map_updater=DeterministicResearchMap(parts.ledger),
        own_judge=OwnStage0To3Judge(),
        sandbox_runner=DockerTierARunner(),
        memory=memory,
        backtest=_fixture_backtest if offline_fixture else None,
        observation_bounds=_FIXTURE_DISCOVERY_BOUNDS if offline_fixture else None,
        evrl_mode=evrl_mode,
        sync_procedural_lessons=evrl_mode == "FULL",
    )


# --------------------------------------------------------------------------------------
# integrated Full EVRL + Zone B subcommands
# --------------------------------------------------------------------------------------


class _CommandError(Exception):
    """A subcommand precondition failed; reported to the user without a traceback."""


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=True, sort_keys=True, default=str))
        return
    for key in sorted(payload):
        print(f"{key}: {payload[key]}")


def _existing_ledger(path: Path, zone: ZoneId = ZoneId.ZONE_A) -> AppendOnlyLedger:
    if not path.is_file():
        raise _CommandError(f"ledger not found: {path}")
    ledger = AppendOnlyLedger(path, zone)
    ledger.initialize()
    return ledger


def _write_new(path: Path, data: bytes) -> None:
    """Write a new output file; never overwrite an existing one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as stream:
            stream.write(data)
    except FileExistsError as exc:
        raise _CommandError(f"refusing to overwrite existing output {path}") from exc


def _require_inputs(*paths: Path | None) -> None:
    """Every given input is an existing, readable regular file (checked before any write)."""
    for path in paths:
        if path is not None and (not path.is_file() or not os.access(path, os.R_OK)):
            raise _CommandError(f"input file not found or unreadable: {path}")


def _require_new_outputs(*paths: Path) -> None:
    """No output exists yet: refuse before any ledger mutation, never overwrite after it."""
    for path in paths:
        if os.path.lexists(path):
            raise _CommandError(f"refusing to overwrite existing output {path}")


def _sha256_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise _CommandError(f"cannot read {path}: {exc}") from exc


def _factor_betas(text: str) -> dict[str, float] | Literal["UNKNOWN"]:
    """``UNKNOWN`` or a JSON object of factor name to finite beta."""
    if text == "UNKNOWN":
        return "UNKNOWN"
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise _CommandError(f"--factor-betas is neither UNKNOWN nor JSON: {exc}") from exc
    if (
        not isinstance(raw, dict)
        or not raw
        or any(
            not isinstance(key, str)
            or not key
            or isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
            for key, value in raw.items()
        )
    ):
        raise _CommandError("--factor-betas must map factor names to finite numbers")
    return {key: float(value) for key, value in raw.items()}


def _declared_factors(card: HypothesisCard) -> set[str]:
    """Factors the card's estimand declares (``factors`` and ``benchmark``), as the report."""
    factors: set[str] = set()
    estimand = card.primary_estimand
    for declaration in (estimand.get("factors"), estimand.get("benchmark")):
        if isinstance(declaration, str):
            factors.add(declaration)
        elif isinstance(declaration, list):
            factors.update(value for value in declaration if isinstance(value, str))
        elif isinstance(declaration, dict):
            factors.update(value for value in declaration if value != "factors")
            names = declaration.get("factors")
            if isinstance(names, list):
                factors.update(value for value in names if isinstance(value, str))
    return factors


def _json_bytes(payload: object) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _read_json(path: Path, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _CommandError(f"cannot read {label} {path}: {exc}") from exc


def _cohort(path: Path) -> CohortContract:
    try:
        return CohortContract.model_validate(_read_json(path, "cohort contract"))
    except ValidationError as exc:
        raise _CommandError(
            f"invalid cohort contract {path}: {exc.error_count()} error(s)"
        ) from exc


def _fields(raw: Any, label: str, names: tuple[str, ...]) -> dict[str, Any]:
    """A JSON object with exactly the given keys (no silent drops or defaults)."""
    if not isinstance(raw, dict) or set(raw) != set(names):
        raise _CommandError(f"the {label} must be a JSON object with keys {sorted(names)}")
    return raw


def _card(ledger: AppendOnlyLedger, card_id: str, version: int) -> HypothesisCard:
    rows = ledger.query_events(table="cards", filters={"card_id": card_id, "version": version})
    if len(rows) != 1:
        raise _CommandError(f"card {card_id!r} v{version} is not registered in this ledger")
    return HypothesisCard.model_validate(json.loads(rows[0]["payload_json"])["card"])


def _budget(ledger: AppendOnlyLedger) -> BudgetManager:
    return BudgetManager(
        ledger.db_path.with_suffix(".budget.sqlite"),
        _ROOT / "policies" / "budget_defaults.yaml",
        ledger,
    )


def _cohort_manager(ledger: AppendOnlyLedger) -> LocalCohortManager:
    return LocalCohortManager(ledger, _budget(ledger))


def _admit_once(ledger: AppendOnlyLedger, cohort: CohortContract, card_id: str) -> None:
    """Admit the candidate and charge one cohort query, or finish an interrupted admission.

    Only the runner calls this, right before it claims the attempt. An admission that is
    already there therefore belongs to a call that stopped before its claim.
    """
    admitted = [
        payload
        for row in ledger.query_events(
            table="exposures",
            filters={"cohort_id": cohort.cohort_id, "source": "COHORT_CANDIDATE_ACCESS"},
        )
        if (payload := json.loads(row["payload_json"])).get("card_id") == card_id
    ]
    if not admitted:
        _cohort_manager(ledger).assert_candidate_in_locked_cohort(
            cohort.cohort_id, card_id, canonical_json_hash(cohort)
        )
        return
    budget, reservation = _budget(ledger), admitted[0]["budget_reservation_id"]
    status = budget.reservation_status(reservation)
    if status is None:
        raise _CommandError(
            f"the cohort admission names budget reservation {reservation!r}, which "
            f"{ledger.db_path.with_suffix('.budget.sqlite')} does not hold"
        )
    if status == "RESERVED":
        budget.settle(reservation, BudgetDelta(cohort_queries=1))


def _lock_cohort(ledger: AppendOnlyLedger, cohort: CohortContract) -> str:
    """Lock the cohort locally, or verify the existing lock is exactly this contract."""
    rows = ledger.query_events(table="cohorts", filters={"cohort_id": cohort.cohort_id}, limit=2)
    if not rows:
        _cohort_manager(ledger).preregister_cohort(cohort)
        return "LOCKED"
    if json.loads(rows[0]["payload_json"]).get("policy_hash") != canonical_json_hash(cohort):
        raise _CommandError(f"cohort {cohort.cohort_id!r} is already locked with other terms")
    return "ALREADY_LOCKED"


def _pending_strategy(ledger: AppendOnlyLedger, card: HypothesisCard) -> tuple[bytes, str]:
    """The exact strategy bytes of the card's FREEZE_PENDING Stage 3 run and its code hash."""
    pending = [
        row
        for row in ledger.query_events(
            filters={"event_type": "FREEZE_PENDING", "node_id": card.card_id}
        )
        if json.loads(row["payload_json"]).get("card_version") == card.version
    ]
    if len(pending) != 1:
        raise _CommandError(f"card {card.card_id!r} v{card.version} is not FREEZE_PENDING")
    verdict_id = json.loads(pending[0]["payload_json"]).get("verdict_id")
    verdicts = ledger.query_events(table="verdicts", filters={"verdict_id": verdict_id})
    if len(verdicts) != 1:
        raise _CommandError("the FREEZE_PENDING verdict is missing")
    runs = ledger.query_events(table="runs", filters={"run_id": verdicts[0]["run_id"]})
    if len(runs) != 1:
        raise _CommandError("the FREEZE_PENDING run is missing")
    source = json.loads(runs[0]["payload_json"]).get("strategy_source")
    if not isinstance(source, str) or not source:
        raise _CommandError("the Stage 3 run recorded no strategy source")
    data = source.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    if digest != runs[0]["code_hash"]:
        raise _CommandError("the recorded strategy source does not match runs.code_hash")
    return data, digest


def _frozen_record(ledger: AppendOnlyLedger, card_id: str, version: int) -> dict[str, Any]:
    rows = [
        row
        for row in ledger.query_events(filters={"event_type": "FROZEN", "node_id": card_id})
        if json.loads(row["payload_json"]).get("card_version") == version
    ]
    if len(rows) != 1:
        raise _CommandError(f"card {card_id!r} v{version} has no single FROZEN record")
    return cast(dict[str, Any], json.loads(rows[0]["payload_json"]))


def _zones(root: Path) -> dict[ZoneId, ZonePaths]:
    return load_zone_config(_ROOT / "policies" / "zones.yaml", override_root=root)


def _cmd_retrospective(args: argparse.Namespace) -> dict[str, Any]:
    policy = load_mandate_policy(args.mandate)
    offline = bool(args.offline_fixture)
    ledger_path = args.ledger_path or Path("local") / (
        "zone_a_evrl_fixture.sqlite" if offline else "zone_a_evrl_lite.sqlite"
    )
    if not ledger_path.is_file():
        raise _CommandError(f"ledger not found: {ledger_path}")
    parts = _parts(
        args.mandate,
        ledger_path,
        offline_fixture=offline,
        seed_knowledge=False,
        evrl_mode="FULL",
    )
    campaign = args.campaign_id or policy.mandate.campaign_id
    engine = ProceduralRetrospectiveEngine(
        parts.prompts, parts.contexts, parts.gateway, parts.ledger
    )
    synced = engine.sync_procedural_lessons(campaign)
    inputs = engine.collect_procedural_inputs(campaign)
    trigger = engine.should_trigger(campaign, campaign_ended=bool(args.campaign_ended))
    proposal = engine.generate_skill_proposal(campaign) if args.generate and trigger else None
    return {
        "command": "retrospective",
        "campaign_id": campaign,
        "synced_lessons": list(synced),
        "impl_defect_lessons": len(inputs["impl_defect_lessons"]),
        "schema_errors": len(inputs["schema_errors"]),
        "tool_misuse": len(inputs["tool_misuse"]),
        "inputs_sha256": inputs["inputs_sha256"],
        "should_trigger": trigger,
        "proposal": proposal,
    }


def _no_target_reason(rows: list[dict[str, Any]]) -> str:
    """Why ``reopen-audit`` found nothing to audit again."""
    if not rows:
        return "the ledger holds no scope verdict yet"
    if any(row["outcome"] == "REFUTED" for row in rows):
        return "every REFUTED scope verdict is suspect or contradicted by a later one"
    return (
        "no scope verdict is REFUTED: that needs a pre-registered refutation bound, "
        "which no part of the program computes yet"
    )


def _cmd_reopen_audit(args: argparse.Namespace) -> dict[str, Any]:
    ledger = _existing_ledger(args.ledger_path)
    rows = ledger.query_events(table="scope_verdicts", limit=100_000)
    target = ReopenAuditor().select_audit_target(rows, seed=args.seed)
    return {
        "command": "reopen-audit",
        "scope_verdicts": len(rows),
        "seed": args.seed,
        "target": target,
        "reason": _no_target_reason(rows) if target is None else None,
    }


def _cmd_freeze_request(args: argparse.Namespace) -> dict[str, Any]:
    ledger = _existing_ledger(args.ledger_path)
    card = _card(ledger, args.card_id, args.card_version)
    data, digest = _pending_strategy(ledger, card)
    cohort = _cohort(args.cohort_json)
    if card.card_id not in cohort.candidate_ids:
        raise _CommandError(f"card {card.card_id!r} is not a candidate of the cohort")
    require_oos_cohort(card, cohort)
    # Everything that can fail is checked before the first write or cohort lock.
    require_zone_a(ledger, args.strategy_out, args.request_out)
    _require_inputs(args.release_policy)
    _require_new_outputs(args.strategy_out, args.request_out)
    _write_new(args.strategy_out, data)
    if _sha256_file(args.strategy_out) != digest:
        raise _CommandError("the exported strategy file does not match runs.code_hash")
    lock = _lock_cohort(ledger, cohort)
    request = build_freeze_authorization_request(
        zone_a_ledger=ledger,
        card=card,
        strategy_file=args.strategy_out,
        cohort_contract=cohort,
        release_policy_path=args.release_policy,
        approver_id=args.approver_id,
        signed_at_utc=args.signed_at,
    )
    _write_new(args.request_out, _json_bytes(request))
    return {
        "command": "freeze-request",
        "card_id": card.card_id,
        "card_version": card.version,
        "cohort_id": cohort.cohort_id,
        "cohort_lock": lock,
        "code_hash": digest,
        "strategy_out": str(args.strategy_out),
        "request_out": str(args.request_out),
        "next_step": "sign the request with the human approver key (evaluation.freeze sign)",
    }


def _cmd_freeze_approve(args: argparse.Namespace) -> dict[str, Any]:
    ledger = _existing_ledger(args.ledger_path)
    card = _card(ledger, args.card_id, args.card_version)
    raw = _fields(
        _read_json(args.authorization, "authorization"),
        "authorization",
        ("payload", "approver_id", "signature_b64"),
    )
    authorization = HumanFreezeAuthorization(**raw)
    cohort = _cohort(args.cohort_json)
    # FROZEN is irreversible: every input and the output are checked before it is recorded.
    require_zone_a(ledger, args.bundle_out)
    _require_inputs(args.strategy, args.trust_anchors, args.release_policy)
    _require_new_outputs(args.bundle_out)
    workflow = FreezeWorkflow(
        ledger, _cohort_manager(ledger), trust_anchors_path=args.trust_anchors
    )
    approval: dict[str, Any] = {
        "card": card,
        "strategy_file": args.strategy,
        "cohort_contract": cohort,
        "authorization": authorization,
        "release_policy_path": args.release_policy,
    }
    recorded = False
    try:
        bundle = workflow.approve_freeze(**approval)
    except FreezeApprovalError as exc:
        if exc.code != "F_ALREADY_FROZEN":
            raise
        # An earlier call may have stopped between FROZEN and its bundle file.
        bundle, recorded = workflow.recorded_bundle(**approval), True
    _write_new(args.bundle_out, _json_bytes(bundle_plain(bundle)))
    return {
        "command": "freeze-approve",
        "card_id": card.card_id,
        "card_version": card.version,
        "state": OwnLifecycleState.FROZEN.value,
        "already_frozen": recorded,
        "bundle_digest": bundle_digest(bundle),
        "code_hash": bundle.code_hash,
        "bundle_out": str(args.bundle_out),
    }


def _funding_on_minutes(path: Path) -> pl.DataFrame:
    """The funding file with its stamping delay dropped by Zone A's own rule."""
    funding = pl.read_parquet(path)
    if funding["ts"].dtype.is_integer():
        funding = funding.with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))
    try:
        return _on_settlement_minutes(funding)
    except ValueError as exc:
        raise _CommandError(f"invalid funding rows: {exc}") from exc


def _cmd_zone_b_eval(args: argparse.Namespace) -> dict[str, Any]:
    """Register, evaluate once, then release and hand off; each call continues where one stopped.

    The strategy runs at most once. Whatever is already recorded (the run, the verdict, the
    release, the handoff) is taken from the Zone B ledger, not made again. An attempt whose run
    never finished stays used: it may have read protected bars.
    """
    zones = _zones(args.zone_root)
    paths = zones[ZoneId.ZONE_B]
    if paths.sealed_vault is None:
        raise _CommandError("the Zone B layout has no sealed vault")
    zone_a = _existing_ledger(args.ledger_path)
    cohort = _cohort(args.cohort_json)
    frozen = _frozen_record(zone_a, args.card_id, args.card_version)
    require_oos_cohort(HypothesisCard.model_validate(frozen.get("card")), cohort)
    # The single evaluation attempt is claimed only after every input and output is checked.
    _require_inputs(args.strategy, args.release_policy, args.trust_anchors)
    code_sha = _sha256_file(args.strategy)
    bundle = frozen.get("bundle")
    if not isinstance(bundle, dict) or bundle.get("code_hash") != code_sha:
        raise _CommandError("the strategy file is not the frozen code")
    # A registration is never rewritten and the attempt is single, so terms the handoff would
    # refuse are refused here.
    require_approved_terms(
        frozen_record=frozen,
        trust_anchors_path=args.trust_anchors,
        cohort=cohort,
        candidate_id=args.card_id,
        contract_sha256=canonical_json_hash(cohort),
        code_sha256=code_sha,
        approved_by=args.approved_by,
        release_policy_sha256=_sha256_file(args.release_policy),
    )
    if not args.register_only:
        handoff_out: Path = args.handoff_out
        target = handoff_out.resolve()
        if any(
            protected is not None and target.is_relative_to(protected.resolve())
            for protected in (paths.sealed_vault, paths.secrets_dir)
        ):
            raise _CommandError(f"the handoff may not be written into Zone B secrets: {target}")
        _require_new_outputs(handoff_out)
    paths.root.mkdir(parents=True, exist_ok=True)
    zone_b = AppendOnlyLedger(paths.ledger_db, ZoneId.ZONE_B)
    zone_b.initialize()
    completed = completion_event(zone_b, cohort.cohort_id)
    result = recorded_result(zone_b, cohort.cohort_id, args.card_id)
    if completed is None and result is None and not args.register_only:
        _require_inputs(args.bars_parquet, args.funding_parquet)
        if args.funding_parquet is None:
            raise _CommandError("--funding-parquet is required: absent funding is not zero funding")
        for path in (args.bars_parquet, args.funding_parquet):
            assert_zone_boundary(ZoneId.ZONE_B, path, zones)
    registration = load_registration(zone_b, cohort.cohort_id)
    if registration is None:
        registration = register_frozen_cohort(
            zone_b,
            cohort,
            code_sha256={args.card_id: code_sha},
            approved_by=args.approved_by,
            release_policy_path=args.release_policy,
            exposure_ledger=zone_a,
        )
    else:
        registration = require_registration(zone_b, cohort)
    # What was stored may differ from this call's arguments: an older call wrote it.
    require_approved_terms(
        frozen_record=frozen,
        trust_anchors_path=args.trust_anchors,
        cohort=cohort,
        candidate_id=args.card_id,
        contract_sha256=registration.terms.contract_sha256,
        code_sha256=registration.code_sha256.get(args.card_id),
        approved_by=registration.approved_by,
        release_policy_sha256=registration.release_policy_sha256,
    )
    summary: dict[str, Any] = {
        "command": "zone-b-eval",
        "cohort_id": cohort.cohort_id,
        "candidate_id": args.card_id,
        "registered_at_utc": registration.registered_at.isoformat(),
        "exposure_ledger_pinned": registration.exposure_ledger_path is not None,
    }
    if args.register_only:
        return {**summary, "status": "REGISTERED"}
    if completed is None:
        if result is None:
            sandbox: DockerTierARunner | RestrictedSubprocessRunner = (
                RestrictedSubprocessRunner()
                if args.isolation == "restricted-subprocess"
                else DockerTierARunner(zone_map=zones)
            )
            runner = ZoneBTrustedRunner(paths, paths.sealed_vault, sandbox, zone_b, zone_map=zones)
            bars_path: Path = args.bars_parquet
            funding_path: Path = args.funding_parquet
            result = runner.run_isolated_strategy(
                strategy_file=args.strategy,
                expected_sha256=code_sha,
                cohort_contract=cohort,
                oos_bars_loader=lambda: pl.read_parquet(bars_path),
                candidate_id=args.card_id,
                funding=lambda: _funding_on_minutes(funding_path),
                bar_interval_ms=args.bar_interval_ms,
                admit=lambda: _admit_once(zone_a, cohort, args.card_id),
            )
        ZoneBTrustedJudge().evaluate_cohort(
            cohort=cohort,
            sim_results={args.card_id: result},
            zone_b_ledger=zone_b,
            exposure_ledger=zone_a,
        )
        completed = completion_event(zone_b, cohort.cohort_id)
    release_at = registration.terms.release_at
    if release_at is not None and system_clock() < release_at:
        # Nothing about the outcome may leave Zone B yet, so only the waiting is reported.
        return {
            **summary,
            "status": "RELEASE_PENDING",
            "release_at_utc": release_at.isoformat(),
            "next_step": "run the same command again after release_at",
        }
    # Releases and signs in one step, and returns the recorded handoff if there is one.
    handoff = issue_freeze_handoff(
        zone_b_ledger=zone_b,
        zone_b_paths=paths,
        zone_map=zones,
        release_policy_path=args.release_policy,
        trust_anchors_path=args.trust_anchors,
        frozen_record=frozen,
        cohort=cohort,
        candidate_id=args.card_id,
    )
    _write_new(args.handoff_out, _json_bytes(handoff))
    released = handoff["payload"]
    verdict = recorded_verdict(zone_b, (completed or {})["verdict_ids"][args.card_id])
    return {
        **summary,
        "status": "EVALUATED",
        "isolation": None if verdict is None else verdict.uncertainty.get("isolation"),
        "execution_status": released["execution_status"],
        "decision": released["decision"],
        "evidence_class": released["evidence_class"],
        "released_fields": sorted(released["released_projection"]),
        "handoff_out": str(args.handoff_out),
    }


def _cmd_finalize_report(args: argparse.Namespace) -> dict[str, Any]:
    ledger = _existing_ledger(args.ledger_path)
    raw = _read_json(args.bundle_json, "frozen bundle")
    names = tuple(field.name for field in fields(FrozenBundle13))
    bundle = FrozenBundle13(**_fields(raw, "frozen bundle", names))
    handoff = _read_json(args.handoff_json, "handoff")
    if not isinstance(handoff, dict):
        raise _CommandError("the handoff must be a JSON object")
    # The outcome is recorded irreversibly: inputs, report fields and outputs are checked first.
    try:
        report_inputs = CandidateReportInputs(
            hedge_leg_margin_constraints=[],
            known_limitations=list(args.known_limitation or ["None recorded."]),
            exposure_notes=args.exposure_notes,
            factor_betas=_factor_betas(args.factor_betas),
        )
    except ValidationError as exc:
        raise _CommandError(f"invalid report inputs: {exc.error_count()} error(s)") from exc
    report_out: Path = args.report_out
    require_zone_a(ledger, report_out, report_out.with_suffix(".json"))
    _require_inputs(args.trust_anchors)
    frozen = read_frozen(ledger, bundle, load_trust_anchors(args.trust_anchors))
    card = frozen.card
    if not versioned_events(ledger, OUTCOME_EVENT_TYPE, card.card_id, card.version):
        _require_new_outputs(report_out, report_out.with_suffix(".json"))
    # Afterwards the files may be those of a stopped run, which only the report step can tell.
    betas = report_inputs.factor_betas
    if isinstance(betas, dict) and not betas.keys() <= _declared_factors(frozen.card):
        raise _CommandError(
            "--factor-betas names factors the card does not declare: "
            f"{sorted(betas.keys() - _declared_factors(frozen.card))}"
        )
    workflow = FreezeWorkflow(
        ledger, _cohort_manager(ledger), trust_anchors_path=args.trust_anchors
    )
    state = workflow.finalize_oos_and_mark_ready(frozen_bundle=bundle, handoff=handoff)
    summary: dict[str, Any] = {"command": "finalize-report", "state": state.value}
    if state is not OwnLifecycleState.LIVE_PILOT_READY:
        # A Candidate Report exists only for LIVE_PILOT_READY (UD-03); the outcome is recorded.
        return {**summary, "report": None}
    path = build_candidate_report(
        zone_a_ledger=ledger,
        card=frozen.card,
        frozen_bundle=bundle,
        report_inputs=report_inputs,
        parity_report=None,
        trust_anchors_path=args.trust_anchors,
        out_md_path=report_out,
    )
    grade = next(
        line.removeprefix(GRADE_PREFIX).strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith(GRADE_PREFIX)
    )
    return {
        **summary,
        "report": str(path),
        "report_json": str(path.with_suffix(".json")),
        "evidence_grade": grade,
    }


def _add_run(commands: Any) -> None:
    run = commands.add_parser("run", help="Run EVRL research cycles.")
    run.add_argument("--mandate", type=Path, default=_DEFAULT_MANDATE)
    run.add_argument("--cycles", type=int, default=2)
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--ledger-path", type=Path)
    run.add_argument("--legacy-repo", type=Path, default=_DEFAULT_LEGACY)
    run.add_argument("--data-root", type=Path)
    run.add_argument(
        "--routing-config",
        type=Path,
        default=_DEFAULT_ROUTING,
        help="Which CLI and model serves each role.",
    )
    run.add_argument("--mode", choices=("lite", "full"), default="lite", help="EVRL mode.")
    run.add_argument(
        "--seed-knowledge",
        action="store_true",
        help="Index knowledge/atoms even for the offline fixture (always on in production).",
    )
    run.add_argument(
        "--no-sandbox", action="store_true", help="Run the trusted synthetic fixture locally."
    )
    run.add_argument(
        "--offline-fixture", action="store_true", help="Use synthetic data and fixture responses."
    )
    run.add_argument(
        "--memory-mode",
        choices=("split", "parallel"),
        help=(
            "split: backtest the window in time pieces; parallel: hold it whole in memory. "
            "Asked on a terminal when left out; required without one."
        ),
    )
    run.add_argument("--json", action="store_true", help="Emit the campaign summaries as JSON.")


def _add_subcommands(commands: Any) -> None:
    anchors = _ROOT / "policies" / "trust_anchors.yaml"
    release = _ROOT / "policies" / "release_policy.yaml"

    retro = commands.add_parser("retrospective", help="Full EVRL procedural retrospective.")
    retro.add_argument("--mandate", type=Path, default=_DEFAULT_MANDATE)
    retro.add_argument("--ledger-path", type=Path)
    retro.add_argument("--campaign-id")
    retro.add_argument("--offline-fixture", action="store_true")
    retro.add_argument("--campaign-ended", action="store_true")
    retro.add_argument(
        "--generate", action="store_true", help="Ask for one Skill proposal when triggered."
    )
    retro.add_argument("--json", action="store_true")

    audit = commands.add_parser("reopen-audit", help="Pick a REFUTED scope for re-audit.")
    audit.add_argument("--ledger-path", type=Path, required=True)
    audit.add_argument("--seed", type=int, default=42)
    audit.add_argument("--json", action="store_true")

    request = commands.add_parser("freeze-request", help="Build a freeze authorization request.")
    request.add_argument("--ledger-path", type=Path, required=True)
    request.add_argument("--card-id", required=True)
    request.add_argument("--card-version", type=int, default=1)
    request.add_argument("--cohort-json", type=Path, required=True)
    request.add_argument("--strategy-out", type=Path, required=True)
    request.add_argument("--request-out", type=Path, required=True)
    request.add_argument("--approver-id", required=True)
    request.add_argument("--signed-at", required=True, help="UTC ISO 8601 signing time.")
    request.add_argument("--release-policy", type=Path, default=release)
    request.add_argument("--json", action="store_true")

    approve = commands.add_parser("freeze-approve", help="Record a signed human freeze.")
    approve.add_argument("--ledger-path", type=Path, required=True)
    approve.add_argument("--card-id", required=True)
    approve.add_argument("--card-version", type=int, default=1)
    approve.add_argument("--cohort-json", type=Path, required=True)
    approve.add_argument("--strategy", type=Path, required=True)
    approve.add_argument("--authorization", type=Path, required=True)
    approve.add_argument("--bundle-out", type=Path, required=True)
    approve.add_argument("--trust-anchors", type=Path, default=anchors)
    approve.add_argument("--release-policy", type=Path, default=release)
    approve.add_argument("--json", action="store_true")

    zone_b = commands.add_parser("zone-b-eval", help="Register, run and judge a frozen cohort.")
    zone_b.add_argument("--zone-root", type=Path, required=True)
    zone_b.add_argument("--ledger-path", type=Path, required=True, help="Zone A ledger.")
    zone_b.add_argument("--card-id", required=True)
    zone_b.add_argument("--card-version", type=int, default=1)
    zone_b.add_argument("--cohort-json", type=Path, required=True)
    zone_b.add_argument("--strategy", type=Path, required=True)
    zone_b.add_argument("--approved-by", required=True)
    zone_b.add_argument("--register-only", action="store_true")
    zone_b.add_argument("--bars-parquet", type=Path)
    zone_b.add_argument("--funding-parquet", type=Path)
    zone_b.add_argument(
        "--bar-interval-ms",
        type=int,
        default=60_000,
        help=(
            "Interval of the bars (default: one minute, as in Campaign 1). A wrong value uses up "
            "the single attempt: the bars that would show it are opened only afterwards."
        ),
    )
    zone_b.add_argument(
        "--isolation", choices=("docker", "restricted-subprocess"), default="docker"
    )
    zone_b.add_argument("--handoff-out", type=Path)
    zone_b.add_argument("--trust-anchors", type=Path, default=anchors)
    zone_b.add_argument("--release-policy", type=Path, default=release)
    zone_b.add_argument("--json", action="store_true")

    final = commands.add_parser("finalize-report", help="Finalize OOS and publish the report.")
    final.add_argument("--ledger-path", type=Path, required=True)
    final.add_argument("--bundle-json", type=Path, required=True)
    final.add_argument("--handoff-json", type=Path, required=True)
    final.add_argument("--report-out", type=Path, required=True)
    final.add_argument("--trust-anchors", type=Path, default=anchors)
    final.add_argument("--known-limitation", action="append")
    final.add_argument("--exposure-notes", default="UNKNOWN")
    final.add_argument("--factor-betas", default="UNKNOWN")
    final.add_argument("--json", action="store_true")


_COMMANDS: dict[str, Callable[[argparse.Namespace], dict[str, Any]]] = {
    "retrospective": _cmd_retrospective,
    "reopen-audit": _cmd_reopen_audit,
    "freeze-request": _cmd_freeze_request,
    "freeze-approve": _cmd_freeze_approve,
    "zone-b-eval": _cmd_zone_b_eval,
    "finalize-report": _cmd_finalize_report,
}


def _choose_memory(mode: MemoryMode | None, *, offline: bool) -> MemoryPlan:
    """The memory mode of this run: the flag, or the user's answer on a terminal."""
    ram_gb, free_gb = detect_memory_gb()
    if offline:
        # Three days of synthetic bars: there is nothing to split.
        if mode != "parallel":
            raise ValueError("the synthetic fixture needs --memory-mode parallel")
        return plan_memory(mode, ram_gb)
    if mode is not None:
        return plan_memory(mode, ram_gb)
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise ValueError("choose --memory-mode split or --memory-mode parallel for this run")
    split, parallel = plan_memory("split", ram_gb), plan_memory("parallel", ram_gb)
    print(
        f"RAM {ram_gb:.1f} GB, free now {free_gb:.1f} GB\n"
        f"  split     time pieces, slower; up to {split.max_symbols} symbols a Card "
        f"({split.limit_basis})\n"
        f"  parallel  whole window in memory; up to {parallel.max_symbols} symbols a Card "
        f"({parallel.limit_basis})",
        file=sys.stderr,
    )
    while True:
        print("Memory mode [split/parallel]: ", end="", file=sys.stderr, flush=True)
        answer = sys.stdin.readline()
        if not answer:
            raise ValueError("no memory mode was chosen")
        if answer.strip() == "split":
            return split
        if answer.strip() == "parallel":
            return parallel


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.cycles < 0 or args.seed < 0:
        parser.error("--cycles and --seed must be non-negative")
    if not args.routing_config.is_file():
        parser.error(f"routing config not found: {args.routing_config}")
    offline = args.offline_fixture or args.no_sandbox
    try:
        memory = _choose_memory(args.memory_mode, offline=offline)
    except ValueError as exc:
        parser.error(str(exc))
    default_file = "zone_a_evrl_fixture.sqlite" if offline else "zone_a_evrl_lite.sqlite"
    controller = build_controller(
        args.mandate,
        args.ledger_path or Path("local") / default_file,
        memory=memory,
        offline_fixture=offline,
        legacy_repo=args.legacy_repo,
        data_root=args.data_root,
        seed_knowledge=True if args.seed_knowledge else None,
        evrl_mode="FULL" if args.mode == "full" else "LITE",
        routing_config=args.routing_config,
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the Zone A EVRL research cycle and the human-gated freeze/Zone B steps."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    _add_run(commands)
    _add_subcommands(commands)
    args = parser.parse_args(argv)
    if args.command == "run":
        return _run(args, parser)
    if args.command == "zone-b-eval" and not args.register_only:
        missing = [
            flag
            for flag, value in (
                ("--bars-parquet", args.bars_parquet),
                ("--handoff-out", args.handoff_out),
            )
            if value is None
        ]
        if missing:
            parser.error(f"zone-b-eval needs {', '.join(missing)} unless --register-only")
    try:
        payload = _COMMANDS[args.command](args)
    except (_CommandError, QuantOSException, ZoneAccessDeniedError) as exc:
        code = getattr(exc, "code", None)
        print(f"{args.command}: {type(exc).__name__}: {code or exc}", file=sys.stderr)
        return 2
    except ValidationError as exc:
        print(f"{args.command}: invalid input: {exc.error_count()} error(s)", file=sys.stderr)
        return 2
    except (OSError, pl.exceptions.PolarsError) as exc:
        print(f"{args.command}: cannot read input: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    _emit(payload, args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
