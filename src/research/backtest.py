"""Backtest one strategy file on hourly Binance USD-M bars. Only the strategy file changes.

    uv run python -m research.backtest prepare --data-root G:/ALPHA_DATA
    uv run python -m research.backtest run strategies/xs_momentum.py [...] --data-root G:/ALPHA_DATA

A strategy file defines ``compute_forecast(bars)``. It gets one row per hour and symbol, sorted by
symbol and ts, and returns ``ts``, ``symbol``, ``target_position`` (share of NAV, negative is
short). The rows of one ts are the whole portfolio: a symbol without a row there is closed, and all
targets stay until the next returned ts. The columns of ``bars``:

* ts: the close of the hour. open, high, low, close, volume, quote_volume of that hour
* funding_rate: the last settled rate, funding_sum: all rates settled in that hour
* eligible: among the ``--top`` symbols by traded value of the 30 days before this month

Targets of symbols that are not eligible or not listed any more become zero. Everything else is the
code that the research cycle and Zone B use: the leakage audit, a fill at the next bar's close, the
pessimistic cost of the fact sheet, funding and NAV. 2025 and later cannot be read here.

This is a quick look, not evidence: strategy code runs without the sandbox (only run files that
you have read), and no verdict is written. Every run is appended to local/backtest/trials.jsonl,
because the best of many tries looks good by luck.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import NormalDist
from typing import Any

import numpy as np
import polars as pl
import yaml

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge
from evaluation.sandbox import audit_strategy_leakage
from evaluation.simulator import SimulationResult, simulate_chunks

_ROOT = Path(__file__).resolve().parents[2]
_FACTSHEET = _ROOT / "src/silos/crypto/factsheet.yaml"
_STORE = _ROOT / "local/backtest"
_LEGACY = Path.home() / "Desktop/crypto_research"  # as in research.cycle.cli
WINDOWS = {
    "discovery": (datetime(2020, 3, 1, tzinfo=UTC), datetime(2022, 1, 1, tzinfo=UTC)),
    "is": (datetime(2022, 1, 1, tzinfo=UTC), datetime(2025, 1, 1, tzinfo=UTC)),
}
_WARM_UP = timedelta(days=120)  # history before the window that a strategy may look back on
_RANK_DAYS = 30
_SUM = ("volume", "quote_volume")
_ROUNDING = 1e-9

Forecast = Callable[[pl.DataFrame], pl.DataFrame]


def hourly(minutes: pl.LazyFrame) -> pl.LazyFrame:
    """Hours labelled by their close, so that a settlement on the hour follows the hour's bar."""
    return (
        minutes.with_columns(hour=pl.col("ts").dt.truncate("1h") + timedelta(hours=1))
        .group_by("symbol", "hour")
        .agg(
            pl.col("open").sort_by("ts").first(),
            pl.col("high").max(),
            pl.col("low").min(),
            pl.col("close").sort_by("ts").last(),
            *(pl.col(name).sum() for name in _SUM),
        )
        .rename({"hour": "ts"})
    )


def prepare(bridge: CryptoLegacyDataBridge, store: Path) -> None:
    """One small file per month. A finished month is not read again."""
    store.mkdir(parents=True, exist_ok=True)
    for number in range(2020 * 12, 2025 * 12):
        start = datetime(number // 12, number % 12 + 1, 1, tzinfo=UTC)
        end = datetime((number + 1) // 12, (number + 1) % 12 + 1, 1, tzinfo=UTC)
        path = store / f"{start:%Y-%m}.parquet"
        if path.exists():
            continue
        period = {
            "start_utc": start.isoformat(),
            "end_utc": (end - timedelta(milliseconds=1)).isoformat(),
        }
        bars = hourly(bridge.scan_window("bars_1m", "perp", **period)).collect(engine="streaming")
        funding = (
            bridge.scan_window("funding", "perp", **period)
            .with_columns(pl.col("ts").dt.truncate("1m"))
            .collect()
        )
        draft = path.with_suffix(".tmp")
        bars.sort("symbol", "ts").write_parquet(draft)
        funding.select("symbol", "ts", "funding_rate").write_parquet(path.with_suffix(".funding"))
        draft.rename(path)
        print(f"{start:%Y-%m}: {bars['symbol'].n_unique()} symbols", file=sys.stderr, flush=True)


def eligible(bars: pl.DataFrame, top: int) -> pl.DataFrame:
    """``month``, ``symbol`` of the most traded symbols, ranked on the days before each month."""
    day = pl.col("ts") - timedelta(hours=1)  # the hour that closes at midnight is the old day's
    daily = bars.group_by("symbol", day=day.dt.truncate("1d")).agg(pl.col("quote_volume").sum())
    found = []
    for month in daily["day"].dt.truncate("1mo").unique().sort():
        past = daily.filter(pl.col("day").is_between(month - timedelta(_RANK_DAYS), month, "left"))
        ranked = (
            past.group_by("symbol")
            .agg(pl.len(), pl.col("quote_volume").sum())
            .filter(pl.col("len") == _RANK_DAYS)
            .sort("quote_volume", "symbol", descending=[True, False])
            .head(top)
        )
        found.append(ranked.select("symbol", month=pl.lit(month).cast(daily.schema["day"])))
    return pl.concat(found).with_columns(eligible=pl.lit(True))


def load_panel(
    store: Path, window: str, top: int, ticks: dict[str, float]
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Bars of every symbol that is ever eligible, on one grid, and their funding rows."""
    start, end = WINDOWS[window]
    first = start - _WARM_UP
    months = [path for path in sorted(store.glob("*.parquet")) if path.stem <= f"{end:%Y-%m}"]
    months = [path for path in months if path.stem >= f"{first - timedelta(31):%Y-%m}"]
    wanted = (end.year - 2020) * 12 + end.month - 1
    if len(sorted(store.glob("*.parquet"))) < wanted:
        raise FileNotFoundError(f"Run prepare first: {store} does not hold every month")
    # An hour that closes at 2025-01-01 00:00 would meet a settlement that may not be read.
    raw = pl.read_parquet(months).filter(pl.col("ts") < end)
    if unpriced := sorted(set(raw["symbol"].unique()) - ticks.keys()):
        print(f"Left out, no tick size: {unpriced}", file=sys.stderr)
        raw = raw.filter(~pl.col("symbol").is_in(unpriced))
    chosen = eligible(raw, top)
    raw = raw.filter(pl.col("ts") >= first)
    inside = chosen.filter(pl.col("month") >= start)
    raw = raw.join(inside.select("symbol").unique(), on="symbol", how="semi")

    funding = pl.read_parquet([path.with_suffix(".funding") for path in months])
    funding = (
        funding.sort("symbol", "ts")
        .filter(pl.col("ts").is_between(first, end, "left"))
        .join(raw.select("symbol").unique(), on="symbol", how="semi")
    )
    hour = pl.col("ts").dt.offset_by("59m").dt.truncate("1h")
    by_hour = funding.group_by("symbol", ts=hour, maintain_order=True).agg(
        funding_sum=pl.col("funding_rate").sum(), funding_rate=pl.col("funding_rate").last()
    )
    hours = pl.DataFrame({"ts": pl.datetime_range(first, end, "1h", closed="left", eager=True)})
    hours = hours.with_columns(pl.col("ts").cast(raw.schema["ts"]))
    span = raw.group_by("symbol").agg(listed=pl.col("ts").min(), gone=pl.col("ts").max())
    month = (pl.col("ts") - timedelta(hours=1)).dt.truncate("1mo")
    bars = (
        hours.join(span, how="cross")
        .join(raw, on=["symbol", "ts"], how="left")
        .join(by_hour, on=["symbol", "ts"], how="left")
        .with_columns(month=month.cast(chosen.schema["month"]))
        .join(chosen, on=["symbol", "month"], how="left")
        .sort("symbol", "ts")
        .with_columns(
            pl.col("close").forward_fill().over("symbol"),
            pl.col("funding_rate").forward_fill().over("symbol"),
            pl.col("funding_sum", *_SUM).fill_null(0.0),
            live=pl.col("ts").is_between(pl.col("listed"), pl.col("gone")),
        )
        .with_columns(
            *(pl.col(name).fill_null(pl.col("close")) for name in ("open", "high", "low")),
            eligible=pl.col("eligible").fill_null(False) & pl.col("live"),
        )
        .drop("month", "listed", "gone")
    )
    return bars, by_hour.select("ts", "symbol", funding_rate="funding_sum")


def load_strategy(path: Path) -> Forecast:
    spec = importlib.util.spec_from_file_location(f"strategy_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    function: Forecast = module.compute_forecast
    return function


def on_grid(bars: pl.DataFrame, forecast: pl.DataFrame, start: datetime) -> pl.DataFrame:
    """The target of every bar, kept until the next portfolio, and zero before ``start``."""
    given = forecast.select("ts", "symbol", pl.col("target_position").cast(pl.Float64))
    if given.select(pl.any_horizontal(pl.all().is_null()).any()).item():
        raise ValueError("compute_forecast returned an empty value")
    if not given["target_position"].is_finite().all():
        raise ValueError("compute_forecast returned a target that is not a number")
    if given.select("ts", "symbol").is_duplicated().any():
        raise ValueError("compute_forecast returned two targets for one bar")
    full = bars.select("ts", "symbol", "eligible").join(
        given, on=["ts", "symbol"], how="left", maintain_order="left"
    )
    if full["target_position"].count() != given.height:
        raise ValueError("compute_forecast returned a target without a bar")
    decided = pl.col("ts").is_in(given["ts"].unique().implode())
    new = pl.when(decided).then(pl.col("target_position").fill_null(0.0))
    held = new.forward_fill().over("symbol").fill_null(0.0)
    full = full.with_columns(
        target_position=pl.when(pl.col("eligible") & (pl.col("ts") >= start))
        .then(held)
        .otherwise(0.0)
    )
    gross = full.group_by("ts").agg(gross=pl.col("target_position").abs().sum())
    most = max(gross["gross"].to_list())
    if most > 1 + _ROUNDING:
        raise ValueError(
            f"The targets of one bar add up to {most:.4f} of NAV, at most 1 is allowed"
        )
    # Weights such as 1/3 can add up to 1 + 1e-16, which the simulator refuses.
    return full.drop("eligible").with_columns(pl.col("target_position") * (1 - _ROUNDING))


def simulate(
    bars: pl.DataFrame, targets: pl.DataFrame, funding: pl.DataFrame, ticks: dict[str, float]
) -> SimulationResult:
    used = targets.filter(pl.col("target_position") != 0)["symbol"].unique().sort().to_list()
    if not used:
        raise ValueError("The strategy never holds a position")
    panel = bars.select("ts", "symbol", "close").with_columns(
        target_position=targets["target_position"], year=pl.col("ts").dt.strftime("%Y-%m")
    )
    # A symbol that is listed later has no price before. Its position there is zero.
    panel = panel.filter(pl.col("symbol").is_in(used)).with_columns(
        pl.col("close").backward_fill().over("symbol")
    )
    pieces = panel.sort("symbol", "ts").partition_by("year", maintain_order=True)
    pieces.sort(key=lambda piece: str(piece["year"][0]))
    first = panel["ts"].min()
    return simulate_chunks(
        ((p.select("ts", "symbol", "close"), p.drop("close", "year")) for p in pieces),
        factsheet=yaml.safe_load(_FACTSHEET.read_text(encoding="utf-8")),
        tick_bp_by_symbol={symbol: ticks[symbol] for symbol in used},
        funding=funding.filter(pl.col("symbol").is_in(used), pl.col("ts") >= first),
    )


def _sharpe(returns: np.ndarray[Any, np.dtype[np.float64]]) -> float | None:
    """From daily returns, annualized with 365 days."""
    deviation = float(np.std(returns, ddof=1)) if returns.size > 1 else 0.0
    return float(np.mean(returns)) / deviation * math.sqrt(365) if deviation else None


def summary(result: SimulationResult, bitcoin: pl.DataFrame) -> dict[str, Any]:
    # Whole UTC days: the first hour of the window ends at 01:00, the last of a day at 00:00.
    starts = np.arange(0, result.net_returns.size, 24)
    first = datetime.fromtimestamp(int(result.bar_timestamps_ms[0]) / 1000, UTC).date()
    days = pl.DataFrame(
        {
            "day": [first + timedelta(days=n) for n in range(starts.size)],
            "net": np.add.reduceat(result.net_returns, starts),
            "gross": np.add.reduceat(result.gross_returns, starts),
        }
    )
    joined = days.join(bitcoin, on="day", how="inner")
    years = result.net_returns.size / (365 * 24)
    totals = {
        "price": result.gross_returns.sum() - result.funding_returns.sum(),
        "funding": result.funding_returns.sum(),
        "cost": -result.cost_returns.sum(),
    }
    yearly = days.group_by(year=pl.col("day").dt.year()).agg(pl.col("net")).sort("year")
    return {
        "net_sharpe": _sharpe(days["net"].to_numpy()),
        "sharpe_without_cost": _sharpe(days["gross"].to_numpy()),
        "net_cagr": result.metrics["net_cagr"],
        "max_drawdown": result.metrics["max_drawdown"],
        "turnover_per_year": float(result.turnover_one_way.sum()) / years,
        "break_even_cost_bp": result.metrics["c_star_one_way_bp"],
        "charged_cost_bp": result.cost_result.realistic_rate_bp,
        "return_per_year": {name: float(total) / years for name, total in totals.items()},
        "sharpe_by_year": {
            str(year): _sharpe(np.asarray(net, dtype=np.float64))
            for year, net in yearly.iter_rows()
        },
        "correlation_with_btc": joined.select(pl.corr("net", "btc")).item(),
        "symbols": len(result.positions_by_symbol),
        "account_ruined": result.account_ruined,
    }


def luck(trials: int, years: float) -> float:
    """The Sharpe that the best of ``trials`` worthless, unrelated strategies reaches on average.

    Bailey and López de Prado, The Deflated Sharpe Ratio (2014), with a standard error of
    1/sqrt(years) for each annual Sharpe.
    """
    if trials < 2:
        return 0.0
    normal, gamma = NormalDist(), 0.5772156649015329
    best = (1 - gamma) * normal.inv_cdf(1 - 1 / trials)
    best += gamma * normal.inv_cdf(1 - 1 / (trials * math.e))
    return best / math.sqrt(years)


def run(files: list[Path], names: list[str], top: int, bridge: CryptoLegacyDataBridge) -> None:
    ticks, log = bridge.load_tick_bp_table(), _STORE / "trials.jsonl"
    for window in names:
        start, end = WINDOWS[window]
        bars, funding = load_panel(_STORE / "hourly", window, top, ticks)
        seen = bars.filter(pl.col("close").is_not_null()).drop(
            "live"
        )  # the last hour of a delisted symbol is not known in advance
        day = (pl.col("ts") - timedelta(hours=1)).dt.date()
        bitcoin = (
            bars.filter(pl.col("symbol") == "BTCUSDT", pl.col("ts") >= start)
            .group_by(day=day, maintain_order=True)
            .agg(pl.col("close").last())
            .select("day", btc=pl.col("close").pct_change())
            .drop_nulls()
        )
        for file in files:
            code = hashlib.sha256(file.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            row: dict[str, Any] = {
                "at": datetime.now(UTC).isoformat(timespec="seconds"),
                "strategy": file.stem,
                "code": code,
                "window": window,
                "top": top,
            }
            forecast = load_strategy(file)
            targets = forecast(seen)
            audit = audit_strategy_leakage(forecast, seen, n_cuts=3, signals=targets)
            row["leakage"] = "passed" if audit.passed else audit.details
            if audit.passed:
                full = on_grid(bars, targets, start)
                inside = bars["ts"] >= start
                result = simulate(bars.filter(inside), full.filter(inside), funding, ticks)
                row |= summary(result, bitcoin)
            with log.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(row) + "\n")
            tried = {
                (old["code"], old["top"])
                for old in map(json.loads, log.read_text(encoding="utf-8").splitlines())
                if old["window"] == window
            }
            row["tried_so_far"] = len(tried)
            row["best_by_luck"] = luck(len(tried), (end - start).days / 365)
            print(json.dumps(row, ensure_ascii=False), flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("strategies", nargs="*", type=Path)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--legacy-repo", type=Path, default=_LEGACY)
    parser.add_argument("--window", choices=tuple(WINDOWS), action="append")
    parser.add_argument("--top", type=int, default=30, help="Most traded symbols. Default 30.")
    args = parser.parse_args(argv)
    if (args.command == "run") != bool(args.strategies):
        parser.error("run needs strategy files, prepare takes none")
    if args.top < 1:
        parser.error("--top must be positive")
    bridge = CryptoLegacyDataBridge(args.legacy_repo, data_root=args.data_root)
    if args.command == "prepare":
        prepare(bridge, _STORE / "hourly")
    else:
        run(args.strategies, args.window or list(WINDOWS), args.top, bridge)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
