"""Chronological walk-forward diagnostics with explicit train/test gaps."""

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from . import _finite_array, _finite_number, _integer_at_least
from .bootstrap import _path_metrics
from .nav_accounting import compute_performance_index
from .sample_sufficiency import _DateLike, _utc_timestamp


@dataclass(frozen=True)
class WalkForwardFoldResult:
    total_return: float
    sharpe: float | None
    calmar: float | None
    max_drawdown: float
    trade_count: int
    bars: int
    start_date: str
    end_date: str
    train_ranges: tuple[tuple[int, int], ...]
    test_start_index: int
    test_end_index: int


@dataclass(frozen=True)
class WalkForwardResult:
    folds: tuple[WalkForwardFoldResult, ...]
    positive_fold_ratio: float | None
    worst_fold_return: float | None
    fold_count: int
    status: Literal["PASS", "FAIL", "INCONCLUSIVE"]
    reason: str | None = None


def run_purged_walk_forward(
    dates: Sequence[_DateLike] | NDArray[np.generic],
    net_returns: Sequence[float] | NDArray[np.generic],
    trade_counts: Sequence[int] | NDArray[np.generic],
    *,
    n_folds: int = 3,
    purge_bars: int = 1,
    embargo_bars: int = 1,
    min_fold_bars: int = 10,
    periods_per_year: float = 365.0,
    min_positive_fold_ratio: float = 0.5,
) -> WalkForwardResult:
    """Score supplied OOS returns with expanding historical training ranges.

    Index ranges are zero-based and half-open. A fold's train range ends at
    least purge_bars + embargo_bars before its test range starts. Equal
    timestamps stay together at every train/test and test/test boundary.
    This function scores returns supplied by the caller and does not fit models.
    """
    values = _finite_array(np.asarray(net_returns), "net_returns", 1)
    if np.any(values < -1.0):
        raise ValueError("net_returns must be >= -1.0")
    size = values.size
    if size == 0 or len(dates) != size or len(trade_counts) != size:
        raise ValueError("Dates, returns and trade counts must have matching non-empty lengths")
    trades = [_integer_at_least(value, "trade_counts entry", 0) for value in trade_counts]
    parsed = [_utc_timestamp(value) for value in dates]
    timestamps = [timestamp for timestamp, _ in parsed]
    if any(left > right for left, right in pairwise(timestamps)):
        raise ValueError("Dates must be in non-decreasing chronological order")

    fold_count = _integer_at_least(n_folds, "n_folds", 1)
    minimum = _integer_at_least(min_fold_bars, "min_fold_bars", 2)
    gap = _integer_at_least(purge_bars, "purge_bars", 0) + _integer_at_least(
        embargo_bars, "embargo_bars", 0
    )
    frequency = _finite_number(periods_per_year, "periods_per_year")
    threshold = _finite_number(min_positive_fold_ratio, "min_positive_fold_ratio")
    if frequency <= 0 or not 0 <= threshold <= 1:
        raise ValueError("periods_per_year must be positive and min_positive_fold_ratio in [0, 1]")

    boundaries = [index for index, (a, b) in enumerate(pairwise(timestamps), 1) if a < b]
    start_idx = bisect_right(boundaries, gap)
    eligible = boundaries[start_idx:]
    reason = f"Cannot form {fold_count} OOS folds of {minimum}+ bars after a {gap}-bar gap"
    if not eligible or size - eligible[0] < fold_count * minimum:
        return WalkForwardResult((), None, None, 0, "INCONCLUSIVE", reason)

    # Work backward to reserve enough bars for every remaining fold, even
    # when repeated timestamps make some of the splits unavailable.
    latest_starts = [size]
    for _ in range(fold_count):
        boundary_idx = bisect_right(eligible, latest_starts[-1] - minimum) - 1
        if boundary_idx < 0:
            return WalkForwardResult((), None, None, 0, "INCONCLUSIVE", reason)
        latest_starts.append(eligible[boundary_idx])

    folds: list[WalkForwardFoldResult] = []
    start = eligible[0]
    for remaining in range(fold_count, 0, -1):
        end = size
        if remaining > 1:
            preferred_end = min(start + (size - start) // remaining, latest_starts[remaining - 1])
            boundary_idx = max(
                bisect_left(eligible, start + minimum), bisect_right(eligible, preferred_end) - 1
            )
            end = eligible[boundary_idx]
        fold_returns = values[start:end]
        index = compute_performance_index(fold_returns)
        sharpe, calmar, mdd, _ = _path_metrics(fold_returns, index, frequency)
        start_date, start_date_only = parsed[start]
        end_date, end_date_only = parsed[end - 1]
        folds.append(
            WalkForwardFoldResult(
                total_return=float(index[-1] - 1.0),
                sharpe=sharpe,
                calmar=calmar,
                max_drawdown=mdd,
                trade_count=sum(trades[start:end]),
                bars=end - start,
                start_date=start_date.date().isoformat()
                if start_date_only
                else start_date.isoformat(),
                end_date=end_date.date().isoformat() if end_date_only else end_date.isoformat(),
                train_ranges=((0, start - gap),),
                test_start_index=start,
                test_end_index=end,
            )
        )
        start = end

    positive = sum(fold.total_return > 0 for fold in folds) / fold_count
    return WalkForwardResult(
        tuple(folds),
        positive,
        min(fold.total_return for fold in folds),
        fold_count,
        "PASS" if positive >= threshold else "FAIL",
    )
