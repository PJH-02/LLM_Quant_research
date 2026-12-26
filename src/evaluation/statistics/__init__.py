"""Deterministic accounting and diagnostics for Own evaluation."""

from math import isfinite
from numbers import Integral, Real

import numpy as np
from numpy.typing import NDArray


def _finite_number(value: object, name: str) -> float:
    if not isinstance(value, Real):
        raise TypeError(f"{name} must be a real number")
    result = float(value)
    if isinstance(value, bool) or not isfinite(result):
        raise ValueError(f"{name} must be a finite real number")
    return result


def _finite_array(values: NDArray[np.generic], name: str, ndim: int) -> NDArray[np.float64]:
    array = np.asarray(values)
    if array.ndim != ndim or array.dtype.kind not in "iuf":
        raise ValueError(f"{name} must be a {ndim}-dimensional real array")
    with np.errstate(over="ignore"):
        result = array.astype(np.float64, copy=False)
    if not np.all(np.isfinite(result)):
        raise ValueError(f"{name} must contain only finite values")
    return result


def _integer_at_least(value: object, name: str, minimum: int) -> int:
    if not isinstance(value, Integral) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return int(value)


# The statistics modules depend on the shared validators above.
from .bootstrap import BootstrapSummary, run_block_bootstrap
from .hac_ablation import HACResult, compute_hac_t_stat
from .mvs import CheckStatus
from .rank_ic import RankICResult, evaluate_rank_ic, rank_correlation
from .sample_sufficiency import (
    SampleSufficiencyResult,
    evaluate_sample_sufficiency,
)
from .selection_bias import SelectionBiasResult, compute_deflated_sharpe
from .walk_forward import (
    WalkForwardFoldResult,
    WalkForwardResult,
    run_purged_walk_forward,
)

__all__ = [
    "BootstrapSummary",
    "CheckStatus",
    "HACResult",
    "RankICResult",
    "SampleSufficiencyResult",
    "SelectionBiasResult",
    "WalkForwardFoldResult",
    "WalkForwardResult",
    "compute_deflated_sharpe",
    "compute_hac_t_stat",
    "evaluate_rank_ic",
    "evaluate_sample_sufficiency",
    "rank_correlation",
    "run_block_bootstrap",
    "run_purged_walk_forward",
]
