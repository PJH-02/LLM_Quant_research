"""Hypothesis Card validator (09 §3.2).

``validate_hypothesis_card`` re-checks a Card even if it was already built by the pydantic
schema: a ``model_copy(update=...)`` or ``model_construct`` instance skips validation, so the
rules are applied here explicitly. A failure returns ``INVALID_CARD`` reasons; the caller
counts it as a generation attempt and never as an ``N_hypothesis`` hypothesis.
``mechanism_claim == "UNRESOLVED"`` is never a reason by itself (F07).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, get_args

from pydantic import ValidationError

from core.schemas import AuxiliaryPrediction, CostFeasibility, HypothesisCard

__all__ = ["INVALID_CARD", "validate_hypothesis_card"]

INVALID_CARD: Final = "INVALID_CARD"

_ESTIMAND_KEYS: Final = ("target", "horizon", "direction", "null", "metric")
_CAPITAL_BASES: Final = frozenset({"NAV", "INVESTED_CAPITAL"})
_ORDER_TYPES: Final = frozenset({"TAKER", "MAKER", "MULTI_LEG", "CARRY"})
_PROVENANCE: Final = frozenset({"MEASURED", "ASSUMPTION", "UNKNOWN"})
_AUX_STATUSES: Final = frozenset(get_args(AuxiliaryPrediction.model_fields["status"].annotation))
_COST_METHODS: Final = frozenset(get_args(CostFeasibility.model_fields["method"].annotation))


def _reason(code: str, detail: str) -> str:
    return f"{INVALID_CARD}:{code}: {detail}"


def _blank(value: object) -> bool:
    return not isinstance(value, str) or not value.strip()


def _schema_reasons(card: HypothesisCard) -> list[str]:
    try:
        HypothesisCard.model_validate(card.model_dump(mode="python", exclude_none=False))
    except ValidationError as exc:
        return [
            _reason("SCHEMA", f"{'.'.join(str(p) for p in error['loc']) or 'card'}: {error['msg']}")
            for error in exc.errors()
        ]
    return []


def _estimand_reasons(card: HypothesisCard) -> list[str]:
    estimand = card.primary_estimand
    if not isinstance(estimand, Mapping):
        return [_reason("PRIMARY_ESTIMAND", "primary_estimand must be an object")]
    return [
        _reason("PRIMARY_ESTIMAND", f"primary_estimand.{key} is missing or blank")
        for key in _ESTIMAND_KEYS
        if _blank(estimand.get(key))
    ]


def _cost_reasons(card: HypothesisCard) -> list[str]:
    cost = card.cost_feasibility
    reasons: list[str] = []
    if getattr(cost, "method", None) not in _COST_METHODS:
        reasons.append(_reason("COST_FEASIBILITY", "cost_feasibility.method is not recognized"))
    basis: Any = getattr(cost, "basis", None)
    if not isinstance(basis, Mapping) or not basis:
        reasons.append(_reason("COST_BASIS", "cost_feasibility.basis is missing"))
    else:
        if _blank(basis.get("period")):
            reasons.append(_reason("COST_BASIS", "cost_feasibility.basis.period is missing"))
        if basis.get("capital_base") not in _CAPITAL_BASES:
            reasons.append(
                _reason(
                    "COST_BASIS",
                    "cost_feasibility.basis.capital_base must be NAV or INVESTED_CAPITAL",
                )
            )
        if basis.get("order_type") not in _ORDER_TYPES:
            reasons.append(
                _reason(
                    "COST_BASIS",
                    f"cost_feasibility.basis.order_type must be one of {sorted(_ORDER_TYPES)}",
                )
            )
    items = list(getattr(cost, "items", None) or [])
    provenance = getattr(cost, "provenance", None)
    if provenance is None and not items:
        reasons.append(
            _reason("COST_PROVENANCE", "cost_feasibility needs provenance or provenanced items")
        )
    elif provenance is not None and provenance not in _PROVENANCE:
        reasons.append(_reason("COST_PROVENANCE", "cost_feasibility.provenance is not recognized"))
    for index, item in enumerate(items):
        if getattr(item, "provenance", None) not in _PROVENANCE:
            reasons.append(
                _reason("COST_PROVENANCE", f"cost_feasibility.items[{index}] lacks provenance")
            )
        if _blank(getattr(item, "name", None)) or _blank(getattr(item, "unit", None)):
            reasons.append(
                _reason("COST_ITEM", f"cost_feasibility.items[{index}] needs a name and unit")
            )
    return reasons


def _auxiliary_reasons(card: HypothesisCard, explanation_ids: set[str]) -> list[str]:
    if not card.auxiliary_predictions:
        return [
            _reason(
                "AUXILIARY_STATUS",
                "auxiliary_predictions must declare at least one entry with an explicit status",
            )
        ]
    reasons: list[str] = []
    for index, prediction in enumerate(card.auxiliary_predictions):
        where = f"auxiliary_predictions[{index}]"
        status = getattr(prediction, "status", None)
        if status not in _AUX_STATUSES:
            reasons.append(_reason("AUXILIARY_STATUS", f"{where}.status {status!r} is invalid"))
        elif status == "MECHANISM_UNRESOLVED" and card.mechanism_claim == "SPECIFIC":
            reasons.append(
                _reason("AUXILIARY_STATUS", f"{where}.status contradicts a SPECIFIC mechanism")
            )
        for field in ("observable", "expected", "basis"):
            if _blank(getattr(prediction, field, None)):
                reasons.append(_reason("AUXILIARY_FIELD", f"{where}.{field} is missing"))
        target = getattr(prediction, "distinguishes_from", None)
        if _blank(target):
            reasons.append(_reason("AUXILIARY_FIELD", f"{where}.distinguishes_from is missing"))
        elif target not in explanation_ids:
            reasons.append(
                _reason(
                    "AUXILIARY_FIELD",
                    f"{where}.distinguishes_from {target!r} names no competing explanation",
                )
            )
    return reasons


def _mechanism_reasons(card: HypothesisCard) -> list[str]:
    explanations = list(card.competing_explanations)
    distinct = {item.id for item in explanations if not _blank(item.id)}
    non_mechanism = any(item.kind == "NON_MECHANISM" for item in explanations)
    reasons: list[str] = []
    if card.mechanism_claim == "SPECIFIC":
        if not card.mechanism:
            reasons.append(_reason("MECHANISM", "SPECIFIC mechanism_claim needs a mechanism"))
        if len(distinct) < 2:
            reasons.append(
                _reason("COMPETING", "SPECIFIC needs >= 2 competing explanations with distinct ids")
            )
    elif card.mechanism_claim != "UNRESOLVED":
        reasons.append(_reason("MECHANISM", f"mechanism_claim {card.mechanism_claim!r} invalid"))
    if not non_mechanism:
        reasons.append(
            _reason("COMPETING", "at least one NON_MECHANISM competing explanation is required")
        )
    return reasons


def validate_hypothesis_card(card: HypothesisCard) -> tuple[bool, list[str]]:
    """Apply the 09 §3.2 Card rules; return ``(True, [])`` or ``(False, INVALID_CARD reasons)``.

    Required: ``minimal_trade_representation``, ``falsification``, ``cost_feasibility``
    (basis and provenance), at least one ``auxiliary_predictions`` entry with status/basis and a complete
    ``primary_estimand``. ``UNRESOLVED`` mechanisms pass with an empty mechanism when at least
    one NON_MECHANISM competing explanation exists; ``SPECIFIC`` needs a non-empty mechanism
    and >= 2 competing explanations including a NON_MECHANISM one.
    """
    if not isinstance(card, HypothesisCard):
        return False, [_reason("SCHEMA", f"expected HypothesisCard, got {type(card).__name__}")]
    reasons: list[str] = []
    for field in ("minimal_trade_representation", "falsification"):
        if _blank(getattr(card, field, None)):
            reasons.append(_reason(field.upper(), f"{field} is required"))
    try:
        reasons.extend(_mechanism_reasons(card))
        reasons.extend(_estimand_reasons(card))
        reasons.extend(_cost_reasons(card))
        explanation_ids = {item.id for item in card.competing_explanations}
        reasons.extend(_auxiliary_reasons(card, explanation_ids))
    except (AttributeError, TypeError) as exc:
        reasons.append(_reason("SCHEMA", f"malformed card structure: {exc}"))
    if not reasons:
        # Field types and remaining constraints (e.g. version >= 1) via the schema itself.
        reasons.extend(_schema_reasons(card))
    unique = list(dict.fromkeys(reasons))
    return (not unique, unique)
