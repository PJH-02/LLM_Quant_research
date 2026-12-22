"""Fixed-position placebo diagnostics for exchangeable return alignments."""

from dataclasses import dataclass
from numbers import Integral
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from . import _finite_array


@dataclass(frozen=True)
class PlaceboDiagnosticResult:
    status: Literal["APPLICABLE", "NOT_APPLICABLE"]
    not_applicable_reason: str | None
    real_sharpe: float | None
    placebo_mean: float | None
    placebo_p95: float | None
    # A descriptive diagnostic only. The permutation distribution does not
    # account for selection and cannot support promotion or FDR estimation.
    empirical_p_descriptive: float | None
    draws: int


def _sharpe(positions: NDArray[np.float64], returns: NDArray[np.float64]) -> float | None:
    with np.errstate(over="ignore", invalid="ignore"):
        pnl = positions * returns
        if pnl.ndim == 2:
            pnl = np.sum(pnl, axis=1)
    pnl = _finite_array(pnl, "placebo PnL", 1)
    scale = float(np.max(np.abs(pnl)))
    if scale == 0:
        return None
    scaled = pnl / scale
    deviation = float(np.std(scaled - scaled[0], ddof=1))
    return float(np.mean(scaled)) / deviation if deviation else None


def run_same_spec_placebo(
    positions: NDArray[np.generic],
    forward_returns: NDArray[np.generic],
    *,
    endogenous_position: bool,
    unsynced_multileg: bool,
    is_cross_sectional: bool = False,
    lookback_bars: int = 1,
    horizon_bars: int = 1,
    draws: int = 50,
    seed: int = 42,
) -> PlaceboDiagnosticResult:
    """Compare fixed positions with seeded permutations of forward returns.

    Panel inputs have shape (dates, assets). Labels are permuted within each
    date and weighted asset returns are summed before computing bar Sharpe.
    The diagnostic is not applicable when the time-series exclusion band
    eliminates every shift. A zero-variance Sharpe or incomplete draw
    distribution leaves the corresponding statistic undefined.
    """
    for name, value, minimum in (
        ("draws", draws, 1),
        ("lookback_bars", lookback_bars, 0),
        ("horizon_bars", horizon_bars, 1),
        ("seed", seed, 0),
    ):
        if isinstance(value, bool) or not isinstance(value, Integral) or value < minimum:
            raise ValueError(f"{name} must be an integer of at least {minimum}")

    positions_ndim = np.ndim(positions)
    weights = _finite_array(positions, "positions", positions_ndim)
    returns = _finite_array(forward_returns, "forward_returns", positions_ndim)
    if weights.shape != returns.shape:
        raise ValueError("Positions and forward returns must have matching shapes")
    if endogenous_position:
        return PlaceboDiagnosticResult(
            "NOT_APPLICABLE", "Positions depend on realized returns", None, None, None, None, 0
        )
    if unsynced_multileg:
        return PlaceboDiagnosticResult(
            "NOT_APPLICABLE", "Multi-leg returns are unsynchronized", None, None, None, None, 0
        )
    if weights.ndim != (2 if is_cross_sectional else 1):
        raise ValueError(
            "Expected a date-by-asset panel for cross-sectional input or a vector for time-series input"
        )
    count = weights.shape[0]
    if count < 2 or (is_cross_sectional and weights.shape[1] < 2):
        reason = "At least two dates and, for a panel, two assets are required"
        return PlaceboDiagnosticResult("NOT_APPLICABLE", reason, None, None, None, None, 0)

    min_shift = max(1, int(lookback_bars) + int(horizon_bars))
    if not is_cross_sectional and min_shift >= count:
        reason = "No circular shifts remain when lookback_bars + horizon_bars >= series length"
        return PlaceboDiagnosticResult("NOT_APPLICABLE", reason, None, None, None, None, 0)

    real_sharpe = _sharpe(weights, returns)
    rng = np.random.default_rng(seed)
    distribution: list[float] = []
    for _ in range(draws):
        if is_cross_sectional:
            shuffled = rng.permuted(returns, axis=1)
        else:
            shuffled = np.roll(returns, int(rng.integers(min_shift, count)))
        score = _sharpe(weights, shuffled)
        if score is not None:
            distribution.append(score)

    placebo_mean = placebo_p95 = empirical_p = None
    if len(distribution) == draws:
        placebo_mean = float(np.mean(distribution))
        placebo_p95 = float(np.quantile(distribution, 0.95))
        if real_sharpe is not None:
            empirical_p = (1 + sum(score >= real_sharpe for score in distribution)) / (draws + 1)
    return PlaceboDiagnosticResult(
        "APPLICABLE", None, real_sharpe, placebo_mean, placebo_p95, empirical_p, draws
    )
