"""T1B_05 invariants: Tier A Docker sandbox isolation and prefix/future leakage checks."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict

import numpy as np
import polars as pl
import pytest

from core.contracts import ZoneId
from core.exceptions import ZoneAccessDeniedError
from core.zones import ZonePaths, load_zone_config
from evaluation.sandbox.docker_runner import (
    DockerTierARunner,
    SandboxConfig,
    SandboxExecutionResult,
)
from evaluation.sandbox.leakage_checks import (
    LeakageAuditResult,
    audit_strategy_leakage,
    run_future_perturbation_test,
    run_prefix_truncation_test,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SANDBOX_DIR = _REPO_ROOT / "evaluation" / "sandbox"
_ZONES_YAML = _REPO_ROOT / "policies" / "zones.yaml"
_START_MS = int(datetime(2022, 1, 3, tzinfo=UTC).timestamp() * 1000)
_MINUTE_MS = 60_000
_N_BARS = 400


# --------------------------------------------------------------------------------------
# Synthetic bars and strategies
# --------------------------------------------------------------------------------------


def _make_bars(n: int = _N_BARS, seed: int = 7) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.002, n)))
    open_ = np.concatenate([[close[0]], close[:-1]])
    spread = np.abs(rng.normal(0.0, 0.001, n)) * close
    ts_ms = _START_MS + _MINUTE_MS * np.arange(n, dtype=np.int64)
    return pl.DataFrame(
        {
            "ts": pl.Series(ts_ms).cast(pl.Datetime("ms", "UTC")),
            "symbol": ["BTCUSDT"] * n,
            "open": open_,
            "high": np.maximum(open_, close) + spread,
            "low": np.minimum(open_, close) - spread,
            "close": close,
            "volume": rng.uniform(1.0, 50.0, n),
        }
    )


def _global_zscore(bars: pl.DataFrame) -> pl.DataFrame:
    """Lookahead: normalises with the mean/std of the whole sample (future included)."""
    return bars.select(
        "ts",
        ((pl.col("close") - pl.col("close").mean()) / pl.col("close").std()).alias("signal"),
    )


def _shift_minus_one(bars: pl.DataFrame) -> pl.DataFrame:
    """Lookahead: reads the next bar's close."""
    return bars.select("ts", (pl.col("close").shift(-1) / pl.col("close") - 1.0).alias("signal"))


def _causal_rolling(bars: pl.DataFrame) -> pl.DataFrame:
    """Causal: trailing 20-bar mean reversion, nulls during warm-up."""
    return bars.select(
        "ts",
        "symbol",
        (pl.col("close") / pl.col("close").rolling_mean(20) - 1.0).alias("signal"),
        pl.col("volume").rolling_sum(5).alias("vol5"),
    )


def _cuts(bars: pl.DataFrame, k: int = 4) -> list[int]:
    ts_ms = bars["ts"].dt.epoch("ms").to_list()
    return [int(ts_ms[i]) for i in np.linspace(50, len(ts_ms) - 50, k).astype(int)]


@pytest.fixture
def bars() -> pl.DataFrame:
    return _make_bars()


# --------------------------------------------------------------------------------------
# 1-3: leakage checks
# --------------------------------------------------------------------------------------


def test_prefix_truncation_catches_global_zscore_lookahead(bars: pl.DataFrame) -> None:
    passed, detail = run_prefix_truncation_test(_global_zscore, bars, _cuts(bars))
    assert passed is False
    assert "signal" in detail

    audit = audit_strategy_leakage(_global_zscore, bars)
    assert isinstance(audit, LeakageAuditResult)
    assert audit.passed is False
    assert audit.prefix_truncation_passed is False


def test_future_perturbation_catches_shift_minus_one(bars: pl.DataFrame) -> None:
    passed, detail = run_future_perturbation_test(_shift_minus_one, bars, _cuts(bars), seed=42)
    assert passed is False
    assert "signal" in detail

    audit = audit_strategy_leakage(_shift_minus_one, bars)
    assert audit.passed is False
    assert audit.future_perturbation_passed is False
    # shift(-1) leaves a null on the last truncated bar but a value on the full run.
    assert audit.prefix_truncation_passed is False


def test_causal_rolling_strategy_passes_both_leakage_checks(bars: pl.DataFrame) -> None:
    cuts = _cuts(bars)
    passed_prefix, detail = run_prefix_truncation_test(_causal_rolling, bars, cuts)
    assert passed_prefix is True, detail
    passed_future, detail = run_future_perturbation_test(_causal_rolling, bars, cuts, seed=3)
    assert passed_future is True, detail

    audit = audit_strategy_leakage(_causal_rolling, bars, n_cuts=5, seed=42)
    assert audit.passed is True
    assert audit.prefix_truncation_passed is True
    assert audit.future_perturbation_passed is True
    assert audit.entry_exit_clock_passed is True
    assert audit.details


def test_integer_ms_timestamps_and_null_mask_mismatch_detected() -> None:
    bars = _make_bars().with_columns(pl.col("ts").dt.epoch("ms").alias("ts"))

    def null_flip(frame: pl.DataFrame) -> pl.DataFrame:
        # The final bar of any input is null, so a truncated run differs by its mask only.
        n = frame.height
        mask = pl.Series([i == n - 1 for i in range(n)])
        return frame.select("ts", pl.when(mask).then(None).otherwise(pl.lit(0.0)).alias("x"))

    passed, detail = run_prefix_truncation_test(null_flip, bars, _cuts(bars))
    assert passed is False
    assert "mask" in detail


def test_tiny_numeric_difference_beyond_atol_detected(bars: pl.DataFrame) -> None:
    def tiny_leak(frame: pl.DataFrame) -> pl.DataFrame:
        bump = float(frame["close"][-1]) * 1e-10
        return frame.select("ts", (pl.col("close") + bump).alias("signal"))

    assert run_prefix_truncation_test(tiny_leak, bars, _cuts(bars))[0] is False
    assert run_future_perturbation_test(tiny_leak, bars, _cuts(bars))[0] is False


def test_future_perturbation_leaves_past_bars_untouched(bars: pl.DataFrame) -> None:
    seen: list[pl.DataFrame] = []

    def recorder(frame: pl.DataFrame) -> pl.DataFrame:
        seen.append(frame)
        return frame.select("ts", pl.col("close").alias("signal"))

    cut = _cuts(bars, 1)[0]
    passed, _ = run_future_perturbation_test(recorder, bars, [cut], seed=11)
    assert passed is True
    perturbed = [f for f in seen if not f.equals(bars)]
    assert perturbed, "future rows were not perturbed"
    for frame in perturbed:
        past = frame.filter(pl.col("ts").dt.epoch("ms") <= cut)
        assert past.equals(bars.filter(pl.col("ts").dt.epoch("ms") <= cut))
        future = frame.filter(pl.col("ts").dt.epoch("ms") > cut)
        original = bars.filter(pl.col("ts").dt.epoch("ms") > cut)
        for col in ("open", "high", "low", "close", "volume"):
            assert ((future[col] - original[col]).abs() > 0.0).all()
        assert (future["high"] >= future["low"]).all()


def test_entry_exit_clock_ordering_violation_detected(bars: pl.DataFrame) -> None:
    def bad_clock(frame: pl.DataFrame) -> pl.DataFrame:
        ts = pl.col("ts").dt.epoch("ms")
        return frame.select(
            "ts",
            pl.col("close").alias("signal"),
            ts.alias("event_ms"),
            (ts + 1_000).alias("available_ms"),
            (ts + 2_000).alias("decision_ms"),
            (ts + 2_000).alias("execution_ms"),  # execution must be strictly after decision
        )

    audit = audit_strategy_leakage(bad_clock, bars)
    assert audit.entry_exit_clock_passed is False
    assert audit.passed is False

    def good_clock(frame: pl.DataFrame) -> pl.DataFrame:
        ts = pl.col("ts").dt.epoch("ms")
        return frame.select(
            "ts",
            pl.col("close").alias("signal"),
            ts.alias("entry_event_ms"),
            (ts + 1_000).alias("entry_available_ms"),
            (ts + 2_000).alias("entry_decision_ms"),
            (ts + 60_000).alias("entry_execution_ms"),
            (ts + 60_000).alias("exit_event_ms"),
            (ts + 61_000).alias("exit_available_ms"),
            (ts + 62_000).alias("exit_decision_ms"),
            (ts + 120_000).alias("exit_execution_ms"),
        )

    assert audit_strategy_leakage(good_clock, bars).entry_exit_clock_passed is True

    def partial_clock(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select("ts", pl.col("ts").dt.epoch("ms").alias("decision_ms"))

    assert audit_strategy_leakage(partial_clock, bars).entry_exit_clock_passed is False


def test_leakage_inputs_fail_closed(bars: pl.DataFrame) -> None:
    with pytest.raises(ValueError):
        run_prefix_truncation_test(_causal_rolling, bars, [])
    with pytest.raises(TypeError):
        run_prefix_truncation_test(_causal_rolling, bars, [True])
    last_ms = int(bars["ts"].dt.epoch("ms").max())  # type: ignore[arg-type]
    with pytest.raises(ValueError):  # a cut at/after the final bar perturbs nothing
        run_future_perturbation_test(_causal_rolling, bars, [last_ms])
    with pytest.raises(ValueError):
        run_prefix_truncation_test(_causal_rolling, bars, _cuts(bars), atol=-1.0)
    with pytest.raises(ValueError):
        run_prefix_truncation_test(_causal_rolling, bars.drop("ts"), [last_ms - 1])
    with pytest.raises(TypeError):
        run_prefix_truncation_test(lambda f: f.drop("ts"), bars, _cuts(bars))


# --------------------------------------------------------------------------------------
# 4: docker command hardening, env scrubbing, partial-output discard
# --------------------------------------------------------------------------------------


class _Paths(TypedDict):
    data_dir: Path
    strategy_file: Path
    spec_file: Path
    output_dir: Path


def _with(paths: _Paths, *, data_dir: Path | None = None, output_dir: Path | None = None) -> _Paths:
    return _Paths(
        data_dir=data_dir or paths["data_dir"],
        strategy_file=paths["strategy_file"],
        spec_file=paths["spec_file"],
        output_dir=output_dir or paths["output_dir"],
    )


def _sandbox_inputs(root: Path, strategy_src: str = "") -> _Paths:
    data_dir = root / "data"
    data_dir.mkdir()
    _make_bars(120).write_parquet(data_dir / "bars.parquet")
    strategy = root / "strategy.py"
    strategy.write_text(
        strategy_src
        or (
            "import polars as pl\n\n"
            "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
            "    return bars.select('ts', (pl.col('close') / pl.col('close')"
            ".rolling_mean(10) - 1.0).alias('signal'))\n"
        ),
        encoding="utf-8",
    )
    spec = root / "spec.json"
    spec.write_text(json.dumps({"entry_fn": "compute_forecast"}), encoding="utf-8")
    out = root / "out"
    out.mkdir()
    return {"data_dir": data_dir, "strategy_file": strategy, "spec_file": spec, "output_dir": out}


def _isolated_zone_map(root: Path) -> dict[ZoneId, ZonePaths]:
    return load_zone_config(_ZONES_YAML, override_root=root / "zones")


def test_docker_cmd_includes_security_hardening_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for secret in ("API_KEY", "PASSWORD", "ALPHA_UNSEAL", "BINANCE_API_SECRET", "AWS_SECRET"):
        monkeypatch.setenv(secret, f"host-secret-{secret.lower()}")
    paths = _sandbox_inputs(tmp_path)
    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))
    cmd = runner.build_docker_cmd(**paths, container_name="quant-os-tier-a-unit")
    joined = " ".join(cmd)

    assert cmd[:2] == ["docker", "run"]
    assert "--rm" in cmd
    assert cmd[cmd.index("--network") + 1] == "none"
    assert "--read-only" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--security-opt=no-new-privileges" in cmd
    assert "--memory=3g" in cmd
    assert "--memory-swap=3g" in cmd
    assert "--cpus=2.0" in cmd
    assert "--pids-limit=128" in cmd
    assert cmd[cmd.index("--tmpfs") + 1] == "/tmp:rw,noexec,nosuid,size=256m"
    assert cmd[cmd.index("--name") + 1] == "quant-os-tier-a-unit"
    assert cmd[-1] == SandboxConfig().image_tag
    assert "--privileged" not in cmd and "--env-file" not in joined

    env_values = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "-e"]
    assert sorted(env_values) == sorted(
        [
            "POLARS_MAX_THREADS=4",
            "OMP_NUM_THREADS=2",
            "PYTHONDONTWRITEBYTECODE=1",
            "PYTHONUTF8=1",
        ]
    )
    for secret in ("API_KEY", "PASSWORD", "ALPHA_UNSEAL", "BINANCE", "AWS", "host-secret"):
        assert secret not in joined

    mounts = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "-v"]
    posix = {
        "data_dir": paths["data_dir"].resolve().as_posix(),
        "strategy_file": paths["strategy_file"].resolve().as_posix(),
        "spec_file": paths["spec_file"].resolve().as_posix(),
        "output_dir": paths["output_dir"].resolve().as_posix(),
    }
    assert mounts == [
        f"{posix['data_dir']}:/input/data:ro",
        f"{posix['strategy_file']}:/input/strategy.py:ro",
        f"{posix['spec_file']}:/input/spec.json:ro",
        f"{posix['output_dir']}:/output:rw",
    ]
    assert all("\\" not in m for m in mounts)

    custom = DockerTierARunner(
        SandboxConfig(memory_limit="1g", cpus="1.0", pids_limit=64, polars_max_threads=2),
        zone_map=_isolated_zone_map(tmp_path),
    )
    custom_cmd = custom.build_docker_cmd(**paths)
    assert {"--memory=1g", "--cpus=1.0", "--pids-limit=64"} <= set(custom_cmd)
    assert "POLARS_MAX_THREADS=2" in custom_cmd
    assert custom_cmd[custom_cmd.index("--name") + 1].startswith("quant-os-tier-a-")


def test_docker_cmd_fails_closed_on_bad_or_forbidden_paths(tmp_path: Path) -> None:
    zone_map = _isolated_zone_map(tmp_path)
    runner = DockerTierARunner(zone_map=zone_map)
    paths = _sandbox_inputs(tmp_path)

    with pytest.raises(ZoneAccessDeniedError):
        runner.build_docker_cmd(**_with(paths, data_dir=tmp_path / "missing"))
    with pytest.raises(ZoneAccessDeniedError):  # output nested in the read-only data mount
        nested = paths["data_dir"] / "out"
        nested.mkdir()
        runner.build_docker_cmd(**_with(paths, output_dir=nested))
    with pytest.raises(ZoneAccessDeniedError):  # Zone B data must never reach Tier A
        zone_b = zone_map[ZoneId.ZONE_B].root / "data"
        zone_b.mkdir(parents=True)
        (zone_b / "bars.parquet").write_bytes(b"x")
        runner.build_docker_cmd(**_with(paths, data_dir=zone_b))
    with pytest.raises(ZoneAccessDeniedError):  # sealed data by path segment
        sealed = tmp_path / "data_x" / "sealed"
        sealed.mkdir(parents=True)
        (sealed / "bars.parquet").write_bytes(b"x")
        runner.build_docker_cmd(**_with(paths, data_dir=sealed))
    with pytest.raises(ZoneAccessDeniedError):  # data dir without bars.parquet
        empty = tmp_path / "empty"
        empty.mkdir()
        runner.build_docker_cmd(**_with(paths, data_dir=empty))

    result = runner.run_strategy(**_with(paths, data_dir=tmp_path / "missing"))
    assert result.status == "POLICY_DENIED"
    assert result.signals_path is None


class _FakeDocker:
    """Records docker CLI calls and simulates a container that left a partial output."""

    def __init__(self, out: Path, *, mode: str) -> None:
        self.out = out
        self.mode = mode
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(list(cmd))
        if cmd[:2] == ["docker", "run"]:
            (self.out / "signals.parquet").write_bytes(b"PAR1-partial")
            if self.mode == "timeout":
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], stderr=b"slow")
            if self.mode == "oom":
                return subprocess.CompletedProcess(cmd, 137, b"", b"Killed")
            if self.mode == "error":
                return subprocess.CompletedProcess(cmd, 1, b"", b"Traceback: boom")
            if self.mode == "no_meta":
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("timeout", "TIMEOUT"),
        ("oom", "OOM_KILLED"),
        ("error", "RUNTIME_ERROR"),
        ("no_meta", "RUNTIME_ERROR"),
    ],
)
def test_failed_runs_discard_partial_signals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, status: str
) -> None:
    paths = _sandbox_inputs(tmp_path)
    fake = _FakeDocker(paths["output_dir"], mode=mode)
    monkeypatch.setattr(subprocess, "run", fake)
    runner = DockerTierARunner(SandboxConfig(timeout_sec=5), zone_map=_isolated_zone_map(tmp_path))

    result = runner.run_strategy(**paths)

    assert isinstance(result, SandboxExecutionResult)
    assert result.status == status
    assert result.signals_path is None
    assert not (paths["output_dir"] / "signals.parquet").exists()
    run_cmd = next(c for c in fake.calls if c[:2] == ["docker", "run"])
    name = run_cmd[run_cmd.index("--name") + 1]
    if mode == "timeout":
        assert ["docker", "rm", "-f", name] in fake.calls
        assert result.exit_code == -1
    if mode == "oom":
        assert result.exit_code == 137


def test_non_empty_output_dir_is_policy_denied(tmp_path: Path) -> None:
    paths = _sandbox_inputs(tmp_path)
    (paths["output_dir"] / "signals.parquet").write_bytes(b"stale")
    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))
    result = runner.run_strategy(**paths)
    assert result.status == "POLICY_DENIED"
    assert result.signals_path is None


# --------------------------------------------------------------------------------------
# 5: live Docker isolation (requires Docker Desktop)
# --------------------------------------------------------------------------------------

_PROBE_STRATEGY = """
import errno
import os
import socket

import polars as pl


def _blocked(action) -> str:
    try:
        action()
    except OSError as exc:
        return errno.errorcode.get(exc.errno or 0, type(exc).__name__)
    return "ALLOWED"


def _connect() -> None:
    with socket.create_connection(("1.1.1.1", 80), timeout=3):
        pass


def _urlopen() -> None:
    import urllib.request

    urllib.request.urlopen("http://example.com", timeout=3)


def _write(path: str):
    def go() -> None:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("evil")
    return go


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    probes = {
        "socket": _blocked(_connect),
        "urllib": _blocked(_urlopen),
        "data_write": _blocked(_write("/input/data/evil.txt")),
        "strategy_write": _blocked(_write("/input/strategy.py")),
        "root_write": _blocked(_write("/app/evil.txt")),
        "secret_env": ",".join(sorted(k for k in os.environ if "SECRET" in k or "KEY" in k
                                      or "PASSWORD" in k or "UNSEAL" in k)) or "NONE",
        "uid": str(os.getuid()),
    }
    return bars.select("ts", (pl.col("close") * 0.0).alias("signal")).with_columns(
        [pl.lit(v).alias(k) for k, v in probes.items()]
    )
"""


def _docker_ready() -> None:
    proc = subprocess.run(["docker", "info"], capture_output=True, check=False)
    if proc.returncode != 0:
        pytest.fail(
            "Docker daemon unavailable: "
            + proc.stderr.decode("utf-8", errors="replace")[-500:]
            + " (run with -m 'not docker' only when Docker is genuinely unavailable)"
        )


@pytest.fixture(scope="module")
def built_runner() -> Iterator[DockerTierARunner]:
    _docker_ready()
    runner = DockerTierARunner(SandboxConfig(timeout_sec=120))
    runner.build_image_if_needed(_SANDBOX_DIR)
    yield runner


@pytest.mark.docker
def test_docker_container_blocks_network_and_readonly_write(
    built_runner: DockerTierARunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_KEY", "host-api-key")
    monkeypatch.setenv("ALPHA_UNSEAL", "1")
    paths = _sandbox_inputs(tmp_path, _PROBE_STRATEGY)

    result = built_runner.run_strategy(**paths)

    assert result.status == "OK", result.stderr_snippet
    assert result.exit_code == 0
    assert result.signals_path == paths["output_dir"] / "signals.parquet"
    signals = pl.read_parquet(result.signals_path)
    row = signals.row(0, named=True)
    assert row["socket"] != "ALLOWED" and row["urllib"] != "ALLOWED"
    assert row["data_write"] in {"EROFS", "EACCES", "EPERM"}
    assert row["strategy_write"] in {"EROFS", "EACCES", "EPERM"}
    assert row["root_write"] in {"EROFS", "EACCES", "EPERM"}
    assert row["secret_env"] == "NONE"
    assert row["uid"] == "10001"
    assert not (paths["data_dir"] / "evil.txt").exists()
    assert signals.height == 120

    meta = json.loads((paths["output_dir"] / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "OK"
    assert meta["entry_fn"] == "compute_forecast"
    assert meta["n_rows"] == 120
    assert sorted(p.name for p in paths["output_dir"].iterdir()) == [
        "run_meta.json",
        "signals.parquet",
    ]


@pytest.mark.docker
def test_docker_uncaught_readonly_write_is_runtime_error(
    built_runner: DockerTierARunner, tmp_path: Path
) -> None:
    src = (
        "import polars as pl\n\n"
        "def propose_orders(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    with open('/input/data/evil.txt', 'w', encoding='utf-8') as fh:\n"
        "        fh.write('evil')\n"
        "    return bars.select('ts')\n"
    )
    paths = _sandbox_inputs(tmp_path, src)
    paths["spec_file"].write_text("{}", encoding="utf-8")

    result = built_runner.run_strategy(**paths)

    assert result.status == "RUNTIME_ERROR"
    assert result.signals_path is None
    assert "Read-only file system" in result.stderr_snippet
    assert not (paths["data_dir"] / "evil.txt").exists()
    assert not (paths["output_dir"] / "signals.parquet").exists()


@pytest.mark.docker
def test_docker_timeout_kills_container_and_discards_output(tmp_path: Path) -> None:
    _docker_ready()
    runner = DockerTierARunner(SandboxConfig(timeout_sec=15))
    runner.build_image_if_needed(_SANDBOX_DIR)
    src = (
        "import time\n\nimport polars as pl\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    with open('/output/signals.parquet', 'wb') as fh:\n"
        "        fh.write(b'partial')\n"
        "    time.sleep(600)\n"
        "    return bars.select('ts')\n"
    )
    paths = _sandbox_inputs(tmp_path, src)

    result = runner.run_strategy(**paths)

    assert result.status == "TIMEOUT"
    assert result.signals_path is None
    assert not (paths["output_dir"] / "signals.parquet").exists()
    leftover = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=quant-os.sandbox=tier-a"],
        capture_output=True,
        check=True,
    )
    assert leftover.stdout.strip() == b""


@pytest.mark.docker
def test_docker_memory_limit_oom_killed(tmp_path: Path) -> None:
    _docker_ready()
    runner = DockerTierARunner(SandboxConfig(memory_limit="256m", timeout_sec=120))
    runner.build_image_if_needed(_SANDBOX_DIR)
    src = (
        "import polars as pl\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    with open('/output/signals.parquet', 'wb') as fh:\n"
        "        fh.write(b'partial')\n"
        "    hog = [bytearray(64 * 1024 * 1024) for _ in range(32)]\n"
        "    return bars.select('ts', pl.lit(len(hog)).alias('n'))\n"
    )
    paths = _sandbox_inputs(tmp_path, src)

    result = runner.run_strategy(**paths)

    assert result.status == "OOM_KILLED", result.stderr_snippet
    assert result.exit_code == 137
    assert result.signals_path is None
    assert not (paths["output_dir"] / "signals.parquet").exists()
