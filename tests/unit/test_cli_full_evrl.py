"""W2-CONTROLLER-CLI-E2E: the Full EVRL controller options and the integrated cycle CLI.

Covers knowledge seeding (default on outside the synthetic fixture, idempotent), dynamic
knowledge queries, the ``run --mode full`` path, procedural lesson sync, and every new
subcommand (``retrospective``, ``reopen-audit``, ``freeze-request``, ``freeze-approve``,
``zone-b-eval``, ``finalize-report``) including their explicit error exits. The freeze
chain reuses the synthetic hourly controller of
``tests/pipeline/test_controller_to_zone_b_e2e.py`` (loaded by path: ``tests/pipeline`` is
not a package).
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import polars as pl
import pytest
import yaml

import core.clock
from core.budget import BudgetManager
from core.cli_adapters import CliInvocationResult, sha256_hex
from core.contracts import CliProvider, ZoneId
from core.host_memory import plan_memory
from core.schemas import HypothesisCard
from evaluation import freeze_trust
from evaluation.cohort import LocalCohortManager
from evaluation.freeze import build_freeze_authorization_request
from evaluation.freeze_trust import (
    HumanFreezeAuthorization,
    sign_freeze_authorization,
)
from evaluation.zone_b import trusted_runner
from evaluation.zone_b.trusted_runner import ATTEMPT_EVENT_TYPE
from registry.ledger import AppendOnlyLedger
from research.cycle import cli
from research.cycle.controller import CycleController, _Implementation
from research.diagnosis.procedural_handoff import derive_impl_defect_lessons
from research.knowledge.fts_store import FTSKnowledgeStore

ROOT = Path(__file__).resolve().parents[2]
MANDATE = ROOT / "policies" / "mandates" / "crypto_evrl_lite_c1.yaml"
_E2E_PATH = ROOT / "tests" / "pipeline" / "test_controller_to_zone_b_e2e.py"


def _e2e() -> ModuleType:
    name = "w2_controller_e2e_helpers"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _E2E_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def _run_cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, Any, str]:
    capsys.readouterr()
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if code == 0 and captured.out.strip() else None
    return code, payload, captured.err


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------------------
# knowledge seeding and dynamic queries
# --------------------------------------------------------------------------------------


def test_knowledge_seeding_is_explicit_for_fixture_and_idempotent(tmp_path: Path) -> None:
    ledger_path = tmp_path / "zone_a.sqlite"
    knowledge = ledger_path.with_suffix(".knowledge.sqlite")
    manifest = ROOT / "policies" / "doc_manifest.yaml"

    unseeded = cli.build_controller(
        MANDATE, ledger_path, offline_fixture=True, memory=plan_memory("parallel", 16.0)
    )
    assert unseeded._knowledge.search("funding", limit=12) == []

    seeded = cli.build_controller(
        MANDATE,
        ledger_path,
        offline_fixture=True,
        seed_knowledge=True,
        memory=plan_memory("parallel", 16.0),
    )
    atoms = seeded._knowledge.search("funding", limit=50)
    assert atoms, "seed_knowledge=True must index knowledge/atoms"
    assert FTSKnowledgeStore(knowledge, manifest).seed_default_atoms() == 0

    again = cli.build_controller(
        MANDATE,
        ledger_path,
        offline_fixture=True,
        seed_knowledge=True,
        memory=plan_memory("parallel", 16.0),
    )
    assert again._knowledge.search("funding", limit=50) == atoms
    assert again.evrl_mode == "LITE"


def test_build_controller_rejects_unknown_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown EVRL mode"):
        cli.build_controller(
            MANDATE,
            tmp_path / "zone_a.sqlite",
            memory=plan_memory("parallel", 16.0),
            offline_fixture=True,
            evrl_mode="MEDIUM",  # type: ignore[arg-type]
        )


def test_knowledge_queries_follow_cycle_state_before_defaults(tmp_path: Path) -> None:
    controller = cli.build_controller(
        MANDATE,
        tmp_path / "zone_a.sqlite",
        offline_fixture=True,
        memory=plan_memory("parallel", 16.0),
    )

    fallback = controller._knowledge_queries([], [], [])
    assert fallback[:3] == ("crypto", "funding", "momentum")
    assert len(fallback) == len(set(fallback)) <= 12

    dynamic = controller._knowledge_queries(
        [{"panel_id": "basis_dispersion", "payload": {"transform": "zscore"}}],
        [{"label": "Liquidation", "mechanism_family": "VOLATILITY"}],
        [{"next_test": "Retest decay"}, {"next_test": "Probe stablecoin"}],
    )
    # Observation, map cell, then lesson terms (newest lesson first), before the mandate.
    assert dynamic[:8] == (
        "basis",
        "dispersion",
        "zscore",
        "liquidation",
        "volatility",
        "probe",
        "stablecoin",
        "retest",
    )
    assert "momentum" not in dynamic[:8]
    assert len(dynamic) == len(set(dynamic)) <= 12

    # Cycle terms are bounded so the mandate objective always keeps a share of the queries.
    flood = controller._knowledge_queries(
        [{"panel_id": f"panel{chr(97 + i)}{chr(97 + i)}"} for i in range(20)], [], []
    )
    assert len(flood) == 12
    assert all(term.startswith("panel") for term in flood[:8])
    assert not any(term.startswith("panel") for term in flood[8:])


# --------------------------------------------------------------------------------------
# run --mode full and procedural lesson sync
# --------------------------------------------------------------------------------------


def test_cli_run_full_mode_offline_fixture(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    queries: list[str] = []
    original = FTSKnowledgeStore.search

    def spy(self: FTSKnowledgeStore, query: str, *args: Any, **kwargs: Any) -> Any:
        queries.append(query)
        return original(self, query, *args, **kwargs)

    monkeypatch.setattr(FTSKnowledgeStore, "search", spy)
    ledger_path = tmp_path / "zone_a.sqlite"
    code, results, err = _run_cli(
        capsys,
        "run",
        "--mode",
        "full",
        "--memory-mode",
        "parallel",
        "--offline-fixture",
        "--cycles",
        "1",
        "--seed",
        "3",
        "--ledger-path",
        str(ledger_path),
        "--json",
    )
    assert code == 0, err
    [result] = results
    assert result["status"] == "COMPLETED"
    assert result["evrl_mode"] == "FULL"
    assert isinstance(result["procedural_lessons"], list)
    assert queries[:3] == ["crypto", "funding", "momentum"]

    ledger = AppendOnlyLedger(ledger_path, ZoneId.ZONE_A)
    ledger.initialize()
    campaign = "CR_EVRL_LITE_C1"  # policies/mandates/crypto_evrl_lite_c1.yaml campaign_id
    # Full mode left nothing to backfill.
    assert derive_impl_defect_lessons(ledger, campaign) == ()

    code, audit, err = _run_cli(
        capsys, "reopen-audit", "--ledger-path", str(ledger_path), "--seed", "5", "--json"
    )
    assert code == 0, err
    assert audit["command"] == "reopen-audit"
    # Nothing computes a refutation bound, so no verdict can be REFUTED yet.
    assert audit["target"] is None
    assert audit["scope_verdicts"] == 0 or "refutation bound" in audit["reason"]

    code, retro, err = _run_cli(
        capsys,
        "retrospective",
        "--offline-fixture",
        "--ledger-path",
        str(ledger_path),
        "--json",
    )
    assert code == 0, err
    assert retro["command"] == "retrospective"
    assert retro["synced_lessons"] == []
    assert isinstance(retro["should_trigger"], bool)
    assert len(retro["inputs_sha256"]) == 64
    assert retro["proposal"] is None


@pytest.mark.parametrize(
    ("outcomes", "reason"),
    [
        ([], "no scope verdict yet"),
        (["INCONCLUSIVE", "SUPPORTED"], "no part of the program computes"),
        (["REFUTED", "SUPPORTED"], "contradicted by a later one"),
        (["REFUTED"], None),
    ],
)
def test_reopen_audit_says_why_it_has_no_target(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    outcomes: list[str],
    reason: str | None,
) -> None:
    path = tmp_path / "zone_a.sqlite"
    AppendOnlyLedger(path, ZoneId.ZONE_A).initialize()
    rows = [
        {
            "seq_id": n,
            "verdict_id": "v",
            "outcome": outcome,
            "scope_json": "{}",
            "payload_json": "{}",
        }
        for n, outcome in enumerate(outcomes)
    ]
    monkeypatch.setattr(AppendOnlyLedger, "query_events", lambda *_, **__: rows)
    code, audit, err = _run_cli(capsys, "reopen-audit", "--ledger-path", str(path), "--json")
    assert code == 0, err
    assert (audit["target"] is None) is (reason is not None)
    assert audit["reason"] is None if reason is None else reason in audit["reason"]


def _seed_interrupted_cycle(ledger: AppendOnlyLedger, campaign: str) -> str:
    """An INVALID IMPL_DEFECT Stage 0 verdict whose cycle stopped before its autopsy."""
    scope = {
        "campaign_id": campaign,
        "stage": 0,
        "card_id": "card-interrupted",
        "card_version": 1,
        "root_id": "root-interrupted",
    }
    ledger.insert_record(
        "runs",
        {**scope, "run_id": "run_card-interrupted_0", "spec_hash": "s1", "attempt": 1},
    )
    ledger.insert_record(
        "verdicts",
        {
            **scope,
            "run_id": "run_card-interrupted_0",
            "verdict_id": "verdict_run_card-interrupted_0",
            "execution_status": "INVALID",
            "failure_tags_json": ["IMPL_DEFECT"],
            "payload_json": {"uncertainty": {"failure": "strategy raised"}},
        },
    )
    return "verdict_run_card-interrupted_0"


@pytest.mark.parametrize("sync", [True, False])
def test_sync_procedural_lessons_backfills_impl_defects(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, sync: bool
) -> None:
    e2e = _e2e()
    e2e.emulate_docker(monkeypatch)
    zones = e2e.make_zones(tmp_path_factory.mktemp("syncw2"))
    ledger_path = zones.zones[ZoneId.ZONE_A].ledger_db
    # No compute_forecast/propose_orders: every executed card is an IMPL_DEFECT.
    controller = e2e.build_hourly_controller(
        ledger_path,
        strategy="VALUE = 1\n",
        evrl_mode="FULL" if sync else "LITE",
        sync_procedural_lessons=sync,
    )
    campaign = controller.mandate.campaign_id
    _seed_interrupted_cycle(controller.ledger, campaign)
    [result] = controller.run_campaign(1, seed=11, use_sandbox=True)
    assert result["status"] == "COMPLETED"
    assert result["freeze_pending"] == []
    invalid = controller.ledger.query_events(
        table="verdicts", filters={"campaign_id": campaign, "execution_status": "INVALID"}
    )
    assert any(row["card_id"] != "card-interrupted" for row in invalid)
    remaining = derive_impl_defect_lessons(controller.ledger, campaign)
    if sync:
        [lesson_id] = result["procedural_lessons"]
        assert remaining == ()
        [row] = controller.ledger.query_events(table="lessons", filters={"lesson_id": lesson_id})
        assert row["learning_kind"] == "PROCEDURAL"
        assert json.loads(row["source_runs_json"]) == ["run_card-interrupted_0"]
    else:
        assert result["procedural_lessons"] == []
        # LITE leaves the orphan for a later sync; this cycle's own verdicts have autopsies.
        assert len(remaining) == 1


# --------------------------------------------------------------------------------------
# freeze-request -> freeze-approve -> zone-b-eval -> finalize-report (real clock)
# --------------------------------------------------------------------------------------


def _attempts(zone_b_db: Path) -> list[dict[str, Any]]:
    if not zone_b_db.is_file():
        return []
    ledger = AppendOnlyLedger(zone_b_db, ZoneId.ZONE_B)
    ledger.initialize()
    return ledger.query_events(table="events", filters={"event_type": ATTEMPT_EVENT_TYPE})


def _frozen_events(ledger: AppendOnlyLedger) -> list[dict[str, Any]]:
    return ledger.query_events(filters={"event_type": "FROZEN"})


class _AnyDatetime(type):
    def __instancecheck__(cls, value: object) -> bool:
        return isinstance(value, datetime)


class _SteppedClock(datetime, metaclass=_AnyDatetime):
    """``datetime`` whose ``now`` moves 1 ms a reading and otherwise only when told to.

    The chronology of the chain is then the same on any machine, however slow.
    """

    current: datetime

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> Any:
        cls.current += timedelta(milliseconds=1)
        return cls.current.astimezone(tz)


def test_cli_freeze_zone_b_and_report_chain(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    e2e = _e2e()
    e2e.emulate_docker(monkeypatch)
    case = e2e.make_zones(tmp_path_factory.mktemp("cliw2"))
    zone_a, zone_b_paths = case.zones[ZoneId.ZONE_A], case.zones[ZoneId.ZONE_B]
    assert zone_b_paths.sealed_vault is not None
    controller = e2e.build_hourly_controller(zone_a.ledger_db)
    [result] = controller.run_campaign(1, seed=e2e.SEED, use_sandbox=True)
    [card_id] = result["freeze_pending"]
    rows = controller.ledger.query_events(table="cards", filters={"card_id": card_id})
    card = HypothesisCard.model_validate(json.loads(rows[0]["payload_json"])["card"])

    # Every timestamp of the chain comes from one of these three modules.
    now = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=1)
    _SteppedClock.current = now
    for module in (core.clock, freeze_trust, trusted_runner):
        monkeypatch.setattr(module, "datetime", _SteppedClock)
    # Chronology: cohort lock (now) <= signed_at <= frozen_at <= approval <=
    # registration < evaluation_at <= evaluation. The OOS window is historical (exposed, H).
    signed = now + timedelta(seconds=2)
    frozen_at = signed + timedelta(seconds=1)
    evaluation_at = frozen_at + timedelta(seconds=25)
    window_start = (now - timedelta(days=60)).replace(minute=0, second=0)
    window_end = window_start + timedelta(hours=e2e.OOS_HOURS - 1)
    base = e2e.oos_cohort(card, "cohort-cli-w2")
    cohort = base.model_copy(
        update={
            "evidence_scope": {
                **base.evidence_scope,
                "start_utc": _iso(window_start),
                "end_utc": _iso(window_end),
            },
            "evaluation_window": {"start_utc": _iso(window_start), "end_utc": _iso(window_end)},
            "frozen_at": _iso(frozen_at),
            "evaluation_at": _iso(evaluation_at),
            "release_at": _iso(evaluation_at),
        }
    )
    cohort_json = zone_a.root / "cohort.json"
    cohort_json.write_text(json.dumps(cohort.model_dump(mode="json")), encoding="utf-8")
    export = zone_a.root / "export"
    strategy = export / "strategy.py"
    request_json = export / "request.json"
    ledger = str(zone_a.ledger_db)
    common = ["--ledger-path", ledger, "--card-id", card_id, "--cohort-json", str(cohort_json)]

    def request_args(strategy_out: Path, request_out: Path) -> list[str]:
        return [
            "freeze-request",
            *common,
            "--strategy-out",
            str(strategy_out),
            "--request-out",
            str(request_out),
            "--approver-id",
            e2e.APPROVER,
            "--signed-at",
            _iso(signed),
        ]

    # A Zone B destination is refused before anything is written or locked.
    leak = zone_b_paths.root / "leak" / "strategy.py"
    code, _, err = _run_cli(capsys, *request_args(leak, export / "leak.json"))
    assert code == 2 and "F_ZONE" in err
    assert not leak.exists() and not (export / "leak.json").exists()
    assert controller.ledger.query_events(table="cohorts") == []
    # A pre-existing request file is refused before the strategy is exported or locked.
    export.mkdir(parents=True)
    request_json.write_text("{}", encoding="utf-8")
    code, _, err = _run_cli(capsys, *request_args(strategy, request_json))
    assert code == 2 and "refusing to overwrite" in err
    assert not strategy.exists()
    assert controller.ledger.query_events(table="cohorts") == []
    request_json.unlink()

    code, request_out, err = _run_cli(capsys, *request_args(strategy, request_json), "--json")
    assert code == 0, err
    assert request_out["cohort_lock"] == "LOCKED"
    assert strategy.read_bytes() == e2e.A1_STRATEGY.encode("utf-8")
    assert request_out["code_hash"] == e2e.hashlib.sha256(strategy.read_bytes()).hexdigest()
    code, _, err = _run_cli(capsys, *request_args(strategy, request_json))
    assert code == 2 and "refusing to overwrite" in err

    request = json.loads(request_json.read_text(encoding="utf-8"))
    authorization = sign_freeze_authorization(request, case.human_key, e2e.APPROVER)
    auth_json = export / "authorization.json"
    auth_json.write_text(json.dumps(authorization.envelope()), encoding="utf-8")
    assert HumanFreezeAuthorization(**json.loads(auth_json.read_text(encoding="utf-8")))
    bad_auth = export / "bad-authorization.json"
    bad_auth.write_text(json.dumps({"payload": request}), encoding="utf-8")
    _SteppedClock.current = frozen_at + timedelta(seconds=1)
    approve = [
        "freeze-approve",
        *common,
        "--strategy",
        str(strategy),
        "--trust-anchors",
        str(case.anchors),
    ]
    code, _, err = _run_cli(
        capsys, *approve, "--authorization", str(bad_auth), "--bundle-out", str(export / "x.json")
    )
    assert code == 2 and "authorization" in err
    # Zone C and pre-existing bundle destinations leave FROZEN unrecorded.
    zone_c_bundle = case.zones[ZoneId.ZONE_C].root / "bundle.json"
    code, _, err = _run_cli(
        capsys, *approve, "--authorization", str(auth_json), "--bundle-out", str(zone_c_bundle)
    )
    assert code == 2 and "F_ZONE" in err
    assert not zone_c_bundle.exists()
    bundle_json = export / "bundle.json"
    bundle_json.write_text("{}", encoding="utf-8")
    code, _, err = _run_cli(
        capsys, *approve, "--authorization", str(auth_json), "--bundle-out", str(bundle_json)
    )
    assert code == 2 and "refusing to overwrite" in err
    assert _frozen_events(controller.ledger) == []
    bundle_json.unlink()

    code, approved, err = _run_cli(
        capsys,
        *approve,
        "--authorization",
        str(auth_json),
        "--bundle-out",
        str(bundle_json),
        "--json",
    )
    assert code == 0, err
    assert approved["state"] == "FROZEN"
    assert approved["code_hash"] == request_out["code_hash"]
    assert json.loads(bundle_json.read_text(encoding="utf-8"))["code_hash"] == approved["code_hash"]

    vault = zone_b_paths.sealed_vault
    vault.mkdir(parents=True, exist_ok=True)
    oos = e2e.synthetic_bars([e2e.SYMBOL], window_start, e2e.OOS_HOURS, seed=e2e.SEED + 1)
    bars_parquet, funding_parquet = vault / "oos-bars.parquet", vault / "oos-funding.parquet"
    oos.write_parquet(bars_parquet)
    e2e.synthetic_funding(oos).write_parquet(funding_parquet)
    zone_b_args = [
        "zone-b-eval",
        "--zone-root",
        str(case.root),
        "--ledger-path",
        ledger,
        "--card-id",
        card_id,
        "--cohort-json",
        str(cohort_json),
        "--approved-by",
        e2e.APPROVER,
        "--trust-anchors",
        str(case.anchors),
    ]
    evaluate = [
        "--strategy",
        str(strategy),
        "--bars-parquet",
        str(bars_parquet),
        "--funding-parquet",
        str(funding_parquet),
        "--bar-interval-ms",
        str(e2e.HOUR_MS),
    ]
    other = export / "other.py"
    other.write_bytes(b"VALUE = 2\n")
    code, _, err = _run_cli(capsys, *zone_b_args, "--strategy", str(other), "--register-only")
    assert code == 2 and "not the frozen code" in err
    code, _, err = _run_cli(
        capsys, *zone_b_args, "--strategy", str(export / "absent.py"), "--register-only"
    )
    assert code == 2 and "input file not found" in err

    code, registered, err = _run_cli(
        capsys, *zone_b_args, "--strategy", str(strategy), "--register-only", "--json"
    )
    assert code == 0, err
    assert registered["status"] == "REGISTERED"
    assert registered["exposure_ledger_pinned"] is True

    # Refused handoff destinations never claim the single evaluation attempt.
    secret = vault / "handoff.json"
    code, _, err = _run_cli(capsys, *zone_b_args, *evaluate, "--handoff-out", str(secret))
    assert code == 2 and "Zone B secrets" in err
    handoff_json = zone_a.root / "handoff.json"
    handoff_json.write_text("{}", encoding="utf-8")
    code, _, err = _run_cli(capsys, *zone_b_args, *evaluate, "--handoff-out", str(handoff_json))
    assert code == 2 and "refusing to overwrite" in err
    code, _, err = _run_cli(
        capsys,
        *zone_b_args,
        *evaluate[:2],
        "--bars-parquet",
        str(vault / "absent.parquet"),
        "--handoff-out",
        str(zone_a.root / "unused-handoff.json"),
    )
    assert code == 2 and "input file not found" in err
    assert _attempts(zone_b_paths.ledger_db) == []
    handoff_json.unlink()
    with pytest.raises(SystemExit) as exit_info:
        cli.main([*zone_b_args, "--strategy", str(strategy)])
    assert exit_info.value.code == 2

    _SteppedClock.current = evaluation_at
    code, evaluated, err = _run_cli(
        capsys, *zone_b_args, *evaluate, "--handoff-out", str(handoff_json), "--json"
    )
    assert code == 0, err
    assert evaluated["status"] == "EVALUATED"
    assert evaluated["isolation"] == "DOCKER_TIER_A"
    assert evaluated["execution_status"] == "VALID"
    assert evaluated["decision"] == "ADVANCE"
    assert evaluated["evidence_class"] == "HISTORICAL_PASS"
    assert len(_attempts(zone_b_paths.ledger_db)) == 1

    report_md = zone_a.root / "report" / "candidate-report.md"
    finalize = [
        "finalize-report",
        "--ledger-path",
        ledger,
        "--bundle-json",
        str(bundle_json),
        "--handoff-json",
        str(handoff_json),
        "--trust-anchors",
        str(case.anchors),
    ]
    # Malformed betas and an existing report are refused before the outcome is recorded.
    code, _, err = _run_cli(
        capsys, *finalize, "--report-out", str(report_md), "--factor-betas", '{"BTC": true}'
    )
    assert code == 2 and "--factor-betas" in err
    code, _, err = _run_cli(
        capsys, *finalize, "--report-out", str(report_md), "--factor-betas", '{"ETH": 0.1}'
    )
    assert code == 2 and "does not declare" in err
    code, _, err = _run_cli(
        capsys, *finalize, "--report-out", str(report_md), "--exposure-notes", ""
    )
    assert code == 2 and "invalid report inputs" in err
    report_md.parent.mkdir(parents=True)
    report_md.write_text("old", encoding="utf-8")
    code, _, err = _run_cli(capsys, *finalize, "--report-out", str(report_md))
    assert code == 2 and "refusing to overwrite" in err
    report_md.unlink()
    assert controller.ledger.query_events(filters={"event_type": "LIVE_PILOT_READY"}) == []

    code, final, err = _run_cli(
        capsys,
        *finalize,
        "--report-out",
        str(report_md),
        "--factor-betas",
        '{"BTC": 0.5}',
        "--known-limitation",
        "Synthetic hourly market.",
        "--json",
    )
    assert code == 0, err
    assert final["state"] == "LIVE_PILOT_READY"
    assert final["evidence_grade"] == "H"
    sidecar = json.loads(report_md.with_suffix(".json").read_text(encoding="utf-8"))
    assert sidecar["header"]["evidence_grade"] == "H"
    assert "BTC" in report_md.read_text(encoding="utf-8")


# --------------------------------------------------------------------------------------
# controller regressions (review W2B: MAJOR-1/2, MINOR-1/2)
# --------------------------------------------------------------------------------------


def _measuring_controller(
    tmp_path_factory: pytest.TempPathFactory, bars: pl.DataFrame
) -> tuple[ModuleType, CycleController]:
    e2e = _e2e()
    case = e2e.make_zones(tmp_path_factory.mktemp("regw2"))
    zone_a = case.zones[ZoneId.ZONE_A]
    controller = e2e.build_hourly_controller(zone_a.ledger_db)
    e2e.measure_on(controller, zone_a.root, bars)
    return e2e, controller


def _implementation(
    e2e: ModuleType,
    controller: CycleController,
    bars: pl.DataFrame,
    signals: pl.DataFrame,
    **estimand: Any,
) -> _Implementation:
    payload = e2e._card(1, 1)
    payload.update(card_id="card-regression", root_id="root-regression")
    payload["primary_estimand"].update(estimand)
    card = HypothesisCard.model_validate(
        {**payload, "version": 1, "campaign_id": controller.mandate.campaign_id}
    )
    metadata = {"entry_fn": "compute_forecast", "code_hash": "0" * 64}
    costs = controller._cost_data(card, "compute_forecast", bars.lazy())
    return _Implementation(
        card, "spec", "lock", "x", "fixture", metadata, bars, signals, True, costs=costs
    )


def _shocked_bars(e2e: ModuleType, shocks: dict[int, float]) -> pl.DataFrame:
    bars = e2e.synthetic_bars([e2e.SYMBOL], e2e.IS_START, 24 * 30)
    close = bars["close"].to_numpy().copy()
    for index, factor in shocks.items():
        close[index:] *= factor
    return bars.with_columns(
        pl.Series("open", close),
        pl.Series("high", close * 1.001),
        pl.Series("low", close * 0.999),
        pl.Series("close", close),
    )


@pytest.mark.parametrize(
    ("target", "shocks", "ruined"),
    [
        (1.0, {5: 0.4, 10: 0.4}, False),  # two -60% hours: additive day -120%, NAV 0.16
        (-1.0, {24 * 10 + 5: 2.5}, True),  # +150% on day 11 against a full short: ruin
    ],
)
def test_heavy_daily_losses_are_judged_not_impl_defects(
    tmp_path_factory: pytest.TempPathFactory, target: float, shocks: dict[int, float], ruined: bool
) -> None:
    e2e = _e2e()
    bars = _shocked_bars(e2e, shocks)
    e2e, controller = _measuring_controller(tmp_path_factory, bars)
    signals = bars.select("ts", "symbol", pl.lit(target).alias("target_position"))
    impl = _implementation(e2e, controller, bars, signals)
    measured = controller._measure_unified(impl, e2e.SEED)
    assert measured.nav_returns is not None
    assert min(measured.nav_returns) >= -1.0
    # The additive daily breakdown (MVS yearly/stress) is kept below -100%.
    assert float(measured.daily["net"].min()) < -1.0
    if ruined:
        assert measured.nav_returns[-1] == -1.0
        assert measured.nav.max_drawdown == -1.0  # a ruin stop is a total loss, not below
        assert measured.metrics is not None and measured.metrics["max_drawdown"] < -1.0
    else:
        assert measured.nav_returns[0] > -1.0
    assessment = controller._test(impl, e2e.SEED, 1)
    first = assessment.verdicts[0]
    assert first.execution_status.value != "INVALID", first.failure_tags
    assert "IMPL_DEFECT" not in first.failure_tags
    assert assessment.verdicts[-1].decision is not None
    assert assessment.verdicts[-1].decision.value != "ADVANCE"


def test_additive_returns_below_minus_one_fail_walk_forward(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    e2e = _e2e()
    bars = e2e.synthetic_bars([e2e.SYMBOL], e2e.IS_START, 24 * 30)
    e2e, controller = _measuring_controller(tmp_path_factory, bars)
    signals = e2e.synthetic_bars([e2e.SYMBOL], e2e.IS_START, 24 * 30).select(
        "ts", "symbol", pl.lit(0.5).alias("target_position")
    )
    impl = _implementation(e2e, controller, bars, signals)
    measured = controller._measure_unified(impl, e2e.SEED)
    # The legacy additive path (no compounded NAV returns) with a day beyond -100%.
    legacy = replace(
        measured,
        nav_returns=None,
        daily=measured.daily.with_columns(
            pl.when(pl.int_range(pl.len()) == 3).then(-1.5).otherwise(pl.col("net")).alias("net")
        ),
    )
    stats = controller._statistics(impl.card, legacy, e2e.SEED)
    assert stats.walk_forward.status == "FAIL"
    assert stats.walk_forward.fold_count == 0
    assert stats.bootstrap is None
    assert stats.folds  # the chronology record is still kept


def test_declared_non_overlap_cannot_suppress_hac_on_multi_day_holding(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    e2e = _e2e()
    bars = e2e.synthetic_bars([e2e.SYMBOL], e2e.IS_START, 24 * 30)
    e2e, controller = _measuring_controller(tmp_path_factory, bars)
    signals = runpy_forecast(e2e.A1_STRATEGY, bars)
    impl = _implementation(
        e2e, controller, bars, signals, horizon_bars=240, overlapping_horizon=False
    )
    stats = controller._statistics(impl.card, controller._measure_unified(impl, 1), 1)
    assert stats.overlapping_horizon is True
    assert stats.hac is not None
    short = _implementation(e2e, controller, bars, signals, horizon_bars=12)
    assert controller._statistics(short.card, controller._measure_unified(short, 1), 1).hac is None


def test_integer_epoch_ms_forecast_runs_the_placebo(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    e2e = _e2e()
    bars = e2e.synthetic_bars([e2e.SYMBOL], e2e.IS_START, 24 * 30)
    e2e, controller = _measuring_controller(tmp_path_factory, bars)
    signals = runpy_forecast(e2e.A1_STRATEGY, bars)
    as_datetime = controller._measure_unified(
        _implementation(e2e, controller, bars, signals), e2e.SEED
    )
    integer = signals.with_columns(pl.col("ts").dt.epoch("ms"))
    assert integer.schema["ts"] == pl.Int64
    as_integer = controller._measure_unified(
        _implementation(e2e, controller, bars, integer), e2e.SEED
    )
    assert as_integer.placebo is not None
    assert as_integer.placebo == as_datetime.placebo
    assert as_integer.metrics == as_datetime.metrics


def runpy_forecast(source: str, bars: pl.DataFrame) -> pl.DataFrame:
    namespace: dict[str, Any] = {}
    exec(compile(source, "<trusted fixture>", "exec"), namespace)  # noqa: S102 - test fixture
    return cast(pl.DataFrame, namespace["compute_forecast"](bars))


def test_unexecuted_r06_child_does_not_block_freezing_its_parent(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    e2e = _e2e()
    e2e.emulate_docker(monkeypatch)
    case = e2e.make_zones(tmp_path_factory.mktemp("r06w2"))
    original = e2e._CandidateRunner.invoke

    def invoke(
        self: Any, provider: CliProvider, model_name: str, prompt_text: str, **kwargs: Any
    ) -> CliInvocationResult:
        contract = prompt_text.split("[JOB CONTRACT | controller-assigned, read-only]\n", 1)[1]
        job, _ = json.JSONDecoder().raw_decode(contract)
        parents = re.findall(r'"hypothesis_version"\s*:\s*"(card_[0-9a-f]+:v1)"', prompt_text)
        if job["task_id"] != "hypothesis_card" or not job["cycle_id"].endswith(":2") or not parents:
            return cast(
                CliInvocationResult, original(self, provider, model_name, prompt_text, **kwargs)
            )
        sample = re.search(r'"sample"\s*:\s*(\d+)', prompt_text)
        assert sample is not None
        # An R06 refinement of the frozen-pending parent that is never executed (unlisted).
        card = e2e._card(int(sample[1]), 2)
        card["parents"] = [parents[0]]
        output = json.dumps({"status": "OK", "artifact": card})
        return CliInvocationResult(
            provider,
            "fixture/r06",
            output,
            "",
            0,
            0.0,
            sha256_hex(prompt_text),
            sha256_hex(output),
            False,
        )

    monkeypatch.setattr(e2e._CandidateRunner, "invoke", invoke)
    controller = e2e.build_hourly_controller(case.zones[ZoneId.ZONE_A].ledger_db)
    generated: list[HypothesisCard] = []
    generate = controller._generate

    def capture(*args: Any, **kwargs: Any) -> tuple[list[HypothesisCard], list[dict[str, Any]]]:
        cards, rejected = generate(*args, **kwargs)
        generated.extend(cards)
        return cards, rejected

    monkeypatch.setattr(controller, "_generate", capture)
    first, second = controller.run_campaign(2, seed=e2e.SEED, use_sandbox=True)
    [parent_id] = first["freeze_pending"]
    ledger = controller.ledger
    [parent_row] = ledger.query_events(table="cards", filters={"card_id": parent_id})
    children = [
        card
        for card in generated
        if card.root_id == parent_row["root_id"] and card.card_id != parent_id
    ]
    assert children, "cycle 2 must generate an R06 child in the parent's root family"
    assert all(card.slot == "R06" and card.parents == [f"{parent_id}:v1"] for card in children)
    executed = {row["card_id"] for row in ledger.query_events(table="runs", limit=10_000)}
    assert all(card.card_id not in executed for card in children)
    family = ledger.query_events(table="trials", filters={"root_id": parent_row["root_id"]})
    assert [row["card_id"] for row in family] == [parent_id]
    assert all(
        row["run_id"] is not None
        for row in ledger.query_events(table="trials", limit=10_000)
        if row["card_id"] is not None
    )

    parent = HypothesisCard.model_validate(json.loads(parent_row["payload_json"])["card"])
    run = ledger.query_events(table="runs", filters={"run_id": f"run_{parent_id}_3"})[0]
    strategy = case.zones[ZoneId.ZONE_A].root / "strategy.py"
    strategy.write_bytes(json.loads(run["payload_json"])["strategy_source"].encode("utf-8"))
    cohort = e2e.oos_cohort(parent, "cohort-r06")
    budget = BudgetManager(
        case.zones[ZoneId.ZONE_A].root / "r06-budget.sqlite",
        ROOT / "policies" / "budget_defaults.yaml",
        ledger,
    )
    LocalCohortManager(ledger, budget).preregister_cohort(cohort)
    request = build_freeze_authorization_request(
        zone_a_ledger=ledger,
        card=parent,
        strategy_file=strategy,
        cohort_contract=cohort,
        release_policy_path=ROOT / "policies" / "release_policy.yaml",
        approver_id=e2e.APPROVER,
        signed_at_utc=e2e.SIGNED,
    )
    assert request
    assert second["status"] == "COMPLETED"


# --------------------------------------------------------------------------------------
# explicit error exits
# --------------------------------------------------------------------------------------


def test_subcommands_fail_explicitly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "absent.sqlite"
    code, _, err = _run_cli(capsys, "reopen-audit", "--ledger-path", str(missing))
    assert code == 2 and "ledger not found" in err
    code, _, err = _run_cli(
        capsys, "retrospective", "--offline-fixture", "--ledger-path", str(missing)
    )
    assert code == 2 and "ledger not found" in err
    assert not missing.exists()  # never auto-created

    ledger_path = tmp_path / "zone_a.sqlite"
    AppendOnlyLedger(ledger_path, ZoneId.ZONE_A).initialize()
    cohort = tmp_path / "cohort.json"
    cohort.write_text(json.dumps({"cohort_id": "c"}), encoding="utf-8")
    code, _, err = _run_cli(
        capsys,
        "freeze-request",
        "--ledger-path",
        str(ledger_path),
        "--card-id",
        "card-absent",
        "--cohort-json",
        str(cohort),
        "--strategy-out",
        str(tmp_path / "s.py"),
        "--request-out",
        str(tmp_path / "r.json"),
        "--approver-id",
        "human:researcher",
        "--signed-at",
        "2035-01-01T00:00:00Z",
    )
    assert code == 2 and "not registered" in err
    assert not (tmp_path / "s.py").exists()

    bundle = tmp_path / "bundle.json"
    bundle.write_text(json.dumps({"spec_hash": "x"}), encoding="utf-8")
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps({}), encoding="utf-8")
    code, _, err = _run_cli(
        capsys,
        "finalize-report",
        "--ledger-path",
        str(ledger_path),
        "--bundle-json",
        str(bundle),
        "--handoff-json",
        str(handoff),
        "--report-out",
        str(tmp_path / "report.md"),
    )
    assert code == 2 and "frozen bundle" in err
    assert not (tmp_path / "report.md").exists()

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["run", "--mode", "medium", "--offline-fixture"])
    assert exit_info.value.code == 2


def test_run_uses_the_chosen_routing_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    used: list[CliProvider] = []
    invoke = cli._FixtureRunner.invoke

    def spy(self: Any, provider: CliProvider, *args: Any, **kwargs: Any) -> CliInvocationResult:
        used.append(provider)
        return invoke(self, provider, *args, **kwargs)

    monkeypatch.setattr(cli._FixtureRunner, "invoke", spy)
    routing = ROOT / "policies" / "model_routing_gpt_claude.yaml"
    run = ["run", "--offline-fixture", "--memory-mode", "parallel", "--cycles", "1", "--json"]
    run += ["--ledger-path", str(tmp_path / "zone_a.sqlite"), "--routing-config"]
    code, [result], err = _run_cli(capsys, *run, str(routing))
    assert code == 0, err
    assert result["status"] == "COMPLETED"
    assert set(used) == {CliProvider.CLAUDE, CliProvider.CODEX}
    with pytest.raises(SystemExit):
        cli.main([*run, str(tmp_path / "absent.yaml")])
    assert "routing config not found" in capsys.readouterr().err


def test_the_gpt_claude_routing_differs_from_the_default_only_in_its_routes() -> None:
    default, chosen = (
        yaml.safe_load((ROOT / "policies" / name).read_text(encoding="utf-8"))
        for name in ("model_routing.yaml", "model_routing_gpt_claude.yaml")
    )
    assert chosen["allowed_clis"] == ["claude", "codex"]
    assert chosen["static_routing"].keys() == default["static_routing"].keys()
    for key in default.keys() - {"allowed_clis", "static_routing"}:
        assert chosen[key] == default[key], key
