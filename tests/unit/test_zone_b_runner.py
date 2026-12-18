"""T2_01: Zone B 4-layer trust boundary (Strategy Code / Trusted Runner / Judge / Release Filter).

Every test works on an isolated zone layout (``load_zone_config(..., override_root=...)``)
under a neutral temporary directory: pytest's per-test directory names would embed
``zone_a``/``zone_b`` tokens from the test name, which the ledger refuses as a zone mismatch.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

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
from core.schemas import CohortContract
from core.zones import ZonePaths, load_zone_config
from evaluation.sandbox.docker_runner import DockerTierARunner, SandboxConfig
from evaluation.zone_b import (
    REDACTED_STRATEGY_ERROR,
    CodeHashMismatchError,
    ReleaseFilter,
    RestrictedSubprocessRunner,
    ZoneBTrustedJudge,
    ZoneBTrustedRunner,
    lifecycle_after_zone_b_verdict,
    release_view,
)
from evaluation.zone_b import trusted_runner as runner_module
from registry.ledger import AppendOnlyLedger

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ZONES_YAML = _REPO_ROOT / "policies" / "zones.yaml"
_RELEASE_POLICY = _REPO_ROOT / "policies" / "release_policy.yaml"
_SANDBOX_DIR = _REPO_ROOT / "evaluation" / "sandbox"
_HOUR_MS = 3_600_000
_START = datetime(2025, 1, 1, tzinfo=UTC)
_N_BARS = 24 * 45  # 45 days of hourly bars: long enough to avoid the short-sample warning
_SECRET_INDEX = 5
_SECRET_PRICE = 99999.0
_ROUND_TRIP_ONE_WAY_RATE = (5.0 + 1.0 * 1.0) / 10_000.0  # robust_1: 5bp fee + 1 tick (tick_bp=1)


# --------------------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Env:
    root: Path
    zone_map: dict[ZoneId, ZonePaths]
    zone_b: ZonePaths
    vault: Path
    ledger_b: AppendOnlyLedger
    ledger_a: AppendOnlyLedger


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
    n: int = _N_BARS, *, drift: float = 0.0005, seed: int = 11, secret: bool = False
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
            "symbol": ["BTCUSDT"] * n,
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
        "evaluation_at": "2025-04-01T00:00:00Z",
        "evaluation_window": {
            "start_utc": "2025-01-01T00:00:00Z",
            "end_utc": "2025-03-31T23:59:59Z",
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


def _write_strategy(directory: Path, source: str) -> tuple[Path, str]:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"strategy_{uuid.uuid4().hex[:8]}.py"
    path.write_text(source, encoding="utf-8")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _subprocess_runner(env: _Env) -> ZoneBTrustedRunner:
    return ZoneBTrustedRunner(
        env.zone_b, env.vault, RestrictedSubprocessRunner(timeout_sec=120), env.ledger_b
    )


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
    isolation: str = "DOCKER_TIER_A",
    execution_status: str = "VALID",
    short_sample_warning: bool = False,
) -> dict[str, Any]:
    """A simulation result recorded exactly as the trusted runner records one."""
    valid = execution_status == "VALID"
    result: dict[str, Any] = {
        "run_id": f"zbrun_{uuid.uuid4().hex}",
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
        "cost_model": "perp:stress/robust_1",
        "period_start": "2025-01-01",
        "period_end": "2025-02-14",
        "metrics": (
            {
                "net_calmar": net_calmar,
                "net_sharpe": net_sharpe,
                "max_drawdown": max_drawdown,
                "trade_count": 3.0,
                "net_cagr": 0.4,
                "total_return": 0.05,
                "pessimistic_cost_ratio": 0.0018,
                "zero_fee_info_ratio": 0.0003,
            }
            if valid
            else {}
        ),
        "short_sample_warning": short_sample_warning if valid else None,
        "audit_ref": "forged.json",
    }
    env.ledger_b.append_event(runner_module._simulation_event(result))
    return result


# --------------------------------------------------------------------------------------
# 1. frozen code hash
# --------------------------------------------------------------------------------------


def test_frozen_code_hash_mismatch_rejected(env: _Env) -> None:
    strategy, frozen = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    runner = _subprocess_runner(env)
    runner.verify_frozen_code_hash(strategy, frozen)  # unchanged: accepted

    raw = bytearray(strategy.read_bytes())
    raw[-2] = ord("#") if raw[-2] != ord("#") else ord(" ")  # one byte changed
    strategy.write_bytes(bytes(raw))

    with pytest.raises(CodeHashMismatchError):
        runner.verify_frozen_code_hash(strategy, frozen)
    assert issubclass(CodeHashMismatchError, PolicyViolationError)

    loaded: list[int] = []

    def loader() -> pl.DataFrame:
        loaded.append(1)
        return _bars()

    with pytest.raises(CodeHashMismatchError):
        runner.run_isolated_strategy(
            strategy_file=strategy,
            expected_sha256=frozen,
            cohort_contract=_cohort(),
            oos_bars_loader=loader,
        )
    assert loaded == []  # OOS data is never loaded for unapproved code
    assert _events(env.ledger_b, "ZONE_B_STRATEGY_RUN") == []


@pytest.mark.parametrize("bad", ["", "abc", "G" * 64, "A" * 64])
def test_frozen_hash_must_be_lowercase_sha256(env: _Env, bad: str) -> None:
    strategy, _ = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    with pytest.raises(PolicyViolationError):
        _subprocess_runner(env).verify_frozen_code_hash(strategy, bad)


# --------------------------------------------------------------------------------------
# 2. exception / log side channel
# --------------------------------------------------------------------------------------


def _assert_leak_redacted(env: _Env, runner: ZoneBTrustedRunner) -> dict[str, Any]:
    strategy, frozen = _write_strategy(env.root / "frozen", _LEAK_STRATEGY)
    result = runner.run_isolated_strategy(
        strategy_file=strategy,
        expected_sha256=frozen,
        cohort_contract=_cohort(),
        oos_bars_loader=lambda: _bars(secret=True),
    )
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
    assert "SECRET_PRICE_IS_99999" in audit.read_text(encoding="utf-8")

    events = _events(env.ledger_b, "ZONE_B_STRATEGY_RUN")
    assert len(events) == 1
    assert "99999" not in events[0]["payload_json"]
    assert "SECRET_PRICE" not in events[0]["payload_json"]

    # Nor does anything survive judgement and release.
    verdicts = ZoneBTrustedJudge().evaluate_cohort(
        cohort=_cohort(), sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
    )
    verdict = verdicts["cand-1"]
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert lifecycle_after_zone_b_verdict(verdict) is OwnLifecycleState.INVALID
    released = ReleaseFilter(_RELEASE_POLICY, env.ledger_b).filter_and_record_release(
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
    strategy, frozen = _write_strategy(env.root / "frozen", _BAD_OUTPUT_STRATEGY)
    result = _subprocess_runner(env).run_isolated_strategy(
        strategy_file=strategy,
        expected_sha256=frozen,
        cohort_contract=_cohort(),
        oos_bars_loader=lambda: _bars(secret=True),
    )
    assert result["execution_status"] == "INVALID"
    assert result["error"] == REDACTED_STRATEGY_ERROR
    assert "99999" not in json.dumps(result)


# --------------------------------------------------------------------------------------
# trusted simulation runner (host-side accounting)
# --------------------------------------------------------------------------------------


def _assert_host_accounting(env: _Env, runner: ZoneBTrustedRunner) -> dict[str, Any]:
    strategy, frozen = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    bars = _bars()
    result = runner.run_isolated_strategy(
        strategy_file=strategy,
        expected_sha256=frozen,
        cohort_contract=_cohort(),
        oos_bars_loader=lambda: bars,
    )
    assert result["execution_status"] == "VALID", result
    assert result["error"] is None
    assert result["strategy_sha256"] == frozen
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
    strategy, frozen = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    cohort = _cohort(
        evaluation_window={"start_utc": "2025-01-02T00:00:00Z", "end_utc": "2025-03-31T00:00:00Z"}
    )
    with pytest.raises(PolicyViolationError, match="evaluation_window"):
        _subprocess_runner(env).run_isolated_strategy(
            strategy_file=strategy,
            expected_sha256=frozen,
            cohort_contract=cohort,
            oos_bars_loader=_bars,
        )


def test_runner_requires_candidate_in_cohort_and_primary_cost(env: _Env) -> None:
    strategy, frozen = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    runner = _subprocess_runner(env)
    two = _cohort(("cand-1", "cand-2"))
    with pytest.raises(PolicyViolationError, match="candidate_id"):
        runner.run_isolated_strategy(
            strategy_file=strategy,
            expected_sha256=frozen,
            cohort_contract=two,
            oos_bars_loader=_bars,
        )
    with pytest.raises(PolicyViolationError, match="candidate_id"):
        runner.run_isolated_strategy(
            strategy_file=strategy,
            expected_sha256=frozen,
            cohort_contract=two,
            oos_bars_loader=_bars,
            candidate_id="cand-9",
        )
    zero_fee = _cohort(cost_basis={"cost_model": "perp:base/base", "tick_bp": 1.0})
    with pytest.raises(PolicyViolationError, match="perp:stress/robust_1"):
        runner.run_isolated_strategy(
            strategy_file=strategy,
            expected_sha256=frozen,
            cohort_contract=zero_fee,
            oos_bars_loader=_bars,
        )


def test_runner_vault_root_must_be_zone_b_vault(env: _Env) -> None:
    outside = env.root / "elsewhere"
    outside.mkdir()
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(
            env.zone_b, outside, RestrictedSubprocessRunner(timeout_sec=60), env.ledger_b
        )
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(
            env.zone_map[ZoneId.ZONE_A],
            env.vault,
            RestrictedSubprocessRunner(timeout_sec=60),
            env.ledger_b,
        )


# --------------------------------------------------------------------------------------
# 3-4. release filter
# --------------------------------------------------------------------------------------


def _raw_verdict(**extra: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "cohort_id": "cohort-o2-001",
        "candidate_id": "cand-1",
        "evidence_class": "HISTORICAL_PASS",
        "decision": "ADVANCE",
        "metrics_summary": {
            "net_calmar": 3.1,
            "net_sharpe": 2.2,
            "max_drawdown": -0.07,
            "trade_count": 12.0,
            "net_cagr": 0.51,  # not pre-registered for release
        },
        "evidence_scope": {"campaign_id": "crypto_c1", "silo": "CR", "zone": "ZONE_B"},
        "raw_trades": [{"ts": 1, "px": 101.5}],
        "oos_bars": [[1, 100.0], [2, 101.0]],
        "internal_debug": "Traceback (most recent call last): sealed raw_bars",
        "failure_tags": [],
    }
    raw.update(extra)
    return raw


def test_release_filter_strips_unapproved_fields_and_records_release_event(env: _Env) -> None:
    release = ReleaseFilter(_RELEASE_POLICY, env.ledger_b)
    released = release.filter_and_record_release(
        raw_zone_b_verdict=_raw_verdict(),
        recipient="zone_a_researcher",
        purpose="candidate report input",
    )
    assert set(released) == {
        "cohort_id",
        "candidate_id",
        "evidence_class",
        "decision",
        "metrics_summary",
        "released_at_utc",
    }
    for stripped in ("raw_trades", "oos_bars", "internal_debug", "evidence_scope", "failure_tags"):
        assert stripped not in released
    assert released["metrics_summary"] == {
        "net_calmar": 3.1,
        "net_sharpe": 2.2,
        "max_drawdown": -0.07,
        "trade_count": 12.0,
    }
    datetime.fromisoformat(released["released_at_utc"])

    events = _events(env.ledger_b, "ZONE_B_RELEASE")
    assert len(events) == 1
    payload = json.loads(events[0]["payload_json"])
    assert payload["recipient"] == "zone_a_researcher"
    assert payload["purpose"] == "candidate report input"
    assert payload["cohort_id"] == "cohort-o2-001"
    assert payload["timestamp"] == released["released_at_utc"]
    assert payload["actor"]
    assert sorted(payload["fields"]) == sorted(released)
    assert events[0]["zone"] == "ZONE_B"
    assert "Traceback" not in events[0]["payload_json"]


def test_release_filter_narrows_to_approved_fields(env: _Env) -> None:
    release = ReleaseFilter(_RELEASE_POLICY, env.ledger_b)
    released = release.filter_and_record_release(
        raw_zone_b_verdict=_raw_verdict(),
        recipient="zone_a_researcher",
        purpose="decision only",
        approved_fields=["cohort_id", "decision"],
    )
    assert set(released) == {"cohort_id", "decision", "released_at_utc"}
    with pytest.raises(PolicyViolationError, match="raw_trades"):
        release.filter_and_record_release(
            raw_zone_b_verdict=_raw_verdict(),
            recipient="zone_a_researcher",
            purpose="widen",
            approved_fields=["cohort_id", "raw_trades"],
        )
    assert len(_events(env.ledger_b, "ZONE_B_RELEASE")) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("candidate_id", "cand-sealed-7"),
        ("decision", "ADVANCE Traceback (most recent call last)"),
        ("cohort_id", "G:\\QuantResearch_ZoneB_Vault\\btc"),
        ("evidence_class", "see STDERR"),
    ],
)
def test_release_filter_rejects_forbidden_pattern_in_allowed_field(
    env: _Env, field: str, value: str
) -> None:
    release = ReleaseFilter(_RELEASE_POLICY, env.ledger_b)
    with pytest.raises(PolicyViolationError, match="forbidden") as excinfo:
        release.filter_and_record_release(
            raw_zone_b_verdict=_raw_verdict(**{field: value}),
            recipient="zone_a_researcher",
            purpose="candidate report input",
        )
    assert value not in str(excinfo.value)
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []
    blocked = _events(env.ledger_b, "ZONE_B_RELEASE_BLOCKED")
    assert len(blocked) == 1
    assert value not in blocked[0]["payload_json"]


def test_release_filter_rejects_time_series_and_free_text(env: _Env) -> None:
    release = ReleaseFilter(_RELEASE_POLICY, env.ledger_b)
    series = _raw_verdict(metrics_summary={"net_sharpe": [1.0, 2.0, 3.0]})
    with pytest.raises(PolicyViolationError):
        release.filter_and_record_release(
            raw_zone_b_verdict=series, recipient="zone_a_researcher", purpose="x"
        )
    prose = _raw_verdict(decision="price was 101.5 on Feb 2")
    with pytest.raises(PolicyViolationError):
        release.filter_and_record_release(
            raw_zone_b_verdict=prose, recipient="zone_a_researcher", purpose="x"
        )
    assert _events(env.ledger_b, "ZONE_B_RELEASE") == []


# --------------------------------------------------------------------------------------
# 5. Zone B ledger isolation
# --------------------------------------------------------------------------------------


def test_zone_b_runner_denies_zone_a_ledger(env: _Env) -> None:
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(
            env.zone_b, env.vault, RestrictedSubprocessRunner(timeout_sec=60), env.ledger_a
        )
    with pytest.raises(ZoneAccessDeniedError):
        ReleaseFilter(_RELEASE_POLICY, env.ledger_a)
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedJudge().evaluate_cohort(
            cohort=_cohort(), sim_results={}, zone_b_ledger=env.ledger_a
        )
    assert env.ledger_a.query_events(table="events") == []

    # A second Zone B ledger file that is not this zone's configured ledger is refused too.
    stray_dir = env.zone_b.root / "stray"
    stray_dir.mkdir()
    stray = AppendOnlyLedger(stray_dir / "other_ledger.sqlite", ZoneId.ZONE_B)
    stray.initialize()
    with pytest.raises(ZoneAccessDeniedError):
        ZoneBTrustedRunner(env.zone_b, env.vault, RestrictedSubprocessRunner(timeout_sec=60), stray)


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
    verdicts = ZoneBTrustedJudge().evaluate_cohort(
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


def test_judge_independent_oos_only_when_window_unexposed(env: _Env) -> None:
    scope = {
        "campaign_id": "crypto_c1",
        "silo": "CR",
        "window_exposed_before_evaluation": False,
    }
    cohort = _cohort(evidence_scope=scope)
    verdicts = ZoneBTrustedJudge().evaluate_cohort(
        cohort=cohort,
        sim_results={"cand-1": _forged_result(env, cohort, "cand-1")},
        zone_b_ledger=env.ledger_b,
    )
    assert verdicts["cand-1"].evidence_class is EvidenceClass.INDEPENDENT_OOS


def test_judge_best_by_primary_endpoint_selects_one(env: _Env) -> None:
    cohort = _cohort(("cand-a", "cand-b"), selection_rule="BEST_BY_PRIMARY_ENDPOINT")
    results = {
        "cand-a": _forged_result(env, cohort, "cand-a", net_sharpe=2.0),
        "cand-b": _forged_result(env, cohort, "cand-b", net_sharpe=4.0),
    }
    verdicts = ZoneBTrustedJudge().evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    assert verdicts["cand-b"].decision is VerdictDecision.ADVANCE
    assert verdicts["cand-a"].decision is VerdictDecision.REJECT
    assert "NOT_SELECTED_BY_FROZEN_RULE" in verdicts["cand-a"].failure_tags


def test_judge_rejects_unregistered_or_missing_candidates_and_reevaluation(env: _Env) -> None:
    judge = ZoneBTrustedJudge()
    cohort = _cohort(("cand-1", "cand-2"))
    one = _forged_result(env, cohort, "cand-1")
    two = _forged_result(env, cohort, "cand-2")
    extra = _forged_result(env, cohort, "cand-3")
    with pytest.raises(PolicyViolationError, match="cand-3"):
        judge.evaluate_cohort(
            cohort=cohort,
            sim_results={"cand-1": one, "cand-2": two, "cand-3": extra},
            zone_b_ledger=env.ledger_b,
        )
    with pytest.raises(PolicyViolationError, match="cand-2"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": one}, zone_b_ledger=env.ledger_b
        )
    # A contract changed after the runs (criteria loosened) is refused.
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
    judge = ZoneBTrustedJudge()
    cohort = _cohort()
    genuine = _forged_result(env, cohort, "cand-1", net_sharpe=0.2, net_calmar=0.1)
    tampered = dict(genuine, metrics=dict(genuine["metrics"], net_sharpe=9.0))
    with pytest.raises(PolicyViolationError, match="does not match"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": tampered}, zone_b_ledger=env.ledger_b
        )
    unrecorded = dict(genuine, run_id="zbrun_never_recorded")
    with pytest.raises(PolicyViolationError, match="no recorded"):
        judge.evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": unrecorded}, zone_b_ledger=env.ledger_b
        )


def test_judge_refuses_evaluation_before_preregistered_time(env: _Env) -> None:
    cohort = _cohort(evaluation_at="2999-01-01T00:00:00Z")
    result = _forged_result(env, cohort, "cand-1")
    with pytest.raises(PolicyViolationError, match="evaluation_at"):
        ZoneBTrustedJudge().evaluate_cohort(
            cohort=cohort, sim_results={"cand-1": result}, zone_b_ledger=env.ledger_b
        )


def test_judge_rejects_unknown_rules_and_criteria(env: _Env) -> None:
    judge = ZoneBTrustedJudge()
    odd_rule = _cohort(selection_rule="whatever looks best")
    with pytest.raises(PolicyViolationError, match="selection_rule"):
        judge.evaluate_cohort(
            cohort=odd_rule,
            sim_results={"cand-1": _forged_result(env, odd_rule, "cand-1")},
            zone_b_ledger=env.ledger_b,
        )
    extra_criterion = _cohort(
        criteria={
            "economic_rule": "CALMAR_OR_SHARPE",
            "min_net_calmar": 2.0,
            "min_net_sharpe": 1.0,
            "max_drawdown_abs": 0.25,
            "min_hit_rate": 0.6,
        }
    )
    with pytest.raises(PolicyViolationError, match="criteria"):
        judge.evaluate_cohort(
            cohort=extra_criterion,
            sim_results={"cand-1": _forged_result(env, extra_criterion, "cand-1")},
            zone_b_ledger=env.ledger_b,
        )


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
def docker_tier_a() -> Iterator[Callable[[_Env], DockerTierARunner]]:
    info = subprocess.run(["docker", "info"], capture_output=True, check=False)
    if info.returncode != 0:
        pytest.fail("Docker daemon unavailable: T2_01 requires Docker (requires_docker: true)")
    DockerTierARunner(SandboxConfig(timeout_sec=120)).build_image_if_needed(_SANDBOX_DIR)

    def make(env: _Env) -> DockerTierARunner:
        return DockerTierARunner(SandboxConfig(timeout_sec=120), zone_map=env.zone_map)

    yield make
    assert _leftover_containers() == []


@pytest.mark.docker
def test_docker_strategy_exception_redacted(
    env: _Env, docker_tier_a: Callable[[_Env], DockerTierARunner]
) -> None:
    runner = ZoneBTrustedRunner(env.zone_b, env.vault, docker_tier_a(env), env.ledger_b)
    result = _assert_leak_redacted(env, runner)
    assert result["isolation"] == "DOCKER_TIER_A"


@pytest.mark.docker
def test_docker_end_to_end_run_judge_release(
    env: _Env, docker_tier_a: Callable[[_Env], DockerTierARunner]
) -> None:
    runner = ZoneBTrustedRunner(env.zone_b, env.vault, docker_tier_a(env), env.ledger_b)
    long_result = _assert_host_accounting(env, runner)
    assert long_result["isolation"] == "DOCKER_TIER_A"

    cohort = _cohort(("cand-long", "cand-short"))
    long_strategy, long_hash = _write_strategy(env.root / "frozen", _LONG_STRATEGY)
    short_strategy, short_hash = _write_strategy(env.root / "frozen", _SHORT_STRATEGY)
    results = {
        "cand-long": runner.run_isolated_strategy(
            strategy_file=long_strategy,
            expected_sha256=long_hash,
            cohort_contract=cohort,
            oos_bars_loader=_bars,
            candidate_id="cand-long",
        ),
        "cand-short": runner.run_isolated_strategy(
            strategy_file=short_strategy,
            expected_sha256=short_hash,
            cohort_contract=cohort,
            oos_bars_loader=_bars,
            candidate_id="cand-short",
        ),
    }
    verdicts = ZoneBTrustedJudge().evaluate_cohort(
        cohort=cohort, sim_results=results, zone_b_ledger=env.ledger_b
    )
    assert verdicts["cand-long"].decision is VerdictDecision.ADVANCE
    assert verdicts["cand-short"].decision is VerdictDecision.REJECT
    assert "ECONOMIC_THRESHOLD_NOT_MET" in verdicts["cand-short"].failure_tags

    release = ReleaseFilter(_RELEASE_POLICY, env.ledger_b)
    released = release.filter_and_record_release(
        raw_zone_b_verdict=release_view(verdicts["cand-long"]),
        recipient="zone_a_researcher",
        purpose="candidate report input",
    )
    assert released["candidate_id"] == "cand-long"
    assert released["decision"] == "ADVANCE"
    assert set(released["metrics_summary"]) == {
        "net_calmar",
        "net_sharpe",
        "max_drawdown",
        "trade_count",
    }
    assert "99999" not in json.dumps(released)
