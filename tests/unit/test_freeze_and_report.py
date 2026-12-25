"""Freeze approval, ledger provenance and Candidate Report acceptance."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, dataclass, replace
from pathlib import Path
from threading import Barrier
from typing import Any, Literal, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import evaluation.candidate_report as reporting
import registry.ledger as ledger_module
from core.budget import BudgetManager
from core.contracts import OwnLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.schemas import CohortContract, HypothesisCard, LedgerEvent
from core.zones import ZonePaths, assert_zone_boundary, load_zone_config
from evaluation import freeze
from evaluation.candidate_report import (
    HISTORICAL_BANNER,
    REQUIRED_REPORT_FIELDS,
    CandidateReportInputs,
    SchemaValidationError,
    build_candidate_report,
    check_rendering,
)
from evaluation.cohort import LocalCohortManager
from evaluation.freeze import (
    OUTCOME_EVENT_TYPE,
    FreezeApprovalError,
    FreezeWorkflow,
    FrozenBundle13,
    append_card_event,
    build_freeze_authorization_request,
    bundle_digest,
    bundle_plain,
    ledger_payload,
    outcome_key,
    require_oos_cohort,
    validate_cost_policy,
)
from evaluation.freeze_trust import (
    HANDOFF_PURPOSE,
    HANDOFF_RECIPIENT,
    HANDOFF_SCHEMA,
    HumanFreezeAuthorization,
    plain,
    sign_freeze_authorization,
    sign_handoff,
    utc_time,
)
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import compute_spec_hash

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "policies" / "release_policy.yaml"
APPROVER = "human:researcher"
CARD_ID = "card-own"
COHORT_ID = "cohort-own"
PENDING = "2034-12-20T00:00:00Z"
SIGNED = "2034-12-25T00:00:00Z"
FROZEN = "2034-12-29T00:00:00Z"
APPROVED = "2034-12-29T12:00:00Z"
REGISTERED = "2034-12-30T00:00:00Z"
START = "2035-01-01T00:00:00Z"
END = "2035-01-31T00:00:00Z"
EVALUATED = "2035-02-01T00:00:00Z"
ISSUED = "2035-02-02T00:00:00Z"
FINALIZED = "2035-02-03T00:00:00Z"
REPORTED = "2035-02-04T00:00:00Z"

STRATEGY = """import polars as pl

def compute_forecast(bars):
    return bars.select("ts", pl.lit(0.5).alias("target_position"))
"""
METRICS = {
    "max_drawdown": -0.12,
    "calmar": 1.8,
    "sharpe": 1.3,
    "gross_exposure": 0.5,
    "net_exposure": 0.3,
    "stress_episodes": {"2022-11": -0.05},
    "yearly_returns": {"2024": 0.12},
}
INPUTS = CandidateReportInputs(
    hedge_leg_margin_constraints=[],
    known_limitations=["The selected sample is short."],
    exposure_notes="UNKNOWN",
    factor_betas="UNKNOWN",
)


@dataclass
class Case:
    root: Path
    layout: dict[ZoneId, ZonePaths]
    a: AppendOnlyLedger
    b: AppendOnlyLedger
    manager: LocalCohortManager
    card: HypothesisCard
    cohort: CohortContract
    strategy: Path
    anchors: Path
    key: Ed25519PrivateKey
    human: Ed25519PrivateKey
    release_policy: Path
    at: str = APPROVED

    def workflow(self) -> FreezeWorkflow:
        return FreezeWorkflow(
            self.a, self.manager, trust_anchors_path=self.anchors, clock=lambda: utc_time(self.at)
        )

    def request(self, *, approver: str = APPROVER, signed_at: str = SIGNED) -> dict[str, Any]:
        return build_freeze_authorization_request(
            zone_a_ledger=self.a,
            card=self.card,
            strategy_file=self.strategy,
            cohort_contract=self.cohort,
            release_policy_path=self.release_policy,
            approver_id=approver,
            signed_at_utc=signed_at,
        )

    def approve(self, auth: HumanFreezeAuthorization | None = None) -> FrozenBundle13:
        if auth is None:
            auth = sign_freeze_authorization(self.request(), self.human, APPROVER)
        return self.workflow().approve_freeze(
            card=self.card,
            strategy_file=self.strategy,
            cohort_contract=self.cohort,
            authorization=auth,
            release_policy_path=self.release_policy,
        )

    def record(self) -> dict[str, Any]:
        return ledger_payload(self.a.query_events(filters={"event_type": "FROZEN"})[0])

    def handoff(self, **changes: Any) -> dict[str, Any]:
        record = self.record()
        auth = record["authorization"]
        data = auth["payload"]
        projection = changes.pop(
            "released_projection", {"decision": "ADVANCE", "evidence_class": "HISTORICAL_PASS"}
        )
        payload = {
            "schema": HANDOFF_SCHEMA,
            "recipient": HANDOFF_RECIPIENT,
            "purpose": HANDOFF_PURPOSE,
            "issued_at_utc": ISSUED,
            "bundle_digest": record["bundle_digest"],
            "authorization_digest": canonical_json_hash(auth),
            "card_id": CARD_ID,
            "card_version": 1,
            "card_identity_digest": data["card_identity_digest"],
            "cohort_id": COHORT_ID,
            "cohort_policy_sha256": data["cohort_policy_sha256"],
            "release_policy_sha256": data["release_policy_sha256"],
            "chronology": {
                "frozen_at_utc": self.cohort.frozen_at,
                "registered_at_utc": REGISTERED,
                "evaluated_at_utc": EVALUATED,
                "window_start_utc": START,
                "window_end_utc": END,
            },
            "stage": 4,
            "execution_status": "VALID",
            "evidence_status": "SUPPORTED_IN_SCOPE",
            "decision": "ADVANCE",
            "reason_codes": [],
            "evidence_class": "HISTORICAL_PASS",
            "effective_disposition": "LIVE_PILOT_READY",
            "released_projection": projection,
            "released_sha256": canonical_json_hash(projection),
            "zone_b_commitment": "a" * 64,
            **changes,
        }
        return sign_handoff(payload, self.key)

    def finalize(
        self, bundle: FrozenBundle13, handoff: dict[str, Any] | None = None
    ) -> OwnLifecycleState:
        self.at = FINALIZED
        return self.workflow().finalize_oos_and_mark_ready(
            frozen_bundle=bundle, handoff=handoff or self.handoff()
        )

    def ready(self) -> FrozenBundle13:
        bundle = self.approve()
        assert self.finalize(bundle) is OwnLifecycleState.LIVE_PILOT_READY
        return bundle

    def report(
        self,
        bundle: FrozenBundle13,
        *,
        card: HypothesisCard | None = None,
        name: str = "report.md",
        inputs: CandidateReportInputs = INPUTS,
    ) -> Path:
        return build_candidate_report(
            zone_a_ledger=self.a,
            card=card or self.card,
            frozen_bundle=bundle,
            report_inputs=inputs,
            parity_report=None,
            trust_anchors_path=self.anchors,
            out_md_path=self.root / name,
            clock=lambda: utc_time(REPORTED),
        )

    def state(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        return (
            self.a.query_events(),
            self.b.query_events(),
            sorted(path.name for path in self.root.iterdir()),
        )


def make_case(
    root: Path,
    *,
    exposed: bool | str = True,
    frozen_at: str = FROZEN,
    evaluation_at: str = EVALUATED,
    release_fields: list[str] | None = None,
    scope_version: int | None | Literal["missing"] = 1,
    pending_id: str = "pending",
    stage3: dict[str, Any] | None = None,
    policy: Path = POLICY,
    producer_key: bool = False,
    shared_keys: tuple[Ed25519PrivateKey, Ed25519PrivateKey] | None = None,
) -> Case:
    from evaluation.zone_b.freeze_handoff import provision_handoff_key
    from tests.unit.test_freeze_handoff import anchor_data, write_anchors

    layout = load_zone_config(ROOT / "policies" / "zones.yaml", override_root=root / "zones")
    for zone in layout.values():
        zone.root.mkdir(parents=True)
    b_paths = layout[ZoneId.ZONE_B]
    assert b_paths.sealed_vault is not None
    b_paths.sealed_vault.mkdir()
    a = AppendOnlyLedger(layout[ZoneId.ZONE_A].ledger_db, ZoneId.ZONE_A)
    b = AppendOnlyLedger(b_paths.ledger_db, ZoneId.ZONE_B)
    a.initialize()
    b.initialize()
    budget = BudgetManager(root / "budget.sqlite", ROOT / "policies" / "budget_defaults.yaml", a)
    manager = LocalCohortManager(a, budget)
    card = HypothesisCard.model_validate(
        {
            "card_id": CARD_ID,
            "version": 1,
            "root_id": "root-own",
            "campaign_id": "crypto_c1",
            "cycle_id": "cycle-1",
            "parents": ["parent-1"],
            "context_snapshot_id": "context-1",
            "silo": "CR",
            "entry_mode": "DATA_DRIVEN",
            "lane": "L1",
            "representation": "TargetPositionPolicy",
            "mechanism_claim": "UNRESOLVED",
            "primary_estimand": {"metric": "net_sharpe", "benchmark": "BTC"},
            "minimal_trade_representation": "long BTCUSDT perp",
            "auxiliary_predictions": [],
            "competing_explanations": [{"id": "CE1", "text": "snooping", "kind": "NON_MECHANISM"}],
            "falsification": "net Sharpe interval below threshold",
            "cost_feasibility": {
                "method": "UNCONDITIONAL",
                "provenance": "ASSUMPTION",
                "basis": {
                    "execution_mode": "taker",
                    "order_type": "TAKER",
                    "fill_policy": "NEXT_BAR_CLOSE",
                },
            },
            "data_requirements": [{"dataset": "synthetic", "availability_status": "PIT_VERIFIED"}],
            "activation_regime": "ALWAYS_ON",
            "complexity": "C0",
        }
    )
    scope: dict[str, Any] = {
        "start_utc": START,
        "end_utc": END,
        "markets": ["perp"],
        "instruments": ["BTCUSDT"],
        "symbols": ["BTCUSDT"],
        "campaign_id": card.campaign_id,
        "silo": "CR",
        "window_exposed_before_evaluation": exposed,
    }
    if exposed is False:
        scope["exposure_check_ref"] = COHORT_ID
    if scope_version != "missing":
        scope["card_version"] = scope_version
    cohort = CohortContract.model_validate(
        {
            "cohort_id": COHORT_ID,
            "evidence_scope": scope,
            "candidate_ids": [CARD_ID],
            "selection_rule": "ALL_MEETING_CRITERIA",
            "evaluation_at": evaluation_at,
            "evaluation_window": {"start_utc": START, "end_utc": END},
            "purpose": "OOS",
            "cost_basis": {"cost_model": "perp:stress/robust_1", "tick_bp": 1.0},
            "statistics": ["net_sharpe", "net_calmar", "max_drawdown", "trade_count"],
            "criteria": {
                "economic_rule": "CALMAR_OR_SHARPE",
                "min_net_calmar": 0.1,
                "min_net_sharpe": 0.1,
                "max_drawdown_abs": 0.35,
            },
            "primary_endpoint": "net_sharpe",
            "test_count": 1,
            "adjustment": "NONE",
            "release_at": ISSUED,
            "release_fields": ["decision", "evidence_class"]
            if release_fields is None
            else release_fields,
            "reporting_rule": "approved aggregates",
            "frozen_at": frozen_at,
        }
    )
    manager.preregister_cohort(cohort)
    strategy = layout[ZoneId.ZONE_A].root / "strategy.py"
    strategy.write_text(STRATEGY, encoding="utf-8")
    key, human = shared_keys or (Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate())
    data = anchor_data(key, human)
    if producer_key:
        public = provision_handoff_key(b_paths)
        digest = hashlib.sha256(base64.b64decode(public)).hexdigest()
        data["zone_b_handoff_keys"] = [{"key_id": f"zbh-{digest[:16]}", "public_key_b64": public}]
    anchors = write_anchors(root / "anchors.yaml", data)
    case = Case(root, layout, a, b, manager, card, cohort, strategy, anchors, key, human, policy)
    _record_stage3(case, pending_id, **(stage3 or {}))
    return case


def _record_stage3(
    case: Case,
    pending_id: str,
    *,
    run: dict[str, Any] | None = None,
    verdict: dict[str, Any] | None = None,
    trial: dict[str, Any] | None = None,
    metrics: dict[str, Any] | None = None,
    has_trial: bool = True,
    has_pending: bool = True,
    family_orphan: bool = False,
) -> None:
    card = case.card
    identity = {
        "card_id": CARD_ID,
        "card_version": card.version,
        "root_id": card.root_id,
        "campaign_id": card.campaign_id,
    }
    spec = compute_spec_hash(card)
    case.a.insert_record(
        "runs",
        {
            **identity,
            "run_id": "is-run",
            "attempt": 1,
            "stage": 3,
            "spec_hash": spec,
            "code_hash": hashlib.sha256(case.strategy.read_bytes()).hexdigest(),
            "execution_status": "VALID",
            "seed": 473,
            "data_manifest_id": "synthetic-manifest",
            **(run or {}),
        },
    )
    case.a.insert_record(
        "verdicts",
        {
            **identity,
            "verdict_id": "is-verdict",
            "run_id": "is-run",
            "stage": 3,
            "execution_status": "VALID",
            "evidence_status": "SUPPORTED_IN_SCOPE",
            "decision": "ADVANCE",
            "payload_json": {
                "metrics": METRICS if metrics is None else metrics,
                "uncertainty": {"short_sample": False},
            },
            **(verdict or {}),
        },
    )
    if has_trial:
        case.a.insert_record(
            "trials",
            {
                **identity,
                "trial_id": "one-trial",
                "run_id": "is-run",
                "N_raw": 5,
                "N_unique": 4,
                "N_hypothesis": 2,
                **(trial or {}),
            },
        )
    if family_orphan:
        case.a.insert_record(
            "trials",
            {
                **identity,
                "trial_id": "orphan-trial",
                "run_id": None,
                "N_raw": 1,
                "N_unique": 1,
                "N_hypothesis": 1,
            },
        )
    if has_pending:
        append_card_event(
            case.a,
            card,
            event_type="FREEZE_PENDING",
            key=pending_id,
            at=PENDING,
            payload={"card_id": CARD_ID, "card_version": card.version, "verdict_id": "is-verdict"},
        )


@pytest.fixture
def case(tmp_path_factory: pytest.TempPathFactory) -> Case:
    return make_case(tmp_path_factory.mktemp("freeze-workspace"))


def test_freeze_requires_human_approver_and_locks_13_items(case: Case) -> None:
    bundle = case.approve()
    assert len(bundle_plain(bundle)) == 17
    assert bundle.frozen_at_utc == FROZEN
    assert bundle.approved_by_human == APPROVER
    assert bundle.seed_and_env["is_seed"] == 473
    assert bundle.thresholds == case.cohort.criteria
    assert bundle.family_and_trials["trials"]["trial_ids"] == ("one-trial",)
    assert bundle.costs_and_fill_policy["unavailable_metadata"] == (
        "venue_fee_tier",
        "funding_source",
        "tick_size_source",
    )
    for name in bundle.costs_and_fill_policy["unavailable_metadata"]:
        assert bundle.costs_and_fill_policy[name] == "UNAVAILABLE"
    assert bundle.costs_and_fill_policy["primary"]["round_trip_fee_bp"] == 10.0
    assert bundle.costs_and_fill_policy["primary"]["round_trip_slippage_ticks"] == 2.0


def test_snapshot_base_class_mutation_blocked(case: Case) -> None:
    bundle = case.approve()
    digest = bundle_digest(bundle)
    with pytest.raises(TypeError):
        dict.clear(cast(dict[str, Any], bundle.thresholds))
    with pytest.raises(TypeError):
        dict.__setitem__(cast(dict[str, Any], bundle.thresholds), "x", 5)
    with pytest.raises(TypeError):
        list.append(cast(list[str], bundle.universe), "x")
    with pytest.raises(TypeError):
        bundle.family_and_trials["trials"]["N_raw"] = 999
    with pytest.raises(FrozenInstanceError):
        bundle.thresholds = {}  # type: ignore[misc]
    external = {"nested": {"x": [1]}}
    copy = replace(bundle, thresholds=external)
    new_digest = bundle_digest(copy)
    external["nested"]["x"].append(2)
    assert bundle_digest(bundle) == digest
    assert bundle_digest(copy) == new_digest


def test_freeze_rejects_unregistered_key_signature(case: Case) -> None:
    auth = sign_freeze_authorization(case.request(), Ed25519PrivateKey.generate(), APPROVER)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.approve(auth)
    assert exc.value.code == "F_AUTH_SIGNATURE"
    assert case.state() == before


@pytest.mark.parametrize("approver", ["human:someone-else", "", "LLM", "AI"])
def test_freeze_rejects_unregistered_approver_id(case: Case, approver: str) -> None:
    auth = sign_freeze_authorization(case.request(approver=approver), case.human, approver)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.approve(auth)
    assert exc.value.code == "F_AUTH_APPROVER"
    assert case.state() == before


def test_freeze_rejects_authorization_for_other_snapshot(case: Case) -> None:
    # Change only the approved threshold snapshot and recompute its commitments.
    legitimate = case.approve()
    other_root = case.root / "other"
    other_root.mkdir()
    other = make_case(other_root, shared_keys=(case.key, case.human))
    request = other.request()
    altered = replace(legitimate, thresholds={**legitimate.thresholds, "min_net_calmar": 12.5})
    unsealed = bundle_plain(altered)
    del unsealed["approved_by_human"], unsealed["frozen_at_utc"]
    request.update(
        bundle_digest=bundle_digest(altered), snapshot_digest=canonical_json_hash(unsealed)
    )
    before = other.state()
    with pytest.raises(FreezeApprovalError) as exc:
        other.approve(sign_freeze_authorization(request, other.human, APPROVER))
    assert exc.value.code == "F_AUTH_BINDING"
    assert other.state() == before


def test_freeze_second_approval_rejected(case: Case) -> None:
    auth = sign_freeze_authorization(case.request(), case.human, APPROVER)
    case.approve(auth)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.approve(auth)
    assert exc.value.code == "F_ALREADY_FROZEN"
    assert case.state() == before


def test_consumption_rejects_duplicate_frozen_records(case: Case) -> None:
    bundle = case.approve()
    append_card_event(
        case.a, case.card, event_type="FROZEN", key="duplicate", at=APPROVED, payload=case.record()
    )
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle)
    assert exc.value.code == "F_FROZEN_NOT_UNIQUE"
    assert case.state() == before


def _copy_sole_freeze(case: Case, record: dict[str, Any]) -> None:
    assert not case.a.query_events(filters={"event_type": "FROZEN"})
    append_card_event(
        case.a,
        case.card,
        event_type="FROZEN",
        key=f"own_freeze:{CARD_ID}:1",
        actor="own.freeze_workflow",
        at=APPROVED,
        payload=record,
    )
    assert len(case.a.query_events(filters={"event_type": "FROZEN"})) == 1


def test_sole_frozen_record_copied_from_other_ledger_rejected(tmp_path: Path) -> None:
    source = make_case(tmp_path / "source", stage3={"metrics": {**METRICS, "net_sharpe": 1.3}})
    bundle = source.approve()
    metrics = {**METRICS, "net_sharpe": 777.0, "sharpe": 777.0}
    target = make_case(
        tmp_path / "target", stage3={"metrics": metrics}, shared_keys=(source.key, source.human)
    )

    record = source.record()
    # Reproduce the old sibling field and recompute the digest from the copied bundle.
    # Keep the actual signed authorization unchanged so only the ledger-backed IS identity differs.
    record["is_evidence"] = {"metrics": {"net_sharpe": 777.0}}
    record["bundle_digest"] = canonical_json_hash(record["bundle"])
    assert record["bundle_digest"] == bundle_digest(bundle)
    signed = record["authorization"]["payload"]["is_evidence"]
    current = target.request()["is_evidence"]
    assert {key for key in signed if signed[key] != current[key]} == {"metrics_digest"}
    _copy_sole_freeze(target, record)
    before = target.state()
    with pytest.raises(FreezeApprovalError) as exc:
        target.finalize(bundle, source.handoff())
        target.report(bundle)
    assert exc.value.code == "F_IS_DRIFT"
    assert target.state() == before


def test_copied_frozen_record_with_another_pending_id_rejected(case: Case) -> None:
    bundle = case.approve()
    target = make_case(
        case.root / "other", pending_id="different-pending", shared_keys=(case.key, case.human)
    )
    _copy_sole_freeze(target, case.record())
    before = target.state()
    with pytest.raises(FreezeApprovalError) as exc:
        target.finalize(bundle, case.handoff())
    assert exc.value.code == "F_IS_DRIFT"
    assert target.state() == before


IS_IDENTITY_VARIANTS = {
    "card_id": "other-card",
    "card_version": 2,
    "root_id": "other-root",
    "campaign_id": "other-campaign",
    "pending_event_id": "other-pending",
    "verdict_id": "other-verdict",
    "run_id": "other-run",
    "attempt": 2,
    "stage": 2,
    "spec_hash": "a" * 64,
    "code_hash": "b" * 64,
    "data_manifest_id": "other-manifest",
    "seed": 474,
    "metrics_digest": "c" * 64,
    "uncertainty_digest": "d" * 64,
    "trials.trial_ids": ["other-trial"],
    "trials.N_raw": 6,
    "trials.N_unique": 3,
    "trials.N_hypothesis": 1,
    "trials.family_N_raw": 7,
    "trials.family_N_unique": 5,
    "trials.family_N_hypothesis": 3,
}


@pytest.mark.parametrize("field", IS_IDENTITY_VARIANTS)
def test_each_signed_is_identity_field_is_checked_against_the_ledger(
    case: Case,
    field: str,
) -> None:
    bundle = case.approve()
    target = make_case(case.root / "other", shared_keys=(case.key, case.human))
    record = case.record()
    request = record["authorization"]["payload"]
    identity = request["is_evidence"]
    baseline = target.request()["is_evidence"]
    assert identity == baseline
    assert IS_IDENTITY_VARIANTS.keys() == {
        *(key for key in baseline if key != "trials"),
        *(f"trials.{key}" for key in baseline["trials"]),
    }
    path = field.split(".")
    if len(path) == 1:
        identity[field] = IS_IDENTITY_VARIANTS[field]
    else:
        identity[path[0]][path[1]] = IS_IDENTITY_VARIANTS[field]
    assert identity != baseline
    record["authorization"] = sign_freeze_authorization(request, case.human, APPROVER).envelope()
    _copy_sole_freeze(target, record)
    handoff = target.handoff()  # Bind the handoff to the re-signed authorization.
    before = target.state()
    with pytest.raises(FreezeApprovalError) as exc:
        target.finalize(bundle, handoff)
    assert exc.value.code == "F_IS_DRIFT"
    assert target.state() == before


def test_signed_top_level_pending_id_is_checked_independently(case: Case) -> None:
    bundle = case.approve()
    target = make_case(case.root / "other", shared_keys=(case.key, case.human))
    record = case.record()
    request = record["authorization"]["payload"]
    assert request["is_evidence"] == target.request()["is_evidence"]
    request["pending_event_id"] = "other-pending"
    record["authorization"] = sign_freeze_authorization(request, case.human, APPROVER).envelope()
    _copy_sole_freeze(target, record)
    before = target.state()
    with pytest.raises(FreezeApprovalError) as exc:
        target.finalize(bundle)
    assert exc.value.code == "F_IS_DRIFT"
    assert target.state() == before


def test_freeze_rejects_signature_after_cohort_frozen_at(case: Case) -> None:
    auth = sign_freeze_authorization(case.request(signed_at=APPROVED), case.human, APPROVER)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.approve(auth)
    assert exc.value.code == "F_CHRONO"
    assert case.state() == before


@pytest.mark.parametrize("proof", ["later", "absent"])
def test_freeze_takes_cohort_registration_time_from_the_ledger_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proof: str
) -> None:
    insert = AppendOnlyLedger.insert_record

    def claim_early(ledger: AppendOnlyLedger, table: str, row: Any, **kwargs: Any) -> int:
        if table == "cohorts":
            row = {**row, "created_at_utc": "2034-12-01T00:00:00Z"}  # before SIGNED
            if proof == "absent":
                kwargs = {}
        return insert(ledger, table, row, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AppendOnlyLedger, "insert_record", claim_early)
        patch.setattr(ledger_module, "_utc_now", lambda: "2034-12-26T00:00:00Z")  # after SIGNED
        case = make_case(tmp_path)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.approve()
    assert exc.value.code == "F_CHRONO"
    assert case.state() == before


def test_prospective_cohort_freeze_at_window_start_rejected(tmp_path: Path) -> None:
    case = make_case(tmp_path, exposed=False, frozen_at=START)
    case.at = START
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.approve()
    assert exc.value.code == "F_CHRONO_PROSPECTIVE"
    assert not case.a.query_events(filters={"event_type": "FROZEN"})
    assert case.state() == before


@pytest.mark.parametrize("at", [START, "2035-01-11T00:00:00Z"])
def test_prospective_cohort_mid_window_freeze_rejected(tmp_path: Path, at: str) -> None:
    case = make_case(tmp_path, exposed=False)
    case.at = at
    assert case.request()["signed_at_utc"] == SIGNED
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.approve()
    assert exc.value.code == "F_CHRONO_PROSPECTIVE"
    assert case.state() == before


def test_historical_cohort_with_independent_handoff_rejected(case: Case) -> None:
    bundle = case.approve()
    handoff = case.handoff(evidence_class="INDEPENDENT_OOS", released_projection={})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle, handoff)
    assert exc.value.code == "F_CLASS_CONTRADICTION"
    assert case.state() == before


def _ill_timed(case: Case, at: str) -> dict[str, Any]:
    chronology = case.handoff()["payload"]["chronology"]
    chronology["evaluated_at_utc"] = at
    return case.handoff(chronology=chronology)


def test_evaluation_before_freeze_rejected(case: Case) -> None:
    bundle = case.approve()
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle, _ill_timed(case, FROZEN))
    assert exc.value.code == "F_CHRONO_OUTCOME"
    assert case.state() == before


def test_evaluation_equal_to_freeze_rejected(case: Case) -> None:
    bundle = case.approve()
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle, _ill_timed(case, APPROVED))
    assert exc.value.code == "F_CHRONO_OUTCOME"
    assert case.state() == before


def test_second_outcome_with_other_handoff_rejected(case: Case) -> None:
    bundle = case.ready()
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle, case.handoff(zone_b_commitment="b" * 64))
    assert exc.value.code == "F_OUTCOME_CONFLICT"
    assert case.state() == before


def test_wrong_ledger_role_refused(case: Case) -> None:
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        FreezeWorkflow(case.b, case.manager, trust_anchors_path=case.anchors)
    assert exc.value.code == "F_ZONE"
    assert case.state() == before


def test_sign_cli_rejects_noninteractive_input(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        freeze._sign_request(
            case.root / "request.json", case.root / "key.pem", case.root / "signed.json"
        )
    assert exc.value.code == "F_CLI_TTY"
    assert case.state() == before


def test_sign_cli_rejects_key_inside_repository(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        freeze._sign_request(
            case.root / "request.json", ROOT / "key.pem", case.root / "signed.json"
        )
    assert exc.value.code == "F_CLI_KEY_PATH"
    assert case.state() == before


def test_sign_cli_rejects_unencrypted_key(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    key = case.root / "key.pem"
    key.write_bytes(case.human.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        freeze._sign_request(case.root / "request.json", key, case.root / "signed.json")
    assert exc.value.code == "F_CLI_KEY_ENCRYPTION"
    assert case.state() == before


def test_freeze_requires_single_pending_record(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"has_pending": False})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_PENDING"
    assert case.state() == before


def test_freeze_rejects_failing_is_verdict(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"verdict": {"decision": "REJECT"}})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_IS_VERDICT"
    assert case.state() == before


def test_freeze_rejects_run_not_bound_to_code(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"run": {"code_hash": "0" * 64}})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_IS_RUN"
    assert case.state() == before


def test_freeze_rejects_run_id_mismatch(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"verdict": {"run_id": "missing-is-run"}})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_IS_RUN"
    assert case.state() == before


def test_freeze_rejects_stage2_run_with_stage3_verdict(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"run": {"stage": 2}})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_IS_STAGE"
    assert case.state() == before


@pytest.mark.parametrize("scope_version", ["missing", None, 2])
def test_freeze_rejects_cohort_of_another_card_version(
    tmp_path: Path, scope_version: int | None | Literal["missing"]
) -> None:
    case = make_case(tmp_path, scope_version=scope_version)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_COHORT_CARD"
    assert case.state() == before


@pytest.mark.parametrize("campaign", ["crypto_c1", "CR_EVRL_LITE_C1"])
@pytest.mark.parametrize("bounds", ["evaluation_window", "evidence_scope"])
def test_freeze_rejects_window_before_the_oos_start(case: Case, bounds: str, campaign: str) -> None:
    card = case.card.model_copy(update={"campaign_id": campaign})
    changed = {**getattr(case.cohort, bounds), "start_utc": "2024-12-31T23:59:59Z"}
    with pytest.raises(FreezeApprovalError) as exc:
        require_oos_cohort(card, case.cohort.model_copy(update={bounds: changed}))
    assert exc.value.code == "F_WINDOW_NOT_OOS"
    opening = {**changed, "start_utc": "2025-01-01T00:00:00Z"}
    require_oos_cohort(card, case.cohort.model_copy(update={bounds: opening}))


@pytest.mark.parametrize(
    "value", ["2025-03-01T00:00:00", "2025-03-01", "2025-03-01T09:00:00+09:00"]
)
@pytest.mark.parametrize(
    "field", ["start_utc", "end_utc", "evaluation_at", "frozen_at", "release_at"]
)
def test_freeze_rejects_a_time_that_registration_would_refuse(
    case: Case, field: str, value: str
) -> None:
    from evaluation.zone_b.trusted_runner import parse_utc

    with pytest.raises(PolicyViolationError):
        parse_utc(value, field)
    window = case.cohort.evaluation_window
    changed = {"evaluation_window": {**window, field: value}} if field in window else {field: value}
    with pytest.raises(FreezeApprovalError) as exc:
        require_oos_cohort(case.card, case.cohort.model_copy(update=changed))
    assert exc.value.code == "F_NOT_UTC"


def test_freeze_rejects_missing_trials(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"has_trial": False})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_TRIALS_MISSING"
    assert case.state() == before


def test_freeze_rejects_unattributable_trial_row(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"trial": {"card_version": 2}})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_TRIALS_UNATTRIBUTABLE"
    assert case.state() == before


def test_freeze_rejects_unattributable_family_trial(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"family_orphan": True})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_TRIALS_UNATTRIBUTABLE"
    assert case.state() == before


def test_freeze_rejects_missing_is_metrics(tmp_path: Path) -> None:
    case = make_case(
        tmp_path,
        stage3={"metrics": {key: value for key, value in METRICS.items() if key != "sharpe"}},
    )
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_IS_METRICS"
    assert case.state() == before


def test_cost_missing_primary_fee_rejected(case: Case) -> None:
    costs = plain(case.approve().costs_and_fill_policy)
    del costs["primary"]["round_trip_fee_bp"]
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        validate_cost_policy(costs)
    assert exc.value.code == "F_COST_MISSING"
    assert case.state() == before


def test_cost_primary_scenario_swapped_rejected(case: Case) -> None:
    costs = plain(case.approve().costs_and_fill_policy)
    costs["primary"]["scenario"] = "perp:stress/base"
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        validate_cost_policy(costs)
    assert exc.value.code == "F_COST_PRIMARY"
    assert case.state() == before


def test_cost_zero_fee_order_type_rejected(case: Case) -> None:
    costs = plain(case.approve().costs_and_fill_policy)
    costs["order_type"] = "0% fee"
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        validate_cost_policy(costs)
    assert exc.value.code == "F_COST_TERM_UNRECOGNIZED"
    assert case.state() == before


def test_cost_zero_fee_as_primary_rejected(case: Case) -> None:
    costs = plain(case.approve().costs_and_fill_policy)
    costs["primary"]["scenario"] = "perp:base/base"
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        validate_cost_policy(costs)
    assert exc.value.code == "F_COST_ZERO_PRIMARY"
    assert case.state() == before


def test_cost_maker_without_capability_rejected(case: Case) -> None:
    costs = plain(case.approve().costs_and_fill_policy)
    costs["execution_mode"] = "maker"
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        validate_cost_policy(costs)
    assert exc.value.code == "F_COST_CAPABILITY"
    assert case.state() == before


def rejected(case: Case, status: str = "INCONCLUSIVE") -> dict[str, Any]:
    return case.handoff(
        evidence_status=status,
        decision="REJECT",
        effective_disposition="REJECTED",
        reason_codes=["ECONOMIC_THRESHOLD_NOT_MET"],
        released_projection={"decision": "REJECT", "evidence_class": "HISTORICAL_PASS"},
    )


def test_report_rejects_forged_ready_event_with_authentic_release(case: Case) -> None:
    bundle = case.approve()
    handoff = rejected(case)
    payload = {
        "card_id": CARD_ID,
        "card_version": case.card.version,
        "cohort_id": COHORT_ID,
        "bundle_digest": bundle_digest(bundle),
        "from_state": "FROZEN",
        "via_state": "OOS_EVALUATED",
        "to_state": "LIVE_PILOT_READY",
        "decision": "REJECT",
        "evidence_status": "INCONCLUSIVE",
        "evidence_class": "HISTORICAL_PASS",
        "reason": ["ECONOMIC_THRESHOLD_NOT_MET"],
        "handoff": handoff,
        "handoff_digest": canonical_json_hash(handoff),
    }
    append_card_event(
        case.a,
        case.card,
        event_type=OUTCOME_EVENT_TYPE,
        key=outcome_key(case.card),
        at=FINALIZED,
        payload=payload,
    )
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_OUTCOME"
    assert case.state() == before


def test_report_rejects_actual_rejected_outcome(case: Case) -> None:
    bundle = case.approve()
    assert case.finalize(bundle, rejected(case)) is OwnLifecycleState.REJECTED
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_OUTCOME_NOT_READY"
    assert case.state() == before


@pytest.mark.parametrize(
    "field, value",
    [
        ("version", 2),
        ("root_id", "different-root"),
        ("parents", ["different-parent"]),
        ("cycle_id", "different-cycle"),
        ("campaign_id", "different-campaign"),
        ("context_snapshot_id", "different-context"),
        ("model_manifest_id", "different-model"),
        ("sample_id", "different-sample"),
        ("slot", 3),
    ],
)
def test_report_rejects_card_version_change(case: Case, field: str, value: Any) -> None:
    bundle = case.ready()
    modified = case.card.model_copy(update={field: value})
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle, card=modified)
    assert exc.value.code == "R_CARD_IDENTITY"
    assert exc.value.field == field
    assert case.state() == before


def test_report_rejects_extra_input_field(case: Case) -> None:
    bundle = case.ready()
    inputs = cast(CandidateReportInputs, {**INPUTS.model_dump(), "raw_bars": ["CANARY"]})
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle, inputs=inputs)
    assert exc.value.code == "R_SCHEMA"
    assert exc.value.field == "raw_bars"
    assert case.state() == before


def test_report_rejects_numeric_metric_from_caller(case: Case) -> None:
    bundle = case.ready()
    inputs = cast(CandidateReportInputs, {**INPUTS.model_dump(), "sharpe": 777.0})
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle, inputs=inputs)
    assert exc.value.code == "R_SCHEMA"
    assert exc.value.field == "sharpe"
    assert case.state() == before


def test_missing_required_report_field_raises_schema_error(case: Case) -> None:
    bundle = case.ready()
    data = INPUTS.model_dump()
    del data["known_limitations"]
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle, inputs=cast(CandidateReportInputs, data))
    assert exc.value.code == "R_SCHEMA"
    assert exc.value.field == "known_limitations"
    assert case.state() == before


def test_report_rejects_modified_template(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = case.ready()
    modified = case.root / "template.j2"
    modified.write_text(
        reporting.TEMPLATE_PATH.read_text(encoding="utf-8") + "\n", encoding="utf-8"
    )
    monkeypatch.setattr(reporting, "TEMPLATE_PATH", modified)
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_TEMPLATE"
    assert case.state() == before


def test_report_rejects_duplicate_heading_render(case: Case) -> None:
    path = case.report(case.ready())
    markdown = path.read_text(encoding="utf-8")
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        check_rendering(markdown + "\n## performance_index_metrics\n", "HISTORICAL_PASS")
    assert exc.value.code == "R_RENDER"
    assert case.state() == before


@pytest.mark.parametrize(
    "banner",
    [
        f"<!-- {HISTORICAL_BANNER} -->",
        "HISTORICAL_PASS (INDEPENDENT_OOS)",
        f"{HISTORICAL_BANNER}\n{HISTORICAL_BANNER}",
        f"{HISTORICAL_BANNER}\nINDEPENDENT_OOS passed",
    ],
)
def test_report_rejects_hidden_banner_render(case: Case, banner: str) -> None:
    path = case.report(case.ready())
    markdown = path.read_text(encoding="utf-8").replace(HISTORICAL_BANNER, banner)
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        check_rendering(markdown, "HISTORICAL_PASS")
    assert exc.value.code == "R_RENDER"
    assert case.state() == before


@pytest.mark.parametrize("existing", ["report.md", "report.json"])
def test_report_refuses_to_clobber_existing_path(
    case: Case, existing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = case.ready()
    target = case.root / existing
    target.write_text("preexisting", encoding="utf-8")

    def unexpected_staging(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("Existing destinations must be rejected before staging")

    monkeypatch.setattr(reporting, "NamedTemporaryFile", unexpected_staging)
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_PATH_EXISTS"
    assert case.state() == before
    assert target.read_text(encoding="utf-8") == "preexisting"


def test_report_resume_detects_tampered_published_file(case: Case) -> None:
    bundle = case.ready()
    path = case.report(bundle)
    path.write_text("tampered", encoding="utf-8")
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle, name="other.md")
    assert exc.value.code == "R_PUBLISHED_TAMPERED"
    assert case.state() == before


def test_zone_a_paths_never_open_zone_b_ledger(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ZoneAccessDeniedError):
        assert_zone_boundary(ZoneId.ZONE_A, case.b.db_path, case.layout)
    original = sqlite3.connect

    def guarded(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        assert Path(database).resolve() != case.b.db_path
        return cast(sqlite3.Connection, original(database, *args, **kwargs))

    monkeypatch.setattr(sqlite3, "connect", guarded)
    assert case.report(case.ready()).is_file()


def test_verified_empty_projection_finalizes_with_governance_fields(case: Case) -> None:
    bundle = case.approve()
    assert (
        case.finalize(bundle, case.handoff(released_projection={}))
        is OwnLifecycleState.LIVE_PILOT_READY
    )
    path = case.report(bundle)
    data = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    assert (
        data["sections"]["is_and_oos_results_with_evidence_class"]["oos"]["released_projection"]
        == {}
    )


def test_narrow_release_decision_only_disposition_from_handoff(case: Case) -> None:
    bundle = case.approve()
    projection = {"decision": "ADVANCE"}
    handoff = case.handoff(released_projection=projection)
    assert case.finalize(bundle, handoff) is OwnLifecycleState.LIVE_PILOT_READY
    data = json.loads(case.report(bundle).with_suffix(".json").read_text(encoding="utf-8"))
    outcome = data["sections"]["is_and_oos_results_with_evidence_class"]["oos"]
    assert outcome["released_projection"] == projection
    assert outcome["evidence_class"] == "HISTORICAL_PASS"


def test_historical_report_has_fixed_visible_banner(tmp_path: Path) -> None:
    case = make_case(tmp_path, exposed="UNKNOWN")
    case.at = "2035-01-31T12:00:00Z"
    path = case.report(case.ready())
    assert path.read_text(encoding="utf-8").splitlines()[:3] == [
        "# Candidate Report",
        "Evidence class: HISTORICAL_PASS",
        HISTORICAL_BANNER,
    ]


def test_candidate_report_contains_all_required_sections_and_historical_pass_banner(
    case: Case,
) -> None:
    path = case.report(case.ready())
    markdown = path.read_text(encoding="utf-8")
    data = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    assert tuple(data["sections"]) == REQUIRED_REPORT_FIELDS
    for name, section in data["sections"].items():
        assert f"## {name}\n\n" in markdown
        assert json.dumps(section, ensure_ascii=False, indent=2) in markdown
    assert data["header"]["warning"] == HISTORICAL_BANNER
    assert data["manifest"]["seed"] == 473
    assert data["manifest"]["data_manifest_id"] == "synthetic-manifest"
    assert data["manifest"]["oos_seed"] == "UNKNOWN"
    results = data["sections"]["is_and_oos_results_with_evidence_class"]
    assert results["is_metrics"] == METRICS
    assert results["trials"]["family_N_raw"] == 5
    assert results["oos"]["released_projection"] == {
        "decision": "ADVANCE",
        "evidence_class": "HISTORICAL_PASS",
    }
    assert data["sections"]["reproduction_and_parity"]["parity"] == "NONE (parity not run)"
    assert (
        data["sections"]["yearly_and_stress_episode_table"]["stress_episodes"]["2022-11"] == -0.05
    )


def test_concurrent_publication_single_pair(case: Case) -> None:
    bundle = case.ready()
    barrier = Barrier(2)

    def publish(name: str) -> Path:
        barrier.wait(timeout=10)
        return case.report(bundle, name=name)

    with ThreadPoolExecutor(max_workers=2) as pool:
        paths = list(pool.map(publish, ["a.md", "b.md"]))
    assert paths[0] == paths[1]
    assert list(case.root.glob("*.md")) == paths[:1]
    assert {path.name for path in case.root.glob("*.json")} == {paths[0].with_suffix(".json").name}
    for event in ("REPORTED", "NEXT_RESEARCH"):
        assert len(case.a.query_events(filters={"event_type": event})) == 1


def test_resume_after_next_research_failure(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = case.ready()
    original = AppendOnlyLedger.append_event

    def fail_next(ledger: AppendOnlyLedger, event: LedgerEvent) -> str:
        if event.event_type == "NEXT_RESEARCH":
            raise OSError("interrupted")
        return original(ledger, event)

    with monkeypatch.context() as patch:
        patch.setattr(AppendOnlyLedger, "append_event", fail_next)
        with pytest.raises(OSError, match="interrupted"):
            case.report(bundle)
    assert len(case.a.query_events(filters={"event_type": "REPORTED"})) == 1
    assert not case.a.query_events(filters={"event_type": "NEXT_RESEARCH"})
    before = sorted(case.root.iterdir())
    assert case.report(bundle, name="other.md") == case.root / "report.md"
    assert sorted(case.root.iterdir()) == before
    assert len(case.a.query_events(filters={"event_type": "NEXT_RESEARCH"})) == 1


def test_progressing_clock_full_lifecycle_to_next_research(case: Case) -> None:
    bundle = case.ready()
    case.report(bundle)
    rows = [
        case.a.query_events(filters={"event_type": event})[0]
        for event in ("FREEZE_PENDING", "FROZEN", OUTCOME_EVENT_TYPE, "REPORTED", "NEXT_RESEARCH")
    ]
    assert [row["event_timestamp_utc"] for row in rows] == [
        PENDING,
        APPROVED,
        FINALIZED,
        REPORTED,
        REPORTED,
    ]


@pytest.mark.parametrize("status", ["INCONCLUSIVE", "REFUTED_IN_SCOPE"])
def test_rejected_outcome_preserves_inconclusive_vs_refuted(case: Case, status: str) -> None:
    bundle = case.approve()
    assert case.finalize(bundle, rejected(case, status)) is OwnLifecycleState.REJECTED
    payload = ledger_payload(case.a.query_events(filters={"event_type": OUTCOME_EVENT_TYPE})[0])
    assert payload["evidence_status"] == status
    assert payload["decision"] == "REJECT"
    assert payload["reason"] == ["ECONOMIC_THRESHOLD_NOT_MET"]


def test_no_shadow_live_export_states_reachable(case: Case) -> None:
    case.report(case.ready())
    assert [row["event_type"] for row in case.a.query_events()] == [
        "FREEZE_PENDING",
        "FROZEN",
        OUTCOME_EVENT_TYPE,
        "REPORTED",
        "NEXT_RESEARCH",
    ]


def test_lifecycle_terminates_at_reported_next_research_without_shadow_or_export(
    case: Case,
) -> None:
    bundle = case.ready()
    path = case.report(bundle)
    assert case.report(bundle, name="retry.md") == path
    assert not (case.root / "retry.md").exists()
    assert [row["event_type"] for row in case.a.query_events()][-2:] == [
        "REPORTED",
        "NEXT_RESEARCH",
    ]


def test_zone_a_rejects_zone_b_input_and_output_paths(case: Case) -> None:
    ready = case.ready()
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        build_candidate_report(
            zone_a_ledger=case.a,
            card=case.card,
            frozen_bundle=ready,
            report_inputs=INPUTS,
            parity_report=None,
            trust_anchors_path=case.anchors,
            out_md_path=case.layout[ZoneId.ZONE_B].root / "report.md",
            clock=lambda: utc_time(REPORTED),
        )
    assert exc.value.code == "F_ZONE"
    assert case.state() == before


def test_consumer_without_frozen_record(case: Case) -> None:
    bundle = case.approve()
    unrelated = replace(bundle, thresholds={"unrelated": 1})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(unrelated)
    assert exc.value.code == "F_FROZEN_NOT_UNIQUE"
    assert case.state() == before


def test_consumer_rejects_handoff_bound_to_another_card(case: Case) -> None:
    bundle = case.approve()
    other = case.handoff(card_identity_digest="0" * 64)
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle, other)
    assert exc.value.code == "F_AUTH_BINDING"
    assert case.state() == before


def test_consumer_rejects_tampered_stored_bundle(case: Case) -> None:
    bundle = case.approve()
    other_root = case.root / "other"
    other_root.mkdir()
    other = make_case(other_root, shared_keys=(case.key, case.human))
    record = case.record()
    record["bundle"]["thresholds"]["min_net_calmar"] = 999
    append_card_event(
        other.a,
        other.card,
        event_type="FROZEN",
        key=f"own_freeze:{CARD_ID}:1",
        at=APPROVED,
        payload=record,
    )
    before = other.state()
    with pytest.raises(FreezeApprovalError) as exc:
        other.finalize(bundle, case.handoff())
    assert exc.value.code == "F_AUTH_BINDING"
    assert other.state() == before


def test_consumer_rejects_malformed_frozen_record(case: Case) -> None:
    bundle = case.approve()
    other_root = case.root / "other"
    other_root.mkdir()
    other = make_case(other_root, shared_keys=(case.key, case.human))
    record = case.record()
    del record["authorization"]
    append_card_event(
        other.a,
        other.card,
        event_type="FROZEN",
        key=f"own_freeze:{CARD_ID}:1",
        at=APPROVED,
        payload=record,
    )
    before = other.state()
    with pytest.raises(FreezeApprovalError) as exc:
        other.finalize(bundle, case.handoff())
    assert exc.value.code == "F_AUTH_BINDING"
    assert other.state() == before


def test_request_rejects_unlocked_policy(case: Case) -> None:
    case.cohort = case.cohort.model_copy(update={"purpose": "modified"})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_AUTH_BINDING"
    assert case.state() == before


def test_freeze_refuses_malformed_signed_payload(case: Case) -> None:
    request = case.request()
    request["nonce"] = "invalid"
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.approve(sign_freeze_authorization(request, case.human, APPROVER))
    assert exc.value.code == "F_AUTH_BINDING"
    assert case.state() == before


def test_sign_cli_refuses_malformed_request(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.hazmat.primitives.serialization import (
        BestAvailableEncryption,
        Encoding,
        PrivateFormat,
    )

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(freeze, "getpass", lambda _prompt: "test-only")
    key = case.root / "key.pem"
    key.write_bytes(
        case.human.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(b"test-only")
        )
    )
    request = case.root / "request.json"
    request.write_text(json.dumps({"approver_id": APPROVER}), encoding="utf-8")
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        freeze._sign_request(request, key, case.root / "signed.json")
    assert exc.value.code == "F_AUTH_BINDING"
    assert case.state() == before


def test_report_refuses_file_created_after_initial_check(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    bundle = case.ready()
    target = case.root / "report.json"
    original = os.open

    def concurrent_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if path == target:
            target.write_text("concurrent file", encoding="utf-8")
        return original(path, flags, *args, **kwargs)

    before = case.a.query_events(), case.b.query_events()
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", concurrent_open)
        with pytest.raises(SchemaValidationError) as exc:
            case.report(bundle)
    assert exc.value.code == "R_PATH_EXISTS"
    assert (case.a.query_events(), case.b.query_events()) == before
    assert target.read_text(encoding="utf-8") == "concurrent file"
    assert not (case.root / "report.md").exists()
    assert list(case.root.glob(".own-report-*")) == []


def test_report_rejects_invalid_jinja(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = case.ready()
    modified = case.root / "template.j2"
    invalid = b"{% if %}"
    modified.write_bytes(invalid)
    monkeypatch.setattr(reporting, "TEMPLATE_PATH", modified)
    monkeypatch.setattr(reporting, "TEMPLATE_SHA256", hashlib.sha256(invalid).hexdigest())
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_TEMPLATE"
    assert case.state() == before


@pytest.mark.parametrize(
    "entry",
    ["scenario", "round_trip_fee_bp", "round_trip_slippage_ticks", "base", "execution_mode"],
)
def test_required_cost_values_cannot_be_unavailable(case: Case, entry: str) -> None:
    costs = plain(case.approve().costs_and_fill_policy)
    if entry == "base":
        del costs["base"]["scenario"]
    elif entry == "execution_mode":
        del costs[entry]
    else:
        del costs["primary"][entry]
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        validate_cost_policy(costs)
    assert exc.value.code == "F_COST_MISSING"
    assert case.state() == before


@pytest.mark.parametrize(
    "entry, value", [("round_trip_fee_bp", 11.0), ("round_trip_slippage_ticks", 3.0)]
)
def test_primary_cost_figures_cannot_be_substituted(case: Case, entry: str, value: float) -> None:
    costs = plain(case.approve().costs_and_fill_policy)
    costs["primary"][entry] = value
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        validate_cost_policy(costs)
    assert exc.value.code == "F_COST_PRIMARY"
    assert case.state() == before


def test_cost_zero_fee_fill_term_rejected(case: Case) -> None:
    costs = plain(case.approve().costs_and_fill_policy)
    costs["fill_policy"] = "0% fee"
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        validate_cost_policy(costs)
    assert exc.value.code == "F_COST_TERM_UNRECOGNIZED"
    assert case.state() == before


def test_competing_finalizations_commit_one_disposition(case: Case) -> None:
    bundle = case.approve()
    pass_ = case.handoff()
    deny = rejected(case)
    case.at = FINALIZED
    barrier = Barrier(2)

    def finish(handoff: dict[str, Any]) -> str:
        barrier.wait(timeout=10)
        try:
            return (
                case.workflow()
                .finalize_oos_and_mark_ready(frozen_bundle=bundle, handoff=handoff)
                .value
            )
        except FreezeApprovalError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(finish, (pass_, deny)))
    rows = case.a.query_events(filters={"event_type": OUTCOME_EVENT_TYPE})
    assert len(rows) == 1
    assert set(outcomes) == {ledger_payload(rows[0])["to_state"], "F_OUTCOME_CONFLICT"}


def test_consumption_rejects_duplicate_version_with_another_bundle(case: Case) -> None:
    bundle = case.approve()
    record = case.record()
    record["bundle_digest"] = "2" * 64
    append_card_event(
        case.a, case.card, event_type="FROZEN", key="duplicate-version", at=APPROVED, payload=record
    )
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle)
    assert exc.value.code == "F_FROZEN_NOT_UNIQUE"
    assert case.state() == before


def test_second_outcome_with_later_valid_handoff_conflicts(case: Case) -> None:
    bundle = case.ready()
    handoff = case.handoff(issued_at_utc="2035-02-03T12:00:00Z", zone_b_commitment="b" * 64)
    case.at = REPORTED
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.workflow().finalize_oos_and_mark_ready(frozen_bundle=bundle, handoff=handoff)
    assert exc.value.code == "F_OUTCOME_CONFLICT"
    assert case.state() == before


def test_report_refuses_beta_for_factor_absent_from_card(case: Case) -> None:
    bundle = case.ready()
    inputs = CandidateReportInputs.model_validate(
        {**INPUTS.model_dump(), "factor_betas": {"ETH": 0.5}}
    )
    assert case.card.primary_estimand["benchmark"] == "BTC"
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle, inputs=inputs)
    assert exc.value.code == "R_SCHEMA"
    assert exc.value.field == "factor_betas"
    assert case.state() == before


@pytest.mark.parametrize(
    ("metric", "value", "field"),
    [
        ("stress_episodes", [], "stress_episodes"),
        ("yearly_returns", {"FY24": 0.1}, "yearly_returns"),
        ("net_exposure", 0.9, "exposures_and_factor_betas"),
    ],
)
def test_report_refuses_invalid_recorded_metrics(
    tmp_path: Path,
    metric: str,
    value: Any,
    field: str,
) -> None:
    case = make_case(tmp_path, stage3={"metrics": {**METRICS, metric: value}})
    bundle = case.ready()
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_SCHEMA"
    assert exc.value.field == field
    assert case.state() == before


def test_report_refuses_two_outcomes_even_if_first_is_authentic(case: Case) -> None:
    bundle = case.ready()
    rows = case.a.query_events(filters={"event_type": OUTCOME_EVENT_TYPE})
    assert len(rows) == 1
    append_card_event(
        case.a,
        case.card,
        event_type=OUTCOME_EVENT_TYPE,
        key="duplicate-outcome",
        at=FINALIZED,
        payload=ledger_payload(rows[0]),
    )
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_OUTCOME_COUNT"
    assert case.state() == before


@pytest.mark.parametrize("change", ["authorization_digest", "released_field"])
def test_finalize_refuses_independently_mismatched_handoff_binding(case: Case, change: str) -> None:
    bundle = case.approve()
    if change == "authorization_digest":
        handoff = case.handoff(authorization_digest="b" * 64)
    else:
        assert "candidate_id" not in case.cohort.release_fields
        handoff = case.handoff(released_projection={"candidate_id": CARD_ID})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.finalize(bundle, handoff)
    assert exc.value.code == "F_AUTH_BINDING"
    assert case.state() == before


@pytest.mark.parametrize("wrong_metadata", ["actor", "idempotency_key"])
def test_report_refuses_unauthorized_ready_event_metadata(
    case: Case,
    wrong_metadata: str,
) -> None:
    bundle = case.ready()
    target = make_case(case.root / "other", shared_keys=(case.key, case.human))
    _copy_sole_freeze(
        target, {**case.record(), "trust_anchors_path": str(target.anchors.resolve())}
    )
    row = case.a.query_events(filters={"event_type": OUTCOME_EVENT_TYPE})[0]
    append_card_event(
        target.a,
        target.card,
        event_type=OUTCOME_EVENT_TYPE,
        at=FINALIZED,
        key="unauthorized-outcome"
        if wrong_metadata == "idempotency_key"
        else outcome_key(target.card),
        actor="own.untrusted_actor" if wrong_metadata == "actor" else row["actor"],
        payload=ledger_payload(row),
    )
    before = target.state()
    with pytest.raises(SchemaValidationError) as exc:
        target.report(bundle)
    assert exc.value.code == "R_OUTCOME"
    assert target.state() == before
