"""Researcher-local freeze approval and OOS finalization."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import secrets
import sqlite3
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from datetime import datetime
from getpass import getpass
from pathlib import Path
from typing import Any, Final

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.contracts import OwnLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError
from core.file_lock import exclusive_file_lock
from core.paths import REPO_ROOT, SRC_ROOT
from core.schemas import CohortContract, HypothesisCard, LedgerEvent
from core.zones import load_zone_config
from evaluation.cohort import LocalCohortManager, cohort_registered_at
from evaluation.exposure import scope_time
from evaluation.freeze_trust import (
    APPROVER_ID,
    AUTHORIZATION_SCHEMA,
    CARD_FIELDS,
    IDENTIFIER,
    Clock,
    HumanFreezeAuthorization,
    TrustAnchors,
    VerifiedHandoff,
    authorization_is_bound,
    effective_disposition,
    finite_number,
    immutable,
    load_trust_anchors,
    matches,
    plain,
    sign_freeze_authorization,
    stamp,
    system_clock,
    utc_time,
    valid_signature,
    verify_freeze_handoff,
)
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import (
    DEFAULT_MANDATE_DIR,
    compute_spec_hash,
    load_mandate_policy,
)

__all__ = [
    "FREEZE_ACTOR",
    "FREEZE_POLICY_VERSION",
    "GUARD_CODES",
    "OUTCOME_EVENT_TYPE",
    "RECOGNIZED_EXECUTION_MODES",
    "RECOGNIZED_FILL_POLICIES",
    "RECOGNIZED_ORDER_TYPES",
    "FreezeApprovalError",
    "FreezeWorkflow",
    "FrozenBundle13",
    "HumanFreezeAuthorization",
    "build_freeze_authorization_request",
    "bundle_digest",
    "bundle_plain",
    "require_oos_cohort",
    "sign_freeze_authorization",
    "validate_cost_policy",
]

FREEZE_ACTOR: Final = "own.freeze_workflow"
FREEZE_POLICY_VERSION: Final = "own_freeze_workflow/3.0"
OUTCOME_EVENT_TYPE: Final = "OWN_OOS_OUTCOME"
PRIMARY_COST_MODEL: Final = "perp:stress/robust_1"
RECOGNIZED_EXECUTION_MODES: Final = frozenset({"taker", "maker", "multi_leg", "carry"})
RECOGNIZED_ORDER_TYPES: Final = frozenset({"TAKER", "MAKER"})
RECOGNIZED_FILL_POLICIES: Final = frozenset({"NEXT_BAR_CLOSE"})
ROOT: Final = REPO_ROOT
_FACTSHEET: Final = SRC_ROOT / "silos" / "crypto" / "factsheet.yaml"
_METADATA: Final = ("venue_fee_tier", "funding_source", "tick_size_source")
_QUERY_LIMIT: Final = 100_000
_ZERO_FEE: Final = "perp:base/base"

GUARD_CODES: Final[frozenset[str]] = frozenset(
    {
        "F_AUTH_SIGNATURE",
        "F_AUTH_APPROVER",
        "F_AUTH_BINDING",
        "F_ALREADY_FROZEN",
        "F_ANCHOR_PATH",
        "F_ANCHOR_UNPINNED",
        "F_FROZEN_NOT_UNIQUE",
        "F_PENDING",
        "F_IS_VERDICT",
        "F_IS_RUN",
        "F_IS_STAGE",
        "F_TRIALS_MISSING",
        "F_TRIALS_UNATTRIBUTABLE",
        "F_IS_METRICS",
        "F_IS_DRIFT",
        "F_CHRONO",
        "F_CHRONO_PROSPECTIVE",
        "F_CLASS_CONTRADICTION",
        "F_CHRONO_OUTCOME",
        "F_OUTCOME_CONFLICT",
        "F_COST_MISSING",
        "F_COST_PRIMARY",
        "F_COST_TERM_UNRECOGNIZED",
        "F_COST_ZERO_PRIMARY",
        "F_COST_CAPABILITY",
        "F_COHORT_CARD",
        "F_NOT_UTC",
        "F_WINDOW_NOT_OOS",
        "F_ZONE",
        "F_CLI_TTY",
        "F_CLI_KEY_PATH",
        "F_CLI_KEY_ENCRYPTION",
    }
)


class FreezeApprovalError(PolicyViolationError):
    def __init__(self, *, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class FrozenBundle13:
    spec_hash: str
    code_hash: str
    feature_pipeline_hash: str
    parameters: Mapping[str, Any]
    universe: tuple[str, ...]
    windows: Mapping[str, Any]
    costs_and_fill_policy: Mapping[str, Any]
    seed_and_env: Mapping[str, Any]
    benchmark: str
    estimands: Mapping[str, Any]
    thresholds: Mapping[str, Any]
    family_and_trials: Mapping[str, Any]
    release_rule: Mapping[str, Any]
    owner_and_cohort_id: str
    knowledge_and_peer_snapshot: str
    frozen_at_utc: str
    approved_by_human: str

    def __post_init__(self) -> None:
        for item in fields(self):
            object.__setattr__(self, item.name, immutable(getattr(self, item.name)))


def bundle_plain(bundle: FrozenBundle13) -> dict[str, Any]:
    return {item.name: plain(getattr(bundle, item.name)) for item in fields(bundle)}


def bundle_digest(bundle: FrozenBundle13) -> str:
    return canonical_json_hash(bundle_plain(bundle))


def _snapshot_digest(bundle: FrozenBundle13) -> str:
    payload = bundle_plain(bundle)
    del payload["frozen_at_utc"], payload["approved_by_human"]
    return canonical_json_hash(payload)


def read_factsheet() -> dict[str, Any]:
    data = yaml.safe_load(_FACTSHEET.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError("Invalid crypto factsheet")
    return data


def validate_cost_policy(costs: Mapping[str, Any]) -> None:
    models = read_factsheet()["cost_models"]
    primary, base, reference = (costs.get(name) for name in ("primary", "base", "reference"))
    mode, order, fill = (
        costs.get(name) for name in ("execution_mode", "order_type", "fill_policy")
    )
    if (
        not isinstance(primary, Mapping)
        or not isinstance(base, Mapping)
        or any(
            primary.get(key) in (None, "UNKNOWN")
            for key in (
                "scenario",
                "round_trip_fee_bp",
                "round_trip_slippage_ticks",
            )
        )
        or base.get("scenario") in (None, "UNKNOWN")
        or any(value in (None, "UNKNOWN") for value in (mode, order, fill))
    ):
        raise FreezeApprovalError(code="F_COST_MISSING")
    if (
        primary["scenario"] == _ZERO_FEE
        or base["scenario"] == _ZERO_FEE
        or not isinstance(reference, Mapping)
        or reference.get("scenario") != _ZERO_FEE
        or reference.get("decision_eligible") is not False
        or reference.get("informational_only") is not True
    ):
        raise FreezeApprovalError(code="F_COST_ZERO_PRIMARY")
    if (
        primary["scenario"] != PRIMARY_COST_MODEL
        or primary["round_trip_fee_bp"] != 10.0
        or primary["round_trip_slippage_ticks"] != 2.0
        or base["scenario"] != models["perp_taker_base"]["scenario"]
        or costs.get("cost_model") != PRIMARY_COST_MODEL
        or not finite_number(costs.get("tick_bp"))
        or costs["tick_bp"] < 0
    ):
        raise FreezeApprovalError(code="F_COST_PRIMARY")
    if (
        not isinstance(mode, str)
        or mode not in RECOGNIZED_EXECUTION_MODES
        or not isinstance(order, str)
        or order not in RECOGNIZED_ORDER_TYPES
        or not isinstance(fill, str)
        or fill not in RECOGNIZED_FILL_POLICIES
        or (order == "MAKER" and mode != "maker")
    ):
        raise FreezeApprovalError(code="F_COST_TERM_UNRECOGNIZED")
    if mode == "maker" and models["maker"]["capability_available"] is not True:
        raise FreezeApprovalError(code="F_COST_CAPABILITY")


def _cost_policy(card: HypothesisCard, cohort: CohortContract) -> dict[str, Any]:
    models = read_factsheet()["cost_models"]
    basis: dict[str, Any] = {**card.cost_feasibility.basis, **cohort.cost_basis}
    missing = [name for name in _METADATA if basis.get(name) is None]
    costs = {
        "execution_mode": basis.get("execution_mode"),
        "order_type": basis.get("order_type"),
        "fill_policy": basis.get("fill_policy"),
        "cost_model": basis.get("cost_model"),
        "tick_bp": basis.get("tick_bp"),
        "primary": basis.get("primary", models["perp_taker_pessimistic"]),
        "base": basis.get("base", models["perp_taker_base"]),
        "reference": {
            **models["perp_zero_fee_info"],
            "label": "REFERENCE_ONLY_NOT_DECISION_ELIGIBLE",
        },
        **{name: "UNAVAILABLE" if name in missing else basis[name] for name in _METADATA},
        "unavailable_metadata": missing,
    }
    validate_cost_policy(costs)
    return costs


def require_zone_a(ledger: AppendOnlyLedger, *paths: Path) -> None:
    protected: list[Path] = []
    if paths:
        config = ROOT / "policies" / "zones.yaml"
        for layout in (
            load_zone_config(config),
            load_zone_config(config, ledger.db_path.parent.parent),
        ):
            for zone in (ZoneId.ZONE_B, ZoneId.ZONE_C):
                location = layout[zone]
                protected.extend(path.resolve() for path in location.all_paths())
    if ledger.zone is not ZoneId.ZONE_A or any(
        path.resolve().is_relative_to(root) for path in paths for root in protected
    ):
        raise FreezeApprovalError(code="F_ZONE")


def ledger_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    data = json.loads(row["payload_json"])
    if not isinstance(data, dict):
        raise TypeError("Ledger payload must be an object")
    return data


def card_identity(card: HypothesisCard) -> dict[str, Any]:
    data = card.model_dump(mode="json")
    data["spec_hash"] = compute_spec_hash(card)
    return {name: data[name] for name in CARD_FIELDS}


def versioned_events(
    ledger: AppendOnlyLedger,
    event_type: str,
    card_id: str,
    version: int,
) -> list[dict[str, Any]]:
    return [
        row
        for row in ledger.query_events(
            filters={"event_type": event_type, "node_id": card_id},
            limit=_QUERY_LIMIT,
        )
        if ledger_payload(row).get("card_version") == version
    ]


def card_lock(ledger: AppendOnlyLedger, card_id: str, version: int | None = None) -> Path:
    directory = ledger.db_path.parent / "locks"
    kind = "freeze" if version is None else "report"
    identifier = (
        card_id
        if card_id.replace("-", "").replace("_", "").isalnum()
        else hashlib.sha256(card_id.encode()).hexdigest()
    )
    suffix = "" if version is None else f"_{version}"
    directory.mkdir(exist_ok=True)
    return directory / f"own_{kind}_{identifier}{suffix}.lock"


def fixed_columns_match(row: Mapping[str, Any]) -> bool:
    """Whether the columns that are the same in every ``append_card_event`` row have that value."""
    return all(
        row[column] == value
        for column, value in {
            "visibility": "LOCAL",
            "attempt": 1,
            "schema_version": "1.0",
            "causation_id": None,
            "correlation_id": None,
            "supersedes_event_id": None,
        }.items()
    )


def append_card_event(
    ledger: AppendOnlyLedger,
    card: HypothesisCard,
    *,
    event_type: str,
    key: str,
    at: str,
    payload: dict[str, Any],
    actor: str = FREEZE_ACTOR,
    guard: Callable[[sqlite3.Connection], None] | None = None,
) -> str:
    return ledger.append_event(
        LedgerEvent(
            event_id=key,
            event_type=event_type,
            actor=actor,
            timestamp=at,
            node_id=card.card_id,
            campaign_id=str(card.campaign_id),
            silo=card.silo,
            spec_hash=compute_spec_hash(card),
            visibility="LOCAL",
            policy_version=FREEZE_POLICY_VERSION,
            idempotency_key=key,
            payload=payload,
        ),
        guard=guard,
    )


def _locked_cohort(ledger: AppendOnlyLedger, cohort_id: str) -> tuple[CohortContract, str | None]:
    """The locked contract and when the ledger recorded it."""
    rows = ledger.query_events(table="cohorts", filters={"cohort_id": cohort_id}, limit=2)
    if len(rows) != 1:
        raise ValueError("Expected one locked cohort")
    row = rows[0]
    data = ledger_payload(row)
    contract = CohortContract.model_validate(
        {
            **{key: value for key, value in data.items() if key in CohortContract.model_fields},
            "evidence_scope": json.loads(row["evidence_scope_json"]),
        }
    )
    if canonical_json_hash(contract) != data.get("policy_hash"):
        raise ValueError("Locked cohort payload does not match its policy")
    return contract, cohort_registered_at(ledger, row)


@dataclass(frozen=True)
class ISEvidence:
    identity: dict[str, Any]
    pending_at: datetime
    run: dict[str, Any]
    metrics: dict[str, Any]
    uncertainty: dict[str, Any]


IS_METRIC_ALIASES: Final = (("net_calmar", "calmar"), ("net_sharpe", "sharpe"))


def _require_is_metrics(metrics: Mapping[str, Any]) -> None:
    """Accept the Own Judge metric names or their legacy aliases; fail closed otherwise.

    ``max_drawdown`` is always required. Each alias pair needs at least one finite value;
    when both names are recorded they must both be finite and agree.
    """
    if not finite_number(metrics.get("max_drawdown")):
        raise FreezeApprovalError(code="F_IS_METRICS")
    for names in IS_METRIC_ALIASES:
        present = [metrics[name] for name in names if name in metrics]
        if not present or not all(finite_number(value) for value in present):
            raise FreezeApprovalError(code="F_IS_METRICS")
        if len(present) == 2 and not math.isclose(
            present[0], present[1], rel_tol=1e-12, abs_tol=1e-12
        ):
            raise FreezeApprovalError(code="F_IS_METRICS")


def _stage3(ledger: AppendOnlyLedger, card: HypothesisCard, code_hash: str) -> ISEvidence:
    spec_hash = compute_spec_hash(card)
    pending_rows = [
        row
        for row in ledger.query_events(
            filters={"event_type": "FREEZE_PENDING", "node_id": card.card_id},
            limit=_QUERY_LIMIT,
        )
        if ledger_payload(row).get("card_version", card.version) == card.version
    ]
    pending = pending_rows[0] if len(pending_rows) == 1 else None
    verdict_id = ledger_payload(pending).get("verdict_id") if pending is not None else None
    verdicts = (
        ledger.query_events(table="verdicts", filters={"verdict_id": verdict_id}, limit=2)
        if isinstance(verdict_id, str)
        else []
    )
    if (
        pending is None
        or len(verdicts) != 1
        or pending["campaign_id"] != card.campaign_id
        or pending["silo"] != card.silo.value
        or pending["spec_hash"] != spec_hash
    ):
        raise FreezeApprovalError(code="F_PENDING")
    identity = {
        "card_id": card.card_id,
        "card_version": card.version,
        "root_id": card.root_id,
        "campaign_id": card.campaign_id,
    }
    verdict = verdicts[0]
    if any(
        verdict[key] != value
        for key, value in {
            **identity,
            "stage": 3,
            "execution_status": "VALID",
            "evidence_status": "SUPPORTED_IN_SCOPE",
            "decision": "ADVANCE",
        }.items()
    ):
        raise FreezeApprovalError(code="F_IS_VERDICT")
    runs = ledger.query_events(table="runs", filters={"run_id": verdict["run_id"]}, limit=2)
    if len(runs) != 1 or any(
        runs[0][key] != value
        for key, value in {
            **identity,
            "execution_status": "VALID",
            "spec_hash": spec_hash,
            "code_hash": code_hash,
        }.items()
    ):
        raise FreezeApprovalError(code="F_IS_RUN")
    run = runs[0]
    if run["stage"] != 3:
        raise FreezeApprovalError(code="F_IS_STAGE")
    family_filter = {"root_id": card.root_id, "campaign_id": card.campaign_id}
    run_trials = ledger.query_events(
        table="trials", filters={"run_id": run["run_id"]}, limit=_QUERY_LIMIT
    )
    if not run_trials:
        raise FreezeApprovalError(code="F_TRIALS_MISSING")
    family = ledger.query_events(table="trials", filters=family_filter, limit=_QUERY_LIMIT)
    family_runs = {
        row["run_id"]: row
        for row in ledger.query_events(table="runs", filters=family_filter, limit=_QUERY_LIMIT)
    }
    if (
        len(run_trials) == _QUERY_LIMIT
        or len(family) == _QUERY_LIMIT
        or len(family_runs) == _QUERY_LIMIT
        or any(
            any(trial[key] != value for key, value in identity.items())
            or trial["N_raw"] < 1
            or trial["N_hypothesis"] < 1
            for trial in run_trials
        )
        or any(
            trial["card_id"] is None
            or trial["run_id"] not in family_runs
            or any(
                trial[key] != family_runs[trial["run_id"]][key]
                for key in ("card_id", "card_version")
            )
            for trial in family
        )
    ):
        raise FreezeApprovalError(code="F_TRIALS_UNATTRIBUTABLE")
    trials = {
        "trial_ids": sorted(row["trial_id"] for row in run_trials),
        **{
            key: sum(row[key] for row in run_trials)
            for key in ("N_raw", "N_unique", "N_hypothesis")
        },
        **{
            f"family_{key}": sum(row[key] for row in family)
            for key in ("N_raw", "N_unique", "N_hypothesis")
        },
    }
    stored = ledger_payload(verdict)
    metrics, uncertainty = stored.get("metrics"), stored.get("uncertainty", {})
    if not isinstance(metrics, dict) or not isinstance(uncertainty, dict):
        raise FreezeApprovalError(code="F_IS_METRICS")
    _require_is_metrics(metrics)
    return ISEvidence(
        {
            **identity,
            "pending_event_id": pending["event_id"],
            "verdict_id": verdict_id,
            "run_id": run["run_id"],
            "attempt": run["attempt"],
            "stage": 3,
            "spec_hash": spec_hash,
            "code_hash": code_hash,
            "data_manifest_id": run["data_manifest_id"],
            "seed": run["seed"],
            "metrics_digest": canonical_json_hash(metrics),
            "uncertainty_digest": canonical_json_hash(uncertainty),
            "trials": trials,
        },
        utc_time(pending["event_timestamp_utc"]),
        run,
        metrics,
        uncertainty,
    )


def _bundle(
    card: HypothesisCard, cohort: CohortContract, evidence: ISEvidence, approver_id: str
) -> FrozenBundle13:
    estimand = card.primary_estimand
    benchmark = estimand.get("benchmark")
    instruments = cohort.evidence_scope.get("instruments")
    parameters = {
        "representation": card.representation,
        "activation_regime": card.activation_regime,
        "operators": card.operators,
        "minimal_trade_representation": card.minimal_trade_representation,
    }
    run_payload = ledger_payload(evidence.run) if evidence.run.get("payload_json") else {}
    if "sizing_overlay" in run_payload:
        parameters["sizing_overlay"] = run_payload["sizing_overlay"]
    return FrozenBundle13(
        spec_hash=evidence.identity["spec_hash"],
        code_hash=evidence.identity["code_hash"],
        feature_pipeline_hash=canonical_json_hash({"data_requirements": card.data_requirements}),
        parameters=parameters,
        universe=tuple(value for value in instruments if isinstance(value, str))
        if isinstance(instruments, list)
        else (),
        windows={
            "evaluation_window": cohort.evaluation_window,
            "evidence_scope": cohort.evidence_scope,
            "evaluation_at": cohort.evaluation_at,
        },
        costs_and_fill_policy=_cost_policy(card, cohort),
        seed_and_env={
            "is_seed": evidence.identity["seed"]
            if evidence.identity["seed"] is not None
            else "UNKNOWN",
            "is_run_id": evidence.identity["run_id"],
            "oos_seed": "UNKNOWN",
            "environment": run_payload.get("environment", "UNKNOWN"),
        },
        benchmark=benchmark if isinstance(benchmark, str) else "NONE",
        estimands={
            "primary_estimand": estimand,
            "primary_endpoint": cohort.primary_endpoint,
            "statistics": cohort.statistics,
        },
        thresholds=cohort.criteria,
        family_and_trials={
            "root_id": card.root_id,
            "candidate_ids": cohort.candidate_ids,
            "test_count": cohort.test_count,
            "adjustment": cohort.adjustment,
            "alpha_allocation": cohort.alpha_allocation,
            "trials": evidence.identity["trials"],
        },
        release_rule={
            "release_fields": cohort.release_fields,
            "release_at": cohort.release_at,
            "reporting_rule": cohort.reporting_rule,
        },
        owner_and_cohort_id=f"owner={approver_id};cohort_id={cohort.cohort_id}",
        knowledge_and_peer_snapshot=card.context_snapshot_id or "NONE",
        frozen_at_utc=cohort.frozen_at,
        approved_by_human=approver_id,
    )


def _oos_start(campaign_id: str | None) -> datetime:
    """OOS start of the campaign's policy; the latest of all policies if it has none on file."""
    policies = [load_mandate_policy(path) for path in sorted(DEFAULT_MANDATE_DIR.glob("*.yaml"))]
    own = [policy for policy in policies if policy.mandate.campaign_id == campaign_id]
    return max(utc_time(policy.oos.start_utc) for policy in own or policies)


def require_oos_cohort(card: HypothesisCard, cohort: CohortContract) -> None:
    """Refuse a cohort whose single evaluation could not end in a handoff for this Card."""
    version = cohort.evidence_scope.get("card_version")
    if (
        cohort.candidate_ids != [card.card_id]
        or type(version) is not int
        or version != card.version
    ):
        raise FreezeApprovalError(code="F_COHORT_CARD")
    window = cohort.evaluation_window
    moments = [window.get("start_utc"), window.get("end_utc")]
    moments += [cohort.evaluation_at, cohort.frozen_at]
    moments += [] if cohort.release_at is None else [cohort.release_at]
    try:
        for moment in moments:
            utc_time(moment)  # what registration requires of the same five fields
    except (TypeError, ValueError):
        raise FreezeApprovalError(code="F_NOT_UTC") from None
    oos_start = _oos_start(card.campaign_id)
    for bounds in (cohort.evaluation_window, cohort.evidence_scope):
        start = scope_time(bounds.get("start_utc"))
        if start is None or start < oos_start:
            raise FreezeApprovalError(code="F_WINDOW_NOT_OOS")


def _request(
    ledger: AppendOnlyLedger,
    card: HypothesisCard,
    strategy: Path,
    cohort: CohortContract,
    release_policy: Path,
    approver: str,
    signed_at: str,
    nonce: str,
) -> tuple[dict[str, Any], FrozenBundle13, ISEvidence, str | None]:
    try:
        locked, registered_at = _locked_cohort(ledger, cohort.cohort_id)
        if (
            canonical_json_hash(locked) != canonical_json_hash(cohort)
            or card.card_id not in locked.candidate_ids
            or locked.evidence_scope.get("campaign_id") != card.campaign_id
            or locked.evidence_scope.get("silo") != card.silo.value
            or not matches(IDENTIFIER, card.card_id)
        ):
            raise ValueError("Unbound cohort")
        code_hash = hashlib.sha256(strategy.read_bytes()).hexdigest()
        release_digest = hashlib.sha256(release_policy.read_bytes()).hexdigest()
    except (OSError, TypeError, ValueError):
        raise FreezeApprovalError(code="F_AUTH_BINDING") from None
    require_oos_cohort(card, locked)
    evidence = _stage3(ledger, card, code_hash)
    bundle = _bundle(card, locked, evidence, approver)
    data = {
        "schema": AUTHORIZATION_SCHEMA,
        "approver_id": approver,
        "signed_at_utc": signed_at,
        "nonce": nonce,
        "card": card_identity(card),
        "card_identity_digest": canonical_json_hash(card),
        "bundle_digest": bundle_digest(bundle),
        "snapshot_digest": _snapshot_digest(bundle),
        "code_hash": code_hash,
        "spec_hash": bundle.spec_hash,
        "cohort_id": locked.cohort_id,
        "cohort_policy_sha256": canonical_json_hash(locked),
        "release_policy_sha256": release_digest,
        "is_evidence": evidence.identity,
        "pending_event_id": evidence.identity["pending_event_id"],
    }
    return data, bundle, evidence, registered_at


def build_freeze_authorization_request(
    *,
    zone_a_ledger: AppendOnlyLedger,
    card: HypothesisCard,
    strategy_file: Path,
    cohort_contract: CohortContract,
    release_policy_path: Path,
    approver_id: str,
    signed_at_utc: str,
) -> dict[str, Any]:
    require_zone_a(zone_a_ledger, strategy_file, release_policy_path)
    data, _, _, _ = _request(
        zone_a_ledger,
        card,
        strategy_file,
        cohort_contract,
        release_policy_path,
        approver_id,
        signed_at_utc,
        secrets.token_hex(16),
    )
    return data


def _verify_human(auth: HumanFreezeAuthorization, anchors: TrustAnchors) -> None:
    key = (
        anchors.human_approvers.get(auth.approver_id) if isinstance(auth.approver_id, str) else None
    )
    if not matches(APPROVER_ID, auth.approver_id) or key is None:
        raise FreezeApprovalError(code="F_AUTH_APPROVER")
    if not valid_signature(key, auth.payload, auth.signature_b64):
        raise FreezeApprovalError(code="F_AUTH_SIGNATURE")


def _approval_chronology(
    cohort: CohortContract,
    registered_at: str | None,
    evidence: ISEvidence,
    signed_at: object,
    at: datetime,
) -> None:
    try:
        frozen = utc_time(cohort.frozen_at)
        if not (
            utc_time(registered_at)
            <= utc_time(signed_at)
            <= frozen
            <= at
            < utc_time(cohort.evaluation_at)
            and evidence.pending_at <= at
        ):
            raise ValueError("Invalid approval chronology")
    except (ValueError, TypeError):
        raise FreezeApprovalError(code="F_CHRONO") from None
    if cohort.evidence_scope.get("window_exposed_before_evaluation") is False and not (
        max(at, frozen) < utc_time(cohort.evaluation_window.get("start_utc"))
    ):
        raise FreezeApprovalError(code="F_CHRONO_PROSPECTIVE")


@dataclass(frozen=True)
class RecordedFreeze:
    row: dict[str, Any]
    card: HypothesisCard
    cohort: CohortContract
    authorization: HumanFreezeAuthorization
    evidence: ISEvidence


def read_frozen(
    ledger: AppendOnlyLedger,
    bundle: FrozenBundle13,
    anchors: TrustAnchors,
) -> RecordedFreeze:
    require_zone_a(ledger)
    digest = bundle_digest(bundle)
    candidates = ledger.query_events(
        filters={"event_type": "FROZEN", "spec_hash": bundle.spec_hash}, limit=_QUERY_LIMIT
    )
    matching = [row for row in candidates if ledger_payload(row).get("bundle_digest") == digest]
    if not matching:
        raise FreezeApprovalError(code="F_FROZEN_NOT_UNIQUE")
    row = matching[0]
    try:
        stored = ledger_payload(row)
        card = HypothesisCard.model_validate(stored["card"])
        auth = HumanFreezeAuthorization(**stored["authorization"])
        cohort, registered_at = _locked_cohort(ledger, auth.payload["cohort_id"])
    except (KeyError, TypeError, ValueError):
        raise FreezeApprovalError(code="F_AUTH_BINDING") from None
    if (
        len(matching) != 1
        or len(versioned_events(ledger, "FROZEN", card.card_id, card.version)) != 1
    ):
        raise FreezeApprovalError(code="F_FROZEN_NOT_UNIQUE")
    _verify_human(auth, anchors)
    approved = auth.payload
    if not (
        authorization_is_bound(auth)
        and approved["bundle_digest"] == digest
        and approved["snapshot_digest"] == _snapshot_digest(bundle)
        and isinstance(stored.get("bundle"), dict)
        and canonical_json_hash(stored["bundle"]) == digest
        and canonical_json_hash(plain(approved["card"])) == canonical_json_hash(card_identity(card))
        and approved["card_identity_digest"] == canonical_json_hash(card)
        and approved["cohort_policy_sha256"] == canonical_json_hash(cohort)
        and approved["code_hash"] == bundle.code_hash
        and approved["spec_hash"] == bundle.spec_hash
        and auth.approver_id == bundle.approved_by_human
        and bundle.frozen_at_utc == cohort.frozen_at
        and stored.get("card_id") == card.card_id
        and stored.get("card_version") == card.version
        and stored.get("cohort_id") == cohort.cohort_id
        and row["actor"] == FREEZE_ACTOR
        and row["policy_version"] == FREEZE_POLICY_VERSION
        and row["event_id"] == f"own_freeze:{card.card_id}:{card.version}"
        and row["idempotency_key"] == f"own_freeze:{card.card_id}:{card.version}"
        and row["node_id"] == card.card_id
        and row["campaign_id"] == card.campaign_id
        and row["silo"] == card.silo.value
        and fixed_columns_match(row)
    ):
        raise FreezeApprovalError(code="F_AUTH_BINDING")
    try:
        evidence = _stage3(ledger, card, bundle.code_hash)
    except FreezeApprovalError:
        evidence = None
    if (
        evidence is None
        or evidence.identity != plain(approved["is_evidence"])
        or evidence.identity["pending_event_id"] != approved["pending_event_id"]
    ):
        raise FreezeApprovalError(code="F_IS_DRIFT")
    _approval_chronology(
        cohort,
        registered_at,
        evidence,
        approved["signed_at_utc"],
        utc_time(row["event_timestamp_utc"]),
    )
    pinned = stored.get("trust_anchors_path")
    if not isinstance(pinned, str) or not Path(pinned).is_absolute():
        raise FreezeApprovalError(code="F_ANCHOR_UNPINNED")
    if anchors.source is None or os.path.normcase(pinned) != os.path.normcase(anchors.source):
        raise FreezeApprovalError(code="F_ANCHOR_PATH")
    return RecordedFreeze(row, card, cohort, auth, evidence)


def outcome_key(card: HypothesisCard) -> str:
    return f"own_oos_outcome:{card.card_id}:{card.version}"


def outcome_payload(
    frozen: RecordedFreeze,
    handoff: VerifiedHandoff,
    at: datetime,
) -> dict[str, Any]:
    data = handoff.payload
    approved, cohort = frozen.authorization.payload, frozen.cohort
    if not all(
        data[key] == expected
        for key, expected in {
            "bundle_digest": approved["bundle_digest"],
            "authorization_digest": canonical_json_hash(frozen.authorization.envelope()),
            "card_id": frozen.card.card_id,
            "card_version": frozen.card.version,
            "card_identity_digest": approved["card_identity_digest"],
            "cohort_id": cohort.cohort_id,
            "cohort_policy_sha256": approved["cohort_policy_sha256"],
            "release_policy_sha256": approved["release_policy_sha256"],
        }.items()
    ) or not data["released_projection"].keys() <= set(cohort.release_fields):
        raise FreezeApprovalError(code="F_AUTH_BINDING")
    independent = data["evidence_class"] == "INDEPENDENT_OOS"
    if cohort.evidence_scope.get("window_exposed_before_evaluation") is not False and independent:
        raise FreezeApprovalError(code="F_CLASS_CONTRADICTION")
    chronology = {key: utc_time(value) for key, value in data["chronology"].items()}
    frozen_at = utc_time(cohort.frozen_at)
    approved_at = utc_time(frozen.row["event_timestamp_utc"])
    start = utc_time(cohort.evaluation_window.get("start_utc"))
    end = utc_time(cohort.evaluation_window.get("end_utc"))
    evaluated = chronology["evaluated_at_utc"]
    if not (
        chronology["frozen_at_utc"] == frozen_at
        and chronology["window_start_utc"] == start < end == chronology["window_end_utc"]
        and utc_time(approved["signed_at_utc"])
        <= frozen_at
        <= chronology["registered_at_utc"]
        < evaluated
        and approved_at < evaluated
        and utc_time(cohort.evaluation_at) <= evaluated <= utc_time(data["issued_at_utc"]) <= at
        and (not independent or max(frozen_at, approved_at) < start)
    ):
        raise FreezeApprovalError(code="F_CHRONO_OUTCOME")
    state, reason = effective_disposition(
        execution_status=data["execution_status"],
        evidence_class=data["evidence_class"],
        decision=data["decision"],
        evidence_status=data["evidence_status"],
        reason_codes=data["reason_codes"],
    )
    envelope = handoff.envelope()
    return {
        "card_id": data["card_id"],
        "card_version": data["card_version"],
        "cohort_id": data["cohort_id"],
        "bundle_digest": data["bundle_digest"],
        "from_state": "FROZEN",
        "via_state": "OOS_EVALUATED",
        "to_state": state.value,
        "decision": data["decision"],
        "evidence_status": data["evidence_status"],
        "evidence_class": data["evidence_class"],
        "reason": reason,
        "handoff": envelope,
        "handoff_digest": canonical_json_hash(envelope),
    }


def outcome_matches(
    row: Mapping[str, Any], card: HypothesisCard, expected: Mapping[str, Any]
) -> bool:
    return (
        row["event_type"] == OUTCOME_EVENT_TYPE
        and row["actor"] == FREEZE_ACTOR
        and row["policy_version"] == FREEZE_POLICY_VERSION
        and row["event_id"] == outcome_key(card)
        and row["idempotency_key"] == outcome_key(card)
        and row["node_id"] == card.card_id
        and row["campaign_id"] == card.campaign_id
        and row["silo"] == card.silo.value
        and row["spec_hash"] == compute_spec_hash(card)
        and fixed_columns_match(row)
        and canonical_json_hash(ledger_payload(row)) == canonical_json_hash(dict(expected))
    )


class FreezeWorkflow:
    def __init__(
        self,
        zone_a_ledger: AppendOnlyLedger,
        cohort_mgr: LocalCohortManager,
        *,
        trust_anchors_path: Path = ROOT / "policies" / "trust_anchors.yaml",
        clock: Clock = system_clock,
    ) -> None:
        require_zone_a(zone_a_ledger, trust_anchors_path)
        self._ledger = zone_a_ledger
        self._anchors_path = trust_anchors_path
        self._clock = clock

    def approve_freeze(
        self,
        *,
        card: HypothesisCard,
        strategy_file: Path,
        cohort_contract: CohortContract,
        authorization: HumanFreezeAuthorization,
        release_policy_path: Path,
    ) -> FrozenBundle13:
        require_zone_a(self._ledger, strategy_file, release_policy_path)
        anchors = load_trust_anchors(self._anchors_path)
        _verify_human(authorization, anchors)
        approved = authorization.payload
        if not authorization_is_bound(authorization):
            raise FreezeApprovalError(code="F_AUTH_BINDING")
        with exclusive_file_lock(card_lock(self._ledger, card.card_id)):
            if versioned_events(self._ledger, "FROZEN", card.card_id, card.version):
                raise FreezeApprovalError(code="F_ALREADY_FROZEN")
            expected, bundle, evidence, registered_at = _request(
                self._ledger,
                card,
                strategy_file,
                cohort_contract,
                release_policy_path,
                authorization.approver_id,
                approved["signed_at_utc"],
                approved["nonce"],
            )
            if canonical_json_hash(plain(approved)) != canonical_json_hash(expected):
                raise FreezeApprovalError(code="F_AUTH_BINDING")
            at = self._clock()
            _approval_chronology(
                cohort_contract, registered_at, evidence, approved["signed_at_utc"], at
            )
            append_card_event(
                self._ledger,
                card,
                event_type="FROZEN",
                key=f"own_freeze:{card.card_id}:{card.version}",
                at=stamp(at),
                payload={
                    "card": card.model_dump(mode="json"),
                    "card_id": card.card_id,
                    "card_version": card.version,
                    "cohort_id": cohort_contract.cohort_id,
                    "bundle": bundle_plain(bundle),
                    "bundle_digest": bundle_digest(bundle),
                    "authorization": authorization.envelope(),
                    # Every later step must verify against this same file (``read_frozen``).
                    "trust_anchors_path": str(anchors.source),
                },
            )
        return bundle

    def recorded_bundle(
        self,
        *,
        card: HypothesisCard,
        strategy_file: Path,
        cohort_contract: CohortContract,
        authorization: HumanFreezeAuthorization,
        release_policy_path: Path,
    ) -> FrozenBundle13:
        """The bundle FROZEN already recorded for exactly this approval; writes nothing."""
        require_zone_a(self._ledger, strategy_file, release_policy_path)
        anchors = load_trust_anchors(self._anchors_path)
        _verify_human(authorization, anchors)
        approved = authorization.payload
        if not authorization_is_bound(authorization):
            raise FreezeApprovalError(code="F_AUTH_BINDING")
        rows = versioned_events(self._ledger, "FROZEN", card.card_id, card.version)
        if len(rows) != 1:
            raise FreezeApprovalError(code="F_FROZEN_NOT_UNIQUE")
        try:
            bundle = FrozenBundle13(**ledger_payload(rows[0])["bundle"])
        except (KeyError, TypeError, ValueError):
            raise FreezeApprovalError(code="F_AUTH_BINDING") from None
        frozen = read_frozen(self._ledger, bundle, anchors)
        expected, _, _, _ = _request(
            self._ledger,
            card,
            strategy_file,
            cohort_contract,
            release_policy_path,
            authorization.approver_id,
            approved["signed_at_utc"],
            approved["nonce"],
        )
        if canonical_json_hash(plain(approved)) != canonical_json_hash(
            expected
        ) or canonical_json_hash(authorization.envelope()) != canonical_json_hash(
            frozen.authorization.envelope()
        ):
            raise FreezeApprovalError(code="F_AUTH_BINDING")
        return bundle

    def finalize_oos_and_mark_ready(
        self,
        *,
        frozen_bundle: FrozenBundle13,
        handoff: Mapping[str, Any],
    ) -> OwnLifecycleState:
        anchors = load_trust_anchors(self._anchors_path)
        verified = verify_freeze_handoff(handoff, anchors=anchors)
        with exclusive_file_lock(card_lock(self._ledger, verified.payload["card_id"])):
            frozen = read_frozen(self._ledger, frozen_bundle, anchors)
            rows = versioned_events(
                self._ledger, OUTCOME_EVENT_TYPE, frozen.card.card_id, frozen.card.version
            )
            replay = len(rows) == 1 and ledger_payload(rows[0]).get(
                "handoff_digest"
            ) == canonical_json_hash(verified.envelope())
            at = utc_time(rows[0]["event_timestamp_utc"]) if replay else self._clock()
            expected = outcome_payload(frozen, verified, at)
            if rows:
                if len(rows) != 1 or not outcome_matches(rows[0], frozen.card, expected):
                    raise FreezeApprovalError(code="F_OUTCOME_CONFLICT")
            else:
                append_card_event(
                    self._ledger,
                    frozen.card,
                    event_type=OUTCOME_EVENT_TYPE,
                    key=outcome_key(frozen.card),
                    at=stamp(at),
                    payload=expected,
                )
            return OwnLifecycleState(expected["to_state"])


def _sign_request(request: Path, key_path: Path, out_path: Path) -> None:
    if not sys.stdin.isatty():
        raise FreezeApprovalError(code="F_CLI_TTY")
    private_path = key_path.resolve()
    protected = [
        ROOT,
        *(paths.root for paths in load_zone_config(ROOT / "policies" / "zones.yaml").values()),
    ]
    for parent in private_path.parents:
        if (parent / ".git").exists():
            protected.append(parent)
    if any(private_path.is_relative_to(root.resolve()) for root in protected):
        raise FreezeApprovalError(code="F_CLI_KEY_PATH")
    raw = private_path.read_bytes()
    if not raw.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----"):
        raise FreezeApprovalError(code="F_CLI_KEY_ENCRYPTION")
    key = serialization.load_pem_private_key(
        raw, password=getpass("Private key password: ").encode("utf-8")
    )
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("An encrypted Ed25519 private key is required")
    payload = json.loads(request.read_text(encoding="utf-8"))
    authorization = sign_freeze_authorization(payload, key, payload["approver_id"])
    if not authorization_is_bound(authorization):
        raise FreezeApprovalError(code="F_AUTH_BINDING")
    with out_path.open("x", encoding="utf-8") as stream:
        json.dump(authorization.envelope(), stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    sign = commands.add_parser("sign")
    sign.add_argument("--request", type=Path, required=True)
    sign.add_argument("--key", type=Path, required=True)
    sign.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        _sign_request(args.request, args.key, args.out)
    except FreezeApprovalError as exc:
        parser.exit(2, exc.code + "\n")


if __name__ == "__main__":
    main()
