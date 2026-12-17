"""Observation-frequency HAC lag selection and refitted feature ablation."""

import math
from collections.abc import Callable

import numpy as np
from numpy.typing import NDArray

from . import _finite_array, _finite_number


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
