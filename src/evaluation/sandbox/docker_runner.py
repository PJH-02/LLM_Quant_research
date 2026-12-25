"""Docker Tier A runner: execute untrusted strategy code in an isolated container (T1B_05).

Isolation contract (05 §5 [V4.3] Tier A): no network, read-only root and input mounts,
write access only to a dedicated empty output directory and a noexec ``/tmp`` tmpfs, all
capabilities dropped, no privilege escalation, cgroup memory/CPU/PID limits and a wall
clock timeout. No host environment variable is forwarded: the container receives only the
fixed allowlist built from :class:`SandboxConfig`.

Inputs never reach the container from the caller's tree. ``run_strategy`` validates the
bars file, the strategy and the spec (every path component must be a real directory or
regular file: no symlink, junction or other reparse point; nothing in another zone, a
sealed vault, a secrets directory or a ``sealed``/``sealed_vault``/``secrets`` path
segment), copies exactly those three regular files into a fresh private staging
directory and mounts only the copies. Siblings of ``bars.parquet`` are never mounted. The
staging directory is removed in ``finally``.

A run yields ``signals_path`` only when its status is ``"OK"``. Any timeout, OOM kill,
non-zero exit, missing/invalid output or unexpected output entry removes everything the
container left in the output directory, without following links, so a partial result can
never be consumed downstream. Host-side failures while verifying or removing outputs are
reported as a non-OK result, never raised. The container's stdout is discarded and its
stderr is drained continuously into a fixed-size tail, so log volume cannot grow host
memory.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import IO, Final, Literal

import polars as pl

from core.contracts import ZoneId
from core.exceptions import (
    HostStartFailedError,
    PolicyViolationError,
    QuantOSException,
    ZoneAccessDeniedError,
)
from core.paths import REPO_ROOT as _REPO_ROOT
from core.zones import ZonePaths, load_zone_config

__all__ = [
    "SANDBOX_DIR",
    "STAGE_PREFIX",
    "DockerTierARunner",
    "SandboxBuildError",
    "SandboxConfig",
    "SandboxExecutionResult",
    "SandboxStatus",
]

SandboxStatus = Literal["OK", "TIMEOUT", "OOM_KILLED", "POLICY_DENIED", "RUNTIME_ERROR"]

SANDBOX_DIR: Final = Path(__file__).resolve().parent
DOCKERFILE_NAME = "Dockerfile.tier_a"
ENTRYPOINT_NAME = "entrypoint.py"
SANDBOX_LABEL = "quant-os.sandbox=tier-a"
BUILD_HASH_LABEL = "quant-os.tier-a.build-sha256"
CONTAINER_PREFIX = "quant-os-tier-a-"
STAGE_PREFIX = "quant-os-tier-a-stage-"
SIGNALS_FILE = "signals.parquet"
RUN_META_FILE = "run_meta.json"
BARS_FILE = "bars.parquet"
STAGED_STRATEGY = "strategy.py"
STAGED_SPEC = "spec.json"
STAGED_DATA_DIR = "data"
OOM_EXIT_CODE = 137
NO_EXIT_CODE = -1
# Windows ended the process while loading it (bad image, DLL or entry point missing, DLL
# initialization failed), before its first instruction. A container's exit code has 8 bits, so
# no strategy can make the docker CLI return one of these.
HOST_START_EXIT_CODES: Final = frozenset({0xC000007B, 0xC0000135, 0xC0000139, 0xC0000142})
STDERR_SNIPPET_CHARS = 4_000

_KIB = 1024
_MIB = 1024 * _KIB
_GIB = 1024 * _MIB
_CLEANUP_TIMEOUT_SEC = 60
_BUILD_TIMEOUT_SEC = 1_800
_STDERR_TAIL_BYTES = 16 * _KIB
_PIPE_CHUNK_BYTES = 64 * _KIB
_COPY_CHUNK_BYTES = 256 * _KIB
_MAX_BARS_BYTES = 3 * _GIB  # a larger file cannot be loaded under the 3 GiB cgroup cap
_MAX_SOURCE_BYTES = 1 * _MIB  # strategy.py and spec.json
_MAX_META_BYTES = 64 * _KIB
_MAX_META_DEPTH = 16
_MAX_REASON_CHARS = 1_500
_MAX_REMOVE_DEPTH = 64

# Tier A ceilings: a config may tighten the defaults, never loosen them.
_MIN_MEMORY_BYTES = 16 * _MIB
_MAX_MEMORY_BYTES = 3 * _GIB
_MIN_CPUS = Decimal("0.01")
_MAX_CPUS = Decimal(2)
_MAX_PIDS = 128
_MAX_TIMEOUT_SEC = 3_600
_MAX_POLARS_THREADS = 4

_PROTECTED_SEGMENTS = frozenset({"sealed", "sealed_vault", "secrets"})
_ALLOWED_OUTPUTS = frozenset({SIGNALS_FILE, RUN_META_FILE})
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_DIRECTORY_ATTRIBUTE = getattr(stat, "FILE_ATTRIBUTE_DIRECTORY", 0x10)
_O_BINARY = getattr(os, "O_BINARY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DEFAULT_ZONE_CONFIG = _REPO_ROOT / "policies" / "zones.yaml"

_MEMORY_RE = re.compile(r"([0-9]{1,13})([bkmg]?)", re.ASCII | re.IGNORECASE)
_MEMORY_UNITS = {"": 1, "b": 1, "k": _KIB, "m": _MIB, "g": _GIB}
_CPUS_RE = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", re.ASCII)
# Docker image reference grammar (distribution/reference), ASCII only.
_DOMAIN_PART = r"(?:[a-zA-Z0-9]|[a-zA-Z0-9][a-zA-Z0-9-]*[a-zA-Z0-9])"
_DOMAIN = rf"{_DOMAIN_PART}(?:\.{_DOMAIN_PART})*(?::[0-9]+)?"
_PATH_PART = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_IMAGE_REF_RE = re.compile(
    rf"(?P<name>(?:{_DOMAIN}/)?{_PATH_PART}(?:/{_PATH_PART})*)"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"(?:@(?:sha256:[0-9a-fA-F]{64}|sha384:[0-9a-fA-F]{96}|sha512:[0-9a-fA-F]{128}))?",
    re.ASCII,
)
_MAX_IMAGE_NAME = 255
_MAX_IMAGE_REF = 512


class SandboxBuildError(QuantOSException):
    """The Tier A image could not be inspected or built."""


# --------------------------------------------------------------------------------------
# configuration
# --------------------------------------------------------------------------------------


def _bounded_int(name: str, value: object, upper: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= upper:
        raise PolicyViolationError(f"SandboxConfig.{name} must be an int in 1..{upper}")


def _memory_bytes(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, str):
        raise PolicyViolationError("SandboxConfig.memory_limit must be a string like '3g'")
    match = _MEMORY_RE.fullmatch(value)
    if match is None:
        raise PolicyViolationError(f"invalid memory_limit: {value!r}")
    size = int(match.group(1)) * _MEMORY_UNITS[match.group(2).lower()]
    if not _MIN_MEMORY_BYTES <= size <= _MAX_MEMORY_BYTES:
        raise PolicyViolationError(
            f"memory_limit {value!r} must lie in {_MIN_MEMORY_BYTES // _MIB}m..3g (Tier A cap)"
        )
    return size


def _check_cpus(value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, str):
        raise PolicyViolationError("SandboxConfig.cpus must be a decimal string like '2.0'")
    if _CPUS_RE.fullmatch(value) is None:
        raise PolicyViolationError(f"invalid cpus: {value!r}")
    if not _MIN_CPUS <= Decimal(value) <= _MAX_CPUS:
        raise PolicyViolationError(f"cpus {value!r} must lie in {_MIN_CPUS}..{_MAX_CPUS}")


def _check_image_tag(value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, str):
        raise PolicyViolationError("SandboxConfig.image_tag must be a string")
    if not value or len(value) > _MAX_IMAGE_REF or not value.isascii():
        raise PolicyViolationError(f"invalid image_tag: {value!r}")
    match = _IMAGE_REF_RE.fullmatch(value)
    if match is None or len(match.group("name")) > _MAX_IMAGE_NAME:
        raise PolicyViolationError(f"image_tag is not a valid Docker image reference: {value!r}")


def validate_sandbox_config(config: object) -> None:
    """Raise ``PolicyViolationError`` unless every field is typed and within Tier A bounds."""
    if not isinstance(config, SandboxConfig):
        raise PolicyViolationError(f"expected SandboxConfig, got {type(config).__name__}")
    _check_image_tag(config.image_tag)
    _memory_bytes(config.memory_limit)
    _check_cpus(config.cpus)
    _bounded_int("pids_limit", config.pids_limit, _MAX_PIDS)
    _bounded_int("timeout_sec", config.timeout_sec, _MAX_TIMEOUT_SEC)
    _bounded_int("polars_max_threads", config.polars_max_threads, _MAX_POLARS_THREADS)


@dataclass(frozen=True)
class SandboxConfig:
    image_tag: str = "quant-os-tier-a:latest"
    memory_limit: str = "3g"
    cpus: str = "2.0"
    pids_limit: int = 128
    timeout_sec: int = 120
    polars_max_threads: int = 4

    def __post_init__(self) -> None:
        validate_sandbox_config(self)


@dataclass(frozen=True)
class SandboxExecutionResult:
    status: SandboxStatus
    signals_path: Path | None
    wall_time_sec: float
    exit_code: int
    stderr_snippet: str
    host_start_failed: bool = False  # the parent knows that the strategy never ran


# --------------------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------------------


def _decode_tail(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    text = raw if isinstance(raw, str) else raw.decode("utf-8", errors="replace")
    return text[-STDERR_SNIPPET_CHARS:]


def _compose(reason: str, stderr_tail: str) -> str:
    """Diagnostic snippet: the (bounded) reason followed by as much stderr tail as fits."""
    reason = reason.strip()[:_MAX_REASON_CHARS]
    if not stderr_tail:
        return reason
    if not reason:
        return stderr_tail[-STDERR_SNIPPET_CHARS:]
    room = STDERR_SNIPPET_CHARS - len(reason) - 1
    return f"{reason}\n{stderr_tail[-room:]}" if room > 0 else reason


def _docker_env() -> dict[str, str]:
    """Environment for the host-side docker CLI only (never forwarded into the container)."""
    return {**os.environ, "PYTHONUTF8": "1"}


def _is_within(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


def _is_redirect(st: os.stat_result) -> bool:
    """Symlink, junction or any other reparse point (never follow these)."""
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)


def _lexical_absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _reject_redirects(path: Path, label: str) -> Path:
    """Absolute path whose every existing component is neither a link nor a reparse point."""
    absolute = _lexical_absolute(path)
    for component in (absolute, *absolute.parents):
        try:
            st = os.lstat(component)
        except OSError:
            raise ZoneAccessDeniedError(
                f"{label} does not exist or is unreadable: {path}"
            ) from None
        if _is_redirect(st):
            raise ZoneAccessDeniedError(
                f"{label} passes through a symlink/junction/reparse point ({component}): {path}"
            )
    return absolute


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _require_single_link(st: os.stat_result, path: Path, label: str) -> None:
    if st.st_nlink != 1:
        raise ZoneAccessDeniedError(f"{label} has an unsafe hard link count: {path}")


def _copy_regular(src: Path, dst: Path, limit: int, label: str) -> None:
    """Copy one validated regular file into the stage, refusing swaps and oversize input."""
    before = os.lstat(src)
    if _is_redirect(before) or not stat.S_ISREG(before.st_mode):
        raise ZoneAccessDeniedError(f"{label} must be a regular file: {src}")
    _require_single_link(before, src, label)
    if before.st_size > limit:
        raise ZoneAccessDeniedError(f"{label} is {before.st_size} bytes (limit {limit}): {src}")
    fd = os.open(src, os.O_RDONLY | _O_BINARY | _O_NOFOLLOW)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
            before.st_dev,
            before.st_ino,
        ):
            raise ZoneAccessDeniedError(f"{label} changed while it was being staged: {src}")
        _require_single_link(opened, src, label)
        out = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY, 0o644)
        try:
            copied = 0
            while chunk := os.read(fd, _COPY_CHUNK_BYTES):
                copied += len(chunk)
                if copied > limit:
                    raise ZoneAccessDeniedError(f"{label} grew past {limit} bytes: {src}")
                _write_all(out, chunk)
        finally:
            os.close(out)
    finally:
        os.close(fd)


def _remove_entry(path: Path, depth: int, errors: list[str]) -> None:
    """Remove ``path`` without following links; record (never raise) filesystem errors."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        errors.append(f"cannot inspect {path.name}: {type(exc).__name__}: {exc}")
        return
    try:
        if _is_redirect(st):
            # A directory junction/symlink is removed with rmdir, which never touches its target.
            if getattr(st, "st_file_attributes", 0) & _DIRECTORY_ATTRIBUTE:
                os.rmdir(path)
            else:
                os.unlink(path)
        elif stat.S_ISDIR(st.st_mode):
            if depth >= _MAX_REMOVE_DEPTH:
                errors.append(f"{path.name}: nested deeper than {_MAX_REMOVE_DEPTH} levels")
                return
            with os.scandir(path) as entries:
                children = [Path(entry.path) for entry in entries]
            for child in children:
                _remove_entry(child, depth + 1, errors)
            os.rmdir(path)
        else:
            try:
                os.unlink(path)
            except PermissionError:
                os.chmod(path, stat.S_IREAD | stat.S_IWRITE)  # read-only attribute on Windows
                os.unlink(path)
    except OSError as exc:
        errors.append(f"cannot remove {path.name}: {type(exc).__name__}: {exc}")


def _clear_directory(directory: Path) -> list[str]:
    """Remove every entry inside ``directory`` (kept itself); return removal errors."""
    errors: list[str] = []
    try:
        with os.scandir(directory) as entries:
            children = [Path(entry.path) for entry in entries]
    except OSError as exc:
        return [f"cannot list {directory}: {type(exc).__name__}: {exc}"]
    for child in children:
        _remove_entry(child, 1, errors)
    return errors


def _remove_tree(root: Path) -> list[str]:
    errors: list[str] = []
    _remove_entry(root, 0, errors)
    return errors


def _json_depth_exceeds(text: str, limit: int) -> bool:
    """True when JSON arrays/objects nest deeper than ``limit`` (strings are skipped)."""
    depth = 0
    in_string = escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            if depth > limit:
                return True
        elif ch in "]}":
            depth -= 1
    return False


def _valid_ts_dtype(dtype: pl.DataType) -> bool:
    return isinstance(dtype, pl.Datetime) or dtype.is_integer()


_PARQUET_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    ValueError,
    MemoryError,
    pl.exceptions.PolarsError,
    pl.exceptions.PanicException,
)


# --------------------------------------------------------------------------------------
# bounded subprocess
# --------------------------------------------------------------------------------------


class _TailBuffer:
    """Keep only the last ``limit`` bytes of a stream (thread-safe)."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._buf = bytearray()
        self._lock = threading.Lock()
        self.total = 0

    def feed(self, chunk: bytes) -> None:
        with self._lock:
            self.total += len(chunk)
            self._buf += chunk
            if len(self._buf) > self._limit:
                del self._buf[: len(self._buf) - self._limit]

    def text(self) -> str:
        with self._lock:
            data = bytes(self._buf)
        return data.decode("utf-8", errors="replace")[-STDERR_SNIPPET_CHARS:]


def _drain(stream: IO[bytes], tail: _TailBuffer, failures: list[str]) -> None:
    try:
        while chunk := stream.read(_PIPE_CHUNK_BYTES):
            tail.feed(chunk)
    except (OSError, ValueError) as exc:
        failures.append(f"stderr drain stopped: {type(exc).__name__}: {exc}")


@dataclass(frozen=True)
class _BoundedRun:
    returncode: int | None  # None when the process was killed on timeout
    timed_out: bool
    stderr_tail: str
    stderr_bytes: int
    notes: tuple[str, ...]


def _run_bounded(
    cmd: list[str],
    *,
    timeout_sec: float,
    on_timeout: Callable[[], str] | None = None,
) -> _BoundedRun:
    """Run ``cmd`` with stdout discarded and stderr drained into a fixed-size tail.

    Only a process that was never created raises ``HostStartFailedError``.
    """
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=_docker_env(),
        )
    except OSError as exc:
        raise HostStartFailedError(f"{type(exc).__name__}: {exc}") from exc
    stream = proc.stderr
    if stream is None:  # pragma: no cover - Popen always creates the pipe requested above
        proc.kill()
        raise OSError("stderr pipe was not created")
    tail = _TailBuffer(_STDERR_TAIL_BYTES)
    failures: list[str] = []
    notes: list[str] = []
    reader = threading.Thread(
        target=_drain, args=(stream, tail, failures), name="tier-a-stderr", daemon=True
    )
    reader.start()
    timed_out = False
    returncode: int | None = None
    try:
        try:
            returncode = proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            timed_out = True
            if on_timeout is not None:
                notes.append(on_timeout())
            proc.kill()
            try:
                proc.wait(timeout=_CLEANUP_TIMEOUT_SEC)
            except subprocess.TimeoutExpired:
                notes.append("process did not exit after kill")
    except BaseException:
        proc.kill()
        raise
    finally:
        reader.join(timeout=_CLEANUP_TIMEOUT_SEC)
        if reader.is_alive():
            notes.append("stderr reader did not finish")
        else:
            stream.close()
    notes.extend(failures)
    return _BoundedRun(
        returncode=None if timed_out else returncode,
        timed_out=timed_out,
        stderr_tail=tail.text(),
        stderr_bytes=tail.total,
        notes=tuple(notes),
    )


# --------------------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Sources:
    data_dir: Path
    bars: Path
    strategy: Path
    spec: Path
    output: Path


class DockerTierARunner:
    """Build the Tier A image and run one strategy per fresh, isolated container."""

    def __init__(
        self,
        config: SandboxConfig | None = None,
        *,
        zone_map: Mapping[ZoneId, ZonePaths] | None = None,
    ) -> None:
        self.config = config if config is not None else SandboxConfig()
        validate_sandbox_config(self.config)  # also catches a config mutated after creation
        self._zone_map: Mapping[ZoneId, ZonePaths] = (
            zone_map if zone_map is not None else load_zone_config(_DEFAULT_ZONE_CONFIG)
        )

    # ----------------------------------------------------------------------------------
    # path policy
    # ----------------------------------------------------------------------------------

    def _protected_roots(self) -> list[Path]:
        """Paths Tier A may never mount: other zones' roots, sealed vaults, secrets."""
        roots: list[Path] = []
        for zone, paths in self._zone_map.items():
            if zone is not ZoneId.ZONE_A:
                roots.append(paths.root)
            roots.extend(p for p in (paths.sealed_vault, paths.secrets_dir) if p is not None)
        return [r.resolve(strict=False) for r in roots]

    def _checked(self, path: Path, label: str, *, kind: Literal["file", "dir"]) -> Path:
        absolute = _reject_redirects(Path(path), label)
        st = os.lstat(absolute)
        if kind == "file":
            if not stat.S_ISREG(st.st_mode):
                raise ZoneAccessDeniedError(f"{label} must be a regular file: {path}")
            _require_single_link(st, absolute, label)
        elif not stat.S_ISDIR(st.st_mode):
            raise ZoneAccessDeniedError(f"{label} must be a directory: {path}")
        try:
            resolved = absolute.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ZoneAccessDeniedError(f"{label} cannot be resolved: {path}") from None
        for parts in (absolute.parts, resolved.parts):
            if any(part.lower() in _PROTECTED_SEGMENTS for part in parts):
                raise ZoneAccessDeniedError(f"{label} points into sealed or secret data: {path}")
        for protected in self._protected_roots():
            if _is_within(resolved, protected) or _is_within(protected, resolved):
                raise ZoneAccessDeniedError(
                    f"{label} overlaps a protected zone path ({protected}): {path}"
                )
        posix = resolved.as_posix()
        if any(ch in posix for ch in ",\n\r") or ":" in posix[2:]:
            raise ZoneAccessDeniedError(f"{label} contains characters unsafe for -v: {path}")
        return resolved

    def _validated_sources(
        self, data_dir: Path, strategy_file: Path, spec_file: Path, output_dir: Path
    ) -> _Sources:
        data = self._checked(data_dir, "data_dir", kind="dir")
        bars = self._checked(data / BARS_FILE, f"data_dir/{BARS_FILE}", kind="file")
        strategy = self._checked(strategy_file, "strategy_file", kind="file")
        spec = self._checked(spec_file, "spec_file", kind="file")
        output = self._checked(output_dir, "output_dir", kind="dir")
        if _is_within(output, data) or _is_within(data, output):
            raise ZoneAccessDeniedError("output_dir and data_dir must not overlap")
        for label, file in (("strategy_file", strategy), ("spec_file", spec)):
            if _is_within(file, output):
                raise ZoneAccessDeniedError(f"{label} must not live inside output_dir")
        return _Sources(data_dir=data, bars=bars, strategy=strategy, spec=spec, output=output)

    @staticmethod
    def _require_clean_data_dir(data: Path) -> None:
        with os.scandir(data) as entries:
            names = sorted(entry.name for entry in entries)
        if names != [BARS_FILE]:
            raise ZoneAccessDeniedError(
                f"a directly mounted data_dir must contain only {BARS_FILE} (found "
                f"{names[:10]}); run_strategy stages the bars file into a clean directory"
            )

    @staticmethod
    def _require_empty_output(output: Path) -> None:
        with os.scandir(output) as entries:
            leftovers = sorted(entry.name for entry in entries)
        if leftovers:
            raise PolicyViolationError(f"output_dir must be empty before a run: {leftovers[:10]}")

    @staticmethod
    def _stage(sources: _Sources) -> Path:
        """Copy the three approved regular files into a fresh private directory."""
        root = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX))
        try:
            os.chmod(root, 0o755)  # readable by the container's non-root user on POSIX hosts
            data = root / STAGED_DATA_DIR
            data.mkdir()
            os.chmod(data, 0o755)
            _copy_regular(sources.bars, data / BARS_FILE, _MAX_BARS_BYTES, "bars file")
            _copy_regular(sources.strategy, root / STAGED_STRATEGY, _MAX_SOURCE_BYTES, "strategy")
            _copy_regular(sources.spec, root / STAGED_SPEC, _MAX_SOURCE_BYTES, "spec")
        except BaseException:
            _remove_tree(root)
            raise
        return root

    # ----------------------------------------------------------------------------------
    # image
    # ----------------------------------------------------------------------------------

    @staticmethod
    def _build_hash(dockerfile_dir: Path) -> str:
        digest = hashlib.sha256()
        for name in (DOCKERFILE_NAME, ENTRYPOINT_NAME):
            digest.update(name.encode("utf-8") + b"\0")
            digest.update((dockerfile_dir / name).read_bytes())
        return digest.hexdigest()

    def build_image_if_needed(self, dockerfile_dir: Path) -> None:
        """Build the image unless one built from the same Dockerfile + entrypoint exists."""
        directory = Path(dockerfile_dir).resolve(strict=True)
        for name in (DOCKERFILE_NAME, ENTRYPOINT_NAME):
            if not (directory / name).is_file():
                raise SandboxBuildError(f"missing {name} in {directory}")
        wanted = self._build_hash(directory)
        inspect = subprocess.run(
            [
                "docker",
                "image",
                "inspect",
                "--format",
                f'{{{{ index .Config.Labels "{BUILD_HASH_LABEL}" }}}}',
                "--",
                self.config.image_tag,
            ],
            capture_output=True,
            env=_docker_env(),
            timeout=_CLEANUP_TIMEOUT_SEC,
            check=False,
        )
        if inspect.returncode == 0 and inspect.stdout.decode("utf-8").strip() == wanted:
            return
        build = subprocess.run(
            [
                "docker",
                "build",
                "--file",
                str(directory / DOCKERFILE_NAME),
                "--tag",
                self.config.image_tag,
                "--label",
                f"{BUILD_HASH_LABEL}={wanted}",
                str(directory),
            ],
            capture_output=True,
            env=_docker_env(),
            timeout=_BUILD_TIMEOUT_SEC,
            check=False,
        )
        if build.returncode != 0:
            raise SandboxBuildError(
                f"docker build failed (exit {build.returncode}): {_decode_tail(build.stderr)}"
            )

    # ----------------------------------------------------------------------------------
    # command
    # ----------------------------------------------------------------------------------

    def _container_env(self) -> list[str]:
        env = {
            "POLARS_MAX_THREADS": str(self.config.polars_max_threads),
            "OMP_NUM_THREADS": "2",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
        }
        args: list[str] = []
        for key, value in env.items():
            args += ["-e", f"{key}={value}"]  # always NAME=VALUE: never inherit from host
        return args

    def build_docker_cmd(
        self,
        *,
        data_dir: Path,
        strategy_file: Path,
        spec_file: Path,
        output_dir: Path,
        container_name: str | None = None,
    ) -> list[str]:
        """Build the hardened ``docker run`` argv from validated inputs and output paths.

        ``data_dir`` is mounted as is, so it must hold nothing but a regular
        ``bars.parquet``. ``run_strategy`` satisfies this by staging copies. The output
        directory must be empty before it is mounted.
        """
        validate_sandbox_config(self.config)
        sources = self._validated_sources(data_dir, strategy_file, spec_file, output_dir)
        self._require_clean_data_dir(sources.data_dir)
        self._require_empty_output(sources.output)
        name = container_name or f"{CONTAINER_PREFIX}{uuid.uuid4().hex[:16]}"
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name, re.ASCII) is None:
            raise PolicyViolationError(f"invalid container name: {name!r}")
        cfg = self.config
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            "--label",
            SANDBOX_LABEL,
            "--network",
            "none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--memory={cfg.memory_limit}",
            f"--memory-swap={cfg.memory_limit}",  # no swap: the memory cap is the real cap
            f"--cpus={cfg.cpus}",
            f"--pids-limit={cfg.pids_limit}",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=256m",
            "--ipc=none",
            *self._container_env(),
            "-v",
            f"{sources.data_dir.as_posix()}:/input/data:ro",
            "-v",
            f"{sources.strategy.as_posix()}:/input/strategy.py:ro",
            "-v",
            f"{sources.spec.as_posix()}:/input/spec.json:ro",
            "-v",
            f"{sources.output.as_posix()}:/output:rw",
            "--",  # nothing after this can be parsed as a docker option
            cfg.image_tag,
        ]

    # ----------------------------------------------------------------------------------
    # run
    # ----------------------------------------------------------------------------------

    @staticmethod
    def _result(
        status: SandboxStatus,
        started: float,
        exit_code: int,
        snippet: str,
        signals: Path | None = None,
    ) -> SandboxExecutionResult:
        return SandboxExecutionResult(
            status=status,
            signals_path=signals if status == "OK" else None,
            wall_time_sec=time.monotonic() - started,
            exit_code=exit_code,
            stderr_snippet=snippet[-STDERR_SNIPPET_CHARS:],
        )

    def _fail(
        self,
        status: SandboxStatus,
        started: float,
        exit_code: int,
        reason: str,
        stderr_tail: str,
        output: Path,
    ) -> SandboxExecutionResult:
        """Discard everything the container left in ``output`` and report why."""
        errors = _clear_directory(output)
        if errors:
            reason += f"; output cleanup errors: {'; '.join(errors[:3])}"
        return self._result(status, started, exit_code, _compose(reason, stderr_tail))

    @staticmethod
    def _check_meta(path: Path, size: int) -> str | None:
        if size > _MAX_META_BYTES:
            return f"{RUN_META_FILE} is {size} bytes (limit {_MAX_META_BYTES})"
        try:
            with open(path, "rb") as fh:
                raw = fh.read(_MAX_META_BYTES + 1)
        except OSError as exc:
            return f"cannot read {RUN_META_FILE}: {type(exc).__name__}: {exc}"
        if len(raw) > _MAX_META_BYTES:
            return f"{RUN_META_FILE} exceeds {_MAX_META_BYTES} bytes"
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"{RUN_META_FILE} is not valid UTF-8"
        if _json_depth_exceeds(text, _MAX_META_DEPTH):
            return f"{RUN_META_FILE} nests deeper than {_MAX_META_DEPTH} levels"
        try:
            meta = json.loads(text)
        except (ValueError, RecursionError) as exc:
            return f"{RUN_META_FILE} is not valid JSON: {type(exc).__name__}: {exc}"
        if not isinstance(meta, dict) or meta.get("status") != "OK":
            return f"{RUN_META_FILE} does not report status OK"
        return None

    @staticmethod
    def _check_signals(path: Path) -> str | None:
        try:
            schema = pl.read_parquet_schema(path)
            if "ts" not in schema:
                return f"{SIGNALS_FILE} has no 'ts' column"
            if not _valid_ts_dtype(schema["ts"]):
                return f"{SIGNALS_FILE} 'ts' must be Datetime or integer, got {schema['ts']}"
            nulls = pl.read_parquet(path, columns=["ts"])["ts"].null_count()
        except _PARQUET_ERRORS as exc:
            return f"unreadable {SIGNALS_FILE}: {type(exc).__name__}: {exc}"
        if nulls:
            return f"{SIGNALS_FILE} 'ts' contains {nulls} null timestamps"
        return None

    def _verify_outputs(self, output: Path) -> tuple[SandboxStatus, str] | None:
        """Return (status, reason) when the container's outputs are unusable, else ``None``."""
        try:
            with os.scandir(output) as entries:
                found = {entry.name: entry.stat(follow_symlinks=False) for entry in entries}
        except OSError as exc:
            return "RUNTIME_ERROR", f"cannot inspect output_dir: {type(exc).__name__}: {exc}"
        unexpected = sorted(set(found) - _ALLOWED_OUTPUTS)
        if unexpected:
            return "POLICY_DENIED", f"sandbox wrote unexpected entries: {unexpected[:10]}"
        for name in (SIGNALS_FILE, RUN_META_FILE):
            st = found.get(name)
            if st is None:
                return "RUNTIME_ERROR", f"container exited 0 without {name}"
            if _is_redirect(st):
                return "POLICY_DENIED", f"{name} is a symlink or reparse point"
            if not stat.S_ISREG(st.st_mode):
                return "POLICY_DENIED", f"{name} is not a regular file"
        problem = self._check_meta(output / RUN_META_FILE, found[RUN_META_FILE].st_size)
        if problem is None:
            problem = self._check_signals(output / SIGNALS_FILE)
        return None if problem is None else ("RUNTIME_ERROR", problem)

    def _force_remove(self, name: str) -> str:
        """Remove a timed-out container and confirm it is gone."""
        try:
            rm = subprocess.run(
                ["docker", "rm", "-f", name],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=_docker_env(),
                timeout=_CLEANUP_TIMEOUT_SEC,
                check=False,
            )
            ps = subprocess.run(
                ["docker", "ps", "-aq", "--filter", f"name={name}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=_docker_env(),
                timeout=_CLEANUP_TIMEOUT_SEC,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"container cleanup failed: {type(exc).__name__}: {exc}; container_removed=False"
        removed = ps.returncode == 0 and not ps.stdout.strip()
        return f"docker rm -f exit {rm.returncode}; container_removed={removed}"

    def _execute(self, cmd: list[str], output: Path, started: float) -> SandboxExecutionResult:
        name = cmd[cmd.index("--name") + 1]
        timeout = self.config.timeout_sec
        try:
            run = _run_bounded(
                cmd, timeout_sec=timeout, on_timeout=lambda: self._force_remove(name)
            )
        except HostStartFailedError as exc:
            reason = f"cannot start docker: {exc}"
            failed = self._fail("RUNTIME_ERROR", started, NO_EXIT_CODE, reason, "", output)
            return replace(failed, host_start_failed=True)
        except OSError as exc:
            reason = f"cannot run docker: {type(exc).__name__}: {exc}"
            return self._fail("RUNTIME_ERROR", started, NO_EXIT_CODE, reason, "", output)
        notes = "; ".join(run.notes)
        if run.timed_out or run.returncode is None:
            reason = f"timed out after {timeout}s; {notes}"
            return self._fail("TIMEOUT", started, NO_EXIT_CODE, reason, run.stderr_tail, output)
        code = run.returncode
        suffix = f" ({notes})" if notes else ""
        if code == OOM_EXIT_CODE:
            reason = f"container killed with exit {code} (memory cap {self.config.memory_limit})"
            return self._fail("OOM_KILLED", started, code, reason + suffix, run.stderr_tail, output)
        if code != 0:
            reason = f"container exited with code {code}{suffix}"
            failed = self._fail("RUNTIME_ERROR", started, code, reason, run.stderr_tail, output)
            return replace(failed, host_start_failed=code in HOST_START_EXIT_CODES)
        problem = self._verify_outputs(output)
        if problem is not None:
            status, reason = problem
            return self._fail(status, started, code, reason + suffix, run.stderr_tail, output)
        return self._result("OK", started, 0, run.stderr_tail, output / SIGNALS_FILE)

    def run_strategy(
        self, *, data_dir: Path, strategy_file: Path, spec_file: Path, output_dir: Path
    ) -> SandboxExecutionResult:
        started = time.monotonic()
        try:
            validate_sandbox_config(self.config)
            sources = self._validated_sources(data_dir, strategy_file, spec_file, output_dir)
            self._require_empty_output(sources.output)
        except (ZoneAccessDeniedError, PolicyViolationError) as exc:
            return self._result("POLICY_DENIED", started, NO_EXIT_CODE, str(exc))
        except OSError as exc:
            reason = f"cannot inspect inputs: {type(exc).__name__}: {exc}"
            return self._result("POLICY_DENIED", started, NO_EXIT_CODE, reason)

        stage: Path | None = None
        try:
            try:
                stage = self._stage(sources)
                cmd = self.build_docker_cmd(
                    data_dir=stage / STAGED_DATA_DIR,
                    strategy_file=stage / STAGED_STRATEGY,
                    spec_file=stage / STAGED_SPEC,
                    output_dir=sources.output,
                )
            except (ZoneAccessDeniedError, PolicyViolationError) as exc:
                result = self._result("POLICY_DENIED", started, NO_EXIT_CODE, str(exc))
            except OSError as exc:
                reason = f"cannot stage inputs: {type(exc).__name__}: {exc}"
                result = self._result("RUNTIME_ERROR", started, NO_EXIT_CODE, reason)
            else:
                result = self._execute(cmd, sources.output, started)
        finally:
            stage_errors = _remove_tree(stage) if stage is not None else []
        if stage_errors:
            note = f"staging cleanup errors: {'; '.join(stage_errors[:3])}"
            result = replace(result, stderr_snippet=_compose(note, result.stderr_snippet))
        return result
