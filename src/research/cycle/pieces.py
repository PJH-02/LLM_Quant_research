"""Run a strategy over a window in time pieces, and check that the pieces change nothing.

Each run gets one piece, all symbols together, preceded by the strategy's declared look-back
and an overlap. The rows of the overlap are computed twice: at the end of the run before the
boundary, whose history is about one piece longer, and at the start of the run after it. They
must agree within the leakage tolerance. The rows that are used have more history than the
rows compared. A whole window is the same procedure with one piece and no boundary.

What the comparison cannot see: state older than the look-back that changes no position within
any overlap (a rare event remembered for months, a running extreme that is only consulted
later). A run whose overlaps held no position at all, although the strategy trades, therefore
counts as unverified. The first rows of the window have no history in either mode.
"""

from __future__ import annotations

import ast
import itertools
import math
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import numpy as np
import numpy.typing as npt
import polars as pl

from evaluation.sandbox.leakage_checks import (
    LEAKAGE_ATOL,
    LeakageAuditResult,
    _compare_frames,
    _default_cuts,
    _ts_ms_expr,
    audit_strategy_leakage,
)

__all__ = ["LOOKBACK_NAME", "day_pieces", "declared_lookback", "epoch_grid", "run_pieces"]

LOOKBACK_NAME = "LOOKBACK_BARS"
_DAY_MS = 86_400_000
_WINDOW_CUTS = 3  # leakage cuts spread over the whole window
# Bars left after the extra cut near the end of every piece: not a round number of hours, so a
# resampled bar is open at the cut.
_END_CUT_BARS = 97


def day_pieces(start_ms: int, end_ms: int, longest_days: int) -> list[tuple[int, int]]:
    """Equal runs of whole days covering ``start_ms..end_ms`` (inclusive millisecond bounds)."""
    days = math.ceil((end_ms - start_ms + 1) / _DAY_MS)
    count = math.ceil(days / longest_days)
    edges = [start_ms + round(k * days / count) * _DAY_MS for k in range(count)]
    return [(first, after - 1) for first, after in itertools.pairwise([*edges, end_ms + 1])]


def declared_lookback(code: str) -> int:
    """The integer literal assigned once to ``LOOKBACK_BARS`` (read, never executed)."""
    values = [
        node.value
        for node in ast.parse(code).body
        if isinstance(node, ast.Assign | ast.AnnAssign)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name) and target.id == LOOKBACK_NAME
    ]
    value = values[0].value if len(values) == 1 and isinstance(values[0], ast.Constant) else None
    if type(value) is not int or value < 0:
        raise ValueError(f"The strategy must assign {LOOKBACK_NAME} once, a non-negative integer")
    return value


def epoch_grid(piece: pl.LazyFrame) -> npt.NDArray[np.int64]:
    """The distinct bar timestamps of a piece in epoch milliseconds, ascending."""
    stamps = piece.select(pl.col("ts").dt.epoch("ms").unique().sort()).collect()
    return stamps["ts"].to_numpy().astype(np.int64)


def run_pieces(
    invoke: Callable[[pl.DataFrame], pl.DataFrame],
    pieces: Sequence[pl.LazyFrame],
    *,
    signal: str,
    lookback_bars: int,
    overlap_ms: int,
    seed: int,
    keep: Callable[[int, pl.DataFrame], pl.LazyFrame],
) -> tuple[list[pl.LazyFrame], LeakageAuditResult]:
    """The signals of every piece and the leakage audit over all of them.

    ``pieces`` are the bars in time order, each sorted by symbol and time. ``keep`` stores the
    signals of one piece. The audit stops at the first piece that fails it. A look-back that
    does not hold raises ``ValueError``.
    """
    grids = [epoch_grid(piece) for piece in pieces]
    grid = np.concatenate(grids)
    begins = np.cumsum([0, *(own.size for own in grids)])
    window_cuts = _default_cuts(grid, _WINDOW_CUTS)
    split = len(pieces) > 1

    def overlap_start(begin: int) -> int:
        return int(np.searchsorted(grid, grid[begin] - overlap_ms)) if begin else 0

    kept: list[pl.LazyFrame] = []
    audits: list[LeakageAuditResult] = []
    before = pl.DataFrame()  # the overlap with the next piece, as the previous run computed it
    traded = compared = False
    for k, (begin, end) in enumerate(itertools.pairwise(int(b) for b in begins)):
        seam = overlap_start(begin)
        warm = max(0, seam - lookback_bars)
        if warm == begin:
            frame = pieces[k].collect()
        else:
            since = datetime.fromtimestamp(int(grid[warm]) / 1000, UTC)
            oldest = int(np.searchsorted(begins, warm, side="right")) - 1
            frame = (
                pl.concat(pieces[oldest : k + 1])
                .filter(pl.col("ts") >= since)
                .collect()
                .sort("symbol", "ts")
            )
        output = invoke(frame)
        # A cut needs a later bar in the same run.
        cuts = {
            min(cut, int(grid[end - 2]))
            for cut in window_cuts
            if grid[begin] <= cut <= grid[end - 1]
        }
        if split:
            if signal not in output.columns or output.height != frame.height:
                raise ValueError(f"The strategy must return one {signal} for every bar it gets")
            cuts.add(int(grid[end - 1 - min(_END_CUT_BARS, (end - begin) // 2)]))
        audits.append(
            audit_strategy_leakage(invoke, frame, seed=seed, cuts_ms=sorted(cuts), signals=output)
        )
        if not audits[-1].passed:
            break
        ts = _ts_ms_expr(output, "signals")
        if k:
            after = output.filter(ts >= int(grid[seam]), ts < int(grid[begin]))
            if differences := _compare_frames(before, after, LEAKAGE_ATOL):
                raise ValueError(
                    f"{LOOKBACK_NAME} = {lookback_bars} does not hold: before {_iso(grid[begin])} "
                    f"a longer history changes the signals ({'; '.join(differences)})"
                )
            compared |= bool((after[signal] != 0).any())
        if end < grid.size:
            before = output.filter(ts >= int(grid[overlap_start(end)]))
        own = output.filter(ts >= int(grid[begin])) if warm < begin else output
        traded = traded or (split and bool((own[signal] != 0).any()))
        kept.append(keep(k, own))
    if traded and not compared and len(kept) == len(pieces):
        raise ValueError(
            f"{LOOKBACK_NAME} = {lookback_bars} could not be verified: the strategy holds no "
            "position in any of the periods compared"
        )
    return kept, _merged(audits)


def _iso(stamp_ms: int) -> str:
    return datetime.fromtimestamp(int(stamp_ms) / 1000, UTC).isoformat()


def _merged(audits: list[LeakageAuditResult]) -> LeakageAuditResult:
    if len(audits) == 1:
        return audits[0]
    return LeakageAuditResult(
        passed=all(audit.passed for audit in audits),
        prefix_truncation_passed=all(audit.prefix_truncation_passed for audit in audits),
        future_perturbation_passed=all(audit.future_perturbation_passed for audit in audits),
        entry_exit_clock_passed=all(audit.entry_exit_clock_passed for audit in audits),
        details=[
            f"piece {number}: {detail}"
            for number, audit in enumerate(audits, start=1)
            for detail in audit.details
        ],
    )
