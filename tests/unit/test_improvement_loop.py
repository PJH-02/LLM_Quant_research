"""What one cycle teaches the next: lessons, the research map, near duplicates and the trial count.

Offline: synthetic hourly bars over the whole window and the fake CLI of ``test_split_mode``.
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from core.cli_adapters import CLI_TIMEOUT, TIMEOUT_EXIT_CODE
from core.contracts import CliProvider, OwnLifecycleState, TriageClass
from core.schemas import HypothesisCard, ResearchMandate
from evaluation.statistics.selection_bias import compute_deflated_sharpe
from research.cycle import cli
from research.cycle.autopsy import AUDIT_REJECTED
from research.cycle.controller import BEHAVIORAL_OVERLAP
from research.cycle.slot_allocator import FixedSlotAllocator
from research.hypothesis import (
    DeterministicTriageEngine,
    compute_spec_hash,
    register_and_lock_spec,
)
from research.hypothesis.similarity import Idea, approved_families, idea_of, located

from .test_controller_fixes import _cards_cycle, jobs  # noqa: F401 - ``jobs`` is a fixture
from .test_split_mode import RANKING_SOURCE, _controller, _one_card_cycle
from .test_triage_and_own_judge import (  # noqa: F401 - fixtures
    by_id,
    engine,
    factsheet,
    ledger,
    make_card,
    mandate,
    policy,
)

DAY = 1440


# ------------------------------------------------------------------------------- lessons
def _r06(lessons: list[dict[str, Any]]) -> dict[str, Any]:
    slots = FixedSlotAllocator().allocate(
        campaign_id="campaign",
        cycle_idx=2,
        seed=7,
        available_map_cells=[],
        open_contradictions=[],
        lessons=lessons,
    )
    return next(slot for slot in slots if slot["route"] == "R06")


def test_a_gap_lesson_fills_only_the_places_that_evidence_leaves_free() -> None:
    evidence = [{"lesson_id": f"m{i}", "type": "MECHANISM_EVIDENCE"} for i in range(4)]
    gaps = [{"lesson_id": f"g{i}", "type": kind} for i, kind in enumerate(("EVIDENCE_GAP",) * 5)]
    full = _r06([*evidence, *gaps])
    assert {lesson["type"] for lesson in full["context"]} == {"MECHANISM_EVIDENCE"}
    mixed = [lesson["type"] for lesson in _r06([evidence[0], *gaps])["context"]]
    assert sorted(mixed) == ["EVIDENCE_GAP", "EVIDENCE_GAP", "MECHANISM_EVIDENCE"]
    only = _r06([{"lesson_id": "d", "type": "DATA_GAP"}])
    assert only["effective_route"] == "R06" and len(only["context"]) == 1


def test_a_code_defect_is_left_to_the_retrospective() -> None:
    assert _r06([{"lesson_id": "x", "type": "IMPL_DEFECT"}])["effective_route"] != "R06"


def _audited(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake CLI answers every job with source code; let it answer the audit as well."""
    answer = cli._FixtureRunner.invoke

    def invoke(self: Any, provider: CliProvider, model: str, prompt: str, **kwargs: Any) -> Any:
        result = answer(self, provider, model, prompt, **kwargs)
        if '"task_id": "falsification_audit"' not in prompt:
            return result
        artifact = {"confirmed_defect": False, "finding": "none"}
        return replace(result, raw_stdout=json.dumps({"status": "OK", "artifact": artifact}))

    monkeypatch.setattr(cli._FixtureRunner, "invoke", invoke)


# --------------------------------------------------------------------- the research map
def test_a_cycle_writes_the_map_and_the_next_one_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    _audited(monkeypatch)
    [first] = [s for s in controller._orient(1, 42)[0]["slots"] if s["route"] == "RANDOM"]
    [cell] = first["context"]
    assert cell["label"] == "UNEXPLORED" and cell["mechanism_family"] in approved_families()

    result = _cards_cycle(controller, monkeypatch, [["A1"], ["A1"]])
    assert result["registered"] == 2
    [mapped] = controller.ledger.query_events(table="map_cells")
    assert mapped["mechanism_family"] == "session_clock_transition"

    # Both Cards ran the same code, which the wording of the Cards did not show.
    [event] = controller.ledger.query_events(filters={"event_type": BEHAVIORAL_OVERLAP})
    overlap = json.loads(event["payload_json"])
    assert overlap["net_pnl_corr"] == pytest.approx(1.0)
    assert result["behavioral_overlaps"] == {"card-1": ["card-0:v1"]}


# ----------------------------------------------------------------------- near duplicates
def _idea_card(card_id: str, signal: str, lookback: int, horizon: int, **more: Any) -> Any:
    card = make_card(card_id, **more)
    return card.model_copy(
        update={
            "map_cell": {**(card.map_cell or {}), "signal": signal, "compare": "PER_SYMBOL"},
            "primary_estimand": {
                **card.primary_estimand,
                "lookback_bars": lookback,
                "horizon_bars": horizon,
            },
        }
    )


@pytest.mark.parametrize(
    ("other", "near"),
    [
        (Idea("REVERSAL", "PER_SYMBOL", 2 * DAY, 120), True),
        (Idea("REVERSAL", "PER_SYMBOL", 2 * DAY + 1, 240), False),
        (Idea("REVERSAL", "PER_SYMBOL", DAY, 119), False),
        (Idea("CONTINUATION", "PER_SYMBOL", DAY, 240), False),
        (Idea("REVERSAL", "CROSS_SECTION", DAY, 240), False),
    ],
)
def test_near_means_the_same_trade_within_twice_the_time_scale(other: Idea, near: bool) -> None:
    idea = Idea("REVERSAL", "PER_SYMBOL", DAY, 240)
    assert idea.near(other) is near and other.near(idea) is near


def test_a_card_that_says_too_little_has_no_idea_to_compare() -> None:
    assert idea_of(_idea_card("a", "OTHER", DAY, 240)) is None
    assert idea_of(make_card("a")) is None
    assert located({"map_cell": None, "representation": "X"}) == {
        "data_category": "BARS",
        "horizon_bucket": "UNDECLARED",
        "representation": "X",
    }


def test_near_duplicates_are_deferred_against_the_campaign_and_within_the_batch(
    engine: DeterministicTriageEngine,  # noqa: F811
    mandate: ResearchMandate,  # noqa: F811
    ledger: Any,  # noqa: F811
) -> None:
    registered = _idea_card("old", "REVERSAL", DAY, 240)
    register_and_lock_spec(registered, mandate=mandate, ledger=ledger)
    cards: list[HypothesisCard] = [
        _idea_card("copy", "REVERSAL", DAY + 60, 200),
        _idea_card("refined", "REVERSAL", DAY + 60, 240, root_id="root_old", version=2),
        _idea_card("replica", "REVERSAL", DAY, 230, novelty_claim={"replication": True}),
        _idea_card("trend", "CONTINUATION", 7 * DAY, DAY),
        _idea_card("trend2", "CONTINUATION", 14 * DAY, DAY),
        _idea_card("trend3", "CONTINUATION", 30 * DAY, DAY),
    ]
    table = by_id(engine.triage_batch(cards, mandate=mandate))
    assert "NEAR_DUPLICATE of registered root root_old" in table["copy"].reason
    assert "NEAR_DUPLICATE of trend in this batch" in table["trend2"].reason
    for name in ("copy", "trend2"):
        assert table[name].triage_class is TriageClass.DEFERRED
        assert table[name].next_lifecycle_state is OwnLifecycleState.DEFERRED
    for name in ("refined", "replica", "trend", "trend3"):
        assert "NEAR_DUPLICATE" not in table[name].reason
        assert table[name].next_lifecycle_state is OwnLifecycleState.TRIAGED


# --------------------------------------------------------------------------- trial count
def test_the_bar_rises_with_the_number_of_trials() -> None:
    returns = np.random.default_rng(3).normal(0.0007, 0.01, 1096)
    one, many = (compute_deflated_sharpe(returns, trials=n, confidence_level=0.95) for n in (1, 60))
    assert one.best_by_luck == 0.0 and one.sharpe == many.sharpe
    assert one.probability is not None and many.probability is not None
    assert one.passed and one.probability > many.probability and not many.passed


def test_the_luck_of_many_trials_matches_a_simulation() -> None:
    days, trials = 1096, 60
    draws = np.random.default_rng(5).normal(size=(1000, trials, 1))
    # The Sharpe of a worthless normal series is itself normal, with deviation 1/sqrt(days - 1).
    best = (draws[:, :, 0] / math.sqrt(days - 1)).max(axis=1).mean()
    result = compute_deflated_sharpe(
        np.random.default_rng(1).normal(size=days), trials=trials, confidence_level=0.95
    )
    assert result.best_by_luck == pytest.approx(best, rel=0.03)


def test_the_probability_is_the_published_formula() -> None:
    returns = np.array([0.02, -0.01, 0.03, 0.01, -0.02, 0.015])
    sharpe = returns.mean() / returns.std(ddof=1)
    centered = returns - returns.mean()
    skew = (centered**3).mean() / (centered**2).mean() ** 1.5
    kurtosis = (centered**4).mean() / (centered**2).mean() ** 2
    z = sharpe * math.sqrt(5) / math.sqrt(1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe**2)
    result = compute_deflated_sharpe(returns, trials=1, confidence_level=0.95)
    assert result.probability == pytest.approx(0.5 * math.erfc(-z / math.sqrt(2)))


@pytest.mark.parametrize("returns", [[0.01] * 10, [0.0] * 10, [0.01, 0.02]])
def test_no_variation_or_too_few_returns_never_pass(returns: list[float]) -> None:
    result = compute_deflated_sharpe(np.array(returns), trials=1, confidence_level=0.95)
    assert result.probability is None and not result.passed


def test_the_verdict_counts_the_cards_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    _audited(monkeypatch)
    seen: list[dict[str, Any]] = []
    evaluate = controller._judge.evaluate

    def spy(*args: Any, **kwargs: Any) -> Any:
        if kwargs["stage"] == 3:
            seen.append(kwargs["mvs_result"])
        return evaluate(*args, **kwargs)

    monkeypatch.setattr(controller._judge, "evaluate", spy)
    _cards_cycle(controller, monkeypatch, [["A1"], ["A1"]])
    _cards_cycle(controller, monkeypatch, [["A1"]], cycle=2)
    checks = [mvs["checks"]["selection_bias"] for mvs in seen]
    assert [check["trials"] for check in checks] == [1, 2, 3]
    assert all(
        mvs["required_checks"]["selection_bias"] == c["status"]
        for mvs, c in zip(seen, checks, strict=True)
    )


# --------------------------------------------------------------- a CLI beyond its time limit
@pytest.mark.parametrize("skill", ["implement_and_debug", "falsification_audit"])
def test_a_call_beyond_its_time_limit_costs_its_card_and_not_the_cycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    jobs: list[str],  # noqa: F811
    skill: str,
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    answer = cli._FixtureRunner.invoke

    def invoke(self: Any, provider: CliProvider, *args: Any, **kwargs: Any) -> Any:
        result = answer(self, provider, *args, **kwargs)
        if jobs[-1] != skill:
            return result
        # Killing the process takes a moment, so more than the reserved time has passed.
        return replace(
            result,
            raw_stdout="",
            raw_stderr=f"\n{CLI_TIMEOUT}: exceeded",
            exit_code=TIMEOUT_EXIT_CODE,
            wall_time_sec=kwargs["timeout_sec"] + 20,
        )

    monkeypatch.setattr(cli._FixtureRunner, "invoke", invoke)
    result = _one_card_cycle(controller, monkeypatch)
    assert result["status"] != "PAUSED_QUOTA", result
    assert result["registered"] == 1
    [rejection] = controller.ledger.query_events(filters={"event_type": "ARTIFACT_REJECTED"})
    assert CLI_TIMEOUT in rejection["payload_json"]
    [verdict] = controller.ledger.query_events(table="verdicts")
    assert verdict["execution_status"] == "INVALID"
    if skill == "falsification_audit":
        assert AUDIT_REJECTED in verdict["payload_json"]


# ----------------------------------------------------------- findings of the first review
def test_an_audit_cannot_run_a_near_copy_of_a_card_that_runs(
    engine: DeterministicTriageEngine,  # noqa: F811
    mandate: ResearchMandate,  # noqa: F811
) -> None:
    ready = _idea_card("ready", "REVERSAL", DAY, 240)
    requirements = [{**row, "availability_status": "PARTIAL"} for row in ready.data_requirements]
    partial = _idea_card("partial", "REVERSAL", DAY + 1, 240)
    partial = partial.model_copy(update={"data_requirements": requirements})
    alone = by_id(engine.triage_batch([partial], mandate=mandate))["partial"]
    assert alone.next_lifecycle_state is OwnLifecycleState.TRIAGED, alone.reason
    comments = {"partial": {"feasible": True}}
    table = by_id(
        engine.triage_batch([ready, partial], mandate=mandate, reviewer_comments=comments)
    )
    assert table["ready"].next_lifecycle_state is OwnLifecycleState.TRIAGED
    assert table["partial"].next_lifecycle_state is OwnLifecycleState.DEFERRED
    assert "NEAR_DUPLICATE of ready" in table["partial"].reason


def _add_lesson(controller: Any, name: str, kind: str, status: str = "ACTIVE") -> None:
    scope = {"campaign_id": controller.mandate.campaign_id}
    payload = {"lesson_id": name, "type": kind, "scope": scope}
    controller.ledger.insert_record(
        "lessons",
        {
            "lesson_id": name,
            "learning_kind": "MARKET",
            "lesson_type": kind,
            "hypothesis_version": "card:v1",
            "scope_json": scope,
            "status": status,
            "payload_json": payload,
            "created_at_utc": "2026-12-26T00:00:00Z",
        },
    )


def test_a_withdrawn_lesson_stays_out_and_gaps_never_hide_the_market(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    _add_lesson(controller, "withdrawn", "MECHANISM_EVIDENCE")
    _add_lesson(controller, "market", "MECHANISM_EVIDENCE")
    for index in range(30):
        _add_lesson(controller, f"gap{index}", "EVIDENCE_GAP")
    _add_lesson(controller, "withdrawn", "MECHANISM_EVIDENCE", "SUSPECT")
    given: list[list[dict[str, Any]]] = []
    allocate = controller._slots.allocate

    def spy(**kwargs: Any) -> Any:
        given.append(kwargs["lessons"])
        return allocate(**kwargs)

    monkeypatch.setattr(controller._slots, "allocate", spy)
    controller._orient(1, 42)
    names = [lesson["lesson_id"] for lesson in given[0]]
    assert len(names) == 24 and "market" in names and "withdrawn" not in names
    assert "gap29" in names and "gap0" not in names


def test_defective_code_makes_no_later_card_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    answer = cli._FixtureRunner.invoke
    audits: list[bool] = []

    def invoke(self: Any, provider: CliProvider, model: str, prompt: str, **kwargs: Any) -> Any:
        result = answer(self, provider, model, prompt, **kwargs)
        if '"task_id": "falsification_audit"' not in prompt:
            return result
        audits.append(not audits)  # only the first audit finds a defect
        artifact = {"confirmed_defect": audits[-1], "finding": "line 1"}
        return replace(result, raw_stdout=json.dumps({"status": "OK", "artifact": artifact}))

    monkeypatch.setattr(cli._FixtureRunner, "invoke", invoke)
    result = _cards_cycle(controller, monkeypatch, [["A1"], ["A1"]])
    assert result["registered"] == 2 and audits == [True, False]
    assert result["behavioral_overlaps"] == {}
    assert not controller.ledger.query_events(filters={"event_type": BEHAVIORAL_OVERLAP})


def test_a_card_withdrawn_later_makes_no_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = _controller(tmp_path / "c", monkeypatch, "parallel", RANKING_SOURCE)
    _audited(monkeypatch)
    _cards_cycle(controller, monkeypatch, [["A1"]])
    controller._event(
        controller.ledger, "CARD_SUSPECT", "card-0:v1", {"hypothesis_version": "card-0:v1"}
    )
    result = _cards_cycle(controller, monkeypatch, [["A1"]], cycle=2)
    assert result["registered"] == 1 and result["behavioral_overlaps"] == {}


def test_a_time_scale_beyond_a_float_can_be_compared() -> None:
    huge = Idea("REVERSAL", "CROSS_SECTION", 60, 10**400)
    assert huge.near(huge) and not huge.near(Idea("REVERSAL", "CROSS_SECTION", 60, 60))


def test_the_same_card_judged_as_a_comparison_is_another_spec() -> None:
    card = make_card("a")
    cells = [{**(card.map_cell or {}), "compare": name} for name in ("PER_SYMBOL", "CROSS_SECTION")]
    single, crossed = (card.model_copy(update={"map_cell": cell}) for cell in cells)
    assert compute_spec_hash(single) == compute_spec_hash(card) != compute_spec_hash(crossed)
