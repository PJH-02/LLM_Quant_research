"""Which funding settlements a feed lacks, judged from the feed alone (both zones use this)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

import numpy as np
import polars as pl
from numpy.typing import NDArray

from evaluation.simulator import epoch_ms

__all__ = ["INTERVAL_COLUMN", "missing_funding"]

INTERVAL_COLUMN: Final = "funding_interval_hours"
MAX_INTERVAL_HOURS: Final = 8.0
_HOUR_MS: Final = 3_600_000
_MINUTE_MS: Final = 60_000
# The archive stamps a settlement up to 47 ms after its minute (controller._MAX_SETTLEMENT_DELAY).
_STAMP_DELAY_MS: Final = 100


def missing_funding(
    funding: pl.DataFrame, symbols: Sequence[str], start_ms: int, end_ms: int
) -> dict[str, list[tuple[int, int]]]:
    """Per symbol, the ``(from_ms, to_ms)`` stretches of the window that lack a settlement.

    An empty result means the feed is complete. ``funding`` holds ``ts`` and ``symbol`` rows
    that already passed ``evaluation.simulator.validate_funding``; a rate of zero is a
    settlement like any other, and a stamp up to 100 ms after its minute counts as that minute.
    Neighbouring settlements, and the window start and the first one, may be at most 8 hours
    apart. Where the feed has a ``funding_interval_hours`` column, the longer interval of the
    two neighbours applies instead; a value that is not in ``(0, 8]`` counts as 8.

    Both window ends are inclusive. If the feed stops inside the window, the settlement after
    its last one is missing when it is due at or before ``end_ms``. It is due after the longer
    interval of the last two rows or, without the column, after the last gap if the gap before
    it was the same, else after 8 hours.

    For a window checked in pieces, ``funding`` must also hold the settlements around each
    piece (the whole feed will do): a gap is measured from the last one at or before the start
    to the first one at or after the end, so the pieces together report the gaps of the whole.

    A symbol that moves to a longer interval right after its last row is reported although
    nothing is lost; a feed that reaches past ``end_ms`` settles it. What this cannot notice: without the interval column, up to 7 lost settlements in a row of
    an hourly symbol, or one of a 4-hourly symbol; with it, a loss that fits in the longer
    interval where a symbol changes its interval; and a wrong rate or a wrong interval.
    """
    ts = epoch_ms(funding["ts"], "funding")
    delay = ts % _MINUTE_MS
    ts = np.where(delay <= _STAMP_DELAY_MS, ts - delay, ts)
    names = funding["symbol"].to_numpy()
    hours = np.full(ts.size, MAX_INTERVAL_HOURS)
    if INTERVAL_COLUMN in funding.columns:
        stated = funding[INTERVAL_COLUMN].cast(pl.Float64, strict=False).to_numpy()
        hours = np.where((stated > 0.0) & (stated <= MAX_INTERVAL_HOURS), stated, hours)
    missing: dict[str, list[tuple[int, int]]] = {}
    for symbol in symbols:
        own = np.flatnonzero(names == symbol)
        own = own[np.argsort(ts[own], kind="stable")]
        at, limit = ts[own], hours[own]
        first = max(int(np.searchsorted(at, start_ms, side="right")) - 1, 0)
        last = int(np.searchsorted(at, end_ms, side="left")) + 1
        due = _next_due(at[:last], limit[:last], stated=INTERVAL_COLUMN in funding.columns)
        at, limit = at[first:last], limit[first:last]
        # A window end without a settlement beyond it is an edge; it has no interval of its own.
        if not at.size or at[0] > start_ms:
            at, limit = np.insert(at, 0, start_ms), np.insert(limit, 0, 0.0)
        stops = bool(at[-1] < end_ms)
        if stops:
            at, limit = np.append(at, end_ms), np.append(limit, 0.0)
        lost = np.diff(at) > np.maximum(limit[:-1], limit[1:]) * _HOUR_MS
        if stops:
            lost[-1] = due <= end_ms
        gaps = np.flatnonzero(lost)
        if gaps.size:
            missing[symbol] = [(int(at[i]), int(at[i + 1])) for i in gaps]
    return missing


def _next_due(at: NDArray[np.int64], hours: NDArray[np.float64], *, stated: bool) -> float:
    """When the settlement after the last of ``at`` is due; at once if there is none at all."""
    if not at.size:
        return -math.inf
    wait = float(hours[-2:].max()) * _HOUR_MS
    steps = np.diff(at[-3:])
    if not stated and steps.size == 2 and steps[0] == steps[1]:
        wait = min(wait, float(steps[1]))
    return float(at[-1]) + wait
