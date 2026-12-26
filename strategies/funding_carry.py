"""Funding carry: crowded longs pay funding, and whoever takes the other side is paid for it.

Long the coins with the lowest funding of the last week, short those with the highest.
"""

import polars as pl

DAY = 24


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    score = -pl.col("funding_sum").rolling_sum(7 * DAY)
    scored = bars.with_columns(score=score.over("symbol"))
    # Once a day: long the cheapest third, short the dearest third, each side half of the NAV.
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
