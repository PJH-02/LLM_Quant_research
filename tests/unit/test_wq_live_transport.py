"""Exercise pinned parsing and persistence with synthetic HTTPS responses only."""

from __future__ import annotations

import io
import json
import sys
from collections import deque
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests

from adapters.genomic_wqb import module_guard, vault
from core.contracts import CliProvider, ZoneId
from registry.ledger import AppendOnlyLedger
from silos.worldquant import cli

RC = "wq_rc_main"
LOGIN = ["login", "--account", RC]
CHECK = ["check", "--live", "--account", RC]
AUTH = "/authentication"
SIM = "/simulations"
PERSONA = "/authentication/persona"
ALPHA = "/alphas/A1"
INQUIRY = "?inquiry=inq_example"
LINK = "https://worldquantbrain.withpersona.com/verify?inquiry-id=inq_example"
METRICS = {"sharpe": 0.72, "fitness": 0.42, "returns": 0.09, "drawdown": 0.15, "turnover": 0.5}
PASS = {"name": "LOW_TURNOVER", "value": 0.5, "limit": 0.01, "result": "PASS"}
pytestmark = pytest.mark.skipif(
    not (module_guard.default_wqb_root() / "server/wqb_api.py").is_file(),
    reason="requires the pinned read-only GenomicWQB checkout",
)


class Wire:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.zone = root / "zone_c"
        self.queue: deque[tuple[str, str, int, Any, dict[str, str]]] = deque()
        self.sent: list[requests.PreparedRequest] = []

    def add(
        self, method: str, path: str, code: int = 200, body: Any = None, **headers: str
    ) -> None:
        self.queue.append((method, path, code, body, headers))

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        url = urlsplit(request.url or "")
        if not self.queue:
            pytest.fail("Unexpected HTTP request")
        method, path, code, body, headers = self.queue.popleft()
        if (request.method, url.netloc, request.path_url) != (
            method,
            "api.worldquantbrain.com",
            path,
        ):
            pytest.fail(f"Expected {method} {path}, got {request.method} {url.path}")
        self.sent.append(request)
        if code == 0:
            raise requests.Timeout("synthetic timeout")
        msg = Message()
        for key, value in headers.items():
            msg[key] = value
        res = requests.Response()
        res.status_code = code
        res.request = request
        res.url = request.url or ""
        res.headers.update({"Content-Type": "application/json", **headers})
        res.raw = SimpleNamespace(_original_response=SimpleNamespace(msg=msg))
        res._content = json.dumps(body if body is not None else {}).encode("utf-8")
        res._content_consumed = True
        return res

    def run(self, args: list[str]) -> int:
        return cli.main([*args, "--override-root", str(self.root)])

    def login(self, capsys: pytest.CaptureFixture[str]) -> None:
        self.add(
            "POST", AUTH, 201, {"token": {"expiry": 3600}}, **{"Set-Cookie": "t=synthetic; Path=/"}
        )
        assert self.run(LOGIN) == 0
        assert "authenticated" in capsys.readouterr().out

    def simulation(
        self, check: dict[str, Any], *, prod: Any = 0.31, harvest: dict[str, Any] = PASS
    ) -> None:
        self.add("OPTIONS", SIM)
        self.add("POST", SIM, 201, Location="/simulations/1")
        self.add("GET", SIM + "/1", body={"progress": 0.5}, **{"Retry-After": "1"})
        self.add("GET", SIM + "/1", body={"status": "WARNING", "alpha": "A1"})
        self.add("GET", ALPHA, body={"is": {**METRICS, "checks": [harvest]}})
        self.add("GET", ALPHA + "/check", 429)
        self.add("GET", ALPHA + "/check", body=check)
        self.add("GET", ALPHA + "/correlations/self", body={"records": [[0.14], [0.23]]})
        self.add("GET", ALPHA + "/correlations/prod", body={"max": prod})


@pytest.fixture
def wire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Iterator[Wire]:
    wire = Wire(tmp_path / "zones")
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", wire.send)
    monkeypatch.setattr(cli.SubprocessCliRunner, "invoke", lambda *a, **k: pytest.fail("real CLI"))
    api = module_guard.load_pure_module("wqb_api")
    monkeypatch.setattr(
        api,
        "_time",
        SimpleNamespace(time=api._time.time, monotonic=api._time.monotonic, sleep=lambda _: None),
    )
    args = ["--override-root", str(wire.root)]
    assert vault.main(["init-key", *args]) == 0
    private = iter(("test@example.invalid", "synthetic-password"))
    monkeypatch.setattr(vault.getpass, "getpass", lambda prompt: next(private))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert vault.main(["add-account", "--alias", RC, *args]) == 0
    output = capsys.readouterr()
    assert "test@example.invalid" not in output.out and "synthetic-password" not in output.out
    yield wire
    assert not wire.queue


def test_persona_reuses_pending_and_completes_once(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    wire.add(
        "POST",
        AUTH,
        401,
        **{
            "WWW-Authenticate": "Persona",
            "Location": "persona" + INQUIRY,
            "Set-Cookie": "challenge=synthetic; Path=/",
        },
    )
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    assert wire.run(LOGIN) == 1
    assert "Persona pending" in capsys.readouterr().err
    assert wire.run(CHECK) == 1
    assert "Persona pending" in capsys.readouterr().err
    wire.add("GET", PERSONA + INQUIRY, 302, Location=LINK)
    wire.add("POST", PERSONA, 403)
    wire.add("POST", PERSONA, 201, **{"Set-Cookie": "t=synthetic; Path=/"})
    wire.add("GET", AUTH, body={"token": {"expiry": 3600}})
    terminal = io.StringIO("\n\n")
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", terminal)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    assert wire.run(LOGIN) == 0
    output = capsys.readouterr()
    assert output.err.count(LINK) == 1 and "inq_example" not in output.out + caplog.text
    assert json.loads(wire.sent[3].body) == {"inquiry": "inq_example"}
    assert "challenge=synthetic" in wire.sent[3].headers["Cookie"]
    assert not list(wire.zone.rglob("*.pending"))
    wire.add("OPTIONS", SIM)
    assert wire.run(LOGIN) == 0
    assert "t=synthetic" in wire.sent[-1].headers["Cookie"]


def test_expired_or_missing_session_never_mints(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    assert wire.run(CHECK) == 1
    assert "Not logged in" in capsys.readouterr().err
    wire.login(capsys)
    wire.add("OPTIONS", SIM, 401)
    assert wire.run(CHECK) == 1
    assert "session expired" in capsys.readouterr().err
    assert wire.run(["check", "--live", "--account", "wq_std_worker_1"]) == 1
    assert "forbidden" in capsys.readouterr().err


def test_diagnostic_checks_failed_metrics_and_records_details(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.login(capsys)
    fail = {"name": "LOW_SHARPE", "value": 0.72, "limit": 1.25, "result": "FAIL"}
    wire.simulation({"is": {"checks": [PASS, fail]}}, harvest=fail)
    assert wire.run(CHECK) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["lifecycle_state"] == "CHECKS_FAIL"
    assert result["check_details"] == [PASS, fail]
    assert result["metrics"]["Sharpe"] == 0.72
    assert result["self_corr"] == 0.23 and result["prod_corr"] == 0.31
    assert result["sim_slots_consumed"] == 1
    payload = json.loads(wire.sent[2].body)
    assert payload["regular"] == "rank(-returns)" and payload["type"] == "REGULAR"
    assert (
        payload["settings"]["universe"] == "TOP3000"
        and payload["settings"]["language"] == "FASTEXPR"
    )
    ledger = AppendOnlyLedger(Path(result["ledger_db"]), ZoneId.ZONE_C)
    ledger.initialize()
    (row,) = ledger.query_events(table="wq_checks")
    assert row["account"] == RC and row["alpha_id"] == "A1" and row["sharpe"] == 0.72
    assert "rank(-returns)" in str(row["payload_json"]) and "LOW_SHARPE" in str(row["payload_json"])
    assert ledger.query_events(table="wq_submission_history") == []


@pytest.mark.parametrize(
    ("extra", "prod", "expected"),
    [
        ({}, 0.24, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"]}, None, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"]}, False, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"]}, 0.8, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"], "fallback": True}, 0.1, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"], "status": "PENDING"}, 0.1, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"]}, 0.1, "SUBMITTABLE"),
    ],
)
def test_real_check_contract(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    extra: dict[str, Any],
    prod: float | None,
    expected: str,
) -> None:
    wire.login(capsys)
    wire.simulation({"is": {"checks": [PASS]}, **extra}, prod=prod)
    assert wire.run(CHECK) == 0
    assert json.loads(capsys.readouterr().out)["lifecycle_state"] == expected


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (400, "Unknown field example"),
        (429, "rate limit"),
        (0, "timed out"),
        (201, "Invalid operator"),
    ],
)
def test_useful_errors(
    wire: Wire, capsys: pytest.CaptureFixture[str], code: int, message: str
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, code, {"detail": "Unknown field example"}, Location="/simulations/1")
    if code == 201:
        wire.add("GET", SIM + "/1", body={"status": "ERROR", "message": message})
    assert wire.run(CHECK) == 1
    assert message in capsys.readouterr().err


def test_poll_deadline_and_rejected_location(
    wire: Wire, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    wire.login(capsys)
    monkeypatch.setattr(module_guard.load_pure_module("wqb_api"), "_POLL_DEADLINE_S", 0)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 201, Location="/simulations/1")
    wire.add("DELETE", SIM + "/1", 204)
    assert wire.run(CHECK) == 1
    assert "TIMEOUT" in capsys.readouterr().err
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 201, Location="https://example.invalid/simulations/1")
    assert wire.run(CHECK) == 1
    assert "Invalid BRAIN simulation Location" in capsys.readouterr().err


def test_missing_checks_are_recorded_and_reported(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.login(capsys)
    wire.simulation({})
    assert wire.run(CHECK) == 1
    assert "No official checks" in capsys.readouterr().err
    ledger = AppendOnlyLedger(wire.zone / "zone_c_ledger.sqlite", ZoneId.ZONE_C)
    ledger.initialize()
    (row,) = ledger.query_events(table="wq_checks")
    assert row["status"] == "CHECK_UNVERIFIED"


def test_w1_checks_first_candidate_using_defaults(
    wire: Wire, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    wire.login(capsys)
    wire.simulation({"is": {"checks": [PASS]}})
    draft = {
        "economic_idea": "Temporary price pressure reverses.",
        "fields": ["returns"],
        "operators": ["rank", "ts_mean"],
        "expression_template": "rank(ts_mean(returns, {d}))",
        "parameter_slots": {"d": [3, 5]},
        "expected_behavior": "Rank short-term returns.",
        "family": "flow",
        "source_atom_ids": ["M-FORCED-FLOW-001"],
    }
    fixture = cli._FixtureCliRunner(
        json.dumps({"status": "OK", "artifact": {"templates": [draft]}})
    )

    def invoke(self: Any, provider: CliProvider, *args: Any, **kwargs: Any) -> Any:
        assert provider in (CliProvider.CLAUDE, CliProvider.CODEX)
        return fixture.invoke(provider, *args, **kwargs)

    monkeypatch.setattr(cli.SubprocessCliRunner, "invoke", invoke)
    assert wire.run(["w1", "--live", "--campaign-id", "wq_first", "--check-account", RC]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["candidate_count"] == 2
    assert result["check"]["expression"] == "rank(ts_mean(returns, 3))"
    assert json.loads(wire.sent[2].body)["regular"] == result["check"]["expression"]
