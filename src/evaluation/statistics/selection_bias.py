"""How likely a Sharpe is after the number of hypotheses that were tried for it.

The deflated Sharpe ratio of Bailey and Lopez de Prado (2014): the best of N worthless strategies
has a positive Sharpe by luck alone, so a result is compared with that luck instead of with zero.
The trials count as independent. Similar ones would allow a lower bar, which is not claimed here.
"""

import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np
from numpy.typing import NDArray

from . import _finite_array, _finite_number, _integer_at_least

_EULER = 0.5772156649015329
_NORMAL = NormalDist()


@dataclass(frozen=True)
class SelectionBiasResult:
    trials: int
    observations: int
    sharpe: float | None  # per observation, not annualized
    best_by_luck: float  # the expected best Sharpe of as many worthless trials, same unit
    probability: float | None  # that the true Sharpe is above zero, given that luck
    confidence_level: float
    passed: bool


def compute_deflated_sharpe(
    returns: NDArray[np.generic], *, trials: int, confidence_level: float
) -> SelectionBiasResult:
    """Undefined for a constant series or fewer than three returns, which then does not pass."""
    values = _finite_array(np.asarray(returns), "returns", 1)
    trials = _integer_at_least(trials, "trials", 1)
    level = _finite_number(confidence_level, "confidence_level")
    if not 0 < level < 1:
        raise ValueError("confidence_level must be between zero and one")
    size = values.size
    luck = 0.0
    if trials > 1 and size > 1:
        best = (1 - _EULER) * _NORMAL.inv_cdf(1 - 1 / trials)
        best += _EULER * _NORMAL.inv_cdf(1 - 1 / (trials * math.e))
        luck = best / math.sqrt(size - 1)
    sharpe = probability = None
    scale = float(np.max(np.abs(values))) if size else 0.0
    if size > 2 and scale > 0:
        scaled = values / scale
        centered = scaled - np.mean(scaled)
        deviation = float(np.std(scaled, ddof=1))
        if deviation > 1e-12:
            sharpe = float(np.mean(scaled)) / deviation
            moment = float(np.mean(centered**2))
            skew = float(np.mean(centered**3)) / moment**1.5
            kurtosis = float(np.mean(centered**4)) / moment**2
            variance = 1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe**2
            if variance > 0:
                z = (sharpe - luck) * math.sqrt((size - 1) / variance)
                probability = _NORMAL.cdf(z)
    return SelectionBiasResult(
        trials=trials,
        observations=size,
        sharpe=sharpe,
        best_by_luck=luck,
        probability=probability,
        confidence_level=level,
        passed=probability is not None and probability >= level,
    )
