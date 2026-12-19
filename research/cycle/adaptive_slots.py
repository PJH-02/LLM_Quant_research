"""Deterministic campaign-bound slot allocation for Full EVRL."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any

from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import ZoneAccessDeniedError
from registry.ledger import AppendOnlyLedger

from .slot_allocator import EVRL_LITE_DEFAULT_SLOTS, FixedSlotAllocator

_MIN_CARDS = 30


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


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _performance(row: dict[str, Any]) -> tuple[float, float, float, float] | None:
    cards = _number(row.get("cards_generated"))
    if cards is None or cards < _MIN_CARDS:
        return None
    survivors = _number(row.get("stage2_survivors"))
    cost = _number(row.get("compute_cost"))
    valid = _number(row.get("valid_card_ratio"))
    similar = _number(row.get("similar_link_ratio"))
    if survivors is None or cost is None or valid is None or similar is None:
        return None
    if not (0 <= survivors <= cards and cost > 0 and 0 <= valid <= 1 and 0 <= similar <= 1):
        return None
    return cards, survivors / cost, valid, 1.0 - similar


def _concentration(rows: list[dict[str, Any]]) -> dict[str, int]:
    by_route: dict[str, Counter[str]] = defaultdict(Counter)
    for row in rows:
        route = row.get("route")
        family_counts = row.get("mechanism_family_counts", {})
        if route in EVRL_LITE_DEFAULT_SLOTS:
            by_route[route].update(family_counts)
    total: Counter[str] = Counter()
    for counts in by_route.values():
        total.update(counts)
    if not total or max(total.values()) <= 0:
        raise ValueError("concentration adjustment requires mechanism family counts by route")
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
        if concentration_share > concentration_cap:
            concentration = _concentration(process_stats)
            donors = [route for route, count in slots.items() if count > 1]
            if donors:
                donor = min(donors, key=lambda route: (-concentration.get(route, 0), route))
                recipient = "R05" if donor == "OPEN_DISCOVERY" else "OPEN_DISCOVERY"
                slots[donor] -= 1
                slots[recipient] += 1
                touched.update((donor, recipient))

        arms: dict[str, list[tuple[float, float, float, float]]] = defaultdict(list)
        for row in process_stats:
            route = row.get("route")
            if route in slots and route not in touched:
                score = _performance(row)
                if score is not None:
                    arms[route].append(score)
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
