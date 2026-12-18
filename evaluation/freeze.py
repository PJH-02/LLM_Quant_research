"""Human freeze approval and OOS finalization for the Own lifecycle (T2_03, 03 §6.2-6.3, R-12).

Trust model. A name is display metadata; it authenticates nothing. The human authorization of a
freeze is the Zone B registration record (``register_frozen_cohort``): it is written to the
private Zone B ledger, names the approver, the frozen contract digest and the approved code
digest of each candidate. ``approve_freeze`` refuses unless that record matches the card,
strategy file, cohort contract and approver exactly. The freeze also needs the passing Stage 3
record bound to this exact card version, spec and code.

An OOS outcome is accepted only for a projection that the Zone B Release Filter recorded for
this cohort and candidate (its ``ZONE_B_RELEASE`` event carries the digest of what it
released). The evidence class is the one T2_02 recorded for the locked cohort; caller values are
consistency checks only. Everything a later report needs is read back from these verified
records, never from caller arguments.

``FREEZE_PENDING -> FROZEN -> (OOS_EVALUATED) -> LIVE_PILOT_READY | REJECTED``: no shadow, pilot,
export or queue state exists here (UD-01, UD-03).
"""

from __future__ import annotations

import hashlib
import json
import math
import platform
import sys
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import yaml

from core.contracts import EvidenceClass, OwnLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import AppendOnlyViolationError, PolicyViolationError, ZoneAccessDeniedError
from core.file_lock import exclusive_file_lock
from core.schemas import CohortContract, HypothesisCard, LedgerEvent
from evaluation.cohort import LocalCohortManager
from evaluation.zone_b.release_filter import RELEASE_EVENT_TYPE
from evaluation.zone_b.trusted_judge import completion_event, recorded_verdict
from evaluation.zone_b.trusted_runner import (
    IDENTIFIER,
    METRICS_SUMMARY_KEYS,
    PRIMARY_COST_MODEL,
    RELEASABLE_FIELDS,
    load_registration,
    require_zone_b_ledger,
)
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import compute_spec_hash

__all__ = [
    "FREEZE_ACTOR",
    "FREEZE_POLICY_VERSION",
    "FreezeApprovalError",
    "FreezeChain",
    "FreezeWorkflow",
    "FrozenBundle13",
    "bundle_hash",
    "bundle_plain",
    "validate_cost_policy",
]

FREEZE_ACTOR: Final = "own.freeze_workflow"
FREEZE_POLICY_VERSION: Final = "own_freeze_workflow/2.0"
_FACTSHEET: Final = Path(__file__).resolve().parents[1] / "silos" / "crypto" / "factsheet.yaml"
# AGENTS.md §4.6: Stage 3 primary cost is perp:stress/robust_1 = 10bp round trip + 2 ticks.
_PRIMARY_ROUND_TRIP_FEE_BP: Final = 10.0
_PRIMARY_ROUND_TRIP_TICKS: Final = 2.0
_BASE_SCENARIO: Final = "perp:stress/base"
_ZERO_FEE_SCENARIO: Final = "perp:base/base"
_NOT_HUMAN: Final = frozenset({"", "llm", "ai"})
_MAX_NAME: Final = 200
_MAX_EVENTS: Final = 100_000
_REJECT_WITHHELD: Final = "DECISION_WITHHELD"
_REJECT_NOT_ADVANCE: Final = "DECISION_NOT_ADVANCE"
_REJECT_NOT_EVALUATED: Final = "EVIDENCE_NOT_EVALUATED"
_DECISIONS: Final = frozenset({"ADVANCE", "REVISE", "DEFER", "REJECT"})
_CLASSES: Final = frozenset(item.value for item in EvidenceClass)
_RELEASE_KEYS: Final = frozenset(RELEASABLE_FIELDS)


class FreezeApprovalError(PolicyViolationError):
    """A freeze or OOS finalization lacks an authorization, a record or a consistent input."""


# ----------------------------------------------------------------------------- immutable snapshot
class _FrozenDict(dict[str, Any]):
    def _deny(self, *_args: object, **_kwargs: object) -> Any:
        raise TypeError("a frozen bundle is immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = _deny
    __ior__ = _deny

    def __reduce__(self) -> tuple[Any, ...]:
        return (_FrozenDict, (dict(self),))

    def __deepcopy__(self, memo: dict[int, Any]) -> _FrozenDict:
        return self


class _FrozenList(list[Any]):
    def _deny(self, *_args: object, **_kwargs: object) -> Any:
        raise TypeError("a frozen bundle is immutable")

    __setitem__ = __delitem__ = append = extend = insert = pop = remove = clear = _deny
    sort = reverse = __iadd__ = __imul__ = _deny

    def __reduce__(self) -> tuple[Any, ...]:
        return (_FrozenList, (list(self),))

    def __deepcopy__(self, memo: dict[int, Any]) -> _FrozenList:
        return self


def _freeze_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _FrozenDict({str(k): _freeze_value(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return _FrozenList(_freeze_value(v) for v in value)
    return value


@dataclass(frozen=True)
class FrozenBundle13:
    spec_hash: str
    code_hash: str
    feature_pipeline_hash: str
    parameters: dict[str, Any]
    universe: list[str]
    windows: dict[str, Any]
    costs_and_fill_policy: dict[str, Any]
    seed_and_env: dict[str, Any]
    benchmark: str
    estimands: dict[str, Any]
    thresholds: dict[str, Any]
    family_and_trials: dict[str, Any]
    release_rule: dict[str, Any]
    owner_and_cohort_id: str
    knowledge_and_peer_snapshot: str
    frozen_at_utc: str
    approved_by_human: str

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, (dict, list)):
                object.__setattr__(self, item.name, _freeze_value(value))


def bundle_plain(bundle: FrozenBundle13) -> dict[str, Any]:
    """The bundle as plain JSON-compatible containers."""
    plain = json.loads(json.dumps(asdict(bundle), allow_nan=False))
    if not isinstance(plain, dict):
        raise FreezeApprovalError("bundle is not serializable")
    return plain


def bundle_hash(bundle: FrozenBundle13) -> str:
    """Canonical hash of every bundle field (the frozen snapshot identity)."""
    return canonical_json_hash(bundle_plain(bundle))


# ----------------------------------------------------------------------------- small helpers
def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise FreezeApprovalError(f"{label} must be a UTC timestamp")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise FreezeApprovalError(f"{label} must be a UTC timestamp") from None
    if moment.tzinfo is None:
        raise FreezeApprovalError(f"{label} must carry a UTC offset")
    return moment.astimezone(UTC)


def _payload(row: Mapping[str, Any]) -> dict[str, Any]:
    payload = json.loads(row["payload_json"])
    if not isinstance(payload, dict):
        raise FreezeApprovalError("ledger event payload is not an object")
    return payload


def _display_name(approver: object) -> str:
    """The approver as display metadata; any Unicode name is allowed, AI placeholders are not."""
    if not isinstance(approver, str):
        raise FreezeApprovalError("freeze requires a named human approver (R-12)")
    name = unicodedata.normalize("NFC", approver).strip()
    if (
        name.casefold() in _NOT_HUMAN
        or len(name) > _MAX_NAME
        or any(unicodedata.category(char).startswith("C") for char in name)
    ):
        raise FreezeApprovalError("freeze requires a named human approver (R-12)")
    return name


def _real(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_cost_policy(costs: Mapping[str, Any]) -> None:
    """The Own primary policy: perp:stress/robust_1; zero fees only as a labeled reference."""
    primary = costs.get("primary_pessimistic")
    base = costs.get("base")
    zero = costs.get("zero_fee_reference")
    if costs.get("cost_model") != PRIMARY_COST_MODEL:
        raise FreezeApprovalError(f"the primary cost model must be {PRIMARY_COST_MODEL!r}")
    if (
        not isinstance(primary, Mapping)
        or primary.get("scenario") != PRIMARY_COST_MODEL
        or primary.get("round_trip_fee_bp") != _PRIMARY_ROUND_TRIP_FEE_BP
        or primary.get("round_trip_slippage_ticks") != _PRIMARY_ROUND_TRIP_TICKS
    ):
        raise FreezeApprovalError("the pessimistic cost must be 10bp round trip plus 2 ticks")
    if not isinstance(base, Mapping) or base.get("scenario") != _BASE_SCENARIO:
        raise FreezeApprovalError("the base cost assumption is missing")
    if (
        not isinstance(zero, Mapping)
        or zero.get("informational_only") is not True
        or zero.get("decision_eligible") is not False
    ):
        raise FreezeApprovalError("zero fees are allowed only as a labeled reference column")
    for key in ("execution_mode", "fill_policy"):
        value = costs.get(key)
        if not isinstance(value, str) or not value.strip():
            raise FreezeApprovalError(f"cost policy needs an explicit {key}")
    if not _real(costs.get("tick_bp")):
        raise FreezeApprovalError("cost policy needs tick_bp")


def _cost_policy(card: HypothesisCard, contract: CohortContract) -> dict[str, Any]:
    if contract.cost_basis.get("cost_model") != PRIMARY_COST_MODEL:
        raise FreezeApprovalError(f"the cohort must price costs with {PRIMARY_COST_MODEL!r}")
    sheet = yaml.safe_load(_FACTSHEET.read_text(encoding="utf-8"))
    models = sheet.get("cost_models") if isinstance(sheet, dict) else None
    if not isinstance(models, dict):
        raise FreezeApprovalError("the cost factsheet is unreadable")
    by_scenario = {
        item["scenario"]: dict(item)
        for item in models.values()
        if isinstance(item, dict) and isinstance(item.get("scenario"), str)
    }
    try:
        selected = {
            "primary_pessimistic": by_scenario[PRIMARY_COST_MODEL],
            "base": by_scenario[_BASE_SCENARIO],
            "zero_fee_reference": by_scenario[_ZERO_FEE_SCENARIO],
        }
    except KeyError:
        raise FreezeApprovalError("the cost factsheet lacks a required scenario") from None
    basis = card.cost_feasibility.basis
    costs: dict[str, Any] = {
        "cost_model": PRIMARY_COST_MODEL,
        "tick_bp": contract.cost_basis.get("tick_bp"),
        "execution_mode": basis.get("order_type", "UNKNOWN"),
        "fill_policy": basis.get("fill_policy", "UNKNOWN"),
        **selected,
    }
    validate_cost_policy(costs)
    return json.loads(json.dumps(costs, allow_nan=False))  # type: ignore[no-any-return]


def _validated_release(release: object, cohort_id: str, card_id: str) -> dict[str, Any]:
    """Domain-check a release projection and return a plain copy of it."""
    if not isinstance(release, Mapping) or not release:
        raise FreezeApprovalError("the release projection must be a non-empty object")
    if not set(release) <= _RELEASE_KEYS or any(type(key) is not str for key in release):
        raise FreezeApprovalError("the release projection carries fields outside the allowlist")
    plain: dict[str, Any] = {}
    for key, value in release.items():
        if key in ("cohort_id", "candidate_id"):
            expected = cohort_id if key == "cohort_id" else card_id
            if type(value) is not str or IDENTIFIER.fullmatch(value) is None or value != expected:
                raise FreezeApprovalError(f"released {key} does not belong to this freeze")
        elif key == "evidence_class":
            if type(value) is not str or value not in _CLASSES:
                raise FreezeApprovalError("released evidence_class is out of domain")
        elif key == "decision":
            if value is not None and (type(value) is not str or value not in _DECISIONS):
                raise FreezeApprovalError("released decision is out of domain")
        elif key == "released_at_utc":
            _parse(value, "released_at_utc")
        elif key == "metrics_summary":
            if not isinstance(value, Mapping) or not set(value) <= set(METRICS_SUMMARY_KEYS):
                raise FreezeApprovalError("released metrics_summary is out of domain")
            if any(v is not None and not _real(v) for v in value.values()):
                raise FreezeApprovalError("released metrics_summary values must be finite numbers")
            value = dict(value)
        plain[key] = value
    return plain


# ----------------------------------------------------------------------------- verification chain
@dataclass(frozen=True)
class _VerifiedFreeze:
    card_id: str
    cohort_id: str
    campaign_id: str
    silo: str
    policy_hash: str
    is_evidence: dict[str, Any]
    event_id: str


class FreezeChain:
    """Read-only verification of the freeze and OOS records against the trusted ledgers."""

    def __init__(self, zone_a_ledger: AppendOnlyLedger, zone_b_ledger: AppendOnlyLedger) -> None:
        if (
            not isinstance(zone_a_ledger, AppendOnlyLedger)
            or zone_a_ledger.zone is not ZoneId.ZONE_A
        ):
            raise FreezeApprovalError("freeze records live in the Zone A ledger only")
        self.zone_a = zone_a_ledger
        try:
            self.zone_b = require_zone_b_ledger(zone_b_ledger)
        except (TypeError, ZoneAccessDeniedError):
            raise FreezeApprovalError("a Zone B ledger is required to verify the chain") from None

    # -- generic reads
    def events(self, event_type: str, **filters: Any) -> list[dict[str, Any]]:
        return self.zone_a.query_events(
            filters={"event_type": event_type, **filters}, limit=_MAX_EVENTS
        )

    def events_for_card(self, event_type: str, card_id: str) -> list[dict[str, Any]]:
        return [row for row in self.events(event_type) if _payload(row).get("card_id") == card_id]

    # -- freeze
    def registration_for(self, cohort_id: str) -> Any:
        try:
            registration = load_registration(self.zone_b, cohort_id)
        except PolicyViolationError:
            raise FreezeApprovalError("the Zone B registration is conflicting") from None
        if registration is None:
            raise FreezeApprovalError("no human-approved Zone B registration for the cohort")
        return registration

    def verify_freeze(self, bundle: FrozenBundle13) -> _VerifiedFreeze:
        """The one FROZEN record that equals ``bundle``, re-checked against Zone B."""
        digest = bundle_hash(bundle)
        rows = self.events("FROZEN", spec_hash=bundle.spec_hash)
        matches = [row for row in rows if _payload(row).get("bundle_hash") == digest]
        if len(matches) != 1:
            raise FreezeApprovalError("the frozen bundle has no matching human freeze record")
        row = matches[0]
        payload = _payload(row)
        card_id, cohort_id = payload.get("card_id"), payload.get("cohort_id")
        if type(card_id) is not str or type(cohort_id) is not str:
            raise FreezeApprovalError("the freeze record is incomplete")
        if len(self.events_for_card("FROZEN", card_id)) != 1:
            raise FreezeApprovalError("conflicting freeze records for the candidate")
        if (
            row["actor"] != FREEZE_ACTOR
            or payload.get("bundle") != bundle_plain(bundle)
            or payload.get("human_approver") != bundle.approved_by_human
            or bundle.owner_and_cohort_id
            != f"owner={bundle.approved_by_human};cohort_id={cohort_id}"
        ):
            raise FreezeApprovalError("the stored freeze snapshot differs from the bundle")
        registration = self.registration_for(cohort_id)
        policy_hash = payload.get("policy_hash")
        cohort_rows = self.zone_a.query_events(
            table="cohorts", filters={"cohort_id": cohort_id}, limit=1
        )
        if (
            not cohort_rows
            or json.loads(cohort_rows[0]["payload_json"]).get("policy_hash") != policy_hash
            or registration.terms.contract_sha256 != policy_hash
            or registration.code_sha256.get(card_id) != bundle.code_hash
            or registration.approved_by != bundle.approved_by_human
        ):
            raise FreezeApprovalError("the freeze is not backed by its Zone B registration")
        is_evidence = payload.get("is_evidence")
        if not isinstance(is_evidence, dict):
            raise FreezeApprovalError("the freeze record lacks its Stage 3 evidence")
        return _VerifiedFreeze(
            card_id=card_id,
            cohort_id=cohort_id,
            campaign_id=str(row["campaign_id"]),
            silo=str(row["silo"]),
            policy_hash=str(policy_hash),
            is_evidence=is_evidence,
            event_id=str(row["event_id"]),
        )

    def authoritative_class(self, cohort_id: str, policy_hash: str) -> EvidenceClass:
        """The class T2_02 recorded for the locked cohort; missing or conflicting is refused."""
        rows = self.zone_a.query_events(
            table="exposures",
            filters={"cohort_id": cohort_id, "source": "EVIDENCE_CLASSIFICATION"},
            limit=_MAX_EVENTS,
        )
        classes: set[str] = set()
        for row in rows:
            payload = json.loads(row["payload_json"])
            if payload.get("policy_hash") != policy_hash or payload.get("evidence_class") not in (
                EvidenceClass.INDEPENDENT_OOS.value,
                EvidenceClass.HISTORICAL_PASS.value,
            ):
                raise FreezeApprovalError("an evidence classification does not match the cohort")
            classes.add(payload["evidence_class"])
        if not classes:
            raise FreezeApprovalError("the cohort has no recorded evidence classification")
        if len(classes) != 1:
            raise FreezeApprovalError("the cohort has contradictory evidence classifications")
        return EvidenceClass(classes.pop())

    # -- OOS outcome
    def release_event(self, verified: _VerifiedFreeze, release: dict[str, Any]) -> dict[str, Any]:
        """The Zone B release record that carries exactly this projection."""
        digest = canonical_json_hash(release)
        rows = self.zone_b.query_events(
            filters={"event_type": RELEASE_EVENT_TYPE, "correlation_id": verified.cohort_id},
            limit=_MAX_EVENTS,
        )
        for row in rows:
            payload = _payload(row)
            if (
                payload.get("candidate_id") == verified.card_id
                and payload.get("cohort_id") == verified.cohort_id
                and payload.get("released_sha256") == digest
                and payload.get("released") == release
            ):
                return {"event_id": row["event_id"], "payload": payload}
        raise FreezeApprovalError("the release was not recorded by the Zone B release filter")

    def verify_release(self, verified: _VerifiedFreeze, release: dict[str, Any]) -> dict[str, Any]:
        """Bind the release to the frozen registration, the judge's completion and verdict."""
        found = self.release_event(verified, release)
        verdict_id = found["payload"].get("verdict_id")
        registration = self.registration_for(verified.cohort_id)
        completion = completion_event(self.zone_b, verified.cohort_id)
        verdict = recorded_verdict(self.zone_b, str(verdict_id))
        if (
            completion is None
            or completion.get("verdict_ids", {}).get(verified.card_id) != verdict_id
            or completion.get("cohort_contract_sha256") != verified.policy_hash
            or registration.terms.contract_sha256 != verified.policy_hash
            or verdict is None
        ):
            raise FreezeApprovalError("the release is not backed by a completed Zone B evaluation")
        if "decision" in release and release["decision"] != (
            None if verdict.decision is None else verdict.decision.value
        ):
            raise FreezeApprovalError("the released decision differs from the recorded verdict")
        if (
            "evidence_class" in release
            and release["evidence_class"] != verdict.evidence_class.value
        ):
            raise FreezeApprovalError("the released class differs from the recorded verdict")
        return {"event_id": found["event_id"], "verdict_id": str(verdict_id)}

    def verify_outcome(self, bundle: FrozenBundle13) -> tuple[_VerifiedFreeze, dict[str, Any]]:
        """The single terminal OOS record of this frozen bundle, re-verified against Zone B."""
        verified = self.verify_freeze(bundle)
        records = [
            _payload(row)
            for state in (OwnLifecycleState.LIVE_PILOT_READY, OwnLifecycleState.REJECTED)
            for row in self.events_for_card(state.value, verified.card_id)
        ]
        if len(records) != 1:
            raise FreezeApprovalError("the candidate has no single recorded OOS outcome")
        outcome = records[0]
        release = _validated_release(outcome.get("release"), verified.cohort_id, verified.card_id)
        digest = bundle_hash(bundle)
        if outcome.get("bundle_hash") != digest or outcome.get(
            "release_sha256"
        ) != canonical_json_hash(release):
            raise FreezeApprovalError("the OOS outcome is not bound to this frozen bundle")
        found = self.verify_release(verified, release)
        if (
            outcome.get("zone_b_release_event_id") != found["event_id"]
            or outcome.get("zone_b_verdict_id") != found["verdict_id"]
        ):
            raise FreezeApprovalError("the OOS outcome names a different Zone B release")
        if outcome.get("evidence_class") not in _CLASSES:
            raise FreezeApprovalError("the OOS outcome records no evidence class")
        outcome["release"] = release
        return verified, outcome


# ----------------------------------------------------------------------------- workflow
class FreezeWorkflow:
    """Record the human freeze and the OOS outcome in the researcher-local Zone A ledger."""

    def __init__(
        self,
        zone_a_ledger: AppendOnlyLedger,
        cohort_mgr: LocalCohortManager,
        *,
        zone_b_ledger: AppendOnlyLedger | None = None,
        clock: Callable[[], str] = _utc_now,
    ) -> None:
        if (
            not isinstance(zone_a_ledger, AppendOnlyLedger)
            or zone_a_ledger.zone is not ZoneId.ZONE_A
        ):
            raise FreezeApprovalError("the freeze workflow records in the Zone A ledger only")
        self._ledger = zone_a_ledger
        self._cohorts = cohort_mgr
        self._zone_b = zone_b_ledger
        self._clock = clock
        self._lock = zone_a_ledger.db_path.with_suffix(".freeze.lock")

    def _chain(self) -> FreezeChain:
        if self._zone_b is None:
            raise FreezeApprovalError("a Zone B ledger is required to authorize freezes")
        return FreezeChain(self._ledger, self._zone_b)

    # ------------------------------------------------------------------ public
    def approve_freeze(
        self,
        *,
        card: HypothesisCard,
        strategy_file: Path,
        cohort_contract: CohortContract,
        human_approver: str,
    ) -> FrozenBundle13:
        """FREEZE_PENDING -> FROZEN, only against the human-approved Zone B registration."""
        approver = _display_name(human_approver)
        chain = self._chain()
        contract = CohortContract.model_validate(cohort_contract.model_dump())
        if card.card_id not in contract.candidate_ids:
            raise FreezeApprovalError("the card is not a candidate of the locked cohort")
        policy_hash = canonical_json_hash(contract)
        locked = self._ledger.query_events(
            table="cohorts", filters={"cohort_id": contract.cohort_id}, limit=1
        )
        if not locked:
            raise FreezeApprovalError("the cohort is not pre-registered in the local ledger")
        if json.loads(locked[0]["payload_json"]).get("policy_hash") != policy_hash:
            raise FreezeApprovalError(
                "the cohort contract differs from the locked pre-registration"
            )
        try:
            code = Path(strategy_file).read_bytes()
        except OSError:
            raise FreezeApprovalError("the strategy file cannot be read") from None
        code_hash = hashlib.sha256(code).hexdigest()
        spec_hash = compute_spec_hash(card)
        registration = chain.registration_for(contract.cohort_id)
        if (
            registration.terms.contract_sha256 != policy_hash
            or registration.code_sha256.get(card.card_id) != code_hash
            or registration.approved_by != approver
        ):
            raise FreezeApprovalError(
                "no human approval in Zone B matches this approver, contract and code"
            )
        campaign = card.campaign_id or contract.evidence_scope.get("campaign_id")
        if not isinstance(campaign, str) or not campaign.strip():
            raise FreezeApprovalError("the freeze needs a campaign_id on the card or cohort scope")
        pending_at, is_evidence = self._stage3_evidence(chain, card, campaign, spec_hash, code_hash)
        now = self._clock()
        frozen_at = _parse(now, "freeze time")
        if frozen_at < pending_at:
            raise FreezeApprovalError("the freeze precedes the FREEZE_PENDING record")
        if frozen_at >= _parse(contract.evaluation_at, "evaluation_at"):
            raise FreezeApprovalError("a candidate must be frozen before its evaluation_at")

        scope = contract.evidence_scope
        instruments = scope.get("instruments")
        benchmark = card.primary_estimand.get("benchmark")
        seed = is_evidence["seed"]
        bundle = FrozenBundle13(
            spec_hash=spec_hash,
            code_hash=code_hash,
            feature_pipeline_hash=canonical_json_hash(
                {"data_requirements": [dict(item) for item in card.data_requirements]}
            ),
            parameters={
                "representation": card.representation,
                "activation_regime": card.activation_regime,
                "operators": list(card.operators),
                "minimal_trade_representation": card.minimal_trade_representation,
            },
            universe=[str(item) for item in instruments] if isinstance(instruments, list) else [],
            windows={
                "evaluation_window": dict(contract.evaluation_window),
                "evidence_scope": dict(scope),
                "evaluation_at": contract.evaluation_at,
            },
            costs_and_fill_policy=_cost_policy(card, contract),
            seed_and_env={
                "is_seed": seed,
                "is_run_id": is_evidence["run_id"],
                "oos_seed": "UNKNOWN",
                "python": sys.version.split()[0],
                "platform": platform.platform(),
            },
            benchmark=benchmark if isinstance(benchmark, str) and benchmark.strip() else "NONE",
            estimands={
                "primary_estimand": dict(card.primary_estimand),
                "primary_endpoint": contract.primary_endpoint,
                "statistics": list(contract.statistics),
            },
            thresholds=dict(contract.criteria),
            family_and_trials={
                "root_id": card.root_id,
                "candidate_ids": list(contract.candidate_ids),
                "test_count": contract.test_count,
                "adjustment": contract.adjustment,
                "alpha_allocation": dict(contract.alpha_allocation),
            },
            release_rule={
                "release_fields": list(contract.release_fields),
                "release_at": contract.release_at,
                "reporting_rule": contract.reporting_rule,
            },
            owner_and_cohort_id=f"owner={approver};cohort_id={contract.cohort_id}",
            knowledge_and_peer_snapshot=card.context_snapshot_id or "NONE",
            frozen_at_utc=now,
            approved_by_human=approver,
        )
        with exclusive_file_lock(self._lock):
            if chain.events_for_card("FROZEN", card.card_id):
                raise FreezeApprovalError("the card is already frozen")
            self._append(
                OwnLifecycleState.FROZEN,
                key=f"own_freeze:{card.card_id}",
                campaign_id=campaign,
                silo=card.silo.value,
                spec_hash=spec_hash,
                payload={
                    "card_id": card.card_id,
                    "cohort_id": contract.cohort_id,
                    "from_state": OwnLifecycleState.FREEZE_PENDING.value,
                    "to_state": OwnLifecycleState.FROZEN.value,
                    "human_approver": approver,
                    "policy_hash": policy_hash,
                    "bundle": bundle_plain(bundle),
                    "bundle_hash": bundle_hash(bundle),
                    "is_evidence": is_evidence,
                },
            )
        return bundle

    def finalize_oos_and_mark_ready(
        self,
        *,
        frozen_bundle: FrozenBundle13,
        filtered_release: dict[str, Any],
        evidence_class: EvidenceClass,
    ) -> OwnLifecycleState:
        """OOS_EVALUATED -> LIVE_PILOT_READY on a recorded ADVANCE with usable evidence, else REJECTED.

        The release must be the projection the Zone B Release Filter recorded for this frozen
        candidate. Missing decisions and unevaluated evidence reject, each with its own reason.
        """
        chain = self._chain()
        verified = chain.verify_freeze(frozen_bundle)
        if not isinstance(evidence_class, EvidenceClass):
            raise FreezeApprovalError("evidence_class must be an EvidenceClass")
        release = _validated_release(filtered_release, verified.cohort_id, verified.card_id)
        found = chain.verify_release(verified, release)
        authoritative = chain.authoritative_class(verified.cohort_id, verified.policy_hash)
        released = release.get("evidence_class")
        decision = release.get("decision")

        if EvidenceClass.NOT_EVALUATED in (evidence_class, released):
            if evidence_class.value != released and released is not None:
                raise FreezeApprovalError("evidence_class disagrees with the released class")
            recorded, reason = EvidenceClass.NOT_EVALUATED, _REJECT_NOT_EVALUATED
        else:
            if evidence_class is not authoritative or released not in (None, authoritative.value):
                raise FreezeApprovalError(
                    "evidence_class disagrees with the class recorded for the cohort"
                )
            recorded, reason = authoritative, None
            if decision is None:
                reason = _REJECT_WITHHELD
            elif decision != "ADVANCE":
                reason = _REJECT_NOT_ADVANCE
        state = OwnLifecycleState.LIVE_PILOT_READY if reason is None else OwnLifecycleState.REJECTED
        with exclusive_file_lock(self._lock):
            for terminal in (OwnLifecycleState.LIVE_PILOT_READY, OwnLifecycleState.REJECTED):
                if chain.events_for_card(terminal.value, verified.card_id):
                    raise FreezeApprovalError(
                        "the OOS outcome of this frozen candidate is recorded"
                    )
            try:
                self._append(
                    state,
                    key=f"own_oos:{bundle_hash(frozen_bundle)}",
                    campaign_id=verified.campaign_id,
                    silo=verified.silo,
                    spec_hash=frozen_bundle.spec_hash,
                    payload={
                        "card_id": verified.card_id,
                        "cohort_id": verified.cohort_id,
                        "from_state": OwnLifecycleState.OOS_EVALUATED.value,
                        "to_state": state.value,
                        "evidence_class": recorded.value,
                        "decision": decision,
                        "rejection_reason": reason,
                        "release": release,
                        "release_sha256": canonical_json_hash(release),
                        "zone_b_release_event_id": found["event_id"],
                        "zone_b_verdict_id": found["verdict_id"],
                        "bundle_hash": bundle_hash(frozen_bundle),
                        "policy_hash": verified.policy_hash,
                    },
                )
            except AppendOnlyViolationError:
                raise FreezeApprovalError("a conflicting OOS outcome is already recorded") from None
        return state

    # ------------------------------------------------------------------ helpers
    def _stage3_evidence(
        self,
        chain: FreezeChain,
        card: HypothesisCard,
        campaign: str,
        spec_hash: str,
        code_hash: str,
    ) -> tuple[datetime, dict[str, Any]]:
        """The one pending record and the passing Stage 3 run bound to this exact candidate."""
        pending = chain.events_for_card("FREEZE_PENDING", card.card_id)
        if len(pending) != 1:
            raise FreezeApprovalError("the card needs exactly one FREEZE_PENDING record")
        row = pending[0]
        if row["campaign_id"] != campaign or row["silo"] != card.silo.value:
            raise FreezeApprovalError("the FREEZE_PENDING record names another campaign or silo")
        verdict_id = _payload(row).get("verdict_id")
        if type(verdict_id) is not str:
            raise FreezeApprovalError("the FREEZE_PENDING record names no Stage 3 verdict")
        verdicts = self._ledger.query_events(
            table="verdicts", filters={"verdict_id": verdict_id}, limit=2
        )
        if len(verdicts) != 1:
            raise FreezeApprovalError("the FREEZE_PENDING record names no Stage 3 verdict")
        verdict = verdicts[0]
        if (
            verdict["card_id"] != card.card_id
            or verdict["card_version"] != card.version
            or verdict["campaign_id"] != campaign
            or verdict["stage"] != 3
            or verdict["execution_status"] != "VALID"
            or verdict["evidence_status"] != "SUPPORTED_IN_SCOPE"
            or verdict["decision"] != "ADVANCE"
        ):
            raise FreezeApprovalError("the Stage 3 verdict does not pass for this card version")
        runs = self._ledger.query_events(
            table="runs", filters={"run_id": verdict["run_id"]}, limit=2
        )
        if len(runs) != 1:
            raise FreezeApprovalError("the Stage 3 verdict has no single run record")
        run = runs[0]
        if (
            run["card_id"] != card.card_id
            or run["card_version"] != card.version
            or run["campaign_id"] != campaign
            or run["spec_hash"] != spec_hash
            or run["code_hash"] != code_hash
            or run["execution_status"] != "VALID"
        ):
            raise FreezeApprovalError("the Stage 3 run is not bound to this spec and code")
        trial_rows = self._ledger.query_events(
            table="trials", filters={"run_id": run["run_id"]}, limit=_MAX_EVENTS
        )
        trials: Any = (
            {
                "N_raw": sum(int(t["N_raw"]) for t in trial_rows),
                "N_unique": sum(int(t["N_unique"]) for t in trial_rows),
                "N_hypothesis": sum(int(t["N_hypothesis"]) for t in trial_rows),
            }
            if trial_rows
            else "UNKNOWN"
        )
        stored = json.loads(verdict["payload_json"])
        evidence = {
            "verdict_id": verdict_id,
            "run_id": run["run_id"],
            "attempt": run["attempt"],
            "seed": run["seed"] if run["seed"] is not None else "UNKNOWN",
            "metrics": stored.get("metrics", {}),
            "uncertainty": stored.get("uncertainty", {}),
            "trials": trials,
        }
        if not evidence["metrics"]:
            raise FreezeApprovalError("the Stage 3 verdict records no metrics")
        return _parse(row["event_timestamp_utc"], "FREEZE_PENDING timestamp"), evidence

    def _append(
        self,
        state: OwnLifecycleState,
        *,
        key: str,
        campaign_id: str,
        silo: str,
        spec_hash: str,
        payload: dict[str, Any],
    ) -> None:
        self._ledger.append_event(
            LedgerEvent.model_validate(
                {
                    "event_id": key,
                    "event_type": state.value,
                    "timestamp": self._clock(),
                    "actor": FREEZE_ACTOR,
                    "node_id": str(payload["card_id"]),
                    "campaign_id": campaign_id,
                    "silo": silo,
                    "spec_hash": spec_hash,
                    "policy_version": FREEZE_POLICY_VERSION,
                    "visibility": "LOCAL",
                    "correlation_id": str(payload["cohort_id"]),
                    "idempotency_key": key,
                    "payload": payload,
                }
            )
        )
