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
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

ZONE = Path("C:/QuantResearchOS/zones/zone_c")
MAX_REQUEST = 64 * 1024
# After STOP or Ctrl+C. The CLI returns with every accepted location once its current HTTP call
# ends, and then writes its report. A login has nothing to save.
GRACE_SEC = 120.0
LOGIN_GRACE_SEC = 10.0
WAITING = "WAITING_FOR_USER"
FINAL = ".final.json"  # how a login ended that was answered WAITING. No request id has a dot.
FACE_CHECK_SEC = 30 * 60  # from the link until the login gives up and later requests run
SETTLE_SEC = 2.0  # an unreadable request that no longer changes for so long is refused
PUBLISH_SEC = 10.0  # how long another program may keep a new reply file open
LOGINS_PER_HOUR = 6
ID = r"[a-z0-9][a-z0-9_-]{0,47}"
NAME = r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}"
CATALOG = NAME + r"\.json"
ACCOUNT = "wq_rc_main"
GENOMIC_ID = "2f57dd234a665e372237439860b7d8b650cf51c5"
GRID = {"region", "universe", "delay"}
ARGUMENTS = {
    "status": set(),
    "login": {"account"},
    "check": GRID | {"account", "expression", "catalog", "settings", "collect_evidence"},
    "correlation": GRID | {"account", "alpha_id"},
    "recover": {"account"},
    "catalog": GRID | {"account", "datasets", "add_settings_to"},
    "evolve": {
        *("account", "catalog", "campaign_id", "sims"),
        *("seed", "seeds", "parallel", "settings"),
    },
}
CHOICE = r"[A-Z][A-Z0-9_]{0,31}"
# The other six simulation settings. A pattern, or the type and the range of a number. The CLI
# then compares the value with what BRAIN allows, which the catalogue holds.
SETTINGS: dict[str, str | tuple[type, int, int]] = {
    "decay": (int, 0, 512),
    "truncation": (float, 0, 1),
    "neutralization": CHOICE,
    "pasteurization": "ON|OFF",
    "unitHandling": CHOICE,
    "nanHandling": "ON|OFF",
}
PARALLEL_MAX = 3  # max_concurrent_sims of the account in policies/wq_accounts.yaml
Json = dict[str, Any]


def require(ok: object, what: str = "broker input") -> None:
    if not ok:
        raise ValueError(f"invalid {what}")


def matches(pattern: str, text: object) -> bool:
    return isinstance(text, str) and re.fullmatch(pattern, text) is not None


def walk_objects(
    project: bool,
    fetch: Callable[[str, str], bytes],
    destination: Path | None,
    expected: str | None = None,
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
        require(project or revision == GENOMIC_ID)
        require(expected == revision)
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


def restore(source: BinaryIO, destination: Path, project: bool, expected: str) -> None:
    def fetch(kind: str, oid: str) -> bytes:
        prefix = source.read(4)
        size = int.from_bytes(prefix)
        require(len(prefix) == 4 and size <= 32 << 20)
        data = source.read(size)
        require(len(data) == size)
        return data

    walk_objects(project, fetch, destination, expected)
    require(not source.read(1))


UV_URL = (
    "https://files.pythonhosted.org/packages/f6/a3/"
    "c88fa454a7c07785ce63e96b6c1c7b24b5abcb3a6afbc6ad8b29b9bc1a1d/"
    "uv-0.11.2-py3-none-win_amd64.whl"
)
UV_SHA256 = "d4dbcecf6daca8605f46fba232f49e9b49d06ebe3b9cba5e59e608c5be03890e"
PYTHON_URL = "https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg"
PYTHON_SHA256 = "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"


STAGED = {"project.objects", "genomic.objects", "wq_broker.py", "uv.whl", "python.nupkg"}


def client_checkout(root: Path) -> Path:
    """The folder of the pinned client as policies/wq_accounts.yaml names it."""
    text = (root / "policies/wq_accounts.yaml").read_text(encoding="utf-8")
    found = re.findall(r'(?m)^genomic_wqb_root: *("[^"\n]+") *$', text)
    require(len(found) == 1, "genomic_wqb_root in policies/wq_accounts.yaml")
    return Path(json.loads(found[0]))


def drop_old_stages(temp: Path) -> None:
    """Earlier staging folders, 40 MB each. One that holds anything else stays."""
    for folder in temp.glob("wq-stage-*"):
        if reparse(folder.lstat()) or not folder.is_dir():
            continue
        if {item.name for item in folder.iterdir()} <= STAGED:
            shutil.rmtree(folder)
            print("Deleted the earlier staging folder", folder)
        else:
            print("Left alone, it holds other files:", folder)


def stage() -> None:
    """Produce untrusted input for the elevated setup. Never invoke this elevated."""
    from urllib.request import urlopen

    require(sys.platform == "win32" and not ctypes.windll.shell32.IsUserAnAdmin())
    root = Path(__file__).resolve().parents[1]
    genomic = client_checkout(root)
    drop_old_stages(Path(tempfile.gettempdir()))
    scratch = Path(tempfile.mkdtemp(prefix="wq-stage-"))

    def git(repo: Path, *args: str) -> bytes:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(repo), *args],
            env={**os.environ, "PYTHONUTF8": "1", "GIT_OPTIONAL_LOCKS": "0"},
        )

    project_id = git(root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    genomic_id = GENOMIC_ID
    export(root, project_id, scratch / "project.objects", True)
    export(genomic, genomic_id, scratch / "genomic.objects", False)
    broker = git(root, "cat-file", "blob", project_id + ":tools/wq_broker.py")
    (scratch / "wq_broker.py").write_bytes(broker)
    for url, name, expected in (
        (UV_URL, "uv.whl", UV_SHA256),
        (PYTHON_URL, "python.nupkg", PYTHON_SHA256),
    ):
        with urlopen(url, timeout=60) as response, (scratch / name).open("xb") as out:
            shutil.copyfileobj(response, out)
        require(digest(scratch / name) == expected)
    print("Check the setup script and IDs independently. In this ordinary PowerShell run:")
    setup = str(root / "scripts/wq_broker_setup.ps1").replace("'", "''")
    directory = str(scratch).replace("'", "''")
    print(
        r"Start-Process -FilePath 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' "
        "-Verb RunAs -WindowStyle Normal -ArgumentList '-NoProfile -ExecutionPolicy RemoteSigned "
        f'-File "{setup}" -Source "{directory}" -Project {project_id} -Genomic {genomic_id}' + "'"
    )


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def snapshots(home: Path, run: Path, ids: Json) -> tuple[Path, Path]:
    project, genomic = run / "project", run / "GenomicWQB"
    for name, target in (("project", project), ("genomic", genomic)):
        expected = ids[name]
        require(matches("[0-9a-f]{40}", expected))
        with (home / (name + ".objects")).open("rb") as stream:
            restore(stream, target, target == project, expected)
    require((home / "wq_broker.py").read_bytes() == (project / "tools/wq_broker.py").read_bytes())
    require((genomic / "server/wqb_api.py").is_file())
    return project, genomic


def extract_uv(staging: Path) -> None:
    from zipfile import ZipFile

    wheel = staging / "uv.whl"
    require(digest(wheel) == UV_SHA256)
    with (
        ZipFile(wheel) as package,
        package.open("uv-0.11.2.data/scripts/uv.exe") as src,
        (staging / "uv.exe").open("xb") as dst,
    ):
        shutil.copyfileobj(src, dst)
    wheel.unlink()


def inventory(folder: Path) -> str:
    """Cover every name, including unexpected files. Never traverse redirections.

    Our code, the client and Python's own binaries are hashed. The 0.5 GB of libraries would take
    minutes at every start, so size and time stand for them: uv checked their content against the
    lock file, and only administrators can write here.
    """
    manifest = hashlib.sha256()
    venv, lib = folder / "project/.venv", folder / "python/tools/Lib"

    def visit(path: Path) -> None:
        info = path.lstat()
        require(not reparse(info))
        manifest.update(path.relative_to(folder).as_posix().encode() + b"\0")
        if stat.S_ISDIR(info.st_mode):
            manifest.update(b"D")
            for child_path in sorted(path.iterdir(), key=lambda item: item.name):
                visit(child_path)
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            library = path.is_relative_to(venv) or path.is_relative_to(lib)
            seen = f"{info.st_size} {info.st_mtime_ns}" if library else digest(path)
            manifest.update(b"F" + seen.encode() + b"\0")

    for name in ("python", "project", "GenomicWQB"):
        visit(folder / name)
    return manifest.hexdigest()


def publish(staging: Path, home: Path, project_id: str, genomic_id: str) -> None:
    """Verify the protected copies before replacing any active files."""
    ids = {"project": project_id, "genomic": genomic_id, "release": staging.name}
    require(matches("release-[0-9a-f]{32}", staging.name))
    project, genomic = snapshots(staging, staging, ids)
    shutil.copyfile(project / "scripts/wq_broker.ps1", staging / "wq_broker.ps1")
    extract_uv(staging)
    build_environment(staging, project, genomic)
    ids["inventory"] = inventory(staging)
    ids["uv"] = digest(staging / "uv.exe")
    (staging / "approved.json").write_text(json.dumps(ids), encoding="utf-8")
    activate(staging, home)


def activate(staging: Path, home: Path) -> None:
    # Setup holds the broker lock. Commit the receipt last so interrupted
    # updates fail the next startup's verification rather than mixing releases.
    for name in (
        "project.objects",
        "genomic.objects",
        "uv.exe",
        "wq_broker.py",
        "wq_broker.ps1",
        "approved.json",
    ):
        (staging / name).replace(home / name)


def prepare(home: Path) -> Path:
    ids = parse((home / "approved.json").read_bytes())
    require(matches("release-[0-9a-f]{32}", ids["release"]) and ids["genomic"] == GENOMIC_ID)
    release = home / str(ids["release"])
    require(not reparse(release.lstat()))
    require(Path(sys.executable) == release / "python/tools/python.exe")
    require(inventory(release) == ids["inventory"])
    project = release / "project"
    require((home / "wq_broker.py").read_bytes() == (project / "tools/wq_broker.py").read_bytes())
    require(
        (home / "wq_broker.ps1").read_bytes() == (project / "scripts/wq_broker.ps1").read_bytes()
    )
    require(digest(home / "uv.exe") == ids["uv"])
    print("Approved commits", ids["project"], ids["genomic"], flush=True)
    return project


def build_environment(home: Path, project: Path, genomic: Path) -> None:
    # w1_seeder may call load_pure_module without the explicit CLI root.
    policy = project / "policies/wq_accounts.yaml"
    text, count = re.subn(
        r"(?m)^genomic_wqb_root:.*$",
        lambda _: "genomic_wqb_root: " + json.dumps(genomic.as_posix()),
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


def integer(value: object, low: int, high: int, what: str = "integer") -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"invalid {what}, expected {low} to {high}")
    return value


def expression(value: object) -> None:
    require(matches(r"[A-Za-z0-9_ ().,+*/<>=!?:&|-]{1,2048}", value), "expression")
    require(
        isinstance(value, str) and value.strip() and "--" not in value and ".." not in value,
        "expression",
    )


def grid(args: Json) -> None:
    require(matches(r"[A-Z]{3}", args.get("region", "USA")), "region")
    require(matches(r"[A-Z][A-Z0-9_]{1,31}", args.get("universe", "TOP3000")), "universe")
    integer(args.get("delay", 1), 0, 1, "delay")


def settings(value: object, allowed: set[str], what: str) -> Json:
    """Simulation settings by name, each with its JSON type. Text for a number is refused."""
    if not isinstance(value, dict) or not value.keys() <= allowed:
        raise ValueError(f"invalid {what}, it takes {sorted(allowed)}")
    for name in value.keys() & SETTINGS.keys():
        given, rule = value[name], SETTINGS[name]
        if isinstance(rule, str):
            require(matches(rule, given), name)
            continue
        kind, low, high = rule
        number = type(given) is int or type(given) is kind
        require(number and low <= given <= high, f"{name}, expected {low} to {high}")
    return value


def catalogue(name: object, folder: Path, what: str) -> str:
    """The path of a file in Zone C's catalogue folder. A request gives only its name."""
    if not isinstance(name, str) or not matches(CATALOG, name) or Path(name).is_reserved():
        raise ValueError(f"invalid {what}, expected the file name of a catalogue")
    for parent in (folder, *folder.parents):
        require(not reparse(parent.lstat()) and not parent.is_symlink())
    regular(folder / name)
    return str(folder / name)


def sentence(value: object, what: str) -> None:
    require(
        isinstance(value, str) and value.strip() and value.isprintable() and len(value) <= 500,
        what,
    )


def command(request: Json, rid: str, catalogs: Path, seeds: Path) -> tuple[list[str], int]:
    require(
        set(request) == {"id", "command", "args"} and request["id"] == rid, "id, command or args"
    )
    name, args = request["command"], request["args"]
    require(isinstance(args, dict) and isinstance(name, str), "command or args")
    require(name in ARGUMENTS, "command")
    require(args.keys() <= ARGUMENTS[name], f"argument, {name} takes {sorted(ARGUMENTS[name])}")
    if name == "status":
        return [name], 0
    require(args.get("account", ACCOUNT) == ACCOUNT, "account")
    argv = [name, "--account", ACCOUNT]
    if name == "login":
        return argv, 0
    argv.append("--live")
    if name == "recover":
        return argv, 0
    for key, value in settings(args.get("settings", {}), set(SETTINGS), "settings").items():
        argv.append(f"--setting={key}={value}")
    if name == "evolve":
        require(matches(NAME, args.get("campaign_id")), "campaign_id")
        cost = integer(args.get("sims"), 1, 2**31 - 1, "sims")
        seed = integer(args.get("seed", 0), 0, 2**32 - 1, "seed")
        argv += [
            "--catalog-file",
            catalogue(args.get("catalog"), catalogs, "catalog"),
            "--campaign-id",
            args["campaign_id"],
            "--sims",
            str(cost),
            "--seed",
            str(seed),
        ]
        if "parallel" in args:
            argv += ["--parallel", str(integer(args["parallel"], 1, PARALLEL_MAX, "parallel"))]
        if "seeds" in args:
            rows = args["seeds"]
            require(isinstance(rows, list) and 1 <= len(rows) <= 128, "seeds")
            for row in rows:
                require(
                    isinstance(row, dict) and set(row) == {"expression", "settings", "genome"},
                    "seed",
                )
                expression(row["expression"])
                own = settings(row["settings"], GRID | SETTINGS.keys(), "seed settings")
                require(own.keys() >= GRID, "seed settings, region, universe or delay is missing")
                grid(own)
                genome = row["genome"]
                require(
                    isinstance(genome, dict)
                    and set(genome) - {"settings_reason"} == {"source_atom_ids", "economic_idea"},
                    "genome",
                )
                atoms = genome["source_atom_ids"]
                require(
                    isinstance(atoms, list) and atoms and all(matches(NAME, a) for a in atoms),
                    "source_atom_ids",
                )
                sentence(genome["economic_idea"], "economic_idea")
                if "settings_reason" in genome or own.keys() != GRID:
                    sentence(genome.get("settings_reason"), "settings_reason")
            with seeds.open("x", encoding="utf-8") as out:
                json.dump(rows, out)
            argv += ["--seeds-file", str(seeds)]
        return argv, cost
    if "add_settings_to" in args:
        # That catalogue already has its grid, and no data field is read again.
        require(args.keys() <= {"account", "add_settings_to"}, "add_settings_to, give it alone")
        path = catalogue(args["add_settings_to"], catalogs, "add_settings_to")
        return [*argv, "--add-settings-to", path], 0
    grid(args)
    for key in sorted(GRID & args.keys()):
        argv.append(f"--{key}={args[key]}")
    if name == "check":
        if "catalog" in args:
            argv += ["--catalog-file", catalogue(args["catalog"], catalogs, "catalog")]
        expression(args.get("expression"))
        argv.append("--expression=" + args["expression"])
        if "collect_evidence" in args:
            require(args["collect_evidence"] is True, "collect_evidence, expected true")
            argv.append("--collect-evidence")
        return argv, 1
    if name == "correlation":
        require(matches("[A-Za-z0-9]{1,32}", args.get("alpha_id")), "alpha_id")
        argv += ["--alpha-id", args["alpha_id"]]
    if name == "catalog" and "datasets" in args:
        names = args["datasets"]
        require(isinstance(names, list) and 1 <= len(names) <= 128, "datasets")
        require(all(matches(NAME, n) for n in names), "datasets")
        argv += ["--datasets", ",".join(names)]
    return argv, 0


# What leaves Zone C. Known CLI fields pass with their text cleaned, anything else is only named
# under "omitted". New CLI fields are added here.
FIELDS = frozenset(
    re.findall(
        r"\w+",
        """
    account account_alias lifecycle_state status state mode source reason result name value limit
    submit_only ledger_exists wqb_server_exists budget_defaults_ok routing_config_ok
    catalogs finished unfinished path region universe delay collected_at_utc operators fields
    datasets missing_datasets missing_dataset_count fields_in_two_datasets requests elapsed_seconds
    alpha_id expression is_summary_fallback self_corr prod_corr self_corr_note correlation
    failed_names warnings unconfirmed_warnings verification_errors corr_blocked_ids
    check_details most_correlated sim_slots_consumed
    campaign_id random_seed submittable unconfirmed report_path report_error run_error stop_reason
    sims_requested attempts sims_for_search sims_for_robustness distinct_hypotheses distinct_niches
    rounds generation proposed_seeds proposed_children simulated effective_niches trials reported
    prior_checks prior_checks_outside_grammar rejected_w1_seeds
    categories_without_template direction horizon field_categories id evolve_id kind niche hypotheses parents changes accepted slots
    error_kind error measured robustness verdict neighbours locations checked_at_utc lineage idea
    sub_universe_check selection simulations_before_in_run simulations_in_run_after_robustness
    distinct_hypotheses_tried_in_run checks_in_ledger_before_run
    slots proposal results_known_at_proposal completion varied reused settings_search
    settings_variants_of_its_hypotheses not_read settings_error
    open_simulations simulations location accepted_at_utc identity_problems
    """,
    )
)
# Their keys are data themselves: metric, setting, dataset, check or reason names.
DATA = frozenset(
    re.findall(
        r"\w+",
        """
    metrics settings failed_datasets by_kind skipped_before_simulation correlation_limits
    high_correlations excluded_operators unusable_templates
    fixed_settings settings_reasons allowed_settings status_counts simulations_today
    """,
    )
)
SECRET_NAME = re.compile(
    r"(?i)pass(word|wd)|cookie|token|secret|credential|persona|inquiry|authorization|e-?mail"
)
SECRET_TEXT = re.compile(
    r"(?i:https?:|www\.|withpersona|inquiry|\binq_|passw(or)?d|cookie|authorization|bearer\s"
    r"|token[\"']?\s*[:=])|@|\beyJ"
    # A long run of mixed letters and digits may be a key. Field names are lower case.
    r"|(?=[\w.+=-]*[A-Z])(?=[\w.+=-]*[a-z])(?=[\w.+=-]*[0-9])[\w.+=-]{40,}"
)
# As silos.worldquant.cli names a collected catalogue. evolve asks for this name, and it is long
# enough to look like a key. Only a "path" may hold it.
COLLECTED = r"[A-Z]{3}_[A-Z][A-Z0-9_]{1,31}_D[01]_[0-9]{8}T[0-9]{12}Z\.json"
PLACE = re.compile(r"/simulations/[A-Za-z0-9_-]{1,64}")
LOST = re.compile(r"unknown:[A-Za-z0-9_-]{1,80}")  # a name of the CLI's own
RECOVER = "Send recover to read the simulations that BRAIN still has"
HIDDEN = "[hidden: may hold a link or private data, see the broker window]"
# Texts of this repository's CLI and transport. The first match names the error.
ERRORS = (
    ("FACE_CHECK_TIMEOUT", r"Face check not finished"),
    ("QUOTA_USED", r"used its daily simulations|BudgetExceededError|BUDGET: "),
    ("RATE_LIMITED", r"HTTP 429|BrainBusyError|BRAIN_BUSY"),
    (
        "LOGIN_REQUIRED",
        r"Not logged in|[Ss]ession expired|Persona (pending|expired|link unavailable)|HTTP 401",
    ),
    ("ACCESS_DENIED", r"HTTP 403"),
    ("LOGIN_FAILED", r"BRAIN login failed"),
    ("BRAIN_UNREACHABLE", r"BRAIN request timed out|BRAIN connection failed"),
)


def printable(text: str) -> str:
    """One line without terminal control characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def clean(text: str) -> str:
    text = printable(text)
    if SECRET_TEXT.search(text):
        return HIDDEN
    return text if len(text) <= 4000 else text[:4000] + " [cut]"


def plain(value: Any) -> Any:
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, float) and not math.isfinite(value):
        return "[not finite]"
    if isinstance(value, list):
        return [plain(item) for item in value]
    if isinstance(value, dict):
        return {clean(key): plain(v) for key, v in value.items() if not SECRET_NAME.search(key)}
    return value


def location(value: Any) -> Any:
    """A path. The folder is cleaned as usual, and the exact name of a catalogue is kept."""
    if isinstance(value, str) and (found := re.fullmatch(rf"(.*[\\/])({COLLECTED})", value)):
        folder = clean(found[1])
        return HIDDEN if folder == HIDDEN else folder + found[2]
    return public(value)


def public(value: Any) -> Any:
    if isinstance(value, list):
        return [public(item) for item in value]
    if not isinstance(value, dict):
        return plain(value)
    shown = {
        key: plain(item) if key in DATA else location(item) if key == "path" else public(item)
        for key, item in value.items()
        if key in FIELDS | DATA
    }
    omitted = sorted(
        key if matches("[a-z0-9_]{1,40}", key) else HIDDEN for key in value.keys() - shown.keys()
    )
    return shown | ({"omitted": omitted} if omitted else {})


def codes(text: str) -> list[str]:
    return [code for code, pattern in ERRORS if re.search(pattern, text)]


def unread(output: Any, text: str) -> Json:
    """Simulations that were used without a result, as fields of the reply.

    BRAIN accepted the unread ones, and recover reads them. Of the unknown ones the answer was
    lost: each counts as one used, and only the user can look for it in BRAIN.
    """
    found, unknown = PLACE.findall(text), LOST.findall(text)
    pending = [output]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending += item
        elif isinstance(item, dict):
            pending += item.values()
            places = item.get("locations", [])
            unknown += [p for p in places if matches(LOST.pattern, p)]
            if item.get("unfinished") is True:
                found += [p for p in places if matches(PLACE.pattern, p)]
    lists = {"unread_simulations": found, "unknown_simulations": unknown}
    return {name: sorted(set(places)) for name, places in lists.items() if places}


def result(code: int | None, error: str | None, output: Json | None = None, text: str = "") -> Json:
    """``error`` is a fixed code. ``notices`` are the codes of problems inside the output."""
    return {
        "exit_code": code,
        "error": error,
        "error_text": clean(text) if text else None,
        "notices": codes(json.dumps(output, ensure_ascii=False)) if output else [],
        "output": output,
    }


def answer(code: int, data: bytes, text: str) -> Json:
    """The reply for a finished CLI. ``text`` is the last line of its error output."""
    output, problem = None, ""
    if data.strip():
        try:
            output = public(parse(data))
        except (TypeError, ValueError, RecursionError) as exc:
            problem = type(exc).__name__
    if not code and output is None:
        return result(code, "INVALID_OUTPUT", None, problem or "The CLI printed no result")
    error = next(iter(codes(text)), "CLI_FAILED") if code else None
    return result(code, error, output, text if code else "")


def run_cli(
    argv: list[str],
    cwd: Path,
    stop: Callable[[], bool],
    waiting: Callable[[], None] | None = None,
    grace: float = GRACE_SEC,
) -> Json:
    """Run one command. ``waiting`` marks a login, which talks to the administrator's window.

    The child is in its own process group, so Ctrl+C in the window reaches only the broker.
    To interrupt, the broker closes the child's input. See ``interrupt_on_eof``.
    """
    output: list[bytes] = []
    errors: deque[str] = deque(maxlen=1)
    challenged = threading.Event()

    def read_output(stream: BinaryIO) -> None:
        for line in stream:
            if waiting is not None and line.strip() == WAITING.encode():
                challenged.set()
            else:
                output.append(line)

    def read_errors(stream: BinaryIO) -> None:
        for raw in stream:
            if line := printable(raw.decode("utf-8", "replace")):
                errors.append(line)
                print(line, flush=True)  # in full, but only in the administrator's window

    child = subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=None if waiting else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    readers = [
        threading.Thread(target=target, args=(stream,), daemon=True)
        for target, stream in ((read_output, child.stdout), (read_errors, child.stderr))
        if stream is not None
    ]
    for reader in readers:
        reader.start()
    told = killed = False
    kill_at: float | None = None
    try:
        while child.poll() is None:
            if waiting and challenged.is_set() and not told:
                told = True
                waiting()
            if kill_at is None:
                if stop():
                    kill_at = time.monotonic() + grace
                    print(f"Stopping. Up to {grace:.0f} s to save results.", flush=True)
                    if child.stdin:
                        child.stdin.close()
            elif time.monotonic() >= kill_at and not killed:
                killed = True
                child.kill()
            time.sleep(0.05)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()
        for reader in readers:
            reader.join()
        for stream in (child.stdin, child.stdout, child.stderr):
            if stream:
                stream.close()
    if waiting and challenged.is_set() and not told:
        waiting()
    reply = answer(child.returncode, b"".join(output), errors[-1] if errors else "")
    if waiting and reply["error"] == "LOGIN_REQUIRED" and "Persona" not in errors[-1]:
        reply["error"] = "LOGIN_FAILED"  # HTTP 401 for the login itself: another one is no help
    if kill_at is not None and child.returncode:
        how = f"It did not finish within {grace:.0f} s and was ended. " if killed else ""
        reply |= {
            "error": "INTERRUPTED",
            "error_text": f"Stopped by the user. {how}{RECOVER}. {reply['error_text'] or ''}".strip(),
        }
    if waiting is None:
        stopped = errors[-1] if errors and "KeyboardInterrupt" in errors[-1] else ""
        reply |= unread(reply["output"], stopped)
    return reply


def reserve(
    db: sqlite3.Connection, rid: str, day: str, cost: int, limit: int, daily: int
) -> str | None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM requests WHERE id=?", (rid,)).fetchone():
            # Requests with a reply are skipped, so this one lost its broker.
            return "INTERRUPTED"
        used = db.execute(
            "SELECT coalesce(sum(cost),0) FROM requests WHERE day=?", (day,)
        ).fetchone()[0]
        refused = cost > limit or (cost > 0 and used + cost > daily)
        db.execute("INSERT INTO requests VALUES(?,?,?)", (rid, day, 0 if refused else cost))
    return "LIMIT_EXCEEDED" if refused else None


# The codes whose cause ERRORS knows. After any other error a simulation may be missing in the
# CLI's own records, so the whole reservation stays used.
UNDERSTOOD = {None, *(code for code, _ in ERRORS)}


def today_of(status: Json) -> Json | None:
    """The account's simulations today, from the reply of the CLI's status command."""
    found = (status["output"] or {}).get("simulations_today", {}).get(ACCOUNT)
    return found if not status["error"] else None


# Runs one command. The callables tell it when to stop, and report a login that needs the user.
Launch = Callable[[list[str], Callable[[], bool], Callable[[], None]], Json]


def charge_crash(db: sqlite3.Connection) -> None:
    """A request that lost its broker may have run on any day until now: charge each in full.

    Requests run one after the other, so only the newest can be open. A finished one has more rows.
    """
    newest = db.execute(
        "SELECT id, day, cost FROM requests WHERE cost > 0 AND instr(id, '@') = 0 "
        "ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    if newest is None:
        return
    rid, day, cost = newest
    if not db.execute("SELECT 1 FROM requests WHERE instr(id, ?) = 1", (f"{rid}@",)).fetchone():
        finish(db, rid, day, later_days(rid, day, cost, datetime.now(UTC).date()))


def later_days(rid: str, day: str, cost: int, last: date) -> list[tuple[str, str, int]]:
    first = date.fromisoformat(day)
    days = [(first + timedelta(days=n)).isoformat() for n in range(1, (last - first).days + 1)]
    return [(f"{rid}@{later}", later, cost) for later in days]


def finish(db: sqlite3.Connection, rid: str, day: str, rows: list[tuple[str, str, int]]) -> None:
    """Write what a request used besides its reservation, and that nothing more will come."""
    with db:  # no request id contains @
        db.executemany("INSERT INTO requests VALUES(?,?,?)", [*rows, (f"{rid}@done", day, 0)])


def process(
    request: Json | Exception,
    rid: str,
    db: sqlite3.Connection,
    catalogs: Path,
    seeds: Path,
    limit: int,
    daily: int,
    launch: Callable[[list[str]], Json],
    usage: Callable[[], Json],
) -> Json:
    first = datetime.now(UTC).date()
    day = first.isoformat()
    refusal, argv, cost = "", [""], 0
    try:
        if isinstance(request, Exception):
            raise request
        argv, cost = command(request, rid, catalogs, seeds)
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        refusal = f"{type(exc).__name__}: {exc}. Send it again under a new id"
    # The CLI has a daily quota of its own, which also counts simulations started without the
    # broker. A request that it could not finish is refused here, before anything is spent.
    status = usage() if cost and not refusal else None
    before = today_of(status) if status else None
    short = status is not None and (before is None or before["left"] < cost)
    reason = reserve(db, rid, day, 0 if short else cost, limit, daily)
    if reason == "INTERRUPTED":
        text = f"The broker ended during this request. Simulations may have run. {RECOVER}"
        return result(None, reason, None, text)
    if refusal:
        return result(None, "INVALID_REQUEST", None, refusal)
    if reason:
        text = f"{cost} simulations asked. At most {limit} per request and {daily} per UTC day"
        return result(None, reason, None, text)
    if status and before is None:
        text = f"Today's simulations could not be read. {status['error_text'] or ''}".strip()
        return result(None, status["error"] or "INVALID_OUTPUT", None, text)
    if before and short:
        text = f"{cost} simulations asked. {before['left']} of {before['limit']} are left today"
        return result(None, "QUOTA_USED", None, f"{text}, with those of other programs counted")
    print("Running", rid, json.dumps(request, ensure_ascii=True), flush=True)
    reply = launch(argv)
    last = datetime.now(UTC).date()
    rows: list[tuple[str, str, int]] = []
    if cost and last != first:
        # Which part ran after midnight is unknown here, so all of it counts for each later day as
        # well. Only a request that ended without an error proves that it used less than asked.
        used = (reply["output"] or {}).get("sim_slots_consumed")
        carried = cost
        if reply["error"] is None and type(used) is int and used >= 0:
            carried = min(cost, used)
        rows = later_days(rid, day, carried, last)
    elif before and reply["error"] in UNDERSTOOD and (after := today_of(usage())):
        # The CLI writes every simulation down before it waits for it, a lost answer included.
        used = (reply["output"] or {}).get("sim_slots_consumed")
        used = max(after["used"] - before["used"], used if type(used) is int else 0)
        if 0 <= used < cost and datetime.now(UTC).date().isoformat() == day:
            rows = [(f"{rid}@unused", day, used - cost)]
    if cost:
        finish(db, rid, day, rows)
    return reply


def send_reply(reply: Json, name: str, run: Path, outbox: Path) -> None:
    """Keep a private copy first: any program can hold a new file in the outbox open."""
    data = json.dumps(reply, allow_nan=False)
    private = run / f"reply-{name}"
    private.write_text(data, encoding="utf-8")
    until = time.monotonic() + PUBLISH_SEC
    while True:
        temp = outbox / f"{uuid.uuid4().hex}.tmp"
        temp.write_text(data, encoding="utf-8")
        try:
            temp.replace(outbox / name)
            return
        except PermissionError:
            if time.monotonic() >= until:
                print(f"The reply could not be published. It is in {private}", flush=True)
                raise
        time.sleep(0.25)


def serve(
    home: Path,
    run: Path,
    db: sqlite3.Connection,
    catalogs: Path,
    limit: int,
    daily: int,
    end: datetime,
    launch: Launch,
    halt: threading.Event,
    usage: Callable[[Callable[[], bool]], Json],
) -> None:
    """Admit requests until the end time, STOP or ``halt``. A running one outlives the end time."""
    inbox, outbox = home / "inbox", home / "outbox"
    until = time.monotonic() + (end - datetime.now(UTC)).total_seconds()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, day TEXT, cost INTEGER);
        CREATE TRIGGER IF NOT EXISTS immutable BEFORE UPDATE ON requests
          BEGIN SELECT RAISE(ABORT,'immutable'); END;
        CREATE TRIGGER IF NOT EXISTS permanent BEFORE DELETE ON requests
          BEGIN SELECT RAISE(ABORT,'immutable'); END;
        CREATE TABLE IF NOT EXISTS waiting(id TEXT PRIMARY KEY);
        CREATE TRIGGER IF NOT EXISTS waiting_immutable BEFORE UPDATE ON waiting
          BEGIN SELECT RAISE(ABORT,'immutable'); END;
        CREATE TRIGGER IF NOT EXISTS waiting_permanent BEFORE DELETE ON waiting
          BEGIN SELECT RAISE(ABORT,'immutable'); END;
    """)
    charge_crash(db)
    (inbox / "STOP").unlink(missing_ok=True)  # the folder is the same for every start

    def stopped() -> bool:
        return halt.is_set() or os.path.lexists(inbox / "STOP")

    def closed() -> bool:
        return stopped() or datetime.now(UTC) >= end or time.monotonic() >= until

    unreadable: dict[str, tuple[tuple[int, int], float]] = {}
    logins: deque[float] = deque()

    def load(path: Path) -> Json | Exception | None:
        """The request, why it is refused, or None while its writer may still be at work."""
        try:
            return parse(request_bytes(path))
        except FileNotFoundError:
            return None
        except (OSError, TypeError, ValueError, RecursionError) as exc:
            if getattr(exc, "winerror", None) == 32:  # still open in another program
                return None
            info = path.lstat()
            state, now = (info.st_size, info.st_mtime_ns), time.monotonic()
            before, since = unreadable.get(path.name, (None, now))
            if state != before:
                unreadable[path.name] = (state, now)
                return None
            return exc if now - since >= SETTLE_SEC else None

    def publish_reply(rid: str, reply: Json, ending: str = ".json") -> None:
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        send_reply({"id": rid, "finished_utc": stamp} | reply, rid + ending, run, outbox)

    def handle(path: Path, request: Json | Exception) -> None:
        ending = ".json"

        def waiting() -> None:
            nonlocal ending
            with db:
                db.execute("INSERT INTO waiting VALUES(?)", (path.stem,))
            text = (
                "Face check needed in the broker window. Later requests wait for it, "
                f"at most {FACE_CHECK_SEC // 60} minutes. "
                f"How this login ends will be in {path.stem}{FINAL}"
            )
            publish_reply(path.stem, result(None, WAITING, None, text))
            ending = FINAL

        def guarded(argv: list[str]) -> Json:
            if argv[0] == "login":
                now = time.monotonic()
                while logins and now - logins[0] >= 3600:
                    logins.popleft()
                if len(logins) >= LOGINS_PER_HOUR:
                    return result(None, "LOGIN_LIMIT", None, f"{LOGINS_PER_HOUR} logins per hour")
                logins.append(now)
            # Only a login, which needs the user, may not outlast the end time.
            return launch(argv, closed if argv[0] == "login" else stopped, waiting)

        seeds = run / f"seed-{path.stem}.json"
        reply = process(
            *(request, path.stem, db, catalogs, seeds, limit, daily, guarded),
            usage=lambda: usage(stopped),
        )
        publish_reply(path.stem, reply, ending)
        print("Finished", path.stem, reply["error"] or "OK", flush=True)

    for (rid,) in db.execute("SELECT id FROM waiting").fetchall():
        if (outbox / f"{rid}.json").exists() and not (outbox / (rid + FINAL)).exists():
            text = "The broker ended during this login. Send a new one"
            publish_reply(rid, result(None, "INTERRUPTED", None, text), FINAL)

    print(f"New requests until {end.isoformat()}. Inbox {inbox} Outbox {outbox}", flush=True)
    print("A request that runs then goes on and may still simulate. Ctrl+C stops it.", flush=True)
    while not closed():
        for path in inbox.iterdir():
            if closed():
                break
            if not matches(ID + r"\.json", path.name) or path.is_reserved():
                continue
            if not (outbox / path.name).exists() and (request := load(path)) is not None:
                handle(path, request)
        time.sleep(0.25)
    print("Broker stopped. Requests without a reply stay for the next start.", flush=True)


def use_snapshot(project: Path) -> None:
    # -I -S: add only the two protected import roots, never process .pth.
    sys.path[:0] = [str(project / "src"), str(project / ".venv/Lib/site-packages")]


def interrupt_on_eof() -> None:
    """In the child: closed input means Ctrl+C. Raised here, it also wakes a sleeping CLI."""
    os.read(0, 1)
    signal.raise_signal(signal.SIGINT)


def read_line() -> str:
    """One line of the console. Unlike sys.stdin, a read still open does not disturb the exit."""
    return os.read(0, 1024).decode("ascii", "replace")


def child(project: Path, argv: list[str]) -> int:
    use_snapshot(project)
    from silos.worldquant.cli import main

    # The user answers in the administrator's window, so the CLI completes the link it showed.
    class LoginInput:
        console = sys.stdin
        until: float | None = None
        expired = False

        def isatty(self) -> bool:
            return self.console.isatty()

        def readline(self) -> str:
            if self.until is None:
                self.until = time.monotonic() + FACE_CHECK_SEC
                print(WAITING, flush=True)
            lines: list[str] = []
            threading.Thread(target=lambda: lines.append(read_line()), daemon=True).start()
            while not lines:
                if time.monotonic() >= self.until:
                    self.expired = True
                    return ""  # as closed input: the CLI ends the login itself
                time.sleep(0.1)
            return lines[0]

    keyboard = LoginInput()
    if argv[0] == "login":
        require(sys.stdin.isatty())
        sys.stdin = keyboard
        # A pipe, so that the broker can name the error. It shows every line in its own window,
        # which start() has checked, and the reply gets only the last line, cleaned.
        vars(sys.stderr)["isatty"] = lambda: True
    try:
        if argv[0] != "login":
            threading.Thread(target=interrupt_on_eof, daemon=True).start()
        code = main([*argv, "--wqb-root", str(project.parent / "GenomicWQB")])
        if keyboard.expired:  # the last line names the error
            text = f"Face check not finished within {FACE_CHECK_SEC // 60} minutes. Login ended"
            print(text, file=sys.stderr, flush=True)
        return code
    except KeyboardInterrupt as exc:  # the notes name a simulation that BRAIN accepted
        print(" ".join(["KeyboardInterrupt", *getattr(exc, "__notes__", [])]), file=sys.stderr)
        return 130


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


def deadline(value: str, now: datetime) -> datetime:
    if not value:
        return now + timedelta(hours=12)
    if matches("[0-9]{1,3}", value):
        return now + timedelta(hours=integer(int(value), 1, 168))
    end = datetime.fromisoformat(value)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    end = end.astimezone(UTC)
    require(now < end <= now + timedelta(days=7))
    return end


def limits(project: Path, prompt: Callable[[str], str]) -> tuple[int, int, datetime]:
    import yaml

    from core.budget import usable_sim_slots
    from silos.worldquant.account_router import _parse_accounts

    accounts = _parse_accounts(project / "policies/wq_accounts.yaml")
    budget = (project / "policies/budget_defaults.yaml").read_text(encoding="utf-8")
    quota = min(accounts[ACCOUNT].daily_sim_quota, usable_sim_slots(yaml.safe_load(budget)))

    def choose(label: str) -> int:
        default = min(1, quota)
        while True:
            value = prompt(f"Simulations per {label} (0..{quota}) [{default}]: ").strip()
            try:
                return integer(int(value or str(default)), 0, quota)
            except ValueError:
                print(f"Enter an integer between 0 and {quota}.")

    limit, daily = choose("request"), choose("UTC day")
    while True:
        value = prompt(
            "End time for new requests, a running request goes on and may still simulate. "
            "UTC (YYYY-MM-DD HH:MM) or hours 1..168 [12]: "
        ).strip()
        try:
            return limit, daily, deadline(value, datetime.now(UTC))
        except (ValueError, OverflowError):
            print("Choose a future time within seven days.")


def launcher(
    script: list[str], project: Path
) -> tuple[Launch, Callable[[Callable[[], bool]], Json]]:
    """How the snapshot's CLI is started, and how its count of today's simulations is read."""
    prefix = [sys.executable, "-I", "-S", "-B", "-X", "utf8", *script]

    def launch(argv: list[str], stop: Callable[[], bool], waiting: Callable[[], None]) -> Json:
        if argv[0] == "login":
            return run_cli([*prefix, *argv], project, stop, waiting, LOGIN_GRACE_SEC)
        return run_cli([*prefix, *argv], project, stop)

    return launch, lambda stop: launch(["status"], stop, lambda: None)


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
        project = prepare(home)
        use_snapshot(project)
        limit, daily, end = limits(project, input)
        catalogs = ZONE / "catalogs"

        launch, usage = launcher([str(project / "tools/wq_broker.py"), "cli"], project)
        halt = threading.Event()
        for number in (signal.SIGINT, signal.SIGBREAK):
            signal.signal(number, lambda *_: halt.set())
        with closing(sqlite3.connect(state / "requests.sqlite")) as db:
            serve(home, run, db, catalogs, limit, daily, end, launch, halt, usage)


if __name__ == "__main__":
    mode, *args = sys.argv[1:]
    if mode == "export":
        kind, repo, rev, target = args
        require(kind in {"project", "genomic"})
        export(Path(repo), rev, Path(target), kind == "project")
    elif mode == "start":
        start(Path(args[0]))
    elif mode == "stage":
        stage()
    elif mode == "publish":
        folder = Path(__file__).parent
        publish(folder, folder.parent, *args)
    elif mode == "cli":
        raise SystemExit(child(Path(__file__).parents[1], args))
    else:
        raise SystemExit("Unknown mode")
