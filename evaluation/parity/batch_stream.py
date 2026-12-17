"""Compare bar-aligned outputs and resume streaming from a copied checkpoint."""

import math
from collections.abc import Callable, Sequence
from copy import deepcopy
from numbers import Integral, Real
from typing import Any

import numpy as np
from numpy.typing import ArrayLike, NDArray


def _compare(
    left: NDArray[np.float64],
    right: NDArray[np.float64],
    atol: float,
) -> tuple[bool, bool]:
    masks_match = left.shape == right.shape and bool(
        np.array_equal(np.isnan(left), np.isnan(right))
    )
    match = masks_match and bool(np.allclose(left, right, rtol=0.0, atol=atol, equal_nan=True))
    return match, masks_match


def check_batch_vs_streaming_parity[Bar, State](
    batch_fn: Callable[[Sequence[Bar]], ArrayLike],
    step_fn: Callable[[State | None, Bar], tuple[State, ArrayLike]],
    bars: Sequence[Bar],
    warmup_bars: int,
    atol: float = 1e-9,
) -> dict[str, Any]:
    """Compare whole-run output after warmup and replay a resumed suffix.

    Each step returns (next state, output), beginning with state=None. State
    must support deepcopy to represent an independent in-memory checkpoint.
    Each callback produces one output per bar with a consistent trailing shape.
    At least two bars are required to verify restarting from a checkpoint.
    """
    count = len(bars)
    if count < 2:
        raise ValueError("Restart parity requires at least two bars")
    if (
        isinstance(warmup_bars, bool)
        or not isinstance(warmup_bars, Integral)
        or not 0 <= warmup_bars < count
    ):
        raise ValueError(
            "warmup_bars must be a non-negative integer leaving at least one comparison bar"
        )
    if isinstance(atol, bool) or not isinstance(atol, Real) or not math.isfinite(atol) or atol < 0:
        raise ValueError("atol must be a finite non-negative number")

    batch = np.array(batch_fn(bars), dtype=np.float64)
    if batch.ndim == 0 or batch.shape[0] != count:
        raise ValueError("batch_fn must produce one output for every bar")

    state: State | None = None
    checkpoint: State | None = None
    restart_bar = max(warmup_bars, count // 2)
    outputs: list[NDArray[np.float64]] = []
    for i, row in enumerate(bars):
        if i == restart_bar:
            checkpoint = deepcopy(state)
        state, output = step_fn(state, row)
        if i >= warmup_bars:
            outputs.append(np.array(output, dtype=np.float64))
    batch = batch[warmup_bars:]
    streaming = np.stack(outputs)
    if np.any(np.isinf(batch)) or np.any(np.isinf(streaming)):
        raise ValueError("Parity outputs must be finite or NaN")
    batch_match, nan_mask_match = _compare(batch, streaming, atol)

    resumed_outputs: list[NDArray[np.float64]] = []
    for row in bars[restart_bar:]:
        checkpoint, output = step_fn(checkpoint, row)
        resumed_outputs.append(np.array(output, dtype=np.float64))
    resumed = np.stack(resumed_outputs)
    if np.any(np.isinf(resumed)):
        raise ValueError("Parity outputs must be finite or NaN")
    restart_match, restart_nan_mask_match = _compare(
        streaming[restart_bar - warmup_bars :], resumed, atol
    )

    return {
        "passed": batch_match and restart_match,
        "batch_stream_match": batch_match,
        "nan_mask_match": nan_mask_match,
        "restart_match": restart_match,
        "restart_nan_mask_match": restart_nan_mask_match,
        "restart_bar": restart_bar,
        "compared_bars": count - warmup_bars,
    }
