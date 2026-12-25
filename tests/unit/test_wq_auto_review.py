"""The findings of the cross-family review on commit 968d930, by number."""

from __future__ import annotations

import json
import signal
from pathlib import Path
from typing import Any

import pytest

from adapters.genomic_wqb.headless_runner import WQSimOutcome
from core.contracts import WQLifecycleState
from silos.worldquant.sim_settings import DEFAULT_SETTINGS
from tests.unit import test_wq_live_transport, test_wq_parallel
from tests.unit.test_wq_cli_and_vault_cli import _args, _json_file, _output, baseline_args, wqb_root
from tests.unit.test_wq_cli_and_vault_cli import zone_c, zone_root
from tests.unit.test_wq_live_transport import ALPHA, CHECK, CORRELATION, EXISTING, SIM, Wire
from tests.unit.test_wq_live_transport import _ledger_events, _pending
from tests.unit.test_wq_parallel import RC, STD, World, drain, spec
from tests.unit.test_wq_parallel_review import CODE, GRID, charged, left_open, places
from tests.unit.test_wq_settings import OPEN_CATALOG, _catalog_file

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
