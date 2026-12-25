"""The review findings on commit 44cd9c1, by number, over the fake BRAIN of test_wq_parallel."""

from __future__ import annotations

from typing import Any

import pytest
import requests

from adapters.genomic_wqb import headless_runner, module_guard
from adapters.genomic_wqb.sim_slots import BrainBusyError
from core.contracts import WQLifecycleState
from core.exceptions import BudgetExceededError
from silos.worldquant import cli
from silos.worldquant.sim_settings import DEFAULT_SETTINGS
from tests.unit import test_wq_parallel
from tests.unit.test_wq_evolve import TEMPLATES
from tests.unit.test_wq_evolve import policy as evolve_policy
from tests.unit.test_wq_parallel import RC, SIM, STD, World, drain, evolve, spec
from tests.wq_official import with_required_checks

world = test_wq_parallel.world
GRID = {"region": "USA", "universe": "TOP3000", "delay": 1}
CODE = "rank(-returns)"
NEEDS_CLIENT = pytest.mark.skipif(
    not (module_guard.default_wqb_root() / "server/wqb_api.py").is_file(),
    reason="requires the pinned read-only GenomicWQB checkout",
)


def left_open(world: World, sent: str | None, settings: Any, **reported: Any) -> int:
    """A finished simulation on BRAIN whose result was never read, and its row in the ledger."""
    number = len(world.brain.sims) + 1
    world.brain.sims[number] = {
        "regular": reported.pop("code", CODE),
        "settings": {**DEFAULT_SETTINGS, **reported},
        "ends": 0.0,
    }
    world.mirror.record_simulation(
        RC,
        f"{SIM}/{number}",
        accepted_at_utc="2026-12-25T00:00:00Z",
        reservation_id=f"r{number}",
        campaign_id="c",
        expression=sent,  # type: ignore[arg-type]  rows of older versions have none
        settings=settings or {},
    )
    return number


def places(world: World, alias: str = RC) -> list[str]:
    return [sim.location for sim in world.mirror.open_simulations(alias)]


def charged(world: World) -> float:
    (used,) = [
        s.usage_pct for s in world.budget.get_throttle_status() if s.resource_kind == "WQ_SIM"
    ]
    return round(used * world.budget._sim_limit / 100, 6)


@pytest.fixture
def passing(world: World) -> World:
    world.brain.sharpe = lambda _: 2.0
    return world


# ------------------------------------------------------------------ 1, 2, 3, 8: recover


def test_recover_judges_what_was_sent(passing: World) -> None:
    left_open(passing, CODE, dict(DEFAULT_SETTINGS))
    (row,) = passing.runner.recover(RC)
    assert (row["status"], row["lifecycle_state"]) == ("JUDGED", "SUBMITTABLE")
    assert places(passing) == []


def test_recover_refuses_another_expression_or_setting(passing: World) -> None:
    left_open(passing, CODE, dict(DEFAULT_SETTINGS), code="rank(close)")
    left_open(passing, CODE, dict(DEFAULT_SETTINGS), decay=10)
    left_open(passing, CODE, dict(GRID), universe="TOP500")
    rows = passing.runner.recover(RC)
    assert [row["status"] for row in rows] == ["NOT_READABLE"] * 3
    assert "expression" in rows[0]["reason"] and "decay" in rows[1]["reason"]
    assert passing.ledger.query_events(table="wq_checks") == []


@pytest.mark.parametrize(
    ("code", "settings"),
    [(None, dict(DEFAULT_SETTINGS)), (CODE, {}), (CODE, GRID | {"decay": "0"})],
)
def test_recover_shows_older_rows_without_a_pass(passing: World, code: Any, settings: Any) -> None:
    left_open(passing, code, settings)
    left_open(passing, CODE, dict(DEFAULT_SETTINGS))
    old, new = passing.runner.recover(RC)
    assert (old["status"], old["lifecycle_state"]) == ("INCOMPLETE", "CHECK_UNVERIFIED")
    assert "never" in old["reason"] and old["metrics"]["Sharpe"] == 2.0
    # Nothing shows that it is the alpha that was sent, so its row stays open.
    assert new["lifecycle_state"] == "SUBMITTABLE" and places(passing) == [f"{SIM}/1"]


def pending(world: World, still: Any) -> None:
    """/check calls SELF_CORRELATION pending as long as ``still`` is true."""
    answer = world.brain.answer

    def changed(method: str, path: str, sent: Any) -> Any:
        code, body, headers = answer(method, path, sent)
        if path.endswith("/check") and code == 200 and still():
            checks = [{"name": "SELF_CORRELATION", "result": "PENDING"}]
            body = {"is": with_required_checks({"checks": checks})}
        return code, body, headers

    world.brain.answer = changed  # type: ignore[method-assign]


def test_a_pending_verdict_is_read_again_until_it_is_final(passing: World) -> None:
    waiting = [True]
    pending(passing, lambda: waiting[0])
    (first,) = list(passing.outcomes(1))
    assert first.tier2_result is not None
    assert first.tier2_result.lifecycle_state is WQLifecycleState.CHECKS_PENDING
    assert places(passing) == [f"{SIM}/1"]
    (row,) = passing.runner.recover(RC)
    assert row["status"] == "PENDING" and places(passing) == [f"{SIM}/1"]
    waiting[0] = False
    (row,) = passing.runner.recover(RC)
    assert row["lifecycle_state"] == "SUBMITTABLE" and places(passing) == []


def test_a_failed_check_closes_the_simulation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real response lists the failed checks with the metrics too."""
    client = world.client.__mro__[2]
    real = client.harvest_alpha
    failed = {"is_status": {"fail": [{"name": "LOW_SHARPE"}]}}
    monkeypatch.setattr(client, "harvest_alpha", lambda self, i: {**real(self, i), **failed})
    (outcome,) = list(world.outcomes(1))
    assert outcome.tier2_result is not None
    assert outcome.tier2_result.lifecycle_state is WQLifecycleState.CHECKS_FAIL
    assert places(world) == []


# ------------------------------------------------------------------ 4: a POST without an answer


class Post:
    """Changes what happens to each POST. BRAIN may take a job whose answer never arrives."""

    def __init__(self, world: World, *faults: Any) -> None:
        self.world, self.faults, self.count = world, list(faults), 0

    def send(self, request: requests.PreparedRequest) -> requests.Response:
        fault = None
        if request.method == "POST":
            self.count += 1
            fault = self.faults.pop(0) if self.faults else None
        if isinstance(fault, int):
            response = requests.Response()
            response.status_code, response.request, response.url = fault, request, request.url or ""
            response._content = b"{}"
            return response
        response = self.world.brain.send(request)
        if fault is not None:
            raise fault
        return response


def faulty(world: World, monkeypatch: pytest.MonkeyPatch, *faults: Any) -> Post:
    post = Post(world, *faults)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", lambda _, r, **k: post.send(r))
    return post


@pytest.mark.parametrize(
    "fault", [requests.ReadTimeout(), requests.ConnectionError("reset"), 502, 201]
)
def test_a_lost_answer_is_one_used_simulation(
    world: World, monkeypatch: pytest.MonkeyPatch, fault: Any
) -> None:
    post = faulty(world, monkeypatch, fault)
    found, error = drain(world.outcomes(2))
    lost = next(o for o in found if o.candidate.expression == spec(1).expression)
    assert error is None and post.count == 2
    assert lost.sim_slots_consumed == 1 and lost.tier1_metrics["answer_lost"] is True
    assert "unknown" in lost.tier1_metrics["error"]
    assert world.mirror.simulations_today(RC) == 2 == charged(world)
    # Nobody sends it again by itself, also not another process.
    again = world.new_runner().run_batch([spec(1)], campaign_id="c", check_account=RC)
    assert post.count == 2 and "unknown" in again[0].tier1_metrics["error"]
    # Shown once: BRAIN gave no location, so there is nothing that a program could read.
    (row,) = world.runner.recover(RC)
    assert row["status"] == "UNKNOWN" and row["expression"] == spec(1).expression
    assert world.runner.recover(RC) == []


@pytest.mark.parametrize("fault", [400, 403, requests.ConnectTimeout()])
def test_a_certain_refusal_costs_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, fault: Any
) -> None:
    # Two of them, because a 403 is tried once more with the session from the file.
    faulty(world, monkeypatch, fault, fault)
    (outcome,) = list(world.outcomes(1))
    assert outcome.sim_slots_consumed == 0 and "error" in outcome.tier1_metrics
    assert world.mirror.simulations_today(RC) == 0 == charged(world)


def test_an_interrupt_during_the_post_is_counted(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    faulty(world, monkeypatch, KeyboardInterrupt())
    found, error = drain(world.outcomes(1))
    assert isinstance(error, KeyboardInterrupt) and found[0].sim_slots_consumed == 1
    assert world.mirror.simulations_today(RC) == 1 == charged(world)


@NEEDS_CLIENT
@pytest.mark.parametrize(
    ("faults", "posts", "taken"),
    [((401, requests.ReadTimeout()), 2, 1), ((401,), 2, 1), ((401, 401), 2, 0)],
)
def test_the_pinned_client_never_repeats_a_post_itself(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    faults: Any,
    posts: int,
    taken: int,
) -> None:
    from adapters.genomic_wqb.nosubmit_client import make_nosubmit_client_class

    real = make_nosubmit_client_class(module_guard.load_pure_module("wqb_api"))
    saved = tmp_path / "session.json"
    saved.write_text('{"t": "x"}', encoding="utf-8")

    def connect(email: str, password: str, session: Any, _: Any) -> Any:
        client = real(email, password, session, str(saved))
        client._authed = True
        return client

    world.client = connect  # type: ignore[assignment]
    world.runner = world.new_runner()
    post = faulty(world, monkeypatch, *faults)
    drain(world.outcomes(1))
    assert post.count == posts and len(world.brain.sims) == taken
    assert world.mirror.simulations_today(RC) == taken == charged(world)


def test_evolve_counts_a_lost_answer_and_never_draws_it_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    faulty(world, monkeypatch, requests.ReadTimeout())
    result = evolve(world).run(3)
    (lost,) = [t for t in result["trials"] if t["error_kind"] == "unknown"]
    assert result["sim_slots_consumed"] == result["attempts"] == 3
    catalog = test_wq_parallel.CATALOG
    assert lost["expression"] in cli._tried_expressions(world.ledger, catalog)


# ------------------------------------------------------------------ 5, 6, 9: two accounts


@pytest.fixture
def two(passing: World) -> World:
    passing.router._accounts[RC] = headless_runner.replace(
        passing.router._accounts[RC], tier1_sim_enabled=False
    )
    return passing


def allow(world: World, alias: str, count: int) -> None:
    quota = world.router.get_account(alias).daily_sim_quota
    today = world.mirror.simulations_today
    world.router.read_usage_from(lambda a: today(a) + (quota - count if a == alias else 0))


def test_no_first_simulation_when_the_second_account_has_none_left(two: World) -> None:
    allow(two, RC, 1)
    found, error = drain(two.outcomes(4, check_account=None))
    assert isinstance(error, BudgetExceededError)
    assert [o.sim_slots_consumed for o in found] == [2]
    assert len(two.brain.sims) == 2 and places(two, STD) == places(two, RC) == []


def test_each_account_closes_its_own_simulation(two: World) -> None:
    two.brain.fails = {2: {"status": "FAIL", "message": "no"}}
    list(two.outcomes(1, check_account=None))
    rows = two.mirror._payloads("WQ_SIM_FINISHED")
    closed = {(p["account"], p["location"]): p["alpha_id"] for _, p in rows}
    assert closed == {(STD, f"{SIM}/1"): "A1", (RC, f"{SIM}/2"): None}


@pytest.mark.parametrize("kind", [BudgetExceededError, BrainBusyError])
def test_the_error_of_the_second_account_keeps_its_type(
    two: World, monkeypatch: pytest.MonkeyPatch, kind: type[Exception]
) -> None:
    real = two.runner._send

    def send(task: Any, client: Any, slots: Any) -> Any:
        if client.account_alias == RC:
            raise kind("nothing left")
        return (yield from real(task, client, slots))

    monkeypatch.setattr(two.runner, "_send", send)
    found, error = drain(two.outcomes(1, check_account=None))
    assert type(error) is kind and "nothing left" in str(error)
    assert found[0].sim_slots_consumed == 1 and places(two, STD) == []


# ------------------------------------------------------------------ 7: the reserve of evolve


def sent_at(world: World, sims: int, **options: Any) -> list[float]:
    start = world.clock.now
    evolve(world, **options).run(sims)
    return [at - start for at in world.brain.times("sent")]


@pytest.mark.parametrize(
    ("sims", "expected"),
    [(2, [0, 0]), (3, [0, 60, 60]), (4, [0, 0, 60, 60]), (5, [0, 0, 0, 60, 60])],
)
def test_the_last_simulations_run_together(world: World, sims: int, expected: list[int]) -> None:
    assert sent_at(world, sims) == expected


def test_a_second_pass_waits_for_what_the_first_test_frees(world: World) -> None:
    """Two passes at once and room for the test of one. The first test fails at once."""

    def sharpe(code: str) -> float:
        first_two = [s["regular"] for n, s in world.brain.sims.items() if n <= 2]
        if code in first_two:
            return 2.0
        return 0.1 if world.brain.sims[3]["regular"] == code else 2.0

    world.brain.sharpe = sharpe
    world.brain.duration = lambda number: {1: 60.0, 2: 61.0}.get(number, 60.0)
    world.runner = world.new_runner(max_parallel=2)
    engine = evolve(world)
    engine.run(5)
    verdicts = [t["robustness"]["verdict"] for t in engine.trials if "robustness" in t]
    assert verdicts == ["LONE_SPIKE", "PASSED"]


def test_every_testable_pass_is_tested(world: World) -> None:
    world.brain.sharpe = lambda _: 2.0
    engine = evolve(world, templates=TEMPLATES[:1], policy=evolve_policy())
    engine.run(3)
    assert [t["robustness"]["verdict"] for t in engine.trials] == ["PASSED"]


# ------------------------------------------------------------------ 10, 11: a lost page, a lost session


def test_a_simulation_that_brain_does_not_know_ends_early(world: World) -> None:
    answer = world.brain.answer

    def missing(method: str, path: str, sent: Any) -> Any:
        if method == "GET" and path == f"{SIM}/1":
            return 404, None, {}
        return answer(method, path, sent)

    world.brain.answer = missing  # type: ignore[method-assign]
    (outcome,) = list(world.outcomes(1))
    assert "404" in outcome.tier1_metrics["error"] and world.clock.now < 200
    assert world.brain.cancelled == [] and places(world) == [f"{SIM}/1"]


def test_a_session_lost_with_the_metrics_writes_no_verdict(world: World) -> None:
    answer = world.brain.answer

    def lost(method: str, path: str, sent: Any) -> Any:
        return (401, None, {}) if path == "/alphas/A1" else answer(method, path, sent)

    world.brain.answer = lost  # type: ignore[method-assign]
    found, error = drain(world.outcomes(1))
    assert "Session expired" in str(error) and found[0].tier2_result is None
    assert world.ledger.query_events(table="wq_checks") == []
    assert places(world) == [f"{SIM}/1"]
