"""O2 acceptance through freeze, Zone B evaluation, signed release and report."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from core.cli_adapters import SubprocessCliRunner
from core.contracts import EvidenceClass, OwnLifecycleState
from core.model_gateway import ModelGateway
from core.schemas import LedgerEvent
from evaluation.candidate_report import CandidateReportInputs, build_candidate_report
from evaluation.exposure import ExposureGraph
from evaluation.freeze import FreezeWorkflow
from evaluation.freeze_trust import utc_time
from tests.security.test_canary_leakage import (
    CANARY_TOKEN,
    EVALUATED,
    FINALIZED,
    REPORTED,
    approve_case,
    make_case,
    run_zone_b_release,
)


@pytest.mark.docker
def test_o2_end_to_end_freeze_zone_b_eval_release_and_candidate_report(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = make_case(tmp_path_factory.mktemp("o2case"), exposed=False)
    case.b.append_event(
        LedgerEvent(
            event_id="zone-b-routing-change-canary",
            event_type="ZONE_B_ROUTING_CHANGE_CANARY",
            actor="zone_b.test",
            timestamp=EVALUATED,
            node_id="card-canary",
            campaign_id="crypto_c1",
            silo=case.card.silo,
            spec_hash="routing-change-canary",
            visibility="LOCAL",
            policy_version="test/1",
            idempotency_key="zone-b-routing-change-canary",
            payload={"routing_change": CANARY_TOKEN},
        )
    )
    routing_path = Path(__file__).resolve().parents[2] / "policies" / "model_routing.yaml"
    routing_bytes_before = routing_path.read_bytes()
    routing_config: Any = yaml.safe_load(routing_bytes_before.decode("utf-8"))
    roles = tuple(routing_config["static_routing"])
    gateway = ModelGateway(
        routing_path,
        SubprocessCliRunner(),
        case.budget,
        transcript_dir=case.root / "unused-routing-transcripts",
    )
    routes_before = {role: gateway.select_route(role) for role in roles}
    assert CANARY_TOKEN in json.dumps(
        case.b.query_events(filters={"event_type": "ZONE_B_ROUTING_CHANGE_CANARY"})
    )
    bundle = approve_case(case)
    classification = case.cohort_manager.classify_evidence_class(
        cohort=case.cohort,
        exposure_graph=ExposureGraph(case.a),
        frozen_at_utc=case.cohort.frozen_at,
        data_min_event_utc="2035-01-01T00:00:00Z",
        prospective_captured_utc=EVALUATED,
    )
    assert classification is EvidenceClass.INDEPENDENT_OOS
    result, release, handoff = run_zone_b_release(case)
    assert result["execution_status"] == "VALID"
    assert result["isolation"] == "DOCKER_TIER_A"
    assert handoff["payload"]["evidence_class"] == "INDEPENDENT_OOS"
    lifecycle = FreezeWorkflow(
        case.a,
        case.cohort_manager,
        trust_anchors_path=case.anchors,
        clock=lambda: utc_time(FINALIZED),
    ).finalize_oos_and_mark_ready(frozen_bundle=bundle, handoff=handoff)
    assert lifecycle is OwnLifecycleState.LIVE_PILOT_READY
    output = case.root / "candidate-report.md"
    report = build_candidate_report(
        zone_a_ledger=case.a,
        card=case.card,
        frozen_bundle=bundle,
        report_inputs=CandidateReportInputs(
            hedge_leg_margin_constraints=[],
            known_limitations=["Synthetic acceptance data."],
            exposure_notes="UNKNOWN",
            factor_betas="UNKNOWN",
        ),
        parity_report=None,
        trust_anchors_path=case.anchors,
        out_md_path=output,
        clock=lambda: utc_time(REPORTED),
    )
    assert report == output
    report_text = output.read_text(encoding="utf-8")
    assert report_text.startswith("# Candidate Report\nEvidence class: INDEPENDENT_OOS\n")
    assert CANARY_TOKEN not in report_text
    assert release["decision"] == "ADVANCE"
    assert routing_path.read_bytes() == routing_bytes_before
    routes_after = {role: gateway.select_route(role) for role in roles}
    assert routes_after == routes_before
    assert CANARY_TOKEN not in routing_bytes_before.decode("utf-8")
    assert CANARY_TOKEN not in repr(routes_after)
    assert [row["event_type"] for row in case.a.query_events()][-2:] == [
        "REPORTED",
        "NEXT_RESEARCH",
    ]
    containers = subprocess.run(
        ["docker", "ps", "-a", "--filter", "name=quant-os", "-q"],
        capture_output=True,
        check=True,
        text=True,
    )
    assert not containers.stdout.strip()


@pytest.mark.docker
def test_o2_exposed_reassessment_is_historical_pass(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = make_case(tmp_path_factory.mktemp("o2case"), exposed=True)
    classification = case.cohort_manager.classify_evidence_class(
        cohort=case.cohort,
        exposure_graph=ExposureGraph(case.a),
        frozen_at_utc=case.cohort.frozen_at,
        data_min_event_utc="2035-01-01T00:00:00Z",
        prospective_captured_utc=EVALUATED,
    )
    assert classification is EvidenceClass.HISTORICAL_PASS
    bundle = approve_case(case)
    result, release, handoff = run_zone_b_release(case)
    assert result["execution_status"] == "VALID"
    assert result["isolation"] == "DOCKER_TIER_A"
    assert release["evidence_class"] == "HISTORICAL_PASS"
    assert handoff["payload"]["evidence_class"] == "HISTORICAL_PASS"
    lifecycle = FreezeWorkflow(
        case.a,
        case.cohort_manager,
        trust_anchors_path=case.anchors,
        clock=lambda: utc_time(FINALIZED),
    ).finalize_oos_and_mark_ready(frozen_bundle=bundle, handoff=handoff)
    assert lifecycle is OwnLifecycleState.LIVE_PILOT_READY
    output = case.root / "candidate-report.md"
    build_candidate_report(
        zone_a_ledger=case.a,
        card=case.card,
        frozen_bundle=bundle,
        report_inputs=CandidateReportInputs(
            hedge_leg_margin_constraints=[],
            known_limitations=["Synthetic acceptance data."],
            exposure_notes="UNKNOWN",
            factor_betas="UNKNOWN",
        ),
        parity_report=None,
        trust_anchors_path=case.anchors,
        out_md_path=output,
        clock=lambda: utc_time(REPORTED),
    )
    assert "HISTORICAL_PASS" in output.read_text(encoding="utf-8")
