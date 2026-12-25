"""The findings of the second cross-family review, on commit 3860fb1, by number."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest
import requests

from adapters.genomic_wqb import headless_runner
from adapters.genomic_wqb.headless_runner import WQCandidateSpec
from core.contracts import WQLifecycleState
from silos.worldquant.check_response import read_check_response
from silos.worldquant.sim_settings import DEFAULT_SETTINGS, complete_settings
from tests.unit import test_wq_live_transport, test_wq_parallel
from tests.unit.test_wq_auto_review import checked, correlate, passing, posts, reported
from tests.unit.test_wq_cli_and_vault_cli import baseline_args, wqb_root, zone_c, zone_root
from tests.unit.test_wq_live_transport import CHECK, SIM, Wire
from tests.unit.test_wq_parallel import RC, World, spec
from tests.unit.test_wq_parallel_review import CODE, GRID, charged, left_open, places

__all__ = ["baseline_args", "passing", "wqb_root", "zone_c", "zone_root"]  # fixtures
world = test_wq_parallel.world
wire = test_wq_live_transport.wire
clock = test_wq_live_transport.clock
S = WQLifecycleState
SENT = spec(1).expression


def judged(world: World, code: str = SENT, **settings: Any) -> Any:
    sent = WQCandidateSpec(code, GRID | settings, None, "f", "test")
    (outcome,) = list(world.runner.iter_batch([sent], campaign_id="c", check_account=RC))
    return outcome.tier2_result


# ------------------------------------------------------------------ 1, 2: identity in /check

CONFLICTS: list[dict[str, Any]] = [
    {"id": "B2"},
    {"id": None},
    {"alpha_id": "B2"},
    {"alphaId": "B2"},
    {"id": "A1", "alpha_id": "B2"},
    {"alpha": "B2"},
    {"alpha": {"id": "B2"}},
    {"type": "SUPER"},
    {"type": None},
    {"alpha_type": "SUPER"},
    {"alphaType": "SUPER"},
    {"combo": {"code": "combo_a(alpha)"}},
    {"regular": "rank(close)"},
    {"regular": {"code": "rank(close)"}},
    {"regular": {"code": None}},
    {"code": "rank(close)"},
    {"alpha": {"regular": {"code": "rank(close)"}}},
    {"settings": {"nan_handling": "ON"}},
    {"settings": {"nanHandling": "OFF", "nan_handling": "ON"}},
    {"settings": {"unit_handling": "OTHER"}},
    {"settings": {"NanHandling": "ON"}},
    {"settings": {"Region": "EUR"}},
    {"settings": {"decay": 1}},
    {"settings": {"decay": 0.5}},
    {"settings": {"decay": False}},
    {"settings": {"delay": True}},
    {"settings": {"truncation": "0.08"}},
    {"settings": {"language": "PYTHON"}},
    {"settings": {"instrumentType": "CRYPTO"}},
    {"nan_handling": "ON"},
]


@pytest.mark.parametrize("extra", CONFLICTS, ids=str)
def test_a_conflict_counts_in_every_envelope(extra: dict[str, Any]) -> None:
    checks = {"checks": [{"name": "LOW_SHARPE", "result": "PASS"}]}
    for body in (checks | extra, {"is": checks | extra}, {"is": checks, "alpha": extra}):
        assert read_check_response(body, "A1", DEFAULT_SETTINGS, SENT).problems
    assert not read_check_response({"is": checks}, "A1", DEFAULT_SETTINGS, SENT).problems


@pytest.mark.parametrize("extra", CONFLICTS, ids=str)
def test_whatever_check_says_about_the_alpha_must_agree(
    passing: World, extra: dict[str, Any]
) -> None:
    answer = passing.brain.answer
    checked(passing, **extra)
    result = judged(passing)
    assert result.lifecycle_state is S.CHECK_UNVERIFIED
    assert result.check_snapshot.source == "UNVERIFIED"
    # The simulation is paid for. Once the answer is right, recover gives the verdict.
    assert places(passing) == [f"{SIM}/1"]
    (row,) = passing.runner.recover(RC)
    assert row["status"] == "INCOMPLETE" and places(passing) == [f"{SIM}/1"]
    passing.brain.answer = answer  # type: ignore[method-assign]
    (row,) = passing.runner.recover(RC)
    assert row["lifecycle_state"] == "SUBMITTABLE" and places(passing) == []


def test_a_check_that_repeats_the_same_alpha_passes(passing: World) -> None:
    same = {**DEFAULT_SETTINGS, "delay": 1.0, "decay": 0.0, "nan_handling": "OFF"}
    checked(
        passing,
        id="A1",
        type="REGULAR",
        regular={"code": f" {SENT} ", "operatorCount": 2},
        combo=None,
        settings=same | {"language": "FASTEXPR", "instrumentType": "EQUITY"},
    )
    result = judged(passing)
    assert result.lifecycle_state is S.SUBMITTABLE and places(passing) == []
    assert type(result.check_snapshot.delay) is int


@pytest.mark.parametrize(
    "extra",
    [
        {"status": "PENDING"},
        {"status": "RUNNING"},
        {"source": "CACHE"},
        {"is_summary_fallback": True},
        {"is": {"checks": []}},
        {"is": {}},
        {"is": {"checks": [{"name": "LOW_SHARPE", "result": "ERROR"}]}},
        {"is": {"checks": [{"name": "LOW_SHARPE", "result": "PASS"}]}},  # others are missing
        {"required_checks": ["NEW"]},
    ],
    ids=str,
)
def test_only_a_final_verdict_closes_a_simulation(passing: World, extra: dict[str, Any]) -> None:
    answer = passing.brain.answer
    checked(passing, **extra)
    assert judged(passing).lifecycle_state is S.CHECK_UNVERIFIED
    assert places(passing) == [f"{SIM}/1"]
    passing.brain.answer = answer  # type: ignore[method-assign]
    (row,) = passing.runner.recover(RC)
    assert row["lifecycle_state"] == "SUBMITTABLE" and places(passing) == []


def test_an_official_failure_is_final(world: World) -> None:
    assert judged(world).lifecycle_state is S.CHECKS_FAIL and places(world) == []


# ------------------------------------------------------------------ 3: the same expression

SAME = [
    ("rank(multiply(returns, 0.50))", "rank(multiply(returns, 0.5))"),
    ("rank(returns*.5)", "rank(returns * 0.5)"),
    ("rank(returns*5.)", "rank(returns*5)"),
    ("rank(returns*5e-1)", "rank(returns*0.5)"),
    ("rank(returns*1E3)", "rank(returns*1000.0)"),
    ("rank(returns*007)", "rank(returns*7)"),
    ("rank ( -returns )", "rank(- returns)"),
    ("rank(\n\treturns)", "rank(returns)"),
    ("(rank((returns)))", "rank(returns)"),
    ("rank((returns+close))", "rank(returns+close)"),
    ("rank(returns*(2))", "rank(returns*2)"),
    ("add(close, 0, filter = true)", "add(close,0.0,filter=true)"),
]
OTHER = [
    ("rank(returns*0.5)", "rank(returns*0.50000000000000001)"),
    ("rank(returns*9007199254740993)", "rank(returns*9007199254740992)"),
    ("rank(Returns)", "rank(returns)"),
    ("rank(returns 1)", "rank(returns1)"),
    ("rank(a b)", "rank(ab)"),
    ("rank(close < = 1)", "rank(close <= 1)"),
    ("rank(close-(open-low))", "rank(close-open-low)"),
    ("rank((close-open)*2)", "rank(close-open*2)"),
    ("rank(-(close^2))", "rank(-close^2)"),
    ("f((a,b))", "f(a,b)"),
    ("rank(returns)", "rank(-returns)"),
    ("rank(returns)", "rank(+returns)"),
    ("add(a,b,filter=true)", "add(a,b,filter=True)"),
    ("bucket(a, range='0.10,1')", "bucket(a, range='0.1,1')"),
    ("rank(x.50)", "rank(x.5)"),
    ("add(a,b)", "add(b,a)"),
]


@pytest.mark.parametrize(("sent", "back"), SAME)
def test_formatting_alone_is_the_same_alpha(passing: World, sent: str, back: str) -> None:
    reported(passing, regular={"code": back})
    assert judged(passing, sent).lifecycle_state is S.SUBMITTABLE and places(passing) == []


@pytest.mark.parametrize(("sent", "back"), OTHER)
def test_another_expression_is_another_alpha(passing: World, sent: str, back: str) -> None:
    reported(passing, regular={"code": back})
    assert judged(passing, sent).lifecycle_state is S.CHECK_UNVERIFIED
    assert places(passing) == [f"{SIM}/1"]


@pytest.mark.parametrize("name", ["delay", "decay"])
def test_an_integral_number_is_an_integer_in_every_answer(passing: World, name: str) -> None:
    whole = {**DEFAULT_SETTINGS, name: float(DEFAULT_SETTINGS[name])}
    reported(passing, settings=whole)
    checked(passing, settings=whole)
    left_open(passing, CODE, dict(DEFAULT_SETTINGS))
    (row,) = passing.runner.recover(RC)
    assert row["lifecycle_state"] == "SUBMITTABLE" and places(passing) == []
    assert not read_check_response({"checks": {"X": "PASS"}, "delay": 1.0}, "A1", GRID).problems


# ------------------------------------------------------------------ 4: one form of settings


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"truncation": 0.0}, {"truncation": -0.0}),
        ({"truncation": 0.0}, {"truncation": "-0"}),
        ({"truncation": 0}, {"truncation": -1e-999}),
        ({"truncation": 0.08}, {"truncation": "0.080"}),
        ({"truncation": 0.08}, {}),
        ({"decay": 4}, {"decay": 4.0}),
        ({"decay": 4}, {"decay": "4"}),
        ({"nanHandling": "ON"}, {"nan_handling": "ON"}),
    ],
    ids=str,
)
def test_one_alpha_has_one_key(world: World, first: Any, second: Any) -> None:
    keys = {
        world.runner.lint_and_canonicalize(WQCandidateSpec(CODE, GRID | own, None, "f", "t"))[2]
        for own in (first, second)
    }
    assert len(keys) == 1
    texts = {str(complete_settings(GRID | own)) for own in (first, second)}
    assert len(texts) == 1


@pytest.mark.parametrize(
    "again",
    [
        ["--setting=truncation=-0.0"],
        ["--setting=truncation=0"],
        ["--expression=rank( ts_mean(close, 5.0) )"],
    ],
)
def test_a_lost_simulation_is_not_repeated_in_another_spelling(
    wire: Wire, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], again: Any
) -> None:
    from silos.worldquant import cli

    monkeypatch.setattr(cli, "refusal", lambda *_, **__: None)
    wire.login(capsys)
    command = [*CHECK, "--expression=rank(ts_mean(close,5))"]
    first = ["--setting=truncation=0.0"] if "truncation" in again[0] else []
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 0)
    assert wire.run([*command, *first]) == 1 and posts(wire) == 1
    capsys.readouterr()
    assert wire.run([*command, *again]) == 1 and posts(wire) == 1
    assert "Not sent again" in capsys.readouterr().err


# ------------------------------------------------------------------ 5: older evaluations


def older(world: World) -> None:
    """The evaluation as versions before the identity check recorded it."""
    record = world.mirror.record_evaluation

    def without_mark(result: Any, **kwargs: Any) -> str:
        result.report_summary.pop("identity_check", None)
        return record(result, **kwargs)

    world.mirror.record_evaluation = without_mark  # type: ignore[method-assign]
    assert correlate(world, "A1").lifecycle_state is S.SUBMITTABLE
    world.mirror.record_evaluation = record  # type: ignore[method-assign]


@pytest.mark.parametrize("code", [CODE, "rank(close)"])
def test_an_older_evaluation_closes_nothing(passing: World, code: str) -> None:
    left_open(passing, CODE, dict(DEFAULT_SETTINGS))
    passing.brain.sims[1]["seen"] = 0.0
    older(passing)
    reported(passing, regular={"code": code})
    (row,) = passing.runner.recover(RC)
    if code == CODE:  # read again, and only then closed
        assert row["status"] == "JUDGED" and places(passing) == []
    else:
        assert row["status"] == "NOT_READABLE" and places(passing) == [f"{SIM}/1"]


# ------------------------------------------------------------------ 6: a killed process


# The guard of tests/conftest.py does not reach a child, so this runs before its script.
_NO_NETWORK = """
import socket
def refuse(*args, **kwargs):
    raise OSError("a test process tried to reach the network")
socket.getaddrinfo = socket.socket.connect = socket.socket.connect_ex = refuse
"""


def killed(script: str, folder: Path) -> None:
    """Run the script until it creates the file ``sent``, then kill it as Task Manager does."""
    child = subprocess.Popen(
        [sys.executable, "-c", _NO_NETWORK + textwrap.dedent(script), str(folder)],
        cwd=Path(__file__).parents[2],
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    until = time.monotonic() + 60
    while not (folder / "sent").exists():
        assert child.poll() is None, child.communicate()[1]
        assert time.monotonic() < until
        time.sleep(0.05)
    child.kill()
    child.communicate()


@pytest.mark.parametrize("at", ["POST", "ledger"])
def test_a_killed_process_leaves_a_simulation_that_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: str
) -> None:
    folder = tmp_path / "w"
    folder.mkdir()
    killed(
        f"""
        import sys, time
        from pathlib import Path
        from tests.unit import test_wq_parallel as t
        folder = Path(sys.argv[1])
        t.requests.adapters.HTTPAdapter.send = lambda _, r, **k: world.brain.send(r)  # no network
        world = t.World(folder, t.Clock())
        def hang(*args, **kwargs):
            (folder / "sent").touch()
            time.sleep(120)
        answer = world.brain.answer
        if {at!r} == "POST":
            world.brain.answer = lambda *a: answer(*a) and hang()
        else:
            world.mirror.record_simulation = hang
        list(world.outcomes(1))
        """,
        folder,
    )
    (folder / "wqb").rename(folder / "before")  # World writes its own copy of these files
    clock = test_wq_parallel.Clock()
    monkeypatch.setattr(headless_runner, "time", clock)
    world = World(folder, clock)
    monkeypatch.setattr(
        requests.adapters.HTTPAdapter, "send", lambda _, r, **k: world.brain.send(r)
    )
    assert world.mirror.simulations_today(RC) == 1 == charged(world)
    (outcome,) = list(world.outcomes(1))
    # evolve.py reads this text to know that the place of the simulation is not free again.
    assert headless_runner._UNKNOWN in outcome.tier1_metrics["error"] and world.brain.sims == {}
    # Another process could still be sending it, so it stays open for some minutes.
    (row,) = world.runner.recover(RC)
    assert row["status"] == "UNKNOWN" and row["expression"] == SENT and len(places(world)) == 1
    assert charged(world) == 1
    monkeypatch.setattr(headless_runner, "_SENDING_MAX_SEC", 0.0)
    (row,) = world.runner.recover(RC)
    assert row["status"] == "UNKNOWN" and places(world) == []
    assert world.mirror.simulations_today(RC) == 1 == charged(world)
    (reservation,) = {row["reservation_id"] for row in reservations(folder)}
    assert world.budget.reservation_status(reservation) == "SETTLED"


def reservations(folder: Path) -> list[dict[str, Any]]:
    import sqlite3

    with sqlite3.connect(folder / "budget.sqlite") as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT reservation_id FROM reservation_ledger")]


def test_a_refused_simulation_leaves_nothing_open(world: World) -> None:
    world.brain.capacity = 0
    answer, tries = world.brain.answer, [0]

    def later(method: str, path: str, sent: Any) -> Any:
        if method == "POST":
            tries[0] += 1
            world.brain.capacity = 3 if tries[0] > 2 else 0
        return answer(method, path, sent)

    world.brain.answer = later  # type: ignore[method-assign]
    assert judged(world).lifecycle_state is S.CHECKS_FAIL and tries[0] == 3
    assert world.mirror.simulations_today(RC) == 1 == charged(world)
    assert len(world.mirror.simulations(RC)) == 1 and places(world) == []


def test_nothing_is_sent_without_the_intention_in_the_ledger(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(type(world.mirror), "record_sending", full, raising=False)
    with pytest.raises(OSError, match="disk full"):
        list(world.outcomes(1))
    assert world.brain.sims == {} and charged(world) == 0


# ------------------------------------------------------------------ 10: --collect-evidence


def test_collecting_evidence_is_only_for_an_unknown_grid(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.login(capsys)
    assert wire.run([*CHECK, "--collect-evidence"]) == 1 and posts(wire) == 0
    assert "--collect-evidence" in capsys.readouterr().err
