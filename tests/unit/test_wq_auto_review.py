"""The findings of the cross-family review on commit 968d930, by number."""

from __future__ import annotations

import json
import signal
from typing import Any

import pytest

from adapters.genomic_wqb.headless_runner import WQSimOutcome
from core.contracts import WQLifecycleState
from silos.worldquant.sim_settings import DEFAULT_SETTINGS
from tests.unit import test_wq_live_transport, test_wq_parallel
from tests.unit.test_wq_cli_and_vault_cli import (
    baseline_args,
    wqb_root,
    zone_c,
    zone_root,
)
from tests.unit.test_wq_live_transport import (
    CHECK,
    SIM,
    Wire,
)
from tests.unit.test_wq_parallel import RC, STD, World, drain
from tests.unit.test_wq_parallel_review import CODE, GRID, charged, left_open, places

__all__ = ["baseline_args", "wqb_root", "zone_c", "zone_root"]  # fixtures
world = test_wq_parallel.world
wire = test_wq_live_transport.wire
clock = test_wq_live_transport.clock
S = WQLifecycleState


@pytest.fixture
def passing(world: World) -> World:
    world.brain.sharpe = lambda _: 2.0
    return world


def reported(world: World, **changes: Any) -> None:
    """BRAIN describes the alpha otherwise than it was sent."""
    answer = world.brain.answer

    def changed(method: str, path: str, sent: Any) -> Any:
        code, body, headers = answer(method, path, sent)
        if method == "GET" and path.startswith("/alphas/") and path.count("/") == 2:
            body = {k: v for k, v in {**body, **changes}.items() if v is not ...}
        return code, body, headers

    world.brain.answer = changed  # type: ignore[method-assign]


def checked(world: World, **extra: Any) -> None:
    answer = world.brain.answer

    def changed(method: str, path: str, sent: Any) -> Any:
        code, body, headers = answer(method, path, sent)
        return code, {**body, **extra} if path.endswith("/check") else body, headers

    world.brain.answer = changed  # type: ignore[method-assign]


# ------------------------------------------------------------------ 1: an accepted simulation


@pytest.mark.parametrize("at", ["raised", "after the POST", "slot", "ledger", "ledger done"])
def test_an_interrupt_cannot_lose_an_accepted_simulation(
    world: World, monkeypatch: pytest.MonkeyPatch, at: str
) -> None:
    client = world.client.__mro__[2]
    owner, name = {
        "slot": (type(world.runner._slot_limit(RC)), "accepted"),
        "ledger": (type(world.mirror), "record_simulation"),
        "ledger done": (type(world.mirror), "record_simulation"),
    }.get(at, (client, "submit_simulation"))
    real = getattr(owner, name)

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        if at == "ledger":
            signal.raise_signal(signal.SIGINT)
        found = real(*args, **kwargs)
        if at == "raised":
            raise KeyboardInterrupt
        if at != "ledger":
            signal.raise_signal(signal.SIGINT)
        return found

    monkeypatch.setattr(owner, name, interrupted)
    before = signal.getsignal(signal.SIGINT)
    found, error = drain(world.outcomes(1))
    assert isinstance(error, KeyboardInterrupt) and len(world.brain.sims) == 1
    assert signal.getsignal(signal.SIGINT) is before
    assert places(world) == [f"{SIM}/1"]
    assert world.mirror.simulations_today(RC) == 1 == charged(world)
    assert found[0].sim_slots_consumed == 1 and found[0].tier1_metrics["unfinished"] is True


def test_a_stop_during_a_failing_post_stays_a_stop(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_: Any, **__: Any) -> None:
        signal.raise_signal(signal.SIGINT)
        raise test_wq_live_transport.requests.ConnectTimeout

    monkeypatch.setattr(test_wq_live_transport.requests.adapters.HTTPAdapter, "send", refused)
    found, error = drain(world.outcomes(2))
    assert isinstance(error, KeyboardInterrupt) and found == []
    assert world.mirror.simulations_today(RC) == 0 == charged(world)


def test_a_location_that_the_client_drops_is_still_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = world.client.__mro__[2]
    real = client.submit_simulation
    monkeypatch.setattr(client, "submit_simulation", lambda *a, **k: real(*a, **k) and None)
    (outcome,) = list(world.outcomes(1))
    assert outcome.tier1_alpha_id == "A1" and "error" not in outcome.tier1_metrics
    assert world.mirror.simulations_today(RC) == 1 == charged(world)


# ------------------------------------------------------------------ 2: a fresh verdict

OTHERS: list[dict[str, Any]] = [
    {"regular": {"code": "rank(close)"}},
    {"regular": ...},
    {"id": "Z9"},
    {"id": ...},
    {"type": "SUPER"},
    {"type": ...},
    {"settings": {**DEFAULT_SETTINGS, "decay": 12}},
    {"settings": GRID},
]


@pytest.mark.parametrize("sharpe", [2.0, 0.8])
@pytest.mark.parametrize("change", OTHERS)
def test_a_fresh_verdict_needs_the_alpha_that_was_sent(
    world: World, change: dict[str, Any], sharpe: float
) -> None:
    world.brain.sharpe = lambda _: sharpe
    reported(world, **change)
    (outcome,) = list(world.outcomes(1))
    result = outcome.tier2_result
    assert result is not None and result.lifecycle_state is S.CHECK_UNVERIFIED
    assert result.check_snapshot.source == "UNVERIFIED"
    assert places(world) == [f"{SIM}/1"]


def test_both_accounts_must_report_the_alpha_that_was_sent(passing: World) -> None:
    passing.router._accounts[RC] = test_wq_parallel.headless_runner.replace(
        passing.router._accounts[RC], tier1_sim_enabled=False
    )
    reported(passing, regular={"code": "rank(close)"})
    (outcome,) = list(passing.outcomes(1, check_account=None))
    assert outcome.sim_slots_consumed == 1 and outcome.tier2_result is None
    assert "expression" in outcome.tier1_metrics["error"]
    assert places(passing, STD) == [f"{SIM}/1"]


# ------------------------------------------------------------------ 3: correlation and recovery


def correlate(world: World, alpha_id: str) -> Any:
    return world.runner.check_existing(
        alpha_id, account=RC, settings=dict(GRID), campaign_id="wq_smoke"
    )[0]


@pytest.mark.parametrize("sharpe", [2.0, 0.8])
@pytest.mark.parametrize("change", [{"regular": ...}, {"settings": GRID}])
def test_correlation_gives_values_but_no_verdict_without_identity(
    world: World, change: dict[str, Any], sharpe: float
) -> None:
    world.brain.sharpe = lambda _: sharpe
    left_open(world, CODE, dict(DEFAULT_SETTINGS))
    world.brain.sims[1]["seen"] = 0.0
    reported(world, **change)
    result = correlate(world, "A1")
    assert result.lifecycle_state is S.CHECK_UNVERIFIED
    assert result.report_summary["identity_problems"]
    assert result.report_summary["self_corr"] == 0.2 and result.report_summary["check_details"]
    assert result.check_snapshot.sharpe == sharpe


def test_correlation_of_a_complete_alpha_is_final_with_every_setting(passing: World) -> None:
    left_open(passing, CODE, dict(DEFAULT_SETTINGS), decay=7)
    passing.brain.sims[1]["seen"] = 0.0
    result = correlate(passing, "A1")
    assert result.lifecycle_state is S.SUBMITTABLE
    assert result.check_snapshot.settings == DEFAULT_SETTINGS | {"decay": 7}


@pytest.mark.parametrize("change", [{"code": "rank(close)"}, {"decay": 9}, {}])
def test_an_earlier_verdict_closes_only_the_same_request(
    passing: World, change: dict[str, Any]
) -> None:
    left_open(passing, CODE, dict(DEFAULT_SETTINGS), **change)
    passing.brain.sims[1]["seen"] = 0.0
    assert correlate(passing, "A1").lifecycle_state is S.SUBMITTABLE
    (row,) = passing.runner.recover(RC)
    if change:
        assert row["status"] == "NOT_READABLE" and places(passing) == [f"{SIM}/1"]
    else:
        assert row["status"] == "ALREADY_RECORDED" and places(passing) == []


# ------------------------------------------------------------------ 4: settings in /check


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("name", list(DEFAULT_SETTINGS))
def test_settings_in_the_official_answer_must_agree(
    passing: World, name: str, nested: bool
) -> None:
    other = {**DEFAULT_SETTINGS, name: 12 if name == "decay" else "OTHER"}
    checked(passing, **({"alpha": {"settings": other}} if nested else {"settings": other}))
    (outcome,) = list(passing.outcomes(1))
    assert outcome.tier2_result is not None
    assert outcome.tier2_result.lifecycle_state is S.CHECK_UNVERIFIED


def test_the_same_settings_in_the_official_answer_change_nothing(passing: World) -> None:
    checked(passing, settings={**DEFAULT_SETTINGS, "truncation": 0.08, "language": "FASTEXPR"})
    (outcome,) = list(passing.outcomes(1))
    assert outcome.tier2_result is not None
    assert outcome.tier2_result.lifecycle_state is S.SUBMITTABLE


# ------------------------------------------------------------------ 5: a lost simulation


def posts(wire: Wire) -> int:
    return sum(r.method == "POST" and r.path_url == SIM for r in wire.sent)


def test_only_a_person_repeats_a_lost_check(wire: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 0)
    assert wire.run(CHECK) == 1
    shown = capsys.readouterr()
    lost = json.loads(shown.out)
    assert lost["sim_slots_consumed"] == 1 and lost["error_kind"] == "unknown"
    assert lost["locations"][0].startswith("unknown:") and "timed out" in shown.err
    assert wire.run(CHECK) == 1 and posts(wire) == 1
    shown = capsys.readouterr()
    assert "Not sent again" in shown.err and "--repeat-lost" in shown.err and not shown.out
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 400, {"detail": "no"})
    assert wire.run([*CHECK, "--repeat-lost"]) == 1 and posts(wire) == 2


def test_a_check_without_a_result_names_what_it_used(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 201, Location="/simulations/1")
    wire.add("GET", SIM + "/1", 401)
    wire.add("GET", SIM + "/1", 401)
    assert wire.run(CHECK) == 1
    shown = capsys.readouterr()
    output = json.loads(shown.out)
    assert output["locations"] == [f"{SIM}/1"] and output["unfinished"] is True
    assert output["sim_slots_consumed"] == 1 and "Session expired" in shown.err


# ------------------------------------------------------------------ 8: an expired session


def test_every_open_simulation_of_a_lost_session_is_unfinished(world: World) -> None:
    answer = world.brain.answer

    def third_is_refused(method: str, path: str, sent: Any) -> Any:
        if method == "GET" and path == f"{SIM}/3":
            return 401, None, {}
        return answer(method, path, sent)

    world.brain.answer = third_is_refused  # type: ignore[method-assign]
    found, error = drain(world.outcomes(3))
    assert "Session expired" in str(error)
    marked: list[WQSimOutcome] = [o for o in found if o.tier1_metrics.get("unfinished")]
    assert sorted(o.tier1_metrics["locations"][0] for o in marked) == places(world)
    assert len(marked) == 3


def test_a_simulation_that_only_recover_can_read_is_unfinished(world: World) -> None:
    reported(world, id="Z9")
    (outcome,) = list(world.outcomes(1))
    assert outcome.tier1_metrics["unfinished"] is True and places(world) == [f"{SIM}/1"]
