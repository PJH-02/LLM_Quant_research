"""Controller side of the cross-validated review (AR-02, 03, 07, 08, 09, 12, 13).

Offline: synthetic hourly bars over the whole window and the fake CLI of ``test_split_mode``.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from core.model_gateway import ModelGateway
from core.schemas import PromptJob
from research.cycle.controller import CycleController

from .test_freeze_and_report import Case, case  # noqa: F401 - ``case`` is a fixture
from .test_split_mode import (
    RANKING_SOURCE,
    START,
    _controller,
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
    controller, _ = _controller(tmp_path / "c", monkeypatch, mode, RANKING_SOURCE)
    _change(controller, monkeypatch, "funding", lambda frame: frame.filter(kept))
    result = _one_card_cycle(controller, monkeypatch)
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
