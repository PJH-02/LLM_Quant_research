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

from adapters.genomic_wqb import brain_reads, headless_runner, module_guard, vault
from core.contracts import CliProvider, ZoneId
from registry.ledger import AppendOnlyLedger
from silos.worldquant import cli
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from silos.worldquant.sim_settings import DEFAULT_SETTINGS
from tests.wq_official import correlation_body, with_required_checks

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


def described(
    checks: list[dict[str, Any]],
    settings: dict[str, Any] = DEFAULT_SETTINGS,
    code: str = "rank(-returns)",
) -> dict[str, Any]:
    """The parts of GET /alphas/A1 that are read."""
    identity = {"id": "A1", "type": "REGULAR", "regular": {"code": code}, "settings": settings}
    return {**identity, "is": {**METRICS, "checks": checks}}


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

    def correlations(self, own: Any = 0.23, prod: Any = 0.31) -> None:
        self.add("GET", ALPHA + "/correlations/self", body=correlation_body(own))
        self.add("GET", ALPHA + "/correlations/prod", body={"max": prod})

    def simulation(
        self,
        check: dict[str, Any],
        *,
        own: Any = 0.23,
        prod: Any = 0.31,
        harvest: dict[str, Any] = PASS,
        settings: dict[str, Any] = DEFAULT_SETTINGS,
        code: str = "rank(-returns)",
    ) -> None:
        self.add("OPTIONS", SIM)
        self.add("POST", SIM, 201, Location="/simulations/1")
        self.add("GET", SIM + "/1", body={"progress": 0.5}, **{"Retry-After": "1"})
        self.add("GET", SIM + "/1", body={"status": "WARNING", "alpha": "A1"})
        self.add("GET", ALPHA, body=described([harvest], settings, code))
        self.correlations(own, prod)
        self.add("GET", ALPHA + "/check", 429)
        self.add("GET", ALPHA + "/check", body=check)


class Clock:
    """Sleeping only moves this clock, so waits can be asserted."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    for module in (brain_reads, headless_runner):
        monkeypatch.setattr(module, "time", clock)
    return clock


@pytest.fixture
def wire(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    clock: Clock,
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
    wire.add("POST", PERSONA, 403)  # not finished yet, so the link is shown as before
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


def _challenge(wire: Wire) -> None:
    """A login that ended at the link, as when the broker window is closed."""
    headers = {
        "WWW-Authenticate": "Persona",
        "Location": "persona" + INQUIRY,
        "Set-Cookie": "challenge=synthetic; Path=/",
    }
    wire.add("POST", AUTH, 401, **headers)
    assert wire.run(LOGIN) == 1
    assert list(wire.zone.rglob("*.pending"))


def test_a_face_check_finished_after_the_login_ended_is_kept(
    wire: Wire, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)  # no link can be shown
    _challenge(wire)
    wire.add("POST", PERSONA, 201, **{"Set-Cookie": "t=synthetic; Path=/"})
    wire.add("GET", AUTH, body={"token": {"expiry": 3600}})
    capsys.readouterr()
    assert wire.run(LOGIN) == 0  # no new challenge and no link
    output = capsys.readouterr()
    assert "inq_example" not in output.out + output.err and "authenticated" in output.out
    assert json.loads(wire.sent[1].body) == {"inquiry": "inq_example"}
    assert "challenge=synthetic" in wire.sent[1].headers["Cookie"]
    assert not list(wire.zone.rglob("*.pending"))
    wire.add("OPTIONS", SIM)
    assert wire.run(LOGIN) == 0
    assert "t=synthetic" in wire.sent[-1].headers["Cookie"]


def test_an_expired_face_check_gets_a_new_challenge(
    wire: Wire, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    _challenge(wire)
    wire.add("POST", PERSONA, 410)
    wire.add("OPTIONS", SIM, 401)  # and the session is not valid either
    wire.add("POST", AUTH, 201, {"token": {"expiry": 3600}}, **{"Set-Cookie": "t=new; Path=/"})
    assert wire.run(LOGIN) == 0
    assert "authenticated" in capsys.readouterr().out


def test_only_a_login_completes_a_pending_face_check(
    wire: Wire, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    _challenge(wire)
    assert wire.run(CHECK) == 1  # an unexpected request would fail in the wire
    assert "Persona pending" in capsys.readouterr().err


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
        ({}, 0.24, "SUBMITTABLE"),
        ({"required_checks": ["LOW_TURNOVER"]}, None, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"]}, False, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"]}, 0.8, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"], "fallback": True}, 0.1, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"], "status": "PENDING"}, 0.1, "CHECK_UNVERIFIED"),
        ({"required_checks": ["LOW_TURNOVER"]}, 0.1, "SUBMITTABLE"),
        ({"required_checks": ["NEW_CHECK"]}, 0.1, "CHECK_UNVERIFIED"),
        ({"required_checks": "LOW_TURNOVER"}, 0.1, "CHECK_UNVERIFIED"),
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
    wire.simulation(with_required_checks({"is": {"checks": [PASS]}, **extra}), prod=prod)
    assert wire.run(CHECK) == 0
    assert json.loads(capsys.readouterr().out)["lifecycle_state"] == expected


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (400, "Unknown field example"),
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
    monkeypatch.setattr(headless_runner, "_POLL_DEADLINE_SEC", 0)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 201, Location="/simulations/1")
    wire.add("GET", SIM + "/1", body={"progress": 0.5})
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
    wire.simulation({"is": {"checks": [PASS]}}, code="rank(ts_mean(returns, 3))")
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
        assert isinstance(provider, CliProvider)
        return fixture.invoke(provider, *args, **kwargs)

    monkeypatch.setattr(cli.SubprocessCliRunner, "invoke", invoke)
    assert wire.run(["w1", "--live", "--campaign-id", "wq_first", "--check-account", RC]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["candidate_count"] == 2
    assert result["check"]["expression"] == "rank(ts_mean(returns, 3))"
    assert json.loads(wire.sent[2].body)["regular"] == result["check"]["expression"]


REAL = json.loads(
    (Path(__file__).parents[1] / "fixtures/wq/real_checks_usa_d1.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize(
    ("name", "state", "failed"),
    [
        ("check1", "CHECKS_FAIL", ["LOW_SHARPE", "LOW_FITNESS", "HIGH_TURNOVER"]),
        (
            "check3",
            "CORR_BLOCKED",
            ["LOW_SHARPE", "LOW_FITNESS", "SELF_CORRELATION", "LOW_2Y_SHARPE"],
        ),
    ],
)
def test_real_check_lists_give_a_final_verdict_without_waiting(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    clock: Clock,
    name: str,
    state: str,
    failed: list[str],
) -> None:
    real = REAL[name]
    pending = {"name": "SELF_CORRELATION", "result": "PENDING"}
    wire.login(capsys)
    wire.simulation(
        {"is": {"checks": real["checks"]}},
        own=real["self_corr"],
        prod=real["prod_corr"],
        harvest=pending,
    )
    assert wire.run(CHECK) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["lifecycle_state"] == state and result["source"] == "OFFICIAL"
    assert result["failed_names"] == failed
    assert all(item in result["reason"] for item in failed)
    assert "verification_errors" not in result  # a provisional PENDING harvest is no error
    assert clock.sleeps == [
        5.0,
        5.0,
    ]  # one poll and the 429 of /check, no wait for the open correlation


def _pending(*names: str) -> dict[str, Any]:
    checks = [{"name": name, "result": "PENDING"} for name in names]
    return {"is": with_required_checks({"checks": checks})}


def test_check_is_read_again_until_the_correlation_is_official(
    wire: Wire, capsys: pytest.CaptureFixture[str], clock: Clock
) -> None:
    wire.login(capsys)
    wire.simulation(_pending("SELF_CORRELATION", "PROD_CORRELATION"))
    wire.add("GET", ALPHA + "/check", body=_pending("PROD_CORRELATION"))
    wire.add("GET", ALPHA + "/check", body=_pending())
    assert wire.run(CHECK) == 0
    assert json.loads(capsys.readouterr().out)["lifecycle_state"] == "SUBMITTABLE"
    assert clock.sleeps == [5.0, 5.0, 15.0, 15.0]


def test_waiting_for_the_correlation_is_bounded_and_low_numbers_do_not_pass(
    wire: Wire, capsys: pytest.CaptureFixture[str], clock: Clock
) -> None:
    wire.login(capsys)
    wire.simulation(_pending("PROD_CORRELATION"), own=0.01, prod=0.01)
    for _ in range(15):
        wire.add("GET", ALPHA + "/check", body=_pending("PROD_CORRELATION"))
    assert wire.run(CHECK) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["lifecycle_state"] == "CHECKS_PENDING" and "PROD_CORRELATION" in result["reason"]
    assert (
        clock.now == 235
    )  # 5 s of polling, and then the next pause would reach the 240 s of one alpha


def _ledger_events(wire: Wire, event_type: str) -> list[dict[str, Any]]:
    ledger = AppendOnlyLedger(wire.zone / "zone_c_ledger.sqlite", ZoneId.ZONE_C)
    ledger.initialize()
    return ledger.query_events(filters={"event_type": event_type})


def test_accepted_simulation_is_recorded_and_charged_when_the_session_expires(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.login(capsys)
    for used in (1, 2):  # a second command is a new process: the count must not restart
        wire.add("OPTIONS", SIM)
        wire.add("POST", SIM, 201, Location=f"/simulations/{used}?token=private")
        for _ in range(2):  # the pinned client gives a refresh race one more try
            wire.add("GET", f"{SIM}/{used}?token=private", 401)
        # No DELETE: the simulation goes on, so its result can still be read after a login.
        assert wire.run(CHECK) == 1
        error = capsys.readouterr().err
        assert (
            "Session expired" in error and f"/simulations/{used}." in error and "recover" in error
        )
        assert "private" not in error
        events = _ledger_events(wire, "WQ_SIM_ACCEPTED")
        payloads = [json.loads(event["payload_json"]) for event in events]
        assert [item["location"] for item in payloads] == [
            f"/simulations/{n}" for n in range(1, used + 1)
        ]
        assert {item["account"] for item in payloads} == {RC}
        settled = [json.loads(e["payload_json"]) for e in _ledger_events(wire, "SETTLE")]
        assert [item["wq_sim_slots"] for item in settled] == [1] * used
        ledger = AppendOnlyLedger(wire.zone / "zone_c_ledger.sqlite", ZoneId.ZONE_C)
        ledger.initialize()
        assert WQZoneCLedgerMirror(ledger).simulations_today(RC) == used


def test_refused_simulation_is_free_and_waits_only_so_long(
    wire: Wire, capsys: pytest.CaptureFixture[str], clock: Clock
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    for _ in range(3):
        wire.add("POST", SIM, 429, **{"Retry-After": "600"})
    wire.add("POST", SIM, 429, **{"Retry-After": "7"})
    assert wire.run(CHECK) == 1
    error = capsys.readouterr().err
    assert "HTTP 429, for 30 minutes" in error and "browser" in error
    assert clock.sleeps == [600.0] * 3
    assert _ledger_events(wire, "WQ_SIM_ACCEPTED") == []
    settled = [json.loads(e["payload_json"]) for e in _ledger_events(wire, "SETTLE")]
    assert [item["wq_sim_slots"] for item in settled] == [0] * 4


def test_a_simulation_waits_for_a_slot_and_then_runs(
    wire: Wire, capsys: pytest.CaptureFixture[str], clock: Clock
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 429, **{"Retry-After": "90"})
    wire.add("POST", SIM, 201, Location="/simulations/1")
    wire.add("GET", SIM + "/1", body={"status": "COMPLETE", "alpha": "A1"})
    wire.add("GET", ALPHA, body=described([PASS]))
    wire.correlations()
    wire.add("GET", ALPHA + "/check", body=_pending())
    assert wire.run(CHECK) == 0
    assert json.loads(capsys.readouterr().out)["sim_slots_consumed"] == 1
    assert clock.sleeps == [90.0]


RECOVER = ["recover", "--live", "--account", RC]


def test_an_interrupted_simulation_is_read_later_without_a_new_one(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 201, Location="/simulations/1")
    for _ in range(2):
        wire.add("GET", SIM + "/1", 401)
    assert wire.run(CHECK) == 1

    def recover(*answers: tuple[int, Any, dict[str, str]]) -> dict[str, Any]:
        wire.add("OPTIONS", SIM)
        for code, body, headers in answers:
            wire.add("GET", SIM + "/1", code, body, **headers)
        capsys.readouterr()
        assert wire.run(RECOVER) == 0
        result: dict[str, Any] = json.loads(capsys.readouterr().out)
        assert result["sim_slots_consumed"] == 0
        return result

    (row,) = recover((200, {"progress": 0.4}, {"Retry-After": "5"}))["simulations"]
    assert row["status"] == "RUNNING" and row["expression"] == "rank(-returns)"
    (row,) = recover((404, None, {}))["simulations"]
    assert row["status"] == "NOT_READABLE" and "404" in row["reason"]
    (row,) = recover((401, None, {}))["simulations"]
    assert row["status"] == "NOT_READ" and "401" in row["reason"]

    wire.add("OPTIONS", SIM)
    wire.add("GET", SIM + "/1", body={"status": "COMPLETE", "alpha": "A1"})
    wire.add("GET", ALPHA, body=EXISTING)
    wire.add("GET", ALPHA, body=EXISTING)
    wire.correlations()
    wire.add("GET", ALPHA + "/check", body=_pending())
    capsys.readouterr()
    assert wire.run(RECOVER) == 0
    (row,) = json.loads(capsys.readouterr().out)["simulations"]
    assert (row["status"], row["lifecycle_state"], row["alpha_id"]) == (
        "JUDGED",
        "SUBMITTABLE",
        "A1",
    )
    assert row["metrics"]["Sharpe"] == 0.72
    assert recover()["simulations"] == []  # read once, then closed
    assert [r.method for r in wire.sent if r.path_url == SIM].count("POST") == 1


def test_recover_judges_nothing_twice_and_closes_failures(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.login(capsys)
    ledger = AppendOnlyLedger(wire.zone / "zone_c_ledger.sqlite", ZoneId.ZONE_C)
    ledger.initialize()
    mirror = WQZoneCLedgerMirror(ledger)
    wire.simulation({"is": {"checks": [PASS, {"name": "LOW_SHARPE", "result": "FAIL"}]}})
    assert wire.run(CHECK) == 0
    assert mirror.open_simulations(RC) == []
    for name in ("a", "b"):  # accepted, and then the process was killed
        mirror.record_simulation(
            RC,
            f"{SIM}/{name}",
            accepted_at_utc="2026-01-01T00:00:00Z",
            reservation_id=name,
            campaign_id="c",
            expression="rank(-returns)",
            settings=dict(DEFAULT_SETTINGS),
        )
    wire.add("OPTIONS", SIM)
    wire.add("GET", SIM + "/a", body={"status": "COMPLETE", "alpha": "A1"})
    wire.add("GET", SIM + "/b", body={"status": "ERROR", "message": "Unknown field"})
    capsys.readouterr()
    assert wire.run(RECOVER) == 0
    first, second = json.loads(capsys.readouterr().out)["simulations"]
    assert first["status"] == "ALREADY_RECORDED" and first["alpha_id"] == "A1"
    assert second["status"] == "FAILED" and "Unknown field" in second["reason"]
    assert mirror.open_simulations(RC) == []


CORRELATION = ["correlation", "--live", "--account", RC, "--alpha-id", "A1"]
SETTINGS = {"region": "USA", "universe": "TOP3000", "delay": 1}
EXISTING = {
    "id": "A1",
    "type": "REGULAR",
    "settings": dict(DEFAULT_SETTINGS),
    "regular": {"code": "rank(-returns)"},
    "is": {**METRICS, "checks": [PASS]},
}


def test_correlation_judges_an_existing_alpha_without_simulating(
    wire: Wire, capsys: pytest.CaptureFixture[str], clock: Clock
) -> None:
    wire.login(capsys)
    for _ in range(2):
        wire.add("OPTIONS", SIM)
        wire.add("GET", ALPHA, body=EXISTING)
        wire.add("GET", ALPHA, body=EXISTING)
        # The alpha itself and a 429 with Retry-After must not disturb the result.
        wire.add("GET", ALPHA + "/correlations/self", 429, **{"Retry-After": "7"})
        body = correlation_body(1.0, ("A1", 1.0), ("B2", 0.74), ("C3", 0.2))
        wire.add("GET", ALPHA + "/correlations/self", body=body)
        wire.add("GET", ALPHA + "/correlations/prod", body={}, **{"Retry-After": "2"})
        wire.add("GET", ALPHA + "/correlations/prod", body={"max": 0.31})
        wire.add("GET", ALPHA + "/check", body=_pending("SELF_CORRELATION"))
        for _ in range(15):
            wire.add("GET", ALPHA + "/check", body=_pending("SELF_CORRELATION"))
        assert wire.run(CORRELATION) == 0
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert clock.sleeps[:2] == [7.0, 2.0]
    assert result["lifecycle_state"] == "CORR_BLOCKED" and result["self_corr"] == 0.74
    assert "correlation endpoint" in result["reason"] and "Sharpe exception" in result["reason"]
    assert result["most_correlated"][0] == {"alpha_id": "B2", "correlation": 0.74}
    assert result["corr_blocked_ids"] == ["B2"]
    assert result["correlation_limits"]["SELF_CORRELATION"] == 0.7
    assert "alpha itself" in result["self_corr_note"]
    assert result["sim_slots_consumed"] == 0 and result["expression"] == "rank(-returns)"
    assert not [request for request in wire.sent if request.path_url.startswith(SIM + "/")]
    assert [r.method for r in wire.sent if r.method == "POST"] == ["POST"]  # the login only
    ledger = AppendOnlyLedger(Path(result["ledger_db"]), ZoneId.ZONE_C)
    ledger.initialize()
    rows = ledger.query_events(table="wq_checks")
    assert [row["status"] for row in rows] == ["CORR_BLOCKED", "CORR_BLOCKED"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"settings": {**SETTINGS, "region": "GLB"}}, "reports region 'GLB'"),
        ({"settings": {**SETTINGS, "delay": 0}}, "reports delay '0'"),
        ({"type": "SUPER"}, "Only REGULAR"),
        ({"id": "Z9"}, "no settings"),
    ],
)
def test_correlation_refuses_an_alpha_of_another_grid(
    wire: Wire, capsys: pytest.CaptureFixture[str], change: dict[str, Any], message: str
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("GET", ALPHA, body={**EXISTING, **change})
    assert wire.run(CORRELATION) == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["", "A/1", "A1/../B2", "A1?x=1", "A 1", "A1\n", "가1", "A" * 33])
def test_correlation_validates_the_alpha_id(
    wire: Wire, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    assert wire.run([*CORRELATION[:-1], bad]) == 1
    assert "alpha id must be" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        ({"message": "See https://x.invalid/a"}, None, "message hidden: contained a link"),
        ({}, {"location": {"line": 1, "property": "regular"}}, '"property": "regular"'),
        ({"message": {"a": 1}}, None, "message hidden: it is a dict"),
        ({}, {"detail": "go to https://x.invalid"}, "detail: message hidden: contained a link"),
        ({}, {}, "BRAIN gave no reason (response fields: id, status)"),
    ],
)
def test_failed_simulation_says_why(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    first: dict[str, Any],
    second: dict[str, Any] | None,
    message: str,
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 201, Location="/simulations/1")
    wire.add("GET", SIM + "/1", body={"id": "1", "status": "FAIL", **first})
    if second is not None:
        wire.add("GET", SIM + "/1", body={"id": "1", "status": "FAIL", **second})
    assert wire.run(CHECK) == 1
    error = capsys.readouterr().err
    assert message in error and "x.invalid" not in error


def _get_paths(wire: Wire) -> list[str]:
    return [request.path_url for request in wire.sent if request.method == "GET"]


@pytest.mark.parametrize(
    ("status", "headers", "text"),
    [
        (429, {"Retry-After": "900"}, "BRAIN wants 900s more"),
        (401, {}, "HTTP 401"),
        (403, {}, "HTTP 403"),
    ],
)
@pytest.mark.parametrize("step", ["harvest", "self", "check"])
def test_a_terminal_answer_stops_every_further_read_of_the_alpha(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    status: int,
    headers: dict[str, str],
    text: str,
    step: str,
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("GET", ALPHA, body=EXISTING)
    paths = {"harvest": ALPHA, "self": ALPHA + "/correlations/self", "check": ALPHA + "/check"}
    if step != "harvest":
        wire.add("GET", ALPHA, body=EXISTING)
    if step == "check":
        wire.correlations()
    wire.add("GET", paths[step], status, **headers)
    assert wire.run(CORRELATION) == 1  # no official checks could be read
    assert text in capsys.readouterr().err
    assert _get_paths(wire)[-1] == paths[step] and not wire.queue


def test_all_waits_of_one_alpha_share_one_limit(
    wire: Wire, capsys: pytest.CaptureFixture[str], clock: Clock
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("GET", ALPHA, body=EXISTING)
    wire.add("GET", ALPHA, 429, **{"Retry-After": "80"})
    wire.add("GET", ALPHA, body=EXISTING)
    # Both correlations are still calculated after their share. /check is read all the same.
    wire.add("GET", ALPHA + "/correlations/self", body={}, **{"Retry-After": "100"})
    wire.add("GET", ALPHA + "/correlations/self", body={}, **{"Retry-After": "100"})
    wire.add("GET", ALPHA + "/correlations/prod", body={}, **{"Retry-After": "100"})
    wire.add("GET", ALPHA + "/check", 429, **{"Retry-After": "50"})
    wire.add("GET", ALPHA + "/check", body=_pending("SELF_CORRELATION"))
    assert wire.run(CORRELATION) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["lifecycle_state"] == "CHECKS_PENDING"
    assert clock.sleeps == [80.0, 100.0, 50.0] and clock.now <= 240


def test_a_wait_that_ends_too_late_sends_no_further_request(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("GET", ALPHA, body=EXISTING)
    wire.add("GET", ALPHA, 429, **{"Retry-After": "80"})
    # The PC slept, or woke the process late.
    monkeypatch.setattr(clock, "sleep", lambda seconds: setattr(clock, "now", clock.now + 900))
    assert wire.run(CORRELATION) == 1
    assert not wire.queue


def test_checks_in_dict_form_are_read_again_too(
    wire: Wire, capsys: pytest.CaptureFixture[str], clock: Clock
) -> None:
    done = {item["name"]: "PASS" for item in _pending()["is"]["checks"]}
    wire.login(capsys)
    wire.simulation({"is": {"checks": {**done, "SELF_CORRELATION": "PENDING"}}})
    wire.add("GET", ALPHA + "/check", body={"is": {"checks": done}})
    assert wire.run(CHECK) == 0
    assert json.loads(capsys.readouterr().out)["lifecycle_state"] == "SUBMITTABLE"
    assert 15.0 in clock.sleeps


def test_a_check_for_another_grid_is_refused(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.login(capsys)
    wire.simulation({**_pending(), "region": "EUR", "delay": 0})
    assert wire.run(CHECK) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["lifecycle_state"] == "CHECK_UNVERIFIED"
    assert "region differs from the requested simulation" in result["reason"]
    assert "EUR" not in json.dumps(result)


def test_an_unusable_alpha_id_from_polling_is_refused(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 201, Location="/simulations/1")
    wire.add("GET", SIM + "/1", body={"status": "COMPLETE", "alpha": "A1/../B2"})
    assert wire.run(CHECK) == 1
    error = capsys.readouterr().err
    assert "no usable alpha id" in error and "/simulations/1, 1 slot used" in error


@pytest.mark.parametrize(
    ("body", "text"),
    [
        ({"message": "see https://x.invalid"}, "message hidden: contained a link"),
        ({"detail": {"field": "regular"}}, "message hidden: it is a dict"),
        ({"message": "Unknown field"}, "Unknown field"),
    ],
)
def test_a_rejected_simulation_says_when_text_was_hidden(
    wire: Wire, capsys: pytest.CaptureFixture[str], body: dict[str, Any], text: str
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 400, body)
    assert wire.run(CHECK) == 1
    assert text in capsys.readouterr().err


@pytest.mark.parametrize("failure", ["ledger", "poll", "interrupt"])
def test_every_failure_after_acceptance_shows_the_location(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    wire.login(capsys)
    wire.add("OPTIONS", SIM)
    wire.add("POST", SIM, 201, Location="/simulations/1")

    def broken(*args: Any, **kwargs: Any) -> Any:
        if failure == "interrupt":
            raise KeyboardInterrupt
        raise OSError("disk full")

    if failure == "ledger":
        monkeypatch.setattr(WQZoneCLedgerMirror, "record_simulation", broken)
    else:
        monkeypatch.setattr(headless_runner.SafeWqbSessionFacade, "poll_once", broken)
    if failure == "interrupt":
        with pytest.raises(KeyboardInterrupt) as caught:
            wire.run(CHECK)
        assert "/simulations/1, 1 slot used" in caught.value.__notes__[0]
    else:
        assert wire.run(CHECK) == 1
        error = capsys.readouterr().err
        assert "OSError: disk full (accepted by BRAIN as /simulations/1, 1 slot used)" in error
    recorded = _ledger_events(wire, "WQ_SIM_ACCEPTED")
    assert len(recorded) == (0 if failure == "ledger" else 1)
    (settled,) = _ledger_events(wire, "SETTLE")
    assert json.loads(settled["payload_json"])["wq_sim_slots"] == 1
