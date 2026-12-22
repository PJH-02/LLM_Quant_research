"""Deterministic accounting and diagnostics for Own evaluation."""

from math import isfinite
from numbers import Real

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
