"""Observation-frequency HAC lag selection and refitted feature ablation."""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from . import _finite_array, _finite_number, _integer_at_least


def compute_hac_lag(
    holding_period_minutes: float,
    obs_freq_minutes: float,
    acf_values: NDArray[np.generic] | None = None,
    *,
    acf_cutoff: float = 0.1,
) -> int:
    """Extend the overlap lag using ACF entries ordered from lag one onward."""
    holding = _finite_number(holding_period_minutes, "holding_period_minutes")
    frequency = _finite_number(obs_freq_minutes, "obs_freq_minutes")
    cutoff = _finite_number(acf_cutoff, "acf_cutoff")
    if holding <= 0 or frequency <= 0 or not 0 < cutoff <= 1:
        raise ValueError(
            "Holding period and frequency must be positive and ACF cutoff must be in (0, 1]"
        )

    base_lag = max(0, math.ceil(holding / frequency) - 1)
    if acf_values is None:
        return base_lag
    acf = _finite_array(acf_values, "acf_values", 1)
    qualifying = np.flatnonzero(np.abs(acf) >= cutoff)
    return max(base_lag, int(qualifying[-1]) + 1) if qualifying.size else base_lag


def run_feature_ablation(
    fit_and_eval_fn: Callable[[list[str]], float],
    full_features: list[str],
) -> dict[str, dict[str, float]]:
    """Refit on each reduced feature set and report baseline minus ablated score."""
    if not full_features or any(
        not isinstance(feature, str) or not feature.strip() for feature in full_features
    ):
        raise ValueError("full_features must contain at least one non-empty feature name")
    if len(set(full_features)) != len(full_features):
        raise ValueError("full_features must contain unique feature names")

    baseline = _finite_number(fit_and_eval_fn(list(full_features)), "baseline_score")
    results: dict[str, dict[str, float]] = {}
    for feature in full_features:
        retained = [name for name in full_features if name != feature]
        ablated = _finite_number(fit_and_eval_fn(retained), "ablated_score")
        results[feature] = {
            "baseline_score": baseline,
            "ablated_score": ablated,
            "delta_metric": _finite_number(baseline - ablated, "delta_metric"),
        }
    return results


@dataclass(frozen=True)
class HACResult:
    mean_return: float
    hac_se: float | None
    t_stat: float | None
    lag_used: int
    two_sided_p_approx: float | None
    n_obs: int
    passed: bool
    approximation_note: str


def compute_hac_t_stat(
    returns: Sequence[float] | NDArray[np.generic],
    *,
    lag: int | None = None,
    holding_period_minutes: float | None = None,
    obs_freq_minutes: float | None = None,
    min_t_stat: float = 1.96,
) -> HACResult:
    """Estimate Newey–West mean standard error with Bartlett weights.

    Each autocovariance uses the full sample length as denominator. Inference
    is undefined for non-positive estimated variance or unrepresentable ratios.
    Automatically selected lags are limited to the observed sample length.
    Pass an explicit lag or both overlap timing inputs to override lag selection.
    The default requires a positive statistic above the asymptotic two-sided
    5% critical value.
    """
    values = _finite_array(np.asarray(returns), "returns", 1)
    size = values.size
    threshold = _finite_number(min_t_stat, "min_t_stat")
    if size == 0:
        raise ValueError("returns must not be empty")
    if lag is not None and (holding_period_minutes is not None or obs_freq_minutes is not None):
        raise ValueError("lag cannot be combined with overlap timing inputs")
    if (holding_period_minutes is None) != (obs_freq_minutes is None):
        raise ValueError("holding_period_minutes and obs_freq_minutes must be supplied together")
    if lag is not None:
        lag_used = _integer_at_least(lag, "lag", 0)
        if lag_used >= size:
            raise ValueError("lag must be less than the number of observations")
    else:
        automatic_lag = math.floor(4 * (size / 100) ** (2 / 9))
        if holding_period_minutes is not None and obs_freq_minutes is not None:
            automatic_lag = compute_hac_lag(holding_period_minutes, obs_freq_minutes)
        lag_used = min(automatic_lag, size - 1)

    scale = float(np.max(np.abs(values)))
    scaled = values / scale if scale else values
    # Subtract a reference before demeaning so constant series center to zero.
    shifted = scaled - scaled[0]
    centered = shifted - float(np.mean(shifted))
    mean = float(np.mean(scaled))
    variance = float(np.dot(centered, centered)) / size
    variance += 2 * math.fsum(
        (1 - k / (lag_used + 1)) * float(np.dot(centered[k:], centered[:-k])) / size
        for k in range(1, lag_used + 1)
    )

    hac_se = t_stat = p_value = None
    if variance > 0:
        scaled_se = math.sqrt(variance / size)
        se = scaled_se * scale
        if 0 < se < math.inf:
            hac_se = se
            statistic = mean / scaled_se
            if math.isfinite(statistic):
                t_stat = statistic
                p_value = math.erfc(abs(t_stat) / math.sqrt(2.0))
    return HACResult(
        mean * scale,
        hac_se,
        t_stat,
        lag_used,
        p_value,
        size,
        t_stat is not None and t_stat > threshold,
        "asymptotic normal approximation via math.erfc",
    )
