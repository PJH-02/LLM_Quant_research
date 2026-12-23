"""W2-UNIFIED-SIM: one execution/accounting simulator for Zone A (IS) and Zone B (OOS).

The same frozen ``compute_forecast`` strategy is accounted for directly through
``evaluation.simulator.simulate_target_positions`` (the Zone A path) and through
``ZoneBTrustedRunner`` (sandboxed strategy, host-side accounting). The Zone B simulation is
captured by wrapping the runner's simulator reference, so every dimension (signal, fills
and trade count, positions, funding, cost, NAV, drawdown, turnover, metrics) is compared,
not only the released metrics.

Every test works on an isolated zone layout under a neutral temporary directory (see
``tests/unit/test_zone_b_runner.py`` for why test-named directories are avoided).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest
import yaml
from polars.testing import assert_frame_equal

from core.contracts import ZoneId
from core.exceptions import PolicyViolationError
from core.schemas import CohortContract
from core.zones import ZonePaths, load_zone_config
from evaluation.simulator import (
    SimulationResult,
    gross_leverage_exceeds,
    simulate_target_positions,
    validate_funding,
)
from evaluation.zone_b import RestrictedSubprocessRunner, ZoneBTrustedRunner, register_frozen_cohort
from evaluation.zone_b import trusted_runner as runner_module
from registry.ledger import AppendOnlyLedger

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ZONES_YAML = _REPO_ROOT / "policies" / "zones.yaml"
_RELEASE_POLICY = _REPO_ROOT / "policies" / "release_policy.yaml"
_FACTSHEET: dict[str, Any] = yaml.safe_load(
    runner_module._DEFAULT_FACTSHEET.read_text(encoding="utf-8")
)
_HOUR_MS = 3_600_000
_START = datetime(2025, 1, 1, tzinfo=UTC)
_N_BARS = 24 * 10  # hourly bars covering 2025-01-01T00:00Z..2025-01-10T23:00Z
_REGISTER_AT = datetime(2024, 12, 31, 12, tzinfo=UTC)
_RUN_AT = datetime(2025, 1, 12, tzinfo=UTC)
_ATOL = 1e-12
_TICK_BP = 1.0
_RATE = (5.0 + _TICK_BP * 1.0) / 10_000.0  # robust_1: 5bp fee + 1 tick
_PARITY_METRICS = (
    "net_calmar",
    "net_sharpe",
    "max_drawdown",
    "trade_count",
    "net_cagr",
    "total_return",
    "pessimistic_cost_ratio",
    "zero_fee_info_ratio",
    "c_star_one_way_bp",
    "cost_margin",
)

# A1: causal 12-bar momentum, long 1.0 on a rise and short 0.5 on a fall.
_A1_STRATEGY = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    momentum = pl.col("close") / pl.col("close").shift(12) - 1.0
    return bars.select(
        "ts",
        pl.when(momentum > 0.0)
        .then(1.0)
        .when(momentum < 0.0)
        .then(-0.5)
        .otherwise(0.0)
        .alias("target_position"),
    )
"""

# A3: cross-sectional rank spread on causal 12-bar momentum: long the leader 0.5, short the
# laggard 0.5 (gross 1.0, zero net exposure), flat while momentum is undefined.
_A3_STRATEGY = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    momentum = pl.col("close") / pl.col("close").shift(12).over("symbol") - 1.0
    ranked = bars.with_columns(momentum.alias("momentum")).with_columns(
        pl.col("momentum").rank("ordinal").over("ts").alias("rank"),
        pl.col("momentum").count().over("ts").alias("width"),
    )
    return ranked.select(
        "ts",
        "symbol",
        pl.when(pl.col("momentum").is_null())
        .then(0.0)
        .when(pl.col("rank") == pl.col("width"))
        .then(0.5)
        .when(pl.col("rank") == 1)
        .then(-0.5)
        .otherwise(0.0)
        .alias("target_position"),
    )
"""


# --------------------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------------------


@dataclass
class _Env:
    root: Path
    zone_map: dict[ZoneId, ZonePaths]
    zone_b: ZonePaths
    vault: Path
    ledger_b: AppendOnlyLedger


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
    return _Env(root, zone_map, zone_b, zone_b.sealed_vault, ledger_b)


def _ts_ms(n: int = _N_BARS) -> np.ndarray:
    return int(_START.timestamp() * 1000) + _HOUR_MS * np.arange(n, dtype=np.int64)


def _panel_bars(symbols: Sequence[str], *, n: int = _N_BARS, seed: int = 3) -> pl.DataFrame:
    """Symbol-major bars (each symbol's rows in time order) plus a column outside the view."""
    frames = []
    for k, symbol in enumerate(symbols):
        rng = np.random.default_rng(seed + 17 * k)
        close = 100.0 * (k + 1) * np.exp(np.cumsum(rng.normal(0.0002 * (k - 1), 0.004, n)))
        open_ = np.concatenate([[close[0]], close[:-1]])
        frames.append(
            pl.DataFrame(
                {
                    "ts": pl.Series(_ts_ms(n)).cast(pl.Datetime("ms", "UTC")),
                    "symbol": [symbol] * n,
                    "open": open_,
                    "high": np.maximum(open_, close) * 1.001,
                    "low": np.minimum(open_, close) * 0.999,
                    "close": close,
                    "volume": rng.uniform(1.0, 50.0, n),
                    "vault_row_note": [f"vault-row-{i}" for i in range(n)],
                }
            )
        )
    return pl.concat(frames)


def _cohort(symbols: Sequence[str], cohort_id: str, **scope: Any) -> CohortContract:
    return CohortContract.model_validate(
        {
            "cohort_id": cohort_id,
            "evidence_scope": {
                "campaign_id": "crypto_c1",
                "silo": "CR",
                "market": "binance_usdm_perp",
                "symbols": list(symbols),
                "window_exposed_before_evaluation": "UNKNOWN",
                **scope,
            },
            "candidate_ids": ["cand-1"],
            "selection_rule": "ALL_MEETING_CRITERIA",
            "evaluation_at": "2025-01-11T00:00:00Z",
            "evaluation_window": {
                "start_utc": "2025-01-01T00:00:00Z",
                "end_utc": "2025-01-10T23:59:59Z",
            },
            "purpose": "W2 unified simulator parity",
            "cost_basis": {"cost_model": "perp:stress/robust_1", "tick_bp": _TICK_BP},
            "statistics": ["net_calmar", "net_sharpe", "max_drawdown"],
            "criteria": {
                "economic_rule": "CALMAR_OR_SHARPE",
                "min_net_calmar": 2.0,
                "min_net_sharpe": 1.0,
                "max_drawdown_abs": 0.25,
            },
            "primary_endpoint": "net_sharpe",
            "test_count": 1,
            "adjustment": "NONE",
            "release_fields": ["cohort_id", "candidate_id", "evidence_class", "decision"],
            "reporting_rule": "report every candidate verdict",
            "frozen_at": "2024-12-31T00:00:00Z",
        }
    )


def _zone_a(
    source: str,
    bars: pl.DataFrame,
    symbols: Sequence[str],
    *,
    funding: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, SimulationResult]:
    """Zone A: run the strategy in-process on the approved columns and simulate directly."""
    namespace: dict[str, Any] = {}
    exec(compile(source, "<frozen strategy>", "exec"), namespace)  # noqa: S102 - test fixture
    view = bars.select([c for c in runner_module.APPROVED_VIEW_COLUMNS if c in bars.columns])
    signals = namespace["compute_forecast"](view)
    if "symbol" not in signals.columns:
        signals = signals.with_columns(pl.lit(symbols[0]).alias("symbol"))
    signals = signals.select("ts", "symbol", "target_position")
    result = simulate_target_positions(
        view.select("ts", "symbol", "close"),
        signals,
        factsheet=_FACTSHEET,
        tick_bp_by_symbol=_TICK_BP,
        funding=funding,
    )
    return signals, result


@dataclass
class _ZoneBRun:
    result: dict[str, Any]
    signals: pl.DataFrame
    simulation: SimulationResult
    kwargs: dict[str, Any]


def _registered_strategy(
    env: _Env, source: str, symbols: Sequence[str], cohort: CohortContract | None = None
) -> tuple[CohortContract, Path, str]:
    """Write frozen strategy code and register a fresh cohort with its digest."""
    if cohort is None:
        cohort = _cohort(symbols, f"cohort-sim-{uuid.uuid4().hex[:8]}")
    directory = env.root / "frozen"
    directory.mkdir(exist_ok=True)
    path = directory / f"strategy_{uuid.uuid4().hex[:8]}.py"
    path.write_text(source, encoding="utf-8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    register_frozen_cohort(
        env.ledger_b,
        cohort,
        code_sha256={"cand-1": sha},
        approved_by="pi-approval-desk",
        release_policy_path=_RELEASE_POLICY,
        clock=lambda: _REGISTER_AT,
    )
    return cohort, path, sha


def _runner(env: _Env) -> ZoneBTrustedRunner:
    return ZoneBTrustedRunner(
        env.zone_b,
        env.vault,
        RestrictedSubprocessRunner(timeout_sec=120),
        env.ledger_b,
        zone_map=env.zone_map,
        clock=lambda: _RUN_AT,
        leakage_cuts=1,
        cut_seed_factory=lambda: 7,
    )


def _attempt_events(env: _Env) -> list[dict[str, Any]]:
    return env.ledger_b.query_events(
        table="events", filters={"event_type": runner_module.ATTEMPT_EVENT_TYPE}
    )


def _zone_b(
    env: _Env,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    bars: pl.DataFrame,
    symbols: Sequence[str],
    *,
    funding: pl.DataFrame | None = None,
) -> _ZoneBRun:
    """Zone B: register, run the sandboxed strategy and capture the host-side simulation."""
    cohort, path, sha = _registered_strategy(env, source, symbols)
    captured: list[tuple[pl.DataFrame, SimulationResult, dict[str, Any]]] = []
    original = runner_module.simulate_target_positions

    def spy(bars: pl.DataFrame, signals: pl.DataFrame, **kwargs: Any) -> SimulationResult:
        simulation = original(bars, signals, **kwargs)
        captured.append((signals, simulation, kwargs))
        return simulation

    monkeypatch.setattr(runner_module, "simulate_target_positions", spy)
    result = _runner(env).run_isolated_strategy(
        strategy_file=path,
        expected_sha256=sha,
        cohort_contract=cohort,
        oos_bars_loader=lambda: bars,
        funding=funding,
        bar_interval_ms=None if funding is None else _HOUR_MS,
    )
    assert result["execution_status"] == "VALID", result["error"]
    assert result["leakage_audit_passed"] is True
    assert result["leakage_coverage"]["covered"] is True
    assert len(captured) == 1
    signals, simulation, kwargs = captured[0]
    return _ZoneBRun(result, signals, simulation, kwargs)


# --------------------------------------------------------------------------------------
# parity assertions
# --------------------------------------------------------------------------------------


def _close(left: np.ndarray, right: np.ndarray) -> None:
    assert left.shape == right.shape
    np.testing.assert_allclose(left, right, rtol=0.0, atol=_ATOL)


def _same_value(left: float | None, right: float | None) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return math.isclose(left, right, rel_tol=0.0, abs_tol=_ATOL)


def _drawdown(nav: np.ndarray) -> np.ndarray:
    return nav / np.maximum.accumulate(nav) - 1.0


def _assert_parity(
    a_signals: pl.DataFrame, a: SimulationResult, zone_b: _ZoneBRun, symbols: Sequence[str]
) -> None:
    b = zone_b.simulation
    keys = ["symbol", "ts"]
    # 1. signal: identical (symbol, ts) grid and target positions
    left, right = a_signals.sort(keys), zone_b.signals.sort(keys)
    assert left["symbol"].to_list() == right["symbol"].to_list()
    assert np.array_equal(
        runner_module._epoch_ms(left["ts"], "a"), runner_module._epoch_ms(right["ts"], "b")
    )
    _close(left["target_position"].to_numpy(), right["target_position"].to_numpy())
    # 2. fills and trade count
    assert a.trade_count == b.trade_count > 0
    assert a.fills.height == b.fills.height == a.trade_count
    assert_frame_equal(a.fills, b.fills, check_exact=False, rel_tol=0.0, abs_tol=_ATOL)
    # 3. positions
    assert sorted(a.positions_by_symbol) == sorted(b.positions_by_symbol) == sorted(symbols)
    for symbol in symbols:
        _close(a.positions_by_symbol[symbol], b.positions_by_symbol[symbol])
    # 4-7. funding, cost, NAV and drawdown
    _close(a.funding_returns, b.funding_returns)
    _close(a.cost_returns, b.cost_returns)
    _close(a.gross_returns, b.gross_returns)
    _close(a.net_returns, b.net_returns)
    _close(a.nav, b.nav)
    _close(_drawdown(a.nav), _drawdown(b.nav))
    assert _same_value(a.nav_metrics.max_drawdown, b.nav_metrics.max_drawdown)
    # 8. turnover
    _close(a.turnover_one_way, b.turnover_one_way)
    # 9-10. clock and performance metrics
    assert np.array_equal(a.bar_timestamps_ms, b.bar_timestamps_ms)
    assert (a.period_start, a.period_end) == (b.period_start, b.period_end)
    assert a.daily_bars == b.daily_bars
    assert a.account_ruined is b.account_ruined is False
    assert set(a.metrics) == set(_PARITY_METRICS)
    for key in _PARITY_METRICS:
        assert _same_value(a.metrics[key], b.metrics[key]), key
    assert a.metrics["net_sharpe"] is not None and a.metrics["c_star_one_way_bp"] is not None
    assert _same_value(a.cost_result.pessimistic_cost_ratio, b.cost_result.pessimistic_cost_ratio)
    # The released Zone B result carries exactly the simulator's metrics.
    released = zone_b.result["metrics"]
    assert set(released) == set(_PARITY_METRICS) - {"cost_margin"}
    for key, value in released.items():
        assert _same_value(value, a.metrics[key]), key
    assert zone_b.result["account_ruined"] is False
    assert zone_b.result["period_end"] == a.period_end
    assert zone_b.kwargs["max_gross_leverage"] == runner_module.MAX_ABS_TARGET_POSITION


def _legacy_single_symbol(close: np.ndarray, positions: np.ndarray) -> tuple[np.ndarray, float]:
    """The pre-unification ``ZoneBTrustedRunner._simulate`` arithmetic (no ruin here)."""
    executed = np.concatenate([[0.0], positions[:-1]])
    returns = close[1:] / close[:-1] - 1.0
    gross = executed[:-1] * returns
    traded = np.abs(np.diff(executed))
    net = gross - traded * ((5.0 + _TICK_BP * 1.0) / 10_000.0)
    return np.concatenate([[1.0], np.cumprod(1.0 + net)]), float(np.count_nonzero(traded))


# --------------------------------------------------------------------------------------
# parity: A1 single symbol, A3 cross-section, realized funding
# --------------------------------------------------------------------------------------


def test_a1_single_symbol_is_oos_parity(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    symbols = ("BTCUSDT",)
    bars = _panel_bars(symbols)
    a_signals, a = _zone_a(_A1_STRATEGY, bars, symbols)
    zone_b = _zone_b(env, monkeypatch, _A1_STRATEGY, bars, symbols)
    _assert_parity(a_signals, a, zone_b, symbols)
    assert zone_b.kwargs["funding"] is None
    assert np.all(a.funding_returns == 0.0)
    # Bit-identical to the runner's pre-unification single-symbol accounting.
    nav, trades = _legacy_single_symbol(
        bars["close"].to_numpy(), a_signals["target_position"].to_numpy()
    )
    assert np.array_equal(a.nav, nav) and np.array_equal(zone_b.simulation.nav, nav)
    assert zone_b.result["metrics"]["trade_count"] == trades == float(a.trade_count)
    assert zone_b.result["period_start"] == "2025-01-01"


def test_a3_three_symbol_cross_sectional_parity(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    bars = _panel_bars(symbols, seed=29)
    a_signals, a = _zone_a(_A3_STRATEGY, bars, symbols)
    targets = a_signals.group_by("ts").agg(
        pl.col("target_position").abs().sum().alias("gross"),
        pl.col("target_position").sum().alias("net"),
    )
    assert targets["gross"].max() == pytest.approx(1.0, abs=_ATOL)
    assert targets["net"].abs().max() == pytest.approx(0.0, abs=_ATOL)
    zone_b = _zone_b(env, monkeypatch, _A3_STRATEGY, bars, symbols)
    _assert_parity(a_signals, a, zone_b, symbols)
    # Several instruments trade, and per-bar turnover is the sum over instruments.
    assert a.fills["symbol"].n_unique() == 3
    per_symbol = sum(np.abs(np.diff(a.positions_by_symbol[s])) for s in symbols)
    _close(a.turnover_one_way, per_symbol)
    _close(a.cost_returns, a.turnover_one_way * _RATE)


def _funding_rows(symbol: str, n: int = _N_BARS) -> pl.DataFrame:
    """Settlements every 8 hours on the bar grid, alternating positive and negative rates."""
    ts = _ts_ms(n)[8::8]
    rates = np.where(np.arange(ts.size) % 2 == 0, 0.0004, -0.0003)
    return pl.DataFrame(
        {
            "ts": pl.Series(ts).cast(pl.Datetime("ms", "UTC")),
            "symbol": [symbol] * ts.size,
            "funding_rate": rates,
        }
    )


def test_realized_funding_cashflows_and_parity(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    symbols = ("BTCUSDT",)
    bars = _panel_bars(symbols, seed=5)
    funding = _funding_rows("BTCUSDT")
    a_signals, a = _zone_a(_A1_STRATEGY, bars, symbols, funding=funding)
    _, unfunded = _zone_a(_A1_STRATEGY, bars, symbols)

    rate_at = np.zeros(_N_BARS)
    rate_at[np.arange(_N_BARS)[8::8]] = funding["funding_rate"].to_numpy()
    held = a.positions_by_symbol["BTCUSDT"][:-1]
    expected = -held * rate_at[1:]
    assert np.array_equal(a.funding_returns, expected)
    settled = rate_at[1:] != 0.0
    cases = {
        (np.sign(position), np.sign(rate))
        for position, rate in zip(held[settled], rate_at[1:][settled], strict=True)
        if position != 0.0
    }
    assert {(1.0, 1.0), (1.0, -1.0), (-1.0, 1.0), (-1.0, -1.0)} <= cases
    # A long pays a positive rate and receives a negative one; a short does the reverse.
    paying = settled & (held != 0.0)
    assert np.array_equal(
        np.sign(expected[paying]), -np.sign(held[paying]) * np.sign(rate_at[1:][paying])
    )
    # NAV impact: the same path plus exactly the funding cash flow.
    _close(a.gross_returns, unfunded.gross_returns + expected)
    _close(a.net_returns, unfunded.net_returns + expected)
    _close(a.nav, np.concatenate([[1.0], np.cumprod(1.0 + unfunded.net_returns + expected)]))
    assert not np.allclose(a.nav, unfunded.nav)
    _close(a.cost_returns, unfunded.cost_returns)

    zone_b = _zone_b(env, monkeypatch, _A1_STRATEGY, bars, symbols, funding=funding)
    assert zone_b.kwargs["funding"] is funding
    _assert_parity(a_signals, a, zone_b, symbols)


# --------------------------------------------------------------------------------------
# guards and edge cases (direct simulator)
# --------------------------------------------------------------------------------------


def _frames(
    close: dict[str, Sequence[float]], target: dict[str, Sequence[float]]
) -> tuple[pl.DataFrame, pl.DataFrame]:
    n = len(next(iter(close.values())))
    ts = list(_ts_ms(n))
    bars = pl.DataFrame(
        {
            "ts": [t for _ in close for t in ts],
            "symbol": [s for s in close for _ in ts],
            "close": [float(v) for s in close for v in close[s]],
        }
    )
    signals = pl.DataFrame(
        {
            "ts": [t for _ in target for t in ts],
            "symbol": [s for s in target for _ in ts],
            "target_position": [float(v) for s in target for v in target[s]],
        }
    )
    return bars, signals


def _simulate(bars: pl.DataFrame, signals: pl.DataFrame, **kwargs: Any) -> SimulationResult:
    kwargs.setdefault("tick_bp_by_symbol", _TICK_BP)
    return simulate_target_positions(bars, signals, factsheet=_FACTSHEET, **kwargs)


def test_gross_leverage_cap_is_enforced_across_symbols() -> None:
    close = {"AAA": [100.0, 101.0, 102.0], "BBB": [50.0, 49.0, 51.0]}
    bars, signals = _frames(close, {"AAA": [0.6, 0.6, 0.0], "BBB": [-0.6, 0.0, 0.0]})
    with pytest.raises(ValueError, match="gross leverage"):
        _simulate(bars, signals)
    bars, signals = _frames(close, {"AAA": [0.5, 0.6, 0.0], "BBB": [-0.5, 0.4, 0.0]})
    assert _simulate(bars, signals).trade_count == 4
    with pytest.raises(ValueError, match="gross leverage"):
        _simulate(bars, signals, max_gross_leverage=0.9)
    with pytest.raises(ValueError, match="max_gross_leverage"):
        _simulate(bars, signals, max_gross_leverage=0.0)


def test_ruin_stops_the_account_at_the_first_non_positive_nav() -> None:
    bars, signals = _frames(
        {"AAA": [100.0, 100.0, 0.01, 0.02, 0.03]}, {"AAA": [1.0, -1.0, -1.0, -1.0, 0.0]}
    )
    result = _simulate(bars, signals)
    assert result.account_ruined is True
    assert result.nav.size == 3 and result.nav[-1] <= 0.0 and np.all(result.nav[:-1] > 0.0)
    expected_net = np.array([-1.0 * _RATE, 1.0 * (0.01 / 100.0 - 1.0) - 2.0 * _RATE])
    _close(result.net_returns, expected_net)
    assert result.bar_timestamps_ms.size == result.positions_by_symbol["AAA"].size == 3
    assert result.gross_returns.size == result.turnover_one_way.size == 2
    assert result.trade_count == 2 and result.fills.height == 2
    assert result.metrics["net_calmar"] is None


def test_heterogeneous_tick_costs_reconcile_with_the_cost_model() -> None:
    ticks = {"AAA": 1.0, "BBB": 3.0, "CCC": 0.5}
    close = {
        "AAA": [100.0, 101.0, 99.0, 102.0, 103.0],
        "BBB": [10.0, 10.2, 10.1, 9.9, 10.3],
        "CCC": [1.0, 1.01, 1.02, 0.99, 1.0],
    }
    target = {
        "AAA": [0.5, -0.3, 0.0, 0.2, 0.0],
        "BBB": [-0.25, 0.4, 0.5, -0.5, 0.0],
        "CCC": [0.25, 0.3, -0.5, 0.3, 0.0],
    }
    bars, signals = _frames(close, target)
    result = _simulate(bars, signals, tick_bp_by_symbol=ticks)
    expected = np.zeros(4)
    for symbol, tick in ticks.items():
        executed = np.concatenate([[0.0], np.asarray(target[symbol][:-1])])
        expected += np.abs(np.diff(executed)) * (5.0 + tick * 1.0) / 10_000.0
    _close(result.cost_returns, expected)
    assert result.cost_result.pessimistic_cost_ratio is not None
    assert math.isclose(
        math.fsum(result.cost_returns),
        result.cost_result.pessimistic_cost_ratio,
        rel_tol=0.0,
        abs_tol=1e-15,
    )
    fill_costs = result.fills.group_by("ts_ms").agg(pl.col("cost_ratio").sum()).sort("ts_ms")
    _close(fill_costs["cost_ratio"].to_numpy(), expected[expected != 0.0])
    with pytest.raises(ValueError, match="tick_bp_by_symbol"):
        _simulate(bars, signals, tick_bp_by_symbol={"AAA": 1.0, "BBB": 3.0})
    with pytest.raises(ValueError, match="non-negative"):
        _simulate(bars, signals, tick_bp_by_symbol={**ticks, "CCC": -1.0})


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda b, s: (b.filter(pl.col("ts") != pl.col("ts").min()), s), "exactly the"),
        (lambda b, s: (b, s.slice(1)), "exactly the"),
        (lambda b, s: (b, pl.concat([s, s.slice(0, 1)])), "duplicate"),
        (lambda b, s: (b.reverse(), s), "strictly increasing"),
        (
            lambda b, s: (b.with_columns(pl.lit(-1.0).alias("close")), s),
            "finite and positive",
        ),
        (
            lambda b, s: (b, s.with_columns(pl.lit(float("nan")).alias("target_position"))),
            "finite",
        ),
        (lambda b, s: (b, s.with_columns(pl.lit(True).alias("target_position"))), "boolean"),
        (lambda b, s: (b.drop("close"), s), "missing"),
    ],
)
def test_simulator_input_guards(
    mutate: Callable[[pl.DataFrame, pl.DataFrame], tuple[pl.DataFrame, pl.DataFrame]],
    match: str,
) -> None:
    bars, signals = _frames(
        {"AAA": [100.0, 101.0, 102.0], "BBB": [50.0, 49.0, 51.0]},
        {"AAA": [0.5, 0.5, 0.0], "BBB": [-0.5, 0.0, 0.0]},
    )
    bad_bars, bad_signals = mutate(bars, signals)
    with pytest.raises(ValueError, match=match):
        _simulate(bad_bars, bad_signals)


def test_misaligned_symbol_grids_are_refused() -> None:
    bars, signals = _frames(
        {"AAA": [100.0, 101.0, 102.0], "BBB": [50.0, 49.0, 51.0]},
        {"AAA": [0.5, 0.5, 0.0], "BBB": [-0.5, 0.0, 0.0]},
    )
    shifted = bars.with_columns(
        pl.when(pl.col("symbol") == "BBB").then(pl.col("ts") + 1).otherwise(pl.col("ts"))
    )
    with pytest.raises(ValueError, match="one timestamp grid"):
        _simulate(shifted, signals)


@pytest.mark.parametrize(
    ("rows", "match"),
    [
        ({"ts": [_HOUR_MS], "symbol": ["ZZZ"], "funding_rate": [0.001]}, "outside"),
        ({"ts": [_HOUR_MS + 1], "symbol": ["AAA"], "funding_rate": [0.001]}, "bar grid"),
        ({"ts": [_HOUR_MS] * 2, "symbol": ["AAA"] * 2, "funding_rate": [0.1, 0.2]}, "duplicate"),
        ({"ts": [_HOUR_MS], "symbol": ["AAA"], "funding_rate": [float("inf")]}, "finite"),
        ({"ts": [_HOUR_MS], "symbol": ["AAA"]}, "missing"),
    ],
)
def test_funding_guards(rows: dict[str, list[Any]], match: str) -> None:
    bars, signals = _frames({"AAA": [100.0, 101.0, 102.0]}, {"AAA": [0.5, 0.5, 0.0]})
    offset = int(_START.timestamp() * 1000)
    frame = pl.DataFrame(rows).with_columns(pl.col("ts") + offset)
    with pytest.raises(ValueError, match=match):
        _simulate(bars, signals, funding=frame)


def test_runner_refuses_invalid_funding_before_claiming_the_attempt(env: _Env) -> None:
    symbols = ("BTCUSDT",)
    cohort = _cohort(symbols, "cohort-sim-funding-guard")
    register_frozen_cohort(
        env.ledger_b,
        cohort,
        code_sha256={"cand-1": "a" * 64},
        approved_by="pi-approval-desk",
        release_policy_path=_RELEASE_POLICY,
        clock=lambda: _REGISTER_AT,
    )
    runner = ZoneBTrustedRunner(
        env.zone_b,
        env.vault,
        RestrictedSubprocessRunner(timeout_sec=120),
        env.ledger_b,
        zone_map=env.zone_map,
        clock=lambda: _RUN_AT,
    )
    path = env.root / "frozen.py"
    path.write_text(_A1_STRATEGY, encoding="utf-8")
    foreign = _funding_rows("ETHUSDT")
    with pytest.raises(PolicyViolationError, match="funding"):
        runner.run_isolated_strategy(
            strategy_file=path,
            expected_sha256="a" * 64,
            cohort_contract=cohort,
            oos_bars_loader=lambda: _panel_bars(symbols),
            funding=foreign,
            bar_interval_ms=_HOUR_MS,
        )
    assert _attempt_events(env) == []
    assert validate_funding(_funding_rows("BTCUSDT"), symbols).height == _N_BARS // 8 - 1


# --------------------------------------------------------------------------------------
# multi-symbol frozen terms, exposure scope and the registration pin
# --------------------------------------------------------------------------------------


def test_multi_symbol_frozen_terms_and_view() -> None:
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    terms = runner_module.frozen_terms(_cohort(symbols, "cohort-sim-terms"))
    assert terms.symbols == symbols and terms.symbol == "BTCUSDT"
    for bad in ([], ["BTCUSDT", "btcusdt"], ["BTCUSDT", 7], ["BTC USDT"]):
        with pytest.raises(PolicyViolationError, match="symbols"):
            runner_module.frozen_terms(_cohort(bad, "cohort-sim-bad"))

    view = runner_module._approved_view(_panel_bars(symbols), terms)
    assert view.frame.columns == list(runner_module.APPROVED_VIEW_COLUMNS)
    assert view.row_symbols == tuple(s for _ in range(_N_BARS) for s in sorted(symbols))
    assert np.array_equal(view.grid_ts, _ts_ms())
    assert np.array_equal(view.row_ts, np.repeat(_ts_ms(), 3))
    with pytest.raises(PolicyViolationError, match="frozen instrument"):
        runner_module._approved_view(_panel_bars(symbols[:2]), terms)
    with pytest.raises(PolicyViolationError, match="frozen instrument"):
        runner_module._approved_view(_panel_bars((*symbols, "XRPUSDT")), terms)
    ragged = _panel_bars(symbols).filter(
        ~((pl.col("symbol") == "SOLUSDT") & (pl.col("ts").dt.hour() == 5))
    )
    with pytest.raises(PolicyViolationError, match="one timestamp grid"):
        runner_module._approved_view(ragged, terms)

    panel = np.zeros((3, _N_BARS))
    panel[2, 40] = 0.5
    coverage = runner_module._active_cut_coverage(view.grid_ts, panel, 1)
    assert coverage["active_bar_count"] == 1
    assert coverage["first_active_ts_ms"] == int(view.grid_ts[40])


def _scope(instruments: list[str]) -> dict[str, Any]:
    return {
        "markets": ["binance_usdm_perp"],
        "instruments": instruments,
        "start_utc": "2025-01-01T00:00:00Z",
        "end_utc": "2025-01-10T23:59:59Z",
    }


def test_multi_symbol_exposure_scope_must_name_every_instrument() -> None:
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    covered = _cohort(symbols, "cohort-sim-scope", **_scope(["BTCUSDT", "ethusdt", "SOLUSDT"]))
    missing = _cohort(symbols, "cohort-sim-scope", **_scope(["BTCUSDT", "ETHUSDT"]))
    single = _cohort(symbols[:1], "cohort-sim-scope", **_scope(["BTCUSDT"]))
    assert runner_module.exposure_scope_covers_run(runner_module.frozen_terms(covered)) is True
    assert runner_module.exposure_scope_covers_run(runner_module.frozen_terms(missing)) is False
    assert runner_module.exposure_scope_covers_run(runner_module.frozen_terms(single)) is True


def _append_pinned_registration(env: _Env, cohort_id: str, ledger_path: str) -> None:
    cohort = _cohort(("BTCUSDT",), cohort_id)
    terms = runner_module.frozen_terms(cohort)
    anchor = {
        "cohort_seq_id": 1,
        "history_seq": dict.fromkeys(runner_module.HISTORY_TABLES, 1),
        "cohort_created_at_utc": "2024-12-30T00:00:00Z",
        "idempotency_created_at_utc": "2024-12-30T00:00:00Z",
        "cohort_row_sha256": "a" * 64,
        "ledger_identity_sha256": "b" * 64,
        "history_sha256": "c" * 64,
    }
    payload = {
        "cohort_id": cohort_id,
        "contract": cohort.model_dump(mode="json", exclude_none=False),
        "contract_sha256": terms.contract_sha256,
        "code_sha256": {"cand-1": "d" * 64},
        "release_policy_sha256": "e" * 64,
        "approved_by": "pi-approval-desk",
        "exposure_cohort_anchor": anchor,
        "exposure_ledger_path": ledger_path,
    }
    env.ledger_b.append_event(
        runner_module.zone_b_event(
            runner_module.REGISTRATION_EVENT_TYPE,
            node_id=cohort_id,
            campaign_id=terms.campaign_id,
            silo=terms.silo,
            spec_hash=terms.contract_sha256,
            actor="zone_b.freeze_registration",
            timestamp=runner_module.stamp(_REGISTER_AT),
            payload=payload,
            idempotency_key=f"{runner_module.REGISTRATION_EVENT_TYPE}:{cohort_id}",
        )
    )


@pytest.mark.parametrize(
    "pinned",
    [
        "\\foo\\bar\\ledger.db",  # drive-less rooted
        "\\\\server",  # incomplete UNC: no share
        "\\\\server\\",  # incomplete UNC: empty share
        "zones\\ledger.db",  # relative
    ],
)
def test_non_fully_qualified_exposure_pins_are_refused(env: _Env, pinned: str) -> None:
    if os.name == "nt" and pinned.startswith("\\"):
        # The premise of finding 6: Python 3.12 calls these absolute on Windows.
        assert os.path.isabs(pinned)
    _append_pinned_registration(env, "cohort-sim-pin-bad", pinned)
    with pytest.raises(PolicyViolationError, match="pin is malformed"):
        runner_module.load_registration(env.ledger_b, "cohort-sim-pin-bad")


def test_fully_qualified_exposure_pins_load(env: _Env) -> None:
    # Control: the same pin with a fully qualified path loads, so only the path is at fault.
    qualified = [str((env.root / "zones" / "ledger.db").resolve())]
    if os.name == "nt":
        qualified.append("\\\\server\\share\\zones\\ledger.db")  # full UNC, never opened
    for index, path in enumerate(qualified):
        cohort_id = f"cohort-sim-pin-full-{index}"
        _append_pinned_registration(env, cohort_id, path)
        registration = runner_module.load_registration(env.ledger_b, cohort_id)
        assert registration is not None and registration.exposure_ledger_path == path


# --------------------------------------------------------------------------------------
# review repairs (cross-family review of de89a31, findings 2-7)
# --------------------------------------------------------------------------------------


def test_off_grid_funding_fails_preflight_and_allows_a_corrected_retry(env: _Env) -> None:
    """Finding 2: funding is aligned to the declared grid before the attempt is claimed."""
    symbols = ("BTCUSDT",)
    bars = _panel_bars(symbols, seed=5)
    cohort, path, sha = _registered_strategy(env, _A1_STRATEGY, symbols)
    runner = _runner(env)
    loads: list[int] = []

    def loader() -> pl.DataFrame:
        loads.append(1)
        return bars

    def run(funding: pl.DataFrame, bar_interval_ms: int | None) -> dict[str, Any]:
        return runner.run_isolated_strategy(
            strategy_file=path,
            expected_sha256=sha,
            cohort_contract=cohort,
            oos_bars_loader=loader,
            funding=funding,
            bar_interval_ms=bar_interval_ms,
        )

    good = _funding_rows("BTCUSDT")
    off_grid = good.with_columns(pl.col("ts") + pl.duration(milliseconds=1))
    sub_ms = good.with_columns(
        pl.col("ts").cast(pl.Datetime("us", "UTC")) + pl.duration(microseconds=1)
    )
    refusals: list[tuple[pl.DataFrame, int | None, str]] = [
        (off_grid, _HOUR_MS, "bar grid"),
        (sub_ms, _HOUR_MS, "sub-millisecond"),
        (good, None, "bar_interval_ms"),
        (good, 0, "bar_interval_ms"),
    ]
    for funding, interval, match in refusals:
        with pytest.raises(PolicyViolationError, match=match):
            run(funding, interval)
        assert _attempt_events(env) == [] and loads == []
    with pytest.raises(PolicyViolationError, match="only used to align funding"):
        runner.run_isolated_strategy(
            strategy_file=path,
            expected_sha256=sha,
            cohort_contract=cohort,
            oos_bars_loader=loader,
            bar_interval_ms=_HOUR_MS,
        )
    assert _attempt_events(env) == [] and loads == []

    result = run(good, _HOUR_MS)  # the corrected retry still owns the single attempt
    assert result["execution_status"] == "VALID", result["error"]
    assert len(_attempt_events(env)) == 1 and loads == [1]


def test_loaded_bars_must_lie_on_the_declared_funding_grid(env: _Env) -> None:
    symbols = ("BTCUSDT",)
    cohort, path, sha = _registered_strategy(env, _A1_STRATEGY, symbols)
    # 8-hourly funding is on a 2-hour grid, but the loaded bars are hourly.
    with pytest.raises(PolicyViolationError, match="declared funding bar grid"):
        _runner(env).run_isolated_strategy(
            strategy_file=path,
            expected_sha256=sha,
            cohort_contract=cohort,
            oos_bars_loader=lambda: _panel_bars(symbols),
            funding=_funding_rows("BTCUSDT"),
            bar_interval_ms=2 * _HOUR_MS,
        )


_BOOL_A1 = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.select("ts", (pl.col("close") > 0.0).alias("target_position"))
"""

_STRING_A1 = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.select("ts", pl.lit("0.5").alias("target_position"))
"""

_BOOL_A3 = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.select("ts", "symbol", (pl.col("symbol") == "BTCUSDT").alias("target_position"))
"""

_STRING_A3 = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.select(
        "ts",
        "symbol",
        pl.when(pl.col("symbol") == "BTCUSDT")
        .then(pl.lit("0.5"))
        .otherwise(pl.lit("0"))
        .alias("target_position"),
    )
"""


@pytest.mark.parametrize(
    ("source", "symbols"),
    [
        (_BOOL_A1, ("BTCUSDT",)),
        (_STRING_A1, ("BTCUSDT",)),
        (_BOOL_A3, ("BTCUSDT", "ETHUSDT", "SOLUSDT")),
        (_STRING_A3, ("BTCUSDT", "ETHUSDT", "SOLUSDT")),
    ],
    ids=["bool-a1", "string-a1", "bool-a3", "string-a3"],
)
def test_zone_b_refuses_non_numeric_target_dtypes(
    env: _Env, source: str, symbols: tuple[str, ...]
) -> None:
    """Finding 3: the raw target dtype is checked before any cast (main and replay reader)."""
    cohort, path, sha = _registered_strategy(env, source, symbols)
    result = _runner(env).run_isolated_strategy(
        strategy_file=path,
        expected_sha256=sha,
        cohort_contract=cohort,
        oos_bars_loader=lambda: _panel_bars(symbols),
    )
    assert result["execution_status"] == "INVALID"
    assert result["error"] == runner_module.REDACTED_STRATEGY_ERROR
    assert result["metrics"] == {} and result["leakage_audit_passed"] is None
    audits = list((env.zone_b.root / "audit" / "strategy_runs").glob("*.json"))
    assert len(audits) == 1
    assert "real numeric column" in json.loads(audits[0].read_text(encoding="utf-8"))["host_detail"]


@pytest.mark.parametrize("dtype", [pl.Boolean, pl.String, pl.Date])
def test_signal_readers_check_the_raw_target_dtype(tmp_path: Path, dtype: pl.DataType) -> None:
    ts = _ts_ms(4)
    values: dict[Any, list[Any]] = {
        pl.Boolean: [True, False, True, False],
        pl.String: ["0.5", "0", "1", "0"],
        pl.Date: [date(2025, 1, 1)] * 4,
    }
    single = tmp_path / "single.parquet"
    pl.DataFrame(
        {"ts": ts, "target_position": pl.Series(values[dtype], dtype=dtype)}
    ).write_parquet(single)
    positions, detail = runner_module._single_symbol_signals(single, ts)
    assert positions is None and "real numeric column" in detail

    rows_ts = np.repeat(ts, 2)
    names = ("AAA", "BBB") * 4
    cross = tmp_path / "cross.parquet"
    pl.DataFrame(
        {
            "ts": rows_ts,
            "symbol": list(names),
            "target_position": pl.Series(values[dtype] * 2, dtype=dtype),
        }
    ).write_parquet(cross)
    positions, detail = runner_module._cross_section_signals(cross, rows_ts, names)
    assert positions is None and "real numeric column" in detail

    numeric = tmp_path / "numeric.parquet"
    pl.DataFrame(
        {"ts": ts, "target_position": pl.Series([0, 1, -1, 0], dtype=pl.Int8)}
    ).write_parquet(numeric)
    positions, detail = runner_module._single_symbol_signals(numeric, ts)
    assert detail == "ok" and positions is not None
    assert positions.tolist() == [0.0, 1.0, -1.0, 0.0]


def _sub_ms(frame: pl.DataFrame, unit: str) -> pl.DataFrame:
    """Cast ``ts`` to ``Datetime(unit)`` and move the first row one unit off the millisecond."""
    step = pl.duration(microseconds=1) if unit == "us" else pl.duration(nanoseconds=1)
    ts = pl.col("ts").cast(pl.Datetime("ms", "UTC")).cast(pl.Datetime(unit, "UTC"))
    first = pl.int_range(pl.len()) == 0
    return frame.with_columns(pl.when(first).then(ts + step).otherwise(ts).alias("ts"))


def _whole_ms(frame: pl.DataFrame, unit: str) -> pl.DataFrame:
    return frame.with_columns(
        pl.col("ts").cast(pl.Datetime("ms", "UTC")).cast(pl.Datetime(unit, "UTC"))
    )


@pytest.mark.parametrize("unit", ["us", "ns"])
@pytest.mark.parametrize("where", ["bars", "signals", "funding"])
def test_sub_millisecond_timestamps_are_refused(unit: str, where: str) -> None:
    """Finding 4: epoch-ms normalization is lossless or refused, never truncated."""
    bars, signals = _frames({"AAA": [100.0, 101.0, 102.0]}, {"AAA": [0.5, 0.5, 0.0]})
    offset = int(_START.timestamp() * 1000)
    funding = pl.DataFrame({"ts": [offset + _HOUR_MS], "symbol": ["AAA"], "funding_rate": [0.01]})
    # Control: whole-millisecond us/ns timestamps are accepted and equal the ms result.
    exact = _simulate(
        _whole_ms(bars, unit),
        _whole_ms(signals, unit),
        funding=_whole_ms(funding, unit),
    )
    reference = _simulate(bars, signals, funding=funding)
    assert np.array_equal(exact.nav, reference.nav)
    assert np.array_equal(exact.bar_timestamps_ms, reference.bar_timestamps_ms)
    frames = {"bars": bars, "signals": signals, "funding": funding}
    frames[where] = _sub_ms(frames[where], unit)
    with pytest.raises(ValueError, match="sub-millisecond"):
        _simulate(frames["bars"], frames["signals"], funding=frames["funding"])
    with pytest.raises(PolicyViolationError, match="sub-millisecond"):
        runner_module._epoch_ms(_sub_ms(bars, unit)["ts"], "OOS bars")


def test_gross_leverage_cap_has_no_absolute_allowance() -> None:
    """Finding 5: sum_i |target| <= cap exactly, at the default and at a tiny cap."""
    bars, signals = _frames({"AAA": [100.0, 101.0, 102.0]}, {"AAA": [1.0 + 5e-13, 0.0, 0.0]})
    with pytest.raises(ValueError, match="gross leverage"):
        _simulate(bars, signals)
    bars, signals = _frames(
        {"AAA": [100.0, 101.0, 102.0], "BBB": [50.0, 49.0, 51.0]},
        {"AAA": [4e-13, 0.0, 0.0], "BBB": [-4e-13, 0.0, 0.0]},
    )
    with pytest.raises(ValueError, match="gross leverage"):
        _simulate(bars, signals, max_gross_leverage=1e-15)
    assert _simulate(bars, signals, max_gross_leverage=8e-13).trade_count == 4
    bars, signals = _frames({"AAA": [100.0, 101.0, 102.0]}, {"AAA": [1.0, 0.0, 0.0]})
    assert _simulate(bars, signals).trade_count == 2  # exactly at the cap is allowed


@pytest.mark.parametrize("order_type", ["MULTI_LEG", "CARRY", "MAKER", "taker"])
def test_unsupported_order_types_fail_even_at_zero_turnover(order_type: str) -> None:
    """Finding 7: only TAKER is accounted for, whether or not anything trades."""
    flat_bars, flat = _frames(
        {"AAA": [100.0, 101.0, 102.0], "BBB": [50.0, 49.0, 51.0]},
        {"AAA": [0.0, 0.0, 0.0], "BBB": [0.0, 0.0, 0.0]},
    )
    ticks = {"AAA": 1.0, "BBB": 3.0}
    assert _simulate(flat_bars, flat, tick_bp_by_symbol=ticks).trade_count == 0
    with pytest.raises(ValueError, match="order_type"):
        _simulate(flat_bars, flat, tick_bp_by_symbol=ticks, order_type=order_type)


# --------------------------------------------------------------------------------------
# attempt-3 repairs (re-review of e181d16: declared-grid size, shared exact leverage rule)
# --------------------------------------------------------------------------------------

_MINUTE_MS = 60_000

_CONSTANT_LONG = """
import polars as pl


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    return bars.select("ts", pl.lit(1.0).alias("target_position"))
"""


def _three_minute_cohort(symbols: Sequence[str]) -> CohortContract:
    data = _cohort(symbols, f"cohort-sim-{uuid.uuid4().hex[:8]}").model_dump(mode="json")
    data["evaluation_window"] = {
        "start_utc": "2025-01-01T00:00:00Z",
        "end_utc": "2025-01-01T00:02:59Z",
    }
    data["evaluation_at"] = "2025-01-01T00:03:00Z"
    return CohortContract.model_validate(data)


def test_declared_grid_needs_two_bars_before_the_attempt_is_claimed(env: _Env) -> None:
    """A 5-minute grid inside a 3-minute window fails preflight; a 1-minute retry runs."""
    symbols = ("BTCUSDT",)
    cohort, path, sha = _registered_strategy(
        env, _CONSTANT_LONG, symbols, _three_minute_cohort(symbols)
    )
    start = int(_START.timestamp() * 1000)
    minutes = start + _MINUTE_MS * np.arange(3, dtype=np.int64)
    bars = _panel_bars(symbols, n=3).with_columns(
        pl.Series("ts", minutes).cast(pl.Datetime("ms", "UTC"))
    )
    funding = pl.DataFrame(
        {
            "ts": pl.Series([start, start + 2 * _MINUTE_MS]).cast(pl.Datetime("ms", "UTC")),
            "symbol": ["BTCUSDT"] * 2,
            "funding_rate": [0.001, -0.002],
        }
    )
    loads: list[int] = []

    def loader() -> pl.DataFrame:
        loads.append(1)
        return bars

    def run(rows: pl.DataFrame, interval: int) -> dict[str, Any]:
        return _runner(env).run_isolated_strategy(
            strategy_file=path,
            expected_sha256=sha,
            cohort_contract=cohort,
            oos_bars_loader=loader,
            funding=rows,
            bar_interval_ms=interval,
        )

    # The window-start row lies on the 5-minute grid, so only the two-bar rule refuses it.
    with pytest.raises(PolicyViolationError, match="fewer than two bars"):
        run(funding.head(1), 5 * _MINUTE_MS)
    assert _attempt_events(env) == [] and loads == []

    result = run(funding, _MINUTE_MS)
    assert result["execution_status"] == "VALID", result["error"]
    assert len(_attempt_events(env)) == 1 and loads == [1]


def test_declared_grid_keeps_a_trailing_partial_interval() -> None:
    # 2025-01-01T00:00Z..2025-01-10T23:59:59Z on an hourly grid: the last bar is 23:00.
    terms = runner_module.frozen_terms(_cohort(("BTCUSDT",), "cohort-sim-grid"))
    grid = runner_module._declared_grid(terms, _HOUR_MS)
    assert grid.equals(_ts_ms())
    assert grid.contains_all(_ts_ms()[[0, -1]])
    assert not grid.contains_all(np.array([int(_ts_ms()[-1]) + _HOUR_MS], dtype=np.int64))
    with pytest.raises(PolicyViolationError, match="fewer than two bars"):
        runner_module._declared_grid(terms, 10 * 86_400_000)


_JUST_OVER = (0.10, 0.34, float(np.nextafter(0.56, 1.0)))
_UNEVEN_WEIGHTS = (
    pytest.param((0.10, 0.34, 0.56), id="0.10+0.34+0.56"),
    pytest.param((0.33, 0.56, 0.11), id="0.33+0.56+0.11"),
    pytest.param(_JUST_OVER, id="just-over-cap"),
)


def test_shared_leverage_rule_is_exact_and_order_independent() -> None:
    assert runner_module.gross_leverage_exceeds is gross_leverage_exceeds  # one shared rule
    for weights in ((0.10, 0.34, 0.56), (0.33, 0.56, 0.11)):
        orders = list(itertools.permutations(weights))
        # Plain left-to-right float sums land on both sides of the cap depending on order.
        assert {a + b + c for a, b, c in orders} == {1.0, 1.0000000000000002}
        # The exact (fsum) rule: the decimal sum is 1, every order is within the cap.
        for order in orders:
            assert gross_leverage_exceeds(np.array([order]), 1.0) is False
    for order in itertools.permutations(_JUST_OVER):
        assert gross_leverage_exceeds(np.array([order]), 1.0) is True


@pytest.mark.parametrize("weights", _UNEVEN_WEIGHTS)
def test_reader_and_simulator_share_one_leverage_decision(
    tmp_path: Path, weights: tuple[float, float, float]
) -> None:
    """The Zone B A3 reader (main and replay) and the simulator accept/refuse alike."""
    symbols = ("AAA", "BBB", "CCC")
    exceeds = math.fsum(weights) > 1.0
    n = 4
    ts = _ts_ms(n)
    rows_ts = np.repeat(ts, 3)
    names = symbols * n
    targets = [w for _ in range(n) for w in weights]
    path = tmp_path / "signals.parquet"
    pl.DataFrame({"ts": rows_ts, "symbol": list(names), "target_position": targets}).write_parquet(
        path
    )
    positions, detail = runner_module._cross_section_signals(path, rows_ts, names)
    assert (positions is None) is exceeds, detail

    close = {s: [100.0 + i for i in range(n)] for s in symbols}
    bars, signals = _frames(close, {s: [w] * n for s, w in zip(symbols, weights, strict=True)})
    if exceeds:
        with pytest.raises(ValueError, match="gross leverage"):
            _simulate(bars, signals)
    else:
        assert _simulate(bars, signals).trade_count == 3


def _weights_strategy(weights: tuple[float, float, float]) -> str:
    mapping = dict(zip(("BTCUSDT", "ETHUSDT", "SOLUSDT"), weights, strict=True))
    return (
        "import polars as pl\n\n"
        f"_WEIGHTS = {mapping!r}\n\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    weight = pl.col('symbol').replace_strict(_WEIGHTS, return_dtype=pl.Float64)\n"
        "    return bars.select('ts', 'symbol', weight.alias('target_position'))\n"
    )


@pytest.mark.parametrize("weights", _UNEVEN_WEIGHTS)
def test_zone_b_leverage_decision_never_splits_between_reader_and_simulator(
    env: _Env, weights: tuple[float, float, float]
) -> None:
    """A refused bar becomes a recorded INVALID run (never a post-claim simulator error);
    an accepted bar is accepted by the simulator too and the run is VALID."""
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    cohort, path, sha = _registered_strategy(env, _weights_strategy(weights), symbols)
    result = _runner(env).run_isolated_strategy(
        strategy_file=path,
        expected_sha256=sha,
        cohort_contract=cohort,
        oos_bars_loader=lambda: _panel_bars(symbols),
    )
    runs = env.ledger_b.query_events(
        table="events", filters={"event_type": runner_module.RUN_EVENT_TYPE}
    )
    assert len(_attempt_events(env)) == 1 and len(runs) == 1
    if math.fsum(weights) > 1.0:
        assert result["execution_status"] == "INVALID"
        assert result["error"] == runner_module.REDACTED_STRATEGY_ERROR
    else:
        assert result["execution_status"] == "VALID", result["error"]
        assert result["leakage_audit_passed"] is True


# --------------------------------------------------------------------------------------
# attempt-4 repair (re-review of 3174746: overflowing finite targets)
# --------------------------------------------------------------------------------------

_OVERFLOWING = (
    pytest.param((1e308, 1e308), id="1e308x2"),
    pytest.param((1.5e308, 1.5e308), id="1.5e308x2"),
)


@pytest.mark.parametrize("weights", _OVERFLOWING)
def test_overflowing_finite_gross_exceeds_every_cap(weights: tuple[float, float]) -> None:
    with pytest.raises(OverflowError):
        math.fsum(weights)  # the premise: a plain exact sum overflows
    assert gross_leverage_exceeds(np.array([weights]), 1.0) is True
    assert gross_leverage_exceeds(np.array([weights]), float(np.finfo(np.float64).max)) is True
    # an overflowing bar after an in-cap bar is still found
    assert gross_leverage_exceeds(np.array([(0.25, 0.25), weights]), 1.0) is True

    bars, signals = _frames(
        {"AAA": [100.0, 101.0, 102.0], "BBB": [50.0, 49.0, 51.0]},
        {"AAA": [weights[0], 0.0, 0.0], "BBB": [-weights[1], 0.0, 0.0]},
    )
    with pytest.raises(ValueError, match="gross leverage"):
        _simulate(bars, signals)
    with pytest.raises(ValueError, match="gross leverage"):
        _simulate(bars, signals, max_gross_leverage=float(np.finfo(np.float64).max))


@pytest.mark.parametrize("weights", _OVERFLOWING)
def test_reader_refuses_overflowing_targets(tmp_path: Path, weights: tuple[float, float]) -> None:
    """The A3 signal reader (shared by the main run and every replay) refuses, never raises."""
    ts = _ts_ms(3)
    rows_ts = np.repeat(ts, 2)
    names = ("AAA", "BBB") * 3
    path = tmp_path / "signals.parquet"
    pl.DataFrame(
        {"ts": rows_ts, "symbol": list(names), "target_position": list(weights) * 3}
    ).write_parquet(path)
    positions, detail = runner_module._cross_section_signals(path, rows_ts, names)
    assert positions is None and "exceeds" in detail


def _overflow_strategy(weights: tuple[float, float], *, replay_only: bool) -> str:
    """Overflowing targets on every view, or only on views shorter than the full window."""
    condition = f"bars['ts'].n_unique() < {_N_BARS}" if replay_only else "True"
    return (
        "import polars as pl\n\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        f"    big = {condition}\n"
        f"    first, second = ({weights[0]!r}, {weights[1]!r}) if big else (0.25, 0.25)\n"
        "    weight = pl.when(pl.col('symbol') == 'BTCUSDT').then(first).otherwise(second)\n"
        "    return bars.select('ts', 'symbol', weight.cast(pl.Float64).alias('target_position'))\n"
    )


@pytest.mark.parametrize("replay_only", [False, True], ids=["main", "replay"])
@pytest.mark.parametrize("weights", _OVERFLOWING)
def test_zone_b_records_overflowing_targets_as_invalid(
    env: _Env, weights: tuple[float, float], replay_only: bool
) -> None:
    symbols = ("BTCUSDT", "ETHUSDT")
    cohort, path, sha = _registered_strategy(
        env, _overflow_strategy(weights, replay_only=replay_only), symbols
    )
    result = _runner(env).run_isolated_strategy(
        strategy_file=path,
        expected_sha256=sha,
        cohort_contract=cohort,
        oos_bars_loader=lambda: _panel_bars(symbols),
    )
    runs = env.ledger_b.query_events(
        table="events", filters={"event_type": runner_module.RUN_EVENT_TYPE}
    )
    assert len(_attempt_events(env)) == 1 and len(runs) == 1  # recorded, not crashed
    assert result["execution_status"] == "INVALID" and result["metrics"] == {}
    if replay_only:  # the main run was usable; a replay's output was refused
        assert result["leakage_audit_passed"] is False
    else:
        assert result["error"] == runner_module.REDACTED_STRATEGY_ERROR
        assert result["leakage_audit_passed"] is None
