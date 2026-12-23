"""Compare two strategies on aligned return and position series."""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from evaluation.statistics import _finite_array

_Series = Sequence[float] | NDArray[np.generic]


@dataclass(frozen=True)
class BehavioralOverlapMetrics:
    net_pnl_corr: float | None
    downside_corr: float | None
    signal_rank_corr: float | None
    position_overlap: float | None
    event_overlap: float | None
    n_bars: int


def _pearson(left: NDArray[np.float64], right: NDArray[np.float64]) -> float | None:
    if left.size < 2:
        return None
    vectors = []
    for series in (left, right):
        scale = float(np.max(np.abs(series)))
        scaled = series / scale if scale else series
        shifted = scaled - scaled[0]
        centered = shifted - np.mean(shifted)
        norm = float(np.linalg.norm(centered))
        if norm == 0:
            return None
        vectors.append(centered / norm)
    return float(np.clip(np.dot(*vectors), -1.0, 1.0))


def _average_ranks(series: NDArray[np.float64]) -> NDArray[np.float64]:
    _, inverse, counts = np.unique(series, return_inverse=True, return_counts=True)
    ranks = np.cumsum(counts) - (counts - 1) / 2.0
    return ranks[inverse]


def compute_behavioral_overlap(
    returns_a: _Series,
    returns_b: _Series,
    positions_a: _Series | None = None,
    positions_b: _Series | None = None,
) -> BehavioralOverlapMetrics:
    """Measure dependence on aligned bars. Supply both position series or neither."""
    left = _finite_array(np.asarray(returns_a), "returns_a", 1)
    right = _finite_array(np.asarray(returns_b), "returns_b", 1)
    if left.shape != right.shape:
        raise ValueError("Return series must have the same length")
    if (positions_a is None) != (positions_b is None):
        raise ValueError("Both position series must be supplied together")

    signal_left, signal_right = left, right
    has_positions = positions_a is not None and positions_b is not None
    if positions_a is not None and positions_b is not None:
        signal_left = _finite_array(np.asarray(positions_a), "positions_a", 1)
        signal_right = _finite_array(np.asarray(positions_b), "positions_b", 1)
        if signal_left.shape != left.shape or signal_right.shape != right.shape:
            raise ValueError("Position series must align with the return series")

    downside = (left < 0) | (right < 0)
    active_left, active_right = signal_left != 0, signal_right != 0
    active_count = int(np.count_nonzero(active_left | active_right))
    shared_active = active_left & active_right
    event_overlap = position_overlap = None
    if active_count:
        event_overlap = int(np.count_nonzero(shared_active)) / active_count
        if has_positions:
            same_side = np.signbit(signal_left) == np.signbit(signal_right)
            position_overlap = int(np.count_nonzero(shared_active & same_side)) / active_count
    return BehavioralOverlapMetrics(
        net_pnl_corr=_pearson(left, right),
        downside_corr=_pearson(left[downside], right[downside]),
        signal_rank_corr=_pearson(_average_ranks(signal_left), _average_ranks(signal_right)),
        position_overlap=position_overlap,
        event_overlap=event_overlap,
        n_bars=left.size,
    )
