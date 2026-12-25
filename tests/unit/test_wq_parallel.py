"""Several simulations at once: a fake BRAIN with run times, slots and 429, and a fake clock."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import requests

from adapters.genomic_wqb import brain_reads, headless_runner
from adapters.genomic_wqb.headless_runner import (
    HeadlessGenomicRunner,
    WQCandidateSpec,
    WQSimOutcome,
    each_outcome,
)
from adapters.genomic_wqb.live_session import BrainSession
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade, make_nosubmit_client_class
from adapters.genomic_wqb.sim_slots import IDLE_WAIT_SEC, BrainBusyError, SlotLimit
from core.budget import BudgetManager
from core.contracts import WQLifecycleState, ZoneId
from core.exceptions import BudgetExceededError, PolicyViolationError
from core.paths import REPO_ROOT
from registry.ledger import AppendOnlyLedger
from silos.worldquant import cli
from silos.worldquant.account_router import AccountRoleError, WQAccountRouter
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from tests.unit.test_wq_evolve import CATALOG, GRID, POLICY, TEMPLATES, EvolveEngine, policy
from tests.wq_official import correlation_body, with_required_checks

RC = "wq_rc_main"
STD = "wq_std_worker_1"
SIM = "/simulations"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.on_sleep: Callable[[], None] = lambda: None

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert 0 < seconds < math.inf
        self.now += seconds
        self.on_sleep()


class FakeBrain:
    """Answers HTTP requests. A simulation holds a slot until its run time is over."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.capacity = 3
        self.duration: Callable[[int], float] = lambda number: 60.0
        self.log: list[tuple[str, int, float]] = []  # sent, refused, seen (finished), checked
        self.sims: dict[int, dict[str, Any]] = {}
        self.cancelled: list[int] = []
        self.retry_after: str | None = None  # of a 429
        self.correlation_wait = 0.0  # after a simulation is seen finished
        self.dead = False
        self.fails: dict[int, dict[str, Any]] = {}
        self.sharpe: Callable[[str], float] = lambda expression: 0.8

    def running(self) -> list[int]:
        return [n for n, sim in self.sims.items() if sim["ends"] > self.clock.now]

    def send(self, request: requests.PreparedRequest, **_: Any) -> requests.Response:
        code, body, headers = self.answer(
            request.method or "", request.path_url, request.body or "{}"
        )
        response = requests.Response()
        response.status_code, response.request, response.url = code, request, request.url or ""
        response.headers.update(headers)
        response._content = json.dumps(body).encode()
        return response

    def answer(self, method: str, path: str, sent: Any) -> tuple[int, Any, dict[str, str]]:
        if self.dead:
            return 401, None, {}
        parts = path.strip("/").split("/")
        if method == "POST":
            assert path == SIM
            if len(self.running()) >= self.capacity:
                self.log.append(("refused", len(self.sims) + 1, self.clock.now))
                return 429, None, {"Retry-After": self.retry_after} if self.retry_after else {}
            number = len(self.sims) + 1
            ends = self.clock.now + self.duration(number)
            self.sims[number] = {**json.loads(sent), "ends": ends}
            self.log.append(("sent", number, self.clock.now))
            return 201, None, {"Location": f"{SIM}/{number}"}
        number = int(parts[1].lstrip("A"))
        sim = self.sims[number]
        if method == "DELETE":
            self.cancelled.append(number)
            sim["ends"] = self.clock.now
            return 204, None, {}
        if parts[0] == "simulations":
            if sim["ends"] > self.clock.now:
                return 200, {"progress": 0.5}, {"Retry-After": "5"}
            if "seen" not in sim:
                sim["seen"] = self.clock.now
                self.log.append(("seen", number, self.clock.now))
            return 200, self.fails.get(number) or {"status": "COMPLETE", "alpha": f"A{number}"}, {}
        if "correlations" in parts:
            if self.clock.now < sim["seen"] + self.correlation_wait:
                return 200, {}, {"Retry-After": "10"}
            return 200, correlation_body(0.2) if parts[-1] == "self" else {"max": 0.3}, {}
        sharpe = self.sharpe(sim["regular"])
        result = {"name": "LOW_SHARPE", "result": "PASS" if sharpe >= 1.58 else "FAIL"}
        if parts[-1] == "check":
            self.log.append(("checked", number, self.clock.now))
            return 200, {"is": with_required_checks({"checks": [result]})}, {}
        metrics = {"sharpe": sharpe, "fitness": 1.0, "returns": 0.1, "drawdown": 0.1}
        return (
            200,
            {
                "id": parts[1],
                "type": "REGULAR",
                "settings": sim["settings"],
                "regular": {"code": sim["regular"]},
                "is": {**metrics, "turnover": 0.3, "checks": []},
            },
            {},
        )

    def times(self, kind: str) -> list[float]:
        return [at for what, _, at in self.log if what == kind]


def client_type() -> type:
    """The parts of the pinned client that a simulation uses, over a real BrainSession."""

    class Client:
        def __init__(self, email: str, password: str, session: Any, session_file: Any) -> None:
            self.session = session

        def submit_simulation(
            self, code: str, settings: Any, _retry_auth: bool = False, _retry_net: bool = False
        ) -> Any:
            body = {"type": "REGULAR", "settings": settings, "regular": code}
            try:
                response = self.session.post(f"https://api.worldquantbrain.com{SIM}", json=body)
            except Exception:  # noqa: BLE001  as the pinned client
                return None
            if response.status_code == 429:
                return "RATE_LIMITED"
            return response.headers.get("Location")

        def get_json(self, path: str, deadline_s: float = 0) -> Any:
            response = self.session.get(f"https://api.worldquantbrain.com{path}")
            return response.json() if response.ok else None

        def cancel(self, url: str) -> None:
            self.session.delete(url)

        def harvest_alpha(self, alpha_id: str) -> Any:
            data = self.get_json(f"/alphas/{alpha_id}")
            return data and {"metrics": data["is"], "is_status": {}}

        def _load_session(self) -> bool:
            return True

    stub = ModuleType("fake_wqb_api")
    stub.WqbApiClient = Client  # type: ignore[attr-defined]
    return make_nosubmit_client_class(stub)


class World:
    def __init__(self, tmp_path: Path, clock: Clock) -> None:
        self.clock, self.brain = clock, FakeBrain(clock)
        server = tmp_path / "wqb" / "server"
        server.mkdir(parents=True)
        (server / "alpha_lint.py").write_text("def validate_alpha(e): return []\n", "utf-8")
        (server / "research_v2.py").write_text(
            "def canonicalize(e, s, d): return {'canonical_key': e}\n", "utf-8"
        )
        self.root = tmp_path / "wqb"
        defaults = REPO_ROOT / "policies" / "budget_defaults.yaml"
        self.budget = BudgetManager(tmp_path / "budget.sqlite", defaults)
        self.ledger = AppendOnlyLedger(tmp_path / "ledger.sqlite", ZoneId.ZONE_C)
        self.ledger.initialize()
        self.mirror = WQZoneCLedgerMirror(self.ledger)
        self.router = WQAccountRouter(REPO_ROOT / "policies" / "wq_accounts.yaml", self.budget)
        self.client = client_type()
        self.runner = self.new_runner()

    def new_runner(self, **options: Any) -> HeadlessGenomicRunner:
        def connect(alias: str) -> SafeWqbSessionFacade:
            client = self.client("x", "y", BrainSession(login=False), False)
            return SafeWqbSessionFacade(client, alias, self.router.get_account(alias).role)

        options = {"wqb_root": self.root, "refuse_settings": lambda _: None} | options
        return HeadlessGenomicRunner(self.router, connect, self.budget, self.mirror, **options)

    def outcomes(self, count: int, **options: Any) -> Any:
        options = {"campaign_id": "c", "check_account": RC} | options
        return self.runner.iter_batch([spec(n) for n in range(1, count + 1)], **options)

    def slots_charged(self) -> int:
        rows = self.ledger.query_events(filters={"event_type": "WQ_SIM_ACCEPTED"})
        return len(rows)


def spec(number: int) -> WQCandidateSpec:
    return WQCandidateSpec(f"rank(ts_mean(close, {number}))", dict(GRID), None, "f", "test")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    clock = Clock()
    for module in (brain_reads, headless_runner):
        monkeypatch.setattr(module, "time", clock)
    connect = sqlite3.connect

    def without_flush(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = connect(*args, **kwargs)
        connection.execute("PRAGMA synchronous=OFF")  # a test database need not survive a crash
        return connection

    monkeypatch.setattr(sqlite3, "connect", without_flush)
    world = World(tmp_path, clock)
    monkeypatch.setattr(
        requests.adapters.HTTPAdapter, "send", lambda _, r, **k: world.brain.send(r)
    )
    return world


def ids(outcomes: list[WQSimOutcome]) -> list[str | None]:
    return [outcome.tier1_alpha_id for outcome in outcomes]


def drain(generator: Iterator[WQSimOutcome]) -> tuple[list[WQSimOutcome], BaseException | None]:
    found: list[WQSimOutcome] = []
    try:
        for outcome in generator:
            found.append(outcome)  # noqa: PERF402  the error comes after some results
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001
        return found, exc
    return found, None


# ------------------------------------------------------------------ slots


def test_the_policy_allows_three_and_the_option_only_lowers_it(world: World) -> None:
    assert world.router.get_account(RC).max_concurrent_sims == 3
    assert world.router.get_account(STD).max_concurrent_sims == 1
    assert world.new_runner(max_parallel=2)._slot_limit(RC).ceiling == 2
    assert world.new_runner(max_parallel=9)._slot_limit(RC).ceiling == 3


def test_limit_falls_with_refusals_and_rises_again() -> None:
    slots = SlotLimit(3)
    for _ in range(3):
        assert slots.wait(0) == 0
        slots.accepted()
    assert slots.wait(0) == math.inf
    slots.released()
    slots.refused(10, None)  # BRAIN takes only two now
    assert (slots.limit, slots.wait(10), slots.wait(15)) == (2, 5, 0)
    slots.released()
    assert slots.wait(10) == 0  # a freed slot is used without waiting
    slots.refused(10, 40)
    assert (slots.limit, slots.wait(10)) == (1, 40)
    slots.accepted()
    assert slots.limit == 2


def test_a_freed_slot_is_used_at_once_and_results_come_as_they_finish(world: World) -> None:
    world.brain.duration = {1: 300.0, 2: 30.0, 3: 90.0, 4: 30.0, 5: 30.0}.__getitem__
    found = list(world.outcomes(5))
    assert ids(found) == ["A2", "A4", "A3", "A5", "A1"]
    assert world.brain.times("sent")[:3] == [0, 0, 0]
    assert world.brain.times("sent")[3:] == [30, 60]  # not after the slowest of the first three
    assert world.clock.now == 300  # one after the other would take 480
    assert all(o.tier2_result and o.sim_slots_consumed == 1 for o in found)
    assert "refused" not in {kind for kind, _, _ in world.brain.log}


def test_run_batch_keeps_the_order_of_the_candidates(world: World) -> None:
    world.brain.duration = lambda number: 100.0 - 30 * number
    specs = [spec(n) for n in (1, 2, 3)]
    found = world.runner.run_batch(specs, campaign_id="c", check_account=RC)
    assert [outcome.candidate for outcome in found] == specs


def test_slow_reads_of_one_alpha_do_not_hold_up_the_others(world: World) -> None:
    world.brain.correlation_wait = 100.0
    found = list(world.outcomes(6))
    # The next three start when a slot is free, long before the first verdict.
    assert world.brain.times("sent") == [0, 0, 0, 60, 60, 60]
    assert min(world.brain.times("checked")) >= 160
    assert {o.tier2_result.lifecycle_state for o in found if o.tier2_result} == {
        WQLifecycleState.CHECKS_FAIL
    }


def test_a_refusal_keeps_the_candidate_and_costs_nothing(world: World) -> None:
    world.brain.capacity = 2
    found = list(world.outcomes(4))
    assert len(found) == 4 and all("error" not in o.tier1_metrics for o in found)
    assert [s["regular"] for s in world.brain.sims.values()] == [spec(n).expression for n in (1, 2, 3, 4)]  # fmt: skip
    assert "refused" in {kind for kind, _, _ in world.brain.log}
    assert world.slots_charged() == 4
    used = [s.usage_pct for s in world.budget.get_throttle_status() if s.resource_kind == "WQ_SIM"]
    fresh = world.budget._sim_limit
    assert used == [pytest.approx(4 / fresh * 100)]


def test_the_working_limit_follows_brain_down_and_up(world: World) -> None:
    changes = iter([(50.0, 2), (150.0, 1), (400.0, 3)])
    upcoming = [next(changes)]

    def change() -> None:
        while upcoming and world.clock.now >= upcoming[0][0]:
            world.brain.capacity = upcoming.pop()[1]
            upcoming.extend([c] if (c := next(changes, None)) else [])

    world.clock.on_sleep = change
    limits: list[tuple[float, int]] = []
    for _ in world.outcomes(14):
        limits.append((world.clock.now, world.runner._slots[RC].limit))
    assert {1, 2, 3} <= {limit for _, limit in limits}
    low = next(i for i, (_, limit) in enumerate(limits) if limit == 1)
    assert limits[-1][1] == 3 or max(limit for _, limit in limits[low:]) == 3
    assert len(limits) == 14 and world.slots_charged() == 14


@pytest.mark.parametrize("retry_after", [None, "400"])
def test_brain_that_stays_busy_ends_the_run_with_a_reason(
    world: World, retry_after: str | None
) -> None:
    world.brain.capacity, world.brain.retry_after = 0, retry_after
    found, error = drain(world.outcomes(3))
    assert found == [] and isinstance(error, BrainBusyError)
    assert "browser" in str(error) and world.clock.now <= IDLE_WAIT_SEC
    assert world.clock.now > IDLE_WAIT_SEC - 401
    assert world.slots_charged() == 0


def test_browser_that_finishes_lets_the_run_go_on(world: World) -> None:
    world.brain.capacity = 0

    def change() -> None:
        world.brain.capacity = 3 if world.clock.now > 600 else 0

    world.clock.on_sleep = change
    assert len(list(world.outcomes(4))) == 4


# ------------------------------------------------------------------ guarantees


def test_every_simulation_is_recorded_before_its_first_poll(world: World) -> None:
    answer = world.brain.answer

    def checked(method: str, path: str, sent: Any) -> Any:
        if method == "GET" and path.startswith(SIM):
            known = {s.location for s in world.mirror.open_simulations(RC)}
            assert path in known
        return answer(method, path, sent)

    world.brain.answer = checked  # type: ignore[method-assign]
    list(world.outcomes(4))
    assert world.mirror.open_simulations(RC) == []


def test_one_failure_lets_the_running_simulations_finish(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.brain.duration = {1: 200.0, 2: 30.0, 3: 100.0}.__getitem__
    real = world.mirror.record_evaluation

    def broken(result: Any, **kwargs: Any) -> str:
        if result.alpha_id == "A2":
            raise OSError("disk full")
        return real(result, **kwargs)

    monkeypatch.setattr(world.mirror, "record_evaluation", broken)
    found, error = drain(world.outcomes(9))
    assert ids(found) == ["A2", "A3", "A1"]
    assert "disk full" in found[0].tier1_metrics["error"]
    assert found[0].tier1_metrics["locations"] == [f"{SIM}/2"]
    assert all(o.tier2_result and "error" not in o.tier1_metrics for o in found[1:])
    assert isinstance(error, PolicyViolationError) and "disk full" in str(error)
    assert len(world.brain.sims) == world.slots_charged() == 3  # nothing new was sent


@pytest.mark.parametrize("where", ["pause", "request", "consumer"])
def test_interrupt_returns_every_running_simulation(world: World, where: str) -> None:
    world.brain.duration = {1: 20.0, 2: 500.0, 3: 500.0, 4: 500.0}.__getitem__
    found: list[WQSimOutcome] = []

    def interrupt() -> None:
        if world.clock.now >= 40:
            raise KeyboardInterrupt

    def handle(outcome: WQSimOutcome) -> None:
        found.append(outcome)
        if where == "consumer" and len(found) == 1:
            raise KeyboardInterrupt

    if where == "pause":
        world.clock.on_sleep = interrupt
    elif where == "request":
        answer = world.brain.answer

        def checked(method: str, path: str, sent: Any) -> Any:
            interrupt()
            return answer(method, path, sent)

        world.brain.answer = checked  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt) as caught:
        each_outcome(world.outcomes(9), handle)
    lost = found[1:]
    assert found[0].tier1_alpha_id == "A1"
    places = sorted(o.tier1_metrics["locations"][0] for o in lost)
    assert places == [f"{SIM}/{n}" for n in sorted(world.brain.sims) if n > 1]
    assert len(places) >= 2 and all(o.sim_slots_consumed == 1 for o in lost)
    assert all(any(place in note for note in caught.value.__notes__) for place in places)
    assert {s.location for s in world.mirror.open_simulations(RC)} == set(places)
    assert world.brain.cancelled == []


def test_a_lost_session_starts_nothing_and_names_every_location(world: World) -> None:
    world.clock.on_sleep = lambda: setattr(world.brain, "dead", world.clock.now >= 20)
    found, error = drain(world.outcomes(9))
    assert [o.tier1_metrics["locations"] for o in found] == [[f"{SIM}/{n}"] for n in (1, 2, 3)]
    assert "Session expired" in str(error)
    assert all(f"{SIM}/{n}" in str(error) for n in (1, 2, 3))
    assert len(world.brain.sims) == 3 and world.brain.cancelled == []
    assert len(world.mirror.open_simulations(RC)) == 3


def test_a_simulation_without_an_end_gives_its_slot_back(world: World) -> None:
    world.brain.duration = lambda number: math.inf if number == 2 else 60.0
    found = list(world.outcomes(5))
    (stuck,) = [o for o in found if o.tier1_alpha_id is None]
    assert "TIMEOUT" in stuck.tier1_metrics["error"] and world.brain.cancelled == [2]
    assert len(found) == 5 and stuck is found[-1]


def test_quota_with_one_place_left_sends_one(world: World) -> None:
    quota = world.router.get_account(RC).daily_sim_quota
    world.router.read_usage_from(lambda a: quota - 1 + world.mirror.simulations_today(a))
    found, error = drain(world.outcomes(3))
    assert ids(found) == ["A1"] and found[0].tier2_result is not None
    assert isinstance(error, BudgetExceededError) and len(world.brain.sims) == 1


def test_the_same_alpha_is_not_simulated_twice_at_once(world: World) -> None:
    specs = [spec(1), spec(1), spec(2)]
    found = world.runner.run_batch(specs, campaign_id="c", check_account=RC)
    assert [o.cache_hit for o in found] == [False, True, False]
    assert found[1].tier2_result is None and len(world.brain.sims) == 2


def test_two_accounts_each_keep_their_own_limit(world: World) -> None:
    world.brain.sharpe = lambda _: 2.0
    world.router._accounts[RC] = headless_runner.replace(
        world.router._accounts[RC], tier1_sim_enabled=False
    )
    found, error = drain(world.outcomes(3, check_account=None))
    assert error is None and [o.sim_slots_consumed for o in found] == [2, 2, 2]
    assert {o.tier1_account for o in found} == {STD}
    assert world.runner._slots[STD].ceiling == 1


def test_recover_needs_an_account_with_official_checks(world: World) -> None:
    with pytest.raises(AccountRoleError):
        world.runner.recover(STD)


# ------------------------------------------------------------------ evolve


def evolve(world: World, **options: Any) -> EvolveEngine:
    recorded: list[dict[str, Any]] = []
    options = {
        "account": RC,
        "campaign_id": "test",
        "seed": 0,
        "policy": POLICY,
        "templates": TEMPLATES,
        "record": recorded.append,
    } | options
    engine = EvolveEngine(world.runner, CATALOG, **options)
    engine.recorded = recorded  # type: ignore[attr-defined]
    return engine


def durations(world: World) -> None:
    world.brain.duration = lambda number: 30.0 + 97 * number % 240


def test_evolve_proposes_while_others_run_and_says_what_it_knew(world: World) -> None:
    durations(world)
    engine = evolve(world)
    result = engine.run(24)
    trials = result["trials"]
    assert result["stop_reason"] == "SIMS_USED" and result["attempts"] == len(trials) == 24
    assert sorted(t["proposal"] for t in trials) == list(range(1, 25))
    assert [t["completion"] for t in trials] == list(range(1, 25))
    assert [t["proposal"] for t in trials] != sorted(t["proposal"] for t in trials)
    for trial in trials:
        known = trial["results_known_at_proposal"]
        assert known < trial["completion"] and trial["proposal"] - known <= 3 + 1
        for parent in trial["parents"]:  # a parent was finished when its child was proposed
            (row,) = [t for t in trials if t["id"] == parent]
            assert row["completion"] <= known
    assert any(t["parents"] for t in trials)
    recorded = engine.recorded  # type: ignore[attr-defined]
    keys = ("proposal", "results_known_at_proposal", "completion")
    assert [[r[k] for k in keys] for r in recorded] == [[t[k] for k in keys] for t in trials]


def test_running_candidates_count_for_similarity_and_shares(world: World) -> None:
    durations(world)
    engine = evolve(world)
    result = engine.run(30)
    assert len({t["expression"] for t in result["trials"]}) == 30
    cap = math.ceil(30 * POLICY.max_category_share)
    assert max(engine._category_trials.values()) <= cap
    assert max(engine._structure_trials.values()) <= cap


def test_a_pass_keeps_the_simulations_of_its_neighbours(world: World) -> None:
    world.brain.sharpe = lambda _: 2.0
    durations(world)
    engine = evolve(world, templates=TEMPLATES[:1])
    result = engine.run(3)
    (report,) = engine.reports
    assert report["robustness"]["verdict"] == "PASSED" and result["sim_slots_consumed"] == 3
    many = evolve(world)
    result = many.run(12)
    assert result["sim_slots_consumed"] <= 12 and many.reports
    for row in many.reports:
        assert len(row["robustness"]["neighbours"]) == 2


@pytest.mark.parametrize("failure", ["interrupt", "session", "record", "busy"])
def test_evolve_keeps_and_shows_what_was_paid_for(world: World, failure: str) -> None:
    world.brain.duration = {1: 30.0, 2: 500.0, 3: 500.0}.get  # type: ignore[assignment]
    if failure in ("interrupt", "session"):
        world.brain.duration = lambda number: 30.0 if number == 1 else 500.0

    def later() -> None:
        if world.clock.now >= 60 and failure == "interrupt":
            raise KeyboardInterrupt
        world.brain.dead = failure == "session" and world.clock.now >= 60

    world.clock.on_sleep = later
    records: list[dict[str, Any]] = []

    def record(trial: dict[str, Any]) -> None:
        records.append(trial)
        if failure == "record":
            raise OSError("disk full")

    if failure == "busy":
        world.brain.duration = lambda number: 30.0
        world.clock.on_sleep = lambda: setattr(
            world.brain, "capacity", 3 if world.clock.now < 20 else 0
        )
    elif failure == "record":
        world.brain.duration = lambda number: 30.0 if number == 1 else 90.0
    result = evolve(world, record=record).run(20)
    sent = len(world.brain.sims)
    assert result["sim_slots_consumed"] == len(result["trials"]) == sent == len(records)
    lost = [t for t in result["trials"] if t["error_kind"] == "lost"]
    if failure in ("interrupt", "session"):
        assert {t["locations"][0] for t in lost} == {f"{SIM}/{n}" for n in range(2, sent + 1)}
        assert sent == 4
    else:
        assert lost == [] and sent == 3
    text = {
        "interrupt": "KeyboardInterrupt",
        "session": "Session expired",
        "record": "disk full",
        "busy": "HTTP 429",
    }[failure]
    assert text in result["run_error"]
    assert result["stop_reason"] == ("BRAIN_BUSY" if failure == "busy" else "ERROR")


def test_evolve_stops_at_the_quota_with_every_result(world: World) -> None:
    quota = world.router.get_account(RC).daily_sim_quota
    world.router.read_usage_from(lambda a: quota - 4 + world.mirror.simulations_today(a))
    result = evolve(world).run(20)
    assert result["stop_reason"].startswith("BUDGET") and "run_error" not in result
    assert len(result["trials"]) == 4 and all(t["measured"] for t in result["trials"])


def test_more_slots_only_change_the_waiting(world: World) -> None:
    """One slot still works one after the other, so every result is known to the next proposal."""
    world.runner = world.new_runner(max_parallel=1)
    result = evolve(world, policy=policy()).run(8)
    assert [t["results_known_at_proposal"] for t in result["trials"]] == list(range(8))


@pytest.mark.parametrize("value", ["0", "4"])
def test_the_option_cannot_raise_the_policy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    args = cli.build_parser().parse_args(
        ["w05", "--live", "--campaign-id", "c", "--parallel", value]
    )
    with pytest.raises(ValueError, match="between 1 and 3"):
        cli._parallel(args)
