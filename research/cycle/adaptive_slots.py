"""Deterministic campaign-bound slot allocation for Full EVRL."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import Any

from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import ZoneAccessDeniedError
from registry.ledger import AppendOnlyLedger

from .slot_allocator import EVRL_LITE_DEFAULT_SLOTS, FixedSlotAllocator

_MIN_CARDS = 30


class AdaptiveSlotInputError(ValueError):
    """An observed arm cannot be used to calculate the next campaign plan."""


def _validate_slots(slots: dict[str, int]) -> None:
    if slots.keys() != EVRL_LITE_DEFAULT_SLOTS.keys():
        raise ValueError("slot route set must match the EVRL policy")
    if any(type(count) is not int or count < 1 for count in slots.values()):
        raise ValueError("every route requires a positive integer slot count")
    if slots["RANDOM"] != 1:
        raise ValueError("RANDOM must have exactly one slot")
    if sum(slots.values()) != 12:
        raise ValueError("slots must total 12")


def _fraction(value: float, name: str) -> None:
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError(f"{name} must be between zero and one")


def _number(row: dict[str, Any], field: str) -> float:
    value = row.get(field)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise AdaptiveSlotInputError(f"arm {row.get('route')!r}: {field} must be a finite number")
    return float(value)


def _performance(row: dict[str, Any]) -> tuple[float, float, float, float] | None:
    cards = row.get("cards_generated")
    if type(cards) is not int or cards < 0:
        raise AdaptiveSlotInputError(
            f"arm {row.get('route')!r}: cards_generated must be a non-negative integer"
        )
    if cards < _MIN_CARDS:
        return None
    route = row.get("route")
    survivors = row.get("stage2_survivors")
    if type(survivors) is not int or not 0 <= survivors <= cards:
        raise AdaptiveSlotInputError(
            f"arm {route!r}: stage2_survivors must be an integer from 0 to {cards}"
        )
    if row.get("compute_cost") is None:
        raise AdaptiveSlotInputError(
            f"arm {route!r}: SKIPPED_MISSING_COST: compute_cost was not measured"
        )
    cost = _number(row, "compute_cost")
    if cost <= 0:
        raise AdaptiveSlotInputError(f"arm {route!r}: compute_cost must be positive")
    valid = _number(row, "valid_card_ratio")
    similar = _number(row, "similar_link_ratio")
    for field, value in (("valid_card_ratio", valid), ("similar_link_ratio", similar)):
        if not 0 <= value <= 1:
            raise AdaptiveSlotInputError(f"arm {route!r}: {field} must be between zero and one")
    return cards, survivors / cost, valid, 1.0 - similar


def _family_counts(row: dict[str, Any]) -> Mapping[str, int]:
    counts = row.get("mechanism_family_counts", {})
    if not isinstance(counts, Mapping) or any(
        not isinstance(family, str) or not family.strip() or type(count) is not int or count < 0
        for family, count in counts.items()
    ):
        raise AdaptiveSlotInputError(
            f"arm {row.get('route')!r}: mechanism_family_counts must map family names to non-negative integers"
        )
    return counts


def _concentration(by_route: dict[str, Counter[str]]) -> dict[str, int]:
    total: Counter[str] = Counter()
    for counts in by_route.values():
        total.update(counts)
    if not total or max(total.values()) <= 0:
        raise AdaptiveSlotInputError(
            "concentration adjustment requires mechanism family counts by route"
        )
    dominant = min(total, key=lambda family: (-total[family], family))
    return {route: counts[dominant] for route, counts in by_route.items()}


class AdaptiveSlotAllocator:
    """Allocate from a fixed campaign plan and calculate a separate next plan on demand."""

    def __init__(
        self,
        slots: dict[str, int] | None = None,
        *,
        ledger: AppendOnlyLedger | None = None,
    ) -> None:
        if ledger is not None and ledger.zone is not ZoneId.ZONE_A:
            raise ZoneAccessDeniedError("adaptive slots require a Zone A ledger")
        self._slots = (EVRL_LITE_DEFAULT_SLOTS if slots is None else slots).copy()
        _validate_slots(self._slots)
        self._fixed = FixedSlotAllocator()
        self._ledger = ledger

    def compute_next_campaign_slots(
        self,
        current_slots: dict[str, int],
        process_stats: list[dict[str, Any]],
        concentration_share: float,
        *,
        concentration_cap: float = 0.40,
    ) -> dict[str, int]:
        """Calculate the next plan from closed-campaign Dev statistics.

        Concentration has priority. Compare eligible arms on Stage 2 survivors per
        compute unit, then validity, then novelty. Both transfers preserve all floors
        and each route can change by at most one slot.
        """
        _validate_slots(current_slots)
        _fraction(concentration_share, "concentration_share")
        _fraction(concentration_cap, "concentration_cap")
        slots = current_slots.copy()
        touched = {"RANDOM"}
        by_route: dict[str, Counter[str]] = defaultdict(Counter)
        arms: dict[str, list[tuple[float, float, float, float]]] = defaultdict(list)
        for row in process_stats:
            route = row.get("route")
            counts = _family_counts(row)
            score = _performance(row)
            if not isinstance(route, str) or route not in slots:
                if score is not None:
                    raise AdaptiveSlotInputError(
                        f"eligible arm route {route!r} is outside the EVRL slot policy"
                    )
                continue
            by_route[route].update(counts)
            if score is not None:
                arms[route].append(score)
        if concentration_share > concentration_cap:
            concentration = _concentration(by_route)
            donors = [route for route, count in slots.items() if count > 1]
            if donors:
                donor = min(donors, key=lambda route: (-concentration.get(route, 0), route))
                recipient = "R05" if donor == "OPEN_DISCOVERY" else "OPEN_DISCOVERY"
                slots[donor] -= 1
                slots[recipient] += 1
                touched.update((donor, recipient))

        # Mean arm-level efficiency is weighted by generated Card count; validity
        # and novelty use the same denominator across arms.
        scores = {
            route: (
                math.fsum(cards * efficiency for cards, efficiency, _, _ in metrics)
                / math.fsum(cards for cards, _, _, _ in metrics),
                math.fsum(cards * valid for cards, _, valid, _ in metrics)
                / math.fsum(cards for cards, _, _, _ in metrics),
                math.fsum(cards * novel for cards, _, _, novel in metrics)
                / math.fsum(cards for cards, _, _, _ in metrics),
            )
            for route, metrics in arms.items()
            if route not in touched
        }
        donors = [route for route in scores if slots[route] > 1]
        if donors:
            donor = min(donors, key=lambda route: (scores[route], route))
            recipient = max(sorted(scores), key=scores.__getitem__)
            if scores[recipient] > scores[donor]:
                slots[donor] -= 1
                slots[recipient] += 1
        return slots

    def allocate(
        self,
        *,
        campaign_id: str,
        cycle_idx: int,
        seed: int,
        available_map_cells: list[dict[str, Any]],
        open_contradictions: list[dict[str, Any]],
        lessons: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Use the existing seeded context and fallback rules for each route."""
        lesson_status: dict[str, str] = {}
        atom_status: dict[str, str] = {}
        if self._ledger is not None:
            # Controller supplies its active historical lessons and the FTS snapshot.
            # Resolve their current transfer status against the local ledger.
            with self._ledger._reader() as connection:
                lesson_status = dict(
                    connection.execute("SELECT lesson_id, status FROM lessons ORDER BY seq_id")
                )
                atom_status = dict(
                    connection.execute(
                        "SELECT atom_id, transfer_status FROM knowledge_atoms_meta ORDER BY seq_id"
                    )
                )

        def active(entry: dict[str, Any]) -> bool:
            return (
                lesson_status.get(entry.get("lesson_id", ""), entry.get("status", "ACTIVE"))
                == "ACTIVE"
            )

        inputs = {
            "available_map_cells": [
                cell
                for cell in available_map_cells
                if cell.get("label") != "BLOCKED"
                and atom_status.get(cell.get("atom_id", ""), cell.get("transfer_status"))
                != "SUSPECT"
            ],
            "open_contradictions": [entry for entry in open_contradictions if active(entry)],
            "lessons": [entry for entry in lessons if active(entry)],
        }
        base = self._fixed.allocate(
            campaign_id=campaign_id, cycle_idx=cycle_idx, seed=seed, **inputs
        )
        routes: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for entry in base:
            routes[entry["route"]].append(entry)
        result: list[dict[str, Any]] = []
        for route in EVRL_LITE_DEFAULT_SLOTS:
            selected = routes[route][: self._slots[route]]
            for ordinal in range(len(selected), self._slots[route]):
                extra_seed = int(
                    canonical_json_hash({"seed": seed, "route": route, "ordinal": ordinal}), 16
                )
                extra = self._fixed.allocate(
                    campaign_id=campaign_id,
                    cycle_idx=cycle_idx,
                    seed=extra_seed,
                    **inputs,
                )
                selected.append(next(item for item in extra if item["route"] == route))
            for entry in selected:
                result.append({**entry, "slot_idx": len(result) + 1})
        return result
