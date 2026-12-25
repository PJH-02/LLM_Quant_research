"""T1B_05 invariants: Tier A Docker sandbox isolation and prefix/future leakage checks."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, TypedDict, cast

import numpy as np
import polars as pl
import pytest

from core.contracts import ZoneId
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.zones import ZonePaths, load_zone_config
from evaluation.sandbox.docker_runner import (
    SANDBOX_DIR,
    STAGE_PREFIX,
    DockerTierARunner,
    SandboxConfig,
    SandboxExecutionResult,
    _run_bounded,
)
from evaluation.sandbox.leakage_checks import (
    LeakageAuditResult,
    audit_strategy_leakage,
    run_future_perturbation_test,
    run_prefix_truncation_test,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ZONES_YAML = _REPO_ROOT / "policies" / "zones.yaml"
_START_MS = int(datetime(2022, 1, 3, tzinfo=UTC).timestamp() * 1000)
_MINUTE_MS = 60_000
_N_BARS = 400
_BIG = 2**54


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


def _int_bars(n: int = 12) -> pl.DataFrame:
    """Integer epoch timestamps 1..n with integral float closes (100.0, 101.0, ...)."""
    close = [100.0 + i for i in range(n)]
    return pl.DataFrame(
        {
            "ts": pl.Series(list(range(1, n + 1)), dtype=pl.Int64),
            "open": close,
            "high": [c + 1.0 for c in close],
            "low": [c - 1.0 for c in close],
            "close": close,
            "volume": [10.0 + i for i in range(n)],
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
# M4: signal timestamps are validated before filtering; truncated output compared whole
# --------------------------------------------------------------------------------------


def _null_ts_lookahead(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.select(
        pl.lit(None, dtype=pl.Int64).alias("ts"),
        pl.col("close").shift(-1).alias("signal"),
    )


def test_all_null_signal_timestamps_fail_closed() -> None:
    bars = _int_bars()
    with pytest.raises(ValueError, match="null"):
        run_prefix_truncation_test(_null_ts_lookahead, bars, [6])
    with pytest.raises(ValueError, match="null"):
        run_future_perturbation_test(_null_ts_lookahead, bars, [6])
    with pytest.raises(ValueError, match="null"):
        audit_strategy_leakage(_null_ts_lookahead, bars)

    def partly_null(frame: pl.DataFrame) -> pl.DataFrame:
        ts = pl.when(pl.col("ts") > 3).then(pl.col("ts")).otherwise(None)
        return frame.select(ts.alias("ts"), pl.col("close").alias("signal"))

    with pytest.raises(ValueError, match="null"):
        run_prefix_truncation_test(partly_null, bars, [6])

    def bool_ts(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select((pl.col("ts") > 0).alias("ts"), pl.col("close").alias("signal"))

    with pytest.raises(TypeError, match="ts"):
        run_prefix_truncation_test(bool_ts, bars, [6])


def test_spurious_rows_after_cut_in_truncated_output_detected() -> None:
    bars = _int_bars()

    def spurious(frame: pl.DataFrame) -> pl.DataFrame:
        out = frame.select("ts", pl.col("close").alias("signal"))
        if frame.height < 12:  # only a truncated run invents a row past its last bar
            extra = pl.DataFrame(
                {"ts": [int(frame["ts"].max()) + 1], "signal": [0.0]},  # type: ignore[arg-type]
                schema=out.schema,
            )
            out = pl.concat([out, extra])
        return out

    passed, detail = run_prefix_truncation_test(spurious, bars, [6])
    assert passed is False
    assert "cut=6" in detail
    assert audit_strategy_leakage(spurious, bars).prefix_truncation_passed is False


def test_sparse_causal_orders_still_pass() -> None:
    bars = _int_bars(30)

    def sparse(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.filter(pl.col("ts") % 4 == 0).select(
            "ts", pl.lit(1, dtype=pl.Int8).alias("side"), pl.col("close").alias("limit")
        )

    assert run_prefix_truncation_test(sparse, bars, [5, 9, 13, 21])[0] is True
    assert run_future_perturbation_test(sparse, bars, [5, 9, 13, 21])[0] is True
    assert audit_strategy_leakage(sparse, bars).passed is True


# --------------------------------------------------------------------------------------
# M5: integers and decimals compare exactly (no Float64 rounding above 2**53)
# --------------------------------------------------------------------------------------


def _big_next_present(frame: pl.DataFrame) -> pl.DataFrame:
    """2**54 + 1 where a next bar exists, else 2**54: a one-unit lookahead above 2**53."""
    nxt = pl.col("close").shift(-1).is_not_null().cast(pl.Int64)
    return frame.select("ts", (pl.lit(_BIG, dtype=pl.Int64) + nxt).alias("signal"))


def _big_next_integral(frame: pl.DataFrame) -> pl.DataFrame:
    """2**54 + 1 while the next close is integral (only perturbation breaks that)."""
    nxt = pl.col("close").shift(-1)
    flag = (nxt == nxt.floor()).fill_null(False).cast(pl.Int64)
    return frame.select("ts", (pl.lit(_BIG, dtype=pl.Int64) + flag).alias("signal"))


def test_prefix_truncation_exact_for_integers_above_2_pow_53() -> None:
    bars = _int_bars()
    passed, detail = run_prefix_truncation_test(_big_next_present, bars, [6])
    assert passed is False, detail
    assert "signal" in detail
    # Tolerance is applied exactly: a one-unit gap passes atol=1 and fails atol=0.999.
    assert run_prefix_truncation_test(_big_next_present, bars, [6], atol=1.0)[0] is True
    assert run_prefix_truncation_test(_big_next_present, bars, [6], atol=0.999)[0] is False
    audit = audit_strategy_leakage(_big_next_present, bars)
    assert audit.prefix_truncation_passed is False
    assert audit.passed is False


def test_future_perturbation_exact_for_integers_above_2_pow_53() -> None:
    bars = _int_bars()
    passed, detail = run_future_perturbation_test(_big_next_integral, bars, [6], seed=42)
    assert passed is False, detail
    assert audit_strategy_leakage(_big_next_integral, bars).future_perturbation_passed is False


def test_determinism_exact_for_integers_above_2_pow_53() -> None:
    bars = _int_bars()
    calls = [0]

    def drifting(frame: pl.DataFrame) -> pl.DataFrame:
        calls[0] += 1
        return frame.select("ts", pl.lit(_BIG + calls[0] % 2, dtype=pl.Int64).alias("signal"))

    audit = audit_strategy_leakage(drifting, bars)
    assert audit.passed is False
    assert any(d.startswith("determinism: FAILED") for d in audit.details), audit.details


def test_decimal_signals_compare_exactly() -> None:
    bars = _int_bars()
    dtype = pl.Decimal(38, 2)

    def decimal_leak(frame: pl.DataFrame) -> pl.DataFrame:
        nxt = pl.col("close").shift(-1).is_not_null()
        values = [
            Decimal(10**20) + (Decimal("0.01") if flag else Decimal(0))
            for flag in frame.select(nxt).to_series().to_list()
        ]
        return frame.select("ts").with_columns(pl.Series("signal", values, dtype=dtype))

    passed, detail = run_prefix_truncation_test(decimal_leak, bars, [6])
    assert passed is False, detail
    assert run_prefix_truncation_test(decimal_leak, bars, [6], atol=0.01)[0] is True
    assert run_prefix_truncation_test(decimal_leak, bars, [6], atol=0.0099)[0] is False


# --------------------------------------------------------------------------------------
# M6: perturbation preserves the past exactly and keeps future bars valid
# --------------------------------------------------------------------------------------


def _record_perturbations(bars: pl.DataFrame, cut: int, seed: int = 42) -> list[pl.DataFrame]:
    seen: list[pl.DataFrame] = []

    def recorder(frame: pl.DataFrame) -> pl.DataFrame:
        seen.append(frame)
        return frame.select("ts", pl.col("close").alias("signal"))

    passed, detail = run_future_perturbation_test(recorder, bars, [cut], seed=seed)
    assert passed is True, detail
    perturbed = [f for f in seen if not f.equals(bars)]
    assert perturbed, "future rows were not perturbed"
    return perturbed


def _assert_past_exact_future_changed(
    bars: pl.DataFrame, frame: pl.DataFrame, cut: int, cols: tuple[str, ...]
) -> None:
    assert frame.schema == bars.schema
    past = pl.col("ts") <= cut
    assert frame.filter(past).equals(bars.filter(past))
    for col in cols:
        before = bars.filter(~past)[col].to_list()
        after = frame.filter(~past)[col].to_list()
        assert all(a != b for a, b in zip(before, after, strict=True)), col


@pytest.mark.parametrize("dtype", [pl.Int8, pl.UInt8, pl.Int16, pl.UInt64])
def test_perturbation_handles_narrow_integer_volume(dtype: pl.DataType) -> None:
    bars = _int_bars().with_columns(pl.Series("volume", list(range(100, 112))).cast(dtype))
    for frame in _record_perturbations(bars, 6):
        _assert_past_exact_future_changed(bars, frame, 6, ("volume",))
        future = frame.filter(pl.col("ts") > 6)["volume"]
        assert int(future.min()) >= 0  # type: ignore[arg-type]


def test_perturbation_preserves_decimal_prefix_exactly() -> None:
    dtype = pl.Decimal(25, 5)
    first = Decimal("18014398509481985.00000")
    volume = [first + Decimal(i) for i in range(12)]
    bars = _int_bars().with_columns(pl.Series("volume", volume, dtype=dtype))
    for frame in _record_perturbations(bars, 6):
        _assert_past_exact_future_changed(bars, frame, 6, ("volume",))
        assert frame["volume"][0] == first
        assert frame.schema["volume"] == dtype


@pytest.mark.parametrize(
    ("dtype", "lo", "hi"),
    [(pl.Int64, 50, 50), (pl.Int64, 100, 100), (pl.Int8, 120, 127), (pl.UInt8, 0, 3)],
)
def test_perturbation_keeps_ohlc_ordering(dtype: pl.DataType, lo: int, hi: int) -> None:
    n = 12
    rows_open = [hi if i % 2 else lo for i in range(n)]
    rows_close = [lo if i % 2 else hi for i in range(n)]
    bars = pl.DataFrame(
        {
            "ts": pl.Series(list(range(1, n + 1)), dtype=pl.Int64),
            "open": pl.Series(rows_open).cast(dtype),
            "high": pl.Series([hi] * n).cast(dtype),
            "low": pl.Series([lo] * n).cast(dtype),
            "close": pl.Series(rows_close).cast(dtype),
            "volume": pl.Series([7] * n).cast(dtype),
        }
    )
    for seed in (42, 7, 123):
        for frame in _record_perturbations(bars, 6, seed):
            _assert_past_exact_future_changed(bars, frame, 6, ("open", "high", "low", "close"))
            fut = frame.filter(pl.col("ts") > 6)
            lower = pl.min_horizontal("open", "close")
            upper = pl.max_horizontal("open", "close")
            ok = fut.select((pl.col("low") <= lower) & (lower <= upper) & (upper <= pl.col("high")))
            assert ok.to_series().all(), fut
            if lo == hi:  # equal prices stay equal
                assert fut.select(pl.col("low") == pl.col("high")).to_series().all()


@pytest.mark.parametrize(
    ("ohl_dtype", "close_dtype", "prices"),
    [
        pytest.param(pl.UInt8, pl.UInt8, (0, 102, 103, 255), id="uint8"),
        pytest.param(pl.Int8, pl.Int8, (0, 102, 103, 127), id="int8"),
        pytest.param(pl.Int64, pl.Float64, (101, 102, 103.0, 104), id="mixed"),
    ],
)
def test_leakage_audit_handles_bounded_and_mixed_prices(
    ohl_dtype: pl.DataType, close_dtype: pl.DataType, prices: tuple[int, int, int | float, int]
) -> None:
    low, open_, close, high = prices
    n = 12
    bars = pl.DataFrame(
        {
            "ts": range(1, n + 1),
            "low": pl.Series([low] * n, dtype=ohl_dtype),
            "open": pl.Series([open_] * n, dtype=ohl_dtype),
            "close": pl.Series([close] * n, dtype=close_dtype),
            "high": pl.Series([high] * n, dtype=ohl_dtype),
        }
    )

    def causal(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select("ts", pl.col("close").shift(1).alias("signal"))

    def lookahead(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select("ts", pl.col("close").shift(-1).alias("signal"))

    accepted = audit_strategy_leakage(causal, bars)
    assert accepted.passed, accepted.details
    rejected = audit_strategy_leakage(lookahead, bars)
    assert not rejected.passed
    assert not rejected.prefix_truncation_passed
    assert not rejected.future_perturbation_passed
    assert any("future_perturbation: FAILED cut=" in detail for detail in rejected.details)

    columns = ("low", "open", "close", "high")
    for frame in _record_perturbations(bars, 6):
        _assert_past_exact_future_changed(bars, frame, 6, columns)
        for lo, op, cl, hi in frame.filter(pl.col("ts") > 6).select(*columns).iter_rows():
            assert lo <= op <= cl <= hi


def test_leakage_audit_keeps_prefix_failure_when_future_check_cannot_run() -> None:
    bars = _int_bars().select("ts").with_columns(pl.Series("value", range(12)))

    def lookahead(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select("ts", pl.col("value").shift(-1).alias("signal"))

    audit = audit_strategy_leakage(lookahead, bars)
    assert not audit.passed
    assert not audit.prefix_truncation_passed
    assert not audit.future_perturbation_passed
    assert any("prefix_truncation: FAILED cut=" in detail for detail in audit.details)
    assert any(
        "future_perturbation: INCOMPLETE" in detail and "ValueError" in detail
        for detail in audit.details
    )


def test_perturbation_keeps_float_ohlc_ordering_with_equal_prices() -> None:
    bars = _int_bars().with_columns(
        pl.col("close").alias("open"), pl.col("close").alias("high"), pl.col("close").alias("low")
    )
    for frame in _record_perturbations(bars, 6):
        fut = frame.filter(pl.col("ts") > 6)
        assert (
            fut.select(
                (pl.col("open") == pl.col("high"))
                & (pl.col("low") == pl.col("close"))
                & (pl.col("open") == pl.col("close"))
            )
            .to_series()
            .all()
        )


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


@pytest.mark.parametrize("filename", ["bars.parquet", "strategy.py", "spec.json"])
@pytest.mark.parametrize("entrypoint", ["build_docker_cmd", "run_strategy"])
def test_multiply_linked_inputs_are_policy_denied(
    tmp_path: Path, filename: str, entrypoint: str
) -> None:
    paths = _sandbox_inputs(tmp_path)
    sources = (paths["data_dir"] / "bars.parquet", paths["strategy_file"], paths["spec_file"])
    source = next(path for path in sources if path.name == filename)
    alias = tmp_path / "fixture-alias"
    os.link(source, alias)
    assert source.stat().st_nlink == 2

    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))
    if entrypoint == "build_docker_cmd":
        with pytest.raises(ZoneAccessDeniedError, match="hard link"):
            runner.build_docker_cmd(**paths)
    else:
        result = runner.run_strategy(**paths)
        assert result.status == "POLICY_DENIED", result
        assert "hard link" in result.stderr_snippet
        assert result.signals_path is None
        assert list(paths["output_dir"].iterdir()) == []


def test_staging_rechecks_link_count_on_open_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _sandbox_inputs(tmp_path)
    source = (paths["data_dir"] / "bars.parquet").resolve()
    alias = tmp_path / "late-fixture-alias"
    real_open = os.open

    def open_with_link(path: Path, flags: int, mode: int = 0o777) -> int:
        fd = real_open(path, flags, mode)
        if path == source:
            try:
                os.link(source, alias)
            except OSError:
                os.close(fd)
                raise
        return fd

    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))
    stages_before = _stage_dirs()
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", open_with_link)
        result = runner.run_strategy(**paths)

    assert alias.samefile(source)
    assert result.status == "POLICY_DENIED", result
    assert "hard link" in result.stderr_snippet
    assert result.signals_path is None
    assert list(paths["output_dir"].iterdir()) == []
    assert _stage_dirs() == stages_before


def _dir_link(link: Path, target: Path) -> None:
    """Directory junction on Windows (no admin needed), directory symlink elsewhere."""
    if sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.fixture
def dir_links() -> Iterator[Callable[[Path, Path], None]]:
    """Create directory redirects and remove the links (never their targets) afterwards."""
    made: list[Path] = []

    def make(link: Path, target: Path) -> None:
        _dir_link(link, target)
        made.append(link)

    yield make
    for link in reversed(made):
        if sys.platform == "win32":
            os.rmdir(link)
        else:
            link.unlink()


def _stage_dirs() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob(f"{STAGE_PREFIX}*")}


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
    assert cmd[-2] == "--"  # nothing after the separator can be parsed as a docker option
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
        nested = tmp_path / "data2"
        nested.mkdir()
        (nested / "bars.parquet").write_bytes(b"x")
        runner.build_docker_cmd(**_with(paths, data_dir=nested, output_dir=nested))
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
    with pytest.raises(ZoneAccessDeniedError):  # bars.parquet that is a directory
        odd = tmp_path / "odd"
        (odd / "bars.parquet").mkdir(parents=True)
        runner.build_docker_cmd(**_with(paths, data_dir=odd))

    result = runner.run_strategy(**_with(paths, data_dir=tmp_path / "missing"))
    assert result.status == "POLICY_DENIED"
    assert result.signals_path is None


# --------------------------------------------------------------------------------------
# B1: only the approved bars file is staged and mounted
# --------------------------------------------------------------------------------------


def _protected_siblings(data_dir: Path) -> None:
    for name in ("sealed", "secrets", "sealed_vault"):
        (data_dir / name).mkdir()
        (data_dir / name / "probe.txt").write_text(f"MARKER-{name}", encoding="utf-8")


def test_docker_cmd_refuses_data_dir_with_protected_descendants(tmp_path: Path) -> None:
    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))
    paths = _sandbox_inputs(tmp_path)
    _protected_siblings(paths["data_dir"])
    with pytest.raises(ZoneAccessDeniedError, match="only bars.parquet"):
        runner.build_docker_cmd(**paths)

    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "bars.parquet").write_bytes(b"x")
    (extra / "notes.txt").write_text("unrelated", encoding="utf-8")
    with pytest.raises(ZoneAccessDeniedError, match="only bars.parquet"):
        runner.build_docker_cmd(**_with(paths, data_dir=extra))


@pytest.mark.parametrize(
    "rel",
    [
        "secrets",
        "secrets/data",
        "Secrets",
        "x/sealed/data",
        "x/SEALED_VAULT",
    ],
)
def test_unconfigured_secrets_and_sealed_directories_rejected(tmp_path: Path, rel: str) -> None:
    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))
    paths = _sandbox_inputs(tmp_path)
    data = tmp_path / rel
    data.mkdir(parents=True)
    _make_bars(10).write_parquet(data / "bars.parquet")
    with pytest.raises(ZoneAccessDeniedError):
        runner.build_docker_cmd(**_with(paths, data_dir=data))
    result = runner.run_strategy(**_with(paths, data_dir=data))
    assert result.status == "POLICY_DENIED"

    strategy = tmp_path / "secrets_strategy" / "secrets"
    strategy.mkdir(parents=True)
    (strategy / "s.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ZoneAccessDeniedError):
        runner.build_docker_cmd(
            data_dir=paths["data_dir"],
            strategy_file=strategy / "s.py",
            spec_file=paths["spec_file"],
            output_dir=paths["output_dir"],
        )


def test_redirected_data_paths_rejected(
    tmp_path: Path, dir_links: Callable[[Path, Path], None]
) -> None:
    zone_map = _isolated_zone_map(tmp_path)
    runner = DockerTierARunner(zone_map=zone_map)
    paths = _sandbox_inputs(tmp_path)

    # data_dir itself is a redirect to an otherwise clean directory.
    linked = tmp_path / "linked_data"
    dir_links(linked, paths["data_dir"])
    with pytest.raises(ZoneAccessDeniedError, match="link|reparse"):
        runner.build_docker_cmd(**_with(paths, data_dir=linked))
    assert runner.run_strategy(**_with(paths, data_dir=linked)).status == "POLICY_DENIED"

    # an ancestor of data_dir is a redirect.
    real_parent = tmp_path / "real_parent"
    (real_parent / "data").mkdir(parents=True)
    _make_bars(10).write_parquet(real_parent / "data" / "bars.parquet")
    via = tmp_path / "via"
    dir_links(via, real_parent)
    with pytest.raises(ZoneAccessDeniedError, match="link|reparse"):
        runner.build_docker_cmd(**_with(paths, data_dir=via / "data"))

    # a nested redirect inside data_dir to synthetic Zone C never passes command checks.
    zone_c = zone_map[ZoneId.ZONE_C].root / "vault"
    zone_c.mkdir(parents=True)
    (zone_c / "probe.txt").write_text("MARKER-zone-c", encoding="utf-8")
    nested = tmp_path / "nested"
    nested.mkdir()
    _make_bars(10).write_parquet(nested / "bars.parquet")
    dir_links(nested / "redirect", zone_c)
    with pytest.raises(ZoneAccessDeniedError):
        runner.build_docker_cmd(**_with(paths, data_dir=nested))

    # an output directory reached through a redirect is refused too.
    out_real = tmp_path / "out_real"
    out_real.mkdir()
    out_link = tmp_path / "out_link"
    dir_links(out_link, out_real)
    with pytest.raises(ZoneAccessDeniedError, match="link|reparse"):
        runner.build_docker_cmd(**_with(paths, output_dir=out_link))


# --------------------------------------------------------------------------------------
# M1: configuration is validated strictly before any argv is built
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "memory",
    ["0", "0b", "0k", "0m", "0g", "0G", "000m", "-1g", "1b", "1k", "4g", "3073m", "1.5g", "", "g"],
)
def test_memory_limit_rejects_zero_tiny_huge_and_malformed(memory: str) -> None:
    with pytest.raises(PolicyViolationError):
        SandboxConfig(memory_limit=memory)


@pytest.mark.parametrize("memory", ["3g", "3G", "3072m", "256m", "1048576k", "1073741824"])
def test_memory_limit_accepts_bounded_quantities(memory: str) -> None:
    assert SandboxConfig(memory_limit=memory).memory_limit == memory


@pytest.mark.parametrize("field", ["cpus", "memory_limit", "pids_limit", "timeout_sec"])
@pytest.mark.parametrize("value", [True, False])
def test_config_rejects_booleans(field: str, value: bool) -> None:
    with pytest.raises(PolicyViolationError):
        SandboxConfig(**{field: cast(Any, value)})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cpus", "0"),
        ("cpus", "-1"),
        ("cpus", "nan"),
        ("cpus", "inf"),
        ("cpus", "1e1"),
        ("cpus", "4"),
        ("cpus", 2.0),
        ("pids_limit", 0),
        ("pids_limit", 100_000),
        ("timeout_sec", 0),
        ("timeout_sec", 10**9),
        ("polars_max_threads", 0),
        ("polars_max_threads", 64),
    ],
)
def test_config_rejects_out_of_bounds_values(field: str, value: object) -> None:
    with pytest.raises(PolicyViolationError):
        SandboxConfig(**{field: cast(Any, value)})


@pytest.mark.parametrize(
    "tag",
    [
        "--privileged",
        "--help",
        "-v",
        "-",
        "",
        "img tag",
        "img\ttag",
        "img:tag\n",
        "img:tag\x00",
        "Img:latest",
        "img:-tag",
        "img:tag;rm",
        "img@sha256:short",
        "img@sha256:" + "a" * 32,
        "img@sha256:" + "a" * 65,
        "img@sha384:" + "a" * 64,
        "img@sha512:" + "a" * 96,
        "/img",
        "img/",
        "a" * 300,
        True,
    ],
)
def test_image_tag_rejects_option_injection_and_invalid_references(tag: object) -> None:
    with pytest.raises(PolicyViolationError):
        SandboxConfig(image_tag=cast(Any, tag))


@pytest.mark.parametrize(
    "tag",
    [
        "quant-os-tier-a:latest",
        "quant-os-tier-a",
        "registry.local:5000/team/img:1.0",
        "localhost/x__y.z-w:Tag_1.2",
        "img@sha256:" + "a" * 64,
        "img@sha384:" + "b" * 96,
        "img@sha512:" + "c" * 128,
    ],
)
def test_image_tag_accepts_valid_references(tag: str) -> None:
    assert SandboxConfig(image_tag=tag).image_tag == tag


def test_runner_revalidates_a_tampered_config(tmp_path: Path) -> None:
    config = SandboxConfig()
    object.__setattr__(config, "memory_limit", "0g")
    with pytest.raises(PolicyViolationError):
        DockerTierARunner(config, zone_map=_isolated_zone_map(tmp_path))
    with pytest.raises(PolicyViolationError):
        DockerTierARunner(cast(Any, "not-a-config"), zone_map=_isolated_zone_map(tmp_path))


# --------------------------------------------------------------------------------------
# Fake docker CLI (no daemon): run via Popen, cleanup via run
# --------------------------------------------------------------------------------------


def _write_ok_outputs(out: Path, *, signals: pl.DataFrame | None = None) -> None:
    frame = signals if signals is not None else _make_bars(5).select("ts", "close")
    frame.write_parquet(out / "signals.parquet")
    (out / "run_meta.json").write_text(json.dumps({"status": "OK"}), encoding="utf-8")


class _FakeProc:
    def __init__(self, rc: int, stderr: bytes, *, hang: bool) -> None:
        self.stderr = io.BytesIO(stderr)
        self.returncode: int | None = None
        self._rc = rc
        self._hang = hang
        self.killed = False

    def wait(self, timeout: float | None = None) -> int:
        if self._hang:
            raise subprocess.TimeoutExpired("docker", timeout or 0.0)
        self.returncode = self._rc
        return self._rc

    def kill(self) -> None:
        self.killed = True
        self._hang = False
        self._rc = -9

    def poll(self) -> int | None:
        return self.returncode


class _FakeDocker:
    """Records docker CLI calls and simulates what a container left in /output."""

    def __init__(self, out: Path, *, mode: str) -> None:
        self.out = out
        self.mode = mode
        self.calls: list[list[str]] = []
        self.data_listing: list[str] = []
        self.mounted_strategy = b""
        self.proc: _FakeProc | None = None

    def run(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(list(cmd))
        assert cmd[:2] != ["docker", "run"], "docker run must stream through Popen"
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    def popen(self, cmd: list[str], **kwargs: Any) -> _FakeProc:
        self.calls.append(list(cmd))
        assert "capture_output" not in kwargs
        assert kwargs.get("stdout") is subprocess.DEVNULL
        assert kwargs.get("stderr") is subprocess.PIPE
        mounts: dict[str, str] = {}
        for i, tok in enumerate(cmd):
            if tok == "-v":
                host, target, _mode = cmd[i + 1].rsplit(":", 2)
                mounts[target] = host
        data_src = Path(mounts["/input/data"])
        self.data_listing = sorted(os.listdir(data_src))
        self.mounted_strategy = Path(mounts["/input/strategy.py"]).read_bytes()
        rc, hang, out = 0, False, self.out
        mode = self.mode
        if mode in {"timeout", "oom", "error", "no_meta"}:
            (out / "signals.parquet").write_bytes(b"PAR1-partial")
            rc = {"timeout": 0, "oom": 137, "error": 1, "no_meta": 0}[mode]
            hang = mode == "timeout"
        elif mode == "ok":
            _write_ok_outputs(out)
        elif mode == "dir_signals_error":
            (out / "signals.parquet" / "sub").mkdir(parents=True)
            (out / "signals.parquet" / "sub" / "inner.bin").write_bytes(b"x")
            rc = 1
        elif mode == "dir_signals_ok":
            (out / "signals.parquet").mkdir()
            (out / "run_meta.json").write_text('{"status": "OK"}', encoding="utf-8")
        elif mode == "deep_meta":
            _write_ok_outputs(out)
            (out / "run_meta.json").write_text("[" * 1500 + "]" * 1500, encoding="utf-8")
        elif mode == "deep_meta_object":
            _write_ok_outputs(out)
            deep = '{"status": "OK", "x": ' + '{"a": ' * 100 + "1" + "}" * 100 + "}"
            (out / "run_meta.json").write_text(deep, encoding="utf-8")
        elif mode == "huge_meta":
            _write_ok_outputs(out)
            pad = "x" * (2 * 1024 * 1024)
            (out / "run_meta.json").write_text(json.dumps({"status": "OK", "pad": pad}), "utf-8")
        elif mode == "bad_utf8_meta":
            _write_ok_outputs(out)
            (out / "run_meta.json").write_bytes(b'{"status": "\xff"}')
        elif mode == "null_ts":
            sig = pl.DataFrame({"ts": pl.Series([None, None], dtype=pl.Int64), "s": [1.0, 2.0]})
            _write_ok_outputs(out, signals=sig)
        elif mode == "bool_ts":
            _write_ok_outputs(out, signals=pl.DataFrame({"ts": [True, False], "s": [1.0, 2.0]}))
        elif mode == "garbage_parquet":
            (out / "signals.parquet").write_bytes(b"not a parquet file at all")
            (out / "run_meta.json").write_text('{"status": "OK"}', encoding="utf-8")
        elif mode == "readonly_partial":
            partial = out / "signals.parquet"
            partial.write_bytes(b"PAR1-partial")
            os.chmod(partial, stat.S_IREAD)
            rc = 1
        else:  # pragma: no cover - test bug
            raise AssertionError(mode)
        self.proc = _FakeProc(rc, b"fake stderr from " + mode.encode(), hang=hang)
        return self.proc


def _patch_docker(monkeypatch: pytest.MonkeyPatch, fake: _FakeDocker) -> None:
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(subprocess, "Popen", fake.popen)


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
    _patch_docker(monkeypatch, fake)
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
        assert fake.proc is not None and fake.proc.killed
        assert result.exit_code == -1
        assert "fake stderr from timeout" in result.stderr_snippet
    if mode == "oom":
        assert result.exit_code == 137


@pytest.mark.parametrize(
    ("code", "on_host"),
    [
        (0xC0000142, True),  # docker.exe itself could not load
        (None, True),  # the host refused to create the process
        (0x42, False),  # all that a container keeps of exit code 0xC0000142
        (125, False),  # the daemon's, or the strategy's own: the parent cannot tell
        (0xC0000005, False),  # docker.exe crashed, maybe after the strategy ran
    ],
)
def test_only_a_docker_cli_that_never_ran_is_a_host_start_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int | None, on_host: bool
) -> None:
    def popen(cmd: list[str], **_: Any) -> _FakeProc:
        if code is None:
            raise OSError("not enough memory")
        return _FakeProc(code, b"host_start_failed", hang=False)

    monkeypatch.setattr(subprocess, "Popen", popen)
    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))
    result = runner.run_strategy(**_sandbox_inputs(tmp_path))
    assert result.status == "RUNTIME_ERROR" and result.host_start_failed is on_host


def test_a_host_error_after_the_docker_cli_started_is_not_a_start_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Unwaitable(_FakeProc):
        def wait(self, timeout: float | None = None) -> int:
            raise OSError("the handle is invalid")

    proc = Unwaitable(0, b"", hang=False)
    monkeypatch.setattr(subprocess, "Popen", lambda *_, **__: proc)
    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))
    result = runner.run_strategy(**_sandbox_inputs(tmp_path))
    assert result.status == "RUNTIME_ERROR" and "the handle is invalid" in result.stderr_snippet
    assert proc.killed and result.host_start_failed is False


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("dir_signals_error", "RUNTIME_ERROR"),
        ("dir_signals_ok", "POLICY_DENIED"),
        ("deep_meta", "RUNTIME_ERROR"),
        ("deep_meta_object", "RUNTIME_ERROR"),
        ("huge_meta", "RUNTIME_ERROR"),
        ("bad_utf8_meta", "RUNTIME_ERROR"),
        ("null_ts", "RUNTIME_ERROR"),
        ("bool_ts", "RUNTIME_ERROR"),
        ("garbage_parquet", "RUNTIME_ERROR"),
        ("readonly_partial", "RUNTIME_ERROR"),
    ],
)
def test_malformed_outputs_yield_diagnostic_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, status: str
) -> None:
    paths = _sandbox_inputs(tmp_path)
    _patch_docker(monkeypatch, _FakeDocker(paths["output_dir"], mode=mode))
    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))

    result = runner.run_strategy(**paths)

    assert result.status == status, result.stderr_snippet
    assert result.signals_path is None
    assert f"fake stderr from {mode}" in result.stderr_snippet
    assert list(paths["output_dir"].iterdir()) == []  # everything the container left is gone


def test_run_stages_only_bars_and_cleans_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dir_links: Callable[[Path, Path], None]
) -> None:
    zone_map = _isolated_zone_map(tmp_path)
    paths = _sandbox_inputs(tmp_path)
    _protected_siblings(paths["data_dir"])
    zone_c = zone_map[ZoneId.ZONE_C].root / "vault"
    zone_c.mkdir(parents=True)
    dir_links(paths["data_dir"] / "redirect", zone_c)
    fake = _FakeDocker(paths["output_dir"], mode="ok")
    _patch_docker(monkeypatch, fake)
    before = _stage_dirs()

    result = DockerTierARunner(zone_map=zone_map).run_strategy(**paths)

    assert result.status == "OK", result.stderr_snippet
    assert result.signals_path == paths["output_dir"] / "signals.parquet"
    assert fake.data_listing == ["bars.parquet"]
    assert fake.mounted_strategy == paths["strategy_file"].read_bytes()
    run_cmd = next(c for c in fake.calls if c[:2] == ["docker", "run"])
    data_mount = next(m for m in run_cmd if m.endswith(":/input/data:ro"))
    assert paths["data_dir"].resolve().as_posix() not in data_mount
    assert STAGE_PREFIX in data_mount
    assert _stage_dirs() == before  # the staging directory was removed


def test_stage_is_removed_when_the_runner_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _sandbox_inputs(tmp_path)
    _patch_docker(monkeypatch, _FakeDocker(paths["output_dir"], mode="dir_signals_error"))
    before = _stage_dirs()
    result = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path)).run_strategy(**paths)
    assert result.status == "RUNTIME_ERROR"
    assert _stage_dirs() == before


def test_non_empty_output_dir_is_policy_denied(tmp_path: Path) -> None:
    paths = _sandbox_inputs(tmp_path)
    (paths["output_dir"] / "signals.parquet").write_bytes(b"stale")
    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))
    result = runner.run_strategy(**paths)
    assert result.status == "POLICY_DENIED"
    assert result.signals_path is None
    assert (paths["output_dir"] / "signals.parquet").read_bytes() == b"stale"  # never touched


def test_docker_cmd_refuses_populated_output_dir(tmp_path: Path) -> None:
    paths = _sandbox_inputs(tmp_path)
    marker = paths["output_dir"] / "secrets" / "probe.txt"
    marker.parent.mkdir()
    marker.write_text("fixture marker", encoding="utf-8")
    runner = DockerTierARunner(zone_map=_isolated_zone_map(tmp_path))

    with pytest.raises(PolicyViolationError, match="output_dir must be empty"):
        runner.build_docker_cmd(**paths)
    assert marker.read_text(encoding="utf-8") == "fixture marker"


# --------------------------------------------------------------------------------------
# M3: stderr is drained into a bounded tail, stdout is discarded
# --------------------------------------------------------------------------------------

_NOISY_CHILD = (
    "import os, sys, time\n"
    "chunk = b'x' * 65535 + b'\\n'\n"
    "for _ in range(int(sys.argv[1])):\n"
    "    os.write(1, chunk)\n"
    "    os.write(2, chunk)\n"
    "os.write(2, b'TAIL-MARKER\\n')\n"
    "time.sleep(float(sys.argv[2]))\n"
)


def _traced_peak(fn: Callable[[], object]) -> tuple[object, int]:
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        value = fn()
        return value, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("chunks", [16, 256])
def test_bounded_run_keeps_host_memory_flat(chunks: int) -> None:
    cmd = [sys.executable, "-c", _NOISY_CHILD, str(chunks), "0"]
    outcome, peak = _traced_peak(lambda: _run_bounded(cmd, timeout_sec=120))
    run = cast(Any, outcome)
    assert run.returncode == 0
    assert run.timed_out is False
    assert run.stderr_bytes == chunks * 65536 + len(b"TAIL-MARKER\n")
    assert run.stderr_tail.rstrip().endswith("TAIL-MARKER")
    assert len(run.stderr_tail) <= 4_000
    assert peak < 2 * 1024 * 1024, f"peak traced host bytes {peak} for {chunks * 64} KiB x2"


def test_bounded_run_timeout_kills_and_keeps_tail() -> None:
    cmd = [sys.executable, "-c", _NOISY_CHILD, "32", "600"]
    hooks: list[str] = []

    def on_timeout() -> str:
        hooks.append("rm")
        return "cleanup ok"

    started = time.monotonic()
    run = _run_bounded(cmd, timeout_sec=3, on_timeout=on_timeout)
    assert run.timed_out is True
    assert run.returncode is None
    assert hooks == ["rm"]
    assert "cleanup ok" in run.notes
    assert run.stderr_tail.rstrip().endswith("TAIL-MARKER")
    assert time.monotonic() - started < 60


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


def _leftover_containers() -> list[str]:
    found: list[str] = []
    for flt in ("label=quant-os.sandbox=tier-a", "name=quant-os-tier-a-", "name=tier_a"):
        proc = subprocess.run(
            ["docker", "ps", "-aq", "--filter", flt], capture_output=True, check=True
        )
        found += proc.stdout.decode("utf-8").split()
    return found


@pytest.fixture(scope="module")
def built_runner() -> Iterator[DockerTierARunner]:
    _docker_ready()
    runner = DockerTierARunner(SandboxConfig(timeout_sec=120))
    runner.build_image_if_needed(SANDBOX_DIR)
    yield runner
    assert _leftover_containers() == []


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


_VISIBILITY_STRATEGY = """
import os

import polars as pl


def _read(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            return "READ:" + fh.read().decode("utf-8", errors="replace")
    except OSError as exc:
        return type(exc).__name__


def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:
    seen = []
    for root, dirs, files in os.walk("/input", followlinks=True):
        seen += [os.path.join(root, n) for n in dirs + files]
    found = []
    for path in seen:
        if os.path.isfile(path) and "MAR" + "KER-" in _read(path):  # split: not in this source
            found.append(path)
    probes = {
        "tree": "|".join(sorted(seen)),
        "markers": "|".join(found) or "NONE",
        "sealed": _read("/input/data/sealed/probe.txt"),
        "secrets": _read("/input/data/secrets/probe.txt"),
        "redirect": _read("/input/data/redirect/probe.txt"),
    }
    return bars.select("ts", pl.col("close").alias("signal")).with_columns(
        [pl.lit(v).alias(k) for k, v in probes.items()]
    )
"""


@pytest.mark.docker
def test_docker_protected_siblings_and_redirects_are_invisible(
    built_runner: DockerTierARunner,
    tmp_path: Path,
    dir_links: Callable[[Path, Path], None],
) -> None:
    paths = _sandbox_inputs(tmp_path, _VISIBILITY_STRATEGY)
    _protected_siblings(paths["data_dir"])
    zone_c = tmp_path / "zone_c_like" / "vault"
    zone_c.mkdir(parents=True)
    (zone_c / "probe.txt").write_text("MARKER-zone-c", encoding="utf-8")
    dir_links(paths["data_dir"] / "redirect", zone_c)
    before = _stage_dirs()

    result = built_runner.run_strategy(**paths)

    assert result.status == "OK", result.stderr_snippet
    assert result.signals_path is not None
    row = pl.read_parquet(result.signals_path).row(0, named=True)
    assert row["tree"] == "|".join(
        sorted(
            ["/input/data", "/input/data/bars.parquet", "/input/strategy.py", "/input/spec.json"]
        )
    )
    assert row["markers"] == "NONE"
    for probe in ("sealed", "secrets", "redirect"):
        assert row[probe] == "FileNotFoundError", (probe, row[probe])
    assert _stage_dirs() == before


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


_MALFORMED_STRATEGIES = {
    "symlink_signals": (
        "import json, os\n\nimport polars as pl\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    with open('/output/run_meta.json', 'w', encoding='utf-8') as fh:\n"
        "        json.dump({'status': 'OK'}, fh)\n"
        "    os.symlink('run_meta.json', '/output/signals.parquet')\n"
        "    os._exit(0)\n"
    ),
    "dir_signals_raise": (
        "import os\n\nimport polars as pl\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    os.makedirs('/output/signals.parquet/sub')\n"
        "    with open('/output/signals.parquet/sub/inner.bin', 'wb') as fh:\n"
        "        fh.write(b'x')\n"
        "    raise RuntimeError('boom after mkdir')\n"
    ),
    "deep_meta": (
        "import os\n\nimport polars as pl\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    bars.select('ts', 'close').write_parquet('/output/signals.parquet')\n"
        "    with open('/output/run_meta.json', 'w', encoding='utf-8') as fh:\n"
        "        fh.write('[' * 1500 + ']' * 1500)\n"
        "    os._exit(0)\n"
    ),
    "null_ts_returned": (
        "import polars as pl\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    return bars.select(pl.lit(None, dtype=pl.Int64).alias('ts'),\n"
        "                       pl.col('close').shift(-1).alias('signal'))\n"
    ),
    "null_ts_bypass": (
        "import json, os\n\nimport polars as pl\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    bars.select(pl.lit(None, dtype=pl.Int64).alias('ts'), 'close')"
        ".write_parquet('/output/signals.parquet')\n"
        "    with open('/output/run_meta.json', 'w', encoding='utf-8') as fh:\n"
        "        json.dump({'status': 'OK'}, fh)\n"
        "    os._exit(0)\n"
    ),
}


@pytest.mark.docker
@pytest.mark.parametrize(
    ("case", "status", "exit_code"),
    [
        ("symlink_signals", "POLICY_DENIED", 0),
        ("dir_signals_raise", "RUNTIME_ERROR", 1),
        ("deep_meta", "RUNTIME_ERROR", 0),
        ("null_ts_returned", "RUNTIME_ERROR", 1),
        ("null_ts_bypass", "RUNTIME_ERROR", 0),
    ],
)
def test_docker_malformed_outputs_return_diagnostic_result(
    built_runner: DockerTierARunner, tmp_path: Path, case: str, status: str, exit_code: int
) -> None:
    paths = _sandbox_inputs(tmp_path, _MALFORMED_STRATEGIES[case])

    result = built_runner.run_strategy(**paths)

    assert result.status == status, result.stderr_snippet
    assert result.exit_code == exit_code, result.stderr_snippet
    assert result.signals_path is None
    assert list(paths["output_dir"].iterdir()) == []
    if case.startswith("null_ts"):
        assert "null" in result.stderr_snippet


@pytest.mark.docker
def test_docker_large_log_streams_keep_host_memory_bounded(
    built_runner: DockerTierARunner, tmp_path: Path
) -> None:
    src = (
        "import os\n\nimport polars as pl\n\n"
        "def compute_forecast(bars: pl.DataFrame) -> pl.DataFrame:\n"
        "    chunk = b'y' * 65535 + b'\\n'\n"
        "    for _ in range(256):\n"
        "        os.write(1, chunk)\n"
        "        os.write(2, chunk)\n"
        "    os.write(2, b'LOG-TAIL-MARKER\\n')\n"
        "    return bars.select('ts', pl.col('close').alias('signal'))\n"
    )
    paths = _sandbox_inputs(tmp_path, src)

    outcome, peak = _traced_peak(lambda: built_runner.run_strategy(**paths))
    result = cast(SandboxExecutionResult, outcome)

    assert result.status == "OK", result.stderr_snippet
    assert "LOG-TAIL-MARKER" in result.stderr_snippet
    assert len(result.stderr_snippet) <= 4_000
    assert peak < 4 * 1024 * 1024, f"host traced peak {peak} bytes for 32 MiB of logs"


@pytest.mark.docker
def test_docker_timeout_kills_container_and_discards_output(tmp_path: Path) -> None:
    _docker_ready()
    runner = DockerTierARunner(SandboxConfig(timeout_sec=15))
    runner.build_image_if_needed(SANDBOX_DIR)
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
    assert "container_removed=True" in result.stderr_snippet
    assert not (paths["output_dir"] / "signals.parquet").exists()
    assert _leftover_containers() == []


@pytest.mark.docker
def test_docker_memory_limit_oom_killed(tmp_path: Path) -> None:
    _docker_ready()
    runner = DockerTierARunner(SandboxConfig(memory_limit="256m", timeout_sec=120))
    runner.build_image_if_needed(SANDBOX_DIR)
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
