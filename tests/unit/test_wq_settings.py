"""Simulation settings: names and types, BRAIN's allowed values, and what evolve does with them."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Iterator
from dataclasses import asdict
from dataclasses import replace as dc_replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from adapters.genomic_wqb.headless_runner import _UNKNOWN, WQCandidateSpec, WQSimOutcome
from core.contracts import JobStatus, ZoneId
from core.schemas import JobResult
from registry.ledger import AppendOnlyLedger
from silos.worldquant.catalog import WQCatalog, load_catalog
from silos.worldquant.evolve import EvolveEngine, report_lines
from silos.worldquant.evolve_policy import EvolvePolicy
from silos.worldquant.judge import load_required_checks
from silos.worldquant.sim_settings import (
    DEFAULT_SETTINGS,
    SettingsError,
    complete_settings,
    differences,
    parse_options,
    parse_setting,
    refusal,
    settings_key,
)
from silos.worldquant.w1_seeder import W1KnowledgeSeeder, WQTemplateDraft, draft_to_candidates
from tests.unit.test_wq_evolve import (
    CATALOG,
    CATALOG_PATH,
    GRID,
    POLICY,
    RC,
    TEMPLATES,
    SyntheticRunner,
    policy,
    seed_spec,
)
from tests.unit.test_wq_evolve_live import LIVE, LiveBrain, brain, passing
from tests.unit.test_wq_live_transport import ALPHA, CHECK, METRICS, PASS, SIM, Wire, clock, wire
from tests.unit.test_wq_parallel import World, world
from tests.unit.test_wq_w1_seeder import gateway, public_atom

__all__ = ["brain", "clock", "gateway", "wire", "world"]  # fixtures


def _choices(*values: str | int) -> list[dict[str, Any]]:
    return [{"value": value, "label": str(value)} for value in values]


def _by_region(*values: str | int) -> dict[str, Any]:
    return {"instrumentType": {"EQUITY": {"region": {"USA": _choices(*values)}}}}


CHILDREN: dict[str, Any] = {
    "region": {"choices": {"instrumentType": {"EQUITY": _choices("USA", "GLB")}}},
    "universe": {"choices": _by_region("TOP3000", "TOP500")},
    "delay": {"choices": _by_region(1, 0)},
    "neutralization": {
        "choices": _by_region("NONE", "MARKET", "SECTOR", "INDUSTRY", "SUBINDUSTRY", "FAST")
    },
    "decay": {"minValue": 0, "maxValue": 512},
    "truncation": {"minValue": 0, "maxValue": 1},
    "pasteurization": {"choices": _choices("ON", "OFF")},
    "unitHandling": {"choices": _choices("VERIFY")},
    "nanHandling": {"choices": _choices("ON", "OFF")},
}
OPTIONS = {"actions": {"POST": {"settings": {"children": CHILDREN}}}}
ALLOWED = parse_options(OPTIONS, "USA")
OPEN_CATALOG = CATALOG.model_copy(update={"allowed_settings": ALLOWED})


# ------------------------------------------------------------------ names, types, allowed values


def test_settings_get_their_types_and_defaults() -> None:
    text = complete_settings({"decay": "4", "truncation": "0.05", "nan_handling": "ON"})
    assert text == DEFAULT_SETTINGS | {"decay": 4, "truncation": 0.05, "nanHandling": "ON"}
    assert parse_setting("decay=4") == ("decay", 4)
    assert parse_setting("neutralization=SECTOR") == ("neutralization", "SECTOR")


@pytest.mark.parametrize(
    "bad",
    [
        {"decya": 4},
        {"language": "PYTHON"},
        {"decay": -1},
        {"decay": 1.5},
        {"decay": True},
        {"delay": 2},
        {"truncation": float("nan")},
        {"neutralization": ""},
        {"nanHandling": "ON", "nan_handling": "OFF"},
    ],
)
def test_unknown_names_and_types_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(SettingsError):
        complete_settings(bad)


@pytest.mark.parametrize("name", list(CHILDREN))
def test_options_of_another_shape_give_no_list(name: str) -> None:
    for broken in (None, {}, {"choices": []}, {"choices": {"region": {"USA": _choices("A")}}}):
        body = copy.deepcopy(OPTIONS)
        body["actions"]["POST"]["settings"]["children"][name] = broken  # type: ignore[index]
        with pytest.raises(SettingsError, match=name):
            parse_options(body, "USA")


@pytest.mark.parametrize(
    ("name", "entry"),
    [
        ("delay", {"choices": _by_region("0", "1")}),
        ("neutralization", {"choices": _by_region("NONE", 1)}),
        ("decay", {"minValue": 10, "maxValue": 0}),
        ("truncation", {"minValue": 0, "maxValue": float("nan")}),
        ("truncation", {"minValue": 0, "maxValue": float("inf")}),
    ],
)
def test_options_that_no_setting_could_meet_give_no_list(name: str, entry: dict[str, Any]) -> None:
    body = copy.deepcopy(OPTIONS)
    body["actions"]["POST"]["settings"]["children"][name] = entry
    with pytest.raises(SettingsError, match=name):
        parse_options(body, "USA")


@pytest.mark.parametrize("body", [None, [], {}, {"actions": {"POST": {}}}])
def test_options_without_settings_give_no_list(body: Any) -> None:
    with pytest.raises(SettingsError):
        parse_options(body, "USA")
    with pytest.raises(SettingsError, match="KOR is not offered"):
        broken = copy.deepcopy(OPTIONS)
        children = broken["actions"]["POST"]["settings"]["children"]
        for name in ("universe", "delay", "neutralization"):
            by_region = children[name]["choices"]["instrumentType"]["EQUITY"]["region"]
            by_region["KOR"] = by_region["USA"]
        parse_options(broken, "KOR")


def test_only_listed_values_may_be_sent() -> None:
    def reason(allowed: Any = ALLOWED, **change: Any) -> str | None:
        return refusal(complete_settings(change), allowed, grid=GRID)

    assert reason() is None and reason(decay=512, neutralization="FAST") is None
    assert "outside 0 to 512" in str(reason(decay=513))
    assert "not one of NONE" in str(reason(neutralization="CROWDING"))
    assert "catalogue is for 'TOP3000'" in str(reason(universe="TOP500"))
    assert reason(None) is None
    assert "without BRAIN's list" in str(reason(None, decay=4))
    assert "universe" in str(refusal(complete_settings({"universe": "TOP500"}), None))


def test_every_reported_setting_is_compared() -> None:
    assert differences(DEFAULT_SETTINGS, {**DEFAULT_SETTINGS, "language": "FASTEXPR"}) == []
    assert differences({"truncation": 1.0}, {"truncation": 1}) == []
    assert differences({"delay": 1}, {"delay": True}) != []
    assert differences(DEFAULT_SETTINGS, None) != []


# ------------------------------------------------------------------ commands


def _catalog_file(tmp_path: Path, catalog: WQCatalog = OPEN_CATALOG) -> str:
    path = tmp_path / "catalog_with_settings.json"
    path.write_text(catalog.model_dump_json(), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--setting", "decay=4"], "without BRAIN's list"),
        (["--universe", "TOP500"], "without BRAIN's list"),
        (["--setting", "colour=red"], "colour"),
        (["--setting", "delay=0"], "delay"),
        (["--setting", "decay"], "NAME=VALUE"),
        (["--catalog", "--setting", "neutralization=CROWDING"], "not one of"),
        (["--catalog", "--setting", "decay=600"], "outside"),
        (["--catalog", "--universe", "TOP500"], "catalogue is for"),
    ],
)
def test_check_refuses_settings_before_any_request(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    options: list[str],
    message: str,
) -> None:
    if options[0] == "--catalog":
        options = ["--catalog-file", _catalog_file(tmp_path), *options[1:]]
    assert wire.run([*CHECK, *options]) == 1
    assert message in capsys.readouterr().err and wire.sent == []


@pytest.mark.parametrize("name", [None, *DEFAULT_SETTINGS])
def test_check_sends_the_settings_and_believes_only_the_same_ones(
    wire: Wire, capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str | None
) -> None:
    wanted = {**DEFAULT_SETTINGS, "decay": 4, "neutralization": "SECTOR"}
    reported = {key: value for key, value in wanted.items() if key != name}
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 201, Location="/simulations/1")
    wire.add("GET", SIM + "/1", body={"status": "COMPLETE", "alpha": "A1"})
    wire.add("GET", ALPHA, body={"settings": reported, "is": {**METRICS, "checks": [PASS]}})
    wire.correlations()
    from tests.unit.test_wq_live_transport import _pending

    wire.add("GET", ALPHA + "/check", body=_pending())
    given = ["--setting", "decay=4", "--setting", "neutralization=SECTOR"]
    code = wire.run([*CHECK, "--catalog-file", _catalog_file(tmp_path), *given])
    output = json.loads(capsys.readouterr().out)
    (posted,) = [r for r in wire.sent if r.method == "POST" and r.path_url == SIM]
    assert json.loads(posted.body or "")["settings"].items() >= wanted.items()
    assert code == 0 and output["settings"] == wanted
    if name is None:
        assert output["lifecycle_state"] == "SUBMITTABLE"
    else:
        assert output["lifecycle_state"] == "CHECK_UNVERIFIED"
        assert f"does not report {name}" in output["reason"]


def test_the_catalogue_holds_the_allowed_settings(
    brain: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wire: Wire
) -> None:
    server, run = brain(*[passing(warnings=False)] * 9)
    before = run("catalog", *LIVE)
    assert "no actions" in before["settings_error"]
    assert load_catalog(Path(before["path"])).allowed_settings is None
    add = ["catalog", *LIVE, "--add-settings-to", before["path"]]
    assert wire.run(add) == 1  # nothing is written without a list

    send = server.send

    def with_options(_: Any, request: Any, **kwargs: Any) -> Any:
        if request.method != "OPTIONS":
            return send(request, **kwargs)
        wire.add("OPTIONS", SIM, 200, OPTIONS)
        return wire.send(request, **kwargs)

    from requests.adapters import HTTPAdapter

    monkeypatch.setattr(HTTPAdapter, "send", with_options)
    after = wire.run([*add, "--out", str(wire.zone / "catalogs" / "new.json")])
    assert after == 0
    added = load_catalog(wire.zone / "catalogs" / "new.json")
    assert added.allowed_settings == ALLOWED
    assert added.fields == load_catalog(Path(before["path"])).fields


def test_live_evolve_sends_the_settings_of_the_idea(brain: Any, tmp_path: Path) -> None:
    server: LiveBrain
    server, run = brain(*[passing(warnings=False)] * 9)
    options = ["--catalog-file", _catalog_file(tmp_path), "--campaign-id", "s", "--sims", "5"]
    result = run("evolve", *LIVE, *options, "--parallel", "1")
    (report,) = result["submittable"]
    assert result["settings_search"].startswith("searched: decay")
    center, *others = [posted["settings"] for posted in server.posted]
    assert center.items() >= report["settings"].items()
    assert others[0].items() >= report["settings"].items()  # look-backs first
    assert others[2] != center and others[3] != center and len(others) == 4
    result = run("evolve", *LIVE, *options, "--setting", "decay=16", "--parallel", "1")
    assert {posted["settings"]["decay"] for posted in server.posted[5:]} == {16}
    assert result["fixed_settings"] == {"decay": 16}


@pytest.mark.parametrize("change", [{"delay": 0}, {"universe": "TOP500"}])
def test_evolve_needs_known_required_checks(
    wire: Wire, capsys: pytest.CaptureFixture[str], tmp_path: Path, change: dict[str, Any]
) -> None:
    path = _catalog_file(tmp_path, OPEN_CATALOG.model_copy(update=change))
    options = ["--catalog-file", path, "--campaign-id", "s", "--sims", "3"]
    assert wire.run(["evolve", *LIVE, *options]) == 1
    assert "No required checks are known" in capsys.readouterr().err and wire.sent == []
    grid = {**GRID, **change}
    assert load_required_checks("USA", grid["delay"], universe=grid["universe"]) is None


def test_the_same_expression_with_other_settings_is_another_alpha(world: World) -> None:
    specs = [
        WQCandidateSpec("rank(ts_mean(close, 5))", {**GRID, **extra}, None, "f", "t")
        for extra in ({}, {"decay": 4}, {"decay": 0})
    ]
    found = world.runner.run_batch(specs, campaign_id="c", check_account=RC)
    assert [o.cache_hit for o in found] == [False, False, True]  # decay 0 is the default
    assert [s["settings"]["decay"] for s in world.brain.sims.values()] == [0, 4]


def test_an_unknown_setting_costs_nothing(world: World) -> None:
    bad = WQCandidateSpec("rank(close)", {**GRID, "colour": "red"}, None, "f", "t")
    (outcome,) = world.runner.run_batch([bad], campaign_id="c", check_account=RC)
    assert "colour" in outcome.tier1_metrics["lint_issues"][0] and world.brain.sims == {}


# ------------------------------------------------------------------ evolve

Judge = Callable[[WQCandidateSpec], dict[str, Any]]


class BySettings(SyntheticRunner):
    """The invented result depends on the settings too."""

    def __init__(self, judge: Judge) -> None:
        super().__init__(lambda _: {})
        self.judge = judge

    def _one(self, spec: WQCandidateSpec) -> WQSimOutcome:
        self.score = lambda _: self.judge(spec)
        return super()._one(spec)


def search(
    judge: Judge = lambda _: {}, catalog: WQCatalog = OPEN_CATALOG, **options: Any
) -> EvolveEngine:
    options = {
        "account": RC,
        "campaign_id": "test",
        "seed": 0,
        "policy": POLICY,
        "templates": TEMPLATES,
        "record": lambda _: None,
    } | options
    return EvolveEngine(BySettings(judge), catalog, **options)  # type: ignore[arg-type]


def eager(**changes: Any) -> EvolvePolicy:
    """Half of all children are settings variants, so that a short run has many."""
    return policy(settings_share=0.5, **changes)


def test_settings_start_from_the_idea_with_a_reason() -> None:
    e = search()
    parts = [e._template_seed() for _ in range(200)]
    start = {p.hypothesis.id.split("#")[0]: p.hypothesis for p in parts if p is not None}
    reversal = start["short_term_reversal"]
    assert reversal.settings["decay"] == 4 and reversal.settings["neutralization"] == "SUBINDUSTRY"
    assert "close peers" in reversal.reasons["neutralization"]
    assert start["price_momentum"].settings["neutralization"] == "MARKET"
    plain = start["estimate_revision"]
    assert plain.settings == DEFAULT_SETTINGS and plain.reasons == {}


def test_a_start_that_is_not_offered_is_named() -> None:
    choices = {**ALLOWED.choices, "neutralization": ("INDUSTRY", "MARKET")}
    fewer = ALLOWED.model_copy(update={"choices": choices})
    e = search(catalog=CATALOG.model_copy(update={"allowed_settings": fewer}))
    settings, reasons = e._start("short", {"neutralization": "SUBINDUSTRY"}, "peers")
    assert settings["neutralization"] == "INDUSTRY"
    assert "INDUSTRY stays, because" in reasons["neutralization"]


def test_without_a_list_only_the_defaults_are_used() -> None:
    e = search(catalog=CATALOG)
    result = e.run(30)
    assert all(t["settings"] == DEFAULT_SETTINGS for t in result["trials"])
    assert "no allowed settings" in result["settings_search"]
    assert result["by_kind"]["settings"]["trials"] == 0
    with pytest.raises(SettingsError, match="without BRAIN's list"):
        search(catalog=CATALOG, fixed_settings={"decay": 4})


def test_a_settings_variant_changes_one_setting_and_is_no_new_idea() -> None:
    recorded: list[dict[str, Any]] = []
    e = search(policy=eager(), record=recorded.append)
    result = e.run(80)
    rows = {t["id"]: t for t in result["trials"]}
    variants = [t for t in result["trials"] if t["kind"] == "settings"]
    assert variants and result["by_kind"]["settings"]["trials"] == len(variants)
    for trial in variants:
        (parent,) = trial["parents"]
        assert trial["expression"] == rows[parent]["expression"]
        assert trial["niche"] == rows[parent]["niche"]
        before, after = rows[parent]["settings"], trial["settings"]
        (name,) = [key for key in before if before[key] != after[key]]
        assert trial["changes"] == [f"{name} {before[name]} -> {after[name]}"]
        assert parent in trial["settings_reasons"][name]
    others = [t["expression"] for t in result["trials"] if t["kind"] != "settings"]
    assert len(set(others)) == len(others)
    used = used_settings(result, SEARCHED)
    assert max(map(len, used.values())) <= 1 + POLICY.max_settings_variants
    ledger = [t for t in recorded if t["kind"] == "settings"]
    assert [t["settings"] for t in ledger] == [t["settings"] for t in variants]
    assert all(t["hypotheses"] and t["changes"] for t in ledger)
    pairs = [json.dumps([t["expression"], t["settings"]], sort_keys=True) for t in recorded]
    assert len(set(pairs)) == len(pairs)


def used_settings(result: dict[str, Any], kinds: set[str]) -> dict[str, set[str]]:
    """By hypothesis, whatever family or source stands before the key."""
    found: dict[str, set[str]] = {}
    for t in result["trials"]:
        if t["kind"] in kinds:
            for h in t["hypotheses"]:
                found.setdefault(h.split("#")[1], set()).add(json.dumps(t["settings"]))
    return found


def drafts(ideas: list[str], decays: list[int], **change: Any) -> list[WQCandidateSpec]:
    """One idea in several expressions, each with its own decay."""
    names = ["ts_mean", "ts_delta", "ts_rank", "ts_zscore", "ts_std_dev"]
    return [
        seed_spec(
            f"rank({name}(returns, 21))",
            settings={**GRID, "decay": decay},
            genome={"source_atom_ids": ["A"], "economic_idea": idea, "settings_reason": "why"},
            **{key: value[n] for key, value in change.items()},
        )
        for n, (name, decay, idea) in enumerate(zip(names, decays, ideas, strict=False))
    ]


SEARCHED = {"seed", "mutation", "crossover", "settings"}


@pytest.mark.parametrize("seed", range(4))
def test_the_settings_of_an_idea_are_limited_however_they_are_tried(seed: int) -> None:
    ideas = ["Same idea", "same  idea.", " SAME idea ", "Same idea!", "same idea"]
    seeds = drafts(ideas, [0, 2, 4, 8, 16], family=["a", "b", "A", "c", "a"])
    e = search(policy=eager(crossover_share=0.6), w1_seeds=seeds, seed=seed)
    assert len({p.hypothesis.key for p, _ in e._w1}) == 1 and len(e._w1) == 5
    result = e.run(60)
    used = used_settings(result, SEARCHED)
    assert max(map(len, used.values())) == 1 + POLICY.max_settings_variants
    assert result["skipped_before_simulation"]["settings_limit"] >= 2
    assert {t["kind"] for t in result["trials"]} == {"seed", "mutation", "crossover", "settings"}


def test_a_crossover_counts_for_both_ideas() -> None:
    seeds = [
        *drafts(["one"], [0]),
        dc_replace(drafts(["two"], [4])[0], expression="rank(ts_delta(cap, 63))"),
    ]
    e = search(w1_seeds=seeds, policy=policy(max_settings_variants=0))
    e._limit = 20
    e._set_caps()
    left, right = (e._admit(e._new([part], ())) for part, _ in e._w1)
    assert left is not None and right is not None
    joined = e._crossover(left, right)
    assert joined is not None and joined.settings["decay"] == 0
    assert e._refusal(joined) == "settings_limit"  # the right idea was tried with decay 4


def test_the_test_of_a_pass_is_not_counted() -> None:
    e = search(lambda _: {"sharpe": 1.8})
    result = e.run(5)
    assert result["sims_for_robustness"] == 4
    (report,) = e.reports
    assert report["selection"]["settings_variants_of_its_hypotheses"] == 0
    assert [len(used) for used in e._held_settings.values()] == [1]


def test_only_case_spaces_and_closing_punctuation_are_ignored() -> None:
    ideas = ["Slow news.", "slow   NEWS", "Slow news, fast price", "news slow", "slow (news)"]
    e = search(w1_seeds=drafts(ideas, [0] * 5))
    keys = [part.hypothesis.key for part, _ in e._w1]
    assert keys[0] == keys[1] and len(set(keys)) == 4


def test_variants_of_earlier_runs_count() -> None:
    first = search(policy=eager())
    first.run(60)
    used = {h: {"a", "b", settings_key(DEFAULT_SETTINGS)} for h in first._hypotheses}
    result = search(policy=eager(), prior_settings=used).run(60)
    late = [t for t in result["trials"] if t["kind"] == "settings"]
    assert not {h for t in late for h in t["hypotheses"]} & used.keys()
    old = [t for t in result["trials"] if set(t["hypotheses"]) & used.keys()]
    assert old and all(t["settings"] == DEFAULT_SETTINGS for t in old)


def test_ids_of_the_version_before_are_still_counted() -> None:
    (spec,) = drafts(["Slow news."], [4])
    earlier = "w1:drift:A#" + hashlib.sha256(
        json.dumps(["Slow news.", 1, ["Price Volume"], "short"]).encode()
    ).hexdigest()[:8]  # fmt: skip
    for name in (earlier, ""):  # "": a row that does not name its idea
        e = search(w1_seeds=[spec], prior_settings={name: {"a", "b", "c"}})
        part, _ = e._w1[0]
        assert part.hypothesis.id != earlier
        assert e._too_many_settings([part], part.hypothesis.settings), name


def test_a_pass_is_tested_at_neighbouring_settings() -> None:
    e = search(lambda _: {"sharpe": 1.8})
    result = e.run(5)
    (report,) = e.reports
    rows = report["robustness"]["neighbours"]
    assert [r["varied"] for r in rows] == ["look-back"] * 2 + ["settings"] * 2
    assert all(r["expression"] == report["expression"] for r in rows[2:])
    assert result["sims_for_robustness"] == 4
    lines = "\n".join(report_lines(1, report))
    assert "robustness (settings)" in lines and "one step around decay" in lines


def at_once(e: EvolveEngine, jobs: int) -> None:
    """Let the runner ask for so many simulations before it returns the first result."""

    def iter_batch(candidates: Iterator[Any], **_: Any) -> Iterator[WQSimOutcome]:
        running: list[WQCandidateSpec] = []
        while (spec := next(candidates, False)) is not False or running:
            if spec:
                running.append(spec)
            if len(running) == jobs or not spec:
                yield e._runner._one(running.pop(0))  # type: ignore[attr-defined]

    e._runner.iter_batch = iter_batch  # type: ignore[method-assign, assignment]


EDGE = seed_spec(  # MARKET and decay 0 are the first of their lists, so there is no step down
    "rank(ts_mean(returns, 21))",
    settings={**GRID, "decay": 0, "neutralization": "MARKET"},
    genome={**(seed_spec("x").genome or {}), "settings_reason": "edge"},
)


@pytest.mark.parametrize("sims", [4, 5, 8])
def test_parallel_runs_keep_the_test_that_a_pass_really_needs(sims: int) -> None:
    for jobs in (1, 2, 3):
        e = search(lambda s: {"sharpe": 1.8 if "returns" in s.expression else 0.5}, w1_seeds=[EDGE])
        at_once(e, jobs)
        result = e.run(sims)
        assert result["attempts"] <= sims
        first = next(t for t in result["trials"] if t["id"] == "c1")
        assert first["robustness"]["verdict"] == "PASSED", jobs
        assert len(first["robustness"]["neighbours"]) == 3
        assert e.reports[0]["expression"] == "rank(ts_mean(returns, 21))"


def test_the_reserve_counts_what_is_not_measured_yet() -> None:
    e = search(w1_seeds=[EDGE])
    e._limit = 5
    e._set_caps()
    job = e._search_job()
    assert job is not None and len(e._unmeasured(job.candidate)) == 3
    e._running[1] = job
    assert e._left() == 4 and not e._reserved()  # one more leaves the three
    e._limit = 4
    assert e._reserved()
    tree, settings = job.candidate.tree, e._settings_neighbours(job.candidate.settings)[0]
    e._known[e._key(tree, settings)] = None  # type: ignore[assignment]
    assert not e._reserved()
    e._limit = 2  # too little for the test in any case, so waiting protects nothing
    assert not e._reserved()


def test_settings_that_cannot_be_tested_say_why() -> None:
    base = {**POLICY.settings, "neutralization": "NONE"}
    e = search(policy=policy(settings=base), fixed_settings={"decay": 4})
    text = e._settings_test({**DEFAULT_SETTINGS, "neutralization": "NONE"})
    assert text.startswith("NOT TESTED: neutralization NONE has no neighbour in MARKET, SECTOR")
    assert "searched" not in text


def test_a_pass_at_one_setting_only_is_a_lone_spike() -> None:
    first: list[dict[str, Any]] = []

    def judge(spec: WQCandidateSpec) -> dict[str, Any]:
        first.append(spec.settings)
        return {"sharpe": 1.8 if spec.settings == first[0] else 0.4}

    e = search(judge)
    trial = e.run(5)["trials"][0]
    assert trial["robustness"]["verdict"] == "LONE_SPIKE" and not e.reports
    assert trial["robustness"]["neighbours"][-1]["varied"] == "settings"


def test_a_neighbour_that_was_measured_before_costs_nothing() -> None:
    e = search(lambda _: {"sharpe": 1.8})
    e._limit = 5
    e._set_caps()
    candidate = e._next_seed(w1_turn=False)
    assert candidate is not None
    (near, _) = e._settings_neighbours(candidate.settings)
    spec = WQCandidateSpec(e.grammar.render(candidate.tree), near, None, "f", "t")
    (outcome,) = e._runner.iter_batch([spec], campaign_id="c", check_account=RC)
    m = e._measure(outcome)
    assert m is not None
    e._known[e._key(candidate.tree, near)] = outcome, m
    rows: list[dict[str, Any]] = []
    steps = e._robustness(candidate, m, rows)
    sent = [next(steps)]
    e._last_order = {}
    try:
        while True:
            sent.append(steps.send((outcome, m)))
    except StopIteration as done:
        assert done.value == "PASSED"
    assert len(sent) == 3 and [r.get("reused", False) for r in rows] == [False, False, True, False]


def test_w1_seed_may_bring_settings_with_a_reason() -> None:
    settings = {**GRID, "neutralization": "FAST"}
    genome = seed_spec("x").genome or {}
    expression = "rank(ts_delta(close, 5))"
    good = seed_spec(expression, settings=settings, genome={**genome, "settings_reason": "risk"})
    e = search(w1_seeds=[good, seed_spec(expression, settings=settings)])
    ((part, _),) = e._w1
    assert part.hypothesis.settings["neutralization"] == "FAST"
    assert part.hypothesis.settings["decay"] == 4  # the rule for its horizon
    assert part.hypothesis.reasons["neutralization"] == "risk"
    assert [r["reason"] for r in e.rejected_seeds] == ["settings need a reason"]
    # A value without a place in the order is compared with the usual one.
    assert e._step("neutralization", "FAST", -1) == "INDUSTRY"
    fixed = search(w1_seeds=[good], fixed_settings={"neutralization": "MARKET"})
    assert "fixed another value" in fixed.rejected_seeds[0]["reason"]


def test_policy_refuses_impossible_settings() -> None:
    for bad in (
        {"settings": {"region": "USA"}},
        {"settings": {"colour": "red"}},
        {"settings_search": {"decay": (0,)}},
        {"settings_search": {"decay": (0, 0)}},
        {"settings_search": {"universe": ("TOP3000", "TOP500")}},
    ):
        with pytest.raises(ValueError):
            policy(**bad)


# ------------------------------------------------------------------ w1


UNITS = {"unitHandling": "VERIFY"}


def _draft(**extra: Any) -> WQTemplateDraft:
    return WQTemplateDraft(
        economic_idea="Volume shows pressure.",
        fields=["volume"],
        operators=["rank", "ts_mean"],
        expression_template="rank(ts_mean(volume, 5))",
        parameter_slots={},
        expected_behavior="It fades.",
        family="volume",
        source_atom_ids=["A"],
        **extra,
    )


def _candidates(
    allowed: Any = ALLOWED, fixed: dict[str, Any] | None = None, **extra: Any
) -> list[WQCandidateSpec]:
    return draft_to_candidates(
        _draft(**extra),
        allowed_fields={"volume"},
        allowed_ops={"rank", "ts_mean"},
        settings=GRID | (fixed or {}),
        source_atom_ids={"A"},
        allowed_settings=allowed,
    )


def test_w1_draft_may_propose_allowed_settings() -> None:
    (plain,) = _candidates()
    assert plain.settings == GRID and "settings_reason" not in (plain.genome or {})
    (chosen,) = _candidates(settings={"decay": 4}, settings_reason="It is fast.")
    assert chosen.settings == {**GRID, "decay": 4}
    assert (chosen.genome or {})["settings_reason"] == "It is fast."


def test_w1_settings_can_be_read_back_by_evolve() -> None:
    fixed = {"decay": 4}
    (plain,) = _candidates(fixed=fixed)
    (chosen,) = _candidates(
        fixed=fixed, settings={"unit_handling": "VERIFY"}, settings_reason="Mixed units."
    )
    assert chosen.settings == {**GRID, "decay": 4, "unitHandling": "VERIFY"}
    unexplained = dc_replace(chosen, genome=plain.genome)
    e = search(w1_seeds=[plain, chosen, unexplained], fixed_settings=fixed)
    assert [p.hypothesis.reasons for p, _ in e._w1] == [{}, {"unitHandling": "Mixed units."}]
    # The user fixed the decay. The other one was chosen, and nobody says why.
    assert [r["reason"] for r in e.rejected_seeds] == ["settings need a reason"]
    # Nothing tells this run that a user had fixed the decay.
    assert search(w1_seeds=[plain]).rejected_seeds


def test_a_seed_may_use_the_other_spelling() -> None:
    genome = {**(seed_spec("x").genome or {}), "settings_reason": "gaps"}
    settings = {**GRID, "nan_handling": "ON"}
    e = search(w1_seeds=[seed_spec("rank(ts_delta(close, 5))", settings=settings, genome=genome)])
    assert e._w1[0][0].hypothesis.settings["nanHandling"] == "ON"


@pytest.mark.parametrize(
    "extra",
    [
        {"settings": {"unit_handling": "VERIFY"}, "settings_reason": "w", "fixed": UNITS},
        {"settings": {"decay": 4}},
        {"settings_reason": "why"},
        {"settings": {"decay": 900}, "settings_reason": "why"},
        {"settings": {"delay": 0}, "settings_reason": "why"},
        {"settings": {"neutralization": "CROWDING"}, "settings_reason": "why"},
        {"settings": {"decay": 4}, "settings_reason": "ready to submit"},
        {"settings": {"decay": 4}, "settings_reason": "why", "allowed": None},
    ],
)
def test_w1_draft_with_bad_settings_is_dropped(extra: dict[str, Any]) -> None:
    assert _candidates(**extra) == []


def test_w1_prompt_lists_what_may_be_chosen(gateway: MagicMock) -> None:
    changed = _draft(settings={"decay": 4}, settings_reason="It is fast.")
    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK, artifact={"templates": [asdict(changed)]}
    )
    (candidate,) = W1KnowledgeSeeder(gateway).propose_templates(
        **GRID,  # type: ignore[arg-type]
        public_atoms=[{**public_atom(), "atom_id": "A"}],
        allowed_fields={"volume"},
        allowed_ops={"rank", "ts_mean"},
        recent_families=[],
        campaign_id="c",
        allowed_settings=ALLOWED,
        fixed_settings={"truncation": 0.05},
    )
    assert candidate.settings == {**GRID, "truncation": 0.05, "decay": 4}
    context = json.loads(gateway.execute_job.call_args.args[1].rsplit("\n", 1)[-1])
    assert context["allowed_settings"]["decay"] == {"min": 0.0, "max": 512.0}
    assert not {"truncation", "universe", "delay"} & context["allowed_settings"].keys()


# ------------------------------------------------------------------ memory between runs


def test_command_counts_the_settings_of_earlier_runs(tmp_path: Path) -> None:
    from silos.worldquant import cli
    from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror

    ledger = AppendOnlyLedger(tmp_path / "ledger.sqlite", ZoneId.ZONE_C)
    ledger.initialize()
    mirror = WQZoneCLedgerMirror(ledger)
    base = {"kind": "settings", "accepted": True, "hypotheses": ["h1"], "settings": dict(GRID)}
    changes: list[dict[str, Any]] = [
        {},
        {"kind": "seed", "settings": dict(DEFAULT_SETTINGS)},  # the same ones, written in full
        {"kind": "mutation", "settings": {**GRID, "decay": 2}},
        {"kind": "crossover", "settings": {**GRID, "decay": 4}, "hypotheses": ["h1", "h2"]},
        {"kind": "robustness", "settings": {**GRID, "decay": 8}},
        {"accepted": False, "settings": {**GRID, "decay": 16}},
        {"settings": {**GRID, "delay": 0}},
    ]
    for number, change in enumerate(changes):
        mirror.record_search_trial({**base, **change, "n": number}, campaign_id="c")

    def key(**change: Any) -> str:
        return settings_key({**GRID, **change})

    found = cli._tried_settings(ledger, load_catalog(CATALOG_PATH))
    assert found == {"h1": {key(), key(decay=2), key(decay=4)}, "h2": {key(decay=4)}}
    # Rows of the first version named neither the idea nor the settings, nor whether BRAIN took it.
    mirror.record_search_trial({"kind": "seed", "expression": "rank(x)"}, campaign_id="old")
    mirror.record_search_trial({"kind": "seed", "hypotheses": ["h2"]}, campaign_id="old")
    found = cli._tried_settings(ledger, load_catalog(CATALOG_PATH))
    assert found[""] == {"unknown"} and found["h2"] == {key(decay=4), "unknown"}


def old_key(idea: str) -> str:
    """As versions before 2026-12-26 named the claims of ``drafts``."""
    claim = json.dumps([idea, 1, ["Price Volume"], "short"])
    return f"w1:drift:A#{hashlib.sha256(claim.encode()).hexdigest()[:8]}"


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("spelling", ["slow news", "SLOW news!", " Slow  news. "])
def test_the_order_of_spellings_does_not_matter(order: tuple[int, int], spelling: str) -> None:
    prior = {old_key("Slow news."): {"a", "b"}, old_key(spelling.strip()): {"c"}}
    ideas = [("Slow news.", spelling)[n] for n in order]
    e = search(w1_seeds=drafts(ideas, [4, 8]), prior_settings=prior)
    found = [e._settings_of(part.hypothesis) for part, _ in e._w1]
    assert found == [{"a", "b", "c"}] * 2


def test_a_spelling_of_the_list_and_of_a_rejected_seed_is_known_too() -> None:
    first, second = drafts(["slow news", "Slow news."], [4, 8])
    second = dc_replace(second, expression="rank(no_such_field)")
    e = search(w1_seeds=[first, second], prior_settings={old_key("Slow news."): {"a", "b", "c"}})
    ((part, _),) = e._w1
    assert e._too_many_settings([part], part.hypothesis.settings)


@pytest.mark.parametrize(
    ("change", "kept"),
    [
        ({"tier1_metrics": {"error": "no slots left"}}, False),
        ({"tier1_metrics": {"lint_issues": ["bad"]}}, False),
        ({"tier1_metrics": {"error": "timeout", "answer_lost": True}}, True),
        ({"tier1_metrics": {"error": f"Not sent again. {_UNKNOWN}"}}, True),
        ({"tier1_metrics": {"error": "stopped", "unfinished": True}}, True),
        ({"tier1_metrics": {"error": "timeout", "locations": ["/simulations/S1"]}}, True),
        ({"tier1_metrics": {"error": "timeout"}, "sim_slots_consumed": 1}, True),
        ({"cache_hit": True}, True),
        ({"tier1_metrics": {}}, True),
        ({"sim_slots_consumed": 1}, True),
    ],
)
def test_only_a_certain_refusal_gives_the_place_back(change: dict[str, Any], kept: bool) -> None:
    e = search(w1_seeds=drafts(["one"], [4]))
    good = e._runner.iter_batch

    def iter_batch(*args: Any, **kwargs: Any) -> Iterator[WQSimOutcome]:
        for outcome in good(*args, **kwargs):
            yield dc_replace(outcome, **{"sim_slots_consumed": 0, "tier2_result": None} | change)

    e._runner.iter_batch = iter_batch  # type: ignore[method-assign]
    e.run(1)
    assert sum(map(len, e._held_settings.values())) == kept
    assert sum(e._category_trials.values()) == sum(e._structure_trials.values()) == kept


@pytest.mark.parametrize("jobs", [1, 2, 3])
def test_a_refusal_leaves_the_last_settings_to_the_next_seed(jobs: int) -> None:
    seeds = drafts(["one", "one"], [4, 8])
    prior = {search(w1_seeds=seeds)._w1[0][0].hypothesis.id: {"a", "b"}}
    e = search(lambda _: {"error": "no slots left"}, w1_seeds=seeds, prior_settings=prior)
    at_once(e, jobs)
    result = e.run(20)
    tried = [t["settings"]["decay"] for t in result["trials"] if "ts_" in t["expression"]
             and any(h.startswith("w1:") for h in t["hypotheses"])]  # fmt: skip
    assert {4, 8} <= set(tried) and result["sim_slots_consumed"] == 0


def test_a_paid_run_still_keeps_the_next_seed_out() -> None:
    seeds = drafts(["one", "one"], [4, 8])
    prior = {search(w1_seeds=seeds)._w1[0][0].hypothesis.id: {"a", "b"}}
    e = search(w1_seeds=seeds, prior_settings=prior)
    at_once(e, 3)
    result = e.run(20)
    used = {t["settings"]["decay"] for t in result["trials"]
            if any(h.startswith("w1:") for h in t["hypotheses"])}  # fmt: skip
    assert used == {4} and result["skipped_before_simulation"]["settings_limit"]
