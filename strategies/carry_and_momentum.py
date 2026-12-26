"""Funding carry and momentum together: a cheap coin that is also rising.

The sum of both ranks, chosen before either result was seen.
"""

import polars as pl

DAY = 24


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    close = pl.col("close")
    scored = bars.with_columns(
        carry=(-pl.col("funding_sum").rolling_sum(7 * DAY)).over("symbol"),
        momentum=(close.shift(DAY) / close.shift(30 * DAY) - 1).over("symbol"),
    )
    scored = scored.filter(pl.col("eligible"), pl.col("momentum").is_finite()).with_columns(
        score=pl.col("carry").rank().over("ts") + pl.col("momentum").rank().over("ts")
    )
    # Once a day: long the best third, short the worst third, each side half of the NAV.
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
