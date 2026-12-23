"""Deterministic moving-block bootstrap for return and drawdown diagnostics."""

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from . import _finite_array, _finite_number, _integer_at_least
from .nav_accounting import _cagr, compute_performance_index


@dataclass(frozen=True)
class BootstrapSummary:
    n_resamples: int
    block_length: int
    seed: int
    sample_bars: int
    p_mean_positive: float
    calmar_p05: float | None
    calmar_median: float | None
    sharpe_p05: float | None
    sharpe_median: float | None
    mdd_p95: float
    p_mdd_exceeds_limit: float
    p_calmar_above_target: float | None
    max_underwater_p95: float
    calmar_defined_count: int
    sharpe_defined_count: int
    ruined_paths: int


def _finite_ratio(value: float) -> float | None:
    return value if math.isfinite(value) else None


def _path_metrics(
    returns: NDArray[np.float64], index: NDArray[np.float64], frequency: float
) -> tuple[float | None, float | None, float, NDArray[np.float64]]:
    scale = float(np.max(np.abs(returns)))
    scaled = returns / scale if scale else returns
    deviation = float(np.std(scaled - scaled[0], ddof=1)) if scaled.size > 1 else 0.0
    sharpe = (
        _finite_ratio(float(np.mean(scaled)) / deviation * math.sqrt(frequency))
        if deviation > 0
        else None
    )
    drawdown = index / np.maximum.accumulate(index) - 1.0
    mdd = float(np.min(drawdown))
    calmar = None
    if -1 < mdd < 0:
        cagr = _cagr(float(index[-1]), frequency / returns.size)
        if cagr is not None:
            calmar = _finite_ratio(cagr / -mdd)
    return sharpe, calmar, mdd, drawdown


def _quantile(values: Sequence[float], probability: float) -> float | None:
    return _finite_ratio(float(np.quantile(values, probability))) if values else None


def run_block_bootstrap(
    returns: Sequence[float] | NDArray[np.generic],
    *,
    n_resamples: int = 500,
    block_length: int = 5,
    periods_per_year: float = 365.0,
    seed: int = 42,
    high_calmar_target: float = 5.0,
    max_drawdown_limit: float = 0.25,
) -> BootstrapSummary:
    """Sample contiguous blocks with replacement and truncate to the sample size.

    ``mdd_p95`` is the 5th percentile of signed maximum drawdown, corresponding
    to the 95th percentile of drawdown magnitude. Sharpe and Calmar quantiles
    use defined values, with Calmar set to -1.0 on paths with -100% drawdown.
    The Calmar exceedance probability uses all resamples when any Calmar is
    defined. An undefined Calmar contributes no exceedance.
    Underwater duration counts contiguous bars strictly below the prior peak.
    """
    values = _finite_array(np.asarray(returns), "returns", 1)
    draws = _integer_at_least(n_resamples, "n_resamples", 1)
    length = _integer_at_least(block_length, "block_length", 1)
    seed = _integer_at_least(seed, "seed", 0)
    frequency = _finite_number(periods_per_year, "periods_per_year")
    calmar_target = _finite_number(high_calmar_target, "high_calmar_target")
    drawdown_limit = _finite_number(max_drawdown_limit, "max_drawdown_limit")
    if length > values.size or np.any(values < -1.0):
        raise ValueError("Returns must be >= -1 with at least block_length bars")
    if frequency <= 0 or calmar_target < 0 or not 0 <= drawdown_limit <= 1:
        raise ValueError("Invalid annualization, Calmar target or maximum drawdown limit")

    rng = np.random.default_rng(seed)
    blocks_needed = (values.size + length - 1) // length
    offsets = np.arange(length)
    positive_means = 0
    excessive_drawdowns = 0
    ruined_paths = 0
    sharpes: list[float] = []
    calmars: list[float] = []
    drawdowns: list[float] = []
    underwater: list[int] = []
    for _ in range(draws):
        starts = rng.integers(0, values.size - length + 1, size=blocks_needed)
        sample = values[(starts[:, None] + offsets).ravel()[: values.size]]
        index = compute_performance_index(sample)
        sharpe, calmar, mdd, drawdown = _path_metrics(sample, index, frequency)
        if mdd == -1.0:
            ruined_paths += 1
            calmar = -1.0
        if sharpe is not None:
            sharpes.append(sharpe)
        if calmar is not None:
            calmars.append(calmar)
        drawdowns.append(mdd)
        recovered = np.flatnonzero(np.r_[drawdown == 0, True])
        underwater.append(int(np.max(np.diff(recovered) - 1)))
        positive_means += math.fsum(sample / sample.size) > 0
        excessive_drawdowns += abs(mdd) > drawdown_limit

    return BootstrapSummary(
        n_resamples=draws,
        block_length=length,
        seed=seed,
        sample_bars=values.size,
        p_mean_positive=positive_means / draws,
        calmar_p05=_quantile(calmars, 0.05),
        calmar_median=_quantile(calmars, 0.5),
        sharpe_p05=_quantile(sharpes, 0.05),
        sharpe_median=_quantile(sharpes, 0.5),
        mdd_p95=float(np.quantile(drawdowns, 0.05)),
        p_mdd_exceeds_limit=excessive_drawdowns / draws,
        p_calmar_above_target=(
            sum(value > calmar_target for value in calmars) / draws if calmars else None
        ),
        max_underwater_p95=float(np.quantile(underwater, 0.95)),
        calmar_defined_count=len(calmars),
        sharpe_defined_count=len(sharpes),
        ruined_paths=ruined_paths,
    )
