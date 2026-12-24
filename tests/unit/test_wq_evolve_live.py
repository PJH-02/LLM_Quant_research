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
from core.contracts import CliProvider, ZoneId
from registry.ledger import AppendOnlyLedger
from silos.worldquant import cli
from silos.worldquant.catalog import load_catalog
from silos.worldquant.evolve import EvolveEngine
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
            return dict(json.loads(capsys.readouterr().out))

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
        "measured": 2,
        "passes": 0,
        "median_sharpe": None,
    }

    # Everything passed except a warning that nobody has explained yet: shown, never a success.
    (open_one,) = result["unconfirmed"]
    assert open_one["alpha_id"] == third["alpha_id"] == "A3" and not third["measured"]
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
    # OPTIONS /simulations is how the pinned client asks whether the session is still valid.
    assert writes == [
        ("POST", "/authentication"),
        *[("OPTIONS", SIM)] * 2,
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
