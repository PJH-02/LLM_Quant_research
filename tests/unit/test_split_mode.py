"""Split mode: the window in time pieces must give what the whole window gives.

Covers the simulator over chunks, the piecewise strategy runs with their look-back check and
leakage audit, the controller end to end, the RAM table and the choice on the command line.
"""

from __future__ import annotations

import io
import itertools
import json
import runpy
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest
import yaml

from adapters.crypto_legacy.data_bridge import MissingPartitionError
from core.cli_adapters import CliInvocationResult, sha256_hex
from core.contracts import CliProvider
from core.exceptions import PolicyViolationError
from core.host_memory import MemoryPlan, detect_memory_gb, plan_memory
from core.paths import REPO_ROOT as ROOT
from core.schemas import HypothesisCard
from evaluation.simulator import SimulationResult, simulate_chunks, simulate_target_positions
from research.cycle import cli
from research.cycle.autopsy import ArtifactRejectedError, SkillRunner
from research.cycle.controller import CycleController, _Implementation, _Measured
from research.cycle.pieces import (
    SplitModeError,
    check_group,
    day_pieces,
    declared_lookback,
    run_pieces,
    symbol_groups,
)

MANDATE = ROOT / "policies/mandates/crypto_evrl_lite_c1.yaml"
FACTSHEET = yaml.safe_load((ROOT / "src/silos/crypto/factsheet.yaml").read_text(encoding="utf-8"))
START = datetime(2022, 1, 1, tzinfo=UTC)
HOUR = 3_600_000
TOLERANCE = 1e-12


def _bars(symbols: list[str], hours: list[int], *, seed: int = 5) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    frames = []
    for index, symbol in enumerate(symbols):
        close = 100.0 * (1 + index) * np.exp(np.cumsum(rng.normal(0, 0.004, len(hours))))
        stamps = [START + timedelta(hours=h) for h in hours]
        frames.append(
            pl.DataFrame(
                {
                    "ts": pl.Series(stamps, dtype=pl.Datetime("ms", "UTC")),
                    "symbol": [symbol] * len(hours),
                    "open": close,
                    "high": close * 1.001,
                    "low": close * 0.999,
                    "close": close,
                    "volume": rng.uniform(1, 9, len(hours)),
                }
            )
        )
    return pl.concat(frames)


def _between(frame: pl.DataFrame, first: int, after: int) -> pl.DataFrame:
    hour = (pl.col("ts").dt.epoch("ms") - int(START.timestamp() * 1000)) // HOUR
    return frame.filter(hour >= first, hour < after)


# --------------------------------------------------------------------------------------
# simulator
# --------------------------------------------------------------------------------------

# 400 hours with two shared gaps; one of them (hours 190-209) hides a chunk edge.
HOURS = [h for h in range(400) if not (50 <= h < 57 or 190 <= h < 210)]
SYMBOLS = ["A", "B", "C"]


def _targets(bars: pl.DataFrame, *, hold: int = 9) -> pl.DataFrame:
    """Random positions held for ``hold`` hours, so most chunk edges cut a holding period."""
    rng = np.random.default_rng(8)
    blocks = pl.DataFrame(
        [
            {"block": block, "symbol": symbol, "target_position": float(weight)}
            for block in range(400 // hold + 1)
            for symbol, weight in zip(SYMBOLS, rng.uniform(-0.33, 0.33, 3), strict=True)
        ]
    )
    hour = (pl.col("ts").dt.epoch("ms") - int(START.timestamp() * 1000)) // HOUR
    return (
        bars.select("ts", "symbol", (hour // hold).alias("block"))
        .join(blocks, on=["block", "symbol"], how="left", maintain_order="left")
        .select("ts", "symbol", "target_position")
    )


def _funding(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.filter(pl.col("ts").dt.hour() % 8 == 0).select(
        "ts", "symbol", (pl.col("volume") * 1e-4 - 3e-4).alias("funding_rate")
    )


def _assert_same_metrics(
    split: dict[str, float | None] | None, whole: dict[str, float | None] | None
) -> None:
    assert split is not None and whole is not None and split.keys() == whole.keys()
    for name, value in whole.items():
        expected = None if value is None else pytest.approx(value, rel=1e-9, abs=TOLERANCE)
        assert split[name] == expected, name


def _assert_same(split: SimulationResult, whole: SimulationResult) -> None:
    for name in ("nav", "gross_returns", "funding_returns", "cost_returns", "net_returns"):
        np.testing.assert_allclose(
            getattr(split, name), getattr(whole, name), rtol=0, atol=TOLERANCE, err_msg=name
        )
    np.testing.assert_array_equal(split.bar_timestamps_ms, whole.bar_timestamps_ms)
    np.testing.assert_allclose(split.turnover_one_way, whole.turnover_one_way, atol=TOLERANCE)
    for symbol, position in whole.positions_by_symbol.items():
        np.testing.assert_array_equal(split.positions_by_symbol[symbol], position)
    keys = ["ts_ms", "symbol"]
    assert split.fills.select(keys).equals(whole.fills.select(keys))
    for name in ("delta_position", "cost_ratio"):
        np.testing.assert_allclose(split.fills[name], whole.fills[name], atol=TOLERANCE)
    assert [b.date_utc for b in split.daily_bars] == [b.date_utc for b in whole.daily_bars]
    assert [b.trade_count for b in split.daily_bars] == [b.trade_count for b in whole.daily_bars]
    for left, right in zip(split.daily_bars, whole.daily_bars, strict=True):
        assert left.pnl_ratio == pytest.approx(right.pnl_ratio, abs=TOLERANCE)
        assert left.turnover_one_way == pytest.approx(right.turnover_one_way, abs=TOLERANCE)
    _assert_same_metrics(split.metrics, whole.metrics)
    assert (split.trade_count, split.account_ruined, split.period_start, split.period_end) == (
        whole.trade_count,
        whole.account_ruined,
        whole.period_start,
        whole.period_end,
    )


def _simulate(
    bars: pl.DataFrame, signals: pl.DataFrame, edges: list[int], **kwargs: Any
) -> SimulationResult:
    bounds = list(zip([0, *edges], [*edges, 10_000], strict=True))
    return simulate_chunks(
        [(_between(bars, *bound), _between(signals, *bound)) for bound in bounds],
        factsheet=FACTSHEET,
        tick_bp_by_symbol={"A": 1.0, "B": 2.5, "C": 0.3},
        **kwargs,
    )


@pytest.mark.parametrize(
    "edges",
    [
        [100],  # inside a holding period and inside a day
        [96, 192, 288],  # a settlement on the first bar of each chunk
        [97, 193, 289],  # a settlement on the last bar of each chunk
        [57, 200],  # after a gap and inside one
        [1, 2, 3, 399],  # chunks of a single bar
    ],
)
def test_chunks_account_for_exactly_what_the_whole_window_does(edges: list[int]) -> None:
    bars = _bars(SYMBOLS, HOURS)
    signals, funding = _targets(bars), _funding(bars)
    whole = _simulate(bars, signals, [], funding=funding)
    assert whole.trade_count > 100 and np.count_nonzero(whole.funding_returns) > 30
    _assert_same(_simulate(bars, signals, edges, funding=funding), whole)


def test_a_position_held_over_a_boundary_earns_the_interval_between_chunks() -> None:
    bars = _bars(["A"], [0, 1, 2, 3]).with_columns(close=pl.Series([100.0, 100.0, 110.0, 110.0]))
    signals = bars.select("ts", "symbol", pl.lit(1.0).alias("target_position"))
    funding = bars.select("ts", "symbol", pl.Series("funding_rate", [0.0, 0.0, 0.01, 0.0]))
    kwargs: dict[str, Any] = {"factsheet": FACTSHEET, "tick_bp_by_symbol": 0.0, "funding": funding}
    split = simulate_chunks(
        [(_between(bars, a, b), _between(signals, a, b)) for a, b in ((0, 2), (2, 4))], **kwargs
    )
    # Executed at bar 1, held over the boundary into bar 2: +10 % price, -1 % funding.
    np.testing.assert_allclose(split.gross_returns, [0.0, 0.09, 0.0], atol=TOLERANCE)
    assert split.trade_count == 1
    _assert_same(split, simulate_target_positions(bars, signals, **kwargs))


def test_ruin_in_a_later_chunk_stops_both_accounts_alike_and_still_validates_the_rest() -> None:
    hours = list(range(12))
    bars = _bars(["A", "B", "C"], hours)
    rising = np.where(np.arange(36) % 12 >= 7, 300.0, 100.0)
    bars = bars.with_columns(close=pl.Series(rising))
    signals = bars.select(
        "ts",
        "symbol",
        pl.when(pl.col("symbol") == "A").then(-1.0).otherwise(0.0).alias("target_position"),
    )
    whole = _simulate(bars, signals, [])
    assert whole.account_ruined and whole.nav.size == 8
    _assert_same(_simulate(bars, signals, [4, 6, 10]), whole)
    _assert_same(_simulate(bars, signals, [7]), whole)  # the first interval of a chunk
    beyond = signals.with_columns(
        pl.when(pl.col("ts") == pl.col("ts").max())
        .then(0.9)
        .otherwise("target_position")
        .alias("target_position")
    )
    for edges in ([], [4, 10]):
        with pytest.raises(ValueError, match="gross leverage"):
            _simulate(bars, beyond, edges)


def test_what_the_whole_window_refuses_the_chunks_refuse_too() -> None:
    bars = _bars(SYMBOLS, HOURS)
    signals = _targets(bars)
    late = (pl.col("symbol") != "C") | (pl.col("ts") >= START + timedelta(hours=100))
    off_grid = _funding(bars).with_columns(pl.col("ts") + pl.duration(minutes=1))
    for edges in ([], [100], [60, 300]):
        # C is listed after the window began.
        with pytest.raises(
            ValueError, match="share one timestamp grid|exactly the simulated symbols"
        ):
            _simulate(bars.filter(late), signals.filter(late), edges)
        with pytest.raises(ValueError, match="not on the bar grid"):
            _simulate(bars, signals, edges, funding=off_grid)
    pieces = [(_between(bars, a, b), _between(signals, a, b)) for a, b in ((200, 400), (0, 200))]
    with pytest.raises(ValueError, match="follow each other"):
        simulate_chunks(pieces, factsheet=FACTSHEET, tick_bp_by_symbol=1.0)


# --------------------------------------------------------------------------------------
# strategies in pieces
# --------------------------------------------------------------------------------------


def _with_target(frame: pl.DataFrame, target: pl.Expr) -> pl.DataFrame:
    return frame.sort("symbol", "ts").select("ts", "symbol", target.alias("target_position"))


def _momentum(frame: pl.DataFrame) -> pl.DataFrame:
    change = (pl.col("close") / pl.col("close").shift(12) - 1.0).over("symbol")
    return _with_target(frame, change.sign().fill_null(0.0) / 3)


def _ranking(frame: pl.DataFrame) -> pl.DataFrame:
    mean = pl.col("close").rolling_mean(24).over("symbol")
    scored = frame.sort("symbol", "ts").with_columns((pl.col("close") / mean - 1).alias("score"))
    rank = pl.col("score").rank("ordinal").over("ts")
    target = pl.when(rank == 3).then(0.5).when(rank == 1).then(-0.5).otherwise(0.0)
    return _with_target(scored, target)


def _since_start(frame: pl.DataFrame) -> pl.DataFrame:
    seen = pl.int_range(1, pl.len() + 1).over("symbol")
    mean = pl.col("close").cum_sum().over("symbol") / seen
    return _with_target(frame, (pl.col("close") > mean).cast(pl.Float64) / 3)


def _latched(frame: pl.DataFrame) -> pl.DataFrame:
    """Long from a +1.2 % hour until a -1.2 % hour: the entry can be arbitrarily old."""
    move = pl.col("close") / pl.col("close").shift(1).over("symbol") - 1
    state = pl.when(move > 0.012).then(1.0).when(move < -0.012).then(0.0).otherwise(None)
    return _with_target(frame, state.forward_fill().over("symbol").fill_null(0.0) / 3)


def _peeking(frame: pl.DataFrame) -> pl.DataFrame:
    change = (pl.col("close").shift(-1) / pl.col("close") - 1.0).over("symbol")
    return _with_target(frame, change.sign().fill_null(0.0) / 3)


def _in_pieces(
    strategy: Callable[[pl.DataFrame], pl.DataFrame],
    lookback: int,
    *,
    bars: pl.DataFrame,
    edges: list[int],
    overlap_hours: int = 48,
) -> tuple[pl.DataFrame, Any, list[pl.DataFrame]]:
    calls: list[pl.DataFrame] = []

    def invoke(frame: pl.DataFrame) -> pl.DataFrame:
        calls.append(frame)
        return strategy(frame)

    bounds = zip([0, *edges], [*edges, 100_000], strict=True)
    kept, audit = run_pieces(
        invoke,
        [_between(bars, *bound).lazy() for bound in bounds],
        signal="target_position",
        lookback_bars=lookback,
        overlap_ms=overlap_hours * HOUR,
        seed=3,
        keep=lambda _, frame: frame.lazy(),
    )
    signals = pl.concat([part.collect() for part in kept]) if kept else pl.DataFrame()
    return signals, audit, calls


PAIRS = symbol_groups(SYMBOLS, 2)
LONG = _bars(SYMBOLS, [h for h in range(1200) if not 380 <= h < 410])


@pytest.mark.parametrize(("strategy", "lookback"), [(_momentum, 12), (_ranking, 23)])
@pytest.mark.parametrize("edges", [[600], [300, 600, 900], [395, 700]])
def test_signals_of_the_pieces_equal_those_of_the_whole_window(
    strategy: Callable[[pl.DataFrame], pl.DataFrame], lookback: int, edges: list[int]
) -> None:
    signals, audit, calls = _in_pieces(strategy, lookback, bars=LONG, edges=edges)
    assert audit.passed
    whole = strategy(LONG)
    joined = signals.sort("symbol", "ts")
    assert joined.select("ts", "symbol").equals(whole.select("ts", "symbol"))
    np.testing.assert_allclose(joined["target_position"], whole["target_position"], atol=TOLERANCE)
    assert max(frame.height for frame in calls) < LONG.height  # never the whole window
    for frame in calls:  # every run sees all symbols on one clock
        assert frame["symbol"].unique().sort().to_list() == SYMBOLS


@pytest.mark.parametrize(
    ("strategy", "lookback"),
    [(_ranking, 5), (_since_start, 24), (_latched, 24)],
    ids=["too short", "expanding", "held state"],
)
def test_a_lookback_that_does_not_hold_stops_the_run(
    strategy: Callable[[pl.DataFrame], pl.DataFrame], lookback: int
) -> None:
    # Without the overlap the rows compared have exactly the declared history.
    with pytest.raises(ValueError, match="LOOKBACK_BARS = .* does not hold"):
        _in_pieces(strategy, lookback, bars=LONG, edges=[300, 600, 900])


def test_a_strategy_idle_in_every_overlap_counts_as_unverified() -> None:
    def rare(frame: pl.DataFrame) -> pl.DataFrame:
        day = pl.col("ts").dt.date() == datetime(2022, 1, 5).date()
        return _with_target(frame, pl.when(day).then(0.3).otherwise(0.0))

    with pytest.raises(ValueError, match="could not be verified"):
        _in_pieces(rare, 0, bars=LONG, edges=[600])
    signals, audit, _ = _in_pieces(
        lambda f: _with_target(f, pl.lit(0.0)), 0, bars=LONG, edges=[600]
    )
    assert audit.passed and signals.height == LONG.height  # it never trades: nothing to verify


def test_a_window_cut_on_the_last_bar_of_a_piece_is_checked_where_bars_follow_it() -> None:
    """Review of 24886e9: such a cut was moved one bar back and the leak went unseen."""
    bars = _bars(["A"], list(range(4 * 84 * 24)))
    last_bar = START + timedelta(hours=6047)

    def leaking(frame: pl.DataFrame) -> pl.DataFrame:
        ahead = (pl.col("close").shift(-1) / pl.col("close") - 1).abs()
        spot = (pl.col("ts") == last_bar) & (ahead > 0.03)
        return _with_target(frame, pl.when(spot).then(0.25).otherwise(0.1))

    edges = [2016, 4032, 6048]
    for pieces in ([], edges):
        _, audit, _ = _in_pieces(leaking, 0, bars=bars, edges=pieces, overlap_hours=7 * 24)
        assert not audit.passed and not audit.future_perturbation_passed
        assert any("cut=1662764400000" in detail for detail in audit.details)
    _, audit, _ = _in_pieces(_momentum, 12, bars=bars, edges=edges, overlap_hours=7 * 24)
    assert audit.passed
    assert any("1662764400000" in d for d in audit.details if d.startswith("piece 4: cuts_ms"))


def test_a_boundary_without_a_bar_to_compare_is_unverified() -> None:
    # Eight days without data before hour 600; the other boundary compares normally.
    bars = _bars(SYMBOLS, [h for h in range(1200) if not 408 <= h < 600])
    with pytest.raises(SplitModeError, match="no bar to compare before 2022-01-26"):
        _in_pieces(_momentum, 12, bars=bars, edges=[300, 600], overlap_hours=7 * 24)


def _in_groups(
    strategy: Callable[[pl.DataFrame], pl.DataFrame],
    lookback: int,
    *,
    bars: pl.DataFrame,
    edges: list[int],
    groups: list[list[str]],
) -> Any:
    bounds = list(zip([0, *edges], [*edges, 100_000], strict=True))
    for group in groups:
        audit = check_group(
            strategy,
            [_between(bars, *bound).lazy() for bound in bounds],
            group,
            whole_card=len(groups) == 1,
            signal="target_position",
            lookback_bars=lookback,
            overlap_ms=48 * HOUR,
            seed=3,
        )
        if audit is not None:
            return audit
    return None


def test_the_group_check_compares_with_the_whole_history() -> None:
    edges = [300, 600, 900]

    def old_history(frame: pl.DataFrame) -> pl.DataFrame:
        """Depends on a bar older than any piece: both runs at a boundary lack it alike."""
        old = pl.col("close").shift(700).over("symbol").is_not_null()
        return _with_target(frame, pl.when(old).then(0.3).otherwise(0.1))

    _, audit, _ = _in_pieces(old_history, 0, bars=LONG, edges=edges)
    assert audit.passed  # the boundaries alone cannot show it
    with pytest.raises(SplitModeError, match="does not hold: with A, B the pieces differ"):
        _in_groups(old_history, 0, bars=LONG, edges=edges, groups=PAIRS)
    assert _in_groups(_momentum, 12, bars=LONG, edges=edges, groups=PAIRS) is None
    assert _in_groups(_ranking, 23, bars=LONG, edges=edges, groups=PAIRS) is None


@pytest.mark.parametrize(
    ("count", "size", "expected"),
    [
        (1, 4, ["A"]),
        (4, 4, ["ABCD"]),
        (5, 4, ["ABCD", "BCDE"]),
        (8, 4, ["ABCD", "EFGH"]),
        (10, 4, ["ABCD", "EFGH", "GHIJ"]),
    ],
)
def test_the_groups_cover_every_symbol_and_none_is_smaller(
    count: int, size: int, expected: list[str]
) -> None:
    assert ["".join(g) for g in symbol_groups("ABCDEFGHIJ"[:count], size)] == expected


def test_a_leak_further_ahead_than_any_piece_is_found_on_the_whole_window() -> None:
    """Review of d7d5df3: no piece reaches 2400 bars ahead, so whole and pieces agreed."""
    bars = _bars(["A"], list(range(24 * 1096))).with_columns(
        pl.lit(100.0).alias(name) for name in ("open", "high", "low", "close")
    )
    edges = [(24 * 1096 * k) // 13 for k in range(1, 13)]

    def far_ahead(frame: pl.DataFrame) -> pl.DataFrame:
        ahead = pl.col("close").shift(-2400).over("symbol")
        return _with_target(frame, pl.when(ahead > 110).then(0.25).otherwise(0.1))

    _, audit, _ = _in_pieces(far_ahead, 0, bars=bars, edges=edges, overlap_hours=7 * 24)
    assert audit.passed  # the pieces alone cannot show it
    audit = _in_groups(far_ahead, 0, bars=bars, edges=edges, groups=[["A"]])
    assert audit is not None and not audit.future_perturbation_passed


def test_a_dependency_of_the_last_symbol_alone_is_found() -> None:
    """Review of d7d5df3: only the first symbols were compared with the whole window."""
    names = list("ABCDE")
    bars = _bars(names, list(range(1200)))
    edges = [300, 600, 900]

    def only_e(frame: pl.DataFrame) -> pl.DataFrame:
        old = pl.col("close").shift(700).over("symbol").is_not_null() & (pl.col("symbol") == "E")
        return _with_target(frame, pl.when(old).then(0.2).otherwise(0.1))

    _, audit, _ = _in_pieces(only_e, 0, bars=bars, edges=edges)
    assert audit.passed
    assert _in_groups(only_e, 0, bars=bars, edges=edges, groups=[names[:4]]) is None
    with pytest.raises(SplitModeError, match="does not hold: with B, C, D, E the pieces differ"):
        _in_groups(only_e, 0, bars=bars, edges=edges, groups=symbol_groups(names, 4))


@pytest.mark.parametrize("edges", [[600, 1199], [600, 601], [598, 1198]])
def test_a_later_piece_of_a_single_bar_is_audited_in_its_overlap(edges: list[int]) -> None:
    bars = _bars(SYMBOLS, list(range(1200)))
    signals, audit, _ = _in_pieces(_momentum, 12, bars=bars, edges=edges)
    assert audit.passed and signals.height == bars.height


def test_a_first_piece_of_a_single_bar_is_a_split_stop() -> None:
    with pytest.raises(SplitModeError, match="first piece has a single bar"):
        _in_pieces(_momentum, 12, bars=LONG, edges=[1, 600])


def test_the_group_check_separates_split_stops_from_defects() -> None:
    edges = [600]
    kwargs: dict[str, Any] = {"bars": LONG, "edges": edges, "groups": PAIRS}

    def needs_c(frame: pl.DataFrame) -> pl.DataFrame:
        if "C" not in frame["symbol"].unique().to_list():
            raise ValueError("C is missing")
        return _momentum(frame)

    def needs_the_window(frame: pl.DataFrame) -> pl.DataFrame:
        if frame["ts"].n_unique() < 250:  # shorter than every prefix the audit cuts
            raise ValueError("too short")
        return _momentum(frame)

    def only_c(frame: pl.DataFrame) -> pl.DataFrame:
        return _with_target(frame, (pl.col("symbol") == "C").cast(pl.Float64))

    def not_c(frame: pl.DataFrame) -> pl.DataFrame:
        return _with_target(frame, (pl.col("symbol") == "A").cast(pl.Float64))

    for strategy, message in (
        (needs_c, "does not run on A, B alone: C is missing"),
        (only_c, "holds no position with A, B alone"),
        (not_c, "holds no position with B, C alone"),
    ):
        with pytest.raises(SplitModeError, match=message):
            _in_groups(strategy, 12, **kwargs)
    with pytest.raises(SplitModeError, match="runs on the whole window only: too short"):
        _in_groups(needs_the_window, 12, bars=LONG, edges=[1050], groups=PAIRS)

    def few_symbols(frame: pl.DataFrame) -> pl.DataFrame:
        """Runs on the first piece with three symbols, and never on the whole window."""
        if frame.height > 2000:
            raise ValueError("too large")
        return _momentum(frame)

    def fragile(frame: pl.DataFrame) -> pl.DataFrame:
        """Fails only on the prices that the audit makes up after a cut."""
        if not set(frame["close"]) <= set(LONG["close"]):
            raise ValueError("implausible price")
        return _momentum(frame)

    # Review of 8d78d9c: an exception of a group is about the Card only if it is the whole Card.
    for defect, message in (
        (few_symbols, "too large"),
        (fragile, "implausible price"),
        (lambda f: _momentum(f).head(5), "must return one"),
    ):
        with pytest.raises(SplitModeError, match=f"does not run on A, B alone: .*{message}"):
            _in_groups(defect, 12, **kwargs)
    for defect in (few_symbols, lambda f: _momentum(f).head(5)):
        with pytest.raises(ValueError) as raised:
            _in_groups(defect, 12, bars=LONG, edges=edges, groups=[SYMBOLS])
        assert not isinstance(raised.value, SplitModeError)
    audit = _in_groups(fragile, 12, bars=LONG, edges=edges, groups=[SYMBOLS])
    assert audit is not None and not audit.passed  # as in a parallel run

    # A leak differs at the end of a piece too, but it is a leak in either mode.
    audit = _in_groups(_peeking, 12, **kwargs)
    assert audit is not None and not audit.passed


def test_the_leakage_audit_covers_every_piece_near_its_end_and_the_window_cuts() -> None:
    signals, audit, calls = _in_pieces(_peeking, 12, bars=LONG, edges=[600])
    assert not audit.passed and signals.is_empty()

    def peeks_late(frame: pl.DataFrame) -> pl.DataFrame:
        """Uses the last close of whatever it gets, but only for bars of the last piece."""
        late = pl.col("ts") >= START + timedelta(hours=1000)
        last = pl.col("close").last().over("symbol")
        return _with_target(
            frame, pl.when(late & (last > pl.col("close"))).then(0.3).otherwise(0.1)
        )

    _, audit, _ = _in_pieces(peeks_late, 0, bars=LONG, edges=[300, 600, 900])
    assert not audit.passed and not audit.prefix_truncation_passed
    assert audit.details[-1].startswith("piece 4: ")

    _, audit, calls = _in_pieces(_momentum, 12, bars=LONG, edges=[600])
    grid = LONG["ts"].unique().sort()
    window = {int(grid[round(k * (grid.len() - 1) / 4)].timestamp() * 1000) for k in (1, 2, 3)}
    shown = [d for d in audit.details if "cuts_ms" in d]
    cuts = {int(c) for d in shown for c in d.split("[")[1].rstrip("]").split(", ")}
    assert window <= cuts and len(cuts) == 5  # and one near the end of each piece
    # Per piece: its run, a repeat for determinism, and two runs for each cut.
    assert len(calls) == 2 * 2 + 2 * 5


@pytest.mark.parametrize(
    ("code", "expected"),
    [("LOOKBACK_BARS = 30\n", 30), ("LOOKBACK_BARS: int = 0\n", 0)],
)
def test_the_declared_lookback_is_read_from_the_source(code: str, expected: int) -> None:
    assert declared_lookback(code) == expected


@pytest.mark.parametrize(
    "code",
    [
        "X = 1\n",
        "LOOKBACK_BARS = 5 * 2\n",
        "LOOKBACK_BARS = -1\n",
        "LOOKBACK_BARS = True\n",
        "LOOKBACK_BARS = 1.5\n",
        "LOOKBACK_BARS: int\n",
        "LOOKBACK_BARS = 1\nLOOKBACK_BARS = 2\n",
        "def f():\n    LOOKBACK_BARS = 3\n",
    ],
)
def test_an_unreadable_lookback_is_refused(code: str) -> None:
    with pytest.raises(ValueError, match="must assign LOOKBACK_BARS once"):
        declared_lookback(code)


def test_day_pieces_cover_the_window_without_gap_or_overlap() -> None:
    first = int(START.timestamp() * 1000)
    last = int(datetime(2025, 1, 1, tzinfo=UTC).timestamp() * 1000) - 1
    pieces = day_pieces(first, last, 90)
    assert pieces[0][0] == first and pieces[-1][1] == last and len(pieces) == 13
    for (_, end), (begin, _) in itertools.pairwise(pieces):
        assert begin == end + 1 and begin % 86_400_000 == 0
    assert {(end - begin + 1) // 86_400_000 for begin, end in pieces} == {84, 85}
    assert day_pieces(first, first + 3 * 86_400_000 - 1, 90) == [
        (first, first + 3 * 86_400_000 - 1)
    ]


# --------------------------------------------------------------------------------------
# controller
# --------------------------------------------------------------------------------------

YEARS = _bars(SYMBOLS, list(range(24 * 1096)))
RANKING_SOURCE = """\
import polars as pl

LOOKBACK_BARS = 47


def compute_forecast(bars):
    mean = pl.col("close").rolling_mean(48).over("symbol")
    frame = bars.sort("symbol", "ts").with_columns((pl.col("close") / mean - 1).alias("score"))
    rank = pl.col("score").rank("ordinal").over("ts")
    target = pl.when(rank == 3).then(0.5).when(rank == 1).then(-0.5).otherwise(0.0)
    return frame.select("ts", "symbol", target.alias("target_position"))
"""
SINGLE_SOURCE = """\
import polars as pl

LOOKBACK_BARS = 12


def compute_forecast(bars):
    change = pl.col("close") / pl.col("close").shift(12) - 1.0
    return bars.select("ts", "symbol", change.sign().fill_null(0.0).alias("target_position"))
"""


def _controller(
    path: Path, monkeypatch: pytest.MonkeyPatch, mode: Any, source: str
) -> tuple[CycleController, list[int]]:
    """The production contract over three years of synthetic hourly bars, without Docker."""
    path.mkdir()
    controller = cli.build_controller(
        MANDATE, path / "zone_a.sqlite", offline_fixture=True, memory=plan_memory("parallel", 16.0)
    )
    controller._unified_contract = True
    # Two of the three symbols at a time, so that no group is the whole universe.
    controller._memory = replace(plan_memory(mode, 16.0), group_symbols=2)

    def load(dataset: str, venue: str, **kwargs: Any) -> pl.DataFrame:
        start, end = (datetime.fromisoformat(kwargs[k]) for k in ("start_utc", "end_utc"))
        frame = YEARS.filter(
            pl.col("ts").is_between(start, end), pl.col("symbol").is_in(kwargs["symbols"])
        )
        return _funding(frame) if dataset == "funding" else frame

    heights: list[int] = []

    def signal(strategy: Path, spec: Path, work: Path, bars: pl.DataFrame) -> pl.DataFrame:
        heights.append(bars.height)
        return runpy.run_path(str(strategy))["compute_forecast"](bars)

    def invoke(
        self: object, provider: CliProvider, model: str, prompt: str, **_: object
    ) -> CliInvocationResult:
        output = json.dumps({"status": "OK", "artifact": {"python_source": source}})
        return CliInvocationResult(
            provider, model, output, "", 0, 0.0, sha256_hex(prompt), sha256_hex(output), False
        )

    monkeypatch.setattr(controller._bridge, "load_bars_window", load)
    monkeypatch.setattr(
        controller._bridge, "load_tick_bp_table", lambda: {"A": 1.0, "B": 2.0, "C": 0.5}
    )
    monkeypatch.setattr(controller, "_docker_signal", signal)
    monkeypatch.setattr(cli._FixtureRunner, "invoke", invoke)
    return controller, heights


def _hypothesis(symbols: list[str], order_type: str = "TAKER") -> HypothesisCard:
    card = cli._fixture_card(1, False)
    card["primary_estimand"].update(
        symbols=symbols, lookback_bars=12, horizon_bars=12, endogenous_position=False
    )
    card["cost_feasibility"]["basis"]["order_type"] = order_type
    return HypothesisCard.model_validate(card)


def _run(
    path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, symbols: list[str], source: str
) -> tuple[_Implementation, _Measured | None, CycleController, list[int]]:
    controller, heights = _controller(path, monkeypatch, mode, source)
    store = path / "store"
    store.mkdir()
    impl = controller._implement(
        _hypothesis(symbols), "spec", "lock", seed=1, use_sandbox=True, store=store
    )
    measured = controller._measure_unified(impl, 1) if impl.leakage_passed else None
    return impl, measured, controller, heights


@pytest.mark.parametrize(("symbols", "source"), [(SYMBOLS, RANKING_SOURCE), (["B"], SINGLE_SOURCE)])
def test_split_and_parallel_runs_measure_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symbols: list[str], source: str
) -> None:
    whole_impl, whole, whole_controller, whole_heights = _run(
        tmp_path / "whole", monkeypatch, "parallel", symbols, source
    )
    split_impl, split, split_controller, split_heights = _run(
        tmp_path / "split", monkeypatch, "split", symbols, source
    )
    assert whole is not None and split is not None, split_impl.metadata.get("failure")
    assert len(split_impl.pieces) == 13 and not whole_impl.pieces
    assert split_impl.bars.is_empty() and split_impl.signals is None
    groups = split_impl.metadata["split_groups_passed"]
    assert "split_group_failed" not in split_impl.metadata
    # The bars are hourly: 59 of 60 minutes are missing, which is recorded and not refused.
    missing = dict.fromkeys(symbols, 1096 * 24 * 59)
    assert split_impl.metadata["missing_minutes"] == missing
    assert whole_impl.metadata["missing_minutes"] == missing
    assert groups == ([["A", "B"], ["B", "C"]] if len(symbols) > 1 else [["B"]])
    # Only a group of the split check ever sees the whole window.
    assert max(split_heights) == len(groups[0]) * YEARS.height // 3
    assert max(split_heights[-60:]) < max(whole_heights) / 8  # the run with all symbols
    assert whole.fill_count > 1000

    keys = ["date", "trades"]
    assert split.daily.select(keys).equals(whole.daily.select(keys))
    for name in ("net", "turnover"):
        np.testing.assert_allclose(split.daily[name], whole.daily[name], atol=TOLERANCE)
    assert whole.nav_returns is not None and split.nav_returns is not None
    np.testing.assert_allclose(split.nav_returns, whole.nav_returns, atol=TOLERANCE)
    assert (split.fill_times, split.fill_symbols) == (whole.fill_times, whole.fill_symbols)
    assert (split.bar_minutes, split.calendar) == (whole.bar_minutes, whole.calendar)
    _assert_same_metrics(split.metrics, whole.metrics)
    assert (split.placebo is None) == (whole.placebo is None) == (len(symbols) > 1)
    if split.placebo is not None and whole.placebo is not None:
        assert split.placebo.real_sharpe == pytest.approx(whole.placebo.real_sharpe, rel=1e-9)

    # Both modes record the same exposure, and each run says how it was computed.
    exposures = [
        [row["exposure_id"] for row in c.ledger.query_events(table="exposures")]
        for c in (whole_controller, split_controller)
    ]
    assert exposures[0] == exposures[1] and len(exposures[0]) == 1
    assert split_impl.metadata["memory"]["mode"] == "split"
    assert split_impl.metadata["memory"]["ram_gb"] == 16.0


OLD_HISTORY_SOURCE = """\
import polars as pl

LOOKBACK_BARS = 0


def compute_forecast(bars):
    old = pl.col("close").shift(2400).over("symbol").is_not_null()
    target = pl.when(old).then(0.3).otherwise(0.1)
    return bars.select("ts", "symbol", target.alias("target_position"))
"""


@pytest.mark.parametrize(
    ("source", "reason", "bars_read"),
    [
        # Review of 24886e9: every boundary agreed, 23,904 bars differed from parallel mode.
        (OLD_HISTORY_SOURCE, "LOOKBACK_BARS = 0 does not hold: with A, B", True),
        (RANKING_SOURCE.replace("= 47", "= 3"), "LOOKBACK_BARS = 3 does not hold", True),
        (RANKING_SOURCE.replace("LOOKBACK_BARS = 47", ""), "must assign LOOKBACK_BARS once", False),
        (RANKING_SOURCE.replace("= 47", "= 999999"), "bars that split mode can verify", False),
        ("def propose_orders(bars, params):\n    return bars\n", "Split mode runs only", False),
    ],
)
def test_what_only_split_refuses_is_not_run_and_never_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, reason: str, bars_read: bool
) -> None:
    controller, heights = _controller(tmp_path / "split", monkeypatch, "split", source)
    result = _one_card_cycle(controller, monkeypatch)
    [outcome] = result["card_outcomes"]
    assert outcome["state"] == "SPLIT_MODE_STOP" and reason in outcome["reason"]
    assert (result["registered"], result["backtests"], result["run_outcomes"]) == (0, 0, [])
    [event] = controller.ledger.query_events(filters={"event_type": "SPLIT_MODE_STOP"})
    payload = json.loads(event["payload_json"])
    assert payload["reason"] == outcome["reason"]
    assert payload["implementation"]["strategy_source"] == source
    assert payload["implementation"]["memory"]["mode"] == "split"
    assert payload["card"]["card_id"] == outcome["card_id"]
    if source == OLD_HISTORY_SOURCE:
        assert payload["implementation"]["split_groups_passed"] == []
        assert payload["implementation"]["split_group_failed"] == ["A", "B"]
    elif bars_read:  # found at a boundary, after every group had passed
        assert payload["implementation"]["split_groups_passed"] == [["A", "B"], ["B", "C"]]
        assert "split_group_failed" not in payload["implementation"]
    for table in ("cards", "runs", "trials", "verdicts", "lessons"):
        assert controller.ledger.query_events(table=table) == [], table
    assert not controller.ledger.query_events(filters={"event_type": "SPEC_LOCKED"})
    assert len(controller.ledger.query_events(table="exposures")) == int(bars_read)
    assert bool(heights) == bars_read


LEAKING_SOURCE = """\
import polars as pl

LOOKBACK_BARS = 12


def compute_forecast(bars):
    ahead = (pl.col("close").shift(-1) > pl.col("close")).over("symbol")
    target = ahead.fill_null(False).cast(pl.Float64) / 3
    return bars.select("ts", "symbol", target.alias("target_position"))
"""


@pytest.mark.parametrize("mode", ["split", "parallel"])
@pytest.mark.parametrize(
    ("source", "failure"),
    [
        (
            LEAKING_SOURCE,
            "Leakage checks failed",
        ),
        ("LOOKBACK_BARS = 0\n", "defines neither"),
    ],
)
def test_ordinary_defects_count_the_same_in_both_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, source: str, failure: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, source)
    result = _one_card_cycle(controller, monkeypatch)
    [outcome] = result["run_outcomes"]
    assert outcome["execution_status"] == "INVALID" and failure in outcome["failure"]
    assert result["registered"] == 1
    [trial] = controller.ledger.query_events(table="trials")
    assert (trial["N_raw"], trial["N_unique"], trial["N_hypothesis"]) == (1, 1, 1)
    assert not controller.ledger.query_events(filters={"event_type": "SPLIT_MODE_STOP"})


def _one_card_cycle(controller: CycleController, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A cycle whose one generated Card reaches the implementation; no other LLM stage."""
    monkeypatch.setattr(controller, "_observe", list)
    monkeypatch.setattr(controller, "_explore", lambda *_: ([], "NOT_ASKED"))

    def generate(plan: dict[str, Any], *_: Any) -> tuple[list[HypothesisCard], list[Any]]:
        update = {"campaign_id": controller.mandate.campaign_id, "cycle_id": plan["cycle_id"]}
        return [_hypothesis(SYMBOLS).model_copy(update=update)], []

    monkeypatch.setattr(controller, "_generate", generate)
    return controller.run_cycle(1)


def test_a_recorded_cycle_is_not_replayed_for_another_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, "split", OLD_HISTORY_SOURCE)
    first = _one_card_cycle(controller, monkeypatch)
    runs = len(heights)
    assert controller.run_cycle(1) == first and len(heights) == runs
    controller._memory = plan_memory("parallel", 16.0)
    with pytest.raises(PolicyViolationError, match="cycle 1 run in split mode; use another"):
        controller.run_cycle(1)


def test_the_memory_mode_is_recorded_when_no_code_was_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "split", SINGLE_SOURCE)

    def rejected(*_: Any, **__: Any) -> Any:
        raise ArtifactRejectedError("no code")

    monkeypatch.setattr(SkillRunner, "run", rejected)
    impl = controller._implement(
        _hypothesis(SYMBOLS), "spec", "lock", seed=1, use_sandbox=True, store=tmp_path
    )
    assert impl.metadata["memory"]["mode"] == "split" and impl.metadata["failure"] == "no code"


BROKEN_SOURCE = "LOOKBACK_BARS = 0\n\n\ndef compute_forecast(bars):\n    raise ValueError('bug')\n"


@pytest.mark.parametrize(
    ("mode", "group_symbols", "state"),
    [("parallel", 2, None), ("split", 3, None), ("split", 2, "SPLIT_MODE_STOP")],
)
def test_an_exception_counts_only_when_all_symbols_were_present(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    group_symbols: int,
    state: str | None,
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, BROKEN_SOURCE)
    controller._memory = replace(controller._memory, group_symbols=group_symbols)
    result = _one_card_cycle(controller, monkeypatch)
    if state is None:
        [outcome] = result["run_outcomes"]
        assert outcome["execution_status"] == "INVALID" and "bug" in outcome["failure"]
    else:
        assert result["card_outcomes"][0]["state"] == state and not result["run_outcomes"]
    assert len(controller.ledger.query_events(table="trials")) == int(state is None)


def _of_c(kept: pl.Expr) -> pl.Expr:
    return (pl.col("symbol") != "C") | kept


@pytest.mark.parametrize("mode", ["split", "parallel"])
@pytest.mark.parametrize(
    ("kept", "reason"),
    [
        (_of_c(pl.lit(False)), "C lacks 1578240 minutes, first gap 2022-01-01T00:00"),
        (
            _of_c(pl.col("ts") >= datetime(2022, 1, 2, tzinfo=UTC)),
            "minutes, first gap 2022-01-01T00:00:00+00:00 to 2022-01-01T23:59",
        ),
        (
            _of_c(pl.col("ts") < datetime(2024, 12, 31, tzinfo=UTC)),
            "C lacks 1551960 minutes, first gap 2022-01-01T00:01",
        ),
        (pl.lit(False), "B lacks 1578240 minutes"),
    ],
)
def test_bars_the_archive_lacks_are_not_a_result_of_the_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, kept: pl.Expr, reason: str
) -> None:
    """Review of 8d78d9c: a Card on A/B/C was tested on A/B when the archive lacks C."""
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    _keep_bars(controller, monkeypatch, kept)
    result = _one_card_cycle(controller, monkeypatch)
    [outcome] = result["card_outcomes"]
    assert outcome["state"] == "DATA_GAP" and reason in outcome["reason"] and not heights
    for table in ("cards", "runs", "trials", "verdicts", "lessons"):
        assert controller.ledger.query_events(table=table) == [], table
    assert len(controller.ledger.query_events(filters={"event_type": "DATA_GAP"})) == 1
    exposures = controller.ledger.query_events(table="exposures")
    assert [json.loads(e["evidence_scope_json"])["bars_observed"] for e in exposures] == (
        [n] if (n := YEARS.filter(kept).height) else []
    )


@pytest.mark.parametrize("mode", ["split", "parallel"])
def test_minutes_missing_inside_the_window_are_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    outage = pl.col("ts").is_between(
        START + timedelta(days=30), START + timedelta(days=30, hours=4)
    )
    _keep_bars(controller, monkeypatch, ~outage)
    store = tmp_path / "store"
    store.mkdir()
    impl = controller._implement(
        _hypothesis(SYMBOLS), "spec", "lock", seed=1, use_sandbox=True, store=store
    )
    assert impl.leakage_passed
    assert impl.metadata["missing_minutes"] == dict.fromkeys(SYMBOLS, 1096 * 24 * 59 + 5)


def test_a_symbol_absent_from_an_inner_piece_stops_before_the_strategy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, heights = _controller(tmp_path / "split", monkeypatch, "split", RANKING_SOURCE)
    _keep_bars(controller, monkeypatch, _of_c(pl.col("ts").dt.year() != 2023))
    assessment = controller._assess(_hypothesis(SYMBOLS), "spec", "lock", seed=1, use_sandbox=True)
    failure = assessment.verdicts[0].uncertainty["failure"]
    assert "['C'] do not cover the whole window" in failure and not heights


@pytest.mark.parametrize("mode", ["split", "parallel"])
@pytest.mark.parametrize("breaks", ["columns", "root"])
def test_exposure_survives_what_goes_wrong_after_the_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, breaks: str
) -> None:
    """Review of 8d78d9c: a missing column or an unreadable data root lost the exposure."""
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    load = controller._bridge.load_bars_window
    read: list[int] = []

    def loading(dataset: str, venue: str, **kwargs: Any) -> pl.DataFrame:
        if read:
            raise MissingPartitionError("partition")
        frame = load(dataset, venue, **kwargs)
        read.append(frame.height)
        if breaks == "root":
            monkeypatch.setattr(controller._bridge, "_data_root", unreadable)
            return frame
        return frame.drop("volume")

    def unreadable() -> Any:
        raise OSError("data root gone")

    monkeypatch.setattr(controller._bridge, "load_bars_window", loading)
    store = tmp_path / "store"
    store.mkdir()
    impl = controller._implement(
        _hypothesis(SYMBOLS), "spec", "lock", seed=1, use_sandbox=True, store=store
    )
    if breaks == "columns":
        assert "volume" in impl.metadata["failure"]
    else:
        assert impl.metadata["not_run_reason"] == "A, B, C: partition"
    [exposure] = controller.ledger.query_events(table="exposures")
    scope = json.loads(exposure["evidence_scope_json"])
    assert scope["bars_observed"] == read[0] and scope["data_version"]


@pytest.mark.parametrize("mode", ["split", "parallel"])
def test_bars_read_before_a_failed_read_are_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Review of d7d5df3: a missing file after the first read left no exposure."""
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    load = controller._bridge.load_bars_window
    read: list[int] = []

    def missing(dataset: str, venue: str, **kwargs: Any) -> pl.DataFrame:
        if read:
            raise MissingPartitionError("partition")
        frame = load(dataset, venue, **kwargs)
        read.append(frame.height)
        return frame

    monkeypatch.setattr(controller._bridge, "load_bars_window", missing)
    result = _one_card_cycle(controller, monkeypatch)
    [outcome] = result["card_outcomes"]
    assert (outcome["state"], outcome["reason"]) == ("DATA_GAP", "A, B, C: partition")
    assert not heights
    for table in ("cards", "runs", "trials", "verdicts", "lessons"):
        assert controller.ledger.query_events(table=table) == [], table
    [exposure] = controller.ledger.query_events(table="exposures")
    assert json.loads(exposure["evidence_scope_json"])["bars_observed"] == read[0]


@pytest.mark.parametrize("mode", ["split", "parallel"])
@pytest.mark.parametrize(
    ("error", "stops"),
    [(MissingPartitionError, True), (FileNotFoundError, False), (OSError, False)],
)
def test_only_a_missing_funding_partition_is_a_data_gap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    error: type[OSError],
    stops: bool,
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    load = controller._bridge.load_bars_window

    def failing(dataset: str, venue: str, **kwargs: Any) -> pl.DataFrame:
        if dataset == "funding":
            raise error("no funding file")
        return load(dataset, venue, **kwargs)

    monkeypatch.setattr(controller._bridge, "load_bars_window", failing)
    if not stops:
        with pytest.raises(error, match="no funding file"):
            _one_card_cycle(controller, monkeypatch)
        return
    result = _one_card_cycle(controller, monkeypatch)
    assert result["card_outcomes"][0]["state"] == "DATA_GAP"
    assert controller.ledger.query_events(table="trials") == []
    assert len(controller.ledger.query_events(table="exposures")) == 1


def _keep_bars(controller: CycleController, monkeypatch: pytest.MonkeyPatch, kept: pl.Expr) -> None:
    load = controller._bridge.load_bars_window
    monkeypatch.setattr(
        controller._bridge, "load_bars_window", lambda *a, **k: load(*a, **k).filter(kept)
    )


@pytest.mark.parametrize(
    ("piece", "reason"), [(0, "first piece has a single bar"), (6, "nothing to compare")]
)
def test_a_piece_too_empty_to_check_is_a_split_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, piece: int, reason: str
) -> None:
    """Review of d7d5df3: such a piece gave INVALID, a verdict and a trial."""
    controller, _ = _controller(tmp_path / "c", monkeypatch, "split", RANKING_SOURCE)
    first, last = controller._pieces()[piece]
    stamp = pl.col("ts").dt.epoch("ms")
    kept = ~stamp.is_between(first + (piece == 0), last)
    _keep_bars(controller, monkeypatch, kept)
    result = _one_card_cycle(controller, monkeypatch)
    [outcome] = result["card_outcomes"]
    assert outcome["state"] == "SPLIT_MODE_STOP" and reason in outcome["reason"]
    assert controller.ledger.query_events(table="trials") == []
    [exposure] = controller.ledger.query_events(table="exposures")
    observed = json.loads(exposure["evidence_scope_json"])["bars_observed"]
    assert observed == YEARS.filter(kept).height


def test_the_prompts_state_the_split_contract_only_in_split_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "split", SINGLE_SOURCE)
    longest = (84 - 7) * 1440
    assert controller._max_lookback() == longest
    card, forecast = (
        " ".join(rules)
        for rules in (
            controller._card_requirements("KNOWLEDGE_DRIVEN"),
            controller._forecast_requirements(),
        )
    )
    assert f"at most {controller._memory.max_symbols} different symbols" in card
    assert "in the chosen split mode" in card and f"at most the {longest} one-minute bars" in card
    assert "top-level constant LOOKBACK_BARS exactly once" in forecast
    assert f"from 0 to {longest}" in forecast and "a difference above 1e-12" in forecast
    assert "for one part of the window" in forecast
    assert "groups of only 2 Spec symbols in alphabetical order" in forecast
    assert "groups of only 2 of the symbols that together cover all" in card
    controller._memory = plan_memory("parallel", 16.0)
    whole = " ".join(
        [*controller._card_requirements("KNOWLEDGE_DRIVEN"), *controller._forecast_requirements()]
    )
    assert "LOOKBACK_BARS" not in whole and "in the chosen parallel mode" in whole


# --------------------------------------------------------------------------------------
# RAM table and command line
# --------------------------------------------------------------------------------------


def test_the_limits_follow_the_detected_ram() -> None:
    total, free = detect_memory_gb()
    assert 0 < free < total
    sizes = (8, 12, 15, 16, 29, 32, 63.9, 64, 200)
    rows = [plan_memory("split", size).tier_ram_gb for size in sizes]
    assert rows == [8, 8, 8, 16, 16, 32, 32, 64, 64]  # never rounded up
    with pytest.raises(ValueError, match="below the smallest size"):
        plan_memory("split", 7.9)
    for ram in (8, 16, 32, 64):
        parallel, split = plan_memory("parallel", ram), plan_memory("split", ram)
        assert parallel.max_symbols < split.max_symbols
        assert split.group_symbols == parallel.max_symbols
    measured = plan_memory("parallel", 16.0)
    assert (measured.max_symbols, measured.limit_basis) == (4, "measured")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows reports the installed size")
def test_windows_uses_the_installed_and_not_the_reported_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Kernel:
        def GetPhysicallyInstalledSystemMemory(self, size: Any) -> int:
            size._obj.value = 16 * 1024**2  # in kB
            return 1

        def GlobalMemoryStatusEx(self, status: Any) -> int:
            status._obj.total, status._obj.available = int(15.7 * 1024**3), 4 * 1024**3
            return 1

    monkeypatch.setattr("ctypes.WinDLL", lambda *_, **__: Kernel())
    assert detect_memory_gb() == (16.0, 4.0)


@pytest.mark.parametrize(
    ("usable", "row"), [(12.0, 8), (15.0, 8), (15.3, 16), (29.0, 16), (30.6, 32)]
)
def test_elsewhere_the_usable_size_must_be_close_to_the_row(
    monkeypatch: pytest.MonkeyPatch, usable: float, row: int
) -> None:
    values = {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": usable * 1024**3 / 4096, "SC_AVPHYS_PAGES": 1}
    monkeypatch.setattr("core.host_memory.sys.platform", "linux")
    monkeypatch.setattr("os.sysconf", values.__getitem__, raising=False)
    assert plan_memory("split", detect_memory_gb()[0]).tier_ram_gb == row


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _choose(
    monkeypatch: pytest.MonkeyPatch, typed: str | None, mode: Any = None, *, offline: bool = False
) -> MemoryPlan:
    monkeypatch.setattr(cli, "detect_memory_gb", lambda: (16.0, 3.25))
    monkeypatch.setattr("sys.stdin", io.StringIO() if typed is None else _Terminal(typed))
    monkeypatch.setattr("sys.stderr", _Terminal())
    return cli._choose_memory(mode, offline=offline)


def test_the_user_is_asked_on_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _choose(monkeypatch, "\nwhatever\nsplit\n")
    assert plan.mode == "split"
    shown = sys.stderr.getvalue()  # type: ignore[attr-defined]
    assert "RAM 16.0 GB, free now 3.2 GB" in shown
    for mode in ("split", "parallel"):
        assert f"up to {plan_memory(mode, 16.0).max_symbols} symbols" in shown  # type: ignore[arg-type]
    assert shown.count("Memory mode [split/parallel]") == 3  # an empty answer is no choice
    assert _choose(monkeypatch, "parallel\n").mode == "parallel"
    with pytest.raises(ValueError, match="no memory mode was chosen"):
        _choose(monkeypatch, "")


def test_without_a_terminal_the_choice_is_required(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _choose(monkeypatch, None, "split").mode == "split"
    with pytest.raises(ValueError, match="choose --memory-mode split or"):
        _choose(monkeypatch, None)
    for mode in (None, "split"):
        with pytest.raises(ValueError, match="fixture needs --memory-mode parallel"):
            _choose(monkeypatch, None, mode, offline=True)
    assert _choose(monkeypatch, None, "parallel", offline=True).mode == "parallel"
    monkeypatch.undo()
    monkeypatch.setattr("sys.stdin", io.StringIO())
    ledger = tmp_path / "zone_a.sqlite"
    with pytest.raises(SystemExit) as stopped:
        cli.main(["run", "--cycles", "1", "--ledger-path", str(ledger)])
    assert stopped.value.code == 2 and "--memory-mode" in capsys.readouterr().err
    assert not ledger.exists()  # nothing had started
