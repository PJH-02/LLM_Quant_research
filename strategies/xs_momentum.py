"""Momentum across coins: news spreads slowly, so the winners of a month keep winning.

30-day return without the last day, which tends to reverse.
"""

import polars as pl

DAY = 24


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    close = pl.col("close")
    score = close.shift(DAY) / close.shift(30 * DAY) - 1
    scored = bars.with_columns(score=score.over("symbol"))
    # Once a day: long the strongest third, short the weakest third, each side half of the NAV.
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
