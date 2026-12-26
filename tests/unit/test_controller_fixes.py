"""Controller side of the cross-validated review (AR-02, 03, 07, 08, 09, 12, 13).

Offline: synthetic hourly bars over the whole window and the fake CLI of ``test_split_mode``.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from adapters.crypto_legacy.data_bridge import MissingPartitionError
from core.clock import utc_iso
from core.contracts import CliProvider
from core.host_memory import plan_memory
from core.model_gateway import ModelGateway
from core.schemas import BudgetRequest, HypothesisCard, PromptJob
from evaluation.freeze import append_card_event
from evaluation.sandbox.docker_runner import SandboxExecutionResult
from research.cycle import cli
from research.cycle.controller import CycleController, _Measured

from .test_freeze_and_report import Case, case  # noqa: F401 - ``case`` is a fixture
from .test_split_mode import (
    MANDATE,
    RANKING_SOURCE,
    START,
    SYMBOLS,
    _controller,
    _hypothesis,
    _one_card_cycle,
)

BOTH = pytest.mark.parametrize("mode", ["split", "parallel"])


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The task of every job the gateway executed."""
    executed: list[str] = []
    execute = ModelGateway.execute_job

    def spy(self: ModelGateway, job: PromptJob, *args: Any, **kwargs: Any) -> Any:
        executed.append(job.task_id)
        return execute(self, job, *args, **kwargs)

    monkeypatch.setattr(ModelGateway, "execute_job", spy)
    return executed


def _change(
    controller: CycleController, monkeypatch: pytest.MonkeyPatch, dataset: str, change: Any
) -> None:
    load = controller._bridge.load_bars_window

    def changed(name: str, venue: str, **kwargs: Any) -> pl.DataFrame:
        frame = load(name, venue, **kwargs)
        return change(frame) if name == dataset else frame

    monkeypatch.setattr(controller._bridge, "load_bars_window", changed)


def _gap_reason(controller: CycleController, result: dict[str, Any]) -> str:
    [outcome] = result["card_outcomes"]
    assert outcome["state"] == "DATA_GAP", outcome
    for table in ("cards", "runs", "trials", "verdicts", "lessons"):
        assert controller.ledger.query_events(table=table) == [], table
    return str(outcome["reason"])


# --------------------------------------------------------------------------------------
# AR-02: funding
# --------------------------------------------------------------------------------------

LOST = START + timedelta(days=500)


@BOTH
@pytest.mark.parametrize(
    ("kept", "says"),
    [
        (pl.lit(False), "A lacks funding settlements: 1 gap, first 2022-01-01T00:00:00"),
        (pl.col("ts") == START, "A lacks funding settlements: 1 gap, first 2022-01-01T00:00:00"),
        (pl.col("ts").dt.hour() != 8, "A lacks funding settlements: 1096 gaps"),
        (
            (pl.col("symbol") != "C") | (pl.col("ts") != LOST),
            "C lacks funding settlements: 1 gap, first 2023-05-15T16:00:00",
        ),
    ],
    ids=["empty", "first row only", "a third lost", "one lost"],
)
def test_lost_funding_settlements_are_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, kept: pl.Expr, says: str
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    _change(controller, monkeypatch, "funding", lambda frame: frame.filter(kept))
    result = _one_card_cycle(controller, monkeypatch)
    assert not heights
    assert says in _gap_reason(controller, result)
    assert len(controller.ledger.query_events(table="exposures")) == 1


@BOTH
def test_a_complete_feed_of_zero_rates_is_no_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    _change(
        controller,
        monkeypatch,
        "funding",
        lambda f: f.with_columns(pl.lit(0.0).alias("funding_rate")),
    )
    result = _one_card_cycle(controller, monkeypatch)
    assert result["registered"] == 1 and result["card_outcomes"][0]["state"] != "DATA_GAP"


# --------------------------------------------------------------------------------------
# AR-03: profiles whose required statistic has no producer
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("profiles", "statistic"),
    [(["A2"], "half_life_and_cusum"), (["A1", "A2"], "half_life_and_cusum")],
)
def test_a_card_whose_statistic_does_not_exist_never_reaches_the_engineer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    jobs: list[str],
    profiles: list[str],
    statistic: str,
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    result = _cards_cycle(controller, monkeypatch, [profiles])
    [outcome] = result["card_outcomes"]
    assert outcome["state"] == "STATISTIC_NOT_IMPLEMENTED"
    assert "required statistic not implemented" in outcome["reason"]
    assert statistic in outcome["reason"]
    assert "implement_and_debug" not in jobs and not heights
    for table in ("cards", "runs", "trials", "verdicts", "lessons", "exposures"):
        assert controller.ledger.query_events(table=table) == [], table


def test_refused_cards_take_no_place_from_runnable_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: list[str]
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    limit = controller._policy.budgets.ready_execute_m
    result = _cards_cycle(controller, monkeypatch, [["A2"]] * limit + [["A1"]])
    states = [outcome["state"] for outcome in result["card_outcomes"]]
    assert states.count("STATISTIC_NOT_IMPLEMENTED") == limit
    assert result["registered"] == 1 and jobs.count("implement_and_debug") == 1
    assert result["generated"] == result["candidates"] == limit + 1


def test_a_campaign_tests_no_more_hypotheses_than_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: list[str]
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    assert controller._hypothesis_cap == 60  # default_campaign_hypotheses
    controller._hypothesis_cap = 2
    first = _cards_cycle(controller, monkeypatch, [["A1"]])
    assert first["registered"] == 1
    jobs.clear()
    result = _cards_cycle(controller, monkeypatch, [["A1"]] * 3, cycle=2)
    states = [outcome["state"] for outcome in result["card_outcomes"]]
    assert states.count("HYPOTHESIS_LIMIT") == 2
    assert result["registered"] == 1 and jobs.count("implement_and_debug") == 1
    assert len(controller.ledger.query_events(table="cards")) == 2
    stopped = controller.ledger.query_events(filters={"event_type": "HYPOTHESIS_LIMIT"})
    assert len(stopped) == 2


def test_the_model_is_told_which_profiles_cannot_be_evaluated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    rules = " ".join(controller._card_requirements("R01"))
    assert "profiles must not contain A2:" in rules
    _, base = controller._orient(1, 42)
    [focus] = [item for item in base if item.item_id == "factsheet"]
    offered = [profile["profile"] for profile in focus.content["profiles"]]
    assert offered == ["A1"]  # the mandate also names A2, and A3 needs more symbols than fit here
    assert "names at least 5 symbols" in rules and "this host can run none" in rules
    controller._memory = plan_memory("split", 16.0)
    assert [row["profile"] for row in controller._evaluable_profiles()] == ["A1", "A3"]
    assert "this host can run none" not in " ".join(controller._card_requirements("R01"))


def _cards_cycle(
    controller: CycleController,
    monkeypatch: pytest.MonkeyPatch,
    profiles: list[list[str]],
    cycle: int = 1,
) -> dict[str, Any]:
    monkeypatch.setattr(controller, "_observe", list)
    monkeypatch.setattr(controller, "_explore", lambda *_: ([], "NOT_ASKED"))

    def generate(plan: dict[str, Any], *_: Any) -> tuple[list[HypothesisCard], list[Any]]:
        cards = []
        for number, names in enumerate(profiles):
            card = _hypothesis(SYMBOLS)
            identity = f"card-{number}" if cycle == 1 else f"card-{cycle}-{number}"
            lookback = 12 + number + 20 * (cycle - 1)
            estimand = {**card.primary_estimand, "lookback_bars": lookback}
            cards.append(
                card.model_copy(
                    update={
                        "card_id": identity,
                        "root_id": identity,
                        "campaign_id": controller.mandate.campaign_id,
                        "cycle_id": plan["cycle_id"],
                        "profiles": names,
                        "primary_estimand": estimand,
                    }
                )
            )
        return cards, []

    monkeypatch.setattr(controller, "_generate", generate)
    return controller.run_cycle(cycle)


# --------------------------------------------------------------------------------------
# AR-07: bars that became available too late
# --------------------------------------------------------------------------------------

CLOSE = 59_999  # a one-minute bar closes this long after its timestamp


@BOTH
def test_a_bar_available_after_its_execution_is_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    late = (pl.col("symbol") == "B") & pl.col("ts").is_in([LATE, LATE + timedelta(days=200)])
    delay = pl.when(late).then(3 * 60_000).otherwise(0)
    _change(controller, monkeypatch, "bars_1m", lambda f: f.with_columns(_available(delay)))
    reason = _gap_reason(controller, _one_card_cycle(controller, monkeypatch))
    assert "B has 2 bars" in reason and "first 2022-02-01T00:00:00" in reason and not heights
    assert len(controller.ledger.query_events(table="exposures")) == 1


@BOTH
@pytest.mark.parametrize(
    ("delay", "accepted"), [(0, True), (59_999, True), (60_000, False), (None, False)]
)
def test_the_execution_at_the_next_close_decides_what_is_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, delay: int | None, accepted: bool
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    _change(controller, monkeypatch, "bars_1m", lambda f: f.with_columns(_available(pl.lit(delay))))
    metadata = _implement(controller, tmp_path).metadata
    assert ("not_run" not in metadata) is accepted, metadata.get("not_run_reason")
    if accepted:
        assert metadata["bar_availability"] == "recorded"


@BOTH
def test_an_absent_availability_is_recorded_as_assumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    assert _implement(controller, tmp_path).metadata["bar_availability"] == "assumed at bar close"


LATE = datetime(2022, 2, 1, tzinfo=UTC)


def _available(delay: pl.Expr) -> pl.Expr:
    return (pl.col("ts").dt.epoch("ms") + CLOSE + delay).cast(pl.Int64).alias("available_ms")


def _implement(controller: CycleController, tmp_path: Path) -> Any:
    store = tmp_path / "store"
    store.mkdir()
    return controller._implement(
        _hypothesis(SYMBOLS), "spec", "lock", seed=1, use_sandbox=True, store=store
    )


# --------------------------------------------------------------------------------------
# AR-08: what a DATA_GAP says, and the survivorship limit of a report
# --------------------------------------------------------------------------------------


@BOTH
def test_a_bar_gap_names_symbol_first_gap_and_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    listed = datetime(2022, 1, 3, tzinfo=UTC)
    kept = (pl.col("symbol") != "B") | (pl.col("ts") >= listed)
    _change(controller, monkeypatch, "bars_1m", lambda frame: frame.filter(kept))
    reason = _gap_reason(controller, _one_card_cycle(controller, monkeypatch))
    lacking = 1096 * 1440 - 1094 * 24  # hourly bars
    assert (
        f"B lacks {lacking} minutes, first gap 2022-01-01T00:00:00+00:00 to 2022-01-02T23:59"
        in reason
    )


def test_a_report_states_that_the_universe_is_made_of_survivors(case: Case) -> None:  # noqa: F811
    path = case.report(case.ready())
    items = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))["sections"][
        "known_limitations"
    ]["items"]
    assert items[0] == "The selected sample is short."
    assert "survived" in items[-1] and "whole in-sample window" in items[-1]


@BOTH
@pytest.mark.parametrize("dataset", ["bars_1m", "funding"])
def test_a_missing_partition_names_the_symbols_it_concerns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, dataset: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)

    def missing(frame: pl.DataFrame) -> pl.DataFrame:
        raise MissingPartitionError("no partition for 2 of 36 months, first month=2022-02")

    _change(controller, monkeypatch, dataset, missing)
    reason = _gap_reason(controller, _one_card_cycle(controller, monkeypatch))
    assert reason == "A, B, C: no partition for 2 of 36 months, first month=2022-02"


# --------------------------------------------------------------------------------------
# AR-09: the declared holding period
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("estimand", "overlapping"),
    [
        ({"horizon": "48h"}, True),
        ({"horizon": "48h", "horizon_bars": 48}, True),
        ({"horizon": "48h", "horizon_bars": 1}, True),
        ({"horizon": "48h", "horizon_bars": 1, "overlapping_horizon": False}, True),
        ({"horizon": "4h", "horizon_bars": 48}, True),
        ({"horizon": "24h", "horizon_bars": 24}, False),
        ({"horizon": "4h"}, False),
    ],
)
def test_the_longer_declared_horizon_decides_the_overlap_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, estimand: dict[str, Any], overlapping: bool
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    card = _hypothesis(SYMBOLS).model_copy(update={"primary_estimand": estimand})
    stats = controller._statistics(card, _hourly_measurement(), 1)
    assert stats.overlapping_horizon is overlapping and (stats.hac is not None) is overlapping
    if overlapping:
        two_days = {"horizon": "48h", "horizon_bars": 48}
        same = card.model_copy(update={"primary_estimand": two_days})
        assert stats.hac == controller._statistics(same, _hourly_measurement(), 1).hac


def _hourly_measurement() -> _Measured:
    days = [date(2022, 1, 1) + timedelta(days=n) for n in range(400)]
    net = np.random.default_rng(4).normal(0.001, 0.01, len(days))
    daily = pl.DataFrame(
        {"date": days, "net": net, "trades": [2] * len(days), "turnover": [1.0] * len(days)}
    )
    unused: Any = None
    return _Measured(
        daily=daily,
        cost=unused,
        nav=unused,
        placebo=None,
        data_version="synthetic",
        fill_times=[datetime(day.year, day.month, day.day, tzinfo=UTC) for day in days],
        fill_symbols=["A"] * len(days),
        fill_count=len(days),
        bar_minutes=60.0,
        calendar=(days[0], days[-1]),
        nav_returns=tuple(net),
    )


# --------------------------------------------------------------------------------------
# AR-12: backtests that a stopped cycle leaves without a run
# --------------------------------------------------------------------------------------


@BOTH
def test_every_backtest_is_on_record_before_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    record = controller._record_assessments

    def stopped(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(controller, "_record_assessments", stopped)
    with pytest.raises(KeyboardInterrupt):
        _one_card_cycle(controller, monkeypatch)
    assert controller.ledger.query_events(table="runs") == []
    [lost] = _attempts(controller)
    monkeypatch.setattr(controller, "_record_assessments", record)
    _one_card_cycle(controller, monkeypatch)
    first, second = _attempts(controller)
    assert first == lost and first["attempt_id"] != second["attempt_id"]
    [run] = controller.ledger.query_events(table="runs")
    assert json.loads(run["payload_json"])["is_attempt_id"] == second["attempt_id"]
    for key in ("card_id", "root_id", "spec_hash", "code_hash"):
        assert second[key] == run[key], key


@BOTH
def test_a_card_stopped_before_its_simulation_is_no_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    _change(controller, monkeypatch, "funding", lambda frame: frame.head(1))
    _one_card_cycle(controller, monkeypatch)
    assert _attempts(controller) == []


def test_a_report_shows_attempts_without_a_run_outside_the_signed_trials(
    case: Case,  # noqa: F811
) -> None:
    bundle = case.ready()
    [run] = case.a.query_events(table="runs")
    campaign = run["campaign_id"]
    for number, (attempt, root) in enumerate(
        [("lost-1", run["root_id"]), ("lost-2", "another-root"), ("kept", "another-root")]
    ):
        append_card_event(
            case.a,
            case.card,
            event_type="IS_ATTEMPT",
            key=f"attempt-{number}",
            at="2026-07-01T00:00:00Z",
            payload={"attempt_id": attempt, "root_id": root},
        )
    case.a.insert_record(
        "runs",
        {
            **{key: run[key] for key in ("policy_version", "spec_hash", "code_hash", "stage")},
            "run_id": "other-run",
            "attempt": 1,
            "card_id": "other",
            "card_version": 1,
            "root_id": "another-root",
            "campaign_id": campaign,
            "execution_status": "VALID",
            "payload_json": {"is_attempt_id": "kept"},
        },
        idempotency_key="other-run",
    )
    path = case.report(bundle)
    results = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))["sections"][
        "is_and_oos_results_with_evidence_class"
    ]
    # The run of this Card is older than the attempt log, so some may have gone unrecorded.
    assert results["attempts_without_run"] == {
        "family": 1,
        "campaign": 2,
        "complete": False,
    }
    assert set(results["trials"]) == {
        "trial_ids",
        *(
            f"{scope}{n}"
            for scope in ("", "family_")
            for n in ("N_raw", "N_unique", "N_hypothesis")
        ),
    }


def _attempts(controller: CycleController) -> list[dict[str, Any]]:
    rows = controller.ledger.query_events(filters={"event_type": "IS_ATTEMPT"})
    return [json.loads(row["payload_json"]) for row in rows]


# --------------------------------------------------------------------------------------
# AR-13: a reviewer from another family, before anything is spent
# --------------------------------------------------------------------------------------


def _only_openai_left(controller: CycleController) -> None:
    until = utc_iso(datetime.now(UTC) + timedelta(hours=1))
    for provider in (CliProvider.CLAUDE, CliProvider.AGY):
        controller._skills.budget.mark_cli_quota_exhausted(provider, until)


def test_a_cycle_without_a_possible_reviewer_pauses_before_any_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: list[str]
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    _only_openai_left(controller)
    assert controller.run_cycle(1)["status"] == "PAUSED_QUOTA"
    assert jobs == [] and not heights


def test_a_reviewer_without_a_call_left_today_pauses_before_the_implementation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: list[str]
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    budget = controller._skills.budget
    reviewer = controller._gateway.reviewer_provider()
    capacity = controller._above_capacity

    def used_up(card: HypothesisCard) -> str | None:
        for request_id, calls in (("most", 189), ("last", 1)):  # of 200; 95% is the hard stop
            controller._skills.require_reviewer()
            spent = BudgetRequest(request_id=request_id, cli_provider=reviewer, calls=calls)
            budget.reserve(spent, campaign_id=controller.mandate.campaign_id)
        return capacity(card)

    monkeypatch.setattr(controller, "_above_capacity", used_up)
    result = _one_card_cycle(controller, monkeypatch)
    assert result["status"] == "PAUSED_QUOTA" and "MODEL_CLI" in result["reason"]
    assert "implement_and_debug" not in jobs and not heights


def test_a_reviewer_lost_during_the_cycle_pauses_before_the_implementation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: list[str]
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    capacity = controller._above_capacity

    def exhausted(card: HypothesisCard) -> str | None:
        _only_openai_left(controller)
        return capacity(card)

    monkeypatch.setattr(controller, "_above_capacity", exhausted)
    result = _one_card_cycle(controller, monkeypatch)
    assert result["status"] == "PAUSED_QUOTA"
    assert "implement_and_debug" not in jobs and not heights


def test_the_cli_that_hit_the_limit_is_the_one_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    first = controller._gateway.reviewer_provider()
    [second] = {CliProvider.AGY, CliProvider.CLAUDE} - {first}
    _use_calls(controller, second, 190)
    answer = cli._FixtureRunner.invoke

    def invoke(self: Any, provider: CliProvider, *args: Any, **kwargs: Any) -> Any:
        result = answer(self, provider, *args, **kwargs)
        return replace(result, quota_exhausted=provider is first)

    monkeypatch.setattr(cli._FixtureRunner, "invoke", invoke)
    result = _one_card_cycle(controller, monkeypatch)
    assert result["status"] == "PAUSED_QUOTA" and "MODEL_CLI" in result["reason"]
    assert result["provider"] == second.value


def _use_calls(controller: CycleController, provider: CliProvider, calls: int) -> None:
    """Spend so many of the 200 calls a day; at 190 (95%) the budget refuses the next one."""
    spent = BudgetRequest(request_id="spent", cli_provider=provider, calls=calls)
    controller._skills.budget.reserve(spent, campaign_id=controller.mandate.campaign_id)


def test_a_repair_beyond_the_daily_calls_pauses_and_keeps_the_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: list[str]
) -> None:
    # The fake CLI answers the review with source code, so the review needs a repair call.
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    test = controller._test

    def one_call_left(impl: Any, seed: int, trials: int) -> Any:
        _use_calls(controller, controller._gateway.reviewer_provider(), 189)
        return test(impl, seed, trials)

    monkeypatch.setattr(controller, "_test", one_call_left)
    result = _one_card_cycle(controller, monkeypatch)
    assert result["status"] == "PAUSED_QUOTA" and "MODEL_CLI" in result["reason"]
    assert jobs[-1] == "falsification_audit"
    ledger = controller.ledger
    assert len(ledger.query_events(filters={"event_type": "CYCLE_PAUSED_QUOTA"})) == 1
    assert len(_attempts(controller)) == 1
    assert len(ledger.query_events(table="exposures")) == 1
    assert ledger.query_events(table="runs") == ledger.query_events(table="cards") == []


def test_a_first_call_beyond_the_daily_calls_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobs: list[str]
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    _use_calls(controller, controller._gateway.select_route("ENGINEER")[0], 190)
    result = _one_card_cycle(controller, monkeypatch)
    assert result["status"] == "PAUSED_QUOTA" and "MODEL_CLI" in result["reason"]
    assert "implement_and_debug" not in jobs and not heights


# --------------------------------------------------------------------------------------
# Missing bars inside the window that a Card cannot be judged without
# --------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("lost", ["ABC", "B"])
def test_a_bar_missing_at_a_settlement_is_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, lost: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    stamps = [LOST, LOST + timedelta(days=100)]
    kept = ~(pl.col("symbol").is_in(list(lost)) & pl.col("ts").is_in(stamps))
    settled = controller._bridge.load_bars_window(
        "funding",
        "perp",
        logical_window="is",
        start_utc=START.isoformat(),
        end_utc="2024-12-31T23:59:59.999+00:00",
        symbols=SYMBOLS,
    )
    load = controller._bridge.load_bars_window

    def changed(dataset: str, venue: str, **kwargs: Any) -> pl.DataFrame:
        return settled if dataset == "funding" else load(dataset, venue, **kwargs).filter(kept)

    monkeypatch.setattr(controller._bridge, "load_bars_window", changed)
    reason = _gap_reason(controller, _one_card_cycle(controller, monkeypatch))
    first = "first 2023-05-16T00:00:00+00:00"
    if lost == "B":  # the other symbols show that the bar exists
        assert reason.endswith(f"B lacks 2 minutes that other symbols have, {first}")
    else:
        assert reason == "; ".join(
            f"{symbol} lacks the bar of 2 funding settlements, {first}" for symbol in lost
        )
    assert _attempts(controller) == []


@BOTH
@pytest.mark.parametrize("value", [None, float("nan"), float("inf")], ids=["null", "nan", "inf"])
@pytest.mark.parametrize("column", ["open", "high", "low", "close", "volume"])
def test_an_unusable_bar_value_is_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, column: str, value: float | None
) -> None:
    stamps = [LOST, LOST + timedelta(days=200)]  # in different pieces
    bad = (pl.col("symbol") == "B") & pl.col("ts").is_in(stamps)
    broken = pl.when(bad).then(pl.lit(value, pl.Float64)).otherwise(column).alias(column)
    reason = _refused_bars(tmp_path, monkeypatch, mode, lambda f: f.with_columns(broken))
    assert f"B has 2 bars without {FINITE}, first 2023-05-16T00:00:00+00:00" in reason
    assert "A has" not in reason and "C has" not in reason


@BOTH
@pytest.mark.parametrize("column", ["close", "volume"])
def test_a_bar_column_that_is_no_number_is_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, column: str
) -> None:
    text = pl.col(column).cast(pl.String)
    reason = _refused_bars(tmp_path, monkeypatch, mode, lambda f: f.with_columns(text))
    assert reason == "; ".join(
        f"{symbol} has {1096 * 24} bars without {FINITE}, first 2022-01-01T00:00:00+00:00"
        for symbol in SYMBOLS
    )


@BOTH
def test_a_bar_a_microsecond_off_its_minute_is_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    at = LOST + timedelta(hours=1)  # no settlement
    ts = pl.col("ts").cast(pl.Datetime("us", "UTC"))
    moved = pl.when(ts == at).then(ts + timedelta(microseconds=1)).otherwise(ts).alias("ts")
    reason = _refused_bars(tmp_path, monkeypatch, mode, lambda f: f.with_columns(moved))
    assert reason == "; ".join(
        f"{symbol} has 1 bars without a timestamp on a minute, "
        "first 2023-05-16T01:00:00.000001+00:00"
        for symbol in SYMBOLS
    )


@BOTH
def test_a_bar_without_a_timestamp_is_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    none = pl.lit(None, pl.Datetime("ms", "UTC"))
    at = (pl.col("symbol") == "B") & (pl.col("ts") == LOST + timedelta(hours=1))
    lost = pl.when(at).then(none).otherwise("ts").alias("ts")
    reason = _refused_bars(tmp_path, monkeypatch, mode, lambda f: f.with_columns(lost))
    assert reason == "B has 1 bars without a timestamp on a minute, first at an unknown time"


# --------------------------------------------------------------------------------------
# A sandbox that the host could not start says nothing about the strategy
# --------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("failing", [1, 2, 7])  # the main run, a repeat, a perturbed run
def test_a_host_start_failure_is_not_a_result_of_the_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, failing: int
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    failed = SandboxExecutionResult("RUNTIME_ERROR", None, 0.0, 0xC0000142, "died", True)
    monkeypatch.setattr(controller._sandbox, "run_strategy", lambda **_: failed)
    run = controller._docker_signal

    def signal(strategy: Path, spec: Path, work: Path, bars: pl.DataFrame) -> pl.DataFrame:
        if len(heights) == failing - 1:
            return CycleController._docker_signal(controller, strategy, spec, work, bars)
        return run(strategy, spec, work, bars)

    monkeypatch.setattr(controller, "_docker_signal", signal)
    result = _one_card_cycle(controller, monkeypatch)
    _not_judged(controller, result)
    assert len(heights) == failing - 1 and _attempts(controller) == []
    assert len(controller.ledger.query_events(table="exposures")) == 1


@pytest.mark.parametrize(
    "error", [subprocess.CalledProcessError(0xC0000142, "python"), OSError("not enough memory")]
)
def test_a_host_start_failure_offline_is_not_a_result_of_the_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    controller = cli.build_controller(
        MANDATE, tmp_path / "a.sqlite", offline_fixture=True, memory=plan_memory("parallel", 16.0)
    )

    def died(cmd: list[str], **_: Any) -> Any:
        raise error

    monkeypatch.setattr(subprocess, "run", died)
    result = controller.run_cycle(1, use_sandbox=False)
    assert result["registered"] == 0
    states = {o["state"] for o in result["card_outcomes"]}
    assert "HOST_START_FAILED" in states
    assert controller.ledger.query_events(table="verdicts") == []
    stops = [e["event_type"] for e in controller.ledger.query_events()]
    assert "HOST_START_FAILED" in stops


def _not_judged(controller: CycleController, result: dict[str, Any]) -> None:
    [outcome] = result["card_outcomes"]
    assert outcome["state"] == "HOST_START_FAILED", outcome
    for table in ("cards", "runs", "trials", "verdicts", "lessons"):
        assert controller.ledger.query_events(table=table) == [], table


FINITE = "finite numbers for open, high, low, close, volume"


def _refused_bars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, change: Any) -> str:
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    _change(controller, monkeypatch, "bars_1m", change)
    reason = _gap_reason(controller, _one_card_cycle(controller, monkeypatch))
    assert not heights and _attempts(controller) == []
    return reason


@BOTH
def test_a_bar_without_trades_is_no_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    untraded = pl.when(pl.col("ts") == LOST).then(0.0).otherwise("volume").alias("volume")
    _change(controller, monkeypatch, "bars_1m", lambda frame: frame.with_columns(untraded))
    assert "not_run" not in _implement(controller, tmp_path).metadata


@BOTH
def test_a_settlement_outside_the_window_is_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    later = pl.col("ts") + timedelta(days=1096)
    _change(
        controller,
        monkeypatch,
        "funding",
        lambda f: pl.concat([f, f.head(1).with_columns(later)]),
    )
    reason = _gap_reason(controller, _one_card_cycle(controller, monkeypatch))
    assert reason == ("A lacks the bar of 1 funding settlement, first 2025-01-01T00:00:00+00:00")
    assert not heights


@BOTH
@pytest.mark.parametrize("lost", ["ABC", "C"])
def test_a_symbol_absent_from_an_inner_piece_is_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, lost: str
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    kept = ~(pl.col("symbol").is_in(list(lost)) & (pl.col("ts").dt.year() == 2023))
    _change(controller, monkeypatch, "bars_1m", lambda frame: frame.filter(kept))
    reason = _gap_reason(controller, _one_card_cycle(controller, monkeypatch))
    lacking = 1096 * 1440 - 731 * 24  # hourly bars
    for symbol in lost:
        assert f"{symbol} lacks {lacking} minutes, first gap 2022-01-01T00:01" in reason
    assert reason.count("lacks") == len(lost) and not heights


@BOTH
def test_a_bar_that_only_other_symbols_have_is_a_data_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    outage = pl.col("ts").is_between(LOST + timedelta(hours=1), LOST + timedelta(hours=3))
    everywhere = pl.col("ts") == LOST + timedelta(days=1, hours=1)  # counted, never refused
    kept = ~(((pl.col("symbol") == "B") & outage) | everywhere)
    _change(controller, monkeypatch, "bars_1m", lambda frame: frame.filter(kept))
    reason = _gap_reason(controller, _one_card_cycle(controller, monkeypatch))
    assert reason.endswith(
        "B lacks 3 minutes that other symbols have, first 2023-05-16T01:00:00+00:00"
    )
    assert not heights


# --------------------------------------------------------------------------------------
# Every check of the archive comes before the strategy, so neither fault hides the other
# --------------------------------------------------------------------------------------

OVER_THE_CAP = """\
import polars as pl

LOOKBACK_BARS = 0


def compute_forecast(bars):
    return bars.select("ts", "symbol", pl.lit(0.5).alias("target_position"))
"""


def _without(kept: pl.Expr) -> Any:
    return lambda frame: frame.filter(kept)


def _no_partition(frame: pl.DataFrame) -> pl.DataFrame:
    raise MissingPartitionError("no partition")


def _no_file() -> dict[str, float]:
    raise FileNotFoundError("tick_bp.parquet")


def _no_high_in_the_second_load(frame: pl.DataFrame) -> pl.DataFrame:
    """The first load is the first piece of A, B and C (split) or all of A (parallel)."""
    begins = frame["symbol"][0] == "A" and frame["ts"][0] == START
    return frame if begins else frame.drop("high")


_AT = (pl.col("symbol") == "B") & (pl.col("ts") == LOST)


@BOTH
@pytest.mark.parametrize(
    ("dataset", "change", "says"),
    [
        (None, None, None),
        ("funding", _without(~_AT), "B lacks funding settlements: 1 gap"),
        ("funding", _no_partition, "A, B, C: no partition"),
        ("funding", lambda f: f.drop("funding_rate"), "malformed: "),
        (
            "funding",
            lambda f: f.with_columns(pl.when(~_AT).then("funding_rate").alias("funding_rate")),
            "malformed: ",
        ),
        ("bars_1m", _without(pl.col("ts") != LOST), "A lacks the bar of 1 funding settlement"),
        ("bars_1m", _no_high_in_the_second_load, "malformed: "),
        (
            "bars_1m",
            lambda f: f.with_columns(pl.when(~_AT).then("close").alias("close")),
            "B has 1 bars without a positive close",
        ),
        ("bars_1m", lambda f: pl.concat([f, f.filter(_AT)]), "B has 1 repeated bars"),
        ("ticks", lambda: {"A": 1.0, "C": 0.5}, "No tick size for ['B']"),
        ("ticks", _no_file, "A, B, C: the archive has no tick sizes"),
    ],
    ids=[
        "sound data",
        "settlement",
        "partition",
        "funding column",
        "null rate",
        "settlement bar",
        "bar column",
        "null close",
        "repeated bar",
        "tick size",
        "tick table",
    ],
)
def test_bad_data_is_found_before_a_strategy_that_would_fail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    dataset: str | None,
    change: Any,
    says: str | None,
) -> None:
    controller, heights = _controller(tmp_path / "c", monkeypatch, mode, OVER_THE_CAP)
    reads: list[int] = []  # the strategy calls made before each read of the archive

    def seen(name: str, frame: pl.DataFrame) -> pl.DataFrame:
        reads.append(len(heights))
        return change(frame) if name == dataset else frame

    for name in ("bars_1m", "funding"):
        _change(controller, monkeypatch, name, partial(seen, name))
    if dataset == "ticks":
        monkeypatch.setattr(controller._bridge, "load_tick_bp_table", change)
    result = _one_card_cycle(controller, monkeypatch)
    assert set(reads) == {0}
    assert len(controller.ledger.query_events(table="exposures")) == 1
    if says is not None:
        assert says in _gap_reason(controller, result)
        assert not heights
        return
    [outcome] = result["run_outcomes"]
    assert outcome["execution_status"] == "INVALID"
    assert "gross leverage" in outcome["failure"]
    assert len(controller.ledger.query_events(table="trials")) == 1
