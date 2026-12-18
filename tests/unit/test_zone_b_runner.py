"""T2_01: Zone B 4-layer trust boundary (Strategy Code / Trusted Runner / Judge / Release Filter).

Every test works on an isolated zone layout (``load_zone_config(..., override_root=...)``)
under a neutral temporary directory: pytest's per-test directory names would embed
``zone_a``/``zone_b`` tokens from the test name, which the ledger refuses as a zone mismatch.

Timeline of the fixture cohort: frozen 2024-12-31T00:00Z, registered 2024-12-31T12:00Z,
OOS window 2025-01-01T00:00Z..2025-02-14T23:59:59Z (1,080 hourly bars), evaluation_at
2025-02-15T00:00Z; runs, judgement and releases happen at 2025-02-16T00:00Z unless a test
moves the injected clock.

Attempt-2 regressions are tagged with the review finding they reproduce (B1..B5, M1..M6).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import traceback
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest
import yaml

from core.contracts import (
    EvidenceClass,
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    VerdictDecision,
    ZoneId,
    canonical_json_hash,
)
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.schemas import CohortContract, VerdictRecord
from core.zones import ZonePaths, assert_zone_boundary, load_zone_config
from evaluation.sandbox.docker_runner import DockerTierARunner, SandboxConfig
from evaluation.zone_b import (
    REDACTED_STRATEGY_ERROR,
    CodeHashMismatchError,
    ReleaseFilter,
    RestrictedSubprocessRunner,
    ZoneBTrustedJudge,
    ZoneBTrustedRunner,
    lifecycle_after_zone_b_verdict,
    register_frozen_cohort,
    release_view,
)
from evaluation.zone_b import trusted_judge as judge_module
from evaluation.zone_b import trusted_runner as runner_module
from registry.ledger import AppendOnlyLedger

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ZONES_YAML = _REPO_ROOT / "policies" / "zones.yaml"
_RELEASE_POLICY = _REPO_ROOT / "policies" / "release_policy.yaml"
_SANDBOX_DIR = _REPO_ROOT / "evaluation" / "sandbox"
_HOUR_MS = 3_600_000
_START = datetime(2025, 1, 1, tzinfo=UTC)
_N_BARS = 24 * 45  # 45 days of hourly bars: long enough to avoid the short-sample warning
_REGISTER_AT = datetime(2024, 12, 31, 12, tzinfo=UTC)
_RUN_AT = datetime(2025, 2, 16, tzinfo=UTC)
_SECRET_INDEX = 5
_SECRET_PRICE = 99999.0
_CANARY = "SECRET_PRICE_IS_99999"
_ROUND_TRIP_ONE_WAY_RATE = (5.0 + 1.0 * 1.0) / 10_000.0  # robust_1: 5bp fee + 1 tick (tick_bp=1)
_ALL_RELEASE_FIELDS = [
    "cohort_id",
    "candidate_id",
    "evidence_class",
    "decision",
    "metrics_summary",
    "released_at_utc",
]
_ALL_STATISTICS = ["net_calmar", "net_sharpe", "max_drawdown", "trade_count"]


# --------------------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------------------


@dataclass
class _Clock:
    now: datetime = _RUN_AT

    def __call__(self) -> datetime:
        return self.now


@dataclass
class _Env:
    root: Path
    zone_map: dict[ZoneId, ZonePaths]
    zone_b: ZonePaths
    vault: Path
    ledger_b: AppendOnlyLedger
    ledger_a: AppendOnlyLedger
    clock: _Clock = field(default_factory=_Clock)


@pytest.fixture
def env(tmp_path_factory: pytest.TempPathFactory) -> _Env:
    root = tmp_path_factory.mktemp("ws")
    zone_map = load_zone_config(_ZONES_YAML, override_root=root / "zones")
    for paths in zone_map.values():
        paths.root.mkdir(parents=True)
    zone_b = zone_map[ZoneId.ZONE_B]
    assert zone_b.sealed_vault is not None
    zone_b.sealed_vault.mkdir()
    ledger_b = AppendOnlyLedger(zone_b.ledger_db, ZoneId.ZONE_B)
    ledger_b.initialize()
    ledger_a = AppendOnlyLedger(zone_map[ZoneId.ZONE_A].ledger_db, ZoneId.ZONE_A)
    ledger_a.initialize()
    return _Env(root, zone_map, zone_b, zone_b.sealed_vault, ledger_b, ledger_a)


def _bars(
    n: int = _N_BARS,
    *,
    drift: float = 0.0005,
    seed: int = 11,
    secret: bool = False,
    symbol: str = "BTCUSDT",
) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(drift + rng.normal(0.0, 0.002, n)))
    if secret:  # an OOS price the leaking strategy tries to smuggle out
        close[_SECRET_INDEX] = _SECRET_PRICE
    open_ = np.concatenate([[close[0]], close[:-1]])
    start_ms = int(_START.timestamp() * 1000)
    ts_ms = start_ms + _HOUR_MS * np.arange(n, dtype=np.int64)
    return pl.DataFrame(
        {
            "ts": pl.Series(ts_ms).cast(pl.Datetime("ms", "UTC")),
            "symbol": [symbol] * n,
            "open": open_,
            "high": np.maximum(open_, close) * 1.001,
            "low": np.minimum(open_, close) * 0.999,
            "close": close,
            "volume": rng.uniform(1.0, 50.0, n),
            # Never part of the approved view: must not reach the strategy.
            "vault_row_note": [f"vault-row-{i}" for i in range(n)],
        }
    )


def _cohort(candidates: tuple[str, ...] = ("cand-1",), **overrides: Any) -> CohortContract:
    data: dict[str, Any] = {
        "cohort_id": "cohort-o2-001",
        "evidence_scope": {
            "campaign_id": "crypto_c1",
            "silo": "CR",
            "market": "binance_usdm_perp",
            "symbols": ["BTCUSDT"],
            "window_exposed_before_evaluation": "UNKNOWN",
        },
        "candidate_ids": list(candidates),
        "selection_rule": "ALL_MEETING_CRITERIA",
        "evaluation_at": "2025-02-15T00:00:00Z",
        "evaluation_window": {
            "start_utc": "2025-01-01T00:00:00Z",
            "end_utc": "2025-02-14T23:59:59Z",
        },
        "purpose": "O2 protected OOS evaluation",
        "cost_basis": {"cost_model": "perp:stress/robust_1", "tick_bp": 1.0},
        "statistics": ["net_calmar", "net_sharpe", "max_drawdown"],
        "criteria": {
            "economic_rule": "CALMAR_OR_SHARPE",
            "min_net_calmar": 2.0,
            "min_net_sharpe": 1.0,
            "max_drawdown_abs": 0.25,
        },
        "primary_endpoint": "net_sharpe",
        "test_count": len(candidates),
        "adjustment": "NONE",
        "release_fields": ["cohort_id", "candidate_id", "evidence_class", "decision"],
        "reporting_rule": "report every candidate verdict",
        "frozen_at": "2024-12-31T00:00:00Z",
    }
    data.update(overrides)
    return CohortContract.model_validate(data)


def _unexposed_scope(**extra: Any) -> dict[str, Any]:
    scope: dict[str, Any] = {
        "campaign_id": "crypto_c1",
        "silo": "CR",
        "symbols": ["BTCUSDT"],
        "window_exposed_before_evaluation": False,
        "exposure_check_ref": "exposure-audit-2025-02-15",
    }
    scope.update(extra)
    return scope


_LONG_STRATEGY = """
import os

import polars as pl

_VIEW = {"ts", "symbol", "open", "high", "low", "close", "volume"}


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    clean = set(bars.columns) == _VIEW and "API_KEY" not in os.environ
    return bars.select("ts").with_columns(
        pl.lit(1.0 if clean else 0.0).alias("target_position")
    )
"""

_SHORT_STRATEGY = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.select("ts").with_columns(pl.lit(-1.0).alias("target_position"))
"""

_LEAK_STRATEGY = """
import sys

import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    price = bars["close"][5]
    print(f"stdout leak SECRET_PRICE_IS_{price}")
    print(f"stderr leak SECRET_PRICE_IS_{price}", file=sys.stderr)
    raise ValueError(f"SECRET_PRICE_IS_{price}")
"""

_BAD_OUTPUT_STRATEGY = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    # Drops bars and encodes a price in an extra column: both must stay inside Zone B.
    return bars.head(10).select("ts", pl.col("close").alias("target_position"))
"""

# The reviewer's probe (B4): the sign of the exact future return over the holding interval.
_LOOKAHEAD_STRATEGY = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.select(
        "ts",
        (pl.col("close").shift(-2) - pl.col("close").shift(-1))
        .sign()
        .fill_null(0.0)
        .cast(pl.Float64)
        .alias("target_position"),
    )
"""


def _constant_strategy(position: float) -> str:
    return (
        "import polars as pl\n\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        f"    return bars.select('ts').with_columns(pl.lit({position!r}).alias('target_position'))\n"
    )


def _write_strategy(directory: Path, source: str) -> tuple[Path, str]:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"strategy_{uuid.uuid4().hex[:8]}.py"
    path.write_text(source, encoding="utf-8")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _register(
    env: _Env,
    cohort: CohortContract,
    digests: Mapping[str, str] | None = None,
    *,
    policy: Path = _RELEASE_POLICY,
    at: datetime = _REGISTER_AT,
) -> runner_module.Registration:
    return register_frozen_cohort(
        env.ledger_b,
        cohort,
        code_sha256=digests or {c: "a" * 64 for c in cohort.candidate_ids},
        approved_by="pi-approval-desk",
        release_policy_path=policy,
        clock=lambda: at,
    )


def _prepare(
    env: _Env, cohort: CohortContract, sources: Mapping[str, str]
) -> dict[str, tuple[Path, str]]:
    """Write each candidate's frozen code and register the cohort with those digests."""
    files = {c: _write_strategy(env.root / "frozen", s) for c, s in sources.items()}
    _register(env, cohort, {c: sha for c, (_, sha) in files.items()})
    return files


def _subprocess_runner(env: _Env, *, cuts: int = 1) -> ZoneBTrustedRunner:
    return ZoneBTrustedRunner(
        env.zone_b,
        env.vault,
        RestrictedSubprocessRunner(timeout_sec=120),
        env.ledger_b,
        zone_map=env.zone_map,
        clock=env.clock,
        leakage_cuts=cuts,
    )


def _run(
    runner: ZoneBTrustedRunner,
    files: Mapping[str, tuple[Path, str]],
    cohort: CohortContract,
    candidate: str,
    loader: Callable[[], pl.DataFrame] = _bars,
) -> dict[str, Any]:
    path, sha = files[candidate]
    return runner.run_isolated_strategy(
        strategy_file=path,
        expected_sha256=sha,
        cohort_contract=cohort,
        oos_bars_loader=loader,
        candidate_id=candidate,
    )


class _CountingLoader:
    def __init__(self, bars: Callable[[], pl.DataFrame] = _bars) -> None:
        self.calls = 0
        self._bars = bars

    def __call__(self) -> pl.DataFrame:
        self.calls += 1
        return self._bars()


def _events(ledger: AppendOnlyLedger, event_type: str) -> list[dict[str, Any]]:
    return ledger.query_events(table="events", filters={"event_type": event_type})


def _expected_nav(close: np.ndarray, positions: np.ndarray) -> np.ndarray:
    """Hand computation: decide at close t, execute at close t+1, pay robust_1 on the trade."""
    executed = np.concatenate([[0.0], positions[:-1]])
    returns = close[1:] / close[:-1] - 1.0
    traded = np.abs(np.diff(executed))
    net = executed[:-1] * returns - traded * _ROUND_TRIP_ONE_WAY_RATE
    return np.concatenate([[1.0], np.cumprod(1.0 + net)])


def _forged_result(
    env: _Env,
    cohort: CohortContract,
    candidate_id: str,
    *,
    net_calmar: float | None = 5.0,
    net_sharpe: float | None = 3.0,
    max_drawdown: float = -0.05,
    trade_count: float = 3.0,
    isolation: str = "DOCKER_TIER_A",
    execution_status: str = "VALID",
    short_sample_warning: bool = False,
    claim: bool = True,
) -> dict[str, Any]:
    """A simulation result recorded exactly as the trusted runner records one.

    The cohort is registered with placeholder digests and the candidate's single attempt
    is claimed for this run id, as the runner does before reading OOS data.
    """
    valid = execution_status == "VALID"
    run_id = f"zbrun_{uuid.uuid4().hex}"
    if claim:
        registered = runner_module.load_registration(env.ledger_b, cohort.cohort_id)
        registration = registered if registered is not None else _register(env, cohort)
        runner_module._claim_attempt(env.ledger_b, registration, candidate_id, run_id, _RUN_AT)
    result: dict[str, Any] = {
        "run_id": run_id,
        "cohort_id": cohort.cohort_id,
        "candidate_id": candidate_id,
        "campaign_id": "crypto_c1",
        "silo": "CR",
        "cohort_contract_sha256": canonical_json_hash(cohort),
        "strategy_sha256": "a" * 64,
        "bars_view_sha256": "b" * 64,
        "isolation": isolation,
        "execution_status": execution_status,
        "error": None if valid else REDACTED_STRATEGY_ERROR,
        "leakage_audit_passed": True if valid else None,
        "symbol": "BTCUSDT",
        "window_covered": True,
        "post_freeze": True,
        "cost_model": "perp:stress/robust_1",
        "period_start": "2025-01-01",
        "period_end": "2025-02-14",
        "metrics": (
            {
                "net_calmar": net_calmar,
                "net_sharpe": net_sharpe,
                "max_drawdown": max_drawdown,
                "trade_count": trade_count,
                "net_cagr": 0.4,
                "total_return": 0.05,
                "pessimistic_cost_ratio": 0.0018,
                "zero_fee_info_ratio": 0.0003,
                "c_star_one_way_bp": 12.5,
            }
            if valid
            else {}
        ),
        "short_sample_warning": short_sample_warning if valid else None,
        "account_ruined": False if valid else None,
        "audit_ref": "forged.json",
    }
    env.ledger_b.append_event(runner_module._simulation_event(result))
    return result


def _judge(env: _Env) -> ZoneBTrustedJudge:
    return ZoneBTrustedJudge(clock=env.clock)


def _filter(env: _Env, policy: Path = _RELEASE_POLICY) -> ReleaseFilter:
    return ReleaseFilter(policy, env.ledger_b, clock=env.clock)


def _judged(
    env: _Env, cohort: CohortContract, **forged: Any
) -> tuple[dict[str, VerdictRecord], dict[str, dict[str, Any]]]:
    results = {c: _forged_result(env, cohort, c, **forged) for c in cohort.candidate_ids}
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    return verdicts, results


def _formatted(excinfo: pytest.ExceptionInfo[BaseException]) -> str:
    return "".join(traceback.format_exception(excinfo.value))


# --------------------------------------------------------------------------------------
# 1. frozen code hash
# --------------------------------------------------------------------------------------


def test_frozen_code_hash_mismatch_rejected(env: _Env) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    strategy, frozen = files["cand-1"]
    runner = _subprocess_runner(env)
    runner.verify_frozen_code_hash(strategy, frozen)  # unchanged: accepted

    raw = bytearray(strategy.read_bytes())
    raw[-2] = ord("#") if raw[-2] != ord("#") else ord(" ")  # one byte changed
    strategy.write_bytes(bytes(raw))

    with pytest.raises(CodeHashMismatchError):
        runner.verify_frozen_code_hash(strategy, frozen)
    assert issubclass(CodeHashMismatchError, PolicyViolationError)

    loader = _CountingLoader()
    with pytest.raises(CodeHashMismatchError):
        _run(runner, files, cohort, "cand-1", loader)
    assert loader.calls == 0  # OOS data is never loaded for unapproved code
    assert _events(env.ledger_b, "ZONE_B_STRATEGY_RUN") == []
    assert _events(env.ledger_b, "ZONE_B_ATTEMPT_CLAIMED") == []


@pytest.mark.parametrize("bad", ["", "abc", "G" * 64, "A" * 64])
def test_frozen_hash_must_be_lowercase_sha256(env: _Env, bad: str) -> None:
    strategy, _ = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    with pytest.raises(PolicyViolationError):
        _subprocess_runner(env).verify_frozen_code_hash(strategy, bad)


# --------------------------------------------------------------------------------------
# 2. exception / log side channel
# --------------------------------------------------------------------------------------


def _assert_leak_redacted(env: _Env, runner: ZoneBTrustedRunner) -> dict[str, Any]:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LEAK_STRATEGY})
    result = _run(runner, files, cohort, "cand-1", lambda: _bars(secret=True))
    text = json.dumps(result, sort_keys=True)
    for leak in ("99999", "SECRET_PRICE", "ValueError", "Traceback", "stdout leak"):
        assert leak not in text, leak
    assert result["execution_status"] == "INVALID"
    assert result["error"] == REDACTED_STRATEGY_ERROR
    assert result["metrics"] == {}

    # The detail is kept, but only in the Zone B internal audit log.
    audit_dir = env.zone_b.root / "audit" / "strategy_runs"
    audit = audit_dir / result["audit_ref"]
    assert audit.parent == audit_dir
    assert _CANARY in audit.read_text(encoding="utf-8")

    events = _events(env.ledger_b, "ZONE_B_STRATEGY_RUN")
    assert len(events) == 1
    assert "99999" not in events[0]["payload_json"]
    assert "SECRET_PRICE" not in events[0]["payload_json"]

    # Nor does anything survive judgement and release.
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
    )
    verdict = verdicts["cand-1"]
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert lifecycle_after_zone_b_verdict(verdict) is OwnLifecycleState.INVALID
    released = _filter(env).filter_and_record_release(
        raw_zone_b_verdict=release_view(verdict),
        recipient="zone_a_researcher",
        purpose="cohort outcome notice",
    )
    assert "99999" not in json.dumps(released) and "SECRET" not in json.dumps(released)
    return result


def test_strategy_exception_message_redacted_never_leaks_oos_price(env: _Env) -> None:
    result = _assert_leak_redacted(env, _subprocess_runner(env))
    assert result["isolation"] == "RESTRICTED_SUBPROCESS"


def test_strategy_output_violation_is_redacted(env: _Env) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _BAD_OUTPUT_STRATEGY})
    result = _run(_subprocess_runner(env), files, cohort, "cand-1", lambda: _bars(secret=True))
    assert result["execution_status"] == "INVALID"
    assert result["error"] == REDACTED_STRATEGY_ERROR
    assert "99999" not in json.dumps(result)


# --------------------------------------------------------------------------------------
# trusted simulation runner (host-side accounting)
# --------------------------------------------------------------------------------------


def _assert_host_accounting(env: _Env, runner: ZoneBTrustedRunner) -> dict[str, Any]:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    bars = _bars()
    result = _run(runner, files, cohort, "cand-1", lambda: bars)
    assert result["execution_status"] == "VALID", result
    assert result["error"] is None
    assert result["leakage_audit_passed"] is True
    assert result["strategy_sha256"] == files["cand-1"][1]
    assert result["cost_model"] == "perp:stress/robust_1"
    metrics = result["metrics"]
    # Position 1.0 everywhere proves the strategy saw only the approved view and no host env.
    assert metrics["trade_count"] == 1.0

    nav = _expected_nav(bars["close"].to_numpy(), np.ones(bars.height))
    drawdown = float(np.min(nav / np.maximum.accumulate(nav) - 1.0))
    assert metrics["total_return"] == pytest.approx(nav[-1] - 1.0, rel=1e-12)
    assert metrics["max_drawdown"] == pytest.approx(drawdown, rel=1e-12)
    assert metrics["pessimistic_cost_ratio"] == pytest.approx(_ROUND_TRIP_ONE_WAY_RATE, rel=1e-12)
    assert result["period_start"] == "2025-01-01"
    assert result["short_sample_warning"] is False

    events = _events(env.ledger_b, "ZONE_B_STRATEGY_RUN")
    assert len(events) == 1
    payload = json.loads(events[0]["payload_json"])
    assert payload["result_sha256"] == canonical_json_hash(result)
    assert events[0]["zone"] == "ZONE_B"
    return result


def test_trusted_runner_computes_pessimistic_nav_on_host(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_KEY", "host-secret")  # must never reach strategy code
    result = _assert_host_accounting(env, _subprocess_runner(env))
    assert result["isolation"] == "RESTRICTED_SUBPROCESS"


def test_runner_rejects_bars_outside_cohort_window(env: _Env) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    late = pl.concat([_bars(), _bars(1, seed=3).with_columns(pl.col("ts") + pl.duration(days=45))])
    with pytest.raises(PolicyViolationError, match="evaluation_window"):
        _run(_subprocess_runner(env), files, cohort, "cand-1", lambda: late)


def test_runner_requires_candidate_in_cohort_and_primary_cost(env: _Env) -> None:
    two = _cohort(("cand-1", "cand-2"))
    files = _prepare(env, two, {"cand-1": _LONG_STRATEGY, "cand-2": _LONG_STRATEGY})
    runner = _subprocess_runner(env)
    path, sha = files["cand-1"]
    for candidate in (None, "cand-9"):
        with pytest.raises(PolicyViolationError, match="candidate_id"):
            runner.run_isolated_strategy(
                strategy_file=path,
                expected_sha256=sha,
                cohort_contract=two,
                oos_bars_loader=_bars,
                candidate_id=candidate,
            )
    zero_fee = _cohort(
        cohort_id="cohort-zero-fee", cost_basis={"cost_model": "perp:base/base", "tick_bp": 1.0}
    )
    with pytest.raises(PolicyViolationError, match="perp:stress/robust_1"):
        _register(env, zero_fee)


def test_runner_vault_root_must_be_zone_b_vault(env: _Env) -> None:
    outside = env.root / "elsewhere"
    outside.mkdir()
    sandbox = RestrictedSubprocessRunner(timeout_sec=60)
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(env.zone_b, outside, sandbox, env.ledger_b, zone_map=env.zone_map)
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(
            env.zone_map[ZoneId.ZONE_A], env.vault, sandbox, env.ledger_b, zone_map=env.zone_map
        )
    with pytest.raises(PolicyViolationError, match="zone_map"):
        ZoneBTrustedRunner(env.zone_b, env.vault, sandbox, env.ledger_b)


# --------------------------------------------------------------------------------------
# B1: staging stays private to Zone B
# --------------------------------------------------------------------------------------


def _watch_staging(env: _Env, monkeypatch: pytest.MonkeyPatch) -> tuple[list[Path], Path]:
    """Point the ambient temp dir at Zone A and check every sandbox output while it exists."""
    zone_a_temp = env.zone_map[ZoneId.ZONE_A].root / "tmp"
    zone_a_temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(zone_a_temp))
    seen: list[Path] = []
    original = ZoneBTrustedRunner._read_signals

    def watched(sandbox: Any, output: Path, *args: Any) -> Any:
        call_dir = output.parent
        bars = call_dir / "data" / "bars.parquet"
        assert bars.is_file()
        for path in (bars, output, call_dir / "strategy.py", call_dir / "proc"):
            # The reviewer's probe: Zone A must not be able to reach any staged copy.
            with pytest.raises(ZoneAccessDeniedError):
                assert_zone_boundary(ZoneId.ZONE_A, path, env.zone_map)
            assert_zone_boundary(ZoneId.ZONE_B, path, env.zone_map)
            assert path.resolve().is_relative_to((env.zone_b.root / "stage").resolve())
        seen.append(call_dir)
        return original(sandbox, output, *args)

    monkeypatch.setattr(ZoneBTrustedRunner, "_read_signals", staticmethod(watched))
    return seen, zone_a_temp


def _assert_nothing_left(env: _Env, zone_a_temp: Path) -> None:
    assert list(zone_a_temp.iterdir()) == []  # no ambient-temp copy of bars, code or logs
    zone_a_root = env.zone_map[ZoneId.ZONE_A].root
    others = [
        p for p in zone_a_root.rglob("*") if p.is_file() and not p.name.startswith("zone_a_ledger")
    ]
    assert others == []
    assert list((env.zone_b.root / "stage").iterdir()) == []  # every stage is removed


def test_offline_staging_is_private_to_zone_b(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """B1: bars, signals, code and stderr live only under the Zone B stage, then vanish."""
    seen, zone_a_temp = _watch_staging(env, monkeypatch)
    cohort = _cohort(("cand-ok", "cand-fail"))
    files = _prepare(env, cohort, {"cand-ok": _LONG_STRATEGY, "cand-fail": _LEAK_STRATEGY})
    runner = _subprocess_runner(env)
    assert _run(runner, files, cohort, "cand-ok")["execution_status"] == "VALID"
    assert _run(runner, files, cohort, "cand-fail")["execution_status"] == "INVALID"
    assert len(seen) == 1 + 3 + 1  # main + replay runs (cuts=1: 1 fresh + 2 cuts) + failure
    _assert_nothing_left(env, zone_a_temp)


def _redirect(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_redirected_stage_is_refused_before_oos_read(env: _Env) -> None:
    """B1: a stage directory redirected into Zone A is refused before the bars are read."""
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    _redirect(env.zone_b.root / "stage", env.zone_map[ZoneId.ZONE_A].root)
    loader = _CountingLoader()
    with pytest.raises(ZoneAccessDeniedError):
        _run(_subprocess_runner(env), files, cohort, "cand-1", loader)
    assert loader.calls == 0


# --------------------------------------------------------------------------------------
# B2: one evaluation per frozen code hash and cohort, verified before any OOS read
# --------------------------------------------------------------------------------------


def test_single_attempt_per_candidate_refuses_retries(env: _Env) -> None:
    """B2: a second run (same or swapped code) is refused, before and after judgement."""
    cohort = _cohort(("cand-1", "cand-2"))
    files = _prepare(env, cohort, {"cand-1": _SHORT_STRATEGY, "cand-2": _LEAK_STRATEGY})
    runner = _subprocess_runner(env)
    loader = _CountingLoader()
    first = _run(runner, files, cohort, "cand-1", loader)
    assert first["execution_status"] == "VALID" and loader.calls == 1
    with pytest.raises(PolicyViolationError, match="single evaluation attempt"):
        _run(runner, files, cohort, "cand-1", loader)
    # Changed code under the same candidate: refused on its digest, still nothing loaded.
    long_path, long_sha = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    with pytest.raises(CodeHashMismatchError):
        runner.run_isolated_strategy(
            strategy_file=long_path,
            expected_sha256=long_sha,
            cohort_contract=cohort,
            oos_bars_loader=loader,
            candidate_id="cand-1",
        )
    # A failed attempt is not retried either.
    failed = _run(runner, files, cohort, "cand-2", loader)
    assert failed["execution_status"] == "INVALID" and loader.calls == 2
    with pytest.raises(PolicyViolationError, match="single evaluation attempt"):
        _run(runner, files, cohort, "cand-2", loader)

    _judge(env).evaluate_cohort(
        cohort=cohort, sim_results={"cand-1": first, "cand-2": failed}, zone_b_ledger=env.ledger_b
    )
    with pytest.raises(PolicyViolationError, match="single evaluation attempt"):
        _run(runner, files, cohort, "cand-1", loader)
    assert loader.calls == 2
    assert len(_events(env.ledger_b, "ZONE_B_STRATEGY_RUN")) == 2


def test_runner_verifies_registration_contract_and_time_before_oos_read(env: _Env) -> None:
    """B2: unregistered or changed contracts and early reads never reach the loader."""
    cohort = _cohort()
    strategy, sha = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    runner = _subprocess_runner(env)
    loader = _CountingLoader()

    def attempt(contract: CohortContract) -> None:
        runner.run_isolated_strategy(
            strategy_file=strategy,
            expected_sha256=sha,
            cohort_contract=contract,
            oos_bars_loader=loader,
        )

    with pytest.raises(PolicyViolationError, match="no registered"):
        attempt(cohort)
    _register(env, cohort, {"cand-1": sha})
    with pytest.raises(PolicyViolationError, match="registered frozen contract"):
        attempt(_cohort(purpose="changed after the freeze"))
    env.clock.now = datetime(2025, 2, 14, 23, tzinfo=UTC)  # before evaluation_at
    with pytest.raises(PolicyViolationError, match="evaluation_at"):
        attempt(cohort)
    # Registration itself is bounded by the freeze and the evaluation time.
    late = _cohort(cohort_id="cohort-late")
    with pytest.raises(PolicyViolationError, match="before its evaluation_at"):
        _register(env, late, at=_RUN_AT)
    early = _cohort(cohort_id="cohort-early")
    with pytest.raises(PolicyViolationError, match="frozen_at"):
        _register(env, early, at=datetime(2024, 12, 30, tzinfo=UTC))
    with pytest.raises(PolicyViolationError, match="other terms"):
        _register(env, cohort, {"cand-1": "c" * 64})
    assert loader.calls == 0
    assert _events(env.ledger_b, "ZONE_B_ATTEMPT_CLAIMED") == []


def test_concurrent_attempts_claim_once(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """B2: two simultaneous starts of one candidate: one runs, one is refused unread."""
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LEAK_STRATEGY})
    barrier = threading.Barrier(2, timeout=30)
    original = runner_module._claim_attempt

    def racing(*args: Any) -> None:
        barrier.wait()  # both pass every check before either claims
        original(*args)

    monkeypatch.setattr(runner_module, "_claim_attempt", racing)
    loader = _CountingLoader()
    outcomes: list[str] = []

    def start() -> None:
        try:
            _run(_subprocess_runner(env), files, cohort, "cand-1", loader)
            outcomes.append("ran")
        except PolicyViolationError:
            outcomes.append("refused")

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert sorted(outcomes) == ["ran", "refused"]
    assert loader.calls == 1
    assert len(_events(env.ledger_b, "ZONE_B_ATTEMPT_CLAIMED")) == 1


def test_judge_accepts_only_the_authorized_attempt(env: _Env) -> None:
    """B2: a recorded run that was not the candidate's claimed attempt is refused."""
    cohort = _cohort()
    _forged_result(env, cohort, "cand-1", net_sharpe=-2.0, net_calmar=-1.0)
    second = _forged_result(env, cohort, "cand-1", claim=False)  # recorded, never claimed
    with pytest.raises(PolicyViolationError, match="authorized attempt"):
        _judge(env).evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": second}, zone_b_ledger=env.ledger_b
        )
    assert env.ledger_b.query_events(table="verdicts") == []


# --------------------------------------------------------------------------------------
# B3: releases honour the cohort's frozen permissions
# --------------------------------------------------------------------------------------


def test_release_respects_frozen_release_fields(env: _Env) -> None:
    """B3: policy ∩ frozen release_fields ∩ approval; the timestamp only when authorized."""
    cohort = _cohort()  # frozen release_fields: cohort_id, candidate_id, evidence_class, decision
    verdicts, _ = _judged(env, cohort)
    raw = release_view(verdicts["cand-1"])
    release = _filter(env)

    released = release.filter_and_record_release(
        raw_zone_b_verdict=raw, recipient="zone_a_researcher", purpose="default"
    )
    assert released == {
        "cohort_id": "cohort-o2-001",
        "candidate_id": "cand-1",
        "evidence_class": "HISTORICAL_PASS",
        "decision": "ADVANCE",
    }
    empty = release.filter_and_record_release(
        raw_zone_b_verdict=raw, recipient="zone_a_researcher", purpose="nothing", approved_fields=[]
    )
    assert empty == {}
    decision_only = release.filter_and_record_release(
        raw_zone_b_verdict=raw,
        recipient="zone_a_researcher",
        purpose="decision only",
        approved_fields=["decision"],
    )
    assert decision_only == {"decision": "ADVANCE"}
    for widened in (["metrics_summary"], ["released_at_utc"], ["decision", "raw_trades"]):
        with pytest.raises(PolicyViolationError, match="exceed the frozen release permissions"):
            release.filter_and_record_release(
                raw_zone_b_verdict=raw,
                recipient="zone_a_researcher",
                purpose="widen",
                approved_fields=widened,
            )
    events = [json.loads(e["payload_json"]) for e in _events(env.ledger_b, "ZONE_B_RELEASE")]
    assert [e["fields"] for e in events] == [
        ["cohort_id", "candidate_id", "evidence_class", "decision"],
        [],
        ["decision"],
    ]
    assert all(e["timestamp"] == "2025-02-16T00:00:00.000000Z" for e in events)
    assert len(_events(env.ledger_b, "ZONE_B_RELEASE_BLOCKED")) == 3


def test_release_waits_for_release_at(env: _Env) -> None:
    cohort = _cohort(release_at="2025-03-01T00:00:00Z", release_fields=_ALL_RELEASE_FIELDS)
    verdicts, _ = _judged(env, cohort)
    with pytest.raises(PolicyViolationError, match="release_at"):
        _filter(env).filter_and_record_release(
            raw_zone_b_verdict=release_view(verdicts["cand-1"]), recipient="r", purpose="p"
        )
    env.clock.now = datetime(2025, 3, 1, tzinfo=UTC)
    released = _filter(env).filter_and_record_release(
        raw_zone_b_verdict=release_view(verdicts["cand-1"]), recipient="r", purpose="p"
    )
    assert released["released_at_utc"] == "2025-03-01T00:00:00.000000Z"


# --------------------------------------------------------------------------------------
# 3-4. release filter
# --------------------------------------------------------------------------------------


def test_release_filter_strips_unapproved_fields_and_records_release_event(env: _Env) -> None:
    cohort = _cohort(release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS)
    verdicts, _ = _judged(env, cohort)
    raw = release_view(verdicts["cand-1"])
    raw.update(
        raw_trades=[{"ts": 1, "px": 101.5}],
        oos_bars=[[1, 100.0], [2, 101.0]],
        internal_debug="Traceback (most recent call last): sealed raw_bars",
    )
    released = _filter(env).filter_and_record_release(
        raw_zone_b_verdict=raw,
        recipient="zone_a_researcher",
        purpose="candidate report input",
    )
    assert set(released) == set(_ALL_RELEASE_FIELDS)
    for stripped in ("raw_trades", "oos_bars", "internal_debug", "evidence_scope", "failure_tags"):
        assert stripped not in released
    assert released["metrics_summary"] == {
        "net_calmar": 5.0,
        "net_sharpe": 3.0,
        "max_drawdown": -0.05,
        "trade_count": 3.0,
    }
    assert released["released_at_utc"] == "2025-02-16T00:00:00.000000Z"

    events = _events(env.ledger_b, "ZONE_B_RELEASE")
    assert len(events) == 1
    payload = json.loads(events[0]["payload_json"])
    assert payload["recipient"] == "zone_a_researcher"
    assert payload["purpose"] == "candidate report input"
    assert payload["cohort_id"] == "cohort-o2-001"
    assert payload["timestamp"] == released["released_at_utc"]
    assert payload["actor"]
    assert payload["fields"] == list(released)
    assert events[0]["zone"] == "ZONE_B"
    assert "Traceback" not in events[0]["payload_json"]


@pytest.mark.parametrize(
    ("field", "value", "registered"),
    [
        ("candidate_id", "cand-sealed-7", True),
        ("cohort_id", "cohort-traceback-1", True),
        ("decision", "ADVANCE Traceback (most recent call last)", False),
        ("cohort_id", "G:\\QuantResearch_ZoneB_Vault\\btc", False),
        ("evidence_class", "see STDERR", False),
    ],
)
def test_release_filter_rejects_forbidden_pattern_in_allowed_field(
    env: _Env, field: str, value: str, registered: bool
) -> None:
    overrides: dict[str, Any] = {"release_fields": _ALL_RELEASE_FIELDS}
    candidate = "cand-1"
    if registered and field == "candidate_id":
        candidate = value
    elif registered:
        overrides["cohort_id"] = value
    cohort = _cohort((candidate,), **overrides)
    verdicts, _ = _judged(env, cohort)
    raw = release_view(verdicts[candidate])
    if not registered:
        raw[field] = value  # smuggled into a whitelisted field of a genuine verdict
    with pytest.raises(PolicyViolationError, match="forbidden") as excinfo:
        _filter(env).filter_and_record_release(
            raw_zone_b_verdict=raw,
            recipient="zone_a_researcher",
            purpose="candidate report input",
        )
    assert value not in _formatted(excinfo)
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []
    blocked = _events(env.ledger_b, "ZONE_B_RELEASE_BLOCKED")
    assert len(blocked) == 1
    if not registered:
        assert value not in blocked[0]["payload_json"]


def test_release_filter_rejects_time_series_and_free_text(env: _Env) -> None:
    cohort = _cohort(release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS)
    verdicts, _ = _judged(env, cohort)
    release = _filter(env)
    series = dict(release_view(verdicts["cand-1"]), metrics_summary={"net_sharpe": [1.0, 2.0]})
    with pytest.raises(PolicyViolationError):
        release.filter_and_record_release(
            raw_zone_b_verdict=series, recipient="zone_a_researcher", purpose="x"
        )
    prose = dict(release_view(verdicts["cand-1"]), decision="price was 101.5 on Feb 2")
    with pytest.raises(PolicyViolationError):
        release.filter_and_record_release(
            raw_zone_b_verdict=prose, recipient="zone_a_researcher", purpose="x"
        )
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []


# --------------------------------------------------------------------------------------
# M2 / M3: release values come only from trusted records; errors echo nothing
# --------------------------------------------------------------------------------------


def _raw_verdict(**extra: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "cohort_id": "cohort-o2-001",
        "candidate_id": "cand-1",
        "evidence_class": "HISTORICAL_PASS",
        "decision": "ADVANCE",
        "metrics_summary": {"net_sharpe": 2.2, "trade_count": 12.0},
        "evidence_scope": {"campaign_id": "crypto_c1", "silo": "CR", "zone": "ZONE_B"},
    }
    raw.update(extra)
    return raw


def test_release_refuses_unrecorded_or_mutated_verdicts(env: _Env) -> None:
    """M2: identifiers and metrics are never taken from the request."""
    release = _filter(env)
    for fabricated in (
        _raw_verdict(candidate_id=_CANARY),
        _raw_verdict(verdict_id="zbverdict_" + "0" * 64),
        _raw_verdict(metrics_summary={"trade_count": -99999.125}),
    ):
        with pytest.raises(PolicyViolationError, match="recorded, completed") as excinfo:
            release.filter_and_record_release(
                raw_zone_b_verdict=fabricated, recipient="zone_a_researcher", purpose="x"
            )
        assert _CANARY not in _formatted(excinfo) and "99999" not in _formatted(excinfo)

    cohort = _cohort(
        ("cand-1", "cand-2"), release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS
    )
    verdicts, _ = _judged(env, cohort)
    genuine = release_view(verdicts["cand-1"])
    mutations: list[dict[str, Any]] = [
        dict(genuine, candidate_id="cand-2"),
        dict(genuine, decision="REJECT"),
        dict(genuine, evidence_class="INDEPENDENT_OOS"),
        dict(genuine, metrics_summary={"trade_count": -99999.125}),
        dict(genuine, metrics_summary={"net_sharpe": 3.0000001}),
        dict(genuine, released_at_utc="2020-01-01T00:00:00Z"),
    ]
    for mutated in mutations:
        with pytest.raises(PolicyViolationError, match="differ from the recorded verdict"):
            release.filter_and_record_release(
                raw_zone_b_verdict=mutated, recipient="zone_a_researcher", purpose="x"
            )
    # Another candidate's verdict id cannot be presented with this candidate's values.
    other = verdicts["cand-2"]
    swapped = dict(genuine, verdict_id=other.verdict_id)
    with pytest.raises(PolicyViolationError, match="differ from the recorded verdict"):
        release.filter_and_record_release(
            raw_zone_b_verdict=swapped, recipient="zone_a_researcher", purpose="x"
        )
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []
    rejections = list((env.zone_b.root / "audit" / "release_rejections").iterdir())
    assert len(rejections) == 3  # unresolved requests are audited inside Zone B
    for path in rejections:
        assert _CANARY not in path.read_text(encoding="utf-8")


def test_release_errors_never_echo_canaries(env: _Env) -> None:
    """M3: fixed messages, no exception chain, controlled rejection of malformed input."""
    cohort = _cohort(release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS)
    verdicts, _ = _judged(env, cohort)
    genuine = release_view(verdicts["cand-1"])
    release = _filter(env)
    probes: list[tuple[Any, Any]] = [
        (genuine, [_CANARY]),
        (dict(genuine, decision=[_CANARY]), None),
        (dict(genuine, metrics_summary={_CANARY: 1.0}), None),
        (dict(genuine, verdict_id=[_CANARY]), None),
        ([_CANARY], None),
        (genuine, _CANARY),
    ]
    for raw, approved in probes:
        with pytest.raises(PolicyViolationError) as excinfo:
            release.filter_and_record_release(
                raw_zone_b_verdict=raw,
                recipient="zone_a_researcher",
                purpose="x",
                approved_fields=approved,
            )
        assert excinfo.value.__cause__ is None and excinfo.value.__context__ is None
        assert _CANARY not in _formatted(excinfo)
    # A canary in a non-whitelisted part of a genuine request is simply not released.
    tainted = dict(genuine, evidence_scope={"silo": _CANARY})
    released = release.filter_and_record_release(
        raw_zone_b_verdict=tainted, recipient="zone_a_researcher", purpose="x"
    )
    assert _CANARY not in json.dumps(released)
    for event in env.ledger_b.query_events(table="events"):
        assert _CANARY not in event["payload_json"]


# --------------------------------------------------------------------------------------
# M4: the release policy can only narrow the four aggregates
# --------------------------------------------------------------------------------------


def _policy_copy(env: _Env, extra: str) -> Path:
    path = env.root / f"release_policy_{uuid.uuid4().hex[:6]}.yaml"
    path.write_text(_RELEASE_POLICY.read_text(encoding="utf-8") + extra, encoding="utf-8")
    return path


def test_release_policy_schema_and_narrowing_only(env: _Env) -> None:
    shipped = yaml.safe_load(_RELEASE_POLICY.read_text(encoding="utf-8"))
    assert set(shipped) == {"schema_version", "allowed_release_fields", "forbidden_patterns"}
    _filter(env)  # the T2_01 §4.1 schema without extensions loads as is
    widen = "metrics_summary_keys:\n  - net_sharpe\n  - wall_time_sec\n  - size\n  - " + _CANARY
    for extra in (widen + "\n", "extra_fields:\n  - wall_time_sec\n"):
        with pytest.raises(PolicyViolationError) as excinfo:
            _filter(env, _policy_copy(env, extra))
        assert _CANARY not in _formatted(excinfo)

    narrowed = _policy_copy(env, "metrics_summary_keys:\n  - net_sharpe\n")
    cohort = _cohort(release_fields=_ALL_RELEASE_FIELDS, statistics=_ALL_STATISTICS)
    _register(env, cohort, policy=narrowed)
    verdicts, _ = _judged(env, cohort)
    raw = release_view(verdicts["cand-1"])
    released = _filter(env, narrowed).filter_and_record_release(
        raw_zone_b_verdict=raw, recipient="r", purpose="p"
    )
    assert released["metrics_summary"] == {"net_sharpe": 3.0}
    # The shipped policy is not the one frozen with this cohort: its releases are refused.
    with pytest.raises(PolicyViolationError, match="frozen approval"):
        _filter(env).filter_and_record_release(raw_zone_b_verdict=raw, recipient="r", purpose="p")


# --------------------------------------------------------------------------------------
# 5. Zone B ledger isolation
# --------------------------------------------------------------------------------------


def test_zone_b_runner_denies_zone_a_ledger(env: _Env) -> None:
    sandbox = RestrictedSubprocessRunner(timeout_sec=60)
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(env.zone_b, env.vault, sandbox, env.ledger_a, zone_map=env.zone_map)
    with pytest.raises(ZoneAccessDeniedError):
        ReleaseFilter(_RELEASE_POLICY, env.ledger_a)
    with pytest.raises(ZoneAccessDeniedError):
        _judge(env).evaluate_cohort(cohort=_cohort(), sim_results={}, zone_b_ledger=env.ledger_a)
    with pytest.raises(ZoneAccessDeniedError):
        register_frozen_cohort(
            env.ledger_a,
            _cohort(),
            code_sha256={"cand-1": "a" * 64},
            approved_by="pi",
            clock=lambda: _REGISTER_AT,
        )
    assert env.ledger_a.query_events(table="events") == []

    # A second Zone B ledger file that is not this zone's configured ledger is refused too.
    stray_dir = env.zone_b.root / "stray"
    stray_dir.mkdir()
    stray = AppendOnlyLedger(stray_dir / "other_ledger.sqlite", ZoneId.ZONE_B)
    stray.initialize()
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(env.zone_b, env.vault, sandbox, stray, zone_map=env.zone_map)


# --------------------------------------------------------------------------------------
# trusted judge
# --------------------------------------------------------------------------------------


def test_judge_applies_preregistered_criteria(env: _Env) -> None:
    cohort = _cohort(("cand-pass", "cand-econ", "cand-short", "cand-sandbox"))
    results = {
        "cand-pass": _forged_result(env, cohort, "cand-pass"),
        "cand-econ": _forged_result(env, cohort, "cand-econ", net_calmar=0.5, net_sharpe=0.4),
        "cand-short": _forged_result(env, cohort, "cand-short", short_sample_warning=True),
        "cand-sandbox": _forged_result(
            env, cohort, "cand-sandbox", isolation="RESTRICTED_SUBPROCESS"
        ),
    }
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    passed = verdicts["cand-pass"]
    assert passed.decision is VerdictDecision.ADVANCE
    assert passed.evidence_status is EvidenceStatus.SUPPORTED_IN_SCOPE
    # Exposure UNKNOWN never yields independent evidence.
    assert passed.evidence_class is EvidenceClass.HISTORICAL_PASS
    assert passed.cohort_id == cohort.cohort_id
    assert lifecycle_after_zone_b_verdict(passed) is OwnLifecycleState.LIVE_PILOT_READY

    econ = verdicts["cand-econ"]
    assert (econ.evidence_status, econ.decision) == (
        EvidenceStatus.INCONCLUSIVE,
        VerdictDecision.REJECT,
    )
    assert "ECONOMIC_THRESHOLD_NOT_MET" in econ.failure_tags
    assert lifecycle_after_zone_b_verdict(econ) is OwnLifecycleState.REJECTED

    short = verdicts["cand-short"]
    assert "INSUFFICIENT_EVIDENCE" in short.failure_tags
    assert short.decision is VerdictDecision.REJECT

    sandbox = verdicts["cand-sandbox"]
    assert sandbox.execution_status is ExecutionStatus.INVALID
    assert "NON_ISOLATED_EXECUTION" in sandbox.failure_tags

    rows = env.ledger_b.query_events(table="verdicts", filters={"cohort_id": cohort.cohort_id})
    assert sorted(r["card_id"] for r in rows) == sorted(cohort.candidate_ids)
    assert {r["stage"] for r in rows} == {4}
    assert len(_events(env.ledger_b, "ZONE_B_COHORT_EVALUATED")) == 1


def test_judge_best_by_primary_endpoint_selects_one(env: _Env) -> None:
    cohort = _cohort(("cand-a", "cand-b"), selection_rule="BEST_BY_PRIMARY_ENDPOINT")
    results = {
        "cand-a": _forged_result(env, cohort, "cand-a", net_sharpe=2.0),
        "cand-b": _forged_result(env, cohort, "cand-b", net_sharpe=4.0),
    }
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    assert verdicts["cand-b"].decision is VerdictDecision.ADVANCE
    assert verdicts["cand-a"].decision is VerdictDecision.REJECT
    assert "NOT_SELECTED_BY_FROZEN_RULE" in verdicts["cand-a"].failure_tags


def test_judge_rejects_unregistered_or_missing_candidates_and_reevaluation(env: _Env) -> None:
    judge = _judge(env)
    cohort = _cohort(("cand-1", "cand-2"))
    one = _forged_result(env, cohort, "cand-1")
    two = _forged_result(env, cohort, "cand-2")
    extra = _forged_result(env, cohort, "cand-3", claim=False)
    with pytest.raises(PolicyViolationError, match="outside the frozen cohort"):
        judge.evaluate_cohort(
            cohort=cohort,
            sim_results={"cand-1": one, "cand-2": two, "cand-3": extra},
            zone_b_ledger=env.ledger_b,
        )
    with pytest.raises(PolicyViolationError, match="cand-2"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": one}, zone_b_ledger=env.ledger_b
        )
    # A contract changed after registration (criteria loosened) is refused.
    loosened = _cohort(
        ("cand-1", "cand-2"),
        criteria={
            "economic_rule": "CALMAR_OR_SHARPE",
            "min_net_calmar": 0.1,
            "min_net_sharpe": 0.1,
            "max_drawdown_abs": 0.9,
        },
    )
    with pytest.raises(PolicyViolationError, match="contract"):
        judge.evaluate_cohort(
            cohort=loosened, sim_results={"cand-1": one, "cand-2": two}, zone_b_ledger=env.ledger_b
        )
    assert env.ledger_b.query_events(table="verdicts") == []

    judge.evaluate_cohort(
        cohort=cohort, sim_results={"cand-1": one, "cand-2": two}, zone_b_ledger=env.ledger_b
    )
    with pytest.raises(PolicyViolationError, match="already evaluated"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": one, "cand-2": two}, zone_b_ledger=env.ledger_b
        )


def test_judge_rejects_tampered_or_unrecorded_results(env: _Env) -> None:
    judge = _judge(env)
    cohort = _cohort()
    genuine = _forged_result(env, cohort, "cand-1", net_sharpe=0.2, net_calmar=0.1)
    tampered = dict(genuine, metrics=dict(genuine["metrics"], net_sharpe=9.0))
    with pytest.raises(PolicyViolationError, match="does not match"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": tampered}, zone_b_ledger=env.ledger_b
        )
    unrecorded = dict(genuine, run_id="zbrun_never_recorded")
    with pytest.raises(PolicyViolationError, match="authorized attempt"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": unrecorded}, zone_b_ledger=env.ledger_b
        )
    other_code = dict(genuine, strategy_sha256="d" * 64)
    with pytest.raises(PolicyViolationError, match="registered frozen code"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": other_code}, zone_b_ledger=env.ledger_b
        )


def test_judge_refuses_evaluation_before_preregistered_time(env: _Env) -> None:
    cohort = _cohort(evaluation_at="2999-01-01T00:00:00Z")
    result = _forged_result(env, cohort, "cand-1")
    with pytest.raises(PolicyViolationError, match="evaluation_at"):
        _judge(env).evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
        )


def test_judge_rejects_out_of_domain_metrics(env: _Env) -> None:
    """M2: recorded metrics outside their domain are refused, not judged."""
    probes: list[dict[str, Any]] = [
        {"trade_count": -3.0},
        {"trade_count": 2.5},
        {"max_drawdown": 0.1},
    ]
    for index, forged in enumerate(probes):
        cohort = _cohort(cohort_id=f"cohort-domain-{index}")
        result = _forged_result(env, cohort, "cand-1", **forged)
        with pytest.raises(PolicyViolationError, match="metric"):
            _judge(env).evaluate_cohort(
                cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
            )


# --------------------------------------------------------------------------------------
# M5: unsupported statistical contracts fail closed
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"statistics": ["trade_count"]}, "statistics"),
        ({"statistics": ["net_calmar", "net_sharpe", "max_drawdown", "hit_rate"]}, "statistics"),
        ({"statistics": ["net_calmar", "net_sharpe", "net_sharpe", "max_drawdown"]}, "statistics"),
        ({"adjustment": "UNIMPLEMENTED"}, "adjustment"),
        ({"adjustment": "HOLM"}, "adjustment"),
        ({"alpha_allocation": {"cand-1": 0.05}}, "adjustment"),
        ({"sequential_procedure": "OBRIEN_FLEMING"}, "sequential"),
        ({"interim_evaluation": True}, "sequential"),
        ({"selection_rule": "whatever looks best"}, "selection_rule"),
        ({"primary_endpoint": "net_cagr"}, "primary_endpoint"),
        ({"release_fields": ["decision", "wall_time_sec"]}, "release_fields"),
        ({"evidence_scope": {"campaign_id": "crypto_c1", "silo": "CR"}}, "symbols"),
        ({"evaluation_at": "2025-02-14T00:00:00Z"}, "evaluation_at"),
        (
            {
                "criteria": {
                    "economic_rule": "CALMAR_OR_SHARPE",
                    "min_net_calmar": 2.0,
                    "min_net_sharpe": 1.0,
                    "max_drawdown_abs": 0.25,
                    "min_hit_rate": 0.6,
                }
            },
            "criteria",
        ),
    ],
)
def test_unsupported_statistical_contracts_fail_closed(
    env: _Env, overrides: dict[str, Any], match: str
) -> None:
    """M5: nothing unsupported is registered, so nothing unsupported is ever judged."""
    cohort = _cohort(**overrides)
    with pytest.raises(PolicyViolationError, match=match):
        _register(env, cohort)
    with pytest.raises(PolicyViolationError, match=match):
        runner_module.frozen_terms(cohort)
    result = _forged_result(env, cohort, "cand-1", claim=False)
    with pytest.raises(PolicyViolationError):
        _judge(env).evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
        )
    assert env.ledger_b.query_events(table="verdicts") == []


# --------------------------------------------------------------------------------------
# M1: racing or interrupted judges publish exactly once
# --------------------------------------------------------------------------------------


def test_racing_judges_publish_once(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    cohort = _cohort(("cand-1", "cand-2"))
    results = {c: _forged_result(env, cohort, c) for c in cohort.candidate_ids}
    barrier = threading.Barrier(2, timeout=30)
    original = judge_module.find_evaluation_claim

    def racing(ledger: AppendOnlyLedger, cohort_id: str) -> dict[str, Any] | None:
        found = original(ledger, cohort_id)
        barrier.wait()  # both judges pass the read check before either writes
        return found

    monkeypatch.setattr(judge_module, "find_evaluation_claim", racing)
    outcomes: list[str] = []

    def evaluate() -> None:
        try:
            _judge(env).evaluate_cohort(
                cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
            )
            outcomes.append("published")
        except PolicyViolationError:
            outcomes.append("refused")

    threads = [threading.Thread(target=evaluate) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(outcomes) == ["published", "refused"]
    rows = env.ledger_b.query_events(table="verdicts", filters={"cohort_id": cohort.cohort_id})
    assert sorted(r["card_id"] for r in rows) == ["cand-1", "cand-2"]
    assert len(_events(env.ledger_b, "ZONE_B_COHORT_EVALUATED")) == 1
    assert len(_events(env.ledger_b, "ZONE_B_COHORT_EVALUATION_CLAIM")) == 1


def test_interrupted_judge_resumes_without_duplicates(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cohort = _cohort(("cand-1", "cand-2"))
    results = {c: _forged_result(env, cohort, c) for c in cohort.candidate_ids}
    original = env.ledger_b.append_event

    def crash_on_completion(event: Any) -> str:
        if event.event_type == "ZONE_B_COHORT_EVALUATED":
            raise OSError("simulated crash before the completion event")
        return original(event)

    monkeypatch.setattr(env.ledger_b, "append_event", crash_on_completion)
    with pytest.raises(OSError, match="simulated crash"):
        _judge(env).evaluate_cohort(cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b)
    monkeypatch.undo()
    first_rows = env.ledger_b.query_events(table="verdicts")
    assert len(first_rows) == 2 and _events(env.ledger_b, "ZONE_B_COHORT_EVALUATED") == []

    env.clock.now = _RUN_AT + timedelta(hours=5)  # the resume happens later
    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    rows = env.ledger_b.query_events(table="verdicts")
    assert len(rows) == 2
    assert {r["verdict_id"] for r in rows} == {v.verdict_id for v in verdicts.values()}
    assert {v.decided_at for v in verdicts.values()} == {"2025-02-16T00:00:00.000000Z"}
    assert len(_events(env.ledger_b, "ZONE_B_COHORT_EVALUATED")) == 1
    with pytest.raises(PolicyViolationError, match="already evaluated"):
        _judge(env).evaluate_cohort(cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b)


# --------------------------------------------------------------------------------------
# M6: the position and drawdown limits are exercised at and just beyond their bounds
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("position", "status"),
    [(1.0, "VALID"), (-1.0, "VALID"), (1.0 + 1e-9, "INVALID"), (-1.0 - 1e-9, "INVALID")],
)
def test_position_limit_boundary(env: _Env, position: float, status: str) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _constant_strategy(position)})
    result = _run(_subprocess_runner(env), files, cohort, "cand-1")
    assert result["execution_status"] == status
    if status == "INVALID":  # full length and aligned: only the magnitude is wrong
        assert result["error"] == REDACTED_STRATEGY_ERROR and result["metrics"] == {}
        audit = env.zone_b.root / "audit" / "strategy_runs" / result["audit_ref"]
        assert "target_position| exceeds" in audit.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("drawdown", "decision"),
    [(-0.25, VerdictDecision.ADVANCE), (-0.2500001, VerdictDecision.REJECT)],
)
def test_drawdown_limit_boundary(env: _Env, drawdown: float, decision: VerdictDecision) -> None:
    cohort = _cohort()
    verdicts, _ = _judged(env, cohort, max_drawdown=drawdown)  # profitable on both endpoints
    verdict = verdicts["cand-1"]
    assert verdict.decision is decision
    if decision is VerdictDecision.REJECT:
        assert verdict.failure_tags == ["ECONOMIC_THRESHOLD_NOT_MET", "MAX_DRAWDOWN"]


# --------------------------------------------------------------------------------------
# B4: causality is enforced on the host
# --------------------------------------------------------------------------------------


def test_lookahead_strategy_is_quarantined(env: _Env) -> None:
    cohort = _cohort(("cand-peek", "cand-long"))
    files = _prepare(env, cohort, {"cand-peek": _LOOKAHEAD_STRATEGY, "cand-long": _LONG_STRATEGY})
    runner = _subprocess_runner(env)
    peek = _run(runner, files, cohort, "cand-peek")
    assert peek["execution_status"] == "INVALID"
    assert peek["error"] == "LOOKAHEAD_REPLAY_INCONSISTENT"
    assert peek["leakage_audit_passed"] is False and peek["metrics"] == {}
    audit = env.zone_b.root / "audit" / "strategy_runs" / peek["audit_ref"]
    assert "FAILED" in audit.read_text(encoding="utf-8")
    control = _run(runner, files, cohort, "cand-long")
    assert control["execution_status"] == "VALID" and control["leakage_audit_passed"] is True


# --------------------------------------------------------------------------------------
# B5: frozen instrument, full window coverage, post-freeze provenance
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("loader", "match"),
    [
        (lambda: _bars(symbol="ETHUSDT"), "frozen instrument"),
        (lambda: _bars().drop("symbol"), "symbol"),
        (lambda: _bars(24 * 30), "cover"),
        (lambda: _bars().slice(24), "cover"),
        (lambda: _bars().filter(pl.col("ts").dt.hour() != 7), "regular grid"),
    ],
)
def test_runner_rejects_wrong_instrument_or_partial_window(
    env: _Env, loader: Callable[[], pl.DataFrame], match: str
) -> None:
    cohort = _cohort()
    files = _prepare(env, cohort, {"cand-1": _LONG_STRATEGY})
    with pytest.raises(PolicyViolationError, match=match):
        _run(_subprocess_runner(env), files, cohort, "cand-1", loader)
    assert _events(env.ledger_b, "ZONE_B_STRATEGY_RUN") == []


def test_independent_oos_needs_post_freeze_window_and_exposure_provenance(env: _Env) -> None:
    cases: list[tuple[dict[str, Any], datetime, EvidenceClass]] = [
        ({"evidence_scope": _unexposed_scope()}, _REGISTER_AT, EvidenceClass.INDEPENDENT_OOS),
        (  # exposure claimed without naming the check that verified it
            {"evidence_scope": _unexposed_scope(exposure_check_ref=" ")},
            _REGISTER_AT,
            EvidenceClass.HISTORICAL_PASS,
        ),
        (  # frozen (and registered) only after the window ended: entirely pre-freeze data
            {
                "evidence_scope": _unexposed_scope(),
                "frozen_at": "2025-02-15T00:00:00Z",
                "evaluation_at": "2025-02-15T06:00:00Z",
            },
            datetime(2025, 2, 15, 1, tzinfo=UTC),
            EvidenceClass.HISTORICAL_PASS,
        ),
        (  # frozen in time, but registered after the window had started
            {"evidence_scope": _unexposed_scope()},
            datetime(2025, 1, 10, tzinfo=UTC),
            EvidenceClass.HISTORICAL_PASS,
        ),
        (
            {"evidence_scope": _unexposed_scope(window_exposed_before_evaluation=0)},
            _REGISTER_AT,
            EvidenceClass.HISTORICAL_PASS,
        ),
    ]
    for index, (overrides, registered_at, expected) in enumerate(cases):
        cohort = _cohort(cohort_id=f"cohort-scope-{index}", **overrides)
        _register(env, cohort, at=registered_at)
        verdicts, _ = _judged(env, cohort)
        assert verdicts["cand-1"].evidence_class is expected, index


# --------------------------------------------------------------------------------------
# Docker Tier A isolation (the production path)
# --------------------------------------------------------------------------------------


def _leftover_containers() -> list[str]:
    found: list[str] = []
    for flt in ("label=quant-os.sandbox=tier-a", "name=quant-os-"):
        proc = subprocess.run(
            ["docker", "ps", "-aq", "--filter", flt], capture_output=True, check=True
        )
        found += proc.stdout.decode("utf-8").split()
    return found


@pytest.fixture(scope="module")
def docker_tier_a() -> Iterator[Callable[[_Env], ZoneBTrustedRunner]]:
    info = subprocess.run(["docker", "info"], capture_output=True, check=False)
    if info.returncode != 0:
        pytest.fail("Docker daemon unavailable: T2_01 requires Docker (requires_docker: true)")
    DockerTierARunner(SandboxConfig(timeout_sec=120)).build_image_if_needed(_SANDBOX_DIR)

    def make(env: _Env) -> ZoneBTrustedRunner:
        tier_a = DockerTierARunner(SandboxConfig(timeout_sec=120), zone_map=env.zone_map)
        return ZoneBTrustedRunner(env.zone_b, env.vault, tier_a, env.ledger_b, clock=env.clock)

    yield make
    assert _leftover_containers() == []


@pytest.mark.docker
def test_docker_strategy_exception_redacted(
    env: _Env, docker_tier_a: Callable[[_Env], ZoneBTrustedRunner]
) -> None:
    result = _assert_leak_redacted(env, docker_tier_a(env))
    assert result["isolation"] == "DOCKER_TIER_A"


@pytest.mark.docker
def test_docker_end_to_end_private_causal_run_judge_release(
    env: _Env,
    docker_tier_a: Callable[[_Env], ZoneBTrustedRunner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B1 + B3 + B4 on the production path: Zone-B-only staging, causal replay, release."""
    seen, zone_a_temp = _watch_staging(env, monkeypatch)
    runner = docker_tier_a(env)
    cohort = _cohort(("cand-long", "cand-short", "cand-peek"), evidence_scope=_unexposed_scope())
    files = _prepare(
        env,
        cohort,
        {
            "cand-long": _LONG_STRATEGY,
            "cand-short": _SHORT_STRATEGY,
            "cand-peek": _LOOKAHEAD_STRATEGY,
        },
    )
    bars = _bars()
    results = {c: _run(runner, files, cohort, c, lambda: bars) for c in cohort.candidate_ids}
    long_result = results["cand-long"]
    assert long_result["isolation"] == "DOCKER_TIER_A"
    assert long_result["execution_status"] == "VALID"
    nav = _expected_nav(bars["close"].to_numpy(), np.ones(bars.height))
    assert long_result["metrics"]["total_return"] == pytest.approx(nav[-1] - 1.0, rel=1e-12)
    assert results["cand-peek"]["error"] == "LOOKAHEAD_REPLAY_INCONSISTENT"
    assert len(seen) == 3 * (1 + 1 + 2 * 3)  # main + fresh full run + 3 prefixes + 3 futures
    _assert_nothing_left(env, zone_a_temp)

    verdicts = _judge(env).evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    assert verdicts["cand-long"].decision is VerdictDecision.ADVANCE
    assert verdicts["cand-long"].evidence_class is EvidenceClass.INDEPENDENT_OOS
    assert verdicts["cand-short"].decision is VerdictDecision.REJECT
    assert "ECONOMIC_THRESHOLD_NOT_MET" in verdicts["cand-short"].failure_tags
    peek = verdicts["cand-peek"]
    assert peek.execution_status is ExecutionStatus.INVALID and peek.decision is None
    assert "LOOKAHEAD" in peek.failure_tags
    assert lifecycle_after_zone_b_verdict(peek) is OwnLifecycleState.INVALID

    released = _filter(env).filter_and_record_release(
        raw_zone_b_verdict=release_view(verdicts["cand-long"]),
        recipient="zone_a_researcher",
        purpose="candidate report input",
    )
    # Exactly the frozen release_fields: no metrics and no release time.
    assert released == {
        "cohort_id": "cohort-o2-001",
        "candidate_id": "cand-long",
        "evidence_class": "INDEPENDENT_OOS",
        "decision": "ADVANCE",
    }
