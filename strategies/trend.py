"""Trend of each coin on its own: long above its price of 30 days ago, short below.

Every eligible coin gets the same risk: its weight falls with its 30-day volatility.
"""

import polars as pl

DAY = 24


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    close = pl.col("close")
    scored = bars.with_columns(change=(close / close.shift(1) - 1).over("symbol")).with_columns(
        sign=(close / close.shift(30 * DAY) - 1).sign().over("symbol"),
        risk=pl.col("change").rolling_std(30 * DAY).over("symbol"),
    )
    daily = scored.filter(
        pl.col("ts").dt.hour() == 0,
        pl.col("eligible"),
        pl.col("risk") > 0,
        pl.col("sign").is_finite(),
    )
    calm = 1 / pl.col("risk")
    weight = pl.col("sign") * calm / calm.sum().over("ts")
    return daily.select("ts", "symbol", target_position=weight)
