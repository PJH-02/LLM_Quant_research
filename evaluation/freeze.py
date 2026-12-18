"""Human freeze approval and OOS finalization for the Own lifecycle (T2_03, 03 §6.2-6.3, R-12).

``FREEZE_PENDING -> FROZEN`` happens only through ``FreezeWorkflow.approve_freeze`` with a human
approver; the 13-item bundle is written to the append-only Zone A ledger together with its hash.
``finalize_oos_and_mark_ready`` maps a Release Filter output to ``LIVE_PILOT_READY`` or
``REJECTED`` and nothing else (UD-01, UD-03): there is no shadow, pilot, export or queue state.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from core.contracts import EvidenceClass, OwnLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError
from core.schemas import CohortContract, HypothesisCard, LedgerEvent
from evaluation.cohort import LocalCohortManager
from registry.ledger import AppendOnlyLedger

__all__ = [
    "FREEZE_ACTOR",
    "FREEZE_POLICY_VERSION",
    "FreezeApprovalError",
    "FreezeWorkflow",
    "FrozenBundle13",
    "bundle_hash",
]

FREEZE_ACTOR: Final = "own.freeze_workflow"
FREEZE_POLICY_VERSION: Final = "own_freeze_workflow/1.0"
_NON_HUMAN_TOKENS: Final = frozenset(
    {
        "llm",
        "ai",
        "agent",
        "assistant",
        "bot",
        "claude",
        "codex",
        "agy",
        "gemini",
        "gpt",
        "opus",
        "sonnet",
        "orchestrator",
        "system",
        "auto",
        "automated",
        "scheduler",
        "unknown",
        "none",
    }
)
_TOKEN: Final = re.compile(r"[a-z0-9]+")
_FINAL_STATES: Final = (OwnLifecycleState.LIVE_PILOT_READY, OwnLifecycleState.REJECTED)
_MAX_EVENTS: Final = 100_000


class FreezeApprovalError(PolicyViolationError):
    """A freeze or OOS finalization lacks a human approval, a record or a consistent input."""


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


def bundle_hash(bundle: FrozenBundle13) -> str:
    """Canonical hash of every bundle field (the frozen snapshot identity)."""
    return canonical_json_hash(asdict(bundle))


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads(row["payload_json"])
    if not isinstance(payload, dict):
        raise FreezeApprovalError("ledger event payload is not an object")
    return payload


def _require_human(approver: object) -> str:
    if not isinstance(approver, str) or not approver.strip():
        raise FreezeApprovalError("freeze requires a named human approver (R-12)")
    tokens = set(_TOKEN.findall(approver.casefold()))
    if tokens & _NON_HUMAN_TOKENS or not tokens:
        raise FreezeApprovalError("freeze approval must come from a human, not an AI or system")
    return approver.strip()


class FreezeWorkflow:
    """Record the human freeze and the OOS outcome in the researcher-local Zone A ledger."""

    def __init__(
        self,
        zone_a_ledger: AppendOnlyLedger,
        cohort_mgr: LocalCohortManager,
        *,
        clock: Callable[[], str] = _utc_now,
    ) -> None:
        if zone_a_ledger.zone is not ZoneId.ZONE_A:
            raise FreezeApprovalError("the freeze workflow records in the Zone A ledger only")
        self._ledger = zone_a_ledger
        self._cohorts = cohort_mgr
        self._clock = clock

    # ------------------------------------------------------------------ public
    def approve_freeze(
        self,
        *,
        card: HypothesisCard,
        strategy_file: Path,
        cohort_contract: CohortContract,
        human_approver: str,
    ) -> FrozenBundle13:
        """FREEZE_PENDING -> FROZEN. Without a human approver nothing is recorded."""
        approver = _require_human(human_approver)
        contract = CohortContract.model_validate(cohort_contract.model_dump())
        if card.card_id not in contract.candidate_ids:
            raise FreezeApprovalError("the card is not a candidate of the locked cohort")
        locked = self._ledger.query_events(
            table="cohorts", filters={"cohort_id": contract.cohort_id}, limit=1
        )
        if not locked:
            raise FreezeApprovalError("the cohort is not pre-registered in the local ledger")
        if json.loads(locked[0]["payload_json"]).get("policy_hash") != canonical_json_hash(
            contract
        ):
            raise FreezeApprovalError(
                "the cohort contract differs from the locked pre-registration"
            )
        if not self._has_event("FREEZE_PENDING", card.card_id):
            raise FreezeApprovalError("the card has no FREEZE_PENDING record")
        if self._has_event("FROZEN", card.card_id):
            raise FreezeApprovalError("the card is already frozen")
        try:
            code = Path(strategy_file).read_bytes()
        except OSError as exc:
            raise FreezeApprovalError("the strategy file cannot be read") from exc

        scope = contract.evidence_scope
        instruments = scope.get("instruments")
        estimand = card.primary_estimand.get("benchmark")
        bundle = FrozenBundle13(
            spec_hash=canonical_json_hash(card),
            code_hash=hashlib.sha256(code).hexdigest(),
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
            costs_and_fill_policy=dict(contract.cost_basis),
            seed_and_env={
                "seed": "UNKNOWN",
                "python": sys.version.split()[0],
                "platform": platform.platform(),
            },
            benchmark=estimand if isinstance(estimand, str) and estimand.strip() else "NONE",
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
            frozen_at_utc=self._clock(),
            approved_by_human=approver,
        )
        self._record(
            OwnLifecycleState.FROZEN,
            card=card,
            campaign_id=self._campaign(card, contract),
            spec_hash=bundle.spec_hash,
            key=f"own_freeze:{card.card_id}",
            payload={
                "card_id": card.card_id,
                "cohort_id": contract.cohort_id,
                "from_state": OwnLifecycleState.FREEZE_PENDING.value,
                "to_state": OwnLifecycleState.FROZEN.value,
                "human_approver": approver,
                "bundle": asdict(bundle),
                "bundle_hash": bundle_hash(bundle),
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
        """OOS_EVALUATED -> LIVE_PILOT_READY on an ADVANCE with usable evidence, else REJECTED.

        Missing or unreadable release fields fail closed to REJECTED; no queue is created.
        """
        frozen = self._frozen_event(frozen_bundle)
        card_id, cohort_id = frozen["card_id"], frozen["cohort_id"]
        if not isinstance(evidence_class, EvidenceClass):
            raise FreezeApprovalError("evidence_class must be an EvidenceClass")
        if filtered_release.get("cohort_id", cohort_id) != cohort_id:
            raise FreezeApprovalError("the release belongs to a different cohort")
        if filtered_release.get("candidate_id", card_id) != card_id:
            raise FreezeApprovalError("the release belongs to a different candidate")
        released_class = filtered_release.get("evidence_class", evidence_class.value)
        if released_class != evidence_class.value:
            raise FreezeApprovalError("evidence_class disagrees with the released evidence class")
        for state in _FINAL_STATES:
            if self._has_event(state.value, card_id):
                raise FreezeApprovalError("the OOS outcome of this frozen candidate is recorded")

        decision = filtered_release.get("decision")
        usable = evidence_class in (EvidenceClass.INDEPENDENT_OOS, EvidenceClass.HISTORICAL_PASS)
        passed = usable and decision == "ADVANCE"
        state = OwnLifecycleState.LIVE_PILOT_READY if passed else OwnLifecycleState.REJECTED
        self._record(
            state,
            card=None,
            campaign_id=frozen["campaign_id"],
            spec_hash=frozen_bundle.spec_hash,
            key=f"own_oos:{card_id}",
            payload={
                "card_id": card_id,
                "cohort_id": cohort_id,
                "from_state": OwnLifecycleState.OOS_EVALUATED.value,
                "to_state": state.value,
                "evidence_class": evidence_class.value,
                "decision": decision,
                "bundle_hash": bundle_hash(frozen_bundle),
            },
            silo=frozen["silo"],
        )
        return state

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _campaign(card: HypothesisCard, contract: CohortContract) -> str:
        campaign = card.campaign_id or contract.evidence_scope.get("campaign_id")
        if not isinstance(campaign, str) or not campaign.strip():
            raise FreezeApprovalError("the freeze needs a campaign_id on the card or cohort scope")
        return campaign

    def _events(self, event_type: str, **filters: Any) -> list[dict[str, Any]]:
        return self._ledger.query_events(
            filters={"event_type": event_type, **filters}, limit=_MAX_EVENTS
        )

    def _has_event(self, event_type: str, card_id: str) -> bool:
        return any(_payload(row).get("card_id") == card_id for row in self._events(event_type))

    def _frozen_event(self, bundle: FrozenBundle13) -> dict[str, Any]:
        """The recorded FROZEN payload whose stored bundle hash equals this bundle's."""
        digest = bundle_hash(bundle)
        for row in self._events("FROZEN", spec_hash=bundle.spec_hash):
            payload = _payload(row)
            if payload.get("bundle_hash") == digest:
                return {
                    "card_id": payload["card_id"],
                    "cohort_id": payload["cohort_id"],
                    "campaign_id": row["campaign_id"],
                    "silo": row["silo"],
                }
        raise FreezeApprovalError("the frozen bundle has no matching human freeze record")

    def _record(
        self,
        state: OwnLifecycleState,
        *,
        card: HypothesisCard | None,
        campaign_id: str,
        spec_hash: str,
        key: str,
        payload: dict[str, Any],
        silo: str | None = None,
    ) -> None:
        resolved = card.silo.value if card is not None else silo
        if resolved is None:
            raise FreezeApprovalError("the lifecycle event needs a silo")
        self._ledger.append_event(
            LedgerEvent.model_validate(
                {
                    "event_id": f"{key}:{state.value}",
                    "event_type": state.value,
                    "timestamp": self._clock(),
                    "actor": FREEZE_ACTOR,
                    "node_id": str(payload["card_id"]),
                    "campaign_id": campaign_id,
                    "silo": resolved,
                    "spec_hash": spec_hash,
                    "policy_version": FREEZE_POLICY_VERSION,
                    "visibility": "LOCAL",
                    "correlation_id": str(payload["cohort_id"]),
                    "idempotency_key": f"{key}:{state.value}",
                    "payload": payload,
                }
            )
        )
