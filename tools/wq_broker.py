"""Offline Git export and the administrator's ephemeral Windows WQ broker.

The elevated side never runs Git. A bundle is a sequence of length-prefixed
raw objects in tree order. Only a verified parent determines names and hashes.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

ZONE = Path("C:/QuantResearchOS/zones/zone_c")
MAX_REQUEST = 64 * 1024
ID = r"[a-z0-9][a-z0-9_-]{0,47}"
NAME = r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}"
CATALOG = NAME + r"\.json"
ACCOUNT = "wq_rc_main"
Json = dict[str, Any]


def require(ok: object) -> None:
    if not ok:
        raise ValueError("invalid broker input")


def matches(pattern: str, text: object) -> bool:
    return isinstance(text, str) and re.fullmatch(pattern, text) is not None


def walk_objects(
    project: bool, fetch: Callable[[str, str], bytes], destination: Path | None
) -> str:
    def read(kind: str, oid: str) -> bytes:
        data = fetch(kind, oid)
        actual = hashlib.sha1(f"{kind} {len(data)}\0".encode() + data).hexdigest()
        require(not oid or oid == actual)
        return data

    def tree(oid: str, parent: str) -> None:
        entries = read("tree", oid)
        while entries:
            header, sep, rest = entries.partition(b"\0")
            require(sep and len(rest) >= 20)
            mode, name = header.split(b" ", 1)
            child, entries = rest[:20].hex(), rest[20:]
            if not parent and name not in (
                {b"src", b"policies", b"tools", b"scripts", b"uv.lock", b"pyproject.toml"}
                if project
                else {b"server"}
            ):
                continue
            if parent == "tools/" and name != b"wq_broker.py":
                continue
            if parent == "scripts/" and name != b"wq_broker.ps1":
                continue
            if not project and not name.endswith(b".py") and parent:
                continue
            leaf = name.decode("ascii")
            require(matches(r"[A-Za-z0-9_.-]{1,128}", leaf) and not leaf.endswith("."))
            require(not Path(leaf).is_reserved())
            relative = parent + leaf
            if mode == b"40000":
                tree(child, relative + "/")
            else:
                require(mode in (b"100644", b"100755"))
                blob = read("blob", child)
                if destination:
                    target = destination / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as file:
                        file.write(blob)

    commit = read("commit", "")
    revision = hashlib.sha1(f"commit {len(commit)}\0".encode() + commit).hexdigest()
    if destination:
        require(project or revision.startswith("2f57dd2"))
        print("Project" if project else "GenomicWQB", revision, flush=True)
        require(input("Enter independently verified full commit ID: ") == revision)
        destination.mkdir()
    root = commit.split(b"\n", 1)[0].decode("ascii")
    require(matches("tree [0-9a-f]{40}", root))
    tree(root[5:], "")
    return revision


def export(repo: Path, revision: str, output: Path, project: bool) -> None:
    """Non-elevated preparation only. No checkout or filters."""
    require(matches("[0-9a-f]{40}", revision))
    if sys.platform == "win32":
        require(not ctypes.windll.shell32.IsUserAnAdmin())
    with (
        output.open("xb") as out,
        subprocess.Popen(
            ["git", "--no-replace-objects", "-C", str(repo), "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env={**os.environ, "PYTHONUTF8": "1", "GIT_OPTIONAL_LOCKS": "0"},
        ) as git,
    ):

        def fetch(kind: str, oid: str) -> bytes:
            assert git.stdin and git.stdout
            git.stdin.write((oid or revision).encode() + b"\n")
            git.stdin.flush()
            _, actual, size = git.stdout.readline().split()
            require(actual.decode() == kind and 0 <= int(size) <= 32 << 20)
            data = git.stdout.read(int(size))
            require(git.stdout.read(1) == b"\n")
            out.write(len(data).to_bytes(4) + data)
            return data

        require(walk_objects(project, fetch, None) == revision)
        assert git.stdin
        git.stdin.close()
        require(git.wait() == 0)


def restore(source: BinaryIO, destination: Path, project: bool) -> None:
    def fetch(kind: str, oid: str) -> bytes:
        prefix = source.read(4)
        size = int.from_bytes(prefix)
        require(len(prefix) == 4 and size <= 32 << 20)
        data = source.read(size)
        require(len(data) == size)
        return data

    walk_objects(project, fetch, destination)
    require(not source.read(1))


def prepare(home: Path, run: Path) -> Path:
    project = run / "project"
    genomic = run / "GenomicWQB"
    for name, target in (("project", project), ("genomic", genomic)):
        with (home / (name + ".objects")).open("rb") as stream:
            restore(stream, target, target == project)
    for relative in ("tools/wq_broker.py", "scripts/wq_broker.ps1"):
        bootstrap = (home / Path(relative).name).read_text(encoding="utf-8")
        require(bootstrap == (project / relative).read_text(encoding="utf-8"))
    # w1_seeder may call load_pure_module without the explicit CLI root.
    policy = project / "policies/wq_accounts.yaml"
    text, count = re.subn(
        r"(?m)^genomic_wqb_root:.*$",
        "genomic_wqb_root: " + json.dumps(genomic.as_posix()),
        policy.read_text(encoding="utf-8"),
    )
    require(count == 1 and (genomic / "server/wqb_api.py").is_file())
    policy.write_text(text, encoding="utf-8")
    subprocess.run(
        [
            str(home / "uv.exe"),
            "sync",
            "--frozen",
            "--no-config",
            "--no-cache",
            "--no-dev",
            "--no-install-project",
            "--no-python-downloads",
            "--no-build",
            "--link-mode",
            "copy",
            "--python",
            sys.executable,
        ],
        cwd=project,
        check=True,
        stdin=subprocess.DEVNULL,
    )
    return project


def unique(pairs: list[tuple[str, Any]]) -> Json:
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def parse(data: bytes) -> Json:
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise TypeError("expected object")
    return obj


def regular(path: Path) -> None:
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not reparse(info))


def reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def request_bytes(path: Path) -> bytes:
    # The inbox itself is administrator-owned. Pin the leaf before checking it.
    if sys.platform == "win32":
        import msvcrt
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create.restype = wintypes.HANDLE
        # GENERIC_READ, exclusive sharing, OPEN_EXISTING, OPEN_REPARSE_POINT
        handle = create(str(path), 0x80000000, 0, None, 3, 0x00200000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # FileAttributeTagInfo on this handle, never a second path lookup.
            tag = (wintypes.DWORD * 2)()
            if not kernel.GetFileInformationByHandleEx(
                wintypes.HANDLE(handle), 9, ctypes.byref(tag), ctypes.sizeof(tag)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            require(not tag[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            kernel.CloseHandle(wintypes.HANDLE(handle))
            raise
    else:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not reparse(info))
        require(0 < info.st_size <= MAX_REQUEST)
        data = stream.read(MAX_REQUEST + 1)
        require(len(data) == info.st_size)
        return data


def integer(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("integer out of range")
    return value


def expression(value: object) -> None:
    require(matches(r"[A-Za-z0-9_ ().,+*/<>=!?:&|-]{1,2048}", value))
    require(isinstance(value, str) and value.strip() and "--" not in value and ".." not in value)


def grid(args: Json) -> None:
    require(matches(r"[A-Z]{3}", args.get("region", "USA")))
    require(matches(r"[A-Z][A-Z0-9_]{1,31}", args.get("universe", "TOP3000")))
    integer(args.get("delay", 1), 0, 1)


def command(request: Json, rid: str, catalogs: Path, seeds: Path) -> tuple[list[str], int]:
    require(set(request) == {"id", "command", "args"} and request["id"] == rid)
    name, args = request["command"], request["args"]
    require(isinstance(args, dict) and isinstance(name, str))
    options = {"region", "universe", "delay"}
    allowed = {
        "status": set(),
        "login": {"account"},
        "check": options | {"account", "expression"},
        "correlation": options | {"account", "alpha_id"},
        "catalog": options | {"account", "datasets"},
        "evolve": {"account", "catalog", "campaign_id", "sims", "seed", "seeds"},
    }
    require(name in allowed and args.keys() <= allowed[name])
    if name == "status":
        return [name], 0
    require(args.get("account", ACCOUNT) == ACCOUNT)
    argv = [name, "--account", ACCOUNT]
    if name == "login":
        return argv, 0
    argv.append("--live")
    if name == "evolve":
        require(matches(NAME, args.get("campaign_id")))
        require(matches(CATALOG, args.get("catalog")) and not Path(args["catalog"]).is_reserved())
        path = catalogs / args["catalog"]
        for parent in (catalogs, *catalogs.parents):
            require(not reparse(parent.lstat()) and not parent.is_symlink())
        regular(path)
        cost = integer(args.get("sims"), 1, 2**31 - 1)
        seed = integer(args.get("seed", 0), 0, 2**32 - 1)
        argv += [
            "--catalog-file",
            str(path),
            "--campaign-id",
            args["campaign_id"],
            "--sims",
            str(cost),
            "--seed",
            str(seed),
        ]
        if "seeds" in args:
            rows = args["seeds"]
            require(isinstance(rows, list) and 1 <= len(rows) <= 128)
            for row in rows:
                require(isinstance(row, dict) and set(row) == {"expression", "settings", "genome"})
                expression(row["expression"])
                require(isinstance(row["settings"], dict) and row["settings"].keys() == options)
                grid(row["settings"])
                genome = row["genome"]
                require(
                    isinstance(genome, dict) and set(genome) == {"source_atom_ids", "economic_idea"}
                )
                atoms = genome["source_atom_ids"]
                require(isinstance(atoms, list) and atoms and all(matches(NAME, a) for a in atoms))
                idea = genome["economic_idea"]
                require(
                    isinstance(idea, str)
                    and idea.strip()
                    and idea.isprintable()
                    and len(idea) <= 500
                )
            with seeds.open("x", encoding="utf-8") as out:
                json.dump(rows, out)
            argv += ["--seeds-file", str(seeds)]
        return argv, cost
    grid(args)
    for key in sorted(options & args.keys()):
        argv.append(f"--{key}={args[key]}")
    if name == "check":
        expression(args.get("expression"))
        argv.append("--expression=" + args["expression"])
        return argv, 1
    if name == "correlation":
        require(matches("[A-Za-z0-9]{1,32}", args.get("alpha_id")))
        argv += ["--alpha-id", args["alpha_id"]]
    if name == "catalog" and "datasets" in args:
        names = args["datasets"]
        require(isinstance(names, list) and 1 <= len(names) <= 128)
        require(all(matches(NAME, n) for n in names))
        argv += ["--datasets", ",".join(names)]
    return argv, 0


# Allow known fields and values. Never relay arbitrary error bodies or free text.
NUMERIC = {
    "operators",
    "fields",
    "datasets",
    "missing_dataset_count",
    "requests",
    "elapsed_seconds",
    "missing_datasets",
    "delay",
    "sim_slots_consumed",
    "self_corr",
    "prod_corr",
    "correlation",
    "slots",
    "attempts",
    "reported",
    "sims_requested",
    "sims_for_search",
    "sims_for_robustness",
    "random_seed",
    "distinct_hypotheses",
    "distinct_niches",
    "sharpe",
    "returns",
    "turnover",
    "fitness",
    "drawdown",
    "margin",
    "longCount",
    "shortCount",
    "Sharpe",
    "Returns",
    "Turnover",
    "Fitness",
    "Drawdown",
    "Margin",
    "value",
    "limit",
}
LABELS = {
    "OK",
    "authenticated",
    "INCOMPLETE",
    "COMPLETE",
    "SUBSET",
    "live",
    "SIMS_USED",
    "NO_NEW_CANDIDATE",
    "GENERATED",
    "SYNTAX_VALID",
    "SIMULATED",
    "METRIC_CHECKED",
    "SUBMISSION_CHECKED",
    "SUBMITTABLE",
    "REPORTED",
    "CHECKS_PENDING",
    "CHECK_UNVERIFIED",
    "UNVERIFIABLE_WITHOUT_SUBMIT",
    "CHECKS_FAIL",
    "CORR_BLOCKED",
    "PASS",
    "FAIL",
    "WARNING",
    "PENDING",
    "ERROR",
}


def public(obj: Json, catalogs: Path) -> Json:
    result: Json = {}
    for key, value in obj.items():
        if key in NUMERIC and type(value) in (int, float) and math.isfinite(value):
            result[key] = value
        elif key in {
            "ledger_exists",
            "wqb_server_exists",
            "budget_defaults_ok",
            "routing_config_ok",
            "is_summary_fallback",
            "accepted",
            "measured",
        }:
            if type(value) is bool:
                result[key] = value
        elif key in {"status", "mode", "state", "lifecycle_state", "result", "stop_reason"}:
            if isinstance(value, str) and value in LABELS:
                result[key] = value
        elif (
            key in {"alpha_id", "name"}
            and matches("[A-Za-z0-9]{1,32}" if key == "alpha_id" else "[A-Z_]{1,64}", value)
            or key == "account"
            and value == ACCOUNT
        ):
            result[key] = value
        elif key == "path" and isinstance(value, str):
            path = Path(value)
            if path.parent == catalogs and matches(CATALOG, path.name):
                result[key] = value
        elif key in {"metrics", "settings", "catalogs"} and isinstance(value, dict):
            result[key] = public(value, catalogs)
        elif key in {
            "finished",
            "submittable",
            "trials",
            "check_details",
            "unconfirmed",
        } and isinstance(value, list):
            result[key] = [public(row, catalogs) for row in value if isinstance(row, dict)]
    return result


def result(code: int | None, error: str | None, output: Json | None = None) -> Json:
    return {"exit_code": code, "error": error, "output": output}


def run_cli(
    argv: list[str], cwd: Path, catalogs: Path, stop: Callable[[], bool], console: bool = False
) -> Json:
    with subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stdin=None if console else subprocess.DEVNULL,
        stderr=None if console else subprocess.PIPE,
    ) as child:
        try:
            while not stop():
                try:
                    data, _ = child.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                raise KeyboardInterrupt
        except BaseException:
            if child.poll() is None:
                child.kill()
            child.communicate()
            raise
    if console and data.strip() == b"WAITING_FOR_USER":
        return result(child.returncode, "WAITING_FOR_USER")
    try:
        output = public(parse(data), catalogs)
        require(output)
    except (TypeError, ValueError, RecursionError, OverflowError):
        return result(child.returncode, "CLI failed" if child.returncode else "Invalid CLI output")
    return result(child.returncode, "CLI failed" if child.returncode else None, output)


def reserve(
    db: sqlite3.Connection, rid: str, day: str, cost: int, limit: int, daily: int
) -> str | None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM requests WHERE id=?", (rid,)).fetchone():
            return "Reused request ID"
        used = db.execute(
            "SELECT coalesce(sum(cost),0) FROM requests WHERE day=?", (day,)
        ).fetchone()[0]
        refused = cost > limit or (cost > 0 and used + cost > daily)
        db.execute("INSERT INTO requests VALUES(?,?,?)", (rid, day, 0 if refused else cost))
    return "Simulation limit exceeded" if refused else None


def process(
    path: Path,
    db: sqlite3.Connection,
    catalogs: Path,
    limit: int,
    daily: int,
    day: str,
    launch: Callable[[list[str]], Json],
) -> Json:
    rid = path.stem
    try:
        request = parse(request_bytes(path))
        argv, cost = command(request, rid, catalogs, path.parent.parent / f"seed-{rid}.json")
    except (OSError, TypeError, ValueError, RecursionError):
        return result(None, reserve(db, rid, day, 0, limit, daily) or "Invalid request")
    reason = reserve(db, rid, day, cost, limit, daily)
    if reason:
        return result(None, reason)
    print("Running", rid, json.dumps(request, ensure_ascii=True), flush=True)
    return launch(argv)


def serve(
    run: Path,
    db: sqlite3.Connection,
    catalogs: Path,
    limit: int,
    daily: int,
    end: datetime,
    launch: Callable[[list[str], Callable[[], bool]], Json],
) -> None:
    inbox = run / "inbox"
    outbox = run / "outbox"
    day = datetime.now(UTC).date()
    until = time.monotonic() + (end - datetime.now(UTC)).total_seconds()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, day TEXT, cost INTEGER);
        CREATE TRIGGER IF NOT EXISTS immutable BEFORE UPDATE ON requests
          BEGIN SELECT RAISE(ABORT,'immutable'); END;
        CREATE TRIGGER IF NOT EXISTS permanent BEFORE DELETE ON requests
          BEGIN SELECT RAISE(ABORT,'immutable'); END;
    """)
    active = None

    def stopped() -> bool:
        now = datetime.now(UTC)
        return (
            now >= end
            or now.date() != day
            or time.monotonic() >= until
            or os.path.lexists(inbox / "STOP")
        )

    def guarded(argv: list[str]) -> Json:
        if stopped():
            raise KeyboardInterrupt
        return launch(argv, stopped)

    print(
        f"Ready until {end.isoformat()} UTC (or midnight). Inbox {inbox} Outbox {outbox}",
        flush=True,
    )
    try:
        while not stopped():
            for path in inbox.iterdir():
                if stopped():
                    return
                if not matches(ID + r"\.json", path.name) or path.is_reserved():
                    continue
                dest = outbox / path.name
                if dest.exists():
                    continue
                active = path.stem
                reply = process(path, db, catalogs, limit, daily, day.isoformat(), guarded)
                temp = outbox / "reply.tmp"
                temp.write_text(json.dumps(reply, allow_nan=False), encoding="utf-8")
                temp.replace(dest)
                active = None
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("Stop requested", flush=True)
    finally:
        print("Broker stopped. Active request:", active or "none", flush=True)


def child(project: Path, argv: list[str], resume: bool) -> int:
    # -I -S: add only the two protected import roots, never process .pth.
    sys.path[:0] = [str(project / "src"), str(project / ".venv/Lib/site-packages")]
    from silos.worldquant.cli import main

    # The CLI requires a real private console. Answer q on a challenge.
    # Only another explicit login may try completing it once.
    class LoginInput:
        prompted = False

        def isatty(self) -> bool:
            return sys.__stdin__ is not None and sys.__stdin__.isatty()

        def readline(self) -> str:
            attempt = resume and not self.prompted
            self.prompted = True
            return "\n" if attempt else "q\n"

    login = LoginInput()
    if argv[0] == "login":
        require(sys.stdin.isatty() and sys.stderr.isatty())
        sys.stdin = login
    code = main([*argv, "--wqb-root", str(project.parent / "GenomicWQB")])
    if code and login.prompted:
        print("WAITING_FOR_USER")
    return code


def contain_children() -> int:
    """Windows x64 Job Object. The broker holds the only, non-inheritable handle."""
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    job = wintypes.HANDLE(handle)
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on Win64, LimitFlags at offset 16.
    info = (wintypes.DWORD * 36)()
    info[4] = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(-1)):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def start(run: Path) -> None:
    import msvcrt

    require(sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8)
    require(ctypes.windll.shell32.IsUserAnAdmin() and sys.flags.isolated and sys.flags.no_site)
    require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty())
    home = Path(__file__).parent
    require(run.parent == home and Path.cwd() == run)
    contain_children()
    state = home / "state"
    with (state / "broker.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        project = prepare(home, run)
        limit = integer(int(input("Simulations per request [1]: ") or "1"), 0, 2**31 - 1)
        daily = integer(int(input("Simulations per UTC day [1]: ") or "1"), 0, 2**31 - 1)
        minutes = integer(
            int(input("End after minutes [15], at latest midnight UTC: ") or "15"), 1, 1440
        )
        now = datetime.now(UTC)
        end = min(
            now + timedelta(minutes=minutes),
            (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0),
        )
        pending = False
        catalogs = ZONE / "catalogs"

        def launch(argv: list[str], stop: Callable[[], bool]) -> Json:
            nonlocal pending
            login = argv[0] == "login"
            prefix = [
                sys.executable,
                "-I",
                "-S",
                "-B",
                "-X",
                "utf8",
                str(project / "tools/wq_broker.py"),
                "resume" if pending and login else "cli",
            ]
            reply = run_cli([*prefix, *argv], project, catalogs, stop, login)
            if login:
                pending = reply["error"] == "WAITING_FOR_USER"
            return reply

        with closing(sqlite3.connect(state / "requests.sqlite")) as db:
            serve(run, db, catalogs, limit, daily, end, launch)


if __name__ == "__main__":
    mode, *args = sys.argv[1:]
    if mode == "export":
        kind, repo, rev, target = args
        require(kind in {"project", "genomic"})
        export(Path(repo), rev, Path(target), kind == "project")
    elif mode == "start":
        start(Path(args[0]))
    elif mode in ("cli", "resume"):
        raise SystemExit(child(Path(__file__).parents[1], args, mode == "resume"))
    else:
        raise SystemExit("Unknown mode")
