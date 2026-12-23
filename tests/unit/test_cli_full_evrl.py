"""W2-CONTROLLER-CLI-E2E: the Full EVRL controller options and the integrated cycle CLI.

Covers knowledge seeding (default on outside the synthetic fixture, idempotent), dynamic
knowledge queries, the ``run --mode full`` path, procedural lesson sync, and every new
subcommand (``retrospective``, ``reopen-audit``, ``freeze-request``, ``freeze-approve``,
``zone-b-eval``, ``finalize-report``) including their explicit error exits. The real-clock
freeze chain reuses the synthetic hourly controller of
``tests/pipeline/test_controller_to_zone_b_e2e.py`` (loaded by path: ``tests/pipeline`` is
not a package).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from core.contracts import ZoneId
from core.schemas import HypothesisCard
from evaluation.freeze_trust import (
    HumanFreezeAuthorization,
    sign_freeze_authorization,
)
from registry.ledger import AppendOnlyLedger
from research.cycle import cli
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

    unseeded = cli.build_controller(MANDATE, ledger_path, offline_fixture=True)
    assert unseeded._knowledge.search("funding", limit=12) == []

    seeded = cli.build_controller(MANDATE, ledger_path, offline_fixture=True, seed_knowledge=True)
    atoms = seeded._knowledge.search("funding", limit=50)
    assert atoms, "seed_knowledge=True must index knowledge/atoms"
    assert FTSKnowledgeStore(knowledge, manifest).seed_default_atoms() == 0

    again = cli.build_controller(MANDATE, ledger_path, offline_fixture=True, seed_knowledge=True)
    assert again._knowledge.search("funding", limit=50) == atoms
    assert again.evrl_mode == "LITE"


def test_build_controller_rejects_unknown_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown EVRL mode"):
        cli.build_controller(
            MANDATE,
            tmp_path / "zone_a.sqlite",
            offline_fixture=True,
            evrl_mode="MEDIUM",  # type: ignore[arg-type]
        )


def test_knowledge_queries_follow_cycle_state_before_defaults(tmp_path: Path) -> None:
    controller = cli.build_controller(MANDATE, tmp_path / "zone_a.sqlite", offline_fixture=True)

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
    campaign = "crypto_evrl_lite_c1"
    # Full mode left nothing to backfill.
    assert derive_impl_defect_lessons(ledger, campaign) == ()

    code, audit, err = _run_cli(
        capsys, "reopen-audit", "--ledger-path", str(ledger_path), "--seed", "5", "--json"
    )
    assert code == 0, err
    assert audit["command"] == "reopen-audit"
    assert audit["target"] is None or audit["target"]["evidence_status"] == "REFUTED_IN_SCOPE"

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
# freeze-request -> freeze-approve -> zone-b-eval --register-only (real clock)
# --------------------------------------------------------------------------------------


def test_cli_freeze_chain_and_zone_b_registration(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    e2e = _e2e()
    e2e.emulate_docker(monkeypatch)
    case = e2e.make_zones(tmp_path_factory.mktemp("cliw2"))
    zone_a = case.zones[ZoneId.ZONE_A]
    controller = e2e.build_hourly_controller(zone_a.ledger_db)
    [result] = controller.run_campaign(1, seed=e2e.SEED, use_sandbox=True)
    [card_id] = result["freeze_pending"]
    rows = controller.ledger.query_events(table="cards", filters={"card_id": card_id})
    card = HypothesisCard.model_validate(json.loads(rows[0]["payload_json"])["card"])

    # Real-clock chronology: cohort lock (now) <= signed_at <= frozen_at <= approval (now).
    signed = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=2)
    frozen_at = signed + timedelta(seconds=1)
    cohort = e2e.oos_cohort(card, "cohort-cli-w2").model_copy(update={"frozen_at": _iso(frozen_at)})
    cohort_json = zone_a.root / "cohort.json"
    cohort_json.write_text(json.dumps(cohort.model_dump(mode="json")), encoding="utf-8")
    strategy = zone_a.root / "export" / "strategy.py"
    request_json = zone_a.root / "export" / "request.json"
    ledger = str(zone_a.ledger_db)
    common = ["--ledger-path", ledger, "--card-id", card_id, "--cohort-json", str(cohort_json)]

    code, request_out, err = _run_cli(
        capsys,
        "freeze-request",
        *common,
        "--strategy-out",
        str(strategy),
        "--request-out",
        str(request_json),
        "--approver-id",
        e2e.APPROVER,
        "--signed-at",
        _iso(signed),
        "--json",
    )
    assert code == 0, err
    assert request_out["cohort_lock"] == "LOCKED"
    assert strategy.read_bytes() == e2e.A1_STRATEGY.encode("utf-8")
    assert request_out["code_hash"] == e2e.hashlib.sha256(strategy.read_bytes()).hexdigest()

    # Re-running refuses to overwrite the exported files.
    code, _, err = _run_cli(
        capsys,
        "freeze-request",
        *common,
        "--strategy-out",
        str(strategy),
        "--request-out",
        str(request_json),
        "--approver-id",
        e2e.APPROVER,
        "--signed-at",
        _iso(signed),
    )
    assert code == 2 and "refusing to overwrite" in err

    request = json.loads(request_json.read_text(encoding="utf-8"))
    authorization = sign_freeze_authorization(request, case.human_key, e2e.APPROVER)
    auth_json = zone_a.root / "export" / "authorization.json"
    auth_json.write_text(json.dumps(authorization.envelope()), encoding="utf-8")
    bad_auth = zone_a.root / "export" / "bad-authorization.json"
    bad_auth.write_text(json.dumps({"payload": request}), encoding="utf-8")
    while datetime.now(UTC) <= frozen_at + timedelta(seconds=1):
        time.sleep(0.25)
    approve = [
        "freeze-approve",
        *common,
        "--strategy",
        str(strategy),
        "--trust-anchors",
        str(case.anchors),
    ]
    code, _, err = _run_cli(
        capsys,
        *approve,
        "--authorization",
        str(bad_auth),
        "--bundle-out",
        str(zone_a.root / "export" / "unused.json"),
    )
    assert code == 2 and "authorization" in err

    bundle_json = zone_a.root / "export" / "bundle.json"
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
    bundle = json.loads(bundle_json.read_text(encoding="utf-8"))
    assert bundle["code_hash"] == request_out["code_hash"]
    assert HumanFreezeAuthorization(**json.loads(auth_json.read_text(encoding="utf-8")))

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
    ]
    # A strategy file other than the frozen code is refused before anything is registered.
    other = zone_a.root / "export" / "other.py"
    other.write_bytes(b"VALUE = 2\n")
    code, _, err = _run_cli(capsys, *zone_b_args, "--strategy", str(other), "--register-only")
    assert code == 2 and "not the frozen code" in err

    code, registered, err = _run_cli(
        capsys, *zone_b_args, "--strategy", str(strategy), "--register-only", "--json"
    )
    assert code == 0, err
    assert registered["status"] == "REGISTERED"
    assert registered["exposure_ledger_pinned"] is True
    zone_b = AppendOnlyLedger(case.zones[ZoneId.ZONE_B].ledger_db, ZoneId.ZONE_B)
    zone_b.initialize()
    assert zone_b.query_events(table="events")

    # An evaluation run needs OOS bars and a handoff destination.
    with pytest.raises(SystemExit) as exit_info:
        cli.main([*zone_b_args, "--strategy", str(strategy)])
    assert exit_info.value.code == 2


# --------------------------------------------------------------------------------------
# explicit error exits
# --------------------------------------------------------------------------------------


def test_subcommands_fail_explicitly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "absent.sqlite"
    code, _, err = _run_cli(capsys, "reopen-audit", "--ledger-path", str(missing))
    assert code == 2 and "ledger not found" in err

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
