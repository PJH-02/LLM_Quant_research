"""Unified execution and accounting simulator for Zone A (IS) and Zone B (OOS).

Both zones turn a strategy's target positions into fills, costs and NAV through this
module, so a strategy evaluated in-sample and out-of-sample is accounted for identically:
one position basis, one market clock, one funding convention, one cost model and one NAV
compounding rule. It supports a single instrument (``A1``) and cross-sectional panels of
several instruments on one shared bar grid (``A3``).

Market clock (decide at ``t``, execute at the close of ``t+1``)
    ``target_position[i, t]`` is decided with information up to the close of bar ``t`` and
    executed at the close of bar ``t+1``: ``executed[i, 0] = 0`` and
    ``executed[i, t] = target_position[i, t-1]``. Over the interval ``[t, t+1]`` the
    position ``executed[i, t]`` is held.

Returns over interval ``t`` (``0 <= t < T-1``), summed across instruments ``i``
    * price: ``executed[i, t] * (close[i, t+1] / close[i, t] - 1)``
    * funding: ``-executed[i, t] * funding_rate[i, t+1]``. A funding row stamped at bar
      timestamp ``ts[k]`` settles at the end of interval ``k-1``, on the position held over
      ``[ts[k-1], ts[k]]``; a long position pays a positive rate. Funding timestamps must lie
      on the bar grid (off-grid rows are refused, never shifted or dropped). A row stamped at
      ``ts[0]`` settles a position held before the first bar, which is zero by construction,
      so its cash flow is exactly zero.
    * cost: ``|executed[i, t+1] - executed[i, t]| * rate_bp[i] / 10_000`` with
      ``rate_bp[i] = one_way_fee_bp + tick_bp[i] * one_way_slippage_ticks`` of the factsheet's
      Stage 3 primary profile (``perp:stress/robust_1``).
    * ``net[t] = gross[t] - cost[t]`` with ``gross = price + funding``.

NAV is ``[1, cumprod(1 + net)]`` on a common NAV capital base. An account whose NAV
reaches zero or below stops at the first such bar: every series is cut there and
``account_ruined`` is set.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final

import numpy as np
import polars as pl
from numpy.typing import NDArray

from evaluation.statistics.cost_models import (
    CostFeasibilityResult,
    compute_pessimistic_cost_and_c_star,
)
from evaluation.statistics.mvs import MVSBar
from evaluation.statistics.nav_accounting import NAVMetrics, compute_nav_metrics

__all__ = [
    "PRIMARY_COST_MODEL",
    "SUPPORTED_ORDER_TYPES",
    "SimulationResult",
    "epoch_ms",
    "gross_leverage_exceeds",
    "simulate_target_positions",
    "validate_funding",
]

PRIMARY_COST_MODEL: Final = "perp:stress/robust_1"
# Phase 1 accounts only for taker execution; MULTI_LEG/CARRY/MAKER costs are deferred.
SUPPORTED_ORDER_TYPES: Final = ("TAKER",)
_MS_DIVISOR: Final = {"ms": 1, "us": 1_000, "ns": 1_000_000}
_YEAR_MS: Final = 365 * 86_400_000  # crypto trades every calendar day
_COST_RECONCILIATION_ABS_TOL: Final = 1e-9
_FILL_SCHEMA: Final = {
    "ts_ms": pl.Int64,
    "symbol": pl.String,
    "delta_position": pl.Float64,
    "cost_ratio": pl.Float64,
}


@dataclass(frozen=True)
class SimulationResult:
    """Host-side accounting of one target-position path.

    ``nav``, ``bar_timestamps_ms`` and every ``positions_by_symbol`` array have one entry
    per bar up to the last simulated bar (``T`` bars, or fewer after a ruin stop):
    ``positions_by_symbol[s][k]`` is the position executed at the close of bar ``k`` and
    held over ``[ts[k], ts[k+1]]``. The per-interval series (``gross_returns``,
    ``funding_returns``, ``cost_returns``, ``net_returns``, ``turnover_one_way``) have one
    entry fewer: entry ``t`` covers ``[ts[t], ts[t+1]]``. ``fills`` lists each non-zero
    position change at its execution timestamp ``ts[t+1]``.
    """

    nav: NDArray[np.float64]
    period_start: str
    period_end: str
    bar_timestamps_ms: NDArray[np.int64]
    gross_returns: NDArray[np.float64]
    funding_returns: NDArray[np.float64]
    cost_returns: NDArray[np.float64]
    net_returns: NDArray[np.float64]
    turnover_one_way: NDArray[np.float64]
    positions_by_symbol: dict[str, NDArray[np.float64]]
    fills: pl.DataFrame
    trade_count: int
    nav_metrics: NAVMetrics
    cost_result: CostFeasibilityResult
    metrics: dict[str, float | None]
    short_sample_warning: bool
    account_ruined: bool
    daily_bars: list[MVSBar]


# --------------------------------------------------------------------------------------
# validation helpers
# --------------------------------------------------------------------------------------


def _finite_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _real(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(f"{label} must be a real number")  # noqa: TRY004 - one error type
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{label} must be finite")
    return result


def _require_columns(frame: object, columns: tuple[str, ...], label: str) -> pl.DataFrame:
    if not isinstance(frame, pl.DataFrame):
        raise ValueError(f"{label} must be a polars DataFrame")  # noqa: TRY004 - one error type
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        raise ValueError(f"{label} is missing required columns {missing}")
    if frame.height == 0:
        raise ValueError(f"{label} must not be empty")
    return frame


def epoch_ms(series: pl.Series, label: str) -> NDArray[np.int64]:
    """Lossless epoch milliseconds of a ``Datetime`` or integer-ms ``ts`` column.

    A ``Datetime`` with sub-millisecond precision is refused rather than truncated, so a
    timestamp can never silently move onto an earlier bar.
    """
    dtype = series.dtype
    if isinstance(dtype, pl.Datetime):
        unit = dtype.time_unit or "us"
        divisor = _MS_DIVISOR[unit]
        if divisor > 1 and bool((series.dt.epoch(unit) % divisor != 0).any()):
            raise ValueError(f"{label} 'ts' has sub-millisecond precision")
        values = series.dt.epoch("ms")
    elif dtype.is_integer():
        values = series.cast(pl.Int64)
    else:
        raise ValueError(f"{label} 'ts' must be Datetime or integer epoch ms")
    if values.null_count():
        raise ValueError(f"{label} 'ts' contains null timestamps")
    return values.to_numpy().astype(np.int64, copy=False)


def _symbols(series: pl.Series, label: str) -> list[str]:
    if series.dtype != pl.String or series.null_count():
        raise ValueError(f"{label} 'symbol' must be a non-null string column")
    values = series.to_list()
    if any(not value for value in values):
        raise ValueError(f"{label} 'symbol' must not contain empty strings")
    return [str(value) for value in values]


def _real_column(series: pl.Series, label: str) -> NDArray[np.float64]:
    dtype = series.dtype
    if dtype == pl.Boolean or not dtype.is_numeric():
        raise ValueError(f"{label} must be a real-valued (non-boolean) numeric column")
    values = series.cast(pl.Float64, strict=True)
    array = values.to_numpy().astype(np.float64, copy=False)
    if values.null_count() or not np.all(np.isfinite(array)):
        raise ValueError(f"{label} must contain only finite values")
    return array


def _keyed(
    frame: pl.DataFrame, label: str
) -> tuple[NDArray[np.int64], list[str], NDArray[np.int64]]:
    """Per-row timestamps and symbols plus the row order sorted by ``(symbol, ts)``."""
    ts = epoch_ms(frame["ts"], label)
    symbols = _symbols(frame["symbol"], label)
    order = np.lexsort((ts, np.asarray(symbols, dtype=np.str_)))
    keys = list(zip((symbols[i] for i in order), (int(ts[i]) for i in order), strict=True))
    if any(left == right for left, right in itertools.pairwise(keys)):
        raise ValueError(f"{label} has duplicate (symbol, ts) rows")
    return ts, symbols, order.astype(np.int64)


@dataclass(frozen=True)
class _Panel:
    symbols: tuple[str, ...]
    ts_ms: NDArray[np.int64]
    close: NDArray[np.float64]  # (N, T)
    target: NDArray[np.float64]  # (N, T)


def _panel(bars: pl.DataFrame, signals: pl.DataFrame) -> _Panel:
    bars = _require_columns(bars, ("ts", "symbol", "close"), "bars")
    signals = _require_columns(signals, ("ts", "symbol", "target_position"), "signals")
    ts, symbols, order = _keyed(bars, "bars")
    universe = tuple(sorted(set(symbols)))
    symbol_array = np.asarray(symbols, dtype=np.str_)
    grid: NDArray[np.int64] | None = None
    for symbol in universe:
        own = ts[symbol_array == symbol]  # input order of this symbol's bars
        if own.size > 1 and np.any(np.diff(own) <= 0):
            raise ValueError(f"bars timestamps of {symbol!r} must be strictly increasing")
        if grid is None:
            grid = own
        elif not np.array_equal(own, grid):
            raise ValueError("bars of every symbol must share one timestamp grid")
    assert grid is not None  # bars is non-empty
    if grid.size < 2:
        raise ValueError("simulation needs at least two bar timestamps")
    close = _real_column(bars["close"], "bars 'close'")
    if np.any(close <= 0):
        raise ValueError("bars 'close' must be finite and positive")

    sig_ts, sig_symbols, sig_order = _keyed(signals, "signals")
    if signals.height != bars.height or not (
        np.array_equal(sig_ts[sig_order], ts[order])
        and [sig_symbols[i] for i in sig_order] == [symbols[i] for i in order]
    ):
        raise ValueError("signals must cover exactly the (symbol, ts) grid of the bars")
    target = _real_column(signals["target_position"], "signals 'target_position'")

    shape = (len(universe), grid.size)
    return _Panel(
        symbols=universe,
        ts_ms=grid,
        close=close[order].reshape(shape),
        target=target[sig_order].reshape(shape),
    )


def _tick_bps(
    tick_bp_by_symbol: Mapping[str, float] | float, symbols: tuple[str, ...]
) -> list[float]:
    if isinstance(tick_bp_by_symbol, Mapping):
        if set(tick_bp_by_symbol) != set(symbols):
            raise ValueError("tick_bp_by_symbol must name exactly the simulated symbols")
        ticks = [_real(tick_bp_by_symbol[s], f"tick_bp of {s!r}") for s in symbols]
    else:
        ticks = [_real(tick_bp_by_symbol, "tick_bp")] * len(symbols)
    if any(tick < 0 for tick in ticks):
        raise ValueError("tick_bp must be non-negative for every symbol")
    return ticks


def _primary_profile(factsheet: Mapping[str, Any]) -> tuple[float, float]:
    if not isinstance(factsheet, Mapping) or not isinstance(factsheet.get("cost_models"), Mapping):
        raise ValueError("factsheet must carry a cost_models mapping")  # noqa: TRY004
    profile = factsheet["cost_models"].get(factsheet.get("stage_3_primary"))
    if not isinstance(profile, Mapping) or profile.get("scenario") != PRIMARY_COST_MODEL:
        raise ValueError(f"factsheet stage_3_primary must be the {PRIMARY_COST_MODEL!r} profile")
    fee = _real(profile.get("one_way_fee_bp"), "one_way_fee_bp")
    ticks = _real(profile.get("one_way_slippage_ticks"), "one_way_slippage_ticks")
    if fee < 0 or ticks < 0:
        raise ValueError("the primary profile fee and slippage must be non-negative")
    return fee, ticks


def validate_funding(
    funding: object,
    symbols: tuple[str, ...] | list[str],
    grid_ts: NDArray[np.int64] | None = None,
) -> pl.DataFrame:
    """Normalized funding rows (``ts_ms``, ``symbol``, ``funding_rate``) or ``ValueError``.

    Checks the columns, lossless millisecond timestamps, finite real rates, unique
    ``(symbol, ts)`` rows and that every symbol is one of ``symbols``. With ``grid_ts``
    every row must also lie on that bar grid (the simulator checks its own bars' grid).
    Every precondition failure of this module, including a wrong type, is a ``ValueError``.
    """
    frame = _require_columns(funding, ("ts", "symbol", "funding_rate"), "funding")
    ts, names, _ = _keyed(frame, "funding")
    unknown = sorted(set(names) - set(symbols))
    if unknown:
        raise ValueError(f"funding names symbols outside the simulated universe: {unknown}")
    if grid_ts is not None:
        off_grid = ~np.isin(ts, grid_ts)
        if np.any(off_grid):
            first = int(ts[np.flatnonzero(off_grid)[0]])
            raise ValueError(f"funding timestamp {first} is not on the bar grid")
    rates = _real_column(frame["funding_rate"], "funding 'funding_rate'")
    return pl.DataFrame(
        {"ts_ms": ts, "symbol": names, "funding_rate": rates},
        schema={"ts_ms": pl.Int64, "symbol": pl.String, "funding_rate": pl.Float64},
    )


def _funding_panel(funding: pl.DataFrame | None, panel: _Panel) -> NDArray[np.float64]:
    """``rate[i, k]`` settled at bar ``k`` (zero where no funding row exists)."""
    rates = np.zeros_like(panel.close)
    if funding is None:
        return rates
    rows = validate_funding(funding, panel.symbols, panel.ts_ms)
    position = {int(ts): k for k, ts in enumerate(panel.ts_ms)}
    row_of = {symbol: i for i, symbol in enumerate(panel.symbols)}
    for ts, symbol, rate in rows.iter_rows():
        rates[row_of[symbol], position[int(ts)]] = float(rate)
    return rates


def gross_leverage_exceeds(positions: NDArray[np.float64], max_gross_leverage: float) -> bool:
    """Whether any bar's gross leverage ``sum_i |position[t, i]|`` exceeds the cap.

    ``positions`` is ``(n_bars, n_symbols)``. Each bar is summed with ``math.fsum``: the
    correctly rounded sum of the exact values, independent of symbol order and of any
    numpy reduction strategy. The comparison is strict and has no tolerance, and every
    caller (the simulator and the Zone B signal readers) uses this one function, so they
    always accept and refuse the same bars.

    Any single magnitude above the cap exceeds it outright. ``math.fsum`` raises
    ``OverflowError`` only when the exact sum of finite non-negative magnitudes exceeds the
    largest finite float, hence every finite cap, so an overflowing bar exceeds the cap.
    """
    table = np.abs(np.asarray(positions, dtype=np.float64))
    if table.ndim != 2:
        raise ValueError("positions must be a (n_bars, n_symbols) array")
    cap = float(max_gross_leverage)
    if bool(np.any(table > cap)):
        return True
    try:
        return any(math.fsum(row) > cap for row in table.tolist())
    except OverflowError:
        return True


def _utc_date(moment_ms: int) -> date:
    return datetime.fromtimestamp(moment_ms / 1000, UTC).date()


# --------------------------------------------------------------------------------------
# simulation
# --------------------------------------------------------------------------------------


def simulate_target_positions(
    bars: pl.DataFrame,
    signals: pl.DataFrame,
    *,
    factsheet: Mapping[str, Any],
    tick_bp_by_symbol: Mapping[str, float] | float,
    funding: pl.DataFrame | None = None,
    max_gross_leverage: float = 1.0,
    order_type: str = "TAKER",
) -> SimulationResult:
    """Fills, robust_1 cost, funding and NAV for target positions (see the module docstring).

    ``bars`` needs ``ts``/``symbol``/``close`` and ``signals`` needs ``ts``/``symbol``/
    ``target_position`` on exactly the same ``(symbol, ts)`` grid. Every bar's gross
    leverage ``sum_i |target_position[i, t]|`` must not exceed ``max_gross_leverage``.
    Any violated precondition raises ``ValueError``.
    """
    if order_type not in SUPPORTED_ORDER_TYPES:
        raise ValueError(
            f"order_type {order_type!r} is not supported; the simulator accounts only for "
            f"{SUPPORTED_ORDER_TYPES} execution"
        )
    leverage_cap = _real(max_gross_leverage, "max_gross_leverage")
    if leverage_cap <= 0:
        raise ValueError("max_gross_leverage must be positive")
    panel = _panel(bars, signals)
    ticks = _tick_bps(tick_bp_by_symbol, panel.symbols)
    fee_bp, slippage_ticks = _primary_profile(factsheet)
    if gross_leverage_exceeds(panel.target.T, leverage_cap):
        raise ValueError(f"gross leverage sum |target_position| exceeds {leverage_cap}")
    funding_rates = _funding_panel(funding, panel)

    rate = np.array([fee_bp + tick * slippage_ticks for tick in ticks], dtype=np.float64)
    executed = np.concatenate([np.zeros((panel.target.shape[0], 1)), panel.target[:, :-1]], axis=1)
    price_ret = executed[:, :-1] * (panel.close[:, 1:] / panel.close[:, :-1] - 1.0)
    funding_ret = -executed[:, :-1] * funding_rates[:, 1:]
    traded = np.abs(np.diff(executed, axis=1))
    cost_by_symbol = traded * (rate / 10_000.0)[:, None]

    gross = np.sum(price_ret, axis=0) + np.sum(funding_ret, axis=0)
    funding_total = np.sum(funding_ret, axis=0)
    cost = np.sum(cost_by_symbol, axis=0)
    turnover = np.sum(traded, axis=0)
    net = gross - cost
    nav = np.concatenate([[1.0], np.cumprod(1.0 + net)])
    ruined = np.flatnonzero(nav <= 0.0)
    last = int(ruined[0]) if ruined.size else nav.size - 1  # a wiped-out account stops
    nav = nav[: last + 1]
    gross, funding_total, cost = gross[:last], funding_total[:last], cost[:last]
    net, turnover = net[:last], turnover[:last]
    traded, cost_by_symbol = traded[:, :last], cost_by_symbol[:, :last]
    executed = executed[:, : last + 1]
    ts_ms = panel.ts_ms

    period_start = _utc_date(int(ts_ms[0])).isoformat()
    period_end = _utc_date(int(ts_ms[last])).isoformat()
    bar_ms = float(np.median(np.diff(ts_ms)))
    nav_metrics = compute_nav_metrics(
        nav,
        np.zeros_like(nav),
        periods_per_year=_YEAR_MS / bar_ms,
        period_start=period_start,
        period_end=period_end,
    )

    per_symbol_turnover = [math.fsum(row) for row in traded]
    total_turnover = math.fsum(per_symbol_turnover)
    if len(set(ticks)) == 1:
        weighted_tick = ticks[0]
    elif total_turnover > 0:
        weighted_tick = (
            math.fsum(t * v for t, v in zip(ticks, per_symbol_turnover, strict=True))
            / total_turnover
        )
    else:  # nothing traded: the cost is zero whatever tick is used
        weighted_tick = math.fsum(ticks) / len(ticks)
    cost_result = compute_pessimistic_cost_and_c_star(
        gross, turnover, order_type=order_type, factsheet=dict(factsheet), tick_bp=weighted_tick
    )
    if cost_result.method != PRIMARY_COST_MODEL or cost_result.blocked_reason is not None:
        raise ValueError(f"primary cost model unavailable ({cost_result.method!r})")
    pessimistic = cost_result.pessimistic_cost_ratio
    if pessimistic is None or not math.isclose(
        math.fsum(cost), pessimistic, rel_tol=0.0, abs_tol=_COST_RECONCILIATION_ABS_TOL
    ):
        raise ValueError("simulated execution costs do not reconcile with the primary cost model")

    trade_count = int(np.count_nonzero(traded))
    metrics: dict[str, float | None] = {
        "net_calmar": _finite_or_none(nav_metrics.calmar),
        "net_sharpe": _finite_or_none(nav_metrics.sharpe_annualized),
        "max_drawdown": _finite_or_none(nav_metrics.max_drawdown),
        "trade_count": float(trade_count),
        "net_cagr": _finite_or_none(nav_metrics.cagr),
        "total_return": _finite_or_none(nav_metrics.total_return),
        "pessimistic_cost_ratio": _finite_or_none(pessimistic),
        "zero_fee_info_ratio": _finite_or_none(cost_result.zero_fee_info_ratio),
        "c_star_one_way_bp": _finite_or_none(cost_result.c_star_one_way_bp),
        "cost_margin": _finite_or_none(cost_result.cost_margin),
    }

    fill_rows: dict[str, list[Any]] = {name: [] for name in _FILL_SCHEMA}
    deltas = np.diff(executed, axis=1)
    for t in range(last):
        for i, symbol in enumerate(panel.symbols):
            if traded[i, t] != 0.0:
                fill_rows["ts_ms"].append(int(ts_ms[t + 1]))
                fill_rows["symbol"].append(symbol)
                fill_rows["delta_position"].append(float(deltas[i, t]))
                fill_rows["cost_ratio"].append(float(cost_by_symbol[i, t]))
    fills = pl.DataFrame(fill_rows, schema=_FILL_SCHEMA)

    daily: dict[date, tuple[list[float], int, list[float]]] = {}
    trades_per_interval = np.count_nonzero(traded, axis=0)
    for t in range(last):
        day = _utc_date(int(ts_ms[t + 1]))
        pnl, trades, flow = daily.setdefault(day, ([], 0, []))
        pnl.append(float(net[t]))
        flow.append(float(turnover[t]))
        daily[day] = (pnl, trades + int(trades_per_interval[t]), flow)
    daily_bars = [
        MVSBar(
            date_utc=day,
            pnl_ratio=math.fsum(pnl),
            trade_count=trades,
            turnover_one_way=math.fsum(flow),
        )
        for day, (pnl, trades, flow) in sorted(daily.items())
    ]

    return SimulationResult(
        nav=nav,
        period_start=period_start,
        period_end=period_end,
        bar_timestamps_ms=ts_ms[: last + 1].copy(),
        gross_returns=gross,
        funding_returns=funding_total,
        cost_returns=cost,
        net_returns=net,
        turnover_one_way=turnover,
        positions_by_symbol={s: executed[i].copy() for i, s in enumerate(panel.symbols)},
        fills=fills,
        trade_count=trade_count,
        nav_metrics=nav_metrics,
        cost_result=cost_result,
        metrics=metrics,
        short_sample_warning=bool(nav_metrics.short_sample_warning),
        account_ruined=bool(ruined.size),
        daily_bars=daily_bars,
    )
