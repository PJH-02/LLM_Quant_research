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
    # Coins with the same score share a place, so the alphabet never decides.
    daily = scored.filter(
        pl.col("ts").dt.hour() == 0, pl.col("eligible"), pl.col("score").is_finite()
    ).with_columns(place=pl.col("score").rank().over("ts"), count=pl.len().over("ts"))
    third = pl.col("count") // 3
    daily = daily.with_columns(
        long=pl.col("place") >= pl.col("count") + 1 - third, short=pl.col("place") <= third
    )
    longs, shorts = pl.col("long").sum().over("ts"), pl.col("short").sum().over("ts")
    weight = pl.col("long") / longs - pl.col("short") / shorts
    both = (longs > 0) & (shorts > 0)
    return daily.select(
        "ts", "symbol", target_position=pl.when(both).then(weight / 2).otherwise(0.0)
    )
