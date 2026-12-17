"""End-of-bar cashflow adjustment and time-weighted performance metrics."""

import math
from dataclasses import dataclass
from datetime import date
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from . import _finite_array, _finite_number


@dataclass(frozen=True)
class NAVMetrics:
    period_start: str
    period_end: str
    capital_base: Literal["NAV", "INVESTED_CAPITAL"]
    leverage: float
    total_return: float
    cagr: float | None
    max_drawdown: float
    calmar: float | None
    sharpe_annualized: float | None
    sortino_annualized: float | None
    es_95: float
    var_95: float
    max_recovery_bars: int
    unrecovered_at_end: bool
    short_sample_warning: bool


def compute_cashflow_adjusted_returns(
    nav_series: NDArray[np.generic],
    external_cashflows: NDArray[np.generic],
) -> NDArray[np.float64]:
    """Remove end-of-bar flows, with the opening NAV as the initial capital."""
    nav = _finite_array(nav_series, "nav_series", 1)
    cashflows = _finite_array(external_cashflows, "external_cashflows", 1)
    if nav.shape != cashflows.shape or nav.size < 2:
        raise ValueError("NAV and cashflows must have the same length of at least two bars")
    if np.any(nav[:-1] <= 0):
        raise ValueError("NAV must be positive at the start of every return interval")
    with np.errstate(over="ignore", invalid="ignore"):
        returns = (nav[1:] - nav[:-1] - cashflows[1:]) / nav[:-1]
    return _finite_array(returns, "cashflow-adjusted returns", 1)


def compute_performance_index(returns: NDArray[np.generic]) -> NDArray[np.float64]:
    """Compound adjusted returns from a starting index of 1.0."""
    values = _finite_array(returns, "returns", 1)
    index = np.empty(values.size + 1, dtype=np.float64)
    index[0] = 1.0
    with np.errstate(over="ignore", invalid="ignore"):
        np.cumprod(1.0 + values, out=index[1:])
    return _finite_array(index, "performance index", 1)


def _recovery(index: NDArray[np.float64]) -> tuple[int, bool]:
    """Measure peak-to-recovery length, including elapsed bars in a censored drawdown."""
    peak = 0
    longest = 0
    for bar in range(1, index.size):
        if index[bar] >= index[peak]:
            if bar > peak + 1:
                longest = max(longest, bar - peak)
            peak = bar
    elapsed = index.size - 1 - peak
    return max(longest, elapsed), elapsed > 0


def _cagr(terminal_index: float, years_inverse: float) -> float | None:
    if terminal_index < 0:
        return None
    if terminal_index == 0:
        return -1.0
    exponent = math.log(terminal_index) * years_inverse
    if exponent > math.log(np.finfo(np.float64).max):
        return None
    return math.expm1(exponent)


def compute_nav_metrics(
    nav_series: NDArray[np.generic],
    external_cashflows: NDArray[np.generic],
    *,
    periods_per_year: float,
    period_start: str,
    period_end: str,
    capital_base: Literal["NAV", "INVESTED_CAPITAL"] = "NAV",
    leverage: float = 1.0,
) -> NAVMetrics:
    """Use adjusted returns throughout. ES and VaR are signed historical_5pct estimates."""
    frequency = _finite_number(periods_per_year, "periods_per_year")
    leverage = _finite_number(leverage, "leverage")
    if frequency <= 0 or leverage <= 0:
        raise ValueError("periods_per_year and leverage must be positive")
    if capital_base not in ("NAV", "INVESTED_CAPITAL"):
        raise ValueError(f"Unsupported capital base: {capital_base!r}")
    duration = date.fromisoformat(period_end) - date.fromisoformat(period_start)
    if duration.days < 0:
        raise ValueError("period_end must be on or after period_start")

    returns = compute_cashflow_adjusted_returns(nav_series, external_cashflows)
    index = compute_performance_index(returns)
    terminal_index = float(index[-1])
    cagr = _cagr(terminal_index, frequency / returns.size)
    max_drawdown = float(np.min(index / np.maximum.accumulate(index) - 1.0))
    calmar = None
    raw_nav = np.asarray(nav_series, dtype=np.float64)
    if cagr is not None and max_drawdown < 0 and np.min(raw_nav) > 0 and np.min(index) > 0:
        ratio = cagr / -max_drawdown
        calmar = ratio if math.isfinite(ratio) else None

    # Ratios are invariant to scale. Normalizing before squaring keeps the
    # sample deviation and downside deviation representable for large returns.
    scale = float(np.max(np.abs(returns)))
    scaled = returns / scale if scale else returns
    mean = float(np.mean(scaled))
    deviation = float(np.std(scaled - scaled[0], ddof=1)) if returns.size > 1 else 0.0
    downside = math.sqrt(float(np.mean(np.minimum(scaled, 0.0) ** 2)))
    annualization = math.sqrt(frequency)
    sharpe = mean / deviation * annualization if deviation else None
    sortino = mean / downside * annualization if downside else None

    var = float(np.quantile(returns, 0.05))
    tail = returns[returns <= var]
    es = float(np.mean(tail / scale) * scale) if scale else 0.0
    longest, unrecovered = _recovery(index)
    return NAVMetrics(
        period_start=period_start,
        period_end=period_end,
        capital_base=capital_base,
        leverage=leverage,
        total_return=terminal_index - 1.0,
        cagr=cagr,
        max_drawdown=max_drawdown,
        calmar=calmar,
        sharpe_annualized=sharpe,
        sortino_annualized=sortino,
        es_95=es,
        var_95=var,
        max_recovery_bars=longest,
        unrecovered_at_end=unrecovered,
        short_sample_warning=duration.days < 30 or (returns.size / frequency) * 365.0 < 30.0,
    )
