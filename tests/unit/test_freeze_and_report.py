"""T2_03: human freeze, OOS finalization and Candidate Report against the real Zone A/B chain.

Every case builds the chain the production code verifies: a locked and classified cohort
(T2_02), a Zone B registration (the human authorization), a recorded Stage 3 run, a Zone B
judge verdict and a Release Filter release. Nothing is hand-built where the boundary under
test would be bypassed.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import pickle
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from core.contracts import EvidenceClass, OwnLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, SchemaValidationError
from core.schemas import CohortContract, HypothesisCard, LedgerEvent
from core.zones import load_zone_config
from evaluation.candidate_report import (
    HISTORICAL_PASS_BANNER,
    REQUIRED_REPORT_FIELDS,
    build_candidate_report,
)
from evaluation.cohort import LocalCohortManager
from evaluation.freeze import (
    FREEZE_ACTOR,
    FreezeApprovalError,
    FreezeWorkflow,
    FrozenBundle13,
    bundle_hash,
    bundle_plain,
    validate_cost_policy,
)
from evaluation.zone_b import REDACTED_STRATEGY_ERROR
from evaluation.zone_b import trusted_runner as runner_module
from evaluation.zone_b.trusted_runner import register_frozen_cohort
from registry import ledger as ledger_module
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import compute_spec_hash
from tests.unit import test_zone_b_runner as zb

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "evaluation" / "templates" / "candidate_report.md.j2"
FREEZE_AT = "2025-01-01T00:00:00Z"
PENDING_AT = "2024-12-30T00:00:00Z"
APPROVER = "pi-approval-desk"
CARD_ID = "card-a"
CANARY = "UNRELEASED_MARKER"
FORBIDDEN_STATES = {"SHADOW_ONLY", "LIVE_PILOT", "LIVE_CANDIDATE", "EXPORT_PENDING"}
IS_METRICS: dict[str, Any] = {
    "net_sharpe": 1.3,
    "net_calmar": 1.9,
    "net_cagr": 0.2,
    "max_drawdown": -0.12,
    "total_return": 0.3,
}
IS_SEED = 473


@pytest.fixture
def env(tmp_path_factory: pytest.TempPathFactory) -> zb._Env:
    root = tmp_path_factory.mktemp("ws")
    zone_map = load_zone_config(zb._ZONES_YAML, override_root=root / "zones")
    for paths in zone_map.values():
        paths.root.mkdir(parents=True)
    zone_b = zone_map[ZoneId.ZONE_B]
    assert zone_b.sealed_vault is not None
    zone_b.sealed_vault.mkdir()
    ledger_b = AppendOnlyLedger(zone_b.ledger_db, ZoneId.ZONE_B)
    ledger_b.initialize()
    ledger_a = AppendOnlyLedger(zone_map[ZoneId.ZONE_A].ledger_db, ZoneId.ZONE_A)
    ledger_a.initialize()
    return zb._Env(root, zone_map, zone_b, zone_b.sealed_vault, ledger_b, ledger_a)


def _card(card_id: str = CARD_ID, **overrides: Any) -> HypothesisCard:
    payload: dict[str, Any] = {
        "card_id": card_id,
        "version": 1,
        "root_id": f"root_{card_id}",
        "campaign_id": "crypto_c1",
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
        "cost_feasibility": {
            "method": "UNCONDITIONAL",
            "provenance": "ASSUMPTION",
            "basis": {"order_type": "TAKER", "fill_policy": "NEXT_BAR_OPEN"},
        },
        "data_requirements": [
            {
                "dataset": "binance_perp_1h",
                "fields": ["close"],
                "availability_status": "PIT_VERIFIED",
            }
        ],
        "activation_regime": "ALWAYS_ON",
        "complexity": "C0",
    }
    payload.update(overrides)
    return HypothesisCard.model_validate(payload)


@dataclass
class Case:
    env: zb._Env
    mp: pytest.MonkeyPatch
    card: HypothesisCard
    cohort: CohortContract
    manager: LocalCohortManager
    strategy: Path
    code_hash: str
    workflow: FreezeWorkflow
    now: str = FREEZE_AT

    def freeze(self, approver: str = APPROVER) -> FrozenBundle13:
        return self.workflow.approve_freeze(
            card=self.card,
            strategy_file=self.strategy,
            cohort_contract=self.cohort,
            human_approver=approver,
        )

    def evaluate(self, *, bundle: FrozenBundle13 | None = None, **sim: Any) -> dict[str, Any]:
        """Run the Zone B judge on a recorded simulation result and return the filtered release."""
        env = self.env
        result = _sim_result(env, self.cohort, CARD_ID, self.code_hash, **sim)
        verdicts = zb._judge(env).evaluate_cohort(
            cohort=self.cohort,
            sim_results={CARD_ID: result},
            zone_b_ledger=env.ledger_b,
            exposure_ledger=env.ledger_a,
        )
        return zb._filter(env).filter_and_record_release(
            verdict_id=zb._verdict_id(verdicts[CARD_ID]), recipient="r", purpose="p"
        )

    def finalize(
        self, bundle: FrozenBundle13, release: dict[str, Any], klass: EvidenceClass
    ) -> OwnLifecycleState:
        return self.workflow.finalize_oos_and_mark_ready(
            frozen_bundle=bundle, filtered_release=release, evidence_class=klass
        )

    def events(self, event_type: str) -> list[dict[str, Any]]:
        return self.env.ledger_a.query_events(filters={"event_type": event_type})

    def report(
        self,
        bundle: FrozenBundle13,
        release: dict[str, Any],
        klass: EvidenceClass,
        out: Path,
        *,
        risk_items: dict[str, Any] | None = None,
        parity: dict[str, Any] | None = None,
        template: Path = TEMPLATE,
        card: HypothesisCard | None = None,
        is_summary: dict[str, Any] | None = None,
    ) -> Path:
        return build_candidate_report(
            card=card or self.card,
            frozen_bundle=bundle,
            is_summary=is_summary if is_summary is not None else self.is_summary(),
            oos_release=release,
            evidence_class=klass,
            risk_items=risk_items if risk_items is not None else risk_items_ok(),
            parity_report=parity,
            template_path=template,
            out_md_path=out,
            ledger=self.env.ledger_a,
            zone_b_ledger=self.env.ledger_b,
        )

    def is_summary(self) -> dict[str, Any]:
        (row,) = self.events("FROZEN")
        summary = json.loads(row["payload_json"])["is_evidence"]
        assert isinstance(summary, dict)
        return summary


def risk_items_ok() -> dict[str, Any]:
    return {
        "performance_index_metrics": {
            "max_drawdown": -0.12,
            "calmar": 1.9,
            "sharpe": 1.3,
            "es": -0.03,
            "recovery_period": 14,
        },
        "yearly_and_stress_episode_table": {
            "yearly": {"2022": 0.11, "2023": 0.07},
            "stress_episodes": [{"episode": "2022-LUNA", "return": -0.04}],
        },
        "exposures_and_factor_betas": {"gross": 1.0, "net": 0.5, "factor_beta": "UNKNOWN"},
        "hedge_leg_margin_constraints": "NONE",
        "sizing_overlay": "NONE",
        "known_limitations": ["single instrument"],
    }


def _sim_result(
    env: zb._Env, cohort: CohortContract, candidate: str, code_hash: str, **forged: Any
) -> dict[str, Any]:
    """A simulation result recorded as the trusted runner records one (cf. zb._forged_result)."""
    net_calmar = forged.pop("net_calmar", 5.0)
    net_sharpe = forged.pop("net_sharpe", 3.0)
    max_drawdown = forged.pop("max_drawdown", -0.05)
    execution_status = forged.pop("execution_status", "VALID")
    assert not forged
    valid = execution_status == "VALID"
    registration = runner_module.load_registration(env.ledger_b, cohort.cohort_id)
    assert registration is not None
    run_id = f"zbrun_{uuid.uuid4().hex}"
    runner_module._claim_attempt(env.ledger_b, registration, candidate, run_id, zb._RUN_AT)
    result: dict[str, Any] = {
        "run_id": run_id,
        "cohort_id": cohort.cohort_id,
        "candidate_id": candidate,
        "campaign_id": "crypto_c1",
        "silo": "CR",
        "cohort_contract_sha256": canonical_json_hash(cohort),
        "strategy_sha256": code_hash,
        "bars_view_sha256": "b" * 64,
        "isolation": "DOCKER_TIER_A",
        "execution_status": execution_status,
        "error": None if valid else REDACTED_STRATEGY_ERROR,
        "leakage_audit_passed": True if valid else None,
        "leakage_coverage": {"covered": True},
        "symbol": "BTCUSDT",
        "window_covered": True,
        "post_freeze": True,
        "cost_model": "perp:stress/robust_1",
        "period_start": "2025-01-01",
        "period_end": "2025-02-14",
        "metrics": (
            {
                "net_calmar": net_calmar,
                "net_sharpe": net_sharpe,
                "max_drawdown": max_drawdown,
                "trade_count": 3.0,
                "net_cagr": 0.4,
                "total_return": 0.05,
                "pessimistic_cost_ratio": 0.0018,
                "zero_fee_info_ratio": 0.0003,
                "c_star_one_way_bp": 12.5,
            }
            if valid
            else {}
        ),
        "short_sample_warning": False if valid else None,
        "account_ruined": False if valid else None,
        "audit_ref": "forged.json",
    }
    env.ledger_b.append_event(runner_module._simulation_event(result))
    return result


def _make_case(
    env: zb._Env,
    mp: pytest.MonkeyPatch,
    *,
    independent: bool = True,
    classify: bool = True,
    release_fields: list[str] | None = None,
    card: HypothesisCard | None = None,
) -> Case:
    """A cohort locked, admitted, classified and registered with a recorded Stage 3 pass."""
    scope = zb._unexposed_scope(
        **({} if independent else {"window_exposed_before_evaluation": True})
    )
    changes: dict[str, Any] = {"evidence_scope": scope}
    if release_fields is not None:
        changes["release_fields"] = release_fields
    cohort = zb._cohort(candidates=(CARD_ID,), **changes)
    card = card or _card()
    strategy_dir = env.root / "frozen"
    strategy_dir.mkdir(parents=True, exist_ok=True)
    strategy = strategy_dir / "strategy.py"
    strategy.write_text("def compute_forecast(df):\n    return df\n", encoding="utf-8")
    code_hash = hashlib.sha256(strategy.read_bytes()).hexdigest()

    if classify and independent:
        manager = zb._record_local_exposure(env, mp, cohort)
    else:
        manager = zb._local_exposure_manager(env)
        with mp.context() as clock:
            clock.setattr(ledger_module, "_utc_now", lambda: runner_module.stamp(zb._REGISTER_AT))
            manager.preregister_cohort(cohort)
        for candidate in cohort.candidate_ids:
            manager.assert_candidate_in_locked_cohort(
                cohort.cohort_id, candidate, canonical_json_hash(cohort)
            )
        if classify:
            assert zb._classify_local(env, manager, cohort) is EvidenceClass.HISTORICAL_PASS
    register_frozen_cohort(
        env.ledger_b,
        cohort,
        code_sha256={CARD_ID: code_hash},
        approved_by=APPROVER,
        release_policy_path=zb._RELEASE_POLICY,
        clock=lambda: zb._REGISTER_AT,
    )
    _record_stage3(env, card, code_hash)
    workflow = FreezeWorkflow(
        env.ledger_a, manager, zone_b_ledger=env.ledger_b, clock=lambda: FREEZE_AT
    )
    return Case(env, mp, card, cohort, manager, strategy, code_hash, workflow)


def _record_stage3(
    env: zb._Env, card: HypothesisCard, code_hash: str, *, pending: bool = True
) -> None:
    ledger = env.ledger_a
    run_id = f"run_{card.card_id}_1"
    ledger.insert_record(
        "runs",
        {
            "run_id": run_id,
            "attempt": 1,
            "card_id": card.card_id,
            "card_version": card.version,
            "root_id": card.root_id,
            "campaign_id": card.campaign_id,
            "stage": 3,
            "spec_hash": compute_spec_hash(card),
            "code_hash": code_hash,
            "seed": IS_SEED,
            "execution_status": "VALID",
        },
    )
    verdict_id = f"verdict_{card.card_id}_s3"
    ledger.insert_record(
        "verdicts",
        {
            "verdict_id": verdict_id,
            "run_id": run_id,
            "card_id": card.card_id,
            "card_version": card.version,
            "root_id": card.root_id,
            "campaign_id": card.campaign_id,
            "stage": 3,
            "execution_status": "VALID",
            "evidence_status": "SUPPORTED_IN_SCOPE",
            "decision": "ADVANCE",
            "payload_json": {
                "metrics": IS_METRICS,
                "uncertainty": {"short_sample_warning": False},
            },
        },
    )
    ledger.insert_record(
        "trials",
        {
            "trial_id": f"trial_{card.card_id}",
            "run_id": run_id,
            "card_id": card.card_id,
            "N_raw": 12,
            "N_unique": 9,
            "N_hypothesis": 3,
        },
    )
    if pending:
        _append_event(
            ledger,
            "FREEZE_PENDING",
            f"pending:{card.card_id}",
            {"card_id": card.card_id, "verdict_id": verdict_id, "cycle_id": "cycle_001"},
            actor="cycle_controller",
            at=PENDING_AT,
        )


def _append_event(
    ledger: AppendOnlyLedger,
    event_type: str,
    key: str,
    payload: dict[str, Any],
    *,
    actor: str,
    at: str,
    spec_hash: str | None = None,
) -> None:
    ledger.append_event(
        LedgerEvent.model_validate(
            {
                "event_id": key,
                "event_type": event_type,
                "timestamp": at,
                "actor": actor,
                "node_id": str(payload["card_id"]),
                "campaign_id": "crypto_c1",
                "silo": "CR",
                "spec_hash": spec_hash or canonical_json_hash(payload),
                "policy_version": "test",
                "visibility": "LOCAL",
                "idempotency_key": key,
                "payload": payload,
            }
        )
    )


def _terminal_events(case: Case) -> list[dict[str, Any]]:
    return case.events("LIVE_PILOT_READY") + case.events("REJECTED")


# ---------------------------------------------------------------------------------- the happy path
def test_freeze_requires_human_approver_and_locks_13_items(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _make_case(env, monkeypatch)
    for approver in ("", "  ", "LLM", "ai", "AI"):
        with pytest.raises(FreezeApprovalError):
            case.freeze(approver)
    assert case.events("FROZEN") == []

    bundle = case.freeze()
    contract = case.cohort
    assert bundle.approved_by_human == APPROVER
    assert bundle.spec_hash == compute_spec_hash(case.card)
    assert bundle.code_hash == case.code_hash
    assert bundle.universe == ["BTCUSDT"]
    assert bundle.thresholds == contract.criteria and bundle.thresholds
    assert bundle.windows["evaluation_window"] == contract.evaluation_window
    assert bundle.windows["evaluation_at"] == contract.evaluation_at
    assert bundle.family_and_trials["test_count"] == contract.test_count
    assert bundle.family_and_trials["candidate_ids"] == [CARD_ID]
    assert bundle.release_rule["release_fields"] == contract.release_fields
    assert bundle.estimands["primary_endpoint"] == contract.primary_endpoint
    assert bundle.owner_and_cohort_id == f"owner={APPROVER};cohort_id={contract.cohort_id}"
    assert bundle.frozen_at_utc == FREEZE_AT
    assert bundle.benchmark == "NONE"
    assert bundle.knowledge_and_peer_snapshot == "NONE"
    assert bundle.feature_pipeline_hash == canonical_json_hash(
        {"data_requirements": [dict(i) for i in case.card.data_requirements]}
    )
    (row,) = case.events("FROZEN")
    stored = json.loads(row["payload_json"])
    assert stored["bundle"] == bundle_plain(bundle)
    assert stored["bundle_hash"] == bundle_hash(bundle)
    assert stored["human_approver"] == APPROVER
    with pytest.raises(FreezeApprovalError):  # a candidate freezes once
        case.freeze()


def test_freeze_records_costs_and_recorded_seed(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MAJOR 3 and MAJOR 5: policy costs with zero fees as a reference only; the IS seed kept."""
    bundle = _make_case(env, monkeypatch).freeze()
    costs = bundle.costs_and_fill_policy
    assert costs["cost_model"] == "perp:stress/robust_1"
    assert costs["primary_pessimistic"]["round_trip_fee_bp"] == 10.0
    assert costs["primary_pessimistic"]["round_trip_slippage_ticks"] == 2.0
    assert costs["base"]["scenario"] == "perp:stress/base"
    assert costs["zero_fee_reference"]["informational_only"] is True
    assert costs["zero_fee_reference"]["decision_eligible"] is False
    assert costs["execution_mode"] == "TAKER" and costs["fill_policy"] == "NEXT_BAR_OPEN"
    assert bundle.seed_and_env["is_seed"] == IS_SEED
    assert bundle.seed_and_env["is_run_id"] == f"run_{CARD_ID}_1"
    assert bundle.seed_and_env["oos_seed"] == "UNKNOWN"


def test_cost_policy_rejects_missing_swapped_and_zero_only_costs(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = copy.deepcopy(dict(_make_case(env, monkeypatch).freeze().costs_and_fill_policy))
    validate_cost_policy(good)
    zero_only = {"cost_model": "0% fee", "tick_bp": 1.0, "execution_mode": "TAKER"}
    swapped = {**good, "primary_pessimistic": good["zero_fee_reference"]}
    cheap = {
        **good,
        "primary_pessimistic": {**good["primary_pessimistic"], "round_trip_fee_bp": 0.0},
    }
    one_tick = {
        **good,
        "primary_pessimistic": {**good["primary_pessimistic"], "round_trip_slippage_ticks": 1.0},
    }
    unlabeled = {
        **good,
        "zero_fee_reference": {**good["zero_fee_reference"], "decision_eligible": True},
    }
    no_base = {k: v for k, v in good.items() if k != "base"}
    no_mode = {**good, "execution_mode": ""}
    for bad in (zero_only, swapped, cheap, one_tick, unlabeled, no_base, no_mode):
        with pytest.raises(FreezeApprovalError):
            validate_cost_policy(bad)


def test_cohort_with_zero_fee_basis_cannot_be_registered_or_frozen(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = zb._cohort(
        candidates=(CARD_ID,),
        evidence_scope=zb._unexposed_scope(),
        cost_basis={"cost_model": "0% fee", "tick_bp": 1.0},
    )
    with pytest.raises(PolicyViolationError):
        register_frozen_cohort(
            env.ledger_b,
            bad,
            code_sha256={CARD_ID: "a" * 64},
            approved_by=APPROVER,
            release_policy_path=zb._RELEASE_POLICY,
            clock=lambda: zb._REGISTER_AT,
        )


def test_lifecycle_terminates_at_reported_next_research_without_shadow_or_export(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate()
    assert release["decision"] == "ADVANCE"
    assert release["evidence_class"] == "INDEPENDENT_OOS"
    assert case.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS) is (
        OwnLifecycleState.LIVE_PILOT_READY
    )
    case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "r.md")

    states = {s.value for s in OwnLifecycleState}
    sequence = [
        row["event_type"]
        for row in env.ledger_a.query_events(limit=1000)
        if row["event_type"] in states
    ]
    assert sequence == ["FREEZE_PENDING", "FROZEN", "LIVE_PILOT_READY", "REPORTED", "NEXT_RESEARCH"]
    assert not {r["event_type"] for r in env.ledger_a.query_events(limit=1000)} & FORBIDDEN_STATES
    (ready,) = case.events("LIVE_PILOT_READY")
    outcome = json.loads(ready["payload_json"])
    assert outcome["release"] == release
    assert outcome["evidence_class"] == "INDEPENDENT_OOS"
    assert outcome["rejection_reason"] is None


# ---------------------------------------------------------------------------------- BLOCKER 1
@pytest.mark.parametrize("approver", ["worker", "automation", "gpt4", "reviewer-bot"])
def test_unregistered_approver_cannot_freeze(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, approver: str
) -> None:
    case = _make_case(env, monkeypatch)
    with pytest.raises(FreezeApprovalError):
        case.freeze(approver)
    assert case.events("FROZEN") == []


def test_freeze_needs_zone_b_authorization_and_matching_code(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _make_case(env, monkeypatch)
    no_zone_b = FreezeWorkflow(env.ledger_a, case.manager, clock=lambda: FREEZE_AT)
    with pytest.raises(FreezeApprovalError):
        no_zone_b.approve_freeze(
            card=case.card,
            strategy_file=case.strategy,
            cohort_contract=case.cohort,
            human_approver=APPROVER,
        )
    case.strategy.write_text("def compute_forecast(df):\n    return 0\n", encoding="utf-8")
    with pytest.raises(FreezeApprovalError):  # code changed after the approved digest
        case.freeze()
    assert case.events("FROZEN") == []


def test_unicode_human_name_is_accepted_when_the_registration_names_it(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "박제형"
    cohort = zb._cohort(candidates=(CARD_ID,), evidence_scope=zb._unexposed_scope())
    manager = zb._record_local_exposure(env, monkeypatch, cohort)
    strategy = env.root / "s.py"
    strategy.write_text("x = 1\n", encoding="utf-8")
    code_hash = hashlib.sha256(strategy.read_bytes()).hexdigest()
    register_frozen_cohort(
        env.ledger_b,
        cohort,
        code_sha256={CARD_ID: code_hash},
        approved_by=name,
        release_policy_path=zb._RELEASE_POLICY,
        clock=lambda: zb._REGISTER_AT,
    )
    card = _card()
    _record_stage3(env, card, code_hash)
    workflow = FreezeWorkflow(
        env.ledger_a, manager, zone_b_ledger=env.ledger_b, clock=lambda: FREEZE_AT
    )
    bundle = workflow.approve_freeze(
        card=card, strategy_file=strategy, cohort_contract=cohort, human_approver=name
    )
    assert bundle.approved_by_human == name


@pytest.mark.parametrize("spoof_actor", [False, True])
def test_forged_freeze_record_is_not_accepted(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, spoof_actor: bool
) -> None:
    case = _make_case(env, monkeypatch)
    real = case.freeze()
    release = case.evaluate()
    forged = dataclasses.replace(real, approved_by_human="LLM", code_hash="0" * 64)
    other = FrozenBundle13(**{**dataclasses.asdict(real), "spec_hash": "f" * 64})
    for bundle in (forged, other):
        _append_event(
            env.ledger_a,
            "FROZEN",
            f"forged:{bundle.spec_hash[:4]}:{spoof_actor}",
            {
                "card_id": CARD_ID,
                "cohort_id": case.cohort.cohort_id,
                "bundle": bundle_plain(bundle),
                "bundle_hash": bundle_hash(bundle),
                "human_approver": bundle.approved_by_human,
            },
            actor=FREEZE_ACTOR if spoof_actor else "worker",
            at=FREEZE_AT,
            spec_hash=bundle.spec_hash,
        )
        with pytest.raises(FreezeApprovalError):
            case.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS)
    # The genuine bundle now has a conflicting second freeze record and is refused too.
    with pytest.raises(FreezeApprovalError):
        case.finalize(real, release, EvidenceClass.INDEPENDENT_OOS)
    assert _terminal_events(case) == []


# ---------------------------------------------------------------------------------- BLOCKER 2
@pytest.mark.parametrize(
    "invented",
    [
        {"decision": "ADVANCE"},
        {"cohort_id": "cohort-o2-001", "candidate_id": CARD_ID, "decision": "ADVANCE"},
        {
            "cohort_id": "cohort-o2-001",
            "candidate_id": CARD_ID,
            "decision": "ADVANCE",
            "evidence_class": "INDEPENDENT_OOS",
        },
    ],
)
def test_invented_verdict_cannot_advance_a_candidate(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, invented: dict[str, Any]
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    with pytest.raises(FreezeApprovalError):  # no evaluation, no recorded release
        case.finalize(bundle, invented, EvidenceClass.INDEPENDENT_OOS)
    assert _terminal_events(case) == []


def test_release_for_another_decision_is_not_the_recorded_release(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate(net_calmar=0.1, net_sharpe=0.1)  # recorded: REJECT
    assert release["decision"] == "REJECT"
    flipped = {**release, "decision": "ADVANCE"}
    with pytest.raises(FreezeApprovalError):
        case.finalize(bundle, flipped, EvidenceClass.INDEPENDENT_OOS)
    assert _terminal_events(case) == []


def test_forged_ready_event_does_not_unlock_a_report(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate()
    _append_event(
        env.ledger_a,
        "LIVE_PILOT_READY",
        "forged-ready",
        {
            "card_id": CARD_ID,
            "cohort_id": case.cohort.cohort_id,
            "bundle_hash": bundle_hash(bundle),
            "evidence_class": "INDEPENDENT_OOS",
            "to_state": "LIVE_PILOT_READY",
        },
        actor="worker",
        at=FREEZE_AT,
        spec_hash=bundle.spec_hash,
    )
    out = tmp_path / "forged.md"
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, out)
    assert not out.exists() and case.events("REPORTED") == []


def test_report_without_finalization_is_refused(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate()
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "x.md")
    assert case.events("REPORTED") == []


def test_rejection_reasons_stay_distinct_and_leave_no_queue(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate(net_calmar=0.1, net_sharpe=0.1)
    assert case.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS) is (
        OwnLifecycleState.REJECTED
    )
    assert case.events("LIVE_PILOT_READY") == []
    (row,) = case.events("REJECTED")
    stored = json.loads(row["payload_json"])
    assert stored["rejection_reason"] == "DECISION_NOT_ADVANCE"
    assert stored["decision"] == "REJECT"
    with pytest.raises(FreezeApprovalError):  # one outcome per frozen candidate
        case.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS)


def test_withheld_decision_rejects_with_its_own_reason(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _make_case(
        env, monkeypatch, release_fields=["cohort_id", "candidate_id", "evidence_class"]
    )
    bundle = case.freeze()
    release = case.evaluate()
    assert "decision" not in release
    assert case.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS) is (
        OwnLifecycleState.REJECTED
    )
    (row,) = case.events("REJECTED")
    assert json.loads(row["payload_json"])["rejection_reason"] == "DECISION_WITHHELD"


def test_unevaluated_evidence_rejects_with_its_own_reason(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate(execution_status="INVALID")
    assert release["evidence_class"] == "NOT_EVALUATED"
    assert case.finalize(bundle, release, EvidenceClass.NOT_EVALUATED) is (
        OwnLifecycleState.REJECTED
    )
    (row,) = case.events("REJECTED")
    stored = json.loads(row["payload_json"])
    assert stored["rejection_reason"] == "EVIDENCE_NOT_EVALUATED"
    assert stored["evidence_class"] == "NOT_EVALUATED"


# ---------------------------------------------------------------------------------- BLOCKER 3
def test_historical_cohort_cannot_be_upgraded_by_caller_input(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _make_case(env, monkeypatch, independent=False)
    bundle = case.freeze()
    release = case.evaluate()
    assert release["evidence_class"] == "HISTORICAL_PASS"  # real judge + real classification
    with pytest.raises(FreezeApprovalError):
        case.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS)
    upgraded = {**release, "evidence_class": "INDEPENDENT_OOS"}
    with pytest.raises(FreezeApprovalError):  # not what the release filter recorded
        case.finalize(bundle, upgraded, EvidenceClass.INDEPENDENT_OOS)
    assert _terminal_events(case) == []
    assert case.finalize(bundle, release, EvidenceClass.HISTORICAL_PASS) is (
        OwnLifecycleState.LIVE_PILOT_READY
    )


def test_missing_or_contradictory_classification_is_refused(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = _make_case(env, monkeypatch, independent=False, classify=False)
    bundle = missing.freeze()
    release = missing.evaluate()
    with pytest.raises(FreezeApprovalError):
        missing.finalize(bundle, release, EvidenceClass.HISTORICAL_PASS)
    assert _terminal_events(missing) == []

    # A second, different classification of the same locked cohort is contradictory.
    (row,) = env.ledger_a.query_events(
        table="exposures", filters={"source": "COHORT_CANDIDATE_ACCESS"}
    )
    record = {
        "cohort_id": row["cohort_id"],
        "source": "EVIDENCE_CLASSIFICATION",
        "evidence_scope_json": json.loads(row["evidence_scope_json"]),
        "payload_json": {
            "evidence_class": "INDEPENDENT_OOS",
            "policy_hash": canonical_json_hash(missing.cohort),
        },
    }
    env.ledger_a.insert_record(
        "exposures", {"exposure_id": "evidence_class:" + canonical_json_hash(record), **record}
    )
    classified = zb._classify_local(env, missing.manager, missing.cohort)
    assert classified is EvidenceClass.HISTORICAL_PASS
    with pytest.raises(FreezeApprovalError):
        missing.finalize(bundle, release, EvidenceClass.HISTORICAL_PASS)
    with pytest.raises(FreezeApprovalError):
        missing.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS)


# ---------------------------------------------------------------------------------- BLOCKER 4
@pytest.mark.parametrize(
    "extra",
    [
        {"raw_bars": [CANARY]},
        {"decision": {"nested": CANARY}},
        {"metrics_summary": {"net_sharpe": CANARY}},
        {"evidence_class": [CANARY]},
        {"candidate_id": "card-z"},
        {"cohort_id": "other"},
    ],
)
def test_widened_or_substituted_release_is_refused_before_any_write(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, extra: dict[str, Any]
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate()
    before = len(env.ledger_a.query_events(limit=1000))
    with pytest.raises(FreezeApprovalError):
        case.finalize(bundle, {**release, **extra}, EvidenceClass.INDEPENDENT_OOS)
    assert len(env.ledger_a.query_events(limit=1000)) == before
    dump = json.dumps(env.ledger_a.query_events(limit=1000))
    assert CANARY not in dump


def test_report_uses_only_the_recorded_projection(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate()
    case.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS)
    substitute = {
        "candidate_id": "card-z",
        "cohort_id": "other",
        "decision": "REJECT",
        "evidence_class": "HISTORICAL_PASS",
        "raw_bars": [CANARY],
    }
    out = tmp_path / "sub.md"
    with pytest.raises(PolicyViolationError):
        case.report(bundle, substitute, EvidenceClass.INDEPENDENT_OOS, out)
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, EvidenceClass.HISTORICAL_PASS, out)
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, out, is_summary={"sharpe": 777})
    assert not out.exists() and case.events("REPORTED") == []

    final = case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "ok.md")
    text = final.read_text(encoding="utf-8")
    sidecar = final.with_suffix(".json").read_text(encoding="utf-8")
    ledger_dump = json.dumps(env.ledger_a.query_events(limit=1000))
    for blob in (text, sidecar, ledger_dump):
        assert CANARY not in blob and "card-z" not in blob
    assert json.loads(sidecar)["sections"]["is_and_oos_results_with_evidence_class"]["oos"] == (
        release
    )


# ---------------------------------------------------------------------------------- MAJOR 1
def test_pending_identity_and_freeze_timing_are_bound(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _make_case(env, monkeypatch)
    for swapped in (
        case.card.model_copy(update={"version": 2}),
        case.card.model_copy(update={"campaign_id": "swapped"}),
        case.card.model_copy(update={"minimal_trade_representation": "short ETHUSDT perp for 1h"}),
    ):
        with pytest.raises(FreezeApprovalError):
            case.workflow.approve_freeze(
                card=swapped,
                strategy_file=case.strategy,
                cohort_contract=case.cohort,
                human_approver=APPROVER,
            )
    late = FreezeWorkflow(
        env.ledger_a, case.manager, zone_b_ledger=env.ledger_b, clock=lambda: "2025-03-01T00:00:00Z"
    )
    with pytest.raises(FreezeApprovalError):  # after evaluation_at
        late.approve_freeze(
            card=case.card,
            strategy_file=case.strategy,
            cohort_contract=case.cohort,
            human_approver=APPROVER,
        )
    early = FreezeWorkflow(
        env.ledger_a, case.manager, zone_b_ledger=env.ledger_b, clock=lambda: "2024-12-29T00:00:00Z"
    )
    with pytest.raises(FreezeApprovalError):  # before FREEZE_PENDING
        early.approve_freeze(
            card=case.card,
            strategy_file=case.strategy,
            cohort_contract=case.cohort,
            human_approver=APPROVER,
        )
    assert case.events("FROZEN") == []


def test_freeze_needs_a_passing_stage3_record(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = zb._cohort(candidates=(CARD_ID,), evidence_scope=zb._unexposed_scope())
    manager = zb._record_local_exposure(env, monkeypatch, cohort)
    strategy = env.root / "s.py"
    strategy.write_text("x = 1\n", encoding="utf-8")
    code_hash = hashlib.sha256(strategy.read_bytes()).hexdigest()
    register_frozen_cohort(
        env.ledger_b,
        cohort,
        code_sha256={CARD_ID: code_hash},
        approved_by=APPROVER,
        release_policy_path=zb._RELEASE_POLICY,
        clock=lambda: zb._REGISTER_AT,
    )
    workflow = FreezeWorkflow(
        env.ledger_a, manager, zone_b_ledger=env.ledger_b, clock=lambda: FREEZE_AT
    )
    kwargs: dict[str, Any] = {
        "card": _card(),
        "strategy_file": strategy,
        "cohort_contract": cohort,
        "human_approver": APPROVER,
    }
    with pytest.raises(FreezeApprovalError):  # no pending record, no run
        workflow.approve_freeze(**kwargs)
    _record_stage3(env, _card(), "0" * 64)  # run recorded for other code
    with pytest.raises(FreezeApprovalError):
        workflow.approve_freeze(**kwargs)
    other = _card("card-z")
    with pytest.raises(FreezeApprovalError):  # not a locked candidate
        workflow.approve_freeze(**{**kwargs, "card": other})


# ---------------------------------------------------------------------------------- MAJOR 2
def test_concurrent_finalizations_have_exactly_one_winner(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate()
    barrier = threading.Barrier(4)
    classes = [
        EvidenceClass.INDEPENDENT_OOS,
        EvidenceClass.INDEPENDENT_OOS,
        EvidenceClass.NOT_EVALUATED,
        EvidenceClass.NOT_EVALUATED,
    ]

    def attempt(klass: EvidenceClass) -> str:
        barrier.wait()
        try:
            return case.finalize(bundle, release, klass).value
        except PolicyViolationError:
            return "refused"

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(attempt, classes))
    assert len(_terminal_events(case)) == 1
    assert sum(1 for o in outcomes if o != "refused") == 1


# ---------------------------------------------------------------------------------- reports
def test_candidate_report_contains_all_required_sections_and_historical_pass_banner(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _make_case(env, monkeypatch, independent=False)
    bundle = case.freeze()
    release = case.evaluate()
    case.finalize(bundle, release, EvidenceClass.HISTORICAL_PASS)
    out = case.report(bundle, release, EvidenceClass.HISTORICAL_PASS, tmp_path / "hist.md")
    text = out.read_text(encoding="utf-8")
    sidecar = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    risk = risk_items_ok()

    assert HISTORICAL_PASS_BANNER == "HISTORICAL_PASS (NOT INDEPENDENT_OOS)"
    first_heading = text.index(f"## {REQUIRED_REPORT_FIELDS[0]}")
    assert 0 <= text.index(HISTORICAL_PASS_BANNER) < first_heading
    indexes = [text.index(f"\n## {name}\n") for name in REQUIRED_REPORT_FIELDS]
    assert indexes == sorted(indexes)
    sections = sidecar["sections"]
    assert set(sections) == set(REQUIRED_REPORT_FIELDS)
    for name in ("performance_index_metrics", "yearly_and_stress_episode_table"):
        assert sections[name] == risk[name]
    assert sections["exposures_and_factor_betas"] == risk["exposures_and_factor_betas"]
    assert sections["hedge_leg_margin_constraints"] == "NONE"
    assert sections["known_limitations"] == ["single instrument"]
    assert sections["parameters"] == bundle_plain(bundle)["parameters"]
    assert (
        sections["execution_mode_and_cost_assumptions"]
        == (bundle_plain(bundle)["costs_and_fill_policy"])
    )
    results = sections["is_and_oos_results_with_evidence_class"]
    assert results["evidence_class"] == "HISTORICAL_PASS"
    assert results["oos"] == release
    assert results["is"]["metrics"] == IS_METRICS
    assert results["is"]["seed"] == IS_SEED
    assert results["is"]["trials"] == {"N_raw": 12, "N_unique": 9, "N_hypothesis": 3}
    assert results["selection_bias_correction"]["adjustment"] == "NONE"
    reproduction = sections["reproduction_and_parity"]
    assert reproduction["parity"] == {"batch_vs_streaming_parity": "UNKNOWN"}
    assert reproduction["environment"]["is_seed"] == IS_SEED
    assert reproduction["environment"]["oos_seed"] == "UNKNOWN"
    assert sections["code_and_spec_hash"]["code_hash"] == case.code_hash
    assert sections["card_and_lineage"]["card_id"] == CARD_ID
    assert sections["data_dependencies_and_pit"][0]["availability_status"] == "PIT_VERIFIED"
    assert "FAKE" not in text and "777" not in text
    assert json.dumps(risk["performance_index_metrics"], indent=2, sort_keys=True) in text
    (reported,) = case.events("REPORTED")
    assert json.loads(reported["payload_json"])["evidence_class"] == "HISTORICAL_PASS"


def test_independent_oos_report_has_no_historical_banner(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate()
    case.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS)
    parity = {"method": "batch vs streaming replay", "result": "PASS"}
    out = case.report(
        bundle, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "ind.md", parity=parity
    )
    text = out.read_text(encoding="utf-8")
    assert "NOT INDEPENDENT_OOS" not in text and "evidence_class**: INDEPENDENT_OOS" in text
    sidecar = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert sidecar["sections"]["reproduction_and_parity"]["parity"] == parity


def _ready(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch
) -> tuple[Case, FrozenBundle13, dict[str, Any]]:
    case = _make_case(env, monkeypatch)
    bundle = case.freeze()
    release = case.evaluate()
    case.finalize(bundle, release, EvidenceClass.INDEPENDENT_OOS)
    return case, bundle, release


@pytest.mark.parametrize(
    "missing",
    [
        "performance_index_metrics",
        "yearly_and_stress_episode_table",
        "exposures_and_factor_betas",
        "hedge_leg_margin_constraints",
        "sizing_overlay",
        "known_limitations",
    ],
)
def test_missing_required_report_field_raises_schema_error(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, missing: str
) -> None:
    case, bundle, release = _ready(env, monkeypatch)
    items = {k: v for k, v in risk_items_ok().items() if k != missing}
    out = tmp_path / "m.md"
    with pytest.raises(SchemaValidationError, match=missing):
        case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, out, risk_items=items)
    blanks: tuple[Any, ...] = ("", None, {}, [])
    for blank in blanks:
        with pytest.raises(SchemaValidationError):
            case.report(
                bundle,
                release,
                EvidenceClass.INDEPENDENT_OOS,
                out,
                risk_items={**risk_items_ok(), missing: blank},
            )
    assert not out.exists() and case.events("REPORTED") == []


def _with(path: tuple[str, ...], value: Any) -> dict[str, Any]:
    items = copy.deepcopy(risk_items_ok())
    node: Any = items
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return items


@pytest.mark.parametrize(
    "items",
    [
        {**risk_items_ok(), "performance_index_metrics": {"other": True}},
        {**risk_items_ok(), "yearly_and_stress_episode_table": {"other": True}},
        {**risk_items_ok(), "exposures_and_factor_betas": {"other": True}},
        {**risk_items_ok(), "hedge_leg_margin_constraints": {"other": True}},
        {**risk_items_ok(), "sizing_overlay": {"other": True}},
        {**risk_items_ok(), "known_limitations": [""]},
        _with(("performance_index_metrics", "sharpe"), 777),  # not the recorded Stage 3 Sharpe
        _with(("performance_index_metrics", "calmar"), "UNKNOWN"),  # recorded figure hidden
        _with(("performance_index_metrics", "max_drawdown"), 0.2),
        _with(("performance_index_metrics", "es"), float("nan")),
        _with(("performance_index_metrics", "recovery_period"), -1),
        _with(("performance_index_metrics", "es"), "FAKE"),
        _with(("yearly_and_stress_episode_table", "yearly"), {"2022": "111"}),
        _with(("yearly_and_stress_episode_table", "yearly"), {"year": 0.1}),
        _with(("yearly_and_stress_episode_table", "stress_episodes"), [{"episode": "x"}]),
        _with(("exposures_and_factor_betas", "gross"), -1.0),
        _with(("exposures_and_factor_betas", "net"), 2.0),
        _with(("exposures_and_factor_betas", "factor_beta"), {"mkt": "high"}),
        _with(("hedge_leg_margin_constraints",), {"hedge": "x", "legs": "y"}),
    ],
)
def test_report_rejects_unvalidated_section_content(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, items: dict[str, Any]
) -> None:
    case, bundle, release = _ready(env, monkeypatch)
    out = tmp_path / "bad.md"
    with pytest.raises(SchemaValidationError):
        case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, out, risk_items=items)
    assert not out.exists() and case.events("REPORTED") == []


def test_report_rejects_invalid_parity_and_templates_without_content(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case, bundle, release = _ready(env, monkeypatch)
    with pytest.raises(SchemaValidationError):
        case.report(
            bundle, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "p.md", parity={"x": 1}
        )
    headings_only = tmp_path / "headings.j2"
    headings_only.write_text(
        "# R\n" + "".join(f"\n## {name}\n" for name in REQUIRED_REPORT_FIELDS), encoding="utf-8"
    )
    with pytest.raises(SchemaValidationError):
        case.report(
            bundle,
            release,
            EvidenceClass.INDEPENDENT_OOS,
            tmp_path / "t.md",
            template=headings_only,
        )
    assert case.events("REPORTED") == []


def test_historical_warning_must_precede_the_sections(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = _make_case(env, monkeypatch, independent=False)
    bundle = case.freeze()
    release = case.evaluate()
    case.finalize(bundle, release, EvidenceClass.HISTORICAL_PASS)
    template = tmp_path / "late.j2"
    template.write_text(
        "# R\n{% for name in fields %}\n## {{ name }}\n{{ sections[name] | pretty }}\n{% endfor %}\n"
        "{{ historical_pass_banner }}\n",
        encoding="utf-8",
    )
    with pytest.raises(SchemaValidationError):
        case.report(
            bundle, release, EvidenceClass.HISTORICAL_PASS, tmp_path / "late.md", template=template
        )
    nobanner = tmp_path / "none.j2"
    nobanner.write_text(
        "# R\n{% for name in fields %}\n## {{ name }}\n{{ sections[name] | pretty }}\n{% endfor %}\n",
        encoding="utf-8",
    )
    with pytest.raises(SchemaValidationError):
        case.report(
            bundle, release, EvidenceClass.HISTORICAL_PASS, tmp_path / "nb.md", template=nobanner
        )
    assert case.events("REPORTED") == []


def test_report_requires_the_frozen_candidate_and_zone_b(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case, bundle, release = _ready(env, monkeypatch)
    with pytest.raises(PolicyViolationError):
        case.report(
            bundle,
            release,
            EvidenceClass.INDEPENDENT_OOS,
            tmp_path / "w.md",
            card=case.card.model_copy(
                update={"minimal_trade_representation": "short ETHUSDT perp for 1h"}
            ),
        )
    with pytest.raises(PolicyViolationError):
        build_candidate_report(
            card=case.card,
            frozen_bundle=bundle,
            is_summary=case.is_summary(),
            oos_release=release,
            evidence_class=EvidenceClass.INDEPENDENT_OOS,
            risk_items=risk_items_ok(),
            parity_report=None,
            template_path=TEMPLATE,
            out_md_path=tmp_path / "nz.md",
            ledger=env.ledger_a,
        )
    tampered = dataclasses.replace(bundle, code_hash="1" * 64)
    with pytest.raises(PolicyViolationError):
        case.report(tampered, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "tp.md")
    assert case.events("REPORTED") == []


def test_report_is_recorded_once(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case, bundle, release = _ready(env, monkeypatch)
    case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "a.md")
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "b.md")
    assert not (tmp_path / "b.md").exists()
    assert len(case.events("REPORTED")) == 1 and len(case.events("NEXT_RESEARCH")) == 1


# ---------------------------------------------------------------------------------- MINOR 1 and 2
def test_returned_bundle_is_deeply_immutable(env: zb._Env, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = _make_case(env, monkeypatch).freeze()
    digest = bundle_hash(bundle)
    with pytest.raises(dataclasses.FrozenInstanceError):
        bundle.benchmark = "SPY"  # type: ignore[misc]
    for mutate in (
        lambda: bundle.thresholds.clear(),
        lambda: bundle.thresholds.update({"x": 1}),
        lambda: bundle.thresholds.__setitem__("x", 1),
        lambda: bundle.thresholds.pop("min_net_calmar"),
        lambda: bundle.universe.append("ETHUSDT"),
        lambda: bundle.universe.__setitem__(0, "X"),
        lambda: bundle.windows["evaluation_window"].clear(),
        lambda: bundle.windows["evidence_scope"]["instruments"].append("X"),
        lambda: bundle.family_and_trials["candidate_ids"].clear(),
    ):
        with pytest.raises(TypeError):
            mutate()
    assert bundle_hash(bundle) == digest
    assert pickle.loads(pickle.dumps(bundle)) == bundle
    assert copy.deepcopy(bundle) == bundle
    assert json.dumps(bundle_plain(bundle), allow_nan=False)


def test_report_paths_are_distinct_and_never_clobbered(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case, bundle, release = _ready(env, monkeypatch)
    klass = EvidenceClass.INDEPENDENT_OOS
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, klass, tmp_path / "out.json")
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, klass, tmp_path / "out.txt")
    existing = tmp_path / "existing.md"
    existing.write_text("prior report", encoding="utf-8")
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, klass, existing)
    assert existing.read_text(encoding="utf-8") == "prior report"
    taken = tmp_path / "taken.json"
    taken.write_text("prior sidecar", encoding="utf-8")
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, klass, tmp_path / "taken.md")
    assert taken.read_text(encoding="utf-8") == "prior sidecar"
    blocked = tmp_path / "blocked.json"
    blocked.mkdir()
    with pytest.raises(PolicyViolationError):
        case.report(bundle, release, klass, tmp_path / "blocked.md")
    assert not (tmp_path / "blocked.md").exists()
    assert case.events("REPORTED") == []
    case.report(bundle, release, klass, tmp_path / "good.md")
    assert len(case.events("REPORTED")) == 1


def test_failed_ledger_write_leaves_no_report_files(
    env: zb._Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case, bundle, release = _ready(env, monkeypatch)
    original = AppendOnlyLedger.append_event
    calls: list[str] = []

    def failing(self: AppendOnlyLedger, event: LedgerEvent) -> str:
        calls.append(event.event_type)
        if event.event_type == "REPORTED":
            raise OSError("disk full")
        return original(self, event)

    monkeypatch.setattr(AppendOnlyLedger, "append_event", failing)
    with pytest.raises(OSError, match="disk full"):
        case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "f.md")
    monkeypatch.undo()
    assert calls == ["REPORTED"]
    assert not (tmp_path / "f.md").exists() and not (tmp_path / "f.json").exists()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".")) == []
    case.report(bundle, release, EvidenceClass.INDEPENDENT_OOS, tmp_path / "retry.md")


def test_clock_default_is_a_utc_timestamp(env: zb._Env, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _make_case(env, monkeypatch)
    workflow = FreezeWorkflow(env.ledger_a, case.manager, zone_b_ledger=env.ledger_b)
    assert workflow._clock().endswith("Z")
    assert datetime.fromisoformat(workflow._clock()).tzinfo is not None
    assert datetime.now(UTC).year >= 2026
    assert callable(Callable)
