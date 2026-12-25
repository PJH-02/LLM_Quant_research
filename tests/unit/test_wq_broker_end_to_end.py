"""One session as an agent sees it, without elevation: request tool, broker, committed CLI.

Real: the staged objects of HEAD, the broker's queue, its child processes, the CLI, the pinned
client and the ledger. Fake: BRAIN (tests/wq_fake_brain_child.py), the user's Enter, and the
Zone C folder, which the snapshot's zone policy is changed to. The real Zone C is never named.
"""

from __future__ import annotations

import ast
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from adapters.genomic_wqb import module_guard, vault
from tests.unit.test_wq_evolve_live import LiveBrain, passing
from tests.unit.test_wq_settings import OPTIONS
from tests.wq_official import correlation_body
from tools import wq_broker as b
from tools import wq_request

ROOT = Path(b.__file__).parents[1]
SECRETS = ("withpersona", "inq_", "private-cookie", "test@example.invalid", "synthetic-password")
pytestmark = pytest.mark.skipif(
    not (module_guard.default_wqb_root() / "server/wqb_api.py").is_file(),
    reason="requires the pinned read-only GenomicWQB checkout",
)


class Session:
    """The broker in a thread, and the request tool in front of it."""

    def __init__(self, home: Path, zones: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.home, self.world, self.capsys = home, home / "world", capsys
        self.project = home / "release/project"
        self.catalogs = zones / "zone_c/catalogs"
        self.ready = threading.Event()

    def start(self, per_request: int, daily: int) -> None:
        script = [str(ROOT / "tests/wq_fake_brain_child.py"), str(self.home / "plan.json")]
        launch, usage = b.launcher(script, self.project)
        end = datetime.now(UTC) + timedelta(minutes=10)

        def run() -> None:
            with closing(sqlite3.connect(self.home / "requests.sqlite")) as db:
                b.serve(
                    *(self.home, self.home, db, self.catalogs, per_request, daily, end),
                    *(launch, threading.Event(), usage),
                )

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        (self.home / "inbox/STOP").touch()
        self.thread.join(150)
        assert not self.thread.is_alive()

    def ask(self, command: str, code: int = 0, **args: Any) -> dict[str, Any]:
        file = self.home / "args.json"
        file.write_text(json.dumps(args), encoding="utf-8")
        done = wq_request.main([command, "--args-file", str(file), "--timeout", "120"])
        assert done != 3, "no answer"
        shown = "\n" + self.capsys.readouterr().out  # the broker's window writes here as well
        reply, _ = json.JSONDecoder().raw_decode(shown, shown.index("\n{\n") + 1)
        assert done == code, reply
        return dict(reply)

    def posted(self) -> list[dict[str, Any]]:
        path = self.world / "posted.jsonl"
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return [json.loads(line) for line in text.splitlines()]

    def used(self) -> int:
        with closing(sqlite3.connect(self.home / "requests.sqlite")) as db:
            return int(db.execute("SELECT coalesce(sum(cost),0) FROM requests").fetchone()[0])


def copy_client(server: Path) -> None:
    """The allowed modules and what they import from their own folder, never a forbidden one."""
    server.mkdir(parents=True)
    names, seen = [*module_guard.PURE_ALLOWED_MODULES], set(module_guard.FORBIDDEN_MODULES)
    while names:
        name = names.pop()
        source = module_guard.default_wqb_root() / f"server/{name}.py"
        if name in seen or not source.is_file():
            continue
        seen.add(name)
        shutil.copyfile(source, server / source.name)
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                names += [node.module] if node.module else [item.name for item in node.names]


@pytest.fixture
def session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Session:
    zones = tmp_path / "zones"
    for folder in ("inbox", "outbox", "world", "release"):
        (tmp_path / folder).mkdir()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, encoding="utf-8").strip()
    b.export(ROOT, head, tmp_path / "project.objects", True)
    project = tmp_path / "release/project"
    with (tmp_path / "project.objects").open("rb") as stream:
        b.restore(stream, project, True, head)
    policy = project / "policies/zones.yaml"
    text = policy.read_text(encoding="utf-8")
    text = text.replace("C:/QuantResearchOS/zones", zones.as_posix())
    assert "QuantResearchOS" not in text
    policy.write_text(text, encoding="utf-8")

    copy_client(tmp_path / "release/GenomicWQB/server")

    override = ["--override-root", str(zones)]
    assert vault.main(["init-key", *override]) == 0
    private = iter(("test@example.invalid", "synthetic-password"))
    monkeypatch.setattr(vault.getpass, "getpass", lambda prompt: next(private))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert vault.main(["add-account", "--alias", b.ACCOUNT, *override]) == 0
    capsys.readouterr()

    rows: dict[str, list[dict[str, Any]]] = {
        "operators": LiveBrain.rows("operators", None),
        "data-sets": LiveBrain.rows("data-sets", None),
    }
    owners = [row["id"] for row in rows["data-sets"]]
    rows["data-fields"] = [row for o in owners for row in LiveBrain.rows("data-fields", o)]
    result = passing(warnings=False)
    names = {"Return": "returns"}
    metrics = {names.get(k, k.lower()): v for k, v in result["metrics"].items()}
    plan = {
        "project": str(project),
        "world": str(tmp_path / "world"),
        "packages": str(Path(pytest.__file__).parents[1]),
        "link": "https://worldquantbrain.withpersona.com/verify?inquiry-id=inq_private",
        "options": OPTIONS,
        "rows": rows,
        "result": {"metrics": metrics, "checks": result["checks"]},
        "correlation": correlation_body(0.2),
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setattr(wq_request, "HOME", tmp_path)
    monkeypatch.setattr(wq_request, "POLL_SEC", 0.05)
    return Session(tmp_path, zones, capsys)


def until(ready: Callable[[], bool], seconds: float = 60) -> None:
    limit = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < limit
        time.sleep(0.02)


def most_at_once(log: Path) -> int:
    """Simulations that were open at the same time, from the order of the requests."""
    now = most = 0
    for row in map(json.loads, log.read_text(encoding="utf-8").splitlines()):
        now += (row["method"], row["path"], row["code"]) == ("POST", "/simulations", 201)
        now -= row["done"]
        most = max(most, now)
    return most


def test_a_whole_session(session: Session) -> None:
    session.start(per_request=9, daily=20)
    status = session.ask("status")["output"]
    assert status["simulations_today"][b.ACCOUNT] == {"limit": 380, "used": 0, "left": 380}

    refused = session.ask("check", code=1, expression="rank(close)")
    assert refused["error"] == "LOGIN_REQUIRED", refused
    assert session.used() == 0

    assert session.ask("login")["output"]["status"] == "authenticated"  # the final answer
    collected = session.ask("catalog")["output"]
    assert collected["status"] == "COMPLETE" and collected["settings_error"] is None
    name = Path(collected["path"]).name

    settings = {"decay": 4, "neutralization": "SECTOR", "truncation": 0.05, "nanHandling": "ON"}
    grid = {"region": "USA", "universe": "TOP3000", "delay": 1}
    checked = session.ask(
        "check", expression="rank(ts_mean(close, 20))", catalog=name, settings=settings, **grid
    )["output"]
    sent = {"pasteurization": "ON", "unitHandling": "VERIFY"} | settings | grid
    assert checked["settings"] == sent and checked["omitted"] == ["ledger_db"]
    (posted,) = session.posted()
    assert posted["settings"].items() >= sent.items()
    assert (checked["sim_slots_consumed"], session.used()) == (1, 1)

    evolved = session.ask("evolve", catalog=name, campaign_id="first", sims=9, parallel=3)["output"]
    assert evolved["omitted"] == ["excluded_fields", "ledger_db"]
    assert evolved["submittable"] and evolved["by_kind"]["robustness"]["trials"]
    # The robustness test is inside the number that was asked for, and so reserved.
    assert 3 < evolved["sim_slots_consumed"] <= 9
    assert len(session.posted()) == 1 + evolved["sim_slots_consumed"] == session.used()
    assert most_at_once(session.world / "wire.jsonl") == 3

    before = len(session.posted())
    places = [f"/simulations/S{before + n}" for n in (1, 2, 3)]
    (session.world / "hold").touch()

    def in_flight() -> bool:  # all three accepted, and read so often that they could be done
        log = (session.world / "wire.jsonl").read_text(encoding="utf-8")
        return all(log.count(f'"{place}"') >= 3 for place in places)

    stopper = threading.Thread(target=lambda: (until(in_flight), session.stop()))
    stopper.start()
    began = time.monotonic()
    stopped = session.ask(
        "evolve", code=1, catalog=name, campaign_id="second", sims=9, parallel=3, seed=7
    )
    stopper.join(150)
    assert stopped["error"] == "INTERRUPTED" and time.monotonic() - began < b.GRACE_SEC
    assert stopped["unread_simulations"] == sorted(places)
    assert session.used() == before + 9  # a stopped request keeps its whole reservation

    (session.world / "hold").unlink()
    session.start(per_request=9, daily=before + 9)
    recovered = session.ask("recover")["output"]
    assert recovered["omitted"] == ["ledger_db"]
    assert sorted(row["location"] for row in recovered["simulations"]) == sorted(places)
    assert {row["status"] for row in recovered["simulations"]} == {"JUDGED"}
    assert session.ask("recover")["output"]["open_simulations"] == 0
    alpha = recovered["simulations"][0]["alpha_id"]
    assert session.ask("correlation", alpha_id=alpha)["output"]["alpha_id"] == alpha
    full = session.ask("check", code=1, expression="rank(open)")
    assert full["error"] == "LIMIT_EXCEEDED" and len(session.posted()) == before + 3
    today = session.ask("status")["output"]["simulations_today"][b.ACCOUNT]
    assert today["used"] == before + 3
    session.stop()

    replies = "".join(p.read_text("utf-8") for p in (session.home / "outbox").iterdir())
    assert not [secret for secret in SECRETS if secret in replies]
    wire = (session.world / "wire.jsonl").read_text(encoding="utf-8")
    assert "submit" not in wire and '"DELETE"' not in wire
