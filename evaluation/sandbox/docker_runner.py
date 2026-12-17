"""Docker Tier A runner: execute untrusted strategy code in an isolated container (T1B_05).

Isolation contract (05 §5 [V4.3] Tier A): no network, read-only root and input mounts,
write access only to a dedicated empty output directory and a noexec ``/tmp`` tmpfs, all
capabilities dropped, no privilege escalation, cgroup memory/CPU/PID limits and a wall
clock timeout. No host environment variable is forwarded: the container receives only the
fixed allowlist built from :class:`SandboxConfig`.

A run yields ``signals_path`` only when its status is ``"OK"``. Any timeout, OOM kill,
non-zero exit, missing/invalid output or unexpected output file discards
``signals.parquet`` so a partial result can never be consumed downstream.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import polars as pl

from core.contracts import ZoneId
from core.exceptions import PolicyViolationError, QuantOSException, ZoneAccessDeniedError
from core.zones import ZonePaths, load_zone_config

__all__ = [
    "DockerTierARunner",
    "SandboxBuildError",
    "SandboxConfig",
    "SandboxExecutionResult",
    "SandboxStatus",
]

SandboxStatus = Literal["OK", "TIMEOUT", "OOM_KILLED", "POLICY_DENIED", "RUNTIME_ERROR"]

DOCKERFILE_NAME = "Dockerfile.tier_a"
ENTRYPOINT_NAME = "entrypoint.py"
SANDBOX_LABEL = "quant-os.sandbox=tier-a"
BUILD_HASH_LABEL = "quant-os.tier-a.build-sha256"
CONTAINER_PREFIX = "quant-os-tier-a-"
SIGNALS_FILE = "signals.parquet"
RUN_META_FILE = "run_meta.json"
BARS_FILE = "bars.parquet"
OOM_EXIT_CODE = 137
NO_EXIT_CODE = -1
STDERR_SNIPPET_CHARS = 4_000
_CLEANUP_TIMEOUT_SEC = 60
_BUILD_TIMEOUT_SEC = 1_800
_SEALED_SEGMENTS = frozenset({"sealed", "sealed_vault"})
_ALLOWED_OUTPUTS = frozenset({SIGNALS_FILE, RUN_META_FILE})
_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ZONE_CONFIG = _REPO_ROOT / "policies" / "zones.yaml"


class SandboxBuildError(QuantOSException):
    """The Tier A image could not be inspected or built."""


@dataclass(frozen=True)
class SandboxConfig:
    image_tag: str = "quant-os-tier-a:latest"
    memory_limit: str = "3g"
    cpus: str = "2.0"
    pids_limit: int = 128
    timeout_sec: int = 120
    polars_max_threads: int = 4


@dataclass(frozen=True)
class SandboxExecutionResult:
    status: SandboxStatus
    signals_path: Path | None
    wall_time_sec: float
    exit_code: int
    stderr_snippet: str


def _decode_tail(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    text = raw if isinstance(raw, str) else raw.decode("utf-8", errors="replace")
    return text[-STDERR_SNIPPET_CHARS:]


def _docker_env() -> dict[str, str]:
    """Environment for the host-side docker CLI only (never forwarded into the container)."""
    return {**os.environ, "PYTHONUTF8": "1"}


def _is_within(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


class DockerTierARunner:
    """Build the Tier A image and run one strategy per fresh, isolated container."""

    def __init__(
        self,
        config: SandboxConfig | None = None,
        *,
        zone_map: Mapping[ZoneId, ZonePaths] | None = None,
    ) -> None:
        self.config = config if config is not None else SandboxConfig()
        self._validate_config(self.config)
        self._zone_map: Mapping[ZoneId, ZonePaths] = (
            zone_map if zone_map is not None else load_zone_config(_DEFAULT_ZONE_CONFIG)
        )

    # ----------------------------------------------------------------------------------
    # configuration and path policy
    # ----------------------------------------------------------------------------------

    @staticmethod
    def _validate_config(config: SandboxConfig) -> None:
        def positive_int(name: str, value: object) -> None:
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise PolicyViolationError(f"SandboxConfig.{name} must be a positive int")

        positive_int("pids_limit", config.pids_limit)
        positive_int("timeout_sec", config.timeout_sec)
        positive_int("polars_max_threads", config.polars_max_threads)
        if not config.memory_limit or not config.memory_limit[:-1].isdigit():
            raise PolicyViolationError(f"invalid memory_limit: {config.memory_limit!r}")
        if config.memory_limit[-1].lower() not in "kmg":
            raise PolicyViolationError(f"memory_limit needs a k/m/g unit: {config.memory_limit!r}")
        try:
            cpus = float(config.cpus)
        except ValueError:
            raise PolicyViolationError(f"invalid cpus: {config.cpus!r}") from None
        if not 0 < cpus <= 64:
            raise PolicyViolationError(f"invalid cpus: {config.cpus!r}")
        if not config.image_tag or any(ch.isspace() for ch in config.image_tag):
            raise PolicyViolationError(f"invalid image_tag: {config.image_tag!r}")

    def _protected_roots(self) -> list[Path]:
        """Paths Tier A may never mount: other zones' roots, sealed vaults, secrets."""
        roots: list[Path] = []
        for zone, paths in self._zone_map.items():
            if zone is not ZoneId.ZONE_A:
                roots.append(paths.root)
            roots.extend(p for p in (paths.sealed_vault, paths.secrets_dir) if p is not None)
        return [r.resolve(strict=False) for r in roots]

    def _checked(self, path: Path, label: str, *, kind: Literal["file", "dir"]) -> Path:
        raw = Path(path)
        try:
            resolved = raw.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ZoneAccessDeniedError(
                f"{label} does not exist or cannot be resolved: {raw}"
            ) from None
        if kind == "file" and not resolved.is_file():
            raise ZoneAccessDeniedError(f"{label} must be a regular file: {raw}")
        if kind == "dir" and not resolved.is_dir():
            raise ZoneAccessDeniedError(f"{label} must be a directory: {raw}")
        if any(part.lower() in _SEALED_SEGMENTS for part in resolved.parts):
            raise ZoneAccessDeniedError(f"{label} points into sealed data: {raw}")
        for protected in self._protected_roots():
            if _is_within(resolved, protected) or _is_within(protected, resolved):
                raise ZoneAccessDeniedError(
                    f"{label} overlaps a protected zone path ({protected}): {raw}"
                )
        if any(ch in resolved.as_posix() for ch in ",\n\r"):
            raise ZoneAccessDeniedError(f"{label} contains characters unsafe for -v: {raw}")
        return resolved

    def _validated_paths(
        self, data_dir: Path, strategy_file: Path, spec_file: Path, output_dir: Path
    ) -> tuple[Path, Path, Path, Path]:
        data = self._checked(data_dir, "data_dir", kind="dir")
        strategy = self._checked(strategy_file, "strategy_file", kind="file")
        spec = self._checked(spec_file, "spec_file", kind="file")
        output = self._checked(output_dir, "output_dir", kind="dir")
        if not (data / BARS_FILE).is_file():
            raise ZoneAccessDeniedError(f"data_dir has no {BARS_FILE}: {data_dir}")
        if _is_within(output, data) or _is_within(data, output):
            raise ZoneAccessDeniedError("output_dir and data_dir must not overlap")
        for label, file in (("strategy_file", strategy), ("spec_file", spec)):
            if _is_within(file, output):
                raise ZoneAccessDeniedError(f"{label} must not live inside output_dir")
        return data, strategy, spec, output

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
        """Build the hardened ``docker run`` argv; raises ``ZoneAccessDeniedError`` on bad paths."""
        data, strategy, spec, output = self._validated_paths(
            data_dir, strategy_file, spec_file, output_dir
        )
        name = container_name or f"{CONTAINER_PREFIX}{uuid.uuid4().hex[:16]}"
        if not name.replace("-", "").replace("_", "").isalnum():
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
            f"{data.as_posix()}:/input/data:ro",
            "-v",
            f"{strategy.as_posix()}:/input/strategy.py:ro",
            "-v",
            f"{spec.as_posix()}:/input/spec.json:ro",
            "-v",
            f"{output.as_posix()}:/output:rw",
            cfg.image_tag,
        ]

    # ----------------------------------------------------------------------------------
    # run
    # ----------------------------------------------------------------------------------

    @staticmethod
    def _discard(output: Path) -> None:
        (output / SIGNALS_FILE).unlink(missing_ok=True)

    @staticmethod
    def _result(
        status: SandboxStatus,
        started: float,
        exit_code: int,
        stderr: str,
        signals: Path | None = None,
    ) -> SandboxExecutionResult:
        return SandboxExecutionResult(
            status=status,
            signals_path=signals if status == "OK" else None,
            wall_time_sec=time.monotonic() - started,
            exit_code=exit_code,
            stderr_snippet=stderr[-STDERR_SNIPPET_CHARS:],
        )

    @staticmethod
    def _verify_outputs(output: Path) -> tuple[SandboxStatus, str] | None:
        """Return (status, reason) when the container's outputs are unusable, else ``None``."""
        unexpected = sorted(p.name for p in output.iterdir() if p.name not in _ALLOWED_OUTPUTS)
        if unexpected:
            return "POLICY_DENIED", f"sandbox wrote unexpected files to output_dir: {unexpected}"
        signals, meta_path = output / SIGNALS_FILE, output / RUN_META_FILE
        if not signals.is_file() or not meta_path.is_file():
            missing = f"without both {SIGNALS_FILE} and {RUN_META_FILE}"
            return "RUNTIME_ERROR", f"container exited 0 {missing}"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            schema = pl.read_parquet_schema(signals)
        except (OSError, ValueError, pl.exceptions.PolarsError) as exc:
            return "RUNTIME_ERROR", f"unreadable sandbox output: {type(exc).__name__}: {exc}"
        if not isinstance(meta, dict) or meta.get("status") != "OK":
            return "RUNTIME_ERROR", f"{RUN_META_FILE} does not report status OK"
        if "ts" not in schema:
            return "RUNTIME_ERROR", f"{SIGNALS_FILE} has no 'ts' column"
        return None

    def run_strategy(
        self, *, data_dir: Path, strategy_file: Path, spec_file: Path, output_dir: Path
    ) -> SandboxExecutionResult:
        started = time.monotonic()
        try:
            cmd = self.build_docker_cmd(
                data_dir=data_dir,
                strategy_file=strategy_file,
                spec_file=spec_file,
                output_dir=output_dir,
            )
            output = Path(output_dir).resolve(strict=True)
            leftovers = sorted(p.name for p in output.iterdir())
            if leftovers:
                raise ZoneAccessDeniedError(f"output_dir must be empty before a run: {leftovers}")
        except (ZoneAccessDeniedError, PolicyViolationError) as exc:
            return self._result("POLICY_DENIED", started, NO_EXIT_CODE, str(exc))

        name = cmd[cmd.index("--name") + 1]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                env=_docker_env(),
                timeout=self.config.timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            cleanup = subprocess.run(
                ["docker", "rm", "-f", name],
                capture_output=True,
                env=_docker_env(),
                timeout=_CLEANUP_TIMEOUT_SEC,
                check=False,
            )
            self._discard(output)
            note = f"timed out after {self.config.timeout_sec}s; docker rm -f exit "
            note += f"{cleanup.returncode}\n{_decode_tail(exc.stderr)}"
            return self._result("TIMEOUT", started, NO_EXIT_CODE, note)

        stderr = _decode_tail(proc.stderr)
        if proc.returncode == OOM_EXIT_CODE:
            self._discard(output)
            return self._result("OOM_KILLED", started, proc.returncode, stderr)
        if proc.returncode != 0:
            self._discard(output)
            return self._result("RUNTIME_ERROR", started, proc.returncode, stderr)
        problem = self._verify_outputs(output)
        if problem is not None:
            self._discard(output)
            status, reason = problem
            return self._result(status, started, proc.returncode, f"{reason}\n{stderr}")
        return self._result("OK", started, 0, stderr, output / SIGNALS_FILE)
