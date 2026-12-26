"""The rules for strategies that compare symbols (docs/tickets/judgement-rules-a2-a3.md)."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from core.schemas import HypothesisCard
from evaluation.simulator import simulate_target_positions
from evaluation.statistics.hac_ablation import compute_hac_t_stat
from evaluation.statistics.rank_ic import RankICResult, evaluate_rank_ic, rank_correlation

from . import test_split_mode as market
from .test_improvement_loop import _audited

FIRST, LAST = date(2022, 1, 1), date(2024, 12, 31)
FIVE = ["A", "B", "C", "D", "E"]
HOUR = 3_600_000


def _judge(daily: dict[date, float], **changes: Any) -> RankICResult:
    rule: dict[str, Any] = {
        "first": FIRST,
        "last": LAST,
        "symbols": 5,
        "holding_days": 1.0,
        "positive_month_share": Fraction(20, 36),
        "min_days": 250,
        "min_day_share": 0.5,
    }
    return evaluate_rank_ic(daily, **{**rule, **changes})


def _daily(value: Any, days: int = 1096) -> dict[date, float]:
    return {day: value(day, i) for i in range(days) if (day := FIRST + timedelta(days=i))}


def _wave(i: int) -> float:
    return 0.1 if i % 2 else -0.1


@pytest.mark.parametrize(
    ("positions", "returns", "expected"),
    [
        ([1, 2, 3, 4], [10, 20, 30, 40], 1.0),
        ([1, 2, 3, 4], [4, 3, 2, 1], -1.0),
        # Ranks 0 1.5 1.5 3 against 0 1 2 3: covariance 4.5, sums of squares 4.5 and 5.
        ([-0.5, 0, 0, 0.5], [1, 2, 3, 4], 4.5 / math.sqrt(4.5 * 5)),
        ([0.2, 0.2, 0.2], [1, 2, 3], None),
        ([1, 2, 3], [0, 0, 0], None),
    ],
)
def test_rank_correlation_averages_ties(
    positions: list[float], returns: list[float], expected: float | None
) -> None:
    result = rank_correlation(np.array(positions), np.array(returns))
    assert result == (None if expected is None else pytest.approx(expected))


def test_twenty_of_thirty_six_months_are_enough_and_nineteen_are_not() -> None:
    def positive_in(months: int) -> RankICResult:
        def value(day: date, i: int) -> float:
            index = (day.year - 2022) * 12 + day.month - 1
            return (0.5 if index < months else -0.02) + _wave(i)

        return _judge(_daily(value))

    enough, short = positive_in(20), positive_in(19)
    assert (enough.status, enough.positive_months, enough.months) == ("PASS", 20, 36)
    assert short.t_stat is not None and short.t_stat > 1.96
    assert (short.status, short.positive_months) == ("FAIL", 19)
    assert short.reasons == ("19 of 36 months are positive; 20 are needed",)


def test_another_window_keeps_the_same_share_of_months() -> None:
    result = _judge(_daily(lambda _, i: 0.5 + _wave(i), 365), last=date(2022, 12, 31))
    assert (result.months, result.required_positive_months, result.status) == (12, 7, "PASS")


def test_a_mean_that_may_be_luck_fails() -> None:
    noise = np.random.default_rng(2).normal(0.0, 0.5, 1096)
    centred = noise - noise.mean()
    result = _judge(_daily(lambda _, i: float(centred[i]) + 0.001))
    assert result.status == "FAIL" and "interval" in result.reasons[0]


@pytest.mark.parametrize(("days", "status"), [(548, "PASS"), (547, "INCONCLUSIVE")])
def test_half_of_all_days_must_be_measured(days: int, status: str) -> None:
    every_other = _daily(lambda _, i: 0.5 + _wave(i // 2))
    chosen = dict(list(every_other.items())[::2][:days])
    assert _judge(chosen).status == status


def test_250_days_are_needed_in_a_short_window() -> None:
    last = date(2022, 9, 30)
    values = _daily(lambda _, i: 0.5 + _wave(i), 250)
    assert _judge(values, last=last).status == "PASS"
    values.popitem()
    assert _judge(values, last=last).status == "INCONCLUSIVE"


def test_the_lag_covers_the_holding_period() -> None:
    values = _daily(lambda _, i: 0.5 + _wave(i))
    assert _judge(values).lag_days == 6  # the automatic one of 1096 days
    assert _judge(values, holding_days=13.5).lag_days == 14


# ------------------------------------------------------------------------ in the cycle
def _five(controller: Any, monkeypatch: pytest.MonkeyPatch, *, trend: float) -> None:
    """Five symbols, where ``trend`` is how much each drifts above the one before it."""
    frame = market._bars(FIVE, list(range(24 * 1096)))
    hours = (pl.col("ts").dt.epoch("ms") - pl.col("ts").min().dt.epoch("ms")) / HOUR
    order = pl.col("symbol").replace_strict({s: i - 2 for i, s in enumerate(FIVE)})
    drift = (hours * order * trend).exp()
    prices = [pl.col(name) * drift for name in ("open", "high", "low", "close")]
    monkeypatch.setattr(market, "YEARS", frame.with_columns(prices))
    monkeypatch.setattr(market, "SYMBOLS", FIVE)
    monkeypatch.setattr(controller._bridge, "load_tick_bp_table", lambda: dict.fromkeys(FIVE, 1.0))
    controller._memory = replace(controller._memory, max_symbols=8)


def _comparing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every Card compares symbols and still calls itself directional (A1)."""
    write = market._hypothesis

    def hypothesis(symbols: list[str], *args: Any) -> HypothesisCard:
        card = write(symbols, *args)
        cell = {**(card.map_cell or {}), "compare": "CROSS_SECTION"}
        return card.model_copy(update={"map_cell": cell})

    monkeypatch.setattr(market, "_hypothesis", hypothesis)


SOURCE = market.RANKING_SOURCE.replace("rank == 3", "rank == 5")


@pytest.mark.parametrize("mode", ["parallel", "split"])
@pytest.mark.parametrize(("trend", "status"), [(0.0004, "PASS"), (0.0, "FAIL")])
def test_a_comparison_called_directional_is_judged_on_its_ranking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, trend: float, status: str
) -> None:
    controller, _ = market._controller(tmp_path / "c", monkeypatch, mode, SOURCE)
    _audited(monkeypatch)
    _five(controller, monkeypatch, trend=trend)
    _comparing(monkeypatch)
    result = market._one_card_cycle(controller, monkeypatch)
    assert result["registered"] == 1, result["card_outcomes"]
    rows = controller.ledger.query_events(table="verdicts")
    final = max((json.loads(row["payload_json"]) for row in rows), key=_stage)
    mvs = final["uncertainty"]["mvs"]
    check = mvs["checks"]["date_cluster_ic"]
    assert mvs["required_checks"]["date_cluster_ic"] == check["status"] == status, check
    assert check["result"]["symbols"] == 5 and check["result"]["measured_days"] > 1000


def _stage(verdict: dict[str, Any]) -> int:
    return int(verdict["evidence_scope"]["stage"])


def test_the_ranking_is_measured_from_the_execution_over_the_horizon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = market._controller(tmp_path / "c", monkeypatch, "parallel", SOURCE)
    bars = market._bars(FIVE, list(range(24 * 40)))
    rng = np.random.default_rng(4)
    signals = bars.select("ts", "symbol").with_columns(
        pl.Series("target_position", rng.uniform(-0.19, 0.19, bars.height))
    )
    simulation = simulate_target_positions(
        bars.select("ts", "symbol", "close"),
        signals,
        factsheet=controller._factsheet,
        tick_bp_by_symbol=1.0,
    )
    card = market._hypothesis(FIVE)
    estimand = {**card.primary_estimand, "horizon_bars": 30, "horizon": "30h"}
    card = card.model_copy(update={"primary_estimand": estimand})
    calendar = (date(2022, 1, 1), date(2022, 2, 9))
    result = controller._rank_ic(card, bars.lazy(), simulation, 60.0, calendar)
    assert result is not None

    close = {(row["symbol"], row["ts"]): row["close"] for row in bars.iter_rows(named=True)}
    target = {
        (row["symbol"], row["ts"]): row["target_position"] for row in signals.iter_rows(named=True)
    }
    expected = []
    for day in range(40):
        decided = datetime(2022, 1, 1, tzinfo=UTC) + timedelta(days=day)
        executed, left = decided + timedelta(hours=1), decided + timedelta(hours=31)
        if ("A", left) in close:
            gains = [close[s, left] / close[s, executed] - 1 for s in FIVE]
            expected.append(
                rank_correlation(np.array([target[s, decided] for s in FIVE]), np.array(gains))
            )
    assert len(expected) == result.measured_days == 39
    assert result.mean_ic == pytest.approx(np.mean(np.array(expected, dtype=float)))


def test_four_symbols_are_too_few_and_leave_no_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, heights = market._controller(tmp_path / "c", monkeypatch, "parallel", SOURCE)
    monkeypatch.setattr(market, "SYMBOLS", FIVE[:4])
    _comparing(monkeypatch)
    [outcome] = market._one_card_cycle(controller, monkeypatch)["card_outcomes"]
    assert outcome["state"] == "TOO_FEW_SYMBOLS" and "at least 5" in outcome["reason"]
    assert not heights
    for table in ("cards", "runs", "verdicts", "lessons"):
        assert controller.ledger.query_events(table=table) == [], table


# ----------------------------------------------------------- findings of the first review
def test_missing_days_do_not_shorten_the_distance_between_the_others() -> None:
    """548 alternate days that swing with the calendar are no evidence of anything."""
    daily = {
        FIRST + timedelta(days=2 * i): (0.6 if i % 12 == 0 else (0.5 if i % 2 == 0 else -0.5))
        for i in range(548)
    }
    result = _judge(daily, holding_days=5.0)
    dense = {**{FIRST + timedelta(days=i): 0.0 for i in range(1096)}}
    centred = {day: value - result.mean_ic for day, value in daily.items() if result.mean_ic}
    series = np.array([centred.get(day, 0.0) for day in dense])
    lag = result.lag_days
    assert lag is not None
    long_run = sum(
        (1 - abs(k) / (lag + 1)) * float(np.dot(series[abs(k) :], series[: series.size - abs(k)]))
        for k in range(-lag, lag + 1)
    )
    assert result.t_stat == pytest.approx(sum(daily.values()) / math.sqrt(long_run))


def test_without_gaps_the_statistic_is_the_newey_west_one() -> None:
    values = np.random.default_rng(6).normal(0.05, 0.4, 1096)
    result = _judge(_daily(lambda _, i: float(values[i])), holding_days=9.0)
    assert result.t_stat == pytest.approx(compute_hac_t_stat(values, lag=9).t_stat)


def test_a_month_that_sums_to_zero_is_not_positive() -> None:
    zeros = {0: 0.1, 1: 0.2, 2: -0.3}
    result = _judge(_daily(lambda day, _: zeros.get(day.day - 1, 0.0) if day.month == 1 else 0.5))
    assert result.positive_months == 33


def _simulated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bars: pl.DataFrame) -> Any:
    controller, _ = market._controller(tmp_path / "c", monkeypatch, "parallel", SOURCE)
    rng = np.random.default_rng(4)
    signals = bars.select("ts", "symbol").with_columns(
        pl.Series("target_position", rng.uniform(-0.19, 0.19, bars.height))
    )
    simulation = simulate_target_positions(
        bars.select("ts", "symbol", "close"),
        signals,
        factsheet=controller._factsheet,
        tick_bp_by_symbol=1.0,
    )

    def measure(horizon_bars: int, simulated: Any = simulation) -> Any:
        card = market._hypothesis(FIVE)
        estimand = {**card.primary_estimand, "horizon_bars": horizon_bars, "horizon": "1h"}
        card = card.model_copy(update={"primary_estimand": estimand})
        calendar = (date(2022, 1, 1), date(2022, 1, 10))
        return controller._rank_ic(card, bars.lazy(), simulated, 60.0, calendar)

    return simulation, measure


@pytest.mark.parametrize("hour", [48, 49, 54])  # the decision, the execution and the exit of day 3
def test_a_day_that_lacks_one_of_its_bars_is_not_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hour: int
) -> None:
    hours = [h for h in range(240) if h != hour]
    _, measure = _simulated(tmp_path, monkeypatch, market._bars(FIVE, hours))
    assert measure(5).measured_days == 9


def test_no_horizon_and_no_early_ruin_can_stop_the_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bars = market._bars(FIVE, list(range(240)))
    simulation, measure = _simulated(tmp_path, monkeypatch, bars)
    for horizon in (10**6, 10**15, 10**400):
        result = measure(horizon)
        assert (result.status, result.measured_days) == ("INCONCLUSIVE", 0)
    ruined = replace(
        simulation,
        bar_timestamps_ms=simulation.bar_timestamps_ms[:3],
        positions_by_symbol={s: p[:3] for s, p in simulation.positions_by_symbol.items()},
    )
    assert measure(5, ruined).status == "INCONCLUSIVE"
