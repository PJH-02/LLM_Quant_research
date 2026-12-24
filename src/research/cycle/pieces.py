"""Run a strategy over a window in time pieces, and check that the pieces change nothing.

Each run gets one piece, all symbols together, preceded by the strategy's declared look-back
and an overlap. Two checks test the declaration:

* ``check_group``: a few symbols at a time, until every symbol of the Card was covered. Each
  group runs over the whole undivided window, with the leakage audit of a whole-window run, and
  in pieces; every bar must agree. This is the independent evidence: one side has the full
  history.
* ``run_pieces``: with all symbols, both runs around a boundary compute the overlap and must
  agree there. Both histories are finite, so they can agree although the positions with the
  full history are different ones: this alone cannot show an older dependency.

What stays undetectable is a dependency older than the look-back, or a leak reaching further
ahead than a piece, that needs symbols which are never together in one group: more symbols at
once than a group has, or for example the first and the last symbol of a Card with several
groups. A whole window is the same procedure with one piece and no boundary.
``SplitModeError`` marks what only split mode refuses: it says nothing about the strategy in a
whole-window run, nor about the hypothesis.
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

__all__ = [
    "LOOKBACK_NAME",
    "SplitModeError",
    "check_group",
    "day_pieces",
    "declared_lookback",
    "epoch_grid",
    "run_pieces",
    "symbol_groups",
]

SignalFn = Callable[[pl.DataFrame], pl.DataFrame]

LOOKBACK_NAME = "LOOKBACK_BARS"
_DAY_MS = 86_400_000
_WINDOW_CUTS = 3  # leakage cuts spread over the whole window
# Bars left after the extra cut near the end of every piece: not a round number of hours, so a
# resampled bar is open at the cut.
_END_CUT_BARS = 97
# What a strategy run can raise: the host refusing its output, or its sandbox or data failing.
_RUN_ERRORS = (ValueError, pl.exceptions.PolarsError)


class SplitModeError(ValueError):
    """Split mode cannot run this strategy, or cannot prove that splitting changes nothing."""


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
        raise SplitModeError(
            f"The strategy must assign {LOOKBACK_NAME} once, a non-negative integer"
        )
    return value


def epoch_grid(piece: pl.LazyFrame) -> npt.NDArray[np.int64]:
    """The distinct bar timestamps of a piece in epoch milliseconds, ascending."""
    stamps = piece.select(pl.col("ts").dt.epoch("ms").unique().sort()).collect()
    return stamps["ts"].to_numpy().astype(np.int64)


class _Timeline:
    """The bars of a window in pieces, with the history each run gets."""

    def __init__(
        self, pieces: Sequence[pl.LazyFrame], *, lookback_bars: int, overlap_ms: int
    ) -> None:
        self.pieces = pieces
        self.lookback, self._overlap_ms = lookback_bars, overlap_ms
        grids = [epoch_grid(piece) for piece in pieces]
        self.grid = np.concatenate(grids)
        self._begins = np.cumsum([0, *(own.size for own in grids)])
        self.bounds = list(itertools.pairwise(int(begin) for begin in self._begins))

    def seam(self, begin: int) -> int:
        """The first bar that the run before ``begin`` and the run after it both compute."""
        if not begin:
            return 0
        return int(np.searchsorted(self.grid, self.grid[begin] - self._overlap_ms))

    def warm(self, begin: int) -> int:
        return max(0, self.seam(begin) - self.lookback)

    def frame(self, k: int) -> pl.DataFrame:
        """Piece ``k`` preceded by the overlap and the look-back, sorted by symbol and time."""
        begin, _ = self.bounds[k]
        warm = self.warm(begin)
        if warm == begin:
            return self.pieces[k].collect()
        since = datetime.fromtimestamp(int(self.grid[warm]) / 1000, UTC)
        oldest = int(np.searchsorted(self._begins, warm, side="right")) - 1
        joined = pl.concat(self.pieces[oldest : k + 1]).filter(pl.col("ts") >= since)
        return joined.collect().sort("symbol", "ts")

    def own(self, k: int, output: pl.DataFrame) -> pl.DataFrame:
        """The rows of a run that belong to piece ``k`` itself."""
        begin, _ = self.bounds[k]
        if self.warm(begin) == begin:
            return output
        return output.filter(_ts_ms_expr(output, "signals") >= int(self.grid[begin]))


def _signals(invoke: SignalFn, frame: pl.DataFrame, signal: str) -> pl.DataFrame:
    output = invoke(frame)
    if signal not in output.columns or output.height != frame.height:
        raise ValueError(f"The strategy must return one {signal} for every bar it gets")
    return output


def symbol_groups(symbols: Sequence[str], size: int) -> list[list[str]]:
    """Consecutive groups of ``size`` that cover ``symbols``; earlier ones fill up the last."""
    starts = range(0, max(1, len(symbols) - size + 1), size)
    groups = [list(symbols[start : start + size]) for start in starts]
    if groups[-1][-1] != symbols[-1]:
        groups.append(list(symbols[-size:]))
    return groups


def check_group(
    invoke: SignalFn,
    pieces: Sequence[pl.LazyFrame],
    group: Sequence[str],
    *,
    whole_card: bool,
    signal: str,
    lookback_bars: int,
    overlap_ms: int,
    seed: int,
) -> LeakageAuditResult | None:
    """Whether the strategy, with the symbols of ``group`` (sorted), is the same in pieces.

    ``None`` means that the group passed the leakage audit over its whole window, holds a
    position and gives the same signals in pieces, on every bar. A failed audit is returned: a
    leak is a defect in either mode. An exception says something about the Card only when the
    group is the ``whole_card``, as in a parallel run; it is then raised as it is. Everything
    else raises ``SplitModeError``.
    """
    small = [piece.filter(pl.col("symbol").is_in(list(group))) for piece in pieces]
    alone = f"The strategy does not run on {', '.join(group)} alone"
    try:
        whole, audit = _audited_whole(invoke, small, group, signal=signal, seed=seed)
    except _RUN_ERRORS as exc:
        if whole_card:
            raise
        raise SplitModeError(f"{alone}: {exc}") from exc
    if not audit.passed:
        if not whole_card and (crash := _only_crashed(audit)):
            raise SplitModeError(f"{alone}: {crash}")
        return audit
    timeline = _Timeline(small, lookback_bars=lookback_bars, overlap_ms=overlap_ms)
    _compare_with_whole(invoke, timeline, whole, group, signal)
    return None


def _only_crashed(audit: LeakageAuditResult) -> str | None:
    """The exception of the perturbed run, when no check found an actual leak."""
    if not (audit.prefix_truncation_passed and audit.entry_exit_clock_passed):
        return None
    if "determinism: OK" not in audit.details:
        return None
    crashes = (d for d in audit.details if d.startswith("future_perturbation: INCOMPLETE"))
    return next(crashes, None)


def _audited_whole(
    invoke: SignalFn, small: Sequence[pl.LazyFrame], group: Sequence[str], *, signal: str, seed: int
) -> tuple[pl.DataFrame, LeakageAuditResult]:
    """The signals of ``group`` over the undivided window, and their leakage audit."""
    # Symbol by symbol, so that the pieces join in order: sorting would hold them twice.
    ordered = (piece.filter(pl.col("symbol") == name) for name in group for piece in small)
    bars = pl.concat(ordered).collect()
    whole = _signals(invoke, bars, signal)
    return whole, audit_strategy_leakage(
        invoke, bars, n_cuts=_WINDOW_CUTS, seed=seed, signals=whole
    )


def _compare_with_whole(
    invoke: SignalFn, timeline: _Timeline, whole: pl.DataFrame, group: Sequence[str], signal: str
) -> None:
    names = ", ".join(group)
    if not (whole[signal] != 0).any():
        raise SplitModeError(
            f"{LOOKBACK_NAME} = {timeline.lookback} could not be verified: the strategy holds no position with {names} "
            "alone"
        )
    try:
        parts = [
            timeline.own(k, _signals(invoke, timeline.frame(k), signal))
            for k in range(len(timeline.pieces))
        ]
    except _RUN_ERRORS as exc:
        raise SplitModeError(f"The strategy runs on the whole window only: {exc}") from exc
    if differences := _compare_frames(whole, pl.concat(parts), LEAKAGE_ATOL):
        raise SplitModeError(
            f"{LOOKBACK_NAME} = {timeline.lookback} does not hold: with {names} the pieces differ from the whole window "
            f"({'; '.join(differences)})"
        )


def run_pieces(
    invoke: SignalFn,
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
    does not hold, or cannot be compared at every boundary, raises ``SplitModeError``.
    """
    timeline = _Timeline(pieces, lookback_bars=lookback_bars, overlap_ms=overlap_ms)
    grid = timeline.grid
    window_cuts = _default_cuts(grid, _WINDOW_CUTS)
    split = len(pieces) > 1
    if split and timeline.bounds[0][1] < 2:
        raise SplitModeError("The first piece has a single bar: no cut can test it for leakage")

    kept: list[pl.LazyFrame] = []
    audits: list[LeakageAuditResult] = []
    before = pl.DataFrame()  # the overlap with the next piece, as the previous run computed it
    traded = compared = False
    for k, (begin, end) in enumerate(timeline.bounds):
        seam = timeline.seam(begin)
        if k and seam == begin:
            raise SplitModeError(
                f"{LOOKBACK_NAME} = {lookback_bars} could not be verified: there is no bar to "
                f"compare before {_iso(grid[begin])}"
            )
        frame = timeline.frame(k)
        output = _signals(invoke, frame, signal) if split else invoke(frame)
        # A cut needs a later bar in the same run: one on the last bar of a piece is checked in
        # the next run, whose overlap holds it.
        first_cut = int(grid[begin - 1] if k else grid[0])
        cuts = {cut for cut in window_cuts if first_cut <= cut < grid[end - 1]}
        if split:
            # At least one bar back: for a piece of a single bar that is one of the overlap.
            cuts.add(int(grid[end - 1 - min(_END_CUT_BARS, max(1, (end - begin) // 2))]))
        audits.append(
            audit_strategy_leakage(invoke, frame, seed=seed, cuts_ms=sorted(cuts), signals=output)
        )
        if not audits[-1].passed:
            break
        ts = _ts_ms_expr(output, "signals")
        if k:
            after = output.filter(ts >= int(grid[seam]), ts < int(grid[begin]))
            if differences := _compare_frames(before, after, LEAKAGE_ATOL):
                raise SplitModeError(
                    f"{LOOKBACK_NAME} = {lookback_bars} does not hold: before {_iso(grid[begin])} "
                    f"a longer history changes the signals ({'; '.join(differences)})"
                )
            compared |= bool((after[signal] != 0).any())
        if end < grid.size:
            before = output.filter(ts >= int(grid[timeline.seam(end)]))
        own = timeline.own(k, output)
        traded = traded or (split and bool((own[signal] != 0).any()))
        kept.append(keep(k, own))
    if traded and not compared and len(kept) == len(pieces):
        raise SplitModeError(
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
