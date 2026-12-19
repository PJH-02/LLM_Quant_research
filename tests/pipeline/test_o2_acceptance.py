"""O2 acceptance through freeze, Zone B evaluation, signed release and report."""

from __future__ import annotations

import subprocess

import pytest

from core.contracts import EvidenceClass, OwnLifecycleState
from evaluation.candidate_report import CandidateReportInputs, build_candidate_report
from evaluation.exposure import ExposureGraph
from evaluation.freeze import FreezeWorkflow
from evaluation.freeze_trust import utc_time
from tests.security.test_canary_leakage import (
    CANARY_TOKEN,
    EVALUATED,
    FINALIZED,
    REPORTED,
    _approve,
    _case,
    _run_release,
)


@pytest.mark.docker
def test_o2_end_to_end_freeze_zone_b_eval_release_and_candidate_report(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    case = _case(tmp_path_factory.mktemp("o2case"), exposed=False)
    bundle = _approve(case)
    classification = case.cohort_manager.classify_evidence_class(
        cohort=case.cohort,
        exposure_graph=ExposureGraph(case.a),
        frozen_at_utc=case.cohort.frozen_at,
        data_min_event_utc="2035-01-01T00:00:00Z",
        prospective_captured_utc=EVALUATED,
    )
    assert classification is EvidenceClass.INDEPENDENT_OOS
    result, release, handoff = _run_release(case)
    assert result["execution_status"] == "VALID"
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
    case = _case(tmp_path_factory.mktemp("o2case"), exposed=True)
    classification = case.cohort_manager.classify_evidence_class(
        cohort=case.cohort,
        exposure_graph=ExposureGraph(case.a),
        frozen_at_utc=case.cohort.frozen_at,
        data_min_event_utc="2035-01-01T00:00:00Z",
        prospective_captured_utc=EVALUATED,
    )
    assert classification is EvidenceClass.HISTORICAL_PASS
    bundle = _approve(case)
    result, release, handoff = _run_release(case)
    assert result["execution_status"] == "VALID"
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
