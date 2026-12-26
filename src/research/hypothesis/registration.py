"""Mandate policy, canonical spec hash and the root-level spec lock (D-13, H03, 09 §3.6).

The refinement cap is counted per hypothesis ``root_id`` inside a campaign, from the Zone A
ledger itself: a regenerated Card version, or a new ``card_id`` on the same root, is a
refinement and cannot reset the count. Each registration claims the next per-root ordinal
through the ledger's idempotency table, so two concurrent registrations of the same root
cannot both take the last refinement slot.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from core.clock import utc_now_iso
from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import AppendOnlyViolationError, PolicyViolationError, SchemaValidationError
from core.paths import REPO_ROOT
from core.schemas import HypothesisCard, LedgerEvent, ResearchMandate
from registry.ledger import AppendOnlyLedger
from research.hypothesis.card_validator import validate_hypothesis_card
from research.hypothesis.similarity import COMPARISONS

__all__ = [
    "DEFAULT_MANDATE_DIR",
    "InvalidCardError",
    "MandatePolicy",
    "RefinementLimitExceededError",
    "compute_eval_contract_hash",
    "compute_spec_hash",
    "load_mandate_policy",
    "register_and_lock_spec",
    "resolve_mandate_policy",
]

DEFAULT_MANDATE_DIR: Final = REPO_ROOT / "policies" / "mandates"
SPEC_LOCKED_EVENT: Final = "SPEC_LOCKED"
_ACTOR: Final = "research.hypothesis.registration"
_NODE_ID: Final = "local_researcher"
_VISIBILITY: Final = "LOCAL"
_QUERY_LIMIT: Final = 100_000
# Fields that define what is executed and measured. Narrative fields (mechanism text,
# competing explanations, falsifier wording) and lineage/identity fields are excluded.
_SPEC_FIELDS: Final = (
    "silo",
    "lane",
    "representation",
    "profiles",
    "activation_regime",
    "primary_estimand",
    "minimal_trade_representation",
    "data_requirements",
    "proxy_binding",
    "complexity",
)


class RefinementLimitExceededError(PolicyViolationError):
    """A hypothesis root already used its campaign refinement budget (09 §3.6)."""


class InvalidCardError(PolicyViolationError):
    """A Card failed 09 §3.2 validation and cannot be registered (INVALID_CARD)."""


# ----------------------------------------------------------------------------- policy model
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class MandateFocus(_Strict):
    min_horizon_seconds: float = Field(gt=0)
    latency_competition_max_seconds: float = Field(gt=0)
    profiles: list[dict[str, str]] = Field(default_factory=list)


class MandateOOS(_Strict):
    start_utc: str
    allowed_in_zone_a: Literal[False]


class MandateCost(_Strict):
    factsheet: str
    stage_3_primary_cost_model: str = Field(pattern=r"\S")
    reference_cost_models: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def primary_is_not_reference(self) -> MandateCost:
        if self.stage_3_primary_cost_model in self.reference_cost_models:
            raise ValueError("the Stage 3 primary cost model cannot be a reference column")
        return self


class RefutationCriteria(_Strict):
    metric: Literal["net_sharpe_annualized"]
    min_economic_effect: float
    confidence_level: float = Field(gt=0, lt=1)


class CrossSectionCriteria(_Strict):
    """What a strategy that compares symbols must show besides its net result."""

    min_symbols: int = Field(ge=2)
    positive_months: int = Field(ge=1)
    of_months: int = Field(ge=1)
    min_days: int = Field(ge=1)
    min_day_share: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def _months_fit(self) -> CrossSectionCriteria:
        if self.positive_months > self.of_months:
            raise ValueError("positive_months must not exceed of_months")
        return self


class MandateThresholds(_Strict):
    economic_rule: Literal["CALMAR_OR_SHARPE"]
    min_net_calmar: float = Field(gt=0)
    min_net_sharpe: float = Field(gt=0)
    max_drawdown_abs: float = Field(gt=0, le=1)
    selection_confidence: float = Field(gt=0, lt=1)
    cross_section: CrossSectionCriteria
    refutation: RefutationCriteria


class MandateBudgets(_Strict):
    max_refinements_per_root: int = Field(ge=0)
    max_eda_per_question: int = Field(ge=0)
    batch_k: int = Field(ge=1)
    ready_execute_m: int = Field(ge=0)


class MandatePolicy(_Strict):
    """A pre-registered campaign mandate: ``ResearchMandate`` plus its locked thresholds."""

    schema_version: str = "1.0"
    mandate: ResearchMandate
    lanes: list[str] = Field(min_length=1)
    focus: MandateFocus
    oos: MandateOOS
    cost: MandateCost
    thresholds: MandateThresholds
    budgets: MandateBudgets

    def window_bounds(self) -> tuple[datetime, datetime]:
        """Earliest start and latest end over the mandate's allowed windows (UTC)."""
        bounds = [_window(window) for window in self.mandate.allowed_windows]
        return min(start for start, _ in bounds), max(end for _, end in bounds)


def _utc(value: object, name: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise PolicyViolationError(f"{name} must be an ISO-8601 UTC timestamp ending in Z")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise PolicyViolationError(f"{name} must carry a UTC offset")
    return parsed.astimezone(UTC)


def _window(window: dict[str, Any]) -> tuple[datetime, datetime]:
    start = _utc(window.get("start_utc"), "allowed_windows.start_utc")
    end = _utc(window.get("end_utc"), "allowed_windows.end_utc")
    if end < start:
        raise PolicyViolationError(f"allowed window ends before it starts: {window!r}")
    return start, end


def load_mandate_policy(path: Path) -> MandatePolicy:
    """Load and validate a mandate YAML; refuse Zone A mandates that reach OOS (2025+)."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    try:
        policy = MandatePolicy.model_validate(raw)
    except ValidationError as exc:
        raise SchemaValidationError(f"invalid mandate policy {path}: {exc}") from exc
    if policy.mandate.zone is not ZoneId.ZONE_A:
        raise PolicyViolationError(f"{path}: an Own EVRL-Lite mandate must be Zone A")
    if not policy.mandate.allowed_windows:
        raise PolicyViolationError(f"{path}: the mandate must pre-register evaluation windows")
    oos_start = _utc(policy.oos.start_utc, "oos.start_utc")
    for window in policy.mandate.allowed_windows:
        _, end = _window(window)
        if end >= oos_start:
            raise PolicyViolationError(
                f"{path}: window {window.get('window')!r} reaches the OOS period "
                f"({policy.oos.start_utc}), which Zone A may not evaluate"
            )
    return policy


def resolve_mandate_policy(
    mandate: ResearchMandate, *, policy_dir: Path = DEFAULT_MANDATE_DIR
) -> MandatePolicy:
    """Return the pre-registered policy whose mandate equals ``mandate`` exactly.

    A mandate that is not on file, or that differs from the file in any field, is refused:
    thresholds cannot be supplied or loosened by the caller.
    """
    if not isinstance(mandate, ResearchMandate):
        raise TypeError(f"mandate must be a ResearchMandate, got {type(mandate).__name__}")
    matches = [
        policy
        for policy in (load_mandate_policy(p) for p in sorted(Path(policy_dir).glob("*.yaml")))
        if policy.mandate.mandate_id == mandate.mandate_id
    ]
    if len(matches) != 1:
        raise PolicyViolationError(
            f"mandate {mandate.mandate_id!r} must be pre-registered exactly once in {policy_dir}, "
            f"found {len(matches)}"
        )
    policy = matches[0]
    if policy.mandate != mandate:
        raise PolicyViolationError(
            f"mandate {mandate.mandate_id!r} differs from its pre-registered policy file"
        )
    return policy


# ----------------------------------------------------------------------------- hashing
def _normalize_text(value: str) -> str:
    return " ".join(value.split())


def compute_spec_hash(card: HypothesisCard) -> str:
    """Canonical hash of the executable spec, independent of ids, lineage and narrative."""
    dump = card.model_dump(mode="json", exclude_none=False)
    spec: dict[str, Any] = {field: dump[field] for field in _SPEC_FIELDS}
    spec["minimal_trade_representation"] = _normalize_text(card.minimal_trade_representation)
    spec["cost_basis"] = dump["cost_feasibility"]["basis"]
    if (card.map_cell or {}).get("compare") == COMPARISONS[1]:
        spec["compare"] = COMPARISONS[1]  # it adds the rank test to the judgement
    return canonical_json_hash(spec)


def compute_eval_contract_hash(policy: MandatePolicy) -> str:
    """Hash of the evaluation contract: data, windows, cost model and thresholds."""
    mandate = policy.mandate
    return canonical_json_hash(
        {
            "mandate_id": mandate.mandate_id,
            "campaign_id": mandate.campaign_id,
            "policy_version": mandate.policy_version,
            "allowed_dataset_ids": sorted(mandate.allowed_dataset_ids),
            "allowed_windows": mandate.allowed_windows,
            "cost_model": policy.cost.stage_3_primary_cost_model,
            "thresholds": policy.thresholds.model_dump(mode="json"),
        }
    )


# ----------------------------------------------------------------------------- registration
def _append_lock_event(ledger: AppendOnlyLedger, lock: dict[str, Any]) -> None:
    ledger.append_event(
        LedgerEvent(
            event_id=lock["lock_id"],
            event_type=SPEC_LOCKED_EVENT,
            timestamp=utc_now_iso(),
            actor=_ACTOR,
            node_id=_NODE_ID,
            campaign_id=lock["campaign_id"],
            silo=lock["silo"],
            spec_hash=lock["spec_hash"],
            policy_version=lock["policy_version"],
            visibility=_VISIBILITY,
            correlation_id=lock["root_id"],
            idempotency_key=lock["lock_id"],
            payload=lock,
        )
    )


def _check_scope(card: HypothesisCard, policy: MandatePolicy, ledger: AppendOnlyLedger) -> str:
    mandate = policy.mandate
    if ledger.zone is not mandate.zone:
        raise PolicyViolationError(
            f"mandate {mandate.mandate_id!r} is {mandate.zone.value}, ledger is {ledger.zone.value}"
        )
    ok, reasons = validate_hypothesis_card(card)
    if not ok:
        raise InvalidCardError("; ".join(reasons))
    if card.silo is not mandate.silo:
        raise PolicyViolationError(
            f"card {card.card_id!r} is silo {card.silo.value}, mandate is {mandate.silo.value}"
        )
    campaign_id = card.campaign_id or mandate.campaign_id
    if campaign_id != mandate.campaign_id:
        raise PolicyViolationError(
            f"card {card.card_id!r} names campaign {campaign_id!r}, mandate is "
            f"{mandate.campaign_id!r}"
        )
    if card.lane not in policy.lanes:
        raise PolicyViolationError(f"lane {card.lane!r} is outside mandate lanes {policy.lanes}")
    return campaign_id


def register_and_lock_spec(
    card: HypothesisCard,
    *,
    mandate: ResearchMandate,
    ledger: AppendOnlyLedger,
    is_refinement: bool = False,
) -> tuple[str, str]:
    """Register ``card`` and lock its spec in the Zone A ledger; return ``(spec_hash, lock_id)``.

    Any registration after the first on a root, any ``version > 1`` and any caller-flagged
    refinement counts against ``budgets.max_refinements_per_root``; at the cap
    ``RefinementLimitExceededError`` is raised and nothing is written. Re-registering the
    identical Card version returns the original lock; a different Card under the same
    ``(card_id, version)`` is an append-only violation.
    """
    if not isinstance(is_refinement, bool):
        raise TypeError("is_refinement must be a bool")
    policy = resolve_mandate_policy(mandate)
    campaign_id = _check_scope(card, policy, ledger)

    spec_hash = compute_spec_hash(card)
    eval_contract_hash = compute_eval_contract_hash(policy)
    card_json = card.model_dump(mode="json", exclude_none=False)
    card_hash = canonical_json_hash(card_json)
    lock_id = "lock_" + canonical_json_hash(
        {
            "card_id": card.card_id,
            "version": card.version,
            "root_id": card.root_id,
            "campaign_id": campaign_id,
            "spec_hash": spec_hash,
            "card_hash": card_hash,
            "eval_contract_hash": eval_contract_hash,
        }
    )

    existing = ledger.query_events(
        table="cards", filters={"card_id": card.card_id, "version": card.version}
    )
    if existing:
        stored = json.loads(existing[0]["payload_json"]).get("lock", {})
        if stored.get("lock_id") != lock_id:
            raise AppendOnlyViolationError(
                f"card {card.card_id!r} v{card.version} is already locked with a different spec"
            )
        _append_lock_event(ledger, stored)  # idempotent; heals a lock event lost mid-write
        return spec_hash, lock_id

    prior = ledger.query_events(
        table="cards",
        filters={"root_id": card.root_id, "campaign_id": campaign_id},
        limit=_QUERY_LIMIT,
    )
    refinement = is_refinement or card.version > 1 or bool(prior)
    used = ledger.get_card_refinement_count(card.root_id, campaign_id)
    cap = policy.budgets.max_refinements_per_root
    if refinement and used >= cap:
        raise RefinementLimitExceededError(
            f"root {card.root_id!r} in campaign {campaign_id!r} already has {used} "
            f"refinement(s); the cap is {cap} (card {card.card_id!r} v{card.version})"
        )

    lock: dict[str, Any] = {
        "lock_id": lock_id,
        "card_id": card.card_id,
        "version": card.version,
        "root_id": card.root_id,
        "campaign_id": campaign_id,
        "silo": card.silo.value,
        "mandate_id": mandate.mandate_id,
        "policy_version": mandate.policy_version,
        "spec_hash": spec_hash,
        "card_hash": card_hash,
        "eval_contract_hash": eval_contract_hash,
        "is_refinement": refinement,
        "refinements_used_before": used,
        "max_refinements_per_root": cap,
        "cost_model": policy.cost.stage_3_primary_cost_model,
        "thresholds": policy.thresholds.model_dump(mode="json"),
        "allowed_windows": mandate.allowed_windows,
    }
    ledger.insert_record(
        "cards",
        {
            "card_id": card.card_id,
            "version": card.version,
            "root_id": card.root_id,
            "parents_json": list(card.parents),
            "campaign_id": campaign_id,
            "cycle_id": card.cycle_id,
            "slot": None if card.slot is None else str(card.slot),
            "silo": card.silo.value,
            "lane": card.lane,
            "entry_mode": card.entry_mode,
            "representation": card.representation,
            "lifecycle_state": "REGISTERED",
            "spec_hash": spec_hash,
            "is_refinement": refinement,
            "route": None if card.slot is None else str(card.slot),
            "operator": "+".join(card.operators) or None,
            "model_manifest": card.model_manifest_id,
            "payload_json": {"lock": lock, "card": card_json},
        },
        # One ordinal per root registration: a concurrent writer racing for the same slot
        # gets AppendOnlyViolationError instead of silently exceeding the cap.
        idempotency_key=f"root_registration:{campaign_id}:{card.root_id}:{len(prior)}",
    )
    _append_lock_event(ledger, lock)
    return spec_hash, lock_id
