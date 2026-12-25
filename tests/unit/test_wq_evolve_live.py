"""The commands the user will run, through the live code path over a fake HTTP transport.

The two failing check lists are real (tests/fixtures/wq/real_checks_usa_d1.json). The catalogue,
the passing list and every other response are synthetic.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade
from core.contracts import CliProvider, ZoneId
from registry.ledger import AppendOnlyLedger
from silos.worldquant import cli
from silos.worldquant.catalog import load_catalog
from silos.worldquant.evolve import EvolveEngine
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from tests.unit.test_wq_evolve import CATALOG
from tests.unit.test_wq_live_transport import RC, REAL, SIM, Clock, Wire, clock, wire
from tests.wq_official import correlation_body

__all__ = ["clock", "wire"]  # fixtures

pytestmark = pytest.mark.skipif(
    not (module_guard.default_wqb_root() / "server/wqb_api.py").is_file(),
    reason="requires the pinned read-only GenomicWQB checkout",
)
LIVE = ["--live", "--account", RC]


def passing(*, warnings: bool) -> dict[str, Any]:
    """Synthetic: the first real list with every blocking result turned into a PASS."""
    result = deepcopy(REAL["check1"]) | {"self_corr": 0.2, "prod_corr": 0.3}
    result["metrics"]["Sharpe"] = 1.9
    for check in result["checks"]:
        if check["result"] != "WARNING" or not warnings:
            check["result"] = "PASS"
    return result


class LiveBrain:
    """Answers by path. Simulation n gives alpha An with the n-th result."""

    def __init__(self, wire: Wire, results: list[dict[str, Any]]) -> None:
        self.wire = wire
        self.results = results
        self.posted: list[dict[str, Any]] = []

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        method, headers, code = request.method or "", {}, 200
        body: Any = None
        if method == "POST" and request.path_url == SIM:
            self.posted.append(json.loads(request.body or ""))
            code, headers = 201, {"Location": f"{SIM}/{len(self.posted)}"}
        elif method == "GET":
            body = self.answer(request.path_url)
        self.wire.add(method, request.path_url, code, body, **headers)
        return self.wire.send(request, **kwargs)

    def answer(self, target: str) -> Any:
        url = urlsplit(target)
        query = {key: value[0] for key, value in parse_qs(url.query).items()}
        parts = url.path.strip("/").split("/")
        if parts[0] in ("operators", "data-sets", "data-fields"):
            rows = self.rows(parts[0], query.get("dataset.id"))
            offset = int(query.get("offset", 0))
            return rows if not query else {"count": len(rows), "results": rows[offset:][:50]}
        if parts[0] == "simulations":
            return {"status": "WARNING", "alpha": f"A{parts[1]}"}
        number = int(parts[1][1:]) - 1
        result, posted = self.results[number], self.posted[number]
        if parts[2:] == ["correlations", "self"]:
            return correlation_body(result["self_corr"])
        if parts[2:] == ["correlations", "prod"]:
            return {"max": result["prod_corr"]}
        checks = {"checks": result["checks"]}
        if parts[2:] == ["check"]:
            return {"is": checks}
        assert not parts[2:], target
        names = {"Return": "returns"}
        metrics = {names.get(k, k.lower()): v for k, v in result["metrics"].items()}
        return {
            "id": parts[1],
            "type": "REGULAR",
            "settings": posted["settings"],
            "regular": {"code": posted["regular"]},
            "is": {**metrics, **checks},
        }

    @staticmethod
    def rows(kind: str, dataset: str | None) -> list[dict[str, Any]]:
        if kind == "operators":
            return [o.model_dump(mode="json") for o in CATALOG.operators]
        if kind == "data-sets":
            owners = [f.dataset_id for f in CATALOG.fields]
            return [{"id": o, "fieldCount": owners.count(o)} for o in dict.fromkeys(owners)]
        short = {"Price Volume": "pv"}  # BRAIN's category ids have no spaces
        return [
            {
                "id": f.id,
                "description": f.description,
                "dataset": {"id": f.dataset_id},
                "category": {
                    "id": short.get(f.category, f.category.replace(" ", "").lower()),
                    "name": f.category,
                },
                "type": f.type,
                "coverage": f.coverage,
                "userCount": f.user_count,
                "alphaCount": f.alpha_count,
            }
            for f in CATALOG.fields
            if f.dataset_id == dataset
        ]


Run = Callable[..., dict[str, Any]]


@pytest.fixture
def brain(wire: Wire, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Any:
    wire.login(capsys)

    def start(*results: dict[str, Any]) -> tuple[LiveBrain, Run]:
        brain = LiveBrain(wire, list(results))
        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", brain.send)

        def run(*args: str, code: int = 0) -> dict[str, Any]:
            assert wire.run(list(args)) == code, capsys.readouterr().err
            out = capsys.readouterr().out
            assert out.count("\n") == 1 and out.endswith("}\n")  # one JSON object, nothing else
            return dict(json.loads(out))

        return brain, run

    return start


def evolve(catalog: dict[str, Any]) -> list[str]:
    options = ["--catalog-file", catalog["path"], "--campaign-id", "wq_first", "--sims", "3"]
    return ["evolve", *LIVE, *options]


def names_in(expression: str) -> set[str]:
    """Operators and fields. The name of a keyword argument is neither."""
    return set(re.findall(r"\b[A-Za-z_]\w*\b(?!\s*=)", expression))


def test_catalogue_then_evolve_then_correlation(brain: Any, wire: Wire, clock: Clock) -> None:
    server, run = brain(REAL["check1"], REAL["check3"], passing(warnings=True))
    collected = run("catalog", *LIVE)
    assert collected["status"] == "COMPLETE"
    result = run(*evolve(collected))

    first, second, third = result["trials"]
    assert [t["state"] for t in result["trials"]] == [
        "CHECKS_FAIL",
        "CORR_BLOCKED",
        "CHECK_UNVERIFIED",
    ]
    for trial, real in ((first, REAL["check1"]), (second, REAL["check3"])):
        assert trial["measured"] and trial["metrics"] == real["metrics"]
        assert trial["correlation"] == max(real["self_corr"], real["prod_corr"])
        assert "Official FAIL: LOW_SHARPE" in trial["reason"]
    assert result["mode"] == "live" and result["sim_slots_consumed"] == 3
    assert result["by_kind"]["seed"] | {"median_sharpe": None} == {
        "trials": 3,
        "measured": 3,
        "passes": 0,
        "median_sharpe": None,
    }

    # Everything passed except a warning that nobody has explained yet: shown, never a success.
    (open_one,) = result["unconfirmed"]
    assert open_one["alpha_id"] == third["alpha_id"] == "A3" and third["measured"]
    assert open_one["unconfirmed_warnings"] == ["POOL_ORTHOGONAL"]
    assert open_one["expression"] == third["expression"]
    assert "POOL_ORTHOGONAL" in open_one["reason"] and "BRAIN" in open_one["reason"]
    assert result["submittable"] == [] and result["report_path"] is None
    assert not list(wire.zone.rglob("*wq_evolve*"))

    catalog = load_catalog(Path(collected["path"]))
    known = {o.name for o in catalog.operators} | {f.id for f in catalog.fields}
    sent = [posted["regular"] for posted in server.posted]
    assert sent == [t["expression"] for t in result["trials"]] and len(set(sent)) == 3
    assert all(names_in(expression) <= known for expression in sent)

    again = run("correlation", *LIVE, "--alpha-id", "A3")
    assert again["lifecycle_state"] == "CHECK_UNVERIFIED" and again["sim_slots_consumed"] == 0
    assert (again["self_corr"], again["prod_corr"]) == (0.2, 0.3)
    assert again["reason"] == open_one["reason"] and again["expression"] == sent[2]

    writes = [(r.method, r.path_url) for r in wire.sent if r.method != "GET"]
    # OPTIONS /simulations is how the pinned client asks whether the session is still valid. The
    # catalogue also reads the allowed settings with it.
    assert writes == [
        ("POST", "/authentication"),
        *[("OPTIONS", SIM)] * 3,
        *[("POST", SIM)] * 3,
        ("OPTIONS", SIM),
    ]
    ledger = AppendOnlyLedger(Path(result["ledger_db"]), ZoneId.ZONE_C)
    ledger.initialize()
    assert ledger.query_events(table="wq_submission_history") == []


def test_live_success_needs_its_neighbours(brain: Any) -> None:
    server, run = brain(*[passing(warnings=False)] * 3)
    result = run(*evolve(run("catalog", *LIVE)))
    (report,) = result["submittable"]
    assert report["alpha_id"] == "A1" and report["robustness"]["verdict"] == "PASSED"
    assert result["unconfirmed"] == [] and len(server.posted) == 3
    assert Path(result["report_path"]).is_file()


@pytest.mark.parametrize("change", ["missing", "endpoint", "unread"])
def test_other_unverified_results_are_not_called_passes(brain: Any, change: str) -> None:
    result = passing(warnings=True)
    if change == "missing":
        result["checks"] = [c for c in result["checks"] if c["name"] != "DATA_DIVERSITY"]
    else:
        result["prod_corr"] = 0.9 if change == "endpoint" else None
    _, run = brain(*[result] * 3)
    output = run(*evolve(run("catalog", *LIVE)))
    assert {t["state"] for t in output["trials"]} == {"CHECK_UNVERIFIED"}
    assert all(t["reason"] for t in output["trials"]) and output["unconfirmed"] == []


def test_unconfirmed_result_survives_a_crash(brain: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _, run = brain(*[passing(warnings=True)] * 3)
    collected = run("catalog", *LIVE)
    real = EvolveEngine.run

    def crash(self: EvolveEngine, sims: int) -> dict[str, Any]:
        real(self, sims)
        raise RuntimeError("lost connection")

    monkeypatch.setattr(EvolveEngine, "run", crash)
    output = run(*evolve(collected), code=1)
    assert [row["alpha_id"] for row in output["unconfirmed"]] == ["A1", "A2", "A3"]
    assert "lost connection" in output["run_error"] and output["submittable"] == []


def test_the_same_catalogue_file_works_for_w1(brain: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    server, run = brain(REAL["check1"])
    path = run("catalog", *LIVE)["path"]
    draft = {
        "economic_idea": "Fear of losses fades.",
        "fields": ["implied_volatility_call_30"],  # not in the small starter catalogue
        "operators": ["rank", "ts_mean"],
        "expression_template": "rank(ts_mean(implied_volatility_call_30, {d}))",
        "parameter_slots": {"d": [5]},
        "expected_behavior": "Rank the mean implied volatility.",
        "family": "vol",
        "source_atom_ids": ["M-FORCED-FLOW-001"],
    }
    reply = json.dumps({"status": "OK", "artifact": {"templates": [draft]}})
    fixture = cli._FixtureCliRunner(reply)

    def invoke(self: Any, provider: CliProvider, *args: Any, **kwargs: Any) -> Any:
        return fixture.invoke(provider, *args, **kwargs)

    monkeypatch.setattr(cli.SubprocessCliRunner, "invoke", invoke)
    options = ["--catalog-file", path, "--campaign-id", "wq_first", "--check-account", RC]
    result = run("w1", "--live", *options)
    assert result["candidate_count"] == 1
    assert server.posted[0]["regular"] == "rank(ts_mean(implied_volatility_call_30, 5))"


CATALOG_KEYS = """status path collected_at_utc operators fields datasets failed_datasets
    missing_dataset_count settings_error fields_in_two_datasets requests elapsed_seconds"""
EVOLVE_KEYS = """mode campaign_id random_seed submittable unconfirmed report_path ledger_db
    stop_reason sims_requested attempts sims_for_search sims_for_robustness sim_slots_consumed
    distinct_hypotheses distinct_niches by_kind rounds trials skipped_before_simulation reported
    prior_checks prior_checks_outside_grammar rejected_w1_seeds excluded_operators excluded_fields
    settings_search fixed_settings unusable_templates categories_without_template"""
CORRELATION_KEYS = """alpha_id account_alias lifecycle_state source is_summary_fallback reason
    self_corr prod_corr correlation_limits failed_names warnings corr_blocked_ids check_details
    expression most_correlated metrics settings sim_slots_consumed ledger_db"""


def test_keys_that_scripts_rely_on(
    brain: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Wire
) -> None:
    _, run = brain(*[passing(warnings=False)] * 3)
    assert run("login", "--account", RC) == {"account": RC, "status": "authenticated"}
    collected = run("catalog", *LIVE)
    assert collected.keys() == set(CATALOG_KEYS.split())
    result = run(*evolve(collected))
    assert result.keys() == {*EVOLVE_KEYS.split(), "report_error"}
    result = run("correlation", *LIVE, "--alpha-id", "A1")
    assert result.keys() == set(CORRELATION_KEYS.split())
    (listed,) = run("status")["catalogs"]["finished"]
    assert listed["path"] == collected["path"]

    # A dataset that failed: exit code 1, but the JSON and the usable file are there.
    complete = LiveBrain.rows

    def short(kind: str, dataset: str | None) -> list[dict[str, Any]]:
        rows = complete(kind, dataset)
        return rows[1:] if dataset == "option8" else rows

    monkeypatch.setattr(LiveBrain, "rows", staticmethod(short))
    partial = run("catalog", *LIVE, code=1)
    assert partial["status"] == "INCOMPLETE" and list(partial["failed_datasets"]) == ["option8"]
    assert load_catalog(Path(partial["path"])).missing_datasets == ("option8",)

    # A command that is refused prints nothing on stdout.
    assert wire.run(["correlation", *LIVE, "--alpha-id", "not-an-id"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "alpha id" in captured.err


@pytest.mark.parametrize("warnings", [False, True])
def test_pass_above_its_own_correlation_limit_is_refused_live(brain: Any, warnings: bool) -> None:
    result = passing(warnings=warnings)
    result["checks"].append(
        {"name": "POWER_POOL_CORRELATION", "result": "PASS", "value": 0.5387, "limit": 0.5}
    )
    server, run = brain(*[result] * 3)
    output = run(*evolve(run("catalog", *LIVE)))
    assert {t["state"] for t in output["trials"]} == {"CHECK_UNVERIFIED"}
    assert all("POWER_POOL_CORRELATION 0.5387 >= 0.5" in t["reason"] for t in output["trials"])
    assert not any(t["measured"] or t["parents"] for t in output["trials"])
    assert output["submittable"] == [] and output["unconfirmed"] == []
    assert len(server.posted) == 3


@pytest.mark.parametrize("lost_at", [1, 2])
@pytest.mark.parametrize("failure", ["poll", "ledger"])
def test_accepted_simulation_that_raises_is_counted_and_shown(
    brain: Any, monkeypatch: pytest.MonkeyPatch, failure: str, lost_at: int
) -> None:
    server, run = brain(*[passing(warnings=False)] * 3)
    collected = run("catalog", *LIVE)
    calls: list[int] = []

    def broken(real: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == lost_at:
                raise OSError("disk full")
            return real(*args, **kwargs)

        return wrapper

    owner, name = (
        (SafeWqbSessionFacade, "poll_once")
        if failure == "poll"
        else (WQZoneCLedgerMirror, "record_evaluation")
    )
    monkeypatch.setattr(owner, name, broken(getattr(owner, name)))
    output = run(*evolve(collected), code=1)
    assert len(server.posted) == lost_at
    assert output["attempts"] == output["sim_slots_consumed"] == lost_at
    assert sum(kind["trials"] for kind in output["by_kind"].values()) == lost_at
    (trial,) = output["trials"]
    lost = trial if lost_at == 1 else trial["robustness"]["neighbours"][0]
    assert (lost["accepted"], lost["error_kind"], lost["measured"]) == (True, "lost", False)
    assert lost["expression"] == server.posted[-1]["regular"]
    assert lost["locations"] == [f"{SIM}/{lost_at}"] and "disk full" in lost["error"]
    assert bool(lost["metrics"]) is (failure == "ledger")
    if lost_at == 2:
        assert trial["robustness"]["verdict"] == "NOT_FINISHED"
    assert "disk full" in output["run_error"]
    assert output["submittable"] == [] and output["unconfirmed"] == []
