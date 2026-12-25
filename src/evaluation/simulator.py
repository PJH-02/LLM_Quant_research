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

A settlement that ``funding`` lacks counts as zero, and so does ``funding=None``. The callers of
both zones therefore check the feed first (``evaluation.funding_coverage``, which also states
the losses it cannot notice).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Mapping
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
    "simulate_chunks",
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


def _require_on_grid(ts: NDArray[np.int64], grid_ts: NDArray[np.int64]) -> None:
    off_grid = ~np.isin(ts, grid_ts)
    if np.any(off_grid):
        first = int(ts[np.flatnonzero(off_grid)[0]])
        raise ValueError(f"funding timestamp {first} is not on the bar grid")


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
        _require_on_grid(ts, grid_ts)
    rates = _real_column(frame["funding_rate"], "funding 'funding_rate'")
    return pl.DataFrame(
        {"ts_ms": ts, "symbol": names, "funding_rate": rates},
        schema={"ts_ms": pl.Int64, "symbol": pl.String, "funding_rate": pl.Float64},
    )


def _funding_panel(funding: pl.DataFrame | None, panel: _Panel) -> NDArray[np.float64]:
    """``rate[i, k]`` settled at bar ``k`` (zero where no funding row exists).

    ``funding`` holds validated rows of the whole run; rows of other chunks are left out.
    """
    rates = np.zeros_like(panel.close)
    if funding is None:
        return rates
    rows = funding.filter(pl.Series(np.isin(funding["ts_ms"].to_numpy(), panel.ts_ms)))
    row_of = {symbol: i for i, symbol in enumerate(panel.symbols)}
    where = [row_of[symbol] for symbol in rows["symbol"].to_list()]
    at = np.searchsorted(panel.ts_ms, rows["ts_ms"].to_numpy())
    rates[where, at] = rows["funding_rate"].to_numpy()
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
    return simulate_chunks(
        [(bars, signals)],
        factsheet=factsheet,
        tick_bp_by_symbol=tick_bp_by_symbol,
        funding=funding,
        max_gross_leverage=max_gross_leverage,
        order_type=order_type,
    )


def simulate_chunks(
    chunks: Iterable[tuple[pl.DataFrame, pl.DataFrame]],
    *,
    factsheet: Mapping[str, Any],
    tick_bp_by_symbol: Mapping[str, float] | float,
    funding: pl.DataFrame | None = None,
    max_gross_leverage: float = 1.0,
    order_type: str = "TAKER",
) -> SimulationResult:
    """``simulate_target_positions`` over consecutive ``(bars, signals)`` pieces of one window.

    Only one piece is held at a time. The close, target and position of the last bar and the
    NAV carry over, so the interval between two pieces is accounted for like any other. Every
    piece must hold the same symbols; ``funding`` covers the whole window.
    """
    if order_type not in SUPPORTED_ORDER_TYPES:
        raise ValueError(
            f"order_type {order_type!r} is not supported; the simulator accounts only for "
            f"{SUPPORTED_ORDER_TYPES} execution"
        )
    leverage_cap = _real(max_gross_leverage, "max_gross_leverage")
    if leverage_cap <= 0:
        raise ValueError("max_gross_leverage must be positive")

    symbols: tuple[str, ...] = ()
    ticks: list[float] = []
    rate = np.empty(0)
    grids: list[NDArray[np.int64]] = []
    series: list[tuple[NDArray[np.float64], ...]] = []  # nav, gross, funding, cost, net, turnover
    held: list[NDArray[np.float64]] = []  # executed positions, (N, bars)
    trade_counts: list[NDArray[np.int64]] = []
    symbol_turnover: list[list[float]] = []
    fill_frames = [pl.DataFrame(schema=_FILL_SCHEMA)]
    last_nav, ruined = 1.0, False
    last_close = last_target = last_executed = np.empty((0, 1))
    for bars, signals in chunks:
        panel = _panel(bars, signals)
        first = not grids
        if first:
            symbols = panel.symbols
            ticks = _tick_bps(tick_bp_by_symbol, symbols)
            fee_bp, slippage_ticks = _primary_profile(factsheet)
            rate = np.array([fee_bp + tick * slippage_ticks for tick in ticks], dtype=np.float64)
            if funding is not None:
                funding = validate_funding(funding, symbols)
            last_target = np.zeros((len(symbols), 1))
        elif panel.symbols != symbols:
            raise ValueError("bars of every symbol must share one timestamp grid")
        elif panel.ts_ms[0] <= grids[-1][-1]:
            raise ValueError("chunks must follow each other in time")
        if gross_leverage_exceeds(panel.target.T, leverage_cap):
            raise ValueError(f"gross leverage sum |target_position| exceeds {leverage_cap}")
        grids.append(panel.ts_ms)
        if ruined:
            continue  # the account stopped earlier; the rest is only validated

        close, closing_ts = panel.close, panel.ts_ms
        rates = _funding_panel(funding, panel)
        executed = np.concatenate([last_target, panel.target[:, :-1]], axis=1)
        last_target = panel.target[:, -1:]
        if first:
            rates, closing_ts = rates[:, 1:], closing_ts[1:]
        else:
            close = np.concatenate([last_close, close], axis=1)
            executed = np.concatenate([last_executed, executed], axis=1)
        last_close, last_executed = close[:, -1:], executed[:, -1:]

        price_ret = executed[:, :-1] * (close[:, 1:] / close[:, :-1] - 1.0)
        funding_ret = -executed[:, :-1] * rates
        deltas = np.diff(executed, axis=1)
        traded = np.abs(deltas)
        cost_by_symbol = traded * (rate / 10_000.0)[:, None]
        funding_total = np.sum(funding_ret, axis=0)
        gross = np.sum(price_ret, axis=0) + funding_total
        cost = np.sum(cost_by_symbol, axis=0)
        net = gross - cost
        nav = np.cumprod(np.concatenate([[last_nav], 1.0 + net]))
        stops = np.flatnonzero(nav <= 0.0)
        ruined = bool(stops.size)
        last = int(stops[0]) if ruined else nav.size - 1  # a wiped-out account stops
        last_nav = float(nav[last])

        traded, cost_by_symbol = traded[:, :last], cost_by_symbol[:, :last]
        own = slice(0 if first else 1, last + 1)  # entry 0 repeats the bar before this chunk
        turnover = np.sum(traded, axis=0)
        series.append(
            (nav[own], gross[:last], funding_total[:last], cost[:last], net[:last], turnover)
        )
        held.append(executed[:, own].copy())
        trade_counts.append(np.count_nonzero(traded, axis=0))
        symbol_turnover.append([math.fsum(row) for row in traded])
        at, who = np.nonzero(traded.T)
        fill_frames.append(
            pl.DataFrame(
                {
                    "ts_ms": closing_ts[at],
                    "symbol": [symbols[i] for i in who],
                    "delta_position": deltas[who, at],
                    "cost_ratio": cost_by_symbol[who, at],
                },
                schema=_FILL_SCHEMA,
            )
        )

    if not grids or sum(grid.size for grid in grids) < 2:
        raise ValueError("simulation needs at least two bar timestamps")
    ts_ms = np.concatenate(grids)
    if funding is not None:
        _require_on_grid(funding["ts_ms"].to_numpy(), ts_ms)
    nav, gross, funding_total, cost, net, turnover = (
        np.concatenate(parts) for parts in zip(*series, strict=True)
    )
    executed = np.concatenate(held, axis=1)
    trades_per_interval = np.concatenate(trade_counts)
    fills = pl.concat(fill_frames)
    last = net.size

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

    per_symbol_turnover = [math.fsum(parts) for parts in zip(*symbol_turnover, strict=True)]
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

    trade_count = fills.height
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

    daily: dict[date, tuple[list[float], int, list[float]]] = {}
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
        positions_by_symbol={s: executed[i] for i, s in enumerate(symbols)},
        fills=fills,
        trade_count=trade_count,
        nav_metrics=nav_metrics,
        cost_result=cost_result,
        metrics=metrics,
        short_sample_warning=bool(nav_metrics.short_sample_warning),
        account_ruined=ruined,
        daily_bars=daily_bars,
    )
