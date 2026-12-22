"""Run the legacy taker simulator and expose its statistical calibration status."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import polars as pl

from core.exceptions import PolicyViolationError

from . import _legacy_module
from .data_bridge import _checked_path

LEGACY_STATS_CALIBRATION: dict[str, bool] = {
    "nw_lags_h": True,
    "nw_lags_2h": True,
    "stationary_bootstrap": True,
    "holm": True,
    "romano_wolf": True,
    "dsr": True,
    "fama_macbeth": False,
    "ecm": False,
    "event_bootstrap": False,
    "panel_bootstrap": False,
}
_COST_SCENARIOS = {
    "perp:stress/robust_1",
    "perp:stress/base",
    "perp:base/base",
    "spot:stress/robust_1",
}
_ONE_MINUTE_MS = 60_000


def stats_calibration_metadata(method: str) -> dict[str, str | bool]:
    calibrated = LEGACY_STATS_CALIBRATION[method]
    metadata: dict[str, str | bool] = {"method": method, "calibrated": calibrated}
    if not calibrated:
        metadata["uncalibrated_warning"] = f"{method} requires separate size calibration"
    return metadata


def build_cost_model(scenario: str, tick_bp_map: dict[str, float], legacy_repo_root: Path) -> Any:
    if scenario.casefold() == "maker":
        raise PolicyViolationError("BLOCKED_CAPABILITY: the legacy engine only models taker fills")
    if scenario not in _COST_SCENARIOS:
        raise ValueError(f"Unsupported cost scenario: {scenario}")
    product, fee_and_slip = scenario.split(":")
    fee, slip = fee_and_slip.split("/")
    venue = "binance_um" if product == "perp" else "binance_spot"
    root = _checked_path(legacy_repo_root)
    config = _checked_path(root / "config" / "cost_table.yaml", within=root)
    costs = _legacy_module("alpha.bt.costs", root)
    return costs.CostModel.load(
        path=config,
        tick_bp=tick_bp_map.copy(),
        venue=venue,
        product=product,
        fee_scenario=fee,
        slip_scenario=slip,
    )


def run_legacy_backtest(
    bars: pl.DataFrame,
    orders: pl.DataFrame,
    cost_model: Any,
    funding: pl.DataFrame | None = None,
    *,
    exec_lag_bars: int = 1,
    max_exec_delay_ms: int = 120_000,
) -> dict[str, Any]:
    """Run one-minute signals through the legacy engine and return daily net PnL."""
    if (
        "order_type" in orders.columns
        and orders.select((pl.col("order_type").str.to_uppercase() == "MAKER").any()).item()
    ):
        raise PolicyViolationError("BLOCKED_CAPABILITY: the legacy engine only models taker fills")
    engine = _legacy_module("alpha.bt.engine")
    result = engine.run_backtest(
        bars,
        orders,
        cost_model,
        "none" if funding is None and cost_model.product == "spot" else funding,
        signal_interval_ms=_ONE_MINUTE_MS,
        exec_lag_bars=exec_lag_bars,
        max_exec_delay_ms=max_exec_delay_ms,
    )
    return {
        "fills": result.fills,
        "daily_nav": result.daily,
        "summary": result.summary,
        "skipped": result.skipped,
    }


def check_no_lookahead_and_causality(
    signal_fn: Any, run_fn: Any, bars: pl.DataFrame, cuts: list[int], signal_interval_ms: int
) -> None:
    invariants = _legacy_module("alpha.bt.invariants")

    def fills(frame: pl.DataFrame) -> pl.DataFrame:
        backtest: Callable[[pl.DataFrame], pl.DataFrame | dict[str, Any]] = run_fn
        result = backtest(frame)
        table: pl.DataFrame = result["fills"] if isinstance(result, dict) else result
        if "time" not in table.columns:
            return table.with_columns(pl.col("t_ms").cast(pl.Datetime("ms", "UTC")).alias("time"))
        return table

    invariants.assert_no_lookahead(signal_fn, bars, cuts, signal_interval_ms)
    invariants.assert_fills_causal(fills, bars, cuts)
