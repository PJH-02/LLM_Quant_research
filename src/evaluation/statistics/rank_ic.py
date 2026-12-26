"""Does a cross-sectional strategy rank its symbols in the order of what they earn next?

The rules are the user's of 2026-12-26 (docs/tickets/judgement-rules-a2-a3.md). Symbols move
together within a day, so a day is one observation however many symbols it has.
"""

import math
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

import numpy as np
from numpy.typing import NDArray

from . import _finite_array, _finite_number, _integer_at_least
from .hac_ablation import compute_hac_t_stat

_CRITICAL_T = 1.96  # the lower end of the two-sided 95% interval is above zero
_AUTOMATIC_LAG = (4, 100, 2 / 9)


@dataclass(frozen=True)
class RankICResult:
    status: str  # PASS, FAIL or INCONCLUSIVE (too few days to say)
    mean_ic: float | None
    t_stat: float | None
    lag_days: int | None
    measured_days: int
    calendar_days: int
    positive_months: int
    months: int
    required_positive_months: int
    symbols: int
    reasons: tuple[str, ...]


def _ranks(values: NDArray[np.float64]) -> NDArray[np.float64]:
    """Ranks from zero, where equal values share the average rank."""
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    last = np.cumsum(counts) - 1.0
    return np.asarray((last - (counts - 1) / 2)[inverse], dtype=np.float64)


def rank_correlation(positions: NDArray[np.generic], returns: NDArray[np.generic]) -> float | None:
    """Spearman's correlation, or ``None`` where all positions or all returns are equal."""
    left = _finite_array(np.asarray(positions), "positions", 1)
    right = _finite_array(np.asarray(returns), "returns", 1)
    if left.size != right.size:
        raise ValueError("positions and returns must have the same length")
    if left.size < 2:
        return None
    a, b = _ranks(left), _ranks(right)
    a, b = a - a.mean(), b - b.mean()
    scale = math.sqrt(float(np.dot(a, a)) * float(np.dot(b, b)))
    return float(np.dot(a, b)) / scale if scale > 0 else None


def evaluate_rank_ic(
    daily_ic: dict[date, float],
    *,
    first: date,
    last: date,
    symbols: int,
    holding_days: float,
    positive_month_share: Fraction,
    min_days: int,
    min_day_share: float,
) -> RankICResult:
    """Judge the daily correlations of the window from ``first`` to ``last``.

    A day without a correlation counts as a day of the window. A month without one is not a
    positive month.
    """
    if first > last or any(not first <= day <= last for day in daily_ic):
        raise ValueError("daily_ic must lie within the window")
    symbols = _integer_at_least(symbols, "symbols", 1)
    min_days = _integer_at_least(min_days, "min_days", 1)
    holding = _finite_number(holding_days, "holding_days")
    share = _finite_number(min_day_share, "min_day_share")
    if holding <= 0 or not 0 < share <= 1 or not 0 < positive_month_share <= 1:
        raise ValueError("holding_days and the shares must be positive, a share at most one")

    calendar_days = (last - first).days + 1
    months = (last.year - first.year) * 12 + last.month - first.month + 1
    required = math.ceil(positive_month_share * months)
    by_month: dict[tuple[int, int], list[float]] = {}
    for day, value in daily_ic.items():
        by_month.setdefault((day.year, day.month), []).append(value)
    positive = sum(math.fsum(values) > 0 for values in by_month.values())

    mean = t_stat = lag = None
    size = len(daily_ic)
    if size > 1:
        values = _finite_array(np.array([daily_ic[day] for day in sorted(daily_ic)]), "daily_ic", 1)
        # Holding for days makes neighbouring days share returns; the longer lag is the careful one.
        factor, base, power = _AUTOMATIC_LAG
        lag = min(max(math.ceil(holding), math.floor(factor * (size / base) ** power)), size - 1)
        hac = compute_hac_t_stat(values, lag=lag, min_t_stat=_CRITICAL_T)
        mean, t_stat = float(np.mean(values)), hac.t_stat

    needed = max(min_days, math.ceil(share * calendar_days))
    if size < needed:
        status, reasons = "INCONCLUSIVE", [f"{size} days have a correlation; {needed} are needed"]
    else:
        reasons = []
        if t_stat is None or t_stat <= _CRITICAL_T:
            reasons.append("the 95% interval of the mean correlation is not above zero")
        if positive < required:
            reasons.append(f"{positive} of {months} months are positive; {required} are needed")
        status = "FAIL" if reasons else "PASS"
    return RankICResult(
        status=status,
        mean_ic=mean,
        t_stat=t_stat,
        lag_days=lag,
        measured_days=size,
        calendar_days=calendar_days,
        positive_months=positive,
        months=months,
        required_positive_months=required,
        symbols=symbols,
        reasons=tuple(reasons),
    )
