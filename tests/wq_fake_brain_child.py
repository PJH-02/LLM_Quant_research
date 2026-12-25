"""The broker's child process with a fake BRAIN. Started only by test_wq_broker_end_to_end.py.

    python -I -S -B -X utf8 wq_fake_brain_child.py <plan.json> <command> ...

Everything but HTTP, the clock of the waits and the user's keyboard is real: the snapshot's own
broker module, CLI, runner and the pinned client.
"""

import io
import json
import sys
import time
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

PLAN = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
PROJECT, WORLD = Path(PLAN["project"]), Path(PLAN["world"])
sys.path[:0] = [str(PROJECT / "src"), str(PROJECT / "tools"), PLAN["packages"]]

import requests
import wq_broker

LINK = PLAN["link"]


def wire(**row):
    with (WORLD / "wire.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")


def rows(name):
    path = WORLD / name
    return (
        [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []
    )


def answer(method, url, body):
    """Status, body and headers. Nothing else exists, so any other request fails the test."""
    path, query = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
    parts = path.strip("/").split("/")
    logged_in = (WORLD / "logged_in").exists()
    if (method, path) == ("POST", "/authentication"):
        headers = {"WWW-Authenticate": "Persona", "Location": "persona?inquiry=inq_private"}
        return 401, None, headers | {"Set-Cookie": "challenge=private-cookie; Path=/"}
    if (method, path) == ("GET", "/authentication/persona"):
        return 302, None, {"Location": LINK}
    if (method, path) == ("POST", "/authentication/persona"):
        if not (WORLD / "face_done").exists():
            return 403, None, {}
        (WORLD / "logged_in").touch()
        return 201, None, {"Set-Cookie": "t=private-cookie; Path=/"}
    if not logged_in:
        return 401, None, {}
    if (method, path) == ("GET", "/authentication"):
        return 200, {"token": {"expiry": 36000}}, {}
    if (method, path) == ("OPTIONS", "/simulations"):
        return 200, PLAN["options"], {}
    if (method, path) == ("POST", "/simulations"):
        number = len(rows("posted.jsonl")) + 1
        with (WORLD / "posted.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(json.loads(body)) + "\n")
        return 201, None, {"Location": f"/simulations/S{number}"}
    if method != "GET":
        raise AssertionError(f"{method} {path}")
    if path == "/operators":
        return 200, PLAN["rows"]["operators"], {}
    if path in ("/data-sets", "/data-fields"):
        found = PLAN["rows"][path[1:]]
        if path == "/data-fields":
            found = [row for row in found if row["dataset"]["id"] == query["dataset.id"]]
        offset = int(query.get("offset", 0))
        return 200, {"count": len(found), "results": found[offset:][:50]}, {}
    if parts[0] == "simulations":
        seen = sum(row["path"] == path for row in rows("wire.jsonl"))
        if (WORLD / "hold").exists() or seen < 3:
            return 200, {"progress": seen / 10_000}, {"Retry-After": "1"}
        return 200, {"status": "COMPLETE", "alpha": f"A{parts[1][1:]}"}, {}
    if parts[0] == "alphas":
        posted = rows("posted.jsonl")[int(parts[1][1:]) - 1]
        result = PLAN["result"]
        if parts[2:] == ["check"]:
            return 200, {"is": {"checks": result["checks"]}}, {}
        if parts[2:3] == ["correlations"]:
            return 200, PLAN["correlation"], {}
        alpha = {"id": parts[1], "type": "REGULAR", "settings": posted["settings"]}
        metrics = {**result["metrics"], "checks": result["checks"]}
        return 200, alpha | {"regular": {"code": posted["regular"]}, "is": metrics}, {}
    raise AssertionError(f"{method} {path}")


def send(self, request, **kwargs):
    url = urlsplit(request.url)
    assert url.netloc == "api.worldquantbrain.com"
    code, body, headers = answer(request.method, url, request.body)
    wire(method=request.method, path=url.path, code=code, done=bool(body and "alpha" in body))
    message = Message()
    for key, value in headers.items():
        message[key] = value
    response = requests.Response()
    response.status_code, response.request, response.url = code, request, request.url
    response.headers.update({"Content-Type": "application/json", **headers})
    response.raw = SimpleNamespace(_original_response=SimpleNamespace(msg=message))
    response._content = json.dumps({} if body is None else body).encode()
    response._content_consumed = True
    return response


class Clock:
    """Waits pass a hundred times faster, but still sleep, so that an interrupt can arrive."""

    skipped = 0.0

    def time(self):
        return time.time()

    def monotonic(self):
        return time.monotonic() + self.skipped

    def sleep(self, seconds):
        time.sleep(min(seconds, 0.01))
        self.skipped += seconds


class Keyboard(io.StringIO):
    def isatty(self):
        return True


def enter():
    """The user finishes the face check, then presses Enter."""
    (WORLD / "face_done").touch()
    return "\n"


requests.adapters.HTTPAdapter.send = send
wq_broker.use_snapshot(PROJECT)
from adapters.genomic_wqb import brain_reads, headless_runner, module_guard

api = module_guard.load_pure_module("wqb_api", wqb_root=PROJECT.parent / "GenomicWQB")
for module, name in ((brain_reads, "time"), (headless_runner, "time"), (api, "_time")):
    setattr(module, name, Clock())
if sys.argv[2] == "login":
    sys.stdin, wq_broker.read_line = Keyboard(), enter
raise SystemExit(wq_broker.child(PROJECT, sys.argv[2:]))
