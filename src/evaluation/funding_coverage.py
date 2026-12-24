"""Which funding settlements a feed lacks, judged from the feed alone (both zones use this)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import numpy as np
import polars as pl

from evaluation.simulator import epoch_ms

__all__ = ["INTERVAL_COLUMN", "missing_funding"]

INTERVAL_COLUMN: Final = "funding_interval_hours"
MAX_INTERVAL_HOURS: Final = 8.0
_HOUR_MS: Final = 3_600_000
# The archive stamps a settlement up to 47 ms after its minute (controller._MAX_SETTLEMENT_DELAY).
_STAMP_DELAY_MS: Final = 100


def missing_funding(
    funding: pl.DataFrame, symbols: Sequence[str], start_ms: int, end_ms: int
) -> dict[str, list[tuple[int, int]]]:
    """Per symbol, the ``(from_ms, to_ms)`` stretches of the window that lack a settlement.

    An empty result means the feed is complete. ``funding`` holds ``ts`` and ``symbol`` rows
    that already passed ``evaluation.simulator.validate_funding``; a rate of zero is a
    settlement like any other. Neighbouring settlements, and the window's ends, may be at most
    8 hours apart. Where the feed has a ``funding_interval_hours`` column, the longer interval
    of the two neighbours applies instead; a value that is not in ``(0, 8]`` counts as 8.

    For a window checked in pieces, ``funding`` must also hold the settlements around each
    piece (the whole feed will do): a gap is measured from the last one at or before the start
    to the first one at or after the end, so the pieces together report the gaps of the whole.

    What this cannot notice: without the interval column, up to 7 lost settlements in a row of
    an hourly symbol, or one of a 4-hourly symbol; with it, a loss that fits in the longer
    interval where a symbol changes its interval; and a wrong rate or a wrong interval.
    """
    ts = epoch_ms(funding["ts"], "funding")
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
        at, limit = at[first:last], limit[first:last]
        # A window end without a settlement beyond it is an edge; it has no interval of its own.
        if not at.size or at[0] > start_ms:
            at, limit = np.insert(at, 0, start_ms), np.insert(limit, 0, 0.0)
        if at.size == 1 or at[-1] < end_ms:
            at, limit = np.append(at, end_ms), np.append(limit, 0.0)
        allowed = np.maximum(limit[:-1], limit[1:]) * _HOUR_MS + _STAMP_DELAY_MS
        gaps = np.flatnonzero((np.diff(at) > allowed) | (allowed <= _STAMP_DELAY_MS))
        if gaps.size:
            missing[symbol] = [(int(at[i]), int(at[i + 1])) for i in gaps]
    return missing
