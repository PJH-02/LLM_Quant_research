"""Dynamic lookahead detection: prefix truncation, future perturbation, market clock (T1B_05).

Each check runs the strategy's signal function on controlled variants of the bars and
compares the outputs at timestamps ``<= t_cut``. They detect only the leaks the finite set
of cuts exercises; a pass is evidence, not proof (05 §5).

Signal functions take a bars frame with a ``ts`` column (``Datetime`` or integer epoch ms)
and return a frame that also carries ``ts``. Rows are aligned on ``ts`` (and ``symbol``
when present); every other column must agree exactly in its null/NaN mask and, for numeric
columns, within ``atol`` (absolute, no relative tolerance).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
import polars as pl

from core.contracts import assert_market_clock
from core.exceptions import LookaheadViolationError

__all__ = [
    "LeakageAuditResult",
    "audit_strategy_leakage",
    "run_future_perturbation_test",
    "run_prefix_truncation_test",
]

SignalFn = Callable[[pl.DataFrame], pl.DataFrame]

_TS = "ts"
_KEY_COLUMNS = (_TS, "symbol")
_PRICE_COLUMNS = ("open", "high", "low", "close")
_VOLUME_COLUMN = "volume"
_CLOCK_FIELDS = ("event_ms", "available_ms", "decision_ms", "execution_ms")
_CLOCK_PREFIXES = ("", "entry_", "exit_")
_MAX_REPORTED = 3


@dataclass(frozen=True)
class LeakageAuditResult:
    passed: bool
    prefix_truncation_passed: bool
    future_perturbation_passed: bool
    entry_exit_clock_passed: bool
    details: list[str]


# --------------------------------------------------------------------------------------
# Input validation
# --------------------------------------------------------------------------------------


def _ts_ms_expr(frame: pl.DataFrame, what: str) -> pl.Expr:
    if _TS not in frame.columns:
        raise ValueError(f"{what} must have a '{_TS}' column")
    dtype = frame.schema[_TS]
    if isinstance(dtype, pl.Datetime):
        return pl.col(_TS).dt.epoch("ms")
    if dtype.is_integer():
        return pl.col(_TS).cast(pl.Int64)
    raise ValueError(f"{what}.{_TS} must be Datetime or integer epoch ms, got {dtype}")


def _ts_ms(frame: pl.DataFrame, what: str) -> npt.NDArray[np.int64]:
    expr = _ts_ms_expr(frame, what)
    values = frame.select(expr).to_series()
    if values.null_count():
        raise ValueError(f"{what}.{_TS} contains nulls")
    return values.cast(pl.Int64).to_numpy()


def _check_atol(atol: float) -> None:
    if isinstance(atol, bool) or not isinstance(atol, (int, float)) or not math.isfinite(atol):
        raise ValueError(f"atol must be a finite non-negative number, got {atol!r}")
    if atol < 0:
        raise ValueError(f"atol must be a finite non-negative number, got {atol!r}")


def _check_cuts(cut_timestamps_ms: Sequence[int], ts_ms: npt.NDArray[np.int64]) -> list[int]:
    """Every cut must leave at least one bar on or before it and one bar after it."""
    if not cut_timestamps_ms:
        raise ValueError("cut_timestamps_ms must not be empty")
    if ts_ms.size == 0:
        raise ValueError("bars must not be empty")
    first, last = int(ts_ms.min()), int(ts_ms.max())
    cuts: list[int] = []
    for cut in cut_timestamps_ms:
        if isinstance(cut, bool) or not isinstance(cut, (int, np.integer)):
            raise TypeError(f"cut timestamps must be integer epoch ms, got {cut!r}")
        if not first <= int(cut) < last:
            raise ValueError(
                f"cut {cut} must satisfy first_ts <= cut < last_ts ({first}..{last}); "
                "otherwise the check compares nothing"
            )
        cuts.append(int(cut))
    return cuts


def _call(signal_fn: SignalFn, bars: pl.DataFrame) -> pl.DataFrame:
    out = signal_fn(bars)
    if not isinstance(out, pl.DataFrame):
        raise TypeError(f"signal_fn must return a polars DataFrame, got {type(out).__name__}")
    if _TS not in out.columns:
        raise TypeError(f"signal_fn output must carry a '{_TS}' column")
    return out


def _upto(frame: pl.DataFrame, cut: int, what: str) -> pl.DataFrame:
    return frame.filter(_ts_ms_expr(frame, what) <= cut)


# --------------------------------------------------------------------------------------
# Frame comparison
# --------------------------------------------------------------------------------------


def _compare_frames(left: pl.DataFrame, right: pl.DataFrame, atol: float) -> list[str]:
    """Return human-readable differences between two signal frames (empty if equal)."""
    if set(left.columns) != set(right.columns):
        return [f"columns differ: {sorted(left.columns)} vs {sorted(right.columns)}"]
    if left.height != right.height:
        return [f"row count differs: {left.height} vs {right.height}"]
    keys = [c for c in _KEY_COLUMNS if c in left.columns]
    left = left.sort(keys, maintain_order=True, nulls_last=True)
    right = right.sort(keys, maintain_order=True, nulls_last=True)
    if not left.select(keys).equals(right.select(keys)):
        return [f"timestamps/keys {keys} are not aligned"]

    diffs: list[str] = []
    for col in left.columns:
        if col in keys:
            continue
        diff = _compare_series(left[col], right[col], atol)
        if diff is not None:
            diffs.append(f"column '{col}': {diff}")
    return diffs


def _compare_series(a: pl.Series, b: pl.Series, atol: float) -> str | None:
    if a.dtype != b.dtype:
        return f"dtype differs ({a.dtype} vs {b.dtype})"
    null_a, null_b = a.is_null().to_numpy(), b.is_null().to_numpy()
    if not np.array_equal(null_a, null_b):
        return f"null mask differs at {int((null_a != null_b).sum())} rows"
    if not a.dtype.is_numeric():
        if a.equals(b, check_dtypes=True, null_equal=True):
            return None
        return f"values differ at {int((a != b).fill_null(False).sum())} rows"

    valid = ~null_a
    x = a.cast(pl.Float64).to_numpy()[valid]
    y = b.cast(pl.Float64).to_numpy()[valid]
    nan_x, nan_y = np.isnan(x), np.isnan(y)
    if not np.array_equal(nan_x, nan_y):
        return f"NaN mask differs at {int((nan_x != nan_y).sum())} rows"
    finite = ~nan_x
    x, y = x[finite], y[finite]
    same = x == y  # equal infinities compare equal here
    gap = np.zeros_like(x)
    gap[~same] = np.abs(x[~same] - y[~same])  # finite or +inf: NaNs were masked out above
    bad = gap > atol
    if bad.any():
        worst = float(gap[bad].max())
        return f"numeric mismatch at {int(bad.sum())} rows (max |diff|={worst:.3e} > atol={atol:g})"
    return None


def _summarise(name: str, failures: list[str], n_cuts: int) -> tuple[bool, str]:
    if not failures:
        return True, f"{name}: OK ({n_cuts} cuts identical within atol)"
    shown = "; ".join(failures[:_MAX_REPORTED])
    more = f" (+{len(failures) - _MAX_REPORTED} more)" if len(failures) > _MAX_REPORTED else ""
    return False, f"{name}: FAILED {shown}{more}"


# --------------------------------------------------------------------------------------
# Prefix truncation
# --------------------------------------------------------------------------------------


def run_prefix_truncation_test(
    signal_fn: SignalFn,
    bars: pl.DataFrame,
    cut_timestamps_ms: list[int],
    *,
    atol: float = 1e-12,
) -> tuple[bool, str]:
    """``signal_fn(bars[ts <= cut])`` must equal ``signal_fn(bars)[ts <= cut]`` for each cut."""
    _check_atol(atol)
    ts_ms = _ts_ms(bars, "bars")
    cuts = _check_cuts(cut_timestamps_ms, ts_ms)
    full = _call(signal_fn, bars)
    failures: list[str] = []
    for cut in cuts:
        truncated = _call(signal_fn, bars.filter(pl.Series(ts_ms <= cut)))
        diffs = _compare_frames(_upto(truncated, cut, "signals"), _upto(full, cut, "signals"), atol)
        failures.extend(f"cut={cut}: {d}" for d in diffs)
    return _summarise("prefix_truncation", failures, len(cuts))


# --------------------------------------------------------------------------------------
# Future perturbation
# --------------------------------------------------------------------------------------


def _perturb_future(
    bars: pl.DataFrame, future: npt.NDArray[np.bool_], rng: np.random.Generator
) -> pl.DataFrame:
    """Scale every bar after the cut by a non-trivial random factor.

    Prices share one positive factor per bar, so ``low <= open/close <= high`` survives;
    volume gets its own. Factors lie in ``±[5%, 25%]`` so the change is never negligible.
    Rows at or before the cut are left bit-identical.
    """
    n = bars.height

    def factors() -> npt.NDArray[np.float64]:
        size = rng.uniform(0.05, 0.25, n) * rng.choice(np.array([-1.0, 1.0]), n)
        return np.where(future, 1.0 + size, 1.0)

    price_f, volume_f = factors(), factors()
    exprs: list[pl.Expr] = []
    for col, f in [*((c, price_f) for c in _PRICE_COLUMNS), (_VOLUME_COLUMN, volume_f)]:
        if col not in bars.columns:
            continue
        dtype = bars.schema[col]
        if dtype.is_float():
            exprs.append((pl.col(col) * pl.Series(f)).cast(dtype).alias(col))
        elif dtype.is_integer():
            bump = np.where(future, rng.integers(1, 1_000, n), 0)
            exprs.append((pl.col(col) + pl.Series(bump)).cast(dtype).alias(col))
        elif dtype.is_decimal():
            exprs.append((pl.col(col).cast(pl.Float64) * pl.Series(f)).cast(dtype).alias(col))
        else:
            raise ValueError(f"bars.{col} must be numeric to perturb, got {dtype}")
    if not exprs:
        raise ValueError("bars must contain at least one of open/high/low/close/volume")
    return bars.with_columns(exprs)


def run_future_perturbation_test(
    signal_fn: SignalFn,
    bars: pl.DataFrame,
    cut_timestamps_ms: list[int],
    *,
    seed: int = 42,
    atol: float = 1e-12,
) -> tuple[bool, str]:
    """Perturbing OHLCV strictly after each cut must not move any signal at ``ts <= cut``."""
    _check_atol(atol)
    ts_ms = _ts_ms(bars, "bars")
    cuts = _check_cuts(cut_timestamps_ms, ts_ms)
    rng = np.random.default_rng(seed)
    baseline = _call(signal_fn, bars)
    failures: list[str] = []
    for cut in cuts:
        perturbed = _call(signal_fn, _perturb_future(bars, ts_ms > cut, rng))
        diffs = _compare_frames(
            _upto(perturbed, cut, "signals"), _upto(baseline, cut, "signals"), atol
        )
        failures.extend(f"cut={cut}: {d}" for d in diffs)
    return _summarise("future_perturbation", failures, len(cuts))


# --------------------------------------------------------------------------------------
# Entry/exit market clock
# --------------------------------------------------------------------------------------


def _clock_ms(frame: pl.DataFrame, col: str) -> pl.Series:
    dtype = frame.schema[col]
    if isinstance(dtype, pl.Datetime):
        return frame[col].dt.epoch("ms")
    if dtype.is_integer():
        return frame[col].cast(pl.Int64)
    raise ValueError(f"clock column {col} must be Datetime or integer epoch ms, got {dtype}")


def _check_market_clock(signals: pl.DataFrame) -> tuple[bool, str]:
    """Validate ``event <= available <= decision < execution`` on every clock set present."""
    failures: list[str] = []
    present: dict[str, dict[str, pl.Series]] = {}
    for prefix in _CLOCK_PREFIXES:
        names = [f"{prefix}{f}" for f in _CLOCK_FIELDS]
        found = [n for n in names if n in signals.columns]
        if not found:
            continue
        if len(found) != len(names):
            missing = sorted(set(names) - set(found))
            failures.append(f"incomplete market clock '{prefix or 'signal'}': missing {missing}")
            continue
        try:
            present[prefix] = {f: _clock_ms(signals, n) for f, n in zip(_CLOCK_FIELDS, names)}
        except ValueError as exc:
            failures.append(str(exc))

    for prefix, clock in present.items():
        label = prefix.rstrip("_") or "signal"
        for i, row in enumerate(zip(*(clock[f] for f in _CLOCK_FIELDS), strict=True)):
            if any(v is None for v in row):
                failures.append(f"{label} clock row {i} has null timestamps")
                break
            try:
                assert_market_clock(*(int(v) for v in row))
            except LookaheadViolationError as exc:
                failures.append(f"{label} clock row {i}: {exc}")
                break

    if "entry_" in present and "exit_" in present:
        early = present["exit_"]["decision_ms"] < present["entry_"]["execution_ms"]
        if early.fill_null(True).any():
            failures.append(
                f"exit decided before entry executed at {int(early.fill_null(True).sum())} rows"
            )

    if failures:
        return False, "entry_exit_clock: FAILED " + "; ".join(failures[:_MAX_REPORTED])
    if not present:
        return True, "entry_exit_clock: no market-clock columns in signal output (vacuous)"
    sets = ", ".join(p.rstrip("_") or "signal" for p in present)
    return True, f"entry_exit_clock: OK ({sets}; {signals.height} rows)"


# --------------------------------------------------------------------------------------
# Audit
# --------------------------------------------------------------------------------------


def _default_cuts(ts_ms: npt.NDArray[np.int64], n_cuts: int) -> list[int]:
    unique = np.unique(ts_ms)
    if unique.size < 2:
        raise ValueError("leakage audit needs bars at two or more distinct timestamps")
    last_index = unique.size - 2  # a cut must leave at least one later bar
    idx = sorted(
        {min(last_index, round(k * (unique.size - 1) / (n_cuts + 1))) for k in range(1, n_cuts + 1)}
    )
    return [int(unique[i]) for i in idx]


def audit_strategy_leakage(
    signal_fn: SignalFn,
    bars: pl.DataFrame,
    *,
    n_cuts: int = 5,
    seed: int = 42,
) -> LeakageAuditResult:
    """Run prefix truncation, future perturbation, determinism and market clock checks."""
    if isinstance(n_cuts, bool) or not isinstance(n_cuts, int) or n_cuts < 1:
        raise ValueError(f"n_cuts must be a positive integer, got {n_cuts!r}")
    cuts = _default_cuts(_ts_ms(bars, "bars"), n_cuts)
    details: list[str] = [f"cuts_ms={cuts}"]

    first, second = _call(signal_fn, bars), _call(signal_fn, bars)
    nondeterminism = _compare_frames(first, second, 0.0)
    deterministic = not nondeterminism
    details.append(
        "determinism: OK"
        if deterministic
        else "determinism: FAILED " + "; ".join(nondeterminism[:_MAX_REPORTED])
    )

    prefix_ok, prefix_detail = run_prefix_truncation_test(signal_fn, bars, cuts)
    future_ok, future_detail = run_future_perturbation_test(signal_fn, bars, cuts, seed=seed)
    clock_ok, clock_detail = _check_market_clock(first)
    details.extend([prefix_detail, future_detail, clock_detail])

    return LeakageAuditResult(
        passed=deterministic and prefix_ok and future_ok and clock_ok,
        prefix_truncation_passed=prefix_ok,
        future_perturbation_passed=future_ok,
        entry_exit_clock_passed=clock_ok,
        details=details,
    )
