"""The findings of the cross-family review on commit 968d930, by number."""

from __future__ import annotations

import signal
from typing import Any

import pytest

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
    SIM,
)
from tests.unit.test_wq_parallel import RC, STD, World, drain
from tests.unit.test_wq_parallel_review import GRID, charged, places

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
