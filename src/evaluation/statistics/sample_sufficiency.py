"""Measure evidence in trade events and calendar coverage."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

import numpy as np
from numpy.typing import NDArray

from . import _finite_number, _integer_at_least

_DateLike = date | datetime | str | np.datetime64


def _utc_timestamp(value: _DateLike) -> tuple[datetime, bool]:
    """Return a UTC timestamp and whether the source had only date precision."""
    if isinstance(value, np.datetime64):
        value = str(value)
    if isinstance(value, str):
        iso_value = value
        try:
            value = date.fromisoformat(iso_value)
        except ValueError:
            value = datetime.fromisoformat(iso_value)
    if isinstance(value, datetime):
        timestamp = (
            value.replace(tzinfo=UTC) if value.utcoffset() is None else value.astimezone(UTC)
        )
        return timestamp, False
    if isinstance(value, date):
        return datetime.combine(value, time.min, UTC), True
    raise TypeError("Expected a date, datetime or ISO 8601 string")


@dataclass(frozen=True)
class SampleSufficiencyResult:
    effective_trades: int
    raw_trades: int
    active_days: int
    calendar_days: int
    sufficient: bool
    reasons: tuple[str, ...]


def evaluate_sample_sufficiency(
    trade_timestamps_or_dates: Sequence[_DateLike] | NDArray[np.generic],
    calendar_start: _DateLike,
    calendar_end: _DateLike,
    *,
    min_effective_trades: int = 20,
    min_active_days: int = 10,
    min_calendar_days: int = 30,
    symbols: Sequence[str] | NDArray[np.str_] | None = None,
    cluster_window_minutes: float = 60,
) -> SampleSufficiencyResult:
    """Count events across symbols using greedy, half-open UTC time windows.

    Calendar bounds are inclusive UTC dates. A day with any date-only input
    contributes one event, as intraday separation cannot be established there.
    Naive timestamps are interpreted as UTC.
    """
    thresholds = (
        ("effective_trades", _integer_at_least(min_effective_trades, "min_effective_trades", 0)),
        ("active_days", _integer_at_least(min_active_days, "min_active_days", 0)),
        ("calendar_days", _integer_at_least(min_calendar_days, "min_calendar_days", 1)),
    )
    window = _finite_number(cluster_window_minutes, "cluster_window_minutes")
    if window <= 0:
        raise ValueError("cluster_window_minutes must be positive")
    start, _ = _utc_timestamp(calendar_start)
    end, _ = _utc_timestamp(calendar_end)
    if end < start:
        raise ValueError("calendar_end must be on or after calendar_start")
    raw_trades = len(trade_timestamps_or_dates)
    if symbols is not None and len(symbols) != raw_trades:
        raise ValueError("symbols and trade timestamps must have matching lengths")

    entries = [_utc_timestamp(value) for value in trade_timestamps_or_dates]
    days = {timestamp.date() for timestamp, _ in entries}
    if any(not start.date() <= day <= end.date() for day in days):
        raise ValueError("Trade dates must be within the evaluation calendar")
    date_only_days = {timestamp.date() for timestamp, date_only in entries if date_only}
    intraday = sorted(
        timestamp for timestamp, _ in entries if timestamp.date() not in date_only_days
    )
    effective_trades = len(date_only_days)
    cluster_start: datetime | None = None
    for timestamp in intraday:
        if cluster_start is None or (timestamp - cluster_start).total_seconds() / 60 >= window:
            effective_trades += 1
            cluster_start = timestamp

    active_days = len(days)
    calendar_days = (end.date() - start.date()).days + 1
    reasons = tuple(
        f"{name}={actual} is below minimum {minimum}"
        for (name, minimum), actual in zip(
            thresholds, (effective_trades, active_days, calendar_days), strict=True
        )
        if actual < minimum
    )
    return SampleSufficiencyResult(
        effective_trades, raw_trades, active_days, calendar_days, not reasons, reasons
    )
