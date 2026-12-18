from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from core.budget import BudgetManager
from core.contracts import EvidenceClass, OwnLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import AppendOnlyViolationError, PolicyViolationError, SchemaValidationError
from core.schemas import CohortContract, HypothesisCard, LedgerEvent
from evaluation.candidate_report import REQUIRED_REPORT_FIELDS, build_candidate_report
from evaluation.cohort import LocalCohortManager
from evaluation.freeze import FreezeApprovalError, FreezeWorkflow, FrozenBundle13
from registry.ledger import AppendOnlyLedger

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "evaluation" / "templates" / "candidate_report.md.j2"
DEFAULTS_PATH = ROOT / "policies" / "budget_defaults.yaml"
CAMPAIGN = "campaign-own"
FROZEN_TS = "2025-05-31T12:00:00Z"
FORBIDDEN_STATES = {"SHADOW_ONLY", "LIVE_PILOT", "LIVE_CANDIDATE", "EXPORT_PENDING"}


def _card(card_id: str = "card-a") -> HypothesisCard:
    return HypothesisCard.model_validate(
        {
            "card_id": card_id,
            "version": 1,
            "root_id": f"root_{card_id}",
            "campaign_id": CAMPAIGN,
            "silo": "CR",
            "entry_mode": "DATA_DRIVEN",
            "lane": "L1",
            "representation": "TargetPositionPolicy",
            "mechanism_claim": "UNRESOLVED",
            "primary_estimand": {"target": "next 4h return", "metric": "net_sharpe_annualized"},
            "minimal_trade_representation": "long BTCUSDT perp for 4h",
            "auxiliary_predictions": [],
            "competing_explanations": [{"id": "CE1", "text": "snooping", "kind": "NON_MECHANISM"}],
            "falsification": "net Sharpe CI upper bound below 1.0",
            "cost_feasibility": {"method": "UNCONDITIONAL", "provenance": "ASSUMPTION"},
            "data_requirements": [{"dataset": "binance_perp_1h", "fields": ["close"]}],
            "activation_regime": "ALWAYS_ON",
            "complexity": "C0",
        }
    )


def _cohort(card_id: str = "card-a") -> CohortContract:
    return CohortContract(
        cohort_id="cohort-v1",
        evidence_scope={
            "campaign_id": CAMPAIGN,
            "markets": ["binance-perp"],
            "instruments": ["BTCUSDT"],
            "start_utc": "2025-06-01T00:00:00Z",
            "end_utc": "2025-06-30T23:59:59Z",
            "window_exposed_before_evaluation": False,
            "mechanism_family": "trend",
        },
        candidate_ids=[card_id],
        selection_rule="Evaluate the frozen candidate.",
        evaluation_at="2025-07-01T12:00:00Z",
        evaluation_window={"start_utc": "2025-06-01T00:00:00Z", "end_utc": "2025-06-30T23:59:59Z"},
        purpose="Test the fixed trend signal.",
        cost_basis={"policy": "perp:stress/robust_1"},
        statistics=["net_calmar"],
        criteria={"net_calmar_min": 0.5},
        primary_endpoint="net_calmar",
        test_count=1,
        adjustment="Holm",
        release_fields=["decision", "evidence_class"],
        reporting_rule="Report the primary decision.",
        frozen_at=FROZEN_TS,
    )


@pytest.fixture
def ledger(tmp_path: Path) -> AppendOnlyLedger:
    local = AppendOnlyLedger(tmp_path / "research.sqlite", ZoneId.ZONE_A)
    local.initialize()
    return local


@pytest.fixture
def workflow(tmp_path: Path, ledger: AppendOnlyLedger) -> FreezeWorkflow:
    budget = BudgetManager(tmp_path / "budgets.sqlite", DEFAULTS_PATH, ledger)
    manager = LocalCohortManager(ledger, budget)
    manager.preregister_cohort(_cohort())
    return FreezeWorkflow(ledger, manager)


@pytest.fixture
def strategy(tmp_path: Path) -> Path:
    path = tmp_path / "strategy.py"
    path.write_text("def signal(bars):\n    return 1\n", encoding="utf-8")
    return path


def _mark_freeze_pending(ledger: AppendOnlyLedger, card: HypothesisCard) -> None:
    payload: dict[str, Any] = {"card_id": card.card_id}
    ledger.append_event(
        LedgerEvent(
            event_id=f"evrl:{CAMPAIGN}:FREEZE_PENDING:{card.card_id}",
            event_type="FREEZE_PENDING",
            timestamp="2025-05-30T00:00:00Z",
            actor="cycle_controller",
            node_id="local",
            campaign_id=CAMPAIGN,
            silo=card.silo,
            spec_hash=canonical_json_hash(payload),
            policy_version="test",
            visibility="LOCAL",
            idempotency_key=f"evrl:{CAMPAIGN}:FREEZE_PENDING:{card.card_id}",
            payload=payload,
        )
    )


def _freeze(
    ledger: AppendOnlyLedger, workflow: FreezeWorkflow, strategy: Path
) -> tuple[HypothesisCard, FrozenBundle13]:
    card = _card()
    _mark_freeze_pending(ledger, card)
    bundle = workflow.approve_freeze(
        card=card, strategy_file=strategy, cohort_contract=_cohort(), human_approver="alice"
    )
    return card, bundle


def _release(evidence: EvidenceClass, decision: str = "ADVANCE") -> dict[str, Any]:
    return {
        "cohort_id": "cohort-v1",
        "candidate_id": "card-a",
        "decision": decision,
        "evidence_class": evidence.value,
    }


def _risk_items() -> dict[str, Any]:
    return {
        "performance_index_metrics": {
            "max_drawdown": -0.12,
            "calmar": 1.4,
            "sharpe": 1.1,
            "es": "UNKNOWN",
            "recovery_period": "UNKNOWN",
        },
        "yearly_and_stress_episode_table": {"2022": 0.1, "stress": "NONE"},
        "exposures_and_factor_betas": {"gross": 1.0, "net": 1.0, "factor_beta": "UNKNOWN"},
        "hedge_leg_margin_constraints": "NONE",
        "sizing_overlay": "NONE",
        "known_limitations": ["single instrument"],
    }


def _report(
    ledger: AppendOnlyLedger,
    card: HypothesisCard,
    bundle: FrozenBundle13,
    out: Path,
    *,
    evidence: EvidenceClass,
    risk_items: dict[str, Any] | None = None,
    parity: dict[str, Any] | None = None,
) -> Path:
    return build_candidate_report(
        card=card,
        frozen_bundle=bundle,
        is_summary={"net_sharpe": 1.3},
        oos_release=_release(evidence),
        evidence_class=evidence,
        risk_items=_risk_items() if risk_items is None else risk_items,
        parity_report=parity,
        template_path=TEMPLATE,
        out_md_path=out,
        ledger=ledger,
    )


def _events(ledger: AppendOnlyLedger, event_type: str) -> list[dict[str, Any]]:
    return ledger.query_events(filters={"event_type": event_type})


def test_freeze_requires_human_approver_and_locks_13_items(
    ledger: AppendOnlyLedger, workflow: FreezeWorkflow, strategy: Path
) -> None:
    card = _card()
    _mark_freeze_pending(ledger, card)
    for approver in ("", "  ", "LLM", "ai", "Claude"):
        with pytest.raises(FreezeApprovalError):
            workflow.approve_freeze(
                card=card,
                strategy_file=strategy,
                cohort_contract=_cohort(),
                human_approver=approver,
            )
    assert _events(ledger, "FROZEN") == []

    bundle = workflow.approve_freeze(
        card=card, strategy_file=strategy, cohort_contract=_cohort(), human_approver="alice"
    )
    assert isinstance(bundle, FrozenBundle13)
    assert bundle.approved_by_human == "alice"
    assert bundle.spec_hash == canonical_json_hash(card)
    assert len(bundle.code_hash) == 64
    assert bundle.universe == ["BTCUSDT"]
    assert bundle.costs_and_fill_policy == {"policy": "perp:stress/robust_1"}
    assert "cohort-v1" in bundle.owner_and_cohort_id
    rows = _events(ledger, "FROZEN")
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload_json"])
    assert payload["card_id"] == "card-a"
    assert payload["bundle"]["code_hash"] == bundle.code_hash
    with pytest.raises(FreezeApprovalError):  # a candidate freezes once
        workflow.approve_freeze(
            card=card, strategy_file=strategy, cohort_contract=_cohort(), human_approver="alice"
        )


def test_freeze_rejects_unready_or_foreign_inputs(
    ledger: AppendOnlyLedger, workflow: FreezeWorkflow, strategy: Path, tmp_path: Path
) -> None:
    card = _card()
    with pytest.raises(FreezeApprovalError):  # no FREEZE_PENDING record
        workflow.approve_freeze(
            card=card, strategy_file=strategy, cohort_contract=_cohort(), human_approver="alice"
        )
    _mark_freeze_pending(ledger, card)
    with pytest.raises(FreezeApprovalError):  # missing strategy file
        workflow.approve_freeze(
            card=card,
            strategy_file=tmp_path / "nope.py",
            cohort_contract=_cohort(),
            human_approver="alice",
        )
    changed = _cohort().model_copy(update={"criteria": {"net_calmar_min": 0.0}})
    with pytest.raises(FreezeApprovalError):  # contract differs from the locked cohort
        workflow.approve_freeze(
            card=card, strategy_file=strategy, cohort_contract=changed, human_approver="alice"
        )
    other = _card("card-z")
    _mark_freeze_pending(ledger, other)
    with pytest.raises(FreezeApprovalError):  # not a locked candidate
        workflow.approve_freeze(
            card=other, strategy_file=strategy, cohort_contract=_cohort(), human_approver="alice"
        )
    assert _events(ledger, "FROZEN") == []


def test_lifecycle_terminates_at_reported_next_research_without_shadow_or_export(
    ledger: AppendOnlyLedger,
    workflow: FreezeWorkflow,
    strategy: Path,
    tmp_path: Path,
) -> None:
    card, bundle = _freeze(ledger, workflow, strategy)
    state = workflow.finalize_oos_and_mark_ready(
        frozen_bundle=bundle,
        filtered_release=_release(EvidenceClass.INDEPENDENT_OOS),
        evidence_class=EvidenceClass.INDEPENDENT_OOS,
    )
    assert state is OwnLifecycleState.LIVE_PILOT_READY
    out = _report(ledger, card, bundle, tmp_path / "r.md", evidence=EvidenceClass.INDEPENDENT_OOS)
    assert out.exists()

    sequence = [
        row["event_type"]
        for row in ledger.query_events(limit=1000)
        if row["event_type"] in {s.value for s in OwnLifecycleState}
    ]
    assert sequence == [
        "FREEZE_PENDING",
        "FROZEN",
        "LIVE_PILOT_READY",
        "REPORTED",
        "NEXT_RESEARCH",
    ]
    assert not {row["event_type"] for row in ledger.query_events(limit=1000)} & FORBIDDEN_STATES


@pytest.mark.parametrize(
    ("release", "evidence"),
    [
        (_release(EvidenceClass.INDEPENDENT_OOS, "REJECT"), EvidenceClass.INDEPENDENT_OOS),
        (_release(EvidenceClass.NOT_EVALUATED), EvidenceClass.NOT_EVALUATED),
        ({"cohort_id": "cohort-v1", "candidate_id": "card-a"}, EvidenceClass.INDEPENDENT_OOS),
    ],
)
def test_oos_failure_or_unusable_evidence_rejects_without_queue(
    ledger: AppendOnlyLedger,
    workflow: FreezeWorkflow,
    strategy: Path,
    release: dict[str, Any],
    evidence: EvidenceClass,
) -> None:
    _, bundle = _freeze(ledger, workflow, strategy)
    state = workflow.finalize_oos_and_mark_ready(
        frozen_bundle=bundle, filtered_release=release, evidence_class=evidence
    )
    assert state is OwnLifecycleState.REJECTED
    assert _events(ledger, "LIVE_PILOT_READY") == []
    assert len(_events(ledger, "REJECTED")) == 1
    with pytest.raises(FreezeApprovalError):  # the OOS verdict is single-use per frozen bundle
        workflow.finalize_oos_and_mark_ready(
            frozen_bundle=bundle,
            filtered_release=_release(EvidenceClass.INDEPENDENT_OOS),
            evidence_class=EvidenceClass.INDEPENDENT_OOS,
        )


def test_finalize_requires_a_recorded_freeze_and_consistent_release(
    ledger: AppendOnlyLedger, workflow: FreezeWorkflow, strategy: Path
) -> None:
    _, bundle = _freeze(ledger, workflow, strategy)
    forged = FrozenBundle13(**{**bundle.__dict__, "code_hash": "0" * 64})
    with pytest.raises(FreezeApprovalError):
        workflow.finalize_oos_and_mark_ready(
            frozen_bundle=forged,
            filtered_release=_release(EvidenceClass.INDEPENDENT_OOS),
            evidence_class=EvidenceClass.INDEPENDENT_OOS,
        )
    with pytest.raises(FreezeApprovalError):  # class disagrees with the released class
        workflow.finalize_oos_and_mark_ready(
            frozen_bundle=bundle,
            filtered_release=_release(EvidenceClass.HISTORICAL_PASS),
            evidence_class=EvidenceClass.INDEPENDENT_OOS,
        )
    wrong = {**_release(EvidenceClass.INDEPENDENT_OOS), "candidate_id": "card-z"}
    with pytest.raises(FreezeApprovalError):
        workflow.finalize_oos_and_mark_ready(
            frozen_bundle=bundle,
            filtered_release=wrong,
            evidence_class=EvidenceClass.INDEPENDENT_OOS,
        )
    assert _events(ledger, "LIVE_PILOT_READY") == []


def test_candidate_report_contains_all_required_sections_and_historical_pass_banner(
    ledger: AppendOnlyLedger,
    workflow: FreezeWorkflow,
    strategy: Path,
    tmp_path: Path,
) -> None:
    card, bundle = _freeze(ledger, workflow, strategy)
    workflow.finalize_oos_and_mark_ready(
        frozen_bundle=bundle,
        filtered_release=_release(EvidenceClass.HISTORICAL_PASS),
        evidence_class=EvidenceClass.HISTORICAL_PASS,
    )
    out = _report(
        ledger, card, bundle, tmp_path / "hist.md", evidence=EvidenceClass.HISTORICAL_PASS
    )
    text = out.read_text(encoding="utf-8")
    assert "HISTORICAL_PASS (NOT INDEPENDENT_OOS)" in text
    assert text.index("HISTORICAL_PASS (NOT INDEPENDENT_OOS)") < text.index(
        REQUIRED_REPORT_FIELDS[0]
    )
    for field in REQUIRED_REPORT_FIELDS:
        assert f"## {field}" in text
    assert "reproduction_and_parity" in text and "UNKNOWN" in text  # no parity report given
    sidecar = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert set(REQUIRED_REPORT_FIELDS) <= set(sidecar["sections"])
    assert sidecar["evidence_class"] == "HISTORICAL_PASS"
    assert "LIVE_PILOT" not in text.replace("LIVE_PILOT_READY", "")


def test_independent_oos_report_has_no_historical_banner(
    ledger: AppendOnlyLedger,
    workflow: FreezeWorkflow,
    strategy: Path,
    tmp_path: Path,
) -> None:
    card, bundle = _freeze(ledger, workflow, strategy)
    workflow.finalize_oos_and_mark_ready(
        frozen_bundle=bundle,
        filtered_release=_release(EvidenceClass.INDEPENDENT_OOS),
        evidence_class=EvidenceClass.INDEPENDENT_OOS,
    )
    out = _report(ledger, card, bundle, tmp_path / "ind.md", evidence=EvidenceClass.INDEPENDENT_OOS)
    text = out.read_text(encoding="utf-8")
    assert "NOT INDEPENDENT_OOS" not in text
    assert "INDEPENDENT_OOS" in text


def test_missing_required_report_field_raises_schema_error(
    ledger: AppendOnlyLedger,
    workflow: FreezeWorkflow,
    strategy: Path,
    tmp_path: Path,
) -> None:
    card, bundle = _freeze(ledger, workflow, strategy)
    workflow.finalize_oos_and_mark_ready(
        frozen_bundle=bundle,
        filtered_release=_release(EvidenceClass.INDEPENDENT_OOS),
        evidence_class=EvidenceClass.INDEPENDENT_OOS,
    )
    for missing in (
        "performance_index_metrics",
        "hedge_leg_margin_constraints",
        "exposures_and_factor_betas",
        "known_limitations",
    ):
        items = {k: v for k, v in _risk_items().items() if k != missing}
        out = tmp_path / f"{missing}.md"
        with pytest.raises(SchemaValidationError, match=missing):
            _report(
                ledger, card, bundle, out, evidence=EvidenceClass.INDEPENDENT_OOS, risk_items=items
            )
        assert not out.exists()
    blank = {**_risk_items(), "sizing_overlay": ""}
    with pytest.raises(SchemaValidationError, match="sizing_overlay"):
        _report(
            ledger,
            card,
            bundle,
            tmp_path / "blank.md",
            evidence=EvidenceClass.INDEPENDENT_OOS,
            risk_items=blank,
        )
    assert _events(ledger, "REPORTED") == []


def test_report_requires_live_pilot_ready_record(
    ledger: AppendOnlyLedger,
    workflow: FreezeWorkflow,
    strategy: Path,
    tmp_path: Path,
) -> None:
    card, bundle = _freeze(ledger, workflow, strategy)  # frozen, but OOS not finalized
    with pytest.raises(PolicyViolationError):
        _report(ledger, card, bundle, tmp_path / "x.md", evidence=EvidenceClass.INDEPENDENT_OOS)
    assert _events(ledger, "REPORTED") == []
    workflow.finalize_oos_and_mark_ready(
        frozen_bundle=bundle,
        filtered_release=_release(EvidenceClass.INDEPENDENT_OOS),
        evidence_class=EvidenceClass.INDEPENDENT_OOS,
    )
    with pytest.raises(PolicyViolationError):  # class must match the OOS record
        _report(ledger, card, bundle, tmp_path / "y.md", evidence=EvidenceClass.HISTORICAL_PASS)
    _report(ledger, card, bundle, tmp_path / "z.md", evidence=EvidenceClass.INDEPENDENT_OOS)
    with pytest.raises((AppendOnlyViolationError, PolicyViolationError)):  # reported once
        _report(ledger, card, bundle, tmp_path / "again.md", evidence=EvidenceClass.INDEPENDENT_OOS)
