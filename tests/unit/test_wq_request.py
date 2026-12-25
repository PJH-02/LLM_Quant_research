from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tools import wq_broker as b
from tools import wq_request as r


@pytest.fixture
def home(tmp_path, monkeypatch):
    for folder in ("inbox", "outbox"):
        (tmp_path / folder).mkdir()
    monkeypatch.setattr(r, "HOME", tmp_path)
    monkeypatch.setattr(r, "POLL_SEC", 0.02)
    return tmp_path


def answer(home, *endings):
    """A broker that answers the first request, with one file after the other."""

    def run():
        while not (found := list((home / "inbox").glob("*.json"))):
            time.sleep(0.01)
        for ending, reply in endings:
            time.sleep(0.05)
            b.send_reply(reply, found[0].stem + ending, home, home / "outbox")

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_it_speaks_the_language_of_the_broker():
    assert set(r.COMMANDS) == b.ARGUMENTS.keys() and not any("submit" in c for c in r.COMMANDS)
    assert (r.ID, r.WAITING) == (b.ID, b.WAITING)
    text = (Path(b.__file__).parents[1] / "scripts/wq_broker_setup.ps1").read_text("utf-8-sig")
    assert f"$base = '{r.HOME!s}'" in text


def test_a_request_is_complete_when_the_broker_can_see_it(home, capsys):
    answer(home, (".json", b.result(0, None, {"reason": "통과"})))
    args = ["check", "expression=rank(-returns)", "delay=1", 'settings={"decay":4}']
    assert r.main([*args, "campaign_id=x=y"]) == 0
    assert json.loads(capsys.readouterr().out)["output"] == {"reason": "통과"}
    (path,) = (home / "inbox").iterdir()
    sent = b.parse(b.request_bytes(path))
    assert sent["id"] == path.stem and sent["command"] == "check" and b.matches(b.ID, path.stem)
    assert sent["args"] == {
        "expression": "rank(-returns)",
        "delay": 1,
        "settings": {"decay": 4},
        "campaign_id": "x=y",
    }


def test_a_face_check_is_waited_for(home, capsys):
    waiting = b.result(None, b.WAITING, None, "Face check needed in the broker window")
    done = b.result(0, None, {"status": "authenticated"})
    answer(home, (".json", waiting), (".final.json", done))
    assert r.main(["login", "--id", "l1"]) == 0
    shown = capsys.readouterr()
    assert json.loads(shown.out) == done and shown.err.count("Face check needed") == 1


def test_a_reply_that_is_locked_for_a_moment_is_read_again(home, capsys, monkeypatch):
    b.send_reply(b.result(0, None, {"status": "OK"}), "a.json", home, home / "outbox")
    original, denied = Path.read_text, []

    def locked(path, *args, **kwargs):
        if path.name == "a.json" and len(denied) < 2:
            denied.append(path)
            raise PermissionError(13, "Permission denied")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    assert r.main(["--wait", "a"]) == 0
    assert len(denied) == 2 and capsys.readouterr().err.count("Trying again") == 2


def test_errors_and_the_time_limit(home, capsys, tmp_path):
    answer(home, (".json", b.result(1, "LOGIN_REQUIRED"))).join(0)
    file = tmp_path / "args.json"
    file.write_text('{"alpha_id": "123"}', encoding="utf-8-sig")  # as PowerShell writes it
    assert r.main(["correlation", "--args-file", str(file), "--id", "a"]) == 1
    assert json.loads((home / "inbox/a.json").read_text("utf-8"))["args"] == {"alpha_id": "123"}

    assert r.main(["status", "--id", "b", "--timeout", "0.1"]) == 3
    assert "--wait b" in capsys.readouterr().err
    b.send_reply(b.result(0, None, {"status": "OK"}), "b.json", home, home / "outbox")
    assert r.main(["--wait", "b"]) == 0

    before = sorted((home / "inbox").iterdir())
    for bad in (
        ["status", "--id", "b"],  # used
        ["check", "expression"],
        ["correlation", "alpha_id=1", "--args-file", str(file)],
        ["check", "--args-file", str(tmp_path / "missing.json")],
    ):
        assert r.main(bad) == 2
    for bad in (["submit"], [], ["status", "--id", "../x"], ["status", "--wait", "b"]):
        with pytest.raises(SystemExit):
            r.main(bad)
    assert sorted((home / "inbox").iterdir()) == before


def test_without_a_broker_nothing_is_created(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(r, "HOME", tmp_path / "absent")
    assert r.main(["status"]) == 2
    assert "Not sent" in capsys.readouterr().err and not (tmp_path / "absent").exists()
