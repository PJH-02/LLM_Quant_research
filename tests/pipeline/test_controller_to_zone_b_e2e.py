"""W2-CONTROLLER-CLI-E2E: one candidate from a real Zone A cycle to a Candidate Report.

The chain is the production code end to end: ``CycleController`` (unified
``compute_forecast`` contract, ``evaluation.simulator`` accounting, purged walk-forward,
sample sufficiency, block bootstrap) reaches Stage 3 ``ADVANCE`` and ``FREEZE_PENDING``; the
exact Stage 3 strategy bytes are frozen with an Ed25519 human authorization; Zone B registers
the frozen cohort with the Zone A exposure ledger pinned, runs it, judges it, releases the
approved projection and signs the handoff; Zone A finalizes ``LIVE_PILOT_READY`` and builds
the Candidate Report.

Only two things are test doubles. The research LLM is the deterministic fixture runner
(``research.cycle.cli._FixtureRunner``) returning one fixed card and strategy, and Docker
Desktop is not required: ``DockerTierARunner._execute`` (the ``docker run`` process call) is
replaced by an in-process emulation of ``evaluation/sandbox/entrypoint.py`` that writes the
same ``signals.parquet``/``run_meta.json`` and passes the runner's own output verification.
Everything before (input validation, staging, the docker command) and after (output checks,
signal reading, leakage audits) is the production runner. The strategy run is the trusted
fixture text below, never LLM output.

The IS/OOS parity tests feed one frozen strategy, on identical bars and funding, through the
controller's Zone A measurement and through ``ZoneBTrustedRunner`` and require the same
metrics to 1e-12.
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import math
import re
import runpy
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import numpy as np
import polars as pl
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from core.budget import BudgetManager
from core.cli_adapters import CliInvocationResult, sha256_hex
from core.context_compiler import ContextCompiler
from core.contracts import CliProvider, EvidenceClass, OwnLifecycleState, ZoneId
from core.host_memory import plan_memory
from core.model_gateway import ModelGateway
from core.prompt_compiler import PromptCompiler
from core.schemas import CohortContract, HypothesisCard
from core.zones import ZonePaths, load_zone_config
from evaluation.candidate_report import (
    GRADE_PREFIX,
    CandidateReportInputs,
    build_candidate_report,
)
from evaluation.cohort import LocalCohortManager
from evaluation.freeze import FreezeWorkflow, build_freeze_authorization_request, ledger_payload
from evaluation.freeze_trust import (
    HANDOFF_PURPOSE,
    HANDOFF_RECIPIENT,
    handoff_key_id,
    public_key_b64,
    sign_freeze_authorization,
    utc_time,
)
from evaluation.own_judge import OwnStage0To3Judge
from evaluation.sandbox.docker_runner import (
    RUN_META_FILE,
    SIGNALS_FILE,
    DockerTierARunner,
    SandboxConfig,
    SandboxExecutionResult,
)
from evaluation.zone_b.freeze_handoff import issue_freeze_handoff, provision_handoff_key
from evaluation.zone_b.release_filter import ReleaseFilter
from evaluation.zone_b.trusted_judge import ZoneBTrustedJudge
from evaluation.zone_b.trusted_runner import (
    RestrictedSubprocessRunner,
    ZoneBTrustedRunner,
    register_frozen_cohort,
)
from registry.ledger import AppendOnlyLedger
from research.cycle import cli
from research.cycle.controller import CycleController, _Implementation
from research.hypothesis.registration import compute_spec_hash, load_mandate_policy
from research.hypothesis.triage import DeterministicTriageEngine
from research.knowledge.fts_store import FTSKnowledgeStore

ROOT = Path(__file__).resolve().parents[2]
MANDATE = ROOT / "policies" / "mandates" / "crypto_evrl_lite_c1.yaml"
RELEASE_POLICY = ROOT / "policies" / "release_policy.yaml"
APPROVER = "human:researcher"
SEED = 7
HOUR_MS = 3_600_000
SYMBOL = "SYNTH-A"
IS_START = datetime(2022, 1, 1, tzinfo=UTC)
IS_HOURS = 24 * 1096  # the whole window
# Zone B chronology (as in tests/security/test_canary_leakage.py): every Zone A row is
# written at the real clock, the human freeze and the OOS window follow it.
OOS_START = "2035-01-01T00:00:00Z"
OOS_END = "2035-02-14T23:00:00Z"
OOS_HOURS = 1_080
SIGNED = "2034-12-25T00:00:00Z"
FROZEN_AT = "2034-12-29T00:00:00Z"
APPROVED = "2034-12-29T12:00:00Z"
REGISTERED = "2034-12-31T12:00:00Z"
EVALUATED = "2035-02-16T00:00:00Z"
ISSUED = "2035-02-17T00:00:00Z"
FINALIZED = "2035-02-18T00:00:00Z"
REPORTED = "2035-02-19T00:00:00Z"

# A1: causal 12-bar time-series momentum per symbol (trusted fixture text).
A1_STRATEGY = (
    "import polars as pl\n"
    "\n"
    "\n"
    "def compute_forecast(bars):\n"
    '    frame = bars.sort("symbol", "ts")\n'
    '    momentum = (pl.col("close") / pl.col("close").shift(12) - 1.0).over("symbol")\n'
    "    target = pl.when(momentum > 0).then(0.5).when(momentum < 0).then(-0.5).otherwise(0.0)\n"
    '    return frame.select("ts", "symbol", target.alias("target_position"))\n'
)

# A3: causal cross-sectional rank spread: long the leader, short the laggard (gross 1.0).
A3_STRATEGY = (
    "import polars as pl\n"
    "\n"
    "\n"
    "def compute_forecast(bars):\n"
    '    frame = bars.sort("symbol", "ts").with_columns(\n'
    '        (pl.col("close") / pl.col("close").shift(12) - 1.0).over("symbol").alias("momentum")\n'
    "    )\n"
    '    rank = pl.col("momentum").rank("ordinal").over("ts")\n'
    '    count = pl.col("momentum").count().over("ts")\n'
    "    target = (\n"
    '        pl.when(count < pl.len().over("ts")).then(0.0)\n'
    "        .when(rank == count).then(0.5)\n"
    "        .when(rank == 1).then(-0.5)\n"
    "        .otherwise(0.0)\n"
    "    )\n"
    '    return frame.select("ts", "symbol", target.alias("target_position"))\n'
)


# --------------------------------------------------------------------------------------
# deterministic synthetic market (regime-switching drift, independent noise)
# --------------------------------------------------------------------------------------


def synthetic_bars(
    symbols: Sequence[str], start: datetime, hours: int, *, seed: int = SEED
) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    t = np.arange(hours, dtype=np.float64)
    stamps = pl.Series(
        "ts", [start + timedelta(hours=i) for i in range(hours)], dtype=pl.Datetime("ms", "UTC")
    )
    frames = []
    for index, symbol in enumerate(symbols):
        drift = 0.0015 * np.sign(np.sin(2.0 * math.pi * t / 96.0 + index * 2.1))
        close = (100.0 * (1.0 + index * 0.1)) * np.exp(
            np.cumsum(drift + rng.normal(0.0, 0.004, hours))
        )
        frames.append(
            pl.DataFrame(
                {
                    "ts": stamps,
                    "symbol": [symbol] * hours,
                    "open": close,
                    "high": close * 1.001,
                    "low": close * 0.999,
                    "close": close,
                    "volume": np.full(hours, 1_000.0),
                }
            )
        )
    return pl.concat(frames)


def synthetic_funding(bars: pl.DataFrame) -> pl.DataFrame:
    """Realized funding every 8 hours on the bar grid."""
    return bars.filter(pl.col("ts").dt.hour() % 8 == 0).select(
        "ts", "symbol", pl.lit(0.0001).alias("funding_rate")
    )


class _HourlyData(cli._FixtureData):
    """Synthetic hourly IS bars and funding; discovery stays the cli fixture's."""

    def __init__(self, root: Path, symbols: Sequence[str]) -> None:
        super().__init__(root)
        self._bars = synthetic_bars(symbols, IS_START, IS_HOURS)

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
        if logical_window == "discovery":
            return super().load_bars_window(
                dataset,
                venue,
                logical_window=logical_window,
                start_utc=start_utc,
                end_utc=end_utc,
                symbols=symbols,
            )
        start, end = datetime.fromisoformat(start_utc), datetime.fromisoformat(end_utc)
        self._validate_request(
            dataset, venue, int(start.timestamp() * 1000), int(end.timestamp() * 1000)
        )
        frame = self._bars.filter(pl.col("ts").is_between(start, end))
        if symbols is not None:
            frame = frame.filter(pl.col("symbol").is_in(symbols))
        if dataset == "funding":
            return synthetic_funding(frame)
        if dataset != "bars_1m":
            raise ValueError("Unknown synthetic dataset")
        return frame


def _card(sample: int, cycle_idx: int) -> dict[str, Any]:
    """Sample 1 of cycle 1 is the hourly momentum card; every other slot is unlisted."""
    card = cli._fixture_card(sample + 12 * (cycle_idx - 1), sample == 12)
    if sample != 1 or cycle_idx != 1:
        card["primary_estimand"]["symbols"] = ["SYNTH-UNLISTED"]
        return card
    card["primary_estimand"].update(
        {
            "horizon": "12h",
            "target": "12-hour time-series momentum sign of SYNTH-A",
            "symbols": [SYMBOL],
            "lookback_bars": 12,
            "horizon_bars": 12,
            "benchmark": "BTC",
        }
    )
    card["minimal_trade_representation"] = "Hold +/-0.5 NAV of SYNTH-A by 12-bar momentum sign"
    card["cost_feasibility"]["basis"].update(
        {"execution_mode": "taker", "fill_policy": "NEXT_BAR_CLOSE"}
    )
    return card


class _CandidateRunner(cli._FixtureRunner):
    """The cli fixture LLM with one fixed hourly card and its unified-contract strategy."""

    def __init__(self, strategy: str) -> None:
        self._strategy = strategy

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
        artifact: dict[str, Any]
        if job["task_id"] == "hypothesis_card":
            match = re.search(r'"sample"\s*:\s*(\d+)', prompt_text)
            assert match is not None
            artifact = _card(int(match[1]), int(job["cycle_id"].rsplit(":", 1)[-1]))
        elif job["task_id"] == "implement_and_debug":
            artifact = {"python_source": self._strategy}
        else:
            return super().invoke(
                provider,
                model_name,
                prompt_text,
                timeout_sec=timeout_sec,
                work_dir=work_dir,
                effort=effort,
            )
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


def build_hourly_controller(
    ledger_path: Path,
    *,
    strategy: str = A1_STRATEGY,
    symbols: Sequence[str] = (SYMBOL,),
    evrl_mode: Literal["LITE", "FULL"] = "LITE",
    sync_procedural_lessons: bool = False,
) -> CycleController:
    """The production controller (no injected backtest) over the synthetic hourly market."""
    policy = load_mandate_policy(MANDATE)
    policies = ROOT / "policies"
    ledger = AppendOnlyLedger(ledger_path, ZoneId.ZONE_A)
    ledger.initialize()
    budget = BudgetManager(
        ledger_path.with_suffix(".budget.sqlite"), policies / "budget_defaults.yaml", ledger
    )
    store = FTSKnowledgeStore(
        ledger_path.with_suffix(".knowledge.sqlite"), policies / "doc_manifest.yaml"
    )
    store.initialize()
    gateway = ModelGateway(
        policies / "model_routing.yaml",
        _CandidateRunner(strategy),
        budget,
        ledger,
        transcript_dir=ledger_path.with_suffix(".transcripts"),
        silo=policy.mandate.silo,
    )
    factsheet = yaml.safe_load((ROOT / policy.cost.factsheet).read_text(encoding="utf-8"))
    return CycleController(
        mandate=policy.mandate,
        ledger=ledger,
        budget_mgr=budget,
        prompt_compiler=PromptCompiler(
            ROOT / "skills", policies / "skill_manifest.yaml", evrl_mode=evrl_mode
        ),
        context_compiler=ContextCompiler(),
        gateway=gateway,
        data_bridge=_HourlyData(ledger_path.parent, symbols),
        knowledge_store=store,
        triage_engine=DeterministicTriageEngine(factsheet, ledger),
        own_judge=OwnStage0To3Judge(),
        sandbox_runner=DockerTierARunner(),
        memory=plan_memory("parallel", 16.0),
        observation_bounds=cli._FIXTURE_DISCOVERY_BOUNDS,
        evrl_mode=evrl_mode,
        sync_procedural_lessons=sync_procedural_lessons,
    )


# --------------------------------------------------------------------------------------
# Docker process boundary: in-process emulation of the Tier A entrypoint
# --------------------------------------------------------------------------------------


@dataclass
class _DockerCalls:
    mounts: list[dict[str, Path]]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def emulate_docker(monkeypatch: pytest.MonkeyPatch) -> _DockerCalls:
    calls = _DockerCalls([])

    def execute(
        self: DockerTierARunner, cmd: list[str], output: Path, started: float
    ) -> SandboxExecutionResult:
        assert cmd[0] == "docker" and "--network" in cmd and "none" in cmd
        mounts: dict[str, Path] = {}
        for flag, value in itertools.pairwise(cmd):
            if flag == "-v":
                host, target, _mode = value.rsplit(":", 2)
                mounts[target] = Path(host)
        assert mounts["/output"] == output
        calls.mounts.append(mounts)
        bars_path = mounts["/input/data"] / "bars.parquet"
        spec = json.loads(mounts["/input/spec.json"].read_text(encoding="utf-8"))
        entry = spec.get("entry_fn") or "compute_forecast"
        params = spec.get("params") or {}
        function = runpy.run_path(str(mounts["/input/strategy.py"]))[entry]
        bars = pl.read_parquet(bars_path)
        signals = function(bars, params) if params else function(bars)
        signals.write_parquet(output / SIGNALS_FILE)
        meta = {
            "status": "OK",
            "entry_fn": entry,
            "n_rows": signals.height,
            "columns": signals.columns,
            "bars_rows": bars.height,
            "bars_sha256": _sha256(bars_path),
            "strategy_sha256": _sha256(mounts["/input/strategy.py"]),
            "spec_sha256": _sha256(mounts["/input/spec.json"]),
            "signals_sha256": _sha256(output / SIGNALS_FILE),
        }
        (output / RUN_META_FILE).write_text(json.dumps(meta, sort_keys=True), encoding="utf-8")
        assert self._verify_outputs(output) is None
        return SandboxExecutionResult("OK", output / SIGNALS_FILE, 0.0, 0, "")

    monkeypatch.setattr(DockerTierARunner, "_execute", execute)
    return calls


# --------------------------------------------------------------------------------------
# zones, trust anchors, cohort
# --------------------------------------------------------------------------------------


@dataclass
class _Zones:
    root: Path
    zones: dict[ZoneId, ZonePaths]
    anchors: Path
    human_key: Ed25519PrivateKey


def make_zones(root: Path) -> _Zones:
    root.mkdir(parents=True, exist_ok=True)
    assert ROOT not in root.parents
    assert "zone_b" not in str(root).lower()
    zones = load_zone_config(ROOT / "policies" / "zones.yaml", override_root=root)
    for paths in zones.values():
        paths.root.mkdir(parents=True, exist_ok=True)
    zone_b = zones[ZoneId.ZONE_B]
    assert zone_b.sealed_vault is not None
    zone_b.sealed_vault.mkdir(parents=True, exist_ok=True)
    handoff_public = provision_handoff_key(zone_b)
    pinned = handoff_key_id(Ed25519PublicKey.from_public_bytes(base64.b64decode(handoff_public)))
    human_key = Ed25519PrivateKey.generate()
    anchors = root / "trust-anchors.yaml"
    anchors.write_text(
        yaml.safe_dump(
            {
                "schema_version": "1.0",
                "zone_b_handoff_keys": [{"key_id": pinned, "public_key_b64": handoff_public}],
                "human_approvers": [
                    {
                        "approver_id": APPROVER,
                        "display_name": "Researcher",
                        "public_key_b64": public_key_b64(human_key.public_key()),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return _Zones(root, zones, anchors, human_key)


def oos_cohort(card: HypothesisCard, cohort_id: str) -> CohortContract:
    scope = {
        "start_utc": OOS_START,
        "end_utc": OOS_END,
        "markets": ["perp"],
        "instruments": [SYMBOL],
        "symbols": [SYMBOL],
        "campaign_id": card.campaign_id,
        "silo": card.silo.value,
        # The synthetic OOS window counts as exposed: the evidence is HISTORICAL_PASS (H).
        "window_exposed_before_evaluation": True,
        "card_version": card.version,
    }
    return CohortContract.model_validate(
        {
            "cohort_id": cohort_id,
            "evidence_scope": scope,
            "candidate_ids": [card.card_id],
            "selection_rule": "ALL_MEETING_CRITERIA",
            "evaluation_at": EVALUATED,
            "evaluation_window": {"start_utc": OOS_START, "end_utc": OOS_END},
            "purpose": "OOS",
            "cost_basis": {
                "cost_model": "perp:stress/robust_1",
                "tick_bp": 1.0,
                "execution_mode": "taker",
                "order_type": "TAKER",
                "fill_policy": "NEXT_BAR_CLOSE",
            },
            "statistics": ["net_sharpe", "net_calmar", "max_drawdown", "trade_count"],
            "criteria": {
                "economic_rule": "CALMAR_OR_SHARPE",
                "min_net_calmar": 2.0,
                "min_net_sharpe": 1.0,
                "max_drawdown_abs": 0.25,
            },
            "primary_endpoint": "net_sharpe",
            "test_count": 1,
            "adjustment": "NONE",
            "release_at": ISSUED,
            "release_fields": ["cohort_id", "candidate_id", "decision", "evidence_class"],
            "reporting_rule": "approved aggregates",
            "frozen_at": FROZEN_AT,
        }
    )


def _clock(text: str) -> Callable[[], datetime]:
    return lambda: utc_time(text)


# --------------------------------------------------------------------------------------
# the end-to-end chain
# --------------------------------------------------------------------------------------


def test_controller_stage3_to_zone_b_candidate_report(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = emulate_docker(monkeypatch)
    case = make_zones(tmp_path_factory.mktemp("w2e2e"))
    zone_a_paths, zone_b_paths = case.zones[ZoneId.ZONE_A], case.zones[ZoneId.ZONE_B]

    # ---- Zone A: one real cycle, unified contract, real statistics ----------------------
    controller = build_hourly_controller(zone_a_paths.ledger_db)
    [result] = controller.run_campaign(1, seed=SEED, use_sandbox=True)
    assert result["status"] == "COMPLETED", result
    [card_id] = result["freeze_pending"]
    ledger = controller.ledger
    rows = ledger.query_events(table="cards", filters={"card_id": card_id, "version": 1})
    card = HypothesisCard.model_validate(json.loads(rows[0]["payload_json"])["card"])
    assert card.primary_estimand["symbols"] == [SYMBOL]

    [pending] = ledger.query_events(filters={"event_type": "FREEZE_PENDING"})
    assert pending["node_id"] == card.card_id
    assert pending["spec_hash"] == compute_spec_hash(card)
    pending_payload = ledger_payload(pending)
    assert pending_payload["card_id"] == card.card_id
    assert pending_payload["card_version"] == card.version
    [verdict] = ledger.query_events(
        table="verdicts", filters={"verdict_id": pending_payload["verdict_id"]}
    )
    assert (verdict["stage"], verdict["decision"], verdict["execution_status"]) == (
        3,
        "ADVANCE",
        "VALID",
    )
    mvs = json.loads(verdict["payload_json"])["uncertainty"]["mvs"]
    assert mvs["evidence"]["sufficient"] is True
    assert mvs["evidence"]["effective_trades"] > 0
    assert mvs["evidence"]["calendar_days"] == IS_HOURS // 24
    [run] = ledger.query_events(table="runs", filters={"run_id": verdict["run_id"]})
    run_payload = json.loads(run["payload_json"])
    assert run["stage"] == 3
    assert run["seed"] == SEED
    assert run["data_manifest_id"] == "synthetic-evrl-lite-v1"
    assert run_payload["entry_fn"] == "compute_forecast"
    assert run_payload["execution_contract"] == "tier_a_forecast_v1"
    assert run_payload["sandbox_mode"] == "DOCKER_TIER_A"
    assert run_payload["strategy_source"] == A1_STRATEGY
    strategy = zone_a_paths.root / "frozen_strategy.py"
    strategy.write_bytes(run_payload["strategy_source"].encode("utf-8"))
    code_hash = hashlib.sha256(strategy.read_bytes()).hexdigest()
    assert run["code_hash"] == code_hash == hashlib.sha256(A1_STRATEGY.encode()).hexdigest()
    zone_a_runs = len(docker.mounts)
    assert zone_a_runs >= 2  # the IS run plus leakage replays went through the Tier A runner

    # ---- human freeze -------------------------------------------------------------------
    cohort = oos_cohort(card, "cohort-w2-e2e")
    budget = BudgetManager(
        zone_a_paths.root / "cohort-budget.sqlite",
        ROOT / "policies" / "budget_defaults.yaml",
        ledger,
    )
    manager = LocalCohortManager(ledger, budget)
    manager.preregister_cohort(cohort)
    request = build_freeze_authorization_request(
        zone_a_ledger=ledger,
        card=card,
        strategy_file=strategy,
        cohort_contract=cohort,
        release_policy_path=RELEASE_POLICY,
        approver_id=APPROVER,
        signed_at_utc=SIGNED,
    )
    authorization = sign_freeze_authorization(request, case.human_key, APPROVER)
    workflow = FreezeWorkflow(
        ledger, manager, trust_anchors_path=case.anchors, clock=_clock(APPROVED)
    )
    bundle = workflow.approve_freeze(
        card=card,
        strategy_file=strategy,
        cohort_contract=cohort,
        authorization=authorization,
        release_policy_path=RELEASE_POLICY,
    )
    assert bundle.code_hash == code_hash

    # ---- Zone B: register (exposure ledger pinned), run, judge, release, handoff --------
    zone_b = AppendOnlyLedger(zone_b_paths.ledger_db, ZoneId.ZONE_B)
    zone_b.initialize()
    registration = register_frozen_cohort(
        zone_b,
        cohort,
        code_sha256={card.card_id: code_hash},
        approved_by=APPROVER,
        release_policy_path=RELEASE_POLICY,
        clock=_clock(REGISTERED),
        exposure_ledger=ledger,
    )
    assert registration.exposure_ledger_path is not None
    assert zone_b_paths.sealed_vault is not None
    runner = ZoneBTrustedRunner(
        zone_b_paths,
        zone_b_paths.sealed_vault,
        DockerTierARunner(SandboxConfig(), zone_map=case.zones),
        zone_b,
        zone_map=case.zones,
        clock=_clock(EVALUATED),
        leakage_cuts=3,
    )
    oos_bars = synthetic_bars([SYMBOL], utc_time(OOS_START), OOS_HOURS, seed=SEED + 1)
    sim = runner.run_isolated_strategy(
        strategy_file=strategy,
        expected_sha256=code_hash,
        cohort_contract=cohort,
        oos_bars_loader=lambda: oos_bars,
        candidate_id=card.card_id,
        funding=synthetic_funding(oos_bars),
        bar_interval_ms=HOUR_MS,
    )
    assert sim["execution_status"] == "VALID", sim.get("error")
    assert sim["isolation"] == "DOCKER_TIER_A"
    assert len(docker.mounts) > zone_a_runs
    verdict_b = ZoneBTrustedJudge(clock=_clock(EVALUATED)).evaluate_cohort(
        cohort=cohort, sim_results={card.card_id: sim}, zone_b_ledger=zone_b, exposure_ledger=ledger
    )[card.card_id]
    assert verdict_b.evidence_class is EvidenceClass.HISTORICAL_PASS
    assert verdict_b.decision is not None and verdict_b.decision.value == "ADVANCE"
    ReleaseFilter(
        RELEASE_POLICY,
        zone_b,
        zone_b_paths=zone_b_paths,
        zone_map=case.zones,
        clock=_clock(ISSUED),
    ).filter_and_record_release(
        verdict_id=verdict_b.verdict_id or "",
        recipient=HANDOFF_RECIPIENT,
        purpose=HANDOFF_PURPOSE,
    )
    [frozen_row] = ledger.query_events(filters={"event_type": "FROZEN"})
    handoff = issue_freeze_handoff(
        zone_b_ledger=zone_b,
        zone_b_paths=zone_b_paths,
        zone_map=case.zones,
        release_policy_path=RELEASE_POLICY,
        trust_anchors_path=case.anchors,
        frozen_record=ledger_payload(frozen_row),
        cohort=cohort,
        candidate_id=card.card_id,
        clock=_clock(ISSUED),
    )

    # ---- Zone A: finalize and report ----------------------------------------------------
    state = FreezeWorkflow(
        ledger, manager, trust_anchors_path=case.anchors, clock=_clock(FINALIZED)
    ).finalize_oos_and_mark_ready(frozen_bundle=bundle, handoff=handoff)
    assert state is OwnLifecycleState.LIVE_PILOT_READY
    report = build_candidate_report(
        zone_a_ledger=ledger,
        card=card,
        frozen_bundle=bundle,
        report_inputs=CandidateReportInputs(
            hedge_leg_margin_constraints=[],
            known_limitations=["Synthetic hourly market; HISTORICAL_PASS evidence only."],
            exposure_notes="UNKNOWN",
            factor_betas="UNKNOWN",
        ),
        parity_report=None,
        trust_anchors_path=case.anchors,
        out_md_path=zone_a_paths.root / "candidate-report.md",
        clock=_clock(REPORTED),
    )
    text = report.read_text(encoding="utf-8")
    assert f"{GRADE_PREFIX}H" in text
    sidecar = json.loads(report.with_suffix(".json").read_text(encoding="utf-8"))
    assert sidecar["header"]["evidence_grade"] == "H"
    performance = sidecar["sections"]["performance_index_metrics"]
    for key in ("calmar", "sharpe", "max_drawdown", "expected_shortfall", "recovery_period"):
        value = performance[key]
        assert isinstance(value, int | float) and not isinstance(value, bool), (key, value)
        assert math.isfinite(value), (key, value)


# --------------------------------------------------------------------------------------
# IS (controller) vs OOS (Zone B) parity on one frozen strategy
# --------------------------------------------------------------------------------------

_PARITY_START = datetime(2022, 1, 1, tzinfo=UTC)
_PARITY_HOURS = 24 * 30
_PARITY_KEYS = ("net_calmar", "net_sharpe", "max_drawdown", "total_return", "c_star_one_way_bp")


def _parity_cohort(symbols: Sequence[str], cohort_id: str) -> CohortContract:
    end = _PARITY_START + timedelta(hours=_PARITY_HOURS - 1)
    return CohortContract.model_validate(
        {
            "cohort_id": cohort_id,
            "evidence_scope": {
                "campaign_id": "crypto_evrl_lite_c1",
                "silo": "CR",
                "market": "perp",
                "symbols": list(symbols),
                "window_exposed_before_evaluation": True,
            },
            "candidate_ids": ["cand-parity"],
            "selection_rule": "ALL_MEETING_CRITERIA",
            "evaluation_at": "2022-02-01T00:00:00Z",
            "evaluation_window": {
                "start_utc": _PARITY_START.isoformat().replace("+00:00", "Z"),
                "end_utc": end.isoformat().replace("+00:00", "Z"),
            },
            "purpose": "W2 IS/OOS controller parity",
            "cost_basis": {"cost_model": "perp:stress/robust_1", "tick_bp": 1.0},
            "statistics": ["net_calmar", "net_sharpe", "max_drawdown"],
            "criteria": {
                "economic_rule": "CALMAR_OR_SHARPE",
                "min_net_calmar": 2.0,
                "min_net_sharpe": 1.0,
                "max_drawdown_abs": 0.25,
            },
            "primary_endpoint": "net_sharpe",
            "test_count": 1,
            "adjustment": "NONE",
            "release_fields": ["cohort_id", "candidate_id", "evidence_class", "decision"],
            "reporting_rule": "report every candidate verdict",
            "frozen_at": "2021-12-31T00:00:00Z",
        }
    )


def measure_on(controller: CycleController, root: Path, bars: pl.DataFrame) -> None:
    """Measure on these hourly bars, whose days become the in-sample window."""
    window_of = controller._window
    first, last = bars["ts"].min(), bars["ts"].max()
    days = {
        "start_utc": first.isoformat(),
        "end_utc": (last + timedelta(hours=1, milliseconds=-1)).isoformat(),
    }
    controller._window = lambda name: {**window_of(name), **(days if name == "is" else {})}
    controller._bridge = _ParityData(root, bars)


@pytest.mark.parametrize(
    ("profile", "strategy", "symbols"),
    [
        ("A1", A1_STRATEGY, ("SYNTH-A",)),
        ("A3", A3_STRATEGY, ("SYNTH-A", "SYNTH-B", "SYNTH-C")),
    ],
)
def test_controller_is_and_zone_b_oos_metrics_agree(
    tmp_path_factory: pytest.TempPathFactory,
    profile: str,
    strategy: str,
    symbols: tuple[str, ...],
) -> None:
    root = tmp_path_factory.mktemp("parity")
    zones = load_zone_config(ROOT / "policies" / "zones.yaml", override_root=root)
    for paths in zones.values():
        paths.root.mkdir(parents=True, exist_ok=True)
    zone_b_paths = zones[ZoneId.ZONE_B]
    assert zone_b_paths.sealed_vault is not None
    zone_b_paths.sealed_vault.mkdir(parents=True, exist_ok=True)
    bars = synthetic_bars(symbols, _PARITY_START, _PARITY_HOURS)
    funding = synthetic_funding(bars)

    # Zone A: the controller's own measurement (data bridge funding, tick map, simulator).
    controller = build_hourly_controller(
        zones[ZoneId.ZONE_A].ledger_db, strategy=strategy, symbols=symbols
    )
    measure_on(controller, zones[ZoneId.ZONE_A].root, bars)
    card_payload = _card(1, 1)
    card_payload.update(card_id="card-parity", root_id="root-parity", profiles=[profile])
    card_payload["primary_estimand"]["symbols"] = list(symbols)
    card = HypothesisCard.model_validate(
        {**card_payload, "version": 1, "campaign_id": controller.mandate.campaign_id}
    )
    signals = runpy.run_path(str(_write(root / "strategy_a.py", strategy)))["compute_forecast"](
        bars
    )
    impl = _Implementation(
        card,
        "spec",
        "lock",
        strategy,
        "fixture",
        {"entry_fn": "compute_forecast", "code_hash": "x"},
        bars,
        signals,
        True,
        costs=controller._cost_data(card, "compute_forecast", bars.lazy()),
    )
    measured = controller._measure_unified(impl, SEED)
    assert measured.metrics is not None

    # Zone B: the trusted runner on the same bars and funding.
    zone_b = AppendOnlyLedger(zone_b_paths.ledger_db, ZoneId.ZONE_B)
    zone_b.initialize()
    cohort = _parity_cohort(symbols, f"cohort-parity-{profile.lower()}")
    frozen = _write(root / "frozen" / "strategy.py", strategy)
    sha = hashlib.sha256(frozen.read_bytes()).hexdigest()
    register_frozen_cohort(
        zone_b,
        cohort,
        code_sha256={"cand-parity": sha},
        approved_by=APPROVER,
        release_policy_path=RELEASE_POLICY,
        clock=lambda: datetime(2021, 12, 31, 12, tzinfo=UTC),
    )
    result = ZoneBTrustedRunner(
        zone_b_paths,
        zone_b_paths.sealed_vault,
        RestrictedSubprocessRunner(timeout_sec=120),
        zone_b,
        zone_map=zones,
        clock=lambda: datetime(2022, 2, 1, tzinfo=UTC),
        leakage_cuts=1,
        cut_seed_factory=lambda: 7,
    ).run_isolated_strategy(
        strategy_file=frozen,
        expected_sha256=sha,
        cohort_contract=cohort,
        oos_bars_loader=lambda: bars,
        funding=funding,
        bar_interval_ms=HOUR_MS,
    )
    assert result["execution_status"] == "VALID", result["error"]
    for key in _PARITY_KEYS:
        is_value, oos_value = measured.metrics[key], result["metrics"][key]
        assert is_value is not None and oos_value is not None, key
        assert math.isclose(is_value, oos_value, rel_tol=0.0, abs_tol=1e-12), (
            key,
            is_value,
            oos_value,
        )
    assert measured.fill_count == int(result["metrics"]["trade_count"])


class _ParityData(cli._FixtureData):
    """IS data bridge serving exactly the parity bars' funding."""

    def __init__(self, root: Path, bars: pl.DataFrame) -> None:
        super().__init__(root)
        self._frame = bars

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
        assert logical_window == "is" and dataset == "funding"
        frame = (
            self._frame if symbols is None else self._frame.filter(pl.col("symbol").is_in(symbols))
        )
        return synthetic_funding(frame)


def _write(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(source.encode("utf-8"))
    return path
