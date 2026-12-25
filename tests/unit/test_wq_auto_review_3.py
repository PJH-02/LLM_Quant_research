"""The findings of the third cross-family review, on commit 72a7805, by number."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from adapters.genomic_wqb import headless_runner
from adapters.genomic_wqb.brain_reads import BrainReadError, parse_correlation
from core.schemas import BudgetRequest
from silos.worldquant import cli, identity
from silos.worldquant.check_response import read_check_response
from silos.worldquant.evolve import EvolveEngine
from silos.worldquant.identity import same_expression
from silos.worldquant.sim_settings import DEFAULT_SETTINGS, settings_key
from tests.unit import test_wq_parallel
from tests.unit.test_wq_auto_review import correlate, passing
from tests.unit.test_wq_auto_review_2 import SENT, S, judged
from tests.unit.test_wq_evolve import POLICY, TEMPLATES
from tests.unit.test_wq_parallel import RC, World
from tests.unit.test_wq_parallel_review import CODE, SIM, charged, left_open, places
from tests.unit.test_wq_settings import OPEN_CATALOG, drafts
from tests.wq_official import correlation_body, with_required_checks

__all__ = ["passing"]  # fixture
world = test_wq_parallel.world
REAL = json.loads(
    (Path(__file__).parents[1] / "fixtures/wq/real_checks_usa_d1.json").read_text("utf-8")
)

# ------------------------------------------------------------------ 1: evidence in a check item

IN_ITEM: list[dict[str, Any]] = [
    {"alpha_id": "B2"},
    {"alphaId": "B2"},
    {"alphaId": None},
    {"alpha": "B2"},
    {"alpha": {"id": "B2"}},
    {"alpha": {"type": "SUPER"}},
    {"alphaType": "SUPER"},
    {"type": "SUPER"},
    {"code": "rank(close)"},
    {"expression": "rank(close)"},
    {"regular": "rank(close)"},
    {"regular": {"code": "rank(close)"}},
    {"regular": {"expression": "rank(close)"}},
    {"regular": {"Code": "rank(close)"}},
    {"regular": {"description": "rank(close)"}},
    {"regular": {}},
    {"combo": {"code": "combo_a(alpha)"}},
    {"settings": {"decay": 9}},
    {"settings": {"nan_handling": "ON"}},
    {"decay": 9},
    {"region": "EUR"},
    {"subject": {"alphaId": "B2"}},
    {"evidence": [{"settings": {"decay": 9}}]},
]


def item_with(world: World, extra: dict[str, Any], name: str = "LOW_SHARPE") -> None:
    """One check of the official answer also says something about its subject."""
    answer = world.brain.answer

    def changed(method: str, path: str, sent: Any) -> Any:
        code, body, headers = answer(method, path, sent)
        if path.endswith("/check"):
            checks = [i | extra if i["name"] == name else i for i in body["is"]["checks"]]
            assert checks != body["is"]["checks"]
            body = {"is": {**body["is"], "checks": checks}}
        return code, body, headers

    world.brain.answer = changed  # type: ignore[method-assign]


@pytest.mark.parametrize("extra", IN_ITEM, ids=str)
def test_evidence_in_a_check_about_another_alpha_is_refused(
    passing: World, extra: dict[str, Any]
) -> None:
    answer = passing.brain.answer
    item_with(passing, extra)
    result = judged(passing)
    assert result.lifecycle_state is S.CHECK_UNVERIFIED and places(passing) == [f"{SIM}/1"]
    (row,) = passing.runner.recover(RC)
    assert row["status"] == "INCOMPLETE" and places(passing) == [f"{SIM}/1"]
    passing.brain.answer = answer  # type: ignore[method-assign]
    (row,) = passing.runner.recover(RC)
    assert row["lifecycle_state"] == "SUBMITTABLE" and places(passing) == []


@pytest.mark.parametrize("extra", IN_ITEM, ids=str)
def test_it_is_refused_in_a_failed_check_and_elsewhere_in_the_answer(extra: dict[str, Any]) -> None:
    fail, ok = {"name": "X", "result": "FAIL"}, {"name": "X", "result": "PASS"}
    bodies: list[dict[str, Any]] = [
        {"checks": [fail | extra]},
        {"checks": {"X": "PASS"}, "evidence": {"alpha": extra}},
        {"is": {"checks": [ok], "alpha": extra}},
    ]
    for body in bodies:
        assert read_check_response(body, "A1", DEFAULT_SETTINGS, SENT).problems, body


def test_a_refusal_never_quotes_the_answer() -> None:
    body = {"checks": {"X": "PASS"}, "settings": {"decay": "eyJsecret"}, "alphaId": "eyJsecret"}
    assert "eyJ" not in str(read_check_response(body, "A1", DEFAULT_SETTINGS, SENT))


PEERS: list[dict[str, Any]] = [
    {"alpha_ids": ["B2"]},
    {"related_alphas": ["B2"]},
    {"id": "check-7"},
    {"alphaId": "A1", "alphaType": "REGULAR", "regular": {"code": SENT, "operatorCount": 2}},
    {"settings": {**DEFAULT_SETTINGS, "delay": 1.0}},
    {"competitions": [{"id": "C1", "name": "x", "type": "SOLO", "region": "GLB"}]},
    {"themes": [{"id": "T1", "alphaId": "B2", "region": "EUR", "delay": 0}]},
    {"pyramids": [{"name": "USA/D1/PV", "multiplier": 1.1}], "effective": 1},
    {"year": 2021, "startDate": "2020-01-01", "message": "text"},
]


@pytest.mark.parametrize("extra", PEERS, ids=str)
def test_what_belongs_to_a_check_or_to_a_peer_is_no_conflict(
    passing: World, extra: dict[str, Any]
) -> None:
    item_with(passing, extra)
    assert judged(passing).lifecycle_state is S.SUBMITTABLE and places(passing) == []


def test_correlated_alphas_in_the_answer_are_peers() -> None:
    peers = correlation_body(0.2) | {"alphaId": "B2"}  # where peers stand, nothing is the subject
    body = {"is": with_required_checks({"checks": []}) | {"selfCorrelated": peers}}
    assert not read_check_response(body, "A1", None, SENT).problems


@pytest.mark.parametrize("name", ["check1", "check3", "ladder"])
def test_the_recorded_answers_pass_the_identity_check(name: str) -> None:
    real = REAL[name]
    for body in ({"checks": real["checks"]}, {"is": {"checks": real["checks"]}}):
        read = read_check_response(body, "A1", DEFAULT_SETTINGS, SENT)
        assert read.problems == () and len(read.details) == len(real["checks"])


@pytest.mark.parametrize("kind", ["self", "prod"])
@pytest.mark.parametrize(
    "extra",
    [
        {"id": "B2"},
        {"alphaId": "B2"},
        {"alpha": {"id": "B2"}},
        {"type": "SUPER"},
        {"regular": {"code": "rank(close)"}},
        {"settings": {"decay": 9}},
    ],
    ids=str,
)
def test_a_correlation_of_another_alpha_is_refused(kind: str, extra: dict[str, Any]) -> None:
    body = correlation_body(0.2) if kind == "self" else {"max": 0.3}
    sent = {"expression": SENT, "settings": DEFAULT_SETTINGS}
    assert parse_correlation(kind, body, "A1", str, **sent).value < 0.5  # type: ignore[arg-type]
    with pytest.raises(BrainReadError, match="another|not REGULAR|differs"):
        parse_correlation(kind, body | extra, "A1", str, **sent)  # type: ignore[arg-type]


def test_an_evaluation_with_the_first_mark_closes_nothing(
    passing: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    left_open(passing, CODE, dict(DEFAULT_SETTINGS))
    passing.brain.sims[1]["seen"] = 0.0
    mark = identity.IDENTITY_CHECK
    monkeypatch.setattr(headless_runner, "IDENTITY_CHECK", 1)
    assert correlate(passing, "A1").lifecycle_state is S.SUBMITTABLE
    monkeypatch.setattr(headless_runner, "IDENTITY_CHECK", mark)
    (row,) = passing.runner.recover(RC)
    assert row["status"] == "JUDGED"  # read again


# ------------------------------------------------------------------ 2: settings after a restart


def engine(world: World, decay: int, record: Any = None) -> EvolveEngine:
    """An evolve run with one W1 seed, which knows what the ledger holds."""
    return EvolveEngine(
        world.runner,
        OPEN_CATALOG,
        account=RC,
        campaign_id="c",
        seed=0,
        policy=POLICY,
        templates=TEMPLATES,
        record=record or (lambda trial: world.mirror.record_search_trial(trial, campaign_id="c")),
        w1_seeds=drafts(["same"], [decay]),
        prior_settings=cli._tried_settings(world.ledger, OPEN_CATALOG),
    )


def full(_: Any) -> None:
    raise OSError("disk full")


def kept(world: World) -> dict[str, set[str]]:
    return cli._tried_settings(world.ledger, OPEN_CATALOG)


def test_a_paid_setting_counts_when_its_trial_row_was_never_written(world: World) -> None:
    run = engine(world, 4, full)
    ((part, _),) = run._w1
    assert "disk full" in str(run.run(1)) and len(world.brain.sims) == 1
    assert kept(world) == {part.hypothesis.id: {settings_key({"decay": 4})}}


def test_a_lost_answer_counts_and_a_refusal_does_not(world: World) -> None:
    send = {"campaign_id": "c", "expression": SENT, "settings": dict(DEFAULT_SETTINGS)}
    idea = {"kind": "seed", "hypotheses": ["h1", "h2"]}
    world.mirror.record_sending(RC, reservation_id="r1", search=idea, **send)
    own = {settings_key({})}
    assert kept(world) == {"h1": own, "h2": own}  # cut off: BRAIN may run it
    world.mirror.record_refused(RC, reservation_id="r1", campaign_id="c")
    assert kept(world) == {}
    test = {"kind": "robustness", "hypotheses": ["h1"]}
    world.mirror.record_sending(RC, reservation_id="r2", search=test, **send)
    other = send | {"settings": {**DEFAULT_SETTINGS, "region": "EUR"}}
    world.mirror.record_sending(RC, reservation_id="r3", search=idea, **other)
    world.mirror.record_sending(RC, reservation_id="r4", search=None, **send)  # by check
    assert kept(world) == {}


def test_a_trial_and_its_send_count_once(world: World) -> None:
    result = engine(world, 4).run(1)
    assert [t["kind"] for t in result["trials"]] == ["seed"]
    assert [len(found) for found in kept(world).values()] == [1]


def test_the_limit_holds_across_runs_that_could_not_write(world: World) -> None:
    for decay in (0, 2, 4):
        engine(world, decay, full).run(1)
    assert len(world.brain.sims) == 3
    run = engine(world, 8)
    ((part, _),) = run._w1
    assert len(kept(world)[part.hypothesis.id]) == 3
    assert run.run(1)["skipped_before_simulation"]["settings_limit"] == 1
    assert settings_key({"decay": 8}) not in kept(world)[part.hypothesis.id]


# ------------------------------------------------------------------ 3: stale reservations


def reserve(world: World, name: str = "wqsim-x", **amount: Any) -> str:
    request = BudgetRequest(request_id=name, **(amount or {"wq_sim_slots": 1}))
    return world.budget.reserve(request, campaign_id="c").reservation_id


@pytest.mark.parametrize("crash", ["before the ledger", "sending", "accepted", "refused"])
@pytest.mark.parametrize("read_early", [False, True])
def test_a_crash_costs_its_slot_only_once(
    world: World, monkeypatch: pytest.MonkeyPatch, crash: str, read_early: bool
) -> None:
    reservation = reserve(world)
    send = {"campaign_id": "c", "expression": CODE, "settings": dict(DEFAULT_SETTINGS)}
    if crash != "before the ledger":
        world.mirror.record_sending(RC, reservation_id=reservation, search=None, **send)
    if crash == "refused":
        world.mirror.record_refused(RC, reservation_id=reservation, campaign_id="c")
    if crash == "accepted":
        world.brain.sims[1] = {"regular": CODE, "settings": dict(DEFAULT_SETTINGS), "ends": 0.0}
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        world.mirror.record_simulation(
            RC, f"{SIM}/1", accepted_at_utc=now, reservation_id=reservation, **send
        )
    if read_early:  # within the ten minutes another process may still be at work
        world.runner.recover(RC)
        assert world.budget.reservation_status(reservation) == "RESERVED"
    monkeypatch.setattr(headless_runner, "_SENDING_MAX_SEC", 0.0)
    world.runner.recover(RC)
    assert world.budget.reservation_status(reservation) == "SETTLED" and charged(world) == 1
    assert places(world) == []


def test_only_stale_simulations_are_settled(world: World) -> None:
    other = reserve(world, "eda-job", eda_cells=5)
    young = reserve(world)
    now = datetime.now(UTC)
    assert world.budget.settle_stale_sims(now - timedelta(minutes=10)) == 0
    assert world.budget.settle_stale_sims(now + timedelta(seconds=1)) == 1
    assert world.budget.settle_stale_sims(now + timedelta(seconds=1)) == 0
    assert world.budget.reservation_status(other) == "RESERVED"
    assert world.budget.reservation_status(young) == "SETTLED"


# ------------------------------------------------------------------ 5: a trailing semicolon


def test_a_trailing_semicolon_is_the_same_expression() -> None:
    assert same_expression("rank(returns) ;\n", "rank(returns)")
    assert not same_expression("a = returns; rank(a)", "a = returns rank(a)")
    assert not same_expression(";", ";")
