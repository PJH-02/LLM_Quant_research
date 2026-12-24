"""Funding coverage: a lost settlement is reported, never counted as zero (synthetic feeds)."""

from __future__ import annotations

import polars as pl
import pytest

from evaluation.funding_coverage import missing_funding

HOUR = 3_600_000
START = 1_735_689_600_000  # 2025-01-01T00:00Z
END = START + 30 * 24 * HOUR - 1


def feed(
    hours: list[float], symbol: str = "AAA", intervals: list[float | None] | None = None
) -> pl.DataFrame:
    frame = pl.DataFrame(
        {
            "ts": [START + round(hour * HOUR) for hour in hours],
            "symbol": [symbol] * len(hours),
            "funding_rate": [0.0] * len(hours),
        },
        schema={"ts": pl.Int64, "symbol": pl.String, "funding_rate": pl.Float64},
    )
    if intervals is not None:
        frame = frame.with_columns(pl.Series("funding_interval_hours", intervals, pl.Float64))
    return frame


EVERY_8H = [float(hour) for hour in range(0, 720, 8)]


def test_complete_feed_with_zero_rates_passes() -> None:
    assert missing_funding(feed(EVERY_8H), ["AAA"], START, END) == {}
    # No settlement at the window start: the first one is due 8 hours in.
    assert missing_funding(feed(EVERY_8H[1:]), ["AAA"], START, END) == {}


@pytest.mark.parametrize(
    ("hours", "gaps"),
    [
        ([], [(START, END)]),
        (EVERY_8H[:1], [(START, END)]),
        (EVERY_8H[2:], [(START, START + 16 * HOUR)]),
        (EVERY_8H[:-1], [(START + 704 * HOUR, END)]),
        (EVERY_8H[:5] + EVERY_8H[6:], [(START + 32 * HOUR, START + 48 * HOUR)]),
    ],
    ids=["empty", "first-only", "late-start", "early-end", "one-lost"],
)
def test_lost_settlements_are_named(hours: list[float], gaps: list[tuple[int, int]]) -> None:
    assert missing_funding(feed(hours), ["AAA"], START, END) == {"AAA": gaps}


def test_every_second_settlement_lost_and_symbols_are_separate() -> None:
    both = pl.concat([feed(EVERY_8H[::2]), feed(EVERY_8H, "BBB")])
    missing = missing_funding(both, ["AAA", "BBB", "CCC"], START, END)
    assert set(missing) == {"AAA", "CCC"}
    assert len(missing["AAA"]) == len(EVERY_8H) // 2


def test_raw_and_minute_aligned_stamps_get_the_same_answer() -> None:
    late = feed(EVERY_8H).with_columns(pl.col("ts") + pl.Series([47, 0, 12] * 30))
    assert missing_funding(late, ["AAA"], START, END) == {}
    minute_late = feed([*EVERY_8H[:5], 40 + 1 / 60, *EVERY_8H[6:]])
    assert set(missing_funding(minute_late, ["AAA"], START, END)) == {"AAA"}


def test_interval_column_replaces_the_8_hour_rule_row_by_row() -> None:
    hourly = [float(hour) for hour in range(720)]
    lost = hourly[:100] + hourly[101:]
    assert missing_funding(feed(lost), ["AAA"], START, END) == {}  # the stated blind spot
    assert missing_funding(feed(lost, intervals=[1.0] * 719), ["AAA"], START, END) == {
        "AAA": [(START + 99 * HOUR, START + 101 * HOUR)]
    }
    change = [*EVERY_8H[:50], *hourly[393:]]  # 8-hourly up to hour 392, then hourly
    intervals: list[float | None] = [8.0] * 50 + [1.0] * (len(change) - 50)
    assert missing_funding(feed(change, intervals=intervals), ["AAA"], START, END) == {}
    # An unusable interval never allows more than the 8-hour rule.
    for bad in (None, 0.0, -1.0, float("nan"), 1e9):
        gaps = missing_funding(feed(EVERY_8H[::2], intervals=[bad] * 45), ["AAA"], START, END)
        assert len(gaps["AAA"]) == 45


@pytest.mark.parametrize("piece_hours", [5, 24, 37])
def test_pieces_report_the_gaps_of_the_whole_window(piece_hours: int) -> None:
    lost = feed([hour for hour in EVERY_8H if hour not in (24.0, 72.0, 80.0, 400.0)])
    whole = missing_funding(lost, ["AAA"], START, END)["AAA"]
    assert len(whole) == 3
    found: set[tuple[int, int]] = set()
    for start in range(START, END, piece_hours * HOUR):
        stop = min(start + piece_hours * HOUR, END)
        found.update(missing_funding(lost, ["AAA"], start, stop).get("AAA", []))
    assert sorted(found) == whole
