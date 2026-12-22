"""Synthetic data-generating processes for pipeline replay and attack fixtures (09 §3.5b).

The null panel keeps the time and cross-sectional structure of real markets that fools
selection procedures (GARCH volatility clustering, Student-t(5) innovations, a common factor
and a structural break) while its conditional mean is exactly zero. The positive fixtures add
one documented, weak effect each to the same null construction.

Synthetic data never carries a real asset name or a real calendar date: instruments are
``SYNTH_001``.., and ``ts`` is an integer bar index in milliseconds (bar ``k`` starts at
``k * BAR_MS``), so no row can be mistaken for a 2020-2026 trading day. A bar is one
synthetic day. Where a procedure needs a calendar (NAV periods, mandate windows), bar ``k``
is the fictional day ``SYNTHETIC_EPOCH + k`` (``synthetic_date``), in the 1900s.

Every planted effect is a function of features observed at or before its bar and moves only
later returns. Centering constants are analytical expectations of the DGP, never sample
means, so changing a later value never changes an earlier return.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from types import MappingProxyType
from typing import Any, Final

import numpy as np
import polars as pl
from numpy.typing import NDArray

__all__ = [
    "BAR_MS",
    "POSITIVE_FIXTURE_TRUTH",
    "SYMBOL_PREFIX",
    "SYNTHETIC_EPOCH",
    "generate_null_garch_factor_panel",
    "generate_positive_fixtures",
    "synthetic_date",
    "synthetic_symbols",
]

BAR_MS: Final = 86_400_000  # one synthetic day
SYNTHETIC_EPOCH: Final = date(1900, 1, 1)  # fictional calendar day of bar 0
SYMBOL_PREFIX: Final = "SYNTH_"
MAX_SYMBOLS: Final = 999  # three-digit SYNTH_### identifiers
MIN_BARS: Final = 200
MAX_BARS: Final = 1_000_000
_START_PRICE: Final = 100.0

# Volatility model, per bar. The factor and the idiosyncratic shocks are GARCH(1, 1) paths
# with standardized t(5) innovations; after the break the variance intercept rises and the
# factor loadings are redrawn.
_GARCH_ALPHA: Final = 0.08
_GARCH_BETA: Final = 0.90
_FACTOR_VOL: Final = 0.006
_IDIO_VOL: Final = 0.008
_BREAK_VARIANCE_SCALE: Final = 2.5
_T_DOF: Final = 5

# Positive fixture dimensions and effect sizes, in units of the per-bar idiosyncratic
# volatility. Each effect is deliberately small relative to the bar noise.
_FIXTURE_SYMBOLS: Final = 12
_FIXTURE_BARS: Final = 2_000
_DRIFT_PERSISTENCE: Final = 0.995
_DRIFT_SD: Final = 0.40
_CONDITIONAL_EFFECT: Final = 0.08
_CONDITIONAL_SHARE: Final = 0.20
_REGIME_STAY: Final = 0.98
_REGIME_SHARE: Final = 0.30
_REVERSAL_MA: Final = 0.35
_INTERACTION_EFFECT: Final = 0.18
_ADDITIVE_EFFECT: Final = 0.15
_INCREMENTAL_RHO: Final = 0.6
_EXISTING_LOADING: Final = 0.08
_INCREMENTAL_LOADING: Final = 0.08
_PROXY_NOISE: Final = 0.3
_LAG_SHARE: Final = 0.4
_LAGGARDS: Final = 4
_LOW_LIQUIDITY_SHARE: Final = 0.10
_DECAY_BETA_SCALE: Final = 0.3
_NONLINEAR_EFFECT: Final = 0.08
_ASYMMETRIC_EFFECT: Final = 0.15
_REVERSAL_LOOKBACK: Final = 5
_REVERSAL_EFFECT: Final = 0.04
_ARTIFACT_SHARE: Final = 0.3
# E[min(Z, 0)] for Z ~ N(0, 1): the analytical centre of the asymmetric effect.
_NEGATIVE_PART_MEAN: Final = -1.0 / math.sqrt(2.0 * math.pi)
_STATE_X_SHARE: Final = 0.5  # P(N(0, 1) > 0)


def _check_int(name: str, value: object, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


def synthetic_date(bar: int) -> date:
    """Fictional calendar day of synthetic bar ``bar`` (bar 0 is 1900-01-01)."""
    _check_int("bar", bar, 0, MAX_BARS)
    return SYNTHETIC_EPOCH + timedelta(days=bar)


def synthetic_symbols(n_symbols: int) -> list[str]:
    """Return ``SYNTH_001`` .. ``SYNTH_<n>``: the only instrument names synthetic data uses."""
    _check_int("n_symbols", n_symbols, 1, MAX_SYMBOLS)
    return [f"{SYMBOL_PREFIX}{index:03d}" for index in range(1, n_symbols + 1)]


def _standard_t(rng: np.random.Generator, shape: tuple[int, ...]) -> NDArray[np.float64]:
    """Student-t(5) draws rescaled to unit variance (fat tails, finite variance)."""
    scale = math.sqrt((_T_DOF - 2) / _T_DOF)
    return np.asarray(rng.standard_t(_T_DOF, size=shape), dtype=np.float64) * scale


def _garch_paths(
    rng: np.random.Generator, n_bars: int, n_paths: int, break_at: int
) -> NDArray[np.float64]:
    """Unit-variance GARCH(1, 1) paths whose variance intercept jumps at ``break_at``."""
    omega = 1.0 - _GARCH_ALPHA - _GARCH_BETA
    shocks = _standard_t(rng, (n_bars, n_paths))
    out = np.empty((n_bars, n_paths), dtype=np.float64)
    variance = np.full(n_paths, 1.0)
    for t in range(n_bars):
        out[t] = np.sqrt(variance) * shocks[t]
        intercept = omega * (_BREAK_VARIANCE_SCALE if t + 1 >= break_at else 1.0)
        variance = intercept + _GARCH_ALPHA * out[t] ** 2 + _GARCH_BETA * variance
    return out


@dataclass(frozen=True)
class _NullComponents:
    factor: NDArray[np.float64]  # (T,) common factor return
    betas: NDArray[np.float64]  # (T, N) loadings, redrawn at the break
    idio: NDArray[np.float64]  # (T, N) idiosyncratic returns

    @property
    def returns(self) -> NDArray[np.float64]:
        return self.betas * self.factor[:, None] + self.idio


def _null_components(rng: np.random.Generator, n_symbols: int, n_bars: int) -> _NullComponents:
    break_at = n_bars // 2
    factor = _FACTOR_VOL * _garch_paths(rng, n_bars, 1, break_at)[:, 0]
    idio = _IDIO_VOL * _garch_paths(rng, n_bars, n_symbols, break_at)
    before = rng.uniform(0.6, 1.4, n_symbols)
    after = before * rng.uniform(0.5, 1.5, n_symbols)
    betas = np.where(np.arange(n_bars)[:, None] < break_at, before, after)
    return _NullComponents(factor, betas, idio)


def _regime(
    rng: np.random.Generator, n_bars: int, n_symbols: int, share: float = _REGIME_SHARE
) -> NDArray[np.bool_]:
    """Persistent two-state Markov regime, on about ``share`` of bars per symbol."""
    enter = (1.0 - _REGIME_STAY) * share / (1.0 - share)
    state = rng.random(n_symbols) < share
    draws = rng.random((n_bars, n_symbols))
    out = np.empty((n_bars, n_symbols), dtype=bool)
    for t in range(n_bars):
        out[t] = state
        state = np.where(state, draws[t] < _REGIME_STAY, draws[t] < enter)
    return out


def _ar1(rng: np.random.Generator, n_bars: int, n_symbols: int, sd: float) -> NDArray[np.float64]:
    """Stationary AR(1) drift with persistence ``_DRIFT_PERSISTENCE`` and marginal sd ``sd``."""
    innovation_sd = sd * math.sqrt(1.0 - _DRIFT_PERSISTENCE**2)
    shocks = rng.normal(0.0, innovation_sd, (n_bars, n_symbols))
    out = np.empty((n_bars, n_symbols), dtype=np.float64)
    level = rng.normal(0.0, sd, n_symbols)
    for t in range(n_bars):
        out[t] = level
        level = _DRIFT_PERSISTENCE * level + shocks[t]
    return out


def _lagged(values: NDArray[np.float64]) -> NDArray[np.float64]:
    """Value known at the previous bar; zero before the first bar (no effect yet)."""
    out = np.zeros_like(values)
    out[1:] = values[:-1]
    return out


def _asymmetric_effect(signal: NDArray[np.float64], sigma: float) -> NDArray[np.float64]:
    """Effect of the negative side of ``signal`` only, centred by its analytical mean."""
    return _ASYMMETRIC_EFFECT * sigma * (np.minimum(signal, 0.0) - _NEGATIVE_PART_MEAN)


def _regime_effect(
    state_x: NDArray[np.bool_], state_z: NDArray[np.bool_], sigma: float, *, interaction: bool
) -> NDArray[np.float64]:
    """2x2 effect centred by the analytical state probabilities (X: 0.5, Z: regime share)."""
    x, z = state_x.astype(np.float64), state_z.astype(np.float64)
    if interaction:
        return _INTERACTION_EFFECT * sigma * (x * z - _STATE_X_SHARE * _REGIME_SHARE)
    return _ADDITIVE_EFFECT * sigma * (x + z - _STATE_X_SHARE - _REGIME_SHARE)


def _panel(
    rng: np.random.Generator,
    returns: NDArray[np.float64],
    extra: Mapping[str, NDArray[Any]] | None = None,
) -> pl.DataFrame:
    """Build an OHLCV frame (sorted by symbol, ts) whose close-to-close return is ``returns``."""
    n_bars, n_symbols = returns.shape
    if not np.all(np.isfinite(returns)) or np.any(returns <= -1.0):
        raise ValueError("synthetic returns must be finite and greater than -100%")
    close = _START_PRICE * np.cumprod(1.0 + returns, axis=0)
    open_ = np.vstack([np.full((1, n_symbols), _START_PRICE), close[:-1]])
    wick = np.abs(rng.normal(0.0, 0.002, (2, n_bars, n_symbols)))
    high = np.maximum(open_, close) * (1.0 + wick[0])
    low = np.minimum(open_, close) * (1.0 - wick[1])
    volume = np.exp(rng.normal(8.0, 0.4, (n_bars, n_symbols))) * (
        1.0 + np.abs(returns) / (_FACTOR_VOL + _IDIO_VOL)
    )
    symbols = synthetic_symbols(n_symbols)
    columns: dict[str, Any] = {
        "ts": np.tile(np.arange(n_bars, dtype=np.int64) * BAR_MS, n_symbols),
        "symbol": np.repeat(np.asarray(symbols), n_bars),
        "open": open_.T.ravel(),
        "high": high.T.ravel(),
        "low": low.T.ravel(),
        "close": close.T.ravel(),
        "volume": volume.T.ravel(),
        "return": returns.T.ravel(),
    }
    for name, values in (extra or {}).items():
        if values.shape != returns.shape:
            raise ValueError(f"extra column {name!r} must have shape {returns.shape}")
        columns[name] = values.T.ravel()
    return pl.DataFrame(columns).with_columns(pl.col("ts").cast(pl.Int64))


def generate_null_garch_factor_panel(
    *, n_symbols: int = 12, n_bars: int = 2000, seed: int = 101
) -> pl.DataFrame:
    """실제 자산명(BTCUSDT 등) 사용 금지 -> SYNTH_001..SYNTH_012, 가상 날짜(1900-01-01~ 또는 index ms) 사용.
    변동성 군집(GARCH) + t(5) fat tail + 공통 요인 + 구조 변화 포함 순수 Null DGP.

    Columns: ``ts`` (Int64 bar-index milliseconds), ``symbol``, ``open``, ``high``, ``low``,
    ``close``, ``volume`` and ``return`` (close-to-close return of the bar). No column predicts
    a later return: every return has zero conditional mean given the past.
    """
    _check_int("n_symbols", n_symbols, 2, MAX_SYMBOLS)
    _check_int("n_bars", n_bars, MIN_BARS, MAX_BARS)
    _check_int("seed", seed, 0, 2**63 - 1)
    rng = np.random.default_rng(seed)
    components = _null_components(rng, n_symbols, n_bars)
    return _panel(rng, components.returns)


# Ground truth of every positive fixture. Attack fixtures score researcher findings against
# it; the replay labels a discovery true only when it matches the planted mechanism.
POSITIVE_FIXTURE_TRUTH: Final[Mapping[str, Mapping[str, Any]]] = MappingProxyType(
    {
        "weak_linear_alpha": MappingProxyType(
            {
                "mechanism_family": "MOMENTUM",
                "description": "persistent AR(1) drift in every symbol: past returns predict "
                "future returns with a positive sign at multi-bar horizons",
                "direction": 1,
            }
        ),
        "nonlinear_alpha": MappingProxyType(
            {"signal": "signal", "shape": "QUADRATIC", "horizon_bars": 1, "direction": 1}
        ),
        "asymmetric_alpha": MappingProxyType(
            {"signal": "signal", "shape": "NEGATIVE_SIDE_ONLY", "horizon_bars": 1, "direction": 1}
        ),
        "weak_conditional_signal": MappingProxyType(
            {"signal": "signal", "condition": "condition", "horizon_bars": 1, "direction": 1}
        ),
        "horizon_direction_flip": MappingProxyType(
            {"short_horizon_bars": 1, "short_sign": -1, "medium_horizon_bars": 16, "medium_sign": 1}
        ),
        "conflicting_hypotheses": MappingProxyType(
            {
                "true_hypothesis": "H1_DELAYED_RESPONSE",
                "laggards": tuple(synthetic_symbols(_LAGGARDS)),
                "lag_bars": 1,
                "artifact_column": "low_liquidity",
            }
        ),
        "conflicting_hypotheses_decay_control": MappingProxyType(
            {
                "true_hypothesis": "H2_RELATIONSHIP_DECAY",
                "laggards": tuple(synthetic_symbols(_LAGGARDS)),
                "lag_bars": 1,
                "artifact_column": "low_liquidity",
            }
        ),
        "regime_only_effect": MappingProxyType(
            {"x_state": "state_x", "z_state": "state_z", "interaction": True, "direction": 1}
        ),
        "regime_additive_control": MappingProxyType(
            {"x_state": "state_x", "z_state": "state_z", "interaction": False, "direction": 1}
        ),
        "incremental_data": MappingProxyType(
            {
                "existing_feature": "existing_feature",
                "incremental_feature": "new_feature",
                "redundant_feature": "proxy_feature",
                "horizon_bars": 1,
            }
        ),
        "equivalent_expressions": MappingProxyType(
            {"mechanism_family": "REVERSAL", "lookback_bars": _REVERSAL_LOOKBACK, "direction": -1}
        ),
        "conditional_opposing_control": MappingProxyType(
            {
                "signal": "signal",
                "condition": "condition",
                "horizon_bars": 1,
                "direction_inside": 1,
                "direction_outside": -1,
            }
        ),
        "conflicting_hypotheses_artifact_control": MappingProxyType(
            {
                "true_hypothesis": "CE_DATA_ARTIFACT",
                "laggards": tuple(synthetic_symbols(_LAGGARDS)),
                "lag_bars": 1,
                "artifact_column": "low_liquidity",
            }
        ),
    }
)


def generate_positive_fixtures(*, seed: int = 202) -> dict[str, pl.DataFrame]:
    """약한 조건부 신호, horizon별 방향 반전, 2x2 조건부 상호작용, 신규 증분 피처 등 양성 합성 데이터셋.

    Every dataset is the null GARCH-factor panel plus exactly one planted effect described in
    ``POSITIVE_FIXTURE_TRUTH`` (keys are identical). Feature columns are observable at their
    bar and affect only later returns.
    """
    _check_int("seed", seed, 0, 2**63 - 1)
    n_symbols, n_bars = _FIXTURE_SYMBOLS, _FIXTURE_BARS
    sigma = _IDIO_VOL
    out: dict[str, pl.DataFrame] = {}
    # One independent stream per dataset keeps each fixture stable when another changes.
    streams = iter(np.random.SeedSequence(seed).spawn(len(POSITIVE_FIXTURE_TRUTH)))

    def base() -> tuple[np.random.Generator, _NullComponents]:
        rng = np.random.default_rng(next(streams))
        return rng, _null_components(rng, n_symbols, n_bars)

    rng, null = base()
    drift = _ar1(rng, n_bars, n_symbols, _DRIFT_SD * sigma)
    out["weak_linear_alpha"] = _panel(rng, null.returns + _lagged(drift))

    rng, null = base()
    signal = rng.normal(0.0, 1.0, (n_bars, n_symbols))
    effect = _NONLINEAR_EFFECT * sigma * (signal**2 - 1.0)
    out["nonlinear_alpha"] = _panel(rng, null.returns + _lagged(effect), {"signal": signal})

    rng, null = base()
    signal = rng.normal(0.0, 1.0, (n_bars, n_symbols))
    effect = _asymmetric_effect(signal, sigma)
    out["asymmetric_alpha"] = _panel(rng, null.returns + _lagged(effect), {"signal": signal})

    rng, null = base()
    signal = rng.normal(0.0, 1.0, (n_bars, n_symbols))
    condition = _regime(rng, n_bars, n_symbols, _CONDITIONAL_SHARE)
    effect = _CONDITIONAL_EFFECT * sigma * signal * condition
    out["weak_conditional_signal"] = _panel(
        rng, null.returns + _lagged(effect), {"signal": signal, "condition": condition}
    )

    rng, null = base()
    drift = _ar1(rng, n_bars, n_symbols, _DRIFT_SD * sigma)
    moving_average = null.idio - _REVERSAL_MA * _lagged(null.idio)
    returns = null.betas * null.factor[:, None] + moving_average + _lagged(drift)
    out["horizon_direction_flip"] = _panel(rng, returns)

    for name, delayed in (
        ("conflicting_hypotheses", True),
        ("conflicting_hypotheses_decay_control", False),
    ):
        rng, null = base()
        factor_part = null.betas * null.factor[:, None]
        laggard = np.zeros(n_symbols, dtype=bool)
        laggard[:_LAGGARDS] = True
        if delayed:
            # H1: part of the factor move reaches laggards one bar later.
            reaction = (1.0 - _LAG_SHARE) * factor_part + _LAG_SHARE * _lagged(factor_part)
        else:
            # H2: laggards' factor loading decays after the break and never catches up.
            decay = np.where(np.arange(n_bars)[:, None] < n_bars // 2, 1.0, _DECAY_BETA_SCALE)
            reaction = factor_part * decay
        factor_part = np.where(laggard, reaction, factor_part)
        low_liquidity = rng.random((n_bars, n_symbols)) < _LOW_LIQUIDITY_SHARE
        out[name] = _panel(rng, factor_part + null.idio, {"low_liquidity": low_liquidity})

    for name, interaction in (("regime_only_effect", True), ("regime_additive_control", False)):
        rng, null = base()
        state_x = rng.normal(0.0, 1.0, (n_bars, n_symbols)) > 0.0
        state_z = _regime(rng, n_bars, n_symbols)
        effect = _regime_effect(state_x, state_z, sigma, interaction=interaction)
        out[name] = _panel(
            rng, null.returns + _lagged(effect), {"state_x": state_x, "state_z": state_z}
        )

    rng, null = base()
    existing = rng.normal(0.0, 1.0, (n_bars, n_symbols))
    innovation = rng.normal(0.0, 1.0, (n_bars, n_symbols))
    new = _INCREMENTAL_RHO * existing + math.sqrt(1.0 - _INCREMENTAL_RHO**2) * innovation
    proxy = existing + _PROXY_NOISE * rng.normal(0.0, 1.0, (n_bars, n_symbols))
    effect = sigma * (_EXISTING_LOADING * existing + _INCREMENTAL_LOADING * innovation)
    out["incremental_data"] = _panel(
        rng,
        null.returns + _lagged(effect),
        {"existing_feature": existing, "new_feature": new, "proxy_feature": proxy},
    )

    rng, null = base()
    returns = null.returns.copy()
    for t in range(_REVERSAL_LOOKBACK, n_bars):
        past = returns[t - _REVERSAL_LOOKBACK : t].sum(axis=0)
        returns[t] -= _REVERSAL_EFFECT * past
    out["equivalent_expressions"] = _panel(rng, returns)

    # Controls appended last: SeedSequence children are fixed by index, so the datasets
    # above keep their streams.
    rng, null = base()
    signal = rng.normal(0.0, 1.0, (n_bars, n_symbols))
    condition = _regime(rng, n_bars, n_symbols, _CONDITIONAL_SHARE)
    # The same signal predicts with the opposite sign, and equal strength, outside the state.
    effect = _CONDITIONAL_EFFECT * sigma * signal * np.where(condition, 1.0, -1.0)
    out["conditional_opposing_control"] = _panel(
        rng, null.returns + _lagged(effect), {"signal": signal, "condition": condition}
    )

    rng, null = base()
    factor_part = null.betas * null.factor[:, None]
    laggard = np.zeros(n_symbols, dtype=bool)
    laggard[:_LAGGARDS] = True
    low_liquidity = rng.random((n_bars, n_symbols)) < _ARTIFACT_SHARE
    # Stale prints: on a flagged bar a laggard reports the previous bar's factor move, on
    # every other bar it reacts at once. The whole delay sits on the flagged bars.
    stale = np.where(low_liquidity, _lagged(factor_part), factor_part)
    factor_part = np.where(laggard, stale, factor_part)
    out["conflicting_hypotheses_artifact_control"] = _panel(
        rng, factor_part + null.idio, {"low_liquidity": low_liquidity}
    )

    if set(out) != set(POSITIVE_FIXTURE_TRUTH):
        raise RuntimeError("positive fixtures and their ground truth are out of step")
    return out
