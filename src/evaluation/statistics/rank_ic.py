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

_CRITICAL_T = 1.96  # the lower end of the two-sided 95% interval is above zero
_ROUNDING = 1e-12  # a mean this small is zero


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


def _mean_t(values: NDArray[np.float64], days: NDArray[np.int64], lag: int) -> float | None:
    """Newey-West t of the mean, with lags in calendar days however many days are missing.

    A missing day adds nothing to the sums, so two measured days are correlated by the days
    between them and not by their places in the list.
    """
    centred = np.zeros(int(days[-1] - days[0]) + 1)
    centred[days - days[0]] = values - values.mean()
    total = float(np.dot(centred, centred))
    for k in range(1, min(lag, centred.size - 1) + 1):
        total += 2 * (1 - k / (lag + 1)) * float(np.dot(centred[k:], centred[:-k]))
    if total <= _ROUNDING * float(np.dot(values, values)):
        return None  # no variation to judge the mean by
    return float(values.sum()) / math.sqrt(total)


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
    positive = sum(math.fsum(v) / len(v) > _ROUNDING for v in by_month.values())

    mean = t_stat = lag = None
    size = len(daily_ic)
    if size > 1:
        order = sorted(daily_ic)
        values = _finite_array(np.array([daily_ic[day] for day in order]), "daily_ic", 1)
        # Holding for days makes neighbouring days share returns; the longer lag is the careful one.
        automatic = math.floor(4 * (calendar_days / 100) ** (2 / 9))
        lag = min(max(math.ceil(holding), automatic), calendar_days - 1)
        t_stat = _mean_t(values, np.array([(day - first).days for day in order]), lag)
        mean = float(np.mean(values))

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
