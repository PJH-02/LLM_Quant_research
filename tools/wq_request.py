"""Send one request to the running WQ broker and print its answer. Needs no elevation.

    python tools/wq_request.py status
    python tools/wq_request.py check expression="rank(-returns)" settings={"decay":4}
    python tools/wq_request.py evolve --args-file evolve.json --timeout 7200
    python tools/wq_request.py --wait evolve-20261225t101500-3f2a

A value that is JSON (a number, list, object or quoted text) is read as such, anything else is
text. PowerShell 5.1 removes quotes inside an argument, so use --args-file for objects there. The
broker checks every argument. docs/tickets/wq-broker.md lists them and the error codes.

Exit code: 0 done, 1 the answer names an error, 2 not sent, 3 no answer within the time limit.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HOME = Path("C:/Program Files/WQBroker")
COMMANDS = ("status", "login", "catalog", "check", "evolve", "correlation", "recover")
ID = r"[a-z0-9][a-z0-9_-]{0,47}"
WAITING = "WAITING_FOR_USER"
POLL_SEC = 0.5


def argument(text: str) -> tuple[str, Any]:
    name, found, value = text.partition("=")
    if not found or not name:
        raise ValueError(f"{text!r} is not NAME=VALUE")
    try:
        return name, json.loads(value)
    except ValueError:
        return name, value


def arguments(pairs: list[str], file: Path | None) -> dict[str, Any]:
    given = json.loads(file.read_text(encoding="utf-8-sig")) if file else {}
    if not isinstance(given, dict):
        raise TypeError("--args-file must hold one JSON object")
    for name, value in map(argument, pairs):
        if name in given:
            raise ValueError(f"{name} is given twice")
        given[name] = value
    return given


def send(home: Path, rid: str, command: str, args: dict[str, Any]) -> None:
    """Write under another name and rename, so that the broker never sees half a request."""
    target = home / "inbox" / f"{rid}.json"
    if target.exists() or (home / "outbox" / target.name).exists():
        raise FileExistsError(f"The id {rid} is already used")
    draft = target.with_suffix(".tmp")
    with draft.open("x", encoding="utf-8") as stream:
        json.dump({"id": rid, "command": command, "args": args}, stream)
    draft.rename(target)


def read(path: Path) -> dict[str, Any] | None:
    """The reply, or None while there is none that can be read."""
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None
    except PermissionError as exc:  # for a moment while Windows renames or scans a new file
        print(f"Trying again: {exc}", file=sys.stderr, flush=True)
        return None


def wait(home: Path, rid: str, seconds: float) -> dict[str, Any] | None:
    """The answer, or None after the time limit. A login with a face check has a second one."""
    until = time.monotonic() + seconds
    first, final = (home / "outbox" / f"{rid}{ending}" for ending in (".json", ".final.json"))
    told = False
    while True:
        if (reply := read(final)) is not None:
            return reply
        if not told and (reply := read(first)) is not None:
            if reply["error"] != WAITING:
                return reply
            told = True
            print(reply["error_text"], file=sys.stderr, flush=True)
        if time.monotonic() >= until:
            return None
        time.sleep(POLL_SEC)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", nargs="?", choices=COMMANDS)
    parser.add_argument("arguments", nargs="*", metavar="NAME=VALUE")
    parser.add_argument("--args-file", type=Path, help="A JSON object with the arguments.")
    parser.add_argument("--id", help="Default: the command, the time and a random part.")
    parser.add_argument("--wait", metavar="ID", help="Send nothing, wait for an earlier request.")
    parser.add_argument("--timeout", type=float, default=600, help="Seconds to wait. Default 600.")
    args = parser.parse_args(argv)
    if (args.command is None) == (args.wait is None):
        parser.error("give a command or --wait ID")
    if args.wait and (args.arguments or args.args_file or args.id):
        parser.error("--wait takes only an id")
    stamp = datetime.now(UTC).strftime("%Y%m%dt%H%M%S")
    rid = args.wait or args.id or f"{args.command}-{stamp}-{uuid.uuid4().hex[:4]}"
    if not re.fullmatch(ID, rid):
        parser.error("an id has 1 to 48 lower-case letters, digits, - or _")
    try:
        if args.wait is None:
            given = arguments(args.arguments, args.args_file)
            send(HOME, rid, args.command, given)
            print(f"Sent as {rid}", file=sys.stderr, flush=True)
    except (OSError, TypeError, ValueError) as exc:
        print(f"Not sent. {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    reply = wait(HOME, rid, args.timeout)
    if reply is None:
        print(
            f"No answer within {args.timeout:g} s. The request stays in the inbox: the broker may "
            f"still run it, now or at its next start. Do not send it again. Look later with "
            f"--wait {rid}",
            file=sys.stderr,
        )
        return 3
    sys.stdout.buffer.write((json.dumps(reply, ensure_ascii=False, indent=2) + "\n").encode())
    sys.stdout.flush()
    return 1 if reply["error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
