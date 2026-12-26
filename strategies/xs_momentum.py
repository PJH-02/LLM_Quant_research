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
