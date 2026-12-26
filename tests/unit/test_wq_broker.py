from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from tests.unit.test_wq_auto_review_2 import killed
from tools import wq_broker as b


def request(name="status", **args):
    return {"command": name, "id": "job-1", "args": args}


def build(tmp_path, obj):
    return b.command(obj, "job-1", tmp_path, tmp_path / "seeds.json")


@pytest.mark.parametrize(
    "name, args, cost",
    [
        ("status", {}, 0),
        ("login", {}, 0),
        ("catalog", {"datasets": ["opt1", "pv1"], "delay": 0}, 0),
        ("check", {"expression": "rank(-returns)"}, 1),
        ("check", {"expression": "rank(close)", "collect_evidence": True}, 1),
        ("evolve", {"sims": 2, "catalog": "grid.json", "campaign_id": "test"}, 2),
        ("correlation", {"alpha_id": "abc123"}, 0),
        ("recover", {}, 0),
        ("catalog", {"add_settings_to": "grid.json"}, 0),
        (
            "check",
            {
                "expression": "rank(-returns)",
                "catalog": "grid.json",
                "settings": {"decay": 4, "neutralization": "SUBINDUSTRY", "truncation": 0.05}
                | {"pasteurization": "OFF", "unitHandling": "VERIFY", "nanHandling": "ON"},
            },
            1,
        ),
        (
            "evolve",
            {"sims": 9, "catalog": "grid.json", "campaign_id": "test"}
            | {"parallel": 3, "settings": {"decay": 0, "truncation": 1}},
            9,
        ),
    ],
)
def test_cli_contract(tmp_path, name, args, cost):
    from silos.worldquant.cli import build_parser

    (tmp_path / "grid.json").write_text("{}", encoding="utf-8")
    argv, actual = build(tmp_path, request(name, **args))
    parsed = build_parser().parse_args([*argv, "--wqb-root", str(tmp_path)])
    assert parsed.command == name and cost == actual
    if name not in ("login", "status"):
        assert parsed.live and parsed.account == "wq_rc_main"
    if "settings" in args:  # the CLI reads back exactly the values of the request
        from silos.worldquant.cli import _given_settings

        assert _given_settings(parsed) == args["settings"]
    assert getattr(parsed, "parallel", None) == args.get("parallel")
    for key, option in (("catalog", "catalog_file"), ("add_settings_to", "add_settings_to")):
        if key in args:
            assert getattr(parsed, option) == tmp_path / args[key]


def test_the_argument_table_fits_the_cli():
    """No CLI command or option is forgotten, and the fixed numbers are those of the policy."""
    from silos.worldquant.account_router import _parse_accounts
    from silos.worldquant.cli import build_parser
    from silos.worldquant.sim_settings import DEFAULT_SETTINGS

    assert b.GRID | b.SETTINGS.keys() == DEFAULT_SETTINGS.keys()
    accounts = _parse_accounts(Path(b.__file__).parents[1] / "policies/wq_accounts.yaml")
    assert accounts[b.ACCOUNT].max_concurrent_sims == b.PARALLEL_MAX

    renamed = {"setting": "settings", "catalog_file": "catalog", "seeds_file": "seeds"}
    # Set by the broker or by nobody: paths and the offline mode are not for a request.
    config = {"zones_config", "override_root", "accounts_config", "budget_defaults"}
    config |= {"routing_config", "wqb_root", "ledger_db", "budget_db"}
    kept_back = config | {"help", "live", "out", "offline_fixture"}
    commands = build_parser()._subparsers._group_actions[0].choices
    assert commands.keys() - b.ARGUMENTS.keys() == {"w05", "w1", "w2"}
    for name, allowed in b.ARGUMENTS.items():
        options = {action.dest for action in commands[name]._actions} - kept_back
        if name == "check":  # only a person at the CLI may pay for a lost simulation again
            options.remove("repeat_lost")
        assert {renamed.get(option, option) for option in options} == allowed, name


@pytest.mark.parametrize(
    "obj",
    [
        request("submit"),
        request(["status"]),
        request() | {"cmd": "status"},
        request() | {"args": []},
        request() | {"id": "other"},
        request("login", account="other"),
        request("status", path="anything"),
        request("check", expression="--zones-config"),
        request("check", expression="x\nx"),
        request("check", expression="rank(close)", delay=True),
        request("check", expression="rank(close)", repeat_lost=True),
        request("check", expression="rank(close)", collect_evidence="yes"),
        request("correlation", alpha_id="a/../b"),
        request("catalog", datasets=["pv,other"]),
        request("catalog", datasets="pv1"),
        request("catalog", region="../"),
        request("catalog", universe="ABC\\foo"),
        request("evolve", campaign_id="x", catalog="grid.json", sims=True),
        request("evolve", campaign_id="x", catalog="grid.json", sims=0),
        request("evolve", campaign_id="x", catalog="grid.json", sims="2"),
        request("evolve", campaign_id="../", catalog="grid.json", sims=1),
        request("evolve", campaign_id="x", catalog="../grid.json", sims=1),
        request("evolve", campaign_id="x", catalog="C:grid.json", sims=1),
        request("evolve", campaign_id="x", catalog="grid.json", sims=1, seeds=["test"]),
        request("evolve", campaign_id="x", catalog="grid.json", sims=1, seeds_file="p"),
        *(
            request("evolve", campaign_id="x", catalog="grid.json", sims=1, parallel=value)
            for value in (0, 4, True, "2", 1.0, None)
        ),
        *(
            request("check", expression="rank(close)", settings=value)
            for value in (
                {"decay": -1},
                {"decay": 513},
                {"decay": 1.0},
                {"decay": True},
                {"decay": "4"},
                {"truncation": 1.01},
                {"truncation": float("nan")},
                {"truncation": "0.1"},
                {"neutralization": "industry"},
                {"neutralization": "A --wqb-root C:/"},
                {"neutralization": ["INDUSTRY"]},
                {"pasteurization": "on"},
                {"nanHandling": False},
                {"unitHandling": ""},
                {"nan_handling": "ON"},
                {"region": "USA"},
                {"language": "PYTHON"},
                ["decay=4"],
                None,
            )
        ),
        request("check", expression="rank(close)", catalog="../grid.json"),
        request("check", expression="rank(close)", catalog="C:/x/grid.json"),
        request("check", expression="rank(close)", catalog="missing.json"),
        request("check", expression="rank(close)", catalog="NUL.json"),
        request("check", expression="rank(close)", catalog_file="grid.json"),
        request("catalog", add_settings_to="..\\grid.json"),
        request("catalog", add_settings_to="grid.json", datasets=["pv1"]),
        request("catalog", add_settings_to="grid.json", region="USA"),
        request("catalog", settings={"decay": 4}),
        request("correlation", alpha_id="abc", settings={"decay": 4}),
        request("recover", alpha_id="abc"),
        request("recover", account="wq_std_worker_1"),
    ],
)
def test_reject(tmp_path, obj):
    (tmp_path / "grid.json").write_text("{}", encoding="utf-8")
    with pytest.raises((ValueError, FileNotFoundError)):
        build(tmp_path, obj)


def test_inline_seeds(tmp_path):
    (tmp_path / "grid.json").write_text("{}", encoding="utf-8")
    row = {
        "expression": "ts_rank(close,10)",
        "settings": {"region": "USA", "universe": "TOP3000", "delay": 1},
        "genome": {"source_atom_ids": ["a01"], "economic_idea": "short term reversal"},
    }
    obj = request("evolve", campaign_id="c", catalog="grid.json", sims=1, seeds=[row])
    argv, _ = build(tmp_path, obj)
    assert json.loads(Path(argv[-1]).read_text(encoding="utf-8")) == [row]
    row["genome"]["extra"] = "x"
    with pytest.raises(ValueError):
        build(tmp_path, obj)
    del row["genome"]["extra"]

    row["settings"] |= {"decay": 4, "neutralization": "SECTOR"}
    with pytest.raises(ValueError, match="settings_reason"):
        build(tmp_path, obj)
    row["genome"]["settings_reason"] = "a slow signal needs less smoothing"
    (tmp_path / "seeds.json").unlink()
    argv, _ = build(tmp_path, obj)
    assert json.loads(Path(argv[-1]).read_text(encoding="utf-8")) == [row]
    for change in ({"decay": "4"}, {"path": "C:/"}):
        bad = request("evolve", campaign_id="c", catalog="grid.json", sims=1)
        bad["args"]["seeds"] = [row | {"settings": row["settings"] | change}]
        with pytest.raises(ValueError):
            build(tmp_path, bad)
    del row["settings"]["delay"]
    with pytest.raises(ValueError, match="is missing"):
        build(tmp_path, obj)


def test_bounded_regular_files(tmp_path):
    path = tmp_path / "grid.json"
    path.write_bytes(b"ok")
    assert b.request_bytes(path) == b"ok"
    path.write_bytes(b"x" * (b.MAX_REQUEST + 1))
    with pytest.raises(ValueError):
        b.request_bytes(path)
    path.write_bytes(b"ok")
    (tmp_path / "alias").hardlink_to(path)
    with pytest.raises(ValueError):
        b.request_bytes(path)
    with pytest.raises(ValueError):
        build(tmp_path, request("evolve", campaign_id="c", catalog="grid.json", sims=1))
    with pytest.raises(ValueError):
        b.parse(b'{"id":"x","id":"x"}')


def test_reparse(tmp_path):
    path = tmp_path / "link.json"
    data = tmp_path / "file"
    data.write_bytes(b"ok")
    try:
        path.symlink_to(data)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege required")
        raise
    with pytest.raises((OSError, ValueError)):
        b.request_bytes(path)
    with pytest.raises(ValueError):
        build(tmp_path, request("evolve", campaign_id="c", catalog="link.json", sims=1))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction")
def test_junction(tmp_path):
    import _winapi

    directory = tmp_path / "data"
    directory.mkdir()
    (directory / "grid.json").write_bytes(b"ok")
    link = tmp_path / "redirect.json"
    _winapi.CreateJunction(str(directory), str(link))
    with pytest.raises((OSError, ValueError)):
        b.request_bytes(link)
    with pytest.raises(ValueError):
        build(link, request("evolve", campaign_id="c", catalog="grid.json", sims=1))


def test_export_round_trip(tmp_path):
    root = Path(b.__file__).parents[1]
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, encoding="utf-8"
    ).strip()
    pack = tmp_path / "objects"
    b.export(root, revision, pack, True)
    dest = tmp_path / "verified"
    with pack.open("rb") as stream:
        b.restore(stream, dest, True, revision)
    assert (dest / "src/silos/worldquant/cli.py").is_file()
    assert (dest / "uv.lock").is_file()
    assert not (dest / ".git").exists()


def test_fake_cli(tmp_path, capsys):
    cli = tmp_path / "src/silos/worldquant/cli.py"
    cli.parent.mkdir(parents=True)
    cli.write_text(
        "import json,sys\n"
        "def main(argv):\n"
        "    assert argv[0]=='status' and argv[1]=='--wqb-root'\n"
        "    print('older line', file=sys.stderr)\n"
        "    print('Not logged in or session expired. Run login --account x', file=sys.stderr)\n"
        "    print(json.dumps(dict(status='OK', password='private', cookie='private', "
        "metrics=dict(Sharpe=2.5,token='private'),run_error='https://withpersona.com/private')))\n"
        "    return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "silos.py").write_text("raise RuntimeError()", encoding="utf-8")
    site = tmp_path / ".venv/Lib/site-packages"
    site.mkdir(parents=True)
    (site / "bad.pth").write_text("import sys; sys.exit(1)\n", encoding="utf-8")
    script = tmp_path / "tools/wq_broker.py"
    script.parent.mkdir()
    script.write_bytes(Path(b.__file__).read_bytes())
    reply = b.run_cli(
        [sys.executable, "-I", "-S", str(script), "cli", "status"],
        tmp_path,
        lambda: False,
    )
    assert reply == {
        "exit_code": 1,
        "error": "LOGIN_REQUIRED",
        "error_text": "Not logged in or session expired. Run login --account x",
        "notices": [],
        "output": {
            "status": "OK",
            "metrics": {"Sharpe": 2.5},
            "run_error": b.HIDDEN,
            "omitted": ["cookie", "password"],
        },
    }
    assert "older line" in capsys.readouterr().out
    script.write_text("print('no json')", encoding="utf-8")
    argv = [sys.executable, "-I", "-S", str(script)]
    assert b.run_cli(argv, tmp_path, lambda: False)["error"] == "INVALID_OUTPUT"


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ("PolicyViolationError: Not logged in or session expired. Run login", "LOGIN_REQUIRED"),
        ("PolicyViolationError: Persona pending. Run login --account x", "LOGIN_REQUIRED"),
        ("PolicyViolationError: BRAIN HTTP 401. Check permissions or run", "LOGIN_REQUIRED"),
        ("PolicyViolationError: BRAIN HTTP 403. Check permissions or run", "ACCESS_DENIED"),
        ("PolicyViolationError: BRAIN concurrency or rate limit (HTTP 429).", "RATE_LIMITED"),
        ("PolicyViolationError: Account x has used its daily simulations", "QUOTA_USED"),
        ("BudgetExceededError: WQ would exceed the limit for wq_sim_slots", "QUOTA_USED"),
        ("PolicyViolationError: BRAIN request timed out", "BRAIN_UNREACHABLE"),
        ("PolicyViolationError: BRAIN login failed. Check credentials.", "LOGIN_FAILED"),
        ("ValueError: other", "CLI_FAILED"),
        ("", "CLI_FAILED"),
    ],
)
def test_error_codes(line, code):
    reply = b.answer(1, b"", line)
    assert reply["error"] == code and reply["error_text"] == (line or None)


def test_a_busy_brain_is_a_notice():
    reply = b.answer(0, b'{"stop_reason": "BRAIN_BUSY"}', "")
    assert reply["notices"] == ["RATE_LIMITED"]


@pytest.mark.parametrize(
    "secret",
    [
        "see https://worldquantbrain.withpersona.com/verify?inquiry-id=inq_x",
        "inquiry inq_abc",
        "user someone@example.invalid",
        "Set-Cookie: t=abc",
        "token: abc",
        '{"token":"abc"}',
        "Authorization: Basic abc",
        "eyJhbGciOiJIUzI1NiJ9.e30.x",
        "key Zk3" + "aB9" * 14,
    ],
)
def test_private_text_never_leaves(secret):
    assert b.clean(secret) == b.HIDDEN
    reply = b.answer(1, json.dumps({"reason": secret, "metrics": {"x": secret}}).encode(), secret)
    assert secret not in json.dumps(reply) and reply["error_text"] == b.HIDDEN


def test_catalogue_names_reach_the_agent(tmp_path):
    """The name as silos.worldquant.cli writes it. evolve asks for it."""
    stamp = datetime(2024, 12, 25, 13, 45, 12, 123456, tzinfo=UTC).strftime("%Y%m%dT%H%M%S%fZ")
    name = f"USA_TOP3000_D1_{stamp}.json"
    folder = "C:\\QuantResearchOS\\zones\\zone_c\\catalogs\\"
    output = {"path": folder + name, "catalogs": {"finished": [{"path": folder + name}]}}
    assert b.answer(0, json.dumps(output).encode(), "")["output"] == output
    (tmp_path / name).write_text("{}", encoding="utf-8")
    build(tmp_path, request("evolve", campaign_id="c", catalog=name, sims=1))

    token = ("Zk3" + "aB9" * 14)[: len(name)]
    link = "https://withpersona.com/"
    for secret in (token, token[:-5] + ".json", folder + token, link + name, token + "\\" + name):
        assert b.public({"path": secret}) == {"path": b.HIDDEN}
    # Only that field and only the exact pattern.
    assert b.public({"reason": name, "metrics": {"path": name}}) == {
        "reason": b.HIDDEN,
        "metrics": {"path": b.HIDDEN},
    }
    assert b.public({"path": folder + name.lower() + token}) == {"path": b.HIDDEN}


def test_output_keeps_what_the_next_step_needs():
    trial = {
        "expression": "group_rank(ts_mean(anl4_adjusted_netincome_ft_very_long_field_name,20),x)",
        "reason": "LOW_2Y_SHARPE failed",
        "error_kind": "refused",
        "error": "BRAIN concurrency or rate limit (HTTP 429). Retry later.",
        "metrics": {"Sharpe": 1.5, "Return": 0.1},
        "hypotheses": ["h1"],
        "robustness": {"verdict": "LONE_SPIKE", "neighbours": [{"expression": "rank(close)"}]},
    }
    output = {
        "stop_reason": "BUDGET: WQ would exceed the limit for wq_sim_slots",
        "run_error": "ValueError: x",
        "submittable": [{"settings": {"region": "USA", "decay": 4, "truncation": 0.08}}],
        "trials": [trial],
        "failed_datasets": {"pv1": "received 3 fields, but /data-sets announces 4"},
        "check_details": [{"name": "LOW_2Y_SHARPE", "result": "FAIL", "value": 1.1, "limit": 1.6}],
    }
    reply = b.answer(0, json.dumps(output).encode(), "")
    assert reply["output"] == output and reply["error"] is None
    assert reply["notices"] == ["QUOTA_USED", "RATE_LIMITED"]
    reply = b.answer(0, b'{"vault":{"key":1},"metrics":{"x":NaN,"token":"abc"}}', "")
    assert reply["output"] == {"metrics": {"x": "[not finite]"}, "omitted": ["vault"]}
    json.dumps(reply, allow_nan=False)


def test_every_verdict_field_is_known():
    from silos.worldquant.judge import evaluate_tier2_submission_checks

    verdict = evaluate_tier2_submission_checks("A1", b.ACCOUNT, "research_consultant", None)
    assert "omitted" not in b.public(verdict.report_summary)


def test_real_evolve_output_passes():
    from tests.unit.test_wq_evolve import engine

    search = engine(lambda _: {"sharpe": 1.6})
    output = search.run(12) | {"submittable": search.reports}
    reply = b.answer(0, json.dumps(output).encode(), "")
    # Only the long lists of unused catalogue fields stay behind.
    assert reply["output"].pop("omitted") == ["excluded_fields"]
    del output["excluded_fields"]
    assert output["submittable"] and reply["output"] == json.loads(json.dumps(output))


def test_recovery_and_settings_output_passes():
    """The shapes of recover, catalog --add-settings-to, status, and of a lost or stopped run."""
    unknown = "The answer was lost, so it is unknown whether BRAIN runs this simulation."
    settings = {"region": "USA", "universe": "TOP3000", "delay": 1, "decay": 4}
    row = {
        "location": "/simulations/4aBcD1eFgH2iJkL3mNoP",
        "accepted_at_utc": "2024-12-25T00:00:00Z",
    }
    lost = {"error_kind": "unknown", "error": unknown, "slots": 1, "accepted": True}
    pair = "exactly one of IS_LADDER_SHARPE, LOW_2Y_SHARPE is expected, none in the response"
    allowed = {"region": "USA", "choices": {"nanHandling": ["ON"]}, "ranges": {"decay": [0, 512]}}
    outputs = [
        {
            "open_simulations": 2,
            "status_counts": {"JUDGED": 1, "UNKNOWN": 1},
            "simulations": [
                row | {"status": "JUDGED", "expression": "rank(close)", "metrics": {"Sharpe": 1.0}},
                row | {"location": "unknown:" + "0a" * 16, "status": "UNKNOWN", "reason": unknown},
            ],
            "sim_slots_consumed": 0,
        },
        {"status": "SETTINGS_ADDED", "allowed_settings": allowed, "requests": 1},
        {"catalogs": {"finished": [{"region": "USA", "allowed_settings": True}]}},
        {"lifecycle_state": "CHECK_UNVERIFIED", "reason": pair, "not_read": ["self: timeout"]},
        {
            "trials": [
                lost | {"locations": ["unknown:" + "0a" * 16], "settings": settings},
                {
                    "unfinished": True,
                    "locations": [row["location"]],
                    "robustness": {
                        "verdict": "NOT_FINISHED",
                        "settings": "one step around decay, truncation",
                        "neighbours": [{"varied": "settings", "settings": settings}],
                    },
                },
            ],
            "by_kind": {"robustness": {"trials": 1, "median_sharpe": None}},
        },
    ]
    for output in outputs:
        assert b.answer(0, json.dumps(output).encode(), "")["output"] == output


@pytest.mark.parametrize("key", ["settings", "fixed_settings", "allowed_settings", "location"])
def test_new_fields_hide_secrets(key):
    secret = "https://worldquantbrain.withpersona.com/verify?inquiry-id=inq_x"
    output = {key: {"decay": secret, "session_token": "zq9", "x": ["Bearer abc"]}}
    shown = json.dumps(b.answer(0, json.dumps(output).encode(), "")["output"])
    assert not any(text in shown for text in ("withpersona", "zq9", "Bearer"))


def broker_child(folder, body):
    """A copy of the module that runs ``body`` as the CLI's main(argv)."""
    cli = folder / "src/silos/worldquant/cli.py"
    cli.parent.mkdir(parents=True)
    cli.write_text(
        # Written a moment later, so that a stop finds the body already at work.
        "import json,sys,time,threading\ndef main(argv):\n"
        "    threading.Timer(0.3, lambda: open('started', 'w').close()).start()\n" + body,
        encoding="utf-8",
    )
    script = folder / "tools/wq_broker.py"
    script.parent.mkdir()
    script.write_bytes(Path(b.__file__).read_bytes())
    return [sys.executable, "-I", "-S", str(script), "cli"]


def test_face_check_waits_for_the_user(tmp_path, monkeypatch, capsys):
    module = ModuleType("silos.worldquant.cli")
    console = io.StringIO()
    monkeypatch.setattr(console, "isatty", lambda: True)
    monkeypatch.setattr(b, "read_line", iter(["\n", "q\n"]).__next__)

    def main(argv):
        print("https://withpersona.com/private", file=sys.stderr)
        assert sys.stdin.isatty()
        assert [sys.stdin.readline(), sys.stdin.readline()] == ["\n", "q\n"]
        return 1

    module.main = main
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "stdin", console)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    assert b.child(tmp_path, ["login"]) == 1
    captured = capsys.readouterr()
    assert "private" in captured.err and captured.out.strip() == b.WAITING

    # The reply goes out while the login is still open.
    told = []
    code = "import time;print('WAITING_FOR_USER',flush=True);time.sleep(1);print('{\"status\":\"OK\"}')"
    argv = [sys.executable, "-I", "-c", code]
    reply = b.run_cli(argv, tmp_path, lambda: False, lambda: told.append(time.monotonic()))
    assert time.monotonic() - told[0] > 0.5
    assert reply == b.result(0, None, {"status": "OK"})


PERSONA = "https://withpersona.com/verify?inquiry-id=inq_private"


@pytest.mark.parametrize(
    ("error", "persona", "code", "text"),
    [
        (None, False, "LOGIN_FAILED", "BRAIN login failed. Check credentials."),
        ("BRAIN HTTP 401. Check permissions", False, "LOGIN_FAILED", "HTTP 401"),
        ("BRAIN rate limit (HTTP 429). Retry later.", False, "RATE_LIMITED", "HTTP 429"),
        ("BRAIN connection failed", False, "BRAIN_UNREACHABLE", "BRAIN connection failed"),
        (None, True, "LOGIN_REQUIRED", "Persona pending"),
    ],
)
def test_failed_login_says_why(tmp_path, capfd, error, persona, code, text):
    """The real authenticate() in a real child. Only BRAIN and the keyboard are replaced."""
    root = Path(b.__file__).parents[1]
    program = f"""
import io, sys, types
from pathlib import Path
sys.path.insert(0, {str(root / "tools")!r})
import wq_broker

class Keyboard(io.StringIO):
    def isatty(self):
        return True

class Client:
    session = types.SimpleNamespace(error={error!r})
    persona_required = {persona!r}
    persona_url = "https://api.worldquantbrain.com/authentication/persona"
    def authenticate(self):
        return False
    def pending_persona(self, resolve):
        return {{"persona_url": {PERSONA!r}, "inquiry": "inq_private"}}
    def complete_persona(self, inquiry):
        return False

def main(argv):
    from adapters.genomic_wqb.live_session import authenticate
    try:
        authenticate(Client(), "wq_rc_main", login=True)
    except Exception as exc:
        sys.stderr.buffer.write(f"{{type(exc).__name__}}: {{exc}}\\n".encode())
        sys.stderr.flush()
        return 1

sys.modules["silos.worldquant.cli"] = types.SimpleNamespace(main=main)
sys.stdin = Keyboard()
wq_broker.read_line = lambda: "q\\n"
raise SystemExit(wq_broker.child(Path({str(root)!r}), ["login"]))
"""
    told = []
    argv = [sys.executable, "-I", "-c", program]
    reply = b.run_cli(argv, tmp_path, lambda: False, lambda: told.append(1))
    window = capfd.readouterr().out
    assert (PERSONA in window) == persona == bool(told)
    assert reply["error"] == code and text in reply["error_text"]
    assert "withpersona" not in json.dumps(reply) and "inq_" not in json.dumps(reply)


def test_an_unanswered_face_check_lets_later_requests_run(tmp_path, monkeypatch, capsys):
    """The real authenticate() with a fake clock and a user who never comes."""
    from adapters.genomic_wqb.live_session import authenticate
    from core.exceptions import PolicyViolationError

    class Clock:
        now = 1000.0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds

    class Client:
        session = None
        persona_required = True
        persona_url = "https://api.worldquantbrain.com/authentication/persona"

        def authenticate(self):
            return False

        def pending_persona(self, resolve):
            return {"persona_url": PERSONA, "inquiry": "inq_private"}

        def complete_persona(self, inquiry):
            return False

    def main(argv):
        try:
            authenticate(Client(), b.ACCOUNT, login=argv[0] == "login")
        except PolicyViolationError as exc:
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1

    clock, never = Clock(), threading.Event()
    module = ModuleType("silos.worldquant.cli")
    module.main = main
    console = io.StringIO()
    monkeypatch.setattr(console, "isatty", lambda: True)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "stdin", console)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(b, "time", clock)
    monkeypatch.setattr(b, "read_line", lambda: never.wait(30) and "")
    monkeypatch.setattr(b, "interrupt_on_eof", lambda: None)
    for folder in ("inbox", "outbox"):
        (tmp_path / folder).mkdir()
    check = request("check", expression="rank(close)")
    for rid, payload in (("a", request("login")), ("b", check)):
        (tmp_path / f"inbox/{rid}.json").write_text(json.dumps(payload | {"id": rid}), "utf-8")
    took = {}

    def launch(argv, stop, waiting):
        began = clock.now
        if argv[0] == "login":
            waiting()
        else:
            (tmp_path / "inbox/STOP").touch()
        code = b.child(Path(b.__file__).parents[1], argv)
        took[argv[0]] = clock.now - began
        return b.answer(code, b"", capsys.readouterr().err.splitlines()[-1])

    with closing(sqlite3.connect(":memory:")) as db:
        serve(tmp_path, db, 1, 1, datetime.now(UTC) + timedelta(hours=2), launch)
    never.set()
    assert 30 * 60 <= took["login"] < 30 * 60 + 1 and took["check"] == 0
    replies = {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in (tmp_path / "outbox").glob("*.json")
    }
    assert replies["a.json"]["error"] == b.WAITING
    assert replies["a.final.json"]["error"] == "FACE_CHECK_TIMEOUT"
    assert "not finished within 30 minutes" in replies["a.final.json"]["error_text"]
    assert replies["b.json"]["error"] == "LOGIN_REQUIRED"
    assert "withpersona" not in json.dumps(replies)


def test_a_login_ended_at_the_link_does_not_leak_it(tmp_path, capfd):
    code = f"import sys,time;print({PERSONA!r},file=sys.stderr,flush=True);time.sleep(60)"
    argv = [sys.executable, "-I", "-c", code]
    seen = []

    def stop():
        seen.append(capfd.readouterr().out)
        return PERSONA in "".join(seen)

    until = time.monotonic() + 20
    reply = b.run_cli(
        argv, tmp_path, lambda: stop() or time.monotonic() > until, lambda: None, grace=0.1
    )
    assert PERSONA in "".join(seen)
    assert reply["error"] == "INTERRUPTED" and "withpersona" not in json.dumps(reply)


def test_stop_lets_the_cli_save(tmp_path):
    argv = broker_child(
        tmp_path,
        "    try:\n"
        "        time.sleep(60)\n"
        "    except KeyboardInterrupt:\n"
        "        time.sleep(0.5)\n"
        "        print(json.dumps({'submittable': [{'alpha_id': 'A1'}], 'run_error': 'x'}))\n"
        "        return 1\n",
    )
    start = time.monotonic()
    reply = b.run_cli([*argv, "evolve"], tmp_path, (tmp_path / "started").exists)
    assert time.monotonic() - start < 30
    assert reply["error"] == "INTERRUPTED"
    assert reply["output"]["submittable"] == [{"alpha_id": "A1"}]


def test_stop_ends_a_cli_that_hangs(tmp_path):
    argv = broker_child(
        tmp_path,
        "    while True:\n"
        "        try:\n"
        "            time.sleep(60)\n"
        "        except KeyboardInterrupt:\n"
        "            pass\n",
    )
    start = time.monotonic()
    reply = b.run_cli([*argv, "check"], tmp_path, (tmp_path / "started").exists, grace=2)
    assert 2 <= time.monotonic() - start < 30
    assert reply["error"] == "INTERRUPTED" and "was ended" in reply["error_text"]


def test_interrupt_names_the_accepted_simulation(tmp_path):
    argv = broker_child(
        tmp_path,
        "    exc = KeyboardInterrupt()\n"
        "    exc.add_note('(accepted by BRAIN as /simulations/abc, 1 slot used)')\n"
        "    try:\n"
        "        time.sleep(60)\n"
        "    except KeyboardInterrupt:\n"
        "        raise exc\n",
    )
    reply = b.run_cli([*argv, "check"], tmp_path, (tmp_path / "started").exists)
    assert reply["error"] == "INTERRUPTED" and "/simulations/abc" in reply["error_text"]
    assert reply["unread_simulations"] == ["/simulations/abc"] and "recover" in reply["error_text"]


def test_a_stopped_run_names_every_simulation_in_flight(tmp_path):
    """Three at once, one of them inside the robustness test of a pass. The finished ones not."""
    trials = [
        {"locations": ["/simulations/a"], "unfinished": True},
        {"locations": ["/simulations/failed"], "error": "Simulation FAIL"},
        {"locations": ["unknown:0a"], "unfinished": True},
        {
            "alpha_id": "A1",
            "robustness": {"neighbours": [{"locations": ["/simulations/b"], "unfinished": True}]},
        },
        {"locations": ["/simulations/c", "https://x/simulations/d"], "unfinished": True},
    ]
    argv = broker_child(
        tmp_path,
        "    try:\n"
        "        time.sleep(60)\n"
        "    except KeyboardInterrupt:\n"
        f"        print(json.dumps({{'trials': json.loads({json.dumps(json.dumps(trials))})}}))\n"
        "        return 1\n",
    )
    reply = b.run_cli([*argv, "evolve"], tmp_path, (tmp_path / "started").exists)
    assert reply["unread_simulations"] == [f"/simulations/{name}" for name in "abc"]
    assert reply["unknown_simulations"] == ["unknown:0a"]


@pytest.mark.parametrize("code", [0, 1])
def test_a_lost_answer_is_a_field_of_the_reply(tmp_path, code):
    """Also when the command went on, as evolve does."""
    row = {"sim_slots_consumed": 1, "error_kind": "unknown", "locations": ["unknown:" + "0a" * 16]}
    text = "PolicyViolationError: BRAIN request timed out. The answer was lost"
    body = f"    print({json.dumps(json.dumps(row))})\n    print({text!r}, file=sys.stderr)\n"
    argv = broker_child(tmp_path, body + f"    return {code}\n")
    reply = b.run_cli([*argv, "check"], tmp_path, lambda: False)
    assert reply["unknown_simulations"] == row["locations"] and reply["output"] == row
    assert reply["error"] == ("BRAIN_UNREACHABLE" if code else None)


def today(used, left=400):
    counts = {"limit": 380, "used": used, "left": left}
    return b.result(0, None, {"simulations_today": {b.ACCOUNT: counts}})


def serve(home, db, limit, daily, end, launch, halt=None, usage=None):
    used = iter(range(0, 10**6, 1000))  # everything that was reserved was used
    usage = usage or (lambda stop: today(next(used)))
    b.serve(home, home, db, home, limit, daily, end, launch, halt or threading.Event(), usage)


@pytest.mark.parametrize("name", ["check", "login"])
def test_end_time_stops_admission_only(tmp_path, name):
    for folder in ("inbox", "outbox"):
        (tmp_path / folder).mkdir()
    args = {"expression": "rank(close)"} if name == "check" else {}
    for rid in ("a", "b"):
        payload = request(name, **args) | {"id": rid}
        (tmp_path / "inbox" / (rid + ".json")).write_text(json.dumps(payload), encoding="utf-8")
    end = datetime.now(UTC) + timedelta(seconds=1)
    seen = []

    def launch(argv, stop, waiting):
        while datetime.now(UTC) < end + timedelta(seconds=0.2):
            time.sleep(0.05)
        seen.append(stop())
        return b.result(0, None, {"status": "OK"})

    with closing(sqlite3.connect(":memory:")) as db:
        serve(tmp_path, db, 1, 9, end, launch)
    assert seen == [name == "login"]  # only a login ends with the session
    assert [p.name for p in (tmp_path / "outbox").iterdir()] == ["a.json"]


def session(home, launch, replies, prepare=lambda: None, db=None, seconds=20):
    """Serve until so many replies are there, or until the time is over."""
    for folder in ("inbox", "outbox"):
        (home / folder).mkdir(exist_ok=True)
    prepare()
    end = datetime.now(UTC) + timedelta(seconds=seconds)
    halt = threading.Event()

    def watch():
        while len(list((home / "outbox").glob("*.json"))) < replies:
            time.sleep(0.05)
        halt.set()

    threading.Thread(target=watch, daemon=True).start()
    with closing(sqlite3.connect(db or ":memory:")) as connection:
        serve(home, connection, 9, 9, end, launch, halt)
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in (home / "outbox").glob("*.json")
    }


def answer_ok(argv, stop, waiting):
    return b.result(0, None, {"status": "OK"})


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing rules")
def test_reply_survives_a_program_that_holds_it_open(tmp_path, monkeypatch):
    held = []

    def hold():
        (tmp_path / "inbox/a.json").write_text(json.dumps(request() | {"id": "a"}), "utf-8")

        def grab():  # the first temporary reply, for about a second
            while not held:
                for path in (tmp_path / "outbox").glob("*.tmp"):
                    with path.open("rb"):
                        held.append(path)
                        time.sleep(1)
                    return

        threading.Thread(target=grab, daemon=True).start()

    original = Path.replace

    def slow(path, target):  # gives the other program its chance
        if path.suffix == ".tmp" and not held:
            time.sleep(0.5)
        return original(path, target)

    monkeypatch.setattr(Path, "replace", slow)
    replies = session(tmp_path, answer_ok, 1, hold)
    assert held and replies["a"]["output"] == {"status": "OK"}
    monkeypatch.setattr(b, "PUBLISH_SEC", 0)
    monkeypatch.setattr(Path, "replace", lambda *_: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(PermissionError):
        b.send_reply({"id": "z"}, "z.json", tmp_path, tmp_path / "outbox")
    assert json.loads((tmp_path / "reply-z.json").read_text(encoding="utf-8")) == {"id": "z"}


def test_half_written_requests_get_time(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "SETTLE_SEC", 1.0)
    whole = json.dumps(request() | {"id": "slow"})

    def write():
        (tmp_path / "inbox/slow.json").write_text(whole[:20], encoding="utf-8")
        (tmp_path / "inbox/broken.json").write_text(whole[:20], encoding="utf-8")
        (tmp_path / "inbox/empty.json").touch()
        late = threading.Timer(0.5, (tmp_path / "inbox/slow.json").write_text, (whole, "utf-8"))
        late.start()

    replies = session(tmp_path, answer_ok, 3, write)
    assert replies["slow"]["error"] is None
    assert replies["broken"]["error"] == replies["empty"]["error"] == "INVALID_REQUEST"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing rules")
def test_a_request_that_is_still_open_waits(tmp_path):
    (tmp_path / "inbox").mkdir()
    with (tmp_path / "inbox/a.json").open("w", encoding="utf-8") as stream:
        stream.write(json.dumps(request() | {"id": "a"}))
        stream.flush()
        assert session(tmp_path, answer_ok, 1, seconds=1) == {}
    assert session(tmp_path, answer_ok, 1)["a"]["error"] is None


def test_login_limit(tmp_path):
    def write():
        for number in range(b.LOGINS_PER_HOUR + 1):
            payload = request("login") | {"id": f"l{number}"}
            path = tmp_path / f"inbox/l{number}.json"
            path.write_text(json.dumps(payload), encoding="utf-8")

    errors = [reply["error"] for reply in session(tmp_path, answer_ok, 7, write).values()]
    assert sorted(errors, key=str) == ["LOGIN_LIMIT", *[None] * b.LOGINS_PER_HOUR]


def test_a_closed_window_is_reported_at_the_next_start(tmp_path):
    class ClosedError(Exception):
        pass

    def launch(argv, stop, waiting):
        raise ClosedError

    def write():
        payload = request("check", expression="rank(close)") | {"id": "a"}
        (tmp_path / "inbox/a.json").write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ClosedError):
        session(tmp_path, launch, 1, write, tmp_path / "db")
    replies = session(tmp_path, launch, 1, db=tmp_path / "db")
    assert replies["a"]["error"] == "INTERRUPTED"


def test_halt_and_old_stop_file(tmp_path):
    for folder in ("inbox", "outbox"):
        (tmp_path / folder).mkdir()
    (tmp_path / "inbox/STOP").touch()  # left over from the last session
    (tmp_path / "inbox/a.json").write_text(json.dumps(request("login") | {"id": "a"}), "utf-8")
    halt = threading.Event()

    def launch(argv, stop, waiting):
        waiting()
        reply = json.loads((tmp_path / "outbox/a.json").read_text(encoding="utf-8"))
        assert reply["error"] == b.WAITING and not stop()
        halt.set()
        assert stop()
        return b.result(1, "INTERRUPTED")

    end = datetime.now(UTC) + timedelta(seconds=20)
    with closing(sqlite3.connect(":memory:")) as db:
        serve(tmp_path, db, 1, 1, end, launch, halt)
    assert datetime.now(UTC) < end
    # The first reply stays. How the login ended is in the second file.
    first, final = (
        json.loads((tmp_path / "outbox" / name).read_text(encoding="utf-8"))
        for name in ("a.json", "a.final.json")
    )
    assert first["error"] == b.WAITING and final["error"] == "INTERRUPTED"
    assert first["id"] == final["id"] == "a"


def test_login_that_waited_reports_its_end(tmp_path):
    def write():
        (tmp_path / "inbox/a.json").write_text(json.dumps(request("login") | {"id": "a"}), "utf-8")
        (tmp_path / "inbox/b.json").write_text(json.dumps(request("login") | {"id": "b"}), "utf-8")
        # Not a request: an id has no dot, so no request can take the name of a final reply.
        (tmp_path / "inbox/c.final.json").write_text(json.dumps(request()), "utf-8")

    ends = iter([b.result(0, None, {"status": "authenticated"}), b.result(1, "LOGIN_FAILED")])

    def launch(argv, stop, waiting):
        waiting()
        return next(ends)

    replies = session(tmp_path, launch, 4, write)
    assert sorted(replies) == ["a", "a.final", "b", "b.final"]
    assert replies["a"]["error"] == replies["b"]["error"] == b.WAITING
    assert replies["a.final"]["output"] == {"status": "authenticated"}
    assert replies["a.final"]["error"] is None and replies["b.final"]["error"] == "LOGIN_FAILED"


def test_a_window_closed_during_the_face_check_is_reported_at_the_next_start(tmp_path):
    class ClosedError(Exception):
        pass

    def launch(argv, stop, waiting):
        waiting()
        raise ClosedError

    def write():
        (tmp_path / "inbox/a.json").write_text(json.dumps(request("login") | {"id": "a"}), "utf-8")

    with pytest.raises(ClosedError):
        session(tmp_path, launch, 9, write, tmp_path / "db")
    assert [p.name for p in (tmp_path / "outbox").iterdir()] == ["a.json"]
    replies = session(tmp_path, launch, 2, db=tmp_path / "db")
    assert replies["a"]["error"] == b.WAITING
    assert replies["a.final"]["error"] == "INTERRUPTED"
    final = (tmp_path / "outbox/a.final.json").read_bytes()
    session(tmp_path, launch, 2, db=tmp_path / "db")
    assert (tmp_path / "outbox/a.final.json").read_bytes() == final


def test_queue_and_persistent_limits(tmp_path):
    inbox = tmp_path / "inbox"
    outbox = tmp_path / "outbox"
    inbox.mkdir()
    outbox.mkdir()
    db_path = tmp_path / "accounting"

    def launch(argv, stop, waiting):
        assert argv[0] == "check" and not stop()
        (inbox / "STOP").touch()
        return b.result(1, "CLI_FAILED")

    path = inbox / "job-1.json"
    path.write_text(json.dumps(request("check", expression="rank(close)")), encoding="utf-8")
    now = datetime.now(UTC)
    with closing(sqlite3.connect(db_path)) as db:
        serve(tmp_path, db, 1, 1, now + timedelta(seconds=10), launch)
    reply = json.loads((outbox / path.name).read_text(encoding="utf-8"))
    finished = datetime.fromisoformat(reply.pop("finished_utc"))
    assert reply.pop("id") == "job-1" and finished >= now.replace(microsecond=0)
    assert reply == b.result(1, "CLI_FAILED")
    with closing(sqlite3.connect(db_path)) as db:
        day = now.date().isoformat()
        assert b.reserve(db, "job-1", day, 0, 1, 1) == "INTERRUPTED"
        assert b.reserve(db, "job-2", day, 1, 1, 1) == "LIMIT_EXCEEDED"
        assert b.reserve(db, "job-3", day, 2, 1, 10) == "LIMIT_EXCEEDED"
        tomorrow = (now + timedelta(days=1)).date().isoformat()
        assert b.reserve(db, "job-4", tomorrow, 1, 1, 1) is None
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM requests")
        (inbox / "STOP").unlink()
        (outbox / path.name).unlink()
        serve(tmp_path, db, 1, 1, now - timedelta(seconds=1), launch)
        assert not (outbox / path.name).exists()


@pytest.mark.parametrize(
    ("reply", "counts", "kept"),
    [
        (b.result(0, None, {"sim_slots_consumed": 2}), (5, 7), 2),
        (b.result(1, "LOGIN_REQUIRED"), (5, 5), 0),
        (b.result(1, "LOGIN_REQUIRED"), (5, 6), 1),  # a lost answer is in the CLI's own count
        (b.result(0, None, {"sim_slots_consumed": 3}), (5, 5), 3),  # the larger one counts
        (b.result(0, None, {"sim_slots_consumed": 2}), (5, 105), 4),  # another program's too
        (b.result(1, "INTERRUPTED", {"sim_slots_consumed": 1}), (5, 6), 4),
        (b.result(1, "CLI_FAILED"), (5, 5), 4),  # nobody knows what was not written down
        (b.result(0, "INVALID_OUTPUT"), (5, 5), 4),
        (b.result(0, None, {"sim_slots_consumed": 2}), (5, None), 4),
    ],
)
def test_unused_simulations_come_back(tmp_path, reply, counts, kept):
    """The broker's limit counts what the CLI's quota counts, and more when that is unknown."""
    (tmp_path / "grid.json").write_text("{}", encoding="utf-8")
    asked = request("evolve", campaign_id="c", catalog="grid.json", sims=4)
    answers = iter([today(n) if n is not None else b.result(1, "CLI_FAILED") for n in counts])
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE requests(id TEXT PRIMARY KEY, day TEXT, cost INTEGER)")
        common = (db, tmp_path, tmp_path / "s", 4, 4)
        got = b.process(asked, "job-1", *common, lambda argv: reply, lambda: next(answers))
        assert got == reply
        assert db.execute("SELECT sum(cost) FROM requests").fetchone() == (kept,)
        day = datetime.now(UTC).date().isoformat()
        assert b.reserve(db, "next", day, 4 - kept + 1, 9, 4) == "LIMIT_EXCEEDED"


@pytest.mark.parametrize(
    ("status", "code", "text"),
    [
        (today(376, 3), "QUOTA_USED", "3 of 380 are left today"),
        (b.result(1, "CLI_FAILED", None, "database is locked"), "CLI_FAILED", "is locked"),
        (b.result(0, None, {"status": "OK"}), "INVALID_OUTPUT", "could not be read"),
    ],
)
def test_a_request_that_the_cli_could_not_finish_starts_nothing(tmp_path, status, code, text):
    (tmp_path / "grid.json").write_text("{}", encoding="utf-8")
    asked = request("evolve", campaign_id="c", catalog="grid.json", sims=4)
    launch = lambda argv: pytest.fail("started")
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE requests(id TEXT PRIMARY KEY, day TEXT, cost INTEGER)")
        common = (db, tmp_path, tmp_path / "s", 9, 9)
        reply = b.process(asked, "job-1", *common, launch, lambda: status)
        assert db.execute("SELECT id, cost FROM requests").fetchall() == [("job-1", 0)]
    assert reply["error"] == code and text in reply["error_text"]


def test_confirm_and_verify_snapshot(tmp_path):
    def oid(kind, data):
        return hashlib.sha1(f"{kind} {len(data)}\0".encode() + data).digest()

    blob = b"verified"
    tree = b"100644 uv.lock\0" + oid("blob", blob)
    commit = b"tree " + oid("tree", tree).hex().encode() + b"\n"
    pack = b"".join(len(d).to_bytes(4) + d for d in (commit, tree, blob))
    revision = oid("commit", commit).hex()
    dest = tmp_path / "ok"
    b.restore(io.BytesIO(pack), dest, True, revision)
    assert (dest / "uv.lock").read_bytes() == blob
    with pytest.raises(ValueError):
        b.restore(io.BytesIO(pack[:-1] + b"x"), tmp_path / "bad", True, revision)
    with pytest.raises(ValueError):
        b.restore(io.BytesIO(pack), tmp_path / "untrusted", False, revision)
    with pytest.raises(ValueError):
        b.restore(io.BytesIO(pack), tmp_path / "wrong", True, "0" * 40)


def test_publish_builds_and_activates_a_release(tmp_path, monkeypatch):
    staging = tmp_path / ("release-" + "b" * 32)
    project, genomic = staging / "project", staging / "GenomicWQB"

    def snapshots(home, run, ids):
        for path, data in {
            project / "scripts/wq_broker.ps1": b"launcher",
            project / "tools/wq_broker.py": b"module",
            genomic / "server/wqb_api.py": b"client",
            staging / "python/tools/python.exe": b"python",
            staging / "project.objects": b"p",
            staging / "genomic.objects": b"g",
            staging / "wq_broker.py": b"module",
        }.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return project, genomic

    monkeypatch.setattr(b, "snapshots", snapshots)
    monkeypatch.setattr(b, "extract_uv", lambda folder: (folder / "uv.exe").write_bytes(b"uv"))
    monkeypatch.setattr(
        b, "build_environment", lambda *_: (project / ".venv").mkdir(parents=True, exist_ok=True)
    )
    b.publish(staging, tmp_path, "1" * 40, b.GENOMIC_ID)
    monkeypatch.setattr(sys, "executable", str(staging / "python/tools/python.exe"))
    assert b.prepare(tmp_path) == project


def test_stage_reads_the_client_folder_and_drops_only_its_own_leftovers(tmp_path):
    root = Path(b.__file__).parents[1]
    policy = (root / "policies/wq_accounts.yaml").read_text(encoding="utf-8")
    assert f'"{b.client_checkout(root).as_posix()}"' in policy
    (tmp_path / "policies").mkdir()
    (tmp_path / "policies/wq_accounts.yaml").write_text("accounts: []", encoding="utf-8")
    with pytest.raises(ValueError, match="genomic_wqb_root"):
        b.client_checkout(tmp_path)

    setup = (root / "scripts/wq_broker_setup.ps1").read_text(encoding="utf-8-sig")
    inputs = setup.split("$inputs = @(", 1)[1].split(")", 1)[0]
    assert {name.strip("'") for name in inputs.split(",")} == b.STAGED
    for folder, name in (("wq-stage-a", "uv.whl"), ("wq-stage-b", "notes.txt"), ("mine", "uv.whl")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).touch()
    b.drop_old_stages(tmp_path)
    assert not (tmp_path / "wq-stage-a").exists()
    assert (tmp_path / "wq-stage-b/notes.txt").exists() and (tmp_path / "mine/uv.whl").exists()


def test_setup_pin_and_wheel(tmp_path):
    module = Path(b.__file__)
    setup = module.parents[1] / "scripts/wq_broker_setup.ps1"
    raw = setup.read_text(encoding="utf-8-sig")
    sha = hashlib.sha256(module.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    assert f"$brokerSha256 = '{sha}'" in raw
    (tmp_path / "uv.whl").write_bytes(b"tampered")
    with pytest.raises(ValueError):
        b.extract_uv(tmp_path)
    assert not (tmp_path / "uv.exe").exists()


def test_inventory_separates_every_entry(tmp_path, monkeypatch):
    fed = []

    class Recorder:
        def update(self, data):
            fed.append(data)

        def hexdigest(self):
            return ""

    for name in ("python", "project", "GenomicWQB"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "file").write_bytes(b"x")
    monkeypatch.setattr(b, "digest", lambda path: "d" * 64)
    monkeypatch.setattr(b.hashlib, "sha256", Recorder)
    b.inventory(tmp_path)
    files = [data for data in fed if data.startswith(b"F")]
    assert len(files) == 3 and all(data.endswith(b"\0") for data in files)


def test_start_reuses_the_verified_release(tmp_path, monkeypatch):
    release = tmp_path / ("release-" + "a" * 32)
    python = release / "python/tools/python.exe"
    contents = {
        python: b"python",
        release / "python/tools/Lib/os.py": b"library",
        release / "project/tools/wq_broker.py": b"module",
        release / "project/scripts/wq_broker.ps1": b"launcher",
        release / "project/.venv/Lib/site-packages/numpy.py": b"package",
        release / "GenomicWQB/server/wqb_api.py": b"client",
        tmp_path / "wq_broker.py": b"module",
        tmp_path / "wq_broker.ps1": b"launcher",
        tmp_path / "uv.exe": b"uv",
    }
    for path, data in contents.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    ids = {
        "project": "1" * 40,
        "genomic": b.GENOMIC_ID,
        "release": release.name,
        "inventory": b.inventory(release),
        "uv": b.digest(tmp_path / "uv.exe"),
    }
    receipt = tmp_path / "approved.json"
    receipt.write_text(json.dumps(ids), encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("built again at start"))
    assert b.prepare(tmp_path) == release / "project"

    for path, data in contents.items():  # any changed file, also inside Lib and the packages (m6)
        path.write_bytes(b"changed")
        with pytest.raises(ValueError):
            b.prepare(tmp_path)
        path.write_bytes(data)
    added = release / "project/.venv/Lib/site-packages/extra.py"
    added.touch()
    with pytest.raises(ValueError):
        b.prepare(tmp_path)
    added.unlink()
    for change in ({"release": "../other"}, {"genomic": "2f57dd2" + "0" * 33}):
        receipt.write_text(json.dumps(ids | change), encoding="utf-8")
        with pytest.raises(ValueError):
            b.prepare(tmp_path)
    receipt.write_text(json.dumps(ids), encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    with pytest.raises(ValueError):
        b.prepare(tmp_path)


def test_launch_boundaries():
    scripts = Path(b.__file__).parents[1] / "scripts"
    launcher = (scripts / "wq_broker.ps1").read_text(encoding="utf-8-sig")
    setup = (scripts / "wq_broker_setup.ps1").read_text(encoding="utf-8-sig")
    for text in (launcher, setup.split("\n)\n", 1)[1]):
        first = next(line for line in text.splitlines() if line and not line.startswith("#"))
        assert first == (
            r"[Environment]::SetEnvironmentVariable('PSModulePath',"
            r"'C:\Windows\System32\WindowsPowerShell\v1.0\Modules','Process')"
        )
        assert text.index("trap {") < text.index("throw")
        kept = text.split("if ($key -notin @(", 1)[1].split("))", 1)[0]
        assert "'PSModulePath'" in kept  # never without a value, not even for a moment
    assert b.GENOMIC_ID == "2f57dd234a665e372237439860b7d8b650cf51c5"
    assert f"ValidateSet('{b.GENOMIC_ID}')" in setup
    assert f"$pythonSha256 = '{b.PYTHON_SHA256}'" in setup
    assert "Program Files\\Python312" not in launcher + setup
    assert "New-BrokerShortcut" in setup and "0x15] -bor 0x20" in setup
    assert "-NoProfile -ExecutionPolicy RemoteSigned -File" in setup
    assert r'Assert-BrokerProtection "$base\inbox"' in launcher
    assert r'Assert-BrokerProtection "$base\outbox"' in launcher
    assert r"$run\inbox" not in launcher
    assert launcher.index(r'"$release\python\tools\DLLs"') < launcher.index("& $python")
    for suffix in ("", r"\zones", r"\zones\zone_c"):
        check = r"Assert-BrokerProtection 'C:\QuantResearchOS" + suffix + "'"
        assert launcher.index(check) < launcher.index("& $python")


def test_repeat_activation(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "requests.sqlite").write_bytes(b"preserve")
    old = tmp_path / "run-history"
    old.mkdir()
    for version in (b"initial", b"update"):
        folder = tmp_path / version.decode()
        folder.mkdir()
        for name in (
            "project.objects",
            "genomic.objects",
            "uv.exe",
            "wq_broker.py",
            "wq_broker.ps1",
            "approved.json",
        ):
            (folder / name).write_bytes(version)
        b.activate(folder, tmp_path)
        assert (tmp_path / "approved.json").read_bytes() == version
        assert (tmp_path / "wq_broker.ps1").read_bytes() == version
        assert (state / "requests.sqlite").read_bytes() == b"preserve"
        assert old.is_dir()


def test_continues_across_midnight(tmp_path, monkeypatch):
    now = datetime(2024, 12, 31, 23, 59, 59, tzinfo=UTC)
    end = now + timedelta(seconds=6)

    class Clock:
        @staticmethod
        def now(zone):
            assert zone == UTC
            return now

    monkeypatch.setattr(b, "datetime", Clock)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (tmp_path / "outbox").mkdir()

    def queue(rid):
        payload = request("check", expression="rank(close)") | {"id": rid}
        (inbox / (rid + ".json")).write_text(json.dumps(payload), encoding="utf-8")

    queue("before")
    days = []

    def launch(argv, stopped, waiting):
        nonlocal now
        days.append(now.date().isoformat())
        if len(days) == 1:
            now += timedelta(seconds=2)
            assert not stopped()
            queue("after")
        else:
            (inbox / "STOP").touch()
        return b.result(0, None, {"status": "OK"})

    with closing(sqlite3.connect(":memory:")) as db:
        serve(tmp_path, db, 1, 2, end, launch)
        assert days == ["2024-12-31", "2025-01-01"]
        assert db.execute(
            "SELECT id,day,cost FROM requests WHERE cost ORDER BY rowid"
        ).fetchall() == [
            ("before", "2024-12-31", 1),
            ("before@2025-01-01", "2025-01-01", 1),
            ("after", "2025-01-01", 1),
        ]
        # Two of two are used today, so nothing is left.
        assert b.reserve(db, "more", "2025-01-01", 1, 1, 2) == "LIMIT_EXCEEDED"


@pytest.mark.parametrize(
    ("reply", "days", "carried"),
    [
        (b.result(0, None, {"sim_slots_consumed": 1}), 1, 1),
        (b.result(1, "INTERRUPTED", {"sim_slots_consumed": 1}), 1, 4),
        (b.result(1, "LOGIN_REQUIRED", {"sim_slots_consumed": 1}), 1, 4),
        (b.result(1, "INTERRUPTED", {"sim_slots_consumed": 1}), 2, 4),
    ],
)
def test_an_uncertain_end_keeps_the_reservation_on_every_day(
    tmp_path, monkeypatch, reply, days, carried
):
    now = datetime(2024, 12, 30, 23, 59, 59, tzinfo=UTC)
    monkeypatch.setattr(b, "datetime", type("Clock", (), {"now": staticmethod(lambda zone: now)}))
    (tmp_path / "grid.json").write_text("{}", encoding="utf-8")
    asked = request("evolve", campaign_id="c", catalog="grid.json", sims=4)

    def launch(argv):
        nonlocal now
        now += timedelta(days=days - 1, seconds=2)
        return reply

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE requests(id TEXT PRIMARY KEY, day TEXT, cost INTEGER)")
        b.process(asked, "job-1", db, tmp_path, tmp_path / "s", 4, 4, launch, lambda: today(0))
        found = db.execute("SELECT day, cost FROM requests WHERE cost ORDER BY day").fetchall()
    later = [("2024-12-31", carried), ("2025-01-01", carried)][:days]
    assert found == [("2024-12-30", 4), *later]


@pytest.mark.parametrize("finished", [False, True])
def test_a_crash_leaves_its_reservation_on_every_day_until_the_next_start(tmp_path, finished):
    """A real broker process is killed during the request, or after it."""
    (tmp_path / "grid.json").write_text("{}", encoding="utf-8")
    db_path = tmp_path / "r.sqlite"
    now = datetime.now(UTC)
    for box in ("inbox", "outbox"):
        (tmp_path / box).mkdir()
    with closing(sqlite3.connect(db_path)) as db:  # creates the tables
        serve(tmp_path, db, 9, 9, now - timedelta(seconds=1), None)
    script = f"""
import sqlite3, sys, time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tools import wq_broker as b
folder = Path(sys.argv[1])
start = datetime.now(UTC) - timedelta(days=2)
b.datetime = type("Clock", (), {{"now": staticmethod(lambda zone: start)}})
def hang():
    (folder / "sent").touch()
    time.sleep(120)
def launch(argv):
    {"pass" if finished else "hang()"}
    return b.result(1, "CLI_FAILED")
status = b.result(0, None, {{"simulations_today": {{b.ACCOUNT: {{"limit": 380, "used": 0, "left": 380}}}}}})
request = {{"id": "job-1", "command": "evolve",
           "args": {{"campaign_id": "c", "catalog": "grid.json", "sims": 4}}}}
db = sqlite3.connect(folder / "r.sqlite")
b.process(request, "job-1", db, folder, folder / "s", 9, 9, launch, lambda: status)
hang()
"""
    killed(script, tmp_path)
    days = [(now - timedelta(days=n)).date().isoformat() for n in (2, 1, 0)]
    for _ in range(2):  # a second start adds nothing
        with closing(sqlite3.connect(db_path)) as db:
            serve(tmp_path, db, 9, 9, now - timedelta(seconds=1), None)
            found = db.execute(
                "SELECT day, sum(cost) FROM requests GROUP BY day HAVING sum(cost) ORDER BY day"
            ).fetchall()
        assert found == [(day, 4) for day in (days[:1] if finished else days)]


def test_the_allowance_is_what_the_cli_allows():
    """95 % of the 400 daily slots, where the CLI's own budget stops."""
    assert b.allowance(Path(b.__file__).parents[1]) == 380


def test_start_asks_nothing_and_serves_the_allowance_for_seven_days(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir()
    (tmp_path / "state").mkdir()
    monkeypatch.chdir(run)
    monkeypatch.setattr(b, "__file__", str(tmp_path / "wq_broker.py"))
    console = SimpleNamespace(isatty=lambda: True)
    flags = SimpleNamespace(isolated=1, no_site=1)
    fake = SimpleNamespace(
        platform="win32", flags=flags, stdin=console, stdout=console, stderr=console
    )
    monkeypatch.setattr(b, "sys", fake)
    admin = SimpleNamespace(shell32=SimpleNamespace(IsUserAnAdmin=lambda: 1))
    monkeypatch.setattr(b.ctypes, "windll", admin)
    monkeypatch.setattr(b.signal, "signal", lambda *_: None)
    monkeypatch.setattr(b, "contain_children", lambda: 0)
    monkeypatch.setattr(b, "prepare", lambda home: home)
    monkeypatch.setattr(b, "use_snapshot", lambda project: None)
    monkeypatch.setattr(b, "allowance", lambda project: 7)
    monkeypatch.setattr(b, "launcher", lambda script, project: (None, None))
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("a question"))
    served = []
    monkeypatch.setattr(b, "serve", lambda *args: served.append(args))
    before = datetime.now(UTC)
    b.start(run)
    limit, daily, end = served[0][4:7]
    assert (limit, daily) == (7, 7)
    assert before + timedelta(days=7) <= end <= datetime.now(UTC) + timedelta(days=7)


@pytest.mark.parametrize("quota", [0, 7])
def test_verified_policy_caps_the_allowance(tmp_path, quota):
    policies = tmp_path / "policies"
    policies.mkdir()
    account = {
        "role": "research_consultant",
        "tier1_sim_enabled": True,
        "tier2_check_enabled": True,
        "regions": ["USA"],
        "default_delay": 1,
    }
    rows = [
        dict(account, alias="other", daily_sim_quota=100),
        dict(account, alias=b.ACCOUNT, daily_sim_quota=quota),
    ]
    path = policies / "wq_accounts.yaml"
    path.write_text(json.dumps({"accounts": rows}), encoding="utf-8")
    budget = {"wq_sim": {"daily_sim_slots": 100}, "hard_stop_threshold_pct": 95.0}
    (policies / "budget_defaults.yaml").write_text(json.dumps(budget), encoding="utf-8")
    assert b.allowance(tmp_path) == quota
