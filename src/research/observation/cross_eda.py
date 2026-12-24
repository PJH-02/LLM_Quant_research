"""Declarative Cross-EDA operations on point-in-time market data."""

from __future__ import annotations

import math
import operator
import re
from collections.abc import Callable
from typing import Any

import polars as pl

from core.exceptions import LookaheadViolationError, PolicyViolationError

ALLOWED_OPERATIONS: frozenset[str] = frozenset(
    {"extract_state", "scan_response", "compare_relationship"}
)
ALLOWED_STATISTICS: frozenset[str] = frozenset(
    {
        "mean_return",
        "median_return",
        "t_stat_hac",
        "hit_rate",
        "rank_ic",
        "dispersion",
        "quantile_spread",
        "cond_2x2_contrast",
    }
)
_VARIABLES = frozenset(
    {
        "open",
        "high",
        "low",
        "close",
        "volume",
        "quote_volume",
        "trade_count",
        "vwap",
        "open_interest",
        "funding_rate",
        "basis",
        "basis_bp",
        "liquidation_volume",
        "bid",
        "ask",
        "spread_bp",
        "return",
        "returns",
        "log_return",
        "volatility",
        "x",
        "z",
        "X",
        "Z",
        "state_x",
        "state_z",
        "ts",
        "symbol",
        "is_listed",
        "is_delisted",
    }
)
_IDENTIFIER = r"[A-Za-z_][A-Za-z_0-9]*"
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_COMPARISON = re.compile(
    rf"(?:(?P<column>{_IDENTIFIER})\s*)?(?P<op>>=|<=|==|!=|>|<)\s*"
    rf"(?P<value>{_NUMBER}|true|false|p\d{{1,3}}|percentile\(\s*{_NUMBER}\s*\))",
    re.ASCII,
)
_PERCENTILES = (0, 100)
_NULL_TEST = re.compile(rf"(?:(?P<column>{_IDENTIFIER})\s+)?is_not_null", re.ASCII)
_OPERATORS: dict[str, Callable[[pl.Expr, Any], pl.Expr]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}


def _variable(name: str) -> None:
    if name not in _VARIABLES:
        raise PolicyViolationError(f"EDA variable is outside the allowlist: {name!r}")


def _condition(condition: str, variable: str) -> tuple[str, str, float | bool | None, bool]:
    if not isinstance(condition, str):
        raise PolicyViolationError("EDA conditions must be declarative strings")
    null_test = _NULL_TEST.fullmatch(condition.strip())
    if null_test is not None:
        column = null_test["column"] or variable
        _variable(column)
        return column, "is_not_null", None, False
    match = _COMPARISON.fullmatch(condition.strip())
    if match is None:
        raise PolicyViolationError(f"Unsupported EDA condition: {condition!r}")
    column = match["column"] or variable
    _variable(column)
    value = match["value"]
    percentile = value.startswith("p")
    if value in {"true", "false"}:
        return column, match["op"], value == "true", False
    if percentile:
        value = value[11:-1].strip() if value.startswith("percentile(") else value[1:]
    number = float(value)
    if not math.isfinite(number) or (
        percentile and not _PERCENTILES[0] <= number <= _PERCENTILES[1]
    ):
        raise PolicyViolationError(f"Invalid number in EDA condition: {condition!r}")
    return column, match["op"], number, percentile


def _ordered_bars(bars: pl.DataFrame) -> pl.DataFrame:
    keys = [key for key in ("symbol", "ts") if key in bars.columns]
    if any(bars[key].null_count() for key in keys):
        raise PolicyViolationError("EDA bar keys must be present on every row")
    if "ts" in keys and bars.select(keys).is_duplicated().any():
        raise PolicyViolationError("EDA bars must have unique timestamps per instrument")
    return bars.sort(keys, maintain_order=True) if keys else bars


def _check_bar_availability(bars: pl.DataFrame) -> None:
    """Check that bar-ordered state can use the current and earlier observations."""
    if not {"available_ms", "decision_ms"} & set(bars.columns):
        return
    if "ts" not in bars.columns:
        raise LookaheadViolationError("Bar availability requires a timestamp")
    for field in ("available_ms", "decision_ms"):
        if field in bars.columns and not bars.schema[field].is_integer():
            raise LookaheadViolationError(f"Bar {field} must be integer epoch milliseconds")
    event_ms = _epoch_ms(bars)
    available_ms = pl.col("available_ms") if "available_ms" in bars.columns else event_ms
    decision = _decision_ms(bars)
    previous = _by_symbol(decision.shift(1), bars)
    invalid = ((event_ms > available_ms) | (available_ms > decision)).fill_null(True)
    invalid |= (previous >= decision).fill_null(False)
    if bars.select(invalid.any()).item():
        raise LookaheadViolationError(
            "State requires causal, increasing per-instrument decision times"
        )


def _epoch_ms(bars: pl.DataFrame) -> pl.Expr:
    ts = pl.col("ts")
    return ts.dt.epoch("ms") if bars.schema["ts"].is_temporal() else ts


def _decision_ms(bars: pl.DataFrame) -> pl.Expr:
    if "decision_ms" in bars.columns:
        return pl.col("decision_ms")
    if "available_ms" in bars.columns:
        return pl.col("available_ms")
    return _epoch_ms(bars)


def _number_column(bars: pl.DataFrame, name: str) -> pl.Expr:
    _variable(name)
    if name not in bars.columns or not bars.schema[name].is_numeric():
        raise PolicyViolationError(f"Numeric EDA variable unavailable: {name!r}")
    value = pl.col(name).cast(pl.Float64)
    return pl.when(value.is_finite()).then(value)


def _by_symbol(expr: pl.Expr, bars: pl.DataFrame) -> pl.Expr:
    return expr.over("symbol") if "symbol" in bars.columns else expr


def extract_state(bars: pl.DataFrame, *, variable: str, conditions: list[str]) -> pl.DataFrame:
    """Return ordered bars with a Boolean state mask, preserving the bar clock.

    Percentiles such as p90 and percentile(90) use the instrument's
    observations through the current bar.
    """
    _variable(variable)
    parsed = [_condition(condition, variable) for condition in conditions]
    ordered = _ordered_bars(bars)
    _check_bar_availability(ordered)
    if variable not in bars.columns:
        raise PolicyViolationError(f"EDA variable unavailable: {variable!r}")

    predicates: list[pl.Expr] = []
    for name, operation, threshold, percentile in parsed:
        if name not in bars.columns:
            raise PolicyViolationError(f"EDA variable unavailable: {name!r}")
        if operation == "is_not_null":
            predicates.append(pl.col(name).is_not_null())
            continue
        if isinstance(threshold, bool):
            if bars.schema[name] != pl.Boolean:
                raise PolicyViolationError(f"Boolean condition requires a Boolean column: {name!r}")
            predicates.append(_OPERATORS[operation](pl.col(name), threshold))
            continue

        value = _number_column(bars, name)
        if percentile:
            assert isinstance(threshold, float)
            historical = value.cumulative_eval(
                pl.element().quantile(threshold / 100, interpolation="linear")
            )
            predicates.append(_OPERATORS[operation](value, _by_symbol(historical, bars)))
        else:
            predicates.append(_OPERATORS[operation](value, threshold))
    state = pl.all_horizontal(predicates).fill_null(False) if predicates else pl.lit(True)
    return ordered.with_columns(state.alias("state"))


def _finite(value: Any) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def _sample_statistics(
    samples: pl.DataFrame,
    *,
    predictor: str,
    response: str,
    hac_lags: int = 0,
) -> dict[str, Any]:
    values = samples[response].drop_nulls()
    average = _finite(values.mean())
    hac_t: float | None = None
    if average is not None and len(values) > 1:
        centered = pl.col(response) - average
        data = samples.with_columns(centered.alias("_centered"))
        variance = float(data.select((pl.col("_centered") ** 2).sum()).item()) / len(values)
        for lag in range(1, hac_lags + 1):
            other = _by_symbol(pl.col("_centered").shift(lag), data)
            covariance = float(data.select((pl.col("_centered") * other).sum()).item()) / len(
                values
            )
            variance += 2 * (1 - lag / (hac_lags + 1)) * covariance
        if variance > 0:
            hac_t = _finite(average / math.sqrt(variance / len(values)))
    ranked = samples.filter(pl.col(predictor).is_not_null(), pl.col(response).is_not_null())
    rank_ic = (
        ranked.select(pl.corr(predictor, response, method="spearman", propagate_nans=True)).item()
        if ranked.height > 1
        else None
    )
    lower = values.quantile(0.25, interpolation="linear")
    upper = values.quantile(0.75, interpolation="linear")
    return {
        "sample_count": len(values),
        "mean_return": average,
        "median_return": _finite(values.median()),
        "t_stat_hac": hac_t,
        "hit_rate": _finite((values > 0).mean()),
        "rank_ic": _finite(rank_ic),
        "dispersion": _finite(values.std()),
        "quantile_spread": _finite(upper - lower)
        if upper is not None and lower is not None
        else None,
    }


def _interaction(samples: pl.DataFrame) -> dict[str, Any]:
    pairs = (("state_x", "state_z"), ("x", "z"), ("X", "Z"))
    columns = next(((x, z) for x, z in pairs if {x, z} <= set(samples.columns)), None)
    if columns is None:
        raise PolicyViolationError("Interaction requires Boolean X and Z states")
    x, z = columns
    if samples.schema[x] != pl.Boolean or samples.schema[z] != pl.Boolean:
        raise PolicyViolationError("Interaction requires Boolean X and Z states")
    baselines = {
        label: _finite(
            samples.filter(pl.col(x) == x_state, pl.col(z) == z_state)["_response"].mean()
        )
        for label, x_state, z_state in (
            ("No Signal", False, False),
            ("X-only", True, False),
            ("Z-only", False, True),
            ("X|Z", True, True),
        )
    }
    mu_00, mu_10, mu_01, mu_11 = baselines.values()
    delta = None
    if mu_00 is not None and mu_10 is not None and mu_01 is not None and mu_11 is not None:
        delta = _finite((mu_11 - mu_01) - (mu_10 - mu_00))
    return {"delta_interaction": delta, "cond_2x2_contrast": delta, "baselines": baselines}


def scan_response(
    state_df: pl.DataFrame,
    *,
    target_col: str,
    horizon_bars: int,
    is_interaction_claim: bool = False,
) -> dict[str, Any]:
    """Shift targets within instruments before conditioning on decision-bar states."""
    if type(horizon_bars) is not int or horizon_bars <= 0:
        raise ValueError("horizon_bars must be a positive integer")
    ordered = _ordered_bars(state_df)
    _check_bar_availability(ordered)
    target = _number_column(ordered, target_col)
    shift = min(horizon_bars, ordered.height)
    samples = ordered.with_columns(_by_symbol(target.shift(-shift), ordered).alias("_response"))
    conditioned = samples
    if "state" in samples.columns:
        conditioned = samples.with_columns(
            pl.when(pl.col("state")).then(pl.col("_response")).alias("_response")
        )
    predictor = "state_value" if "state_value" in samples.columns else target_col
    conditioned = conditioned.with_columns(pl.col(predictor).cast(pl.Float64).alias("_predictor"))
    result = _sample_statistics(
        conditioned,
        predictor="_predictor",
        response="_response",
        hac_lags=min(horizon_bars - 1, max(0, samples.height - 1)),
    )
    if is_interaction_claim:
        result.update(_interaction(samples))
    return result


def _align_relationship(bars_a: pl.DataFrame, bars_b: pl.DataFrame) -> pl.DataFrame:
    a = _ordered_bars(bars_a)
    b = _ordered_bars(bars_b)
    _check_bar_availability(a)
    _check_bar_availability(b)
    a_value = "value" if "value" in a.columns else "close"
    b_value = "value" if "value" in b.columns else "close"
    left = pl.col(a_value).cast(pl.Float64)
    right = pl.col(b_value).cast(pl.Float64)
    left = pl.when(left.is_finite()).then(left).alias("_a")
    right = pl.when(right.is_finite()).then(right).alias("_b")
    keys = [name for name in ("symbol", "ts") if name in a.columns and name in b.columns]
    if "ts" in keys:
        if (
            "symbol" in keys
            and a["symbol"].n_unique() == b["symbol"].n_unique() == 1
            and a["symbol"][0] != b["symbol"][0]
        ):
            keys = ["ts"]
        return (
            a.with_columns(_decision_ms(a).alias("ts"))
            .select(*keys, left)
            .join(
                b.with_columns(_decision_ms(b).alias("ts")).select(*keys, right),
                on=keys,
                how="full",
                coalesce=True,
            )
            .sort(keys)
        )
    if {"ts", "symbol"} & (set(a.columns) | set(b.columns)) or a.height != b.height:
        raise PolicyViolationError("Relationship inputs require a common timestamp clock")
    return a.select(left).hstack(b.select(right))


def compare_relationship(
    bars_a: pl.DataFrame,
    bars_b: pl.DataFrame,
    *,
    window_bars: int,
    max_lag: int,
) -> dict[str, Any]:
    """Correlate A with B observed at the same or earlier bar on their common clock."""
    if type(window_bars) is not int or window_bars < 2:
        raise ValueError("window_bars must be an integer of at least two")
    if type(max_lag) is not int or max_lag < 0:
        raise ValueError("max_lag must be a nonnegative integer")
    aligned = _align_relationship(bars_a, bars_b)
    lags: dict[int, float | None] = {}
    rolling: dict[int, list[float | None]] = {}
    statistics: dict[int, dict[str, Any]] = {}
    for lag in range(max_lag + 1):
        pairs = aligned.with_columns(
            _by_symbol(pl.col("_b").shift(lag), aligned).alias("_lagged_b")
        )
        corr = pl.rolling_corr("_a", "_lagged_b", window_size=window_bars)
        series = pairs.select(_by_symbol(corr, pairs).alias("correlation"))["correlation"]
        rolling[lag] = [_finite(value) for value in series]
        lags[lag] = _finite(series.fill_nan(None).mean())
        statistics[lag] = _sample_statistics(
            pairs.with_columns(
                pl.when(pl.col("_a").is_not_null()).then(pl.col("_lagged_b")).alias("_paired_b")
            ),
            predictor="_a",
            response="_paired_b",
        )
    return {"correlations": lags, "rolling_correlations": rolling, "lag_statistics": statistics}


def _state_statistics(state: pl.DataFrame, variable: str) -> dict[str, Any]:
    if state.schema[variable] == pl.Boolean:
        value = pl.col(variable).cast(pl.Float64)
    else:
        value = _number_column(state, variable)
    samples = state.with_columns(
        value.alias("_predictor"),
        pl.when(pl.col("state")).then(value).alias("_response"),
    )
    return _sample_statistics(samples, predictor="_predictor", response="_response")
