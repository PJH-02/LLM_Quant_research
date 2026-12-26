"""Where a Card stands on the research map, and which earlier Card it nearly repeats.

Models describe one trade in many words, so a hash of the whole spec finds only exact copies.
The Card therefore declares two facts with fixed answers, and the host reads the time scales.
What the declaration misses is measured after the backtest (``behavioral_overlap``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from core.schemas import HypothesisCard

SIGNALS: Final = ("CONTINUATION", "REVERSAL", "OTHER")
COMPARISONS: Final = ("PER_SYMBOL", "CROSS_SECTION")
UNRESOLVED: Final = "UNRESOLVED"
# Time scales within this factor are one idea. 7 and 14 days are, 1 and 7 days are not.
_SCALE_FACTOR: Final = 2  # an integer: a declared scale may be too large for a float
_FAMILIES: Final = Path(__file__).resolve().parents[3] / "policies" / "mechanism_families.yaml"


def approved_families() -> tuple[str, ...]:
    policy = yaml.safe_load(_FAMILIES.read_text(encoding="utf-8"))
    return tuple(row["id"] for row in policy["families"] if row["status"] == "approved")


def map_cell_schema(*extra_families: str) -> dict[str, Any]:
    """The part of the map cell that only the author of the Card knows."""
    return {
        "type": "object",
        "required": ["mechanism_family", "signal", "compare"],
        "properties": {
            "mechanism_family": {"enum": [*approved_families(), UNRESOLVED, *extra_families]},
            "signal": {"enum": list(SIGNALS)},
            "compare": {"enum": list(COMPARISONS)},
        },
    }


def _bars(estimand: Mapping[str, Any], key: str) -> int | None:
    value = estimand.get(key)
    return value if type(value) is int and value > 0 else None


def horizon_bucket(horizon_bars: int | None) -> str:
    """Of a horizon in one-minute bars."""
    if horizon_bars is None:
        return "UNDECLARED"
    for name, limit in (("UP_TO_4H", 240), ("UP_TO_1D", 1440), ("UP_TO_1W", 10080)):
        if horizon_bars <= limit:
            return name
    return "OVER_1W"


def located(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The map cell of a Card the model wrote, with the coordinates that the host can read."""
    estimand = raw.get("primary_estimand")
    horizon = _bars(estimand, "horizon_bars") if isinstance(estimand, Mapping) else None
    return {
        **(raw.get("map_cell") or {}),
        "data_category": "BARS",  # a strategy sees nothing else
        "horizon_bucket": horizon_bucket(horizon),
        "representation": raw.get("representation"),
    }


@dataclass(frozen=True)
class Idea:
    signal: str
    compare: str
    lookback_bars: int
    horizon_bars: int

    def near(self, other: Idea) -> bool:
        def same_scale(a: int, b: int) -> bool:
            return max(a, b) <= _SCALE_FACTOR * min(a, b)

        return (
            (self.signal, self.compare) == (other.signal, other.compare)
            and same_scale(self.lookback_bars, other.lookback_bars)
            and same_scale(self.horizon_bars, other.horizon_bars)
        )

    def __str__(self) -> str:
        return (
            f"{self.signal} {self.compare} lookback_bars={self.lookback_bars} "
            f"horizon_bars={self.horizon_bars}"
        )


def idea_of(card: HypothesisCard | Mapping[str, Any]) -> Idea | None:
    """None if the Card does not say enough, or trades on something other than past returns."""
    if isinstance(card, HypothesisCard):
        cell, estimand = card.map_cell, card.primary_estimand
    else:
        cell, estimand = card.get("map_cell"), card.get("primary_estimand") or {}
    signal, compare = ((cell or {}).get(key) for key in ("signal", "compare"))
    lookback, horizon = (_bars(estimand, key) for key in ("lookback_bars", "horizon_bars"))
    if signal not in SIGNALS[:2] or compare not in COMPARISONS or not lookback or not horizon:
        return None
    return Idea(str(signal), str(compare), lookback, horizon)
