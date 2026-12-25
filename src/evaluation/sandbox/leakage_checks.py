"""Dynamic lookahead detection: prefix truncation, future perturbation, market clock (T1B_05).

Each check runs the strategy's signal function on controlled variants of the bars and
compares the outputs at timestamps ``<= t_cut``. They detect only the leaks the finite set
of cuts exercises; a pass is evidence, not proof (05 §5).

Signal functions take a bars frame with a ``ts`` column (``Datetime`` or integer epoch ms)
and return a frame that also carries a non-null ``ts`` (Datetime or integer, never
boolean); outputs are validated before any ``ts`` filter so invalid rows cannot vanish.
Rows are aligned on ``ts`` (and ``symbol`` when present); every other column must agree
exactly in its null/NaN mask and, for numeric columns, within ``atol`` (absolute, no
relative tolerance). Integer and decimal columns are compared as exact rationals; only
float columns go through Float64.

Future perturbation replaces only rows after the cut, keeps every dtype, keeps integer and
decimal values representable, and moves open/high/low/close of a bar together through one
monotone map so their ordering is preserved.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Context, Decimal
from fractions import Fraction

import numpy as np
import numpy.typing as npt
import polars as pl

from core.contracts import assert_market_clock
from core.exceptions import HostStartFailedError, LookaheadViolationError

__all__ = [
    "LEAKAGE_ATOL",
    "LeakageAuditResult",
    "audit_strategy_leakage",
    "run_future_perturbation_test",
    "run_prefix_truncation_test",
]

SignalFn = Callable[[pl.DataFrame], pl.DataFrame]

_TS = "ts"
LEAKAGE_ATOL = 1e-12  # absolute tolerance between two runs of the same strategy
_KEY_COLUMNS = (_TS, "symbol")
_PRICE_COLUMNS = ("open", "high", "low", "close")
_VOLUME_COLUMN = "volume"
_CLOCK_FIELDS = ("event_ms", "available_ms", "decision_ms", "execution_ms")
_CLOCK_PREFIXES = ("", "entry_", "exit_")
_MAX_REPORTED = 3
_MAX_DECIMAL_PRECISION = 38
_EXACT = Context(prec=200, Emax=999_999, Emin=-999_999)  # wide enough for any Decimal(38, s)
_INT_BOUNDS: tuple[tuple[pl.DataType, tuple[int, int]], ...] = (
    (pl.Int8(), (-(2**7), 2**7 - 1)),
    (pl.Int16(), (-(2**15), 2**15 - 1)),
    (pl.Int32(), (-(2**31), 2**31 - 1)),
    (pl.Int64(), (-(2**63), 2**63 - 1)),
    (pl.Int128(), (-(2**127), 2**127 - 1)),
    (pl.UInt8(), (0, 2**8 - 1)),
    (pl.UInt16(), (0, 2**16 - 1)),
    (pl.UInt32(), (0, 2**32 - 1)),
    (pl.UInt64(), (0, 2**64 - 1)),
)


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
    """Run the strategy and validate its timestamps before any ``ts`` filter can hide rows."""
    out = signal_fn(bars)
    if not isinstance(out, pl.DataFrame):
        raise TypeError(f"signal_fn must return a polars DataFrame, got {type(out).__name__}")
    if _TS not in out.columns:
        raise TypeError(f"signal_fn output must carry a '{_TS}' column")
    dtype = out.schema[_TS]
    if not (isinstance(dtype, pl.Datetime) or dtype.is_integer()):
        raise TypeError(f"signal_fn output '{_TS}' must be Datetime or integer ms, got {dtype}")
    nulls = out[_TS].null_count()
    if nulls:
        raise ValueError(f"signal_fn output '{_TS}' contains {nulls} null timestamps")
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


def _format_gap(gap: Fraction) -> str:
    return str(gap.numerator) if gap.denominator == 1 else f"{float(gap):.3e}"


def _compare_exact(a: pl.Series, b: pl.Series, atol: float) -> str | None:
    """Integers and decimals: exact rational differences, never rounded through Float64."""
    differs = (a != b).fill_null(False)  # same dtype and null mask: exact elementwise test
    if not differs.any():
        return None
    limit = Fraction(atol)  # exact value of the float tolerance
    gaps = [
        abs(Fraction(x) - Fraction(y))
        for x, y in zip(a.filter(differs).to_list(), b.filter(differs).to_list(), strict=True)
    ]
    bad = [g for g in gaps if g > limit]
    if not bad:
        return None
    return (
        f"numeric mismatch at {len(bad)} rows (max |diff|={_format_gap(max(bad))} > atol={atol:g})"
    )


def _compare_series(a: pl.Series, b: pl.Series, atol: float) -> str | None:
    if a.dtype != b.dtype:
        return f"dtype differs ({a.dtype} vs {b.dtype})"
    null_a, null_b = a.is_null().to_numpy(), b.is_null().to_numpy()
    if not np.array_equal(null_a, null_b):
        return f"null mask differs at {int((null_a != null_b).sum())} rows"
    if a.dtype.is_integer() or a.dtype.is_decimal():
        return _compare_exact(a, b, atol)
    if not a.dtype.is_float():
        if a.equals(b, check_dtypes=True, null_equal=True):
            return None
        return f"values differ at {int((a != b).fill_null(False).sum())} rows"

    valid = ~null_a  # Float32/Float64: widening to Float64 is exact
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
    atol: float = LEAKAGE_ATOL,
    full: pl.DataFrame | None = None,
) -> tuple[bool, str]:
    """``signal_fn(bars[ts <= cut])`` must equal ``signal_fn(bars)[ts <= cut]`` for each cut.

    ``full`` is the output for the whole ``bars`` when the caller already has it.

    The truncated run is compared whole: a row it emits after the cut (which the full run
    would not place there) is a mismatch, not something to filter away.
    """
    _check_atol(atol)
    ts_ms = _ts_ms(bars, "bars")
    cuts = _check_cuts(cut_timestamps_ms, ts_ms)
    full = _call(signal_fn, bars) if full is None else full
    failures: list[str] = []
    for cut in cuts:
        truncated = _call(signal_fn, bars.filter(pl.Series(ts_ms <= cut)))
        diffs = _compare_frames(truncated, _upto(full, cut, "signals"), atol)
        failures.extend(f"cut={cut}: {d}" for d in diffs)
    return _summarise("prefix_truncation", failures, len(cuts))


# --------------------------------------------------------------------------------------
# Future perturbation
# --------------------------------------------------------------------------------------


def _integer_bounds(dtype: pl.DataType) -> tuple[int, int]:
    """Representable range of an integer dtype, or of a decimal in units of its scale."""
    if dtype.is_decimal():
        precision = getattr(dtype, "precision", None) or _MAX_DECIMAL_PRECISION
        top = 10 ** int(precision) - 1
        return -top, top
    for candidate, (lo, hi) in _INT_BOUNDS:
        if dtype == candidate:
            return lo, hi
    raise ValueError(f"unsupported integer dtype for perturbation: {dtype}")


def _decimal_scale(dtype: pl.DataType) -> int:
    return int(getattr(dtype, "scale", 0) or 0)


def _to_units(value: object, scale: int) -> int:
    """Exact integer representation (value * 10**scale) of an int or Decimal cell."""
    if isinstance(value, Decimal):
        units = value.scaleb(scale, context=_EXACT)
        if units != units.to_integral_value(context=_EXACT):
            raise ValueError(f"decimal {value} has more than {scale} fractional digits")
        return int(units)
    if isinstance(value, int):
        return value
    raise TypeError(f"expected int or Decimal, got {type(value).__name__}")


def _row_bump(row: list[int], lo_bound: int, hi_bound: int, size: float, sign: int) -> int:
    """Shared shift that keeps the row in range, or zero if there is no room.

    Rows that start non-negative stay non-negative; the magnitude is ``size`` (5-25%) of
    the row's smallest absolute value, at least one unit, clipped to the available room.
    """
    lo, hi = min(row), max(row)
    floor = 0 if lo >= 0 else lo_bound
    room_down, room_up = lo - floor, hi_bound - hi
    want = max(1, int(min(abs(v) for v in row) * size))
    if sign > 0:
        return min(want, room_up) if room_up > 0 else -min(want, room_down)
    return -min(want, room_down) if room_down > 0 else min(want, room_up)


def _remap_row(
    row: dict[str, Fraction], bounds: tuple[int, int], size: float, sign: int
) -> dict[str, int]:
    """Map each distinct price to an ordered grid point shared by all columns."""
    values = sorted(set(row.values()))
    lower, upper = bounds
    if values[0] >= 0:
        lower = max(lower, 0)
    if upper - lower >= len(values) + 1:
        lower += 1
        upper -= 1

    # Adjacent grid points leave room to move the whole row even at both bounds.
    gaps = len(values) - 1
    width = min(gaps, upper - lower)
    offsets = [i * width // max(1, gaps) for i in range(len(values))]
    last_start = upper - width
    bump = max(1, int(abs(values[0]) * Fraction(size)))
    preferred = min(max(round(values[0]) + sign * bump, lower), last_start)
    choices = last_start - lower + 1
    starts = (
        lower + (preferred - lower + sign * i) % choices
        for i in range(min(choices, len(values) + 1))
    )
    # Each distinct price can forbid at most one start. On a very narrow grid,
    # use the start that changes the most prices.
    forbidden = [
        value.numerator - offset
        for value, offset in zip(values, offsets, strict=True)
        if value.denominator == 1
    ]
    start = min(starts, key=forbidden.count)
    if forbidden.count(start) == len(values):
        raise ValueError("cannot move a price on the shared representable grid")
    remapped = dict(zip(values, (start + offset for offset in offsets), strict=True))
    return {col: remapped[value] for col, value in row.items()}


def _shared_price_grid(dtypes: Sequence[pl.DataType]) -> tuple[int, tuple[int, int]]:
    """Return units per price and the bounds of an exact grid common to the dtypes."""
    floats = [dtype for dtype in dtypes if dtype.is_float()]
    exact = [dtype for dtype in dtypes if not dtype.is_float()]
    # Decimal and binary floats both represent multiples of 2**(-scale) exactly
    # within the float's significand limit. Integers force a scale of zero.
    scale = min((_decimal_scale(dtype) for dtype in exact), default=0)
    units_per_price = (2 if floats else 10) ** scale
    bounds = []
    for dtype in exact:
        lower, upper = _integer_bounds(dtype)
        denominator = 10 ** _decimal_scale(dtype)
        first = -(-lower * units_per_price // denominator)
        last = upper * units_per_price // denominator
        bounds.append((first, last))
    for dtype in floats:
        limit = 2 ** (24 if dtype == pl.Float32 else 53)
        bounds.append((-limit, limit))
    return units_per_price, (max(lo for lo, _ in bounds), min(hi for _, hi in bounds))


def _perturb_mixed_prices(
    bars: pl.DataFrame,
    dtypes: dict[str, pl.DataType],
    future: npt.NDArray[np.bool_],
    sizes: npt.NDArray[np.float64],
    signs: npt.NDArray[np.int64],
) -> dict[str, pl.Series]:
    units_per_price, bounds = _shared_price_grid(list(dtypes.values()))
    values = {col: bars[col].to_list() for col in dtypes}
    for i in np.flatnonzero(future):
        row = {
            col: Fraction(cells[i]) * units_per_price
            for col, cells in values.items()
            if cells[i] is not None
        }
        if not row:
            continue
        for col, units in _remap_row(row, bounds, float(sizes[i]), int(signs[i])).items():
            dtype = dtypes[col]
            if dtype.is_decimal():
                values[col][i] = _EXACT.divide(Decimal(units), Decimal(units_per_price))
            elif dtype.is_float():
                values[col][i] = units / units_per_price
            else:
                values[col][i] = units
    return {col: pl.Series(col, cells, dtype=dtypes[col]) for col, cells in values.items()}


def _perturb_group(
    bars: pl.DataFrame,
    cols: list[str],
    future: npt.NDArray[np.bool_],
    rng: np.random.Generator,
) -> dict[str, pl.Series]:
    """Perturb the future rows of ``cols`` with one shared monotone map per row.

    A monotone map applied to every column of a row keeps any ordering among them, so
    ``low <= min(open, close) <= max(open, close) <= high`` survives. Floats share a
    positive factor ``1 ± [5%, 25%]``; integers and decimals share a non-zero additive
    shift in exact units of the dtype that never leaves its representable range. Rows
    with mixed dtypes or no room to shift use an ordered remap onto a shared grid.
    """
    n = bars.height
    sizes = rng.uniform(0.05, 0.25, n)
    signs = rng.choice(np.array([-1, 1]), n)
    schema = bars.schema
    dtypes = {col: schema[col] for col in cols}
    for col, dtype in dtypes.items():
        if not dtype.is_numeric():
            raise ValueError(f"bars.{col} must be numeric to perturb, got {dtype}")
    if len(set(dtypes.values())) > 1:
        return _perturb_mixed_prices(bars, dtypes, future, sizes, signs)

    dtype = dtypes[cols[0]]
    if dtype.is_float():
        factor = pl.Series(np.where(future, 1.0 + sizes * signs, 1.0))
        return {c: (bars[c].cast(pl.Float64) * factor).cast(dtype).alias(c) for c in cols}

    scale = _decimal_scale(dtype) if dtype.is_decimal() else 0
    lo_bound, hi_bound = _integer_bounds(dtype)
    values = {c: bars[c].to_list() for c in cols}
    shifted: dict[str, list[object]] = {c: list(v) for c, v in values.items()}
    for i in np.flatnonzero(future):
        units = {c: _to_units(values[c][i], scale) for c in cols if values[c][i] is not None}
        if not units:
            continue
        size, sign = float(sizes[i]), int(signs[i])
        bump = _row_bump(list(units.values()), lo_bound, hi_bound, size, sign)
        if bump:
            remapped = {c: u + bump for c, u in units.items()}
        else:
            remapped = _remap_row(
                {c: Fraction(u) for c, u in units.items()}, (lo_bound, hi_bound), size, sign
            )
        for c, new in remapped.items():
            shifted[c][i] = (
                Decimal(new).scaleb(-scale, context=_EXACT) if dtype.is_decimal() else new
            )
    return {c: pl.Series(c, shifted[c], dtype=dtype) for c in cols}


def _perturb_future(
    bars: pl.DataFrame, future: npt.NDArray[np.bool_], rng: np.random.Generator
) -> pl.DataFrame:
    """Perturb every OHLCV value after the cut; rows at or before it stay bit-identical.

    Prices move together per bar, volume independently.
    """
    prices = [c for c in _PRICE_COLUMNS if c in bars.columns]
    has_volume = _VOLUME_COLUMN in bars.columns
    if not prices and not has_volume:
        raise ValueError("bars must contain at least one of open/high/low/close/volume")
    replaced: dict[str, pl.Series] = {}
    if prices:
        replaced.update(_perturb_group(bars, prices, future, rng))
    if has_volume:
        replaced.update(_perturb_group(bars, [_VOLUME_COLUMN], future, rng))
    mask = pl.Series(future)
    perturbed = bars.with_columns(
        pl.when(mask).then(series).otherwise(pl.col(name)).alias(name)
        for name, series in replaced.items()
    )
    past = ~mask
    if perturbed.schema != bars.schema or not perturbed.filter(past).equals(bars.filter(past)):
        raise RuntimeError("future perturbation altered the dtype or a row at/before the cut")
    return perturbed


def run_future_perturbation_test(
    signal_fn: SignalFn,
    bars: pl.DataFrame,
    cut_timestamps_ms: list[int],
    *,
    seed: int = 42,
    atol: float = LEAKAGE_ATOL,
    full: pl.DataFrame | None = None,
) -> tuple[bool, str]:
    """Perturbing OHLCV strictly after each cut must not move any signal at ``ts <= cut``.

    ``full`` is the output for the unchanged ``bars`` when the caller already has it.
    """
    _check_atol(atol)
    ts_ms = _ts_ms(bars, "bars")
    cuts = _check_cuts(cut_timestamps_ms, ts_ms)
    rng = np.random.default_rng(seed)
    baseline = _call(signal_fn, bars) if full is None else full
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
    cuts_ms: list[int] | None = None,
    signals: pl.DataFrame | None = None,
) -> LeakageAuditResult:
    """Run prefix truncation, future perturbation, determinism and market clock checks.

    ``cuts_ms`` replaces the ``n_cuts`` evenly spaced cuts. ``signals`` is the output the
    caller is going to use: every other run is then compared with exactly that one.
    """
    if isinstance(n_cuts, bool) or not isinstance(n_cuts, int) or n_cuts < 1:
        raise ValueError(f"n_cuts must be a positive integer, got {n_cuts!r}")
    cuts = _default_cuts(_ts_ms(bars, "bars"), n_cuts) if cuts_ms is None else cuts_ms
    details: list[str] = [f"cuts_ms={cuts}"]

    first = _call(signal_fn, bars) if signals is None else _call(lambda _: signals, bars)
    second = _call(signal_fn, bars)
    nondeterminism = _compare_frames(first, second, 0.0)
    deterministic = not nondeterminism
    details.append(
        "determinism: OK"
        if deterministic
        else "determinism: FAILED " + "; ".join(nondeterminism[:_MAX_REPORTED])
    )

    prefix_ok, prefix_detail = run_prefix_truncation_test(signal_fn, bars, cuts, full=signals)
    try:
        future_ok, future_detail = run_future_perturbation_test(
            signal_fn, bars, cuts, seed=seed, full=signals
        )
    except HostStartFailedError:
        raise  # not the strategy's doing, so there is nothing to report about it
    except Exception as exc:  # noqa: BLE001 - strategy code can raise arbitrary exceptions
        future_ok = False
        future_detail = f"future_perturbation: INCOMPLETE ({type(exc).__name__}: {exc})"
    clock_ok, clock_detail = _check_market_clock(first)
    details.extend([prefix_detail, future_detail, clock_detail])

    return LeakageAuditResult(
        passed=deterministic and prefix_ok and future_ok and clock_ok,
        prefix_truncation_passed=prefix_ok,
        future_perturbation_passed=future_ok,
        entry_exit_clock_passed=clock_ok,
        details=details,
    )
