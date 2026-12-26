"""Low volatility: lottery-like coins are bought for the thrill and are too expensive.

30 days of hourly returns.
"""

import polars as pl

DAY = 24


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    change = (pl.col("close") / pl.col("close").shift(1) - 1).over("symbol")
    scored = bars.with_columns(change=change).with_columns(
        score=-pl.col("change").rolling_std(30 * DAY).over("symbol")
    )
    # Once a day: long the calmest third, short the wildest third, each side half of the NAV.
    daily = scored.filter(
        pl.col("ts").dt.hour() == 0, pl.col("eligible"), pl.col("score").is_finite()
    ).with_columns(place=pl.col("score").rank("ordinal").over("ts"), count=pl.len().over("ts"))
    side = pl.col("count") // 3
    sign = (
        pl.when(pl.col("place") > pl.col("count") - side)
        .then(1.0)
        .when(pl.col("place") <= side)
        .then(-1.0)
        .otherwise(0.0)
    )
    weight = pl.when(side > 0).then(sign / (2 * side)).otherwise(0.0)
    return daily.select("ts", "symbol", target_position=weight)
