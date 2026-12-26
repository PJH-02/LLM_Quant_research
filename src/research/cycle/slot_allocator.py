"""Fixed EVRL-Lite slot policy and seeded context selection."""

from __future__ import annotations

import random
from typing import Any, Protocol

from core.contracts import canonical_json_hash

EVRL_LITE_DEFAULT_SLOTS: dict[str, int] = {
    "R01": 3,
    "R02_R03": 3,
    "R04": 2,
    "R06": 1,
    "R05": 1,
    "RANDOM": 1,
    "OPEN_DISCOVERY": 1,
}

_FALLBACK = {
    "R01": "R03",
    "R04": "R03",
    "R06": "R01",
    "R05": "R03",
    "OPEN_DISCOVERY": "R01",
    "R02_R03": "R03",
}
_LESSON_TYPES = {
    "DEV_POSITIVE_PATTERN",
    "BOUNDARY_CONDITION",
    "MECHANISM_EVIDENCE",
    "COMPETING_EVIDENCE",
    "CLOSED_SCOPE",
    "ECONOMIC_REJECT",
}
# These say what could not be tested, nothing about the market. They fill the places that the
# types above leave free. IMPL_DEFECT is for the retrospective, which proposes a signed skill change.
_GAP_TYPES = {"EVIDENCE_GAP", "DATA_GAP"}


class SlotAllocatorProtocol(Protocol):
    def allocate(
        self,
        *,
        campaign_id: str,
        cycle_idx: int,
        seed: int,
        available_map_cells: list[dict[str, Any]],
        open_contradictions: list[dict[str, Any]],
        lessons: list[dict[str, Any]],
    ) -> list[dict[str, Any]]: ...


class FixedSlotAllocator:
    """Preserve policy routes and record the effective route and sampled inputs separately."""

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
        cells = sorted(available_map_cells, key=canonical_json_hash)
        rng = random.Random(
            canonical_json_hash(
                {
                    "campaign_id": campaign_id,
                    "cycle_idx": cycle_idx,
                    "seed": seed,
                }
            )
        )
        observation = [cell for cell in cells if cell.get("observation_refs")]
        pools = {
            "R01": observation,
            "R02_R03": [cell for cell in cells if cell.get("pool") in ("A", "C")],
            "R04": [cell for cell in cells if cell.get("pool") == "A" and cell.get("analogy")],
            "R06": sorted(
                (lesson for lesson in lessons if lesson.get("type") in _LESSON_TYPES),
                key=canonical_json_hash,
            ),
            "R05": sorted(open_contradictions, key=canonical_json_hash),
            "RANDOM": [
                cell
                for cell in cells
                if cell.get("label") == "UNEXPLORED" and cell.get("data_available") is True
            ],
            "OPEN_DISCOVERY": [*observation, *(cell for cell in cells if cell.get("pool") == "C")],
        }
        gaps = sorted(
            (lesson for lesson in lessons if lesson.get("type") in _GAP_TYPES),
            key=canonical_json_hash,
        )
        slots: list[dict[str, Any]] = []
        for route, count in EVRL_LITE_DEFAULT_SLOTS.items():
            pool = pools[route]
            has_input = bool(pool) or (route == "R06" and bool(gaps))
            effective = route if has_input else _FALLBACK.get(route, route)
            if not has_input:
                pool = pools["R02_R03" if effective == "R03" else effective]
            for _ in range(count):
                limit = min(len(pool), 1 if route == "RANDOM" else 3)
                required: list[dict[str, Any]] = []
                if effective == "R06" and len(pool) > limit:
                    positive = [
                        lesson for lesson in pool if lesson["type"] == "DEV_POSITIVE_PATTERN"
                    ]
                    rejected = [lesson for lesson in pool if lesson["type"] == "ECONOMIC_REJECT"]
                    if positive and rejected:
                        required = [rng.choice(positive), rng.choice(rejected)]
                remaining = [entry for entry in pool if entry not in required] if required else pool
                context = required + rng.sample(
                    remaining, min(len(remaining), limit - len(required))
                )
                if effective == "R06" and len(context) < 3:
                    context += rng.sample(gaps, min(len(gaps), 3 - len(context)))
                slots.append(
                    {
                        "slot_idx": len(slots) + 1,
                        "route": route,
                        "effective_route": effective,
                        "context": context,
                    }
                )
        return slots
