"""Deterministic Crypto monitoring panels and Zone A exposure accounting."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite, sqrt
from pathlib import Path
from statistics import mean, pstdev
from typing import Any, Literal, Protocol, cast, runtime_checkable

import polars as pl
import yaml

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge, SealedAccessError
from core.contracts import LedgerProtocol, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError

_IS_START = datetime(2022, 1, 1, tzinfo=UTC)
_CUTOFF = datetime(2025, 1, 1, tzinfo=UTC)
_MILLISECOND = timedelta(milliseconds=1)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_INT_WINDOW = re.compile(r"[+-]?[0-9]+", re.ASCII)
_UTC_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}(?::\d{2}(?:[.,](?P<frac>\d+))?)?"
    r"(?P<tz>[Zz]|[+-]00:?00(?::?00(?:[.,](?P<tzfrac>\d+))?)?)",
    re.ASCII,
)
_UTC_PRECISION_ERROR = "Window timestamps must be UTC with millisecond precision or coarser"
_RULE = "top_k_abs_z(3)"
_MAJORS = frozenset({"BTC", "BTCUSDT", "BTC-USDT", "ETH", "ETHUSDT", "ETH-USDT"})
# Every archive column a panel reads; the rest is dropped before two years are held at once.
_PANEL_COLUMNS = frozenset(
    {
        "symbol", "ts", "available_ms", "high", "low", "close", "volume",
        "funding_rate", "open_interest", "basis", "basis_bp", "is_funding_settlement",
        "listing_event", "delisting_event", "is_listed", "is_delisted",
    }
)  # fmt: skip
_SESSION_BUCKET_COUNTS = {"utc_hour": 24, "weekday": 7, "funding_settlement": 3}


@dataclass(frozen=True)
class ObservationRecord:
    query_id: str
    panel_id: str
    is_notable: bool
    z_score: float | None
    evaluated_cells: int
    visible_cells: int
    selection_rule: str
    payload: dict[str, Any]


@runtime_checkable
class _ObservationLedger(LedgerProtocol, Protocol):
    @property
    def zone(self) -> ZoneId: ...

    def insert_record(
        self,
        table: str,
        record: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> int: ...


def _zone_a_ledger(ledger: LedgerProtocol) -> _ObservationLedger:
    if not isinstance(ledger, _ObservationLedger) or ledger.zone != ZoneId.ZONE_A:
        raise PolicyViolationError("Observation requires a Zone A ledger with table inserts")
    return ledger


def _utc(value: object, *, end: bool = False) -> datetime:
    if not isinstance(value, str):
        raise TypeError("Window endpoints must be ISO dates or UTC timestamps")
    date_only = _ISO_DATE.fullmatch(value) is not None
    if not date_only:
        match = _UTC_TIMESTAMP.fullmatch(value)
        if match is None:
            raise ValueError(_UTC_PRECISION_ERROR)
        # fromisoformat can discard digits in both fractions before we can inspect them.
        fraction = match["frac"] or ""
        offset_fraction = match["tzfrac"] or ""
        if any(digit != "0" for digit in fraction[3:]) or any(
            digit != "0" for digit in offset_fraction
        ):
            raise ValueError(_UTC_PRECISION_ERROR)
        if match["tz"] == "z":
            value = value[:-1] + "Z"

    timestamp = datetime.fromisoformat(value)
    if date_only:
        timestamp = timestamp.replace(tzinfo=UTC)
        if end:
            timestamp += timedelta(days=1) - _MILLISECOND
    if timestamp.utcoffset() != timedelta(0) or timestamp.microsecond % 1000:
        raise ValueError(_UTC_PRECISION_ERROR)
    return timestamp


def _month_windows(start: datetime, end: datetime) -> Iterator[tuple[datetime, datetime]]:
    while start <= end:
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(
            day=1,
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        yield start, min(end, next_month - _MILLISECOND)
        start = next_month


def _split_by_symbol(
    months: Iterable[pl.DataFrame], end: datetime
) -> tuple[pl.DataFrame, dict[str, pl.DataFrame]]:
    """Split monthly bars into one ``ts``-ordered frame per symbol, plus the empty schema.

    Two discovery years of one-minute bars do not fit in memory as one sorted table next to
    its per-symbol copy, so each month is reduced to the panel columns and split on arrival.
    """
    pieces: dict[str, list[pl.DataFrame]] = {}
    schemas: list[pl.DataFrame] = []
    end_ms = (end - datetime(1970, 1, 1, tzinfo=UTC)) // _MILLISECOND
    for month in months:
        frame = month.select(column for column in month.columns if column in _PANEL_COLUMNS)
        schemas.append(frame.clear().drop("symbol"))
        parts = frame.partition_by("symbol", as_dict=True, include_key=False)
        for key, part in parts.items():
            pieces.setdefault(cast(str, key[0]), []).append(part)
    empty = pl.concat(schemas, how="diagonal_relaxed")
    close = pl.col("close").cast(pl.Float64)
    change = (close / close.shift(1) - 1).alias("_return")
    by_symbol: dict[str, pl.DataFrame] = {}
    for symbol in sorted(pieces):
        # Each symbol's monthly pieces are released as soon as they are joined.
        bars = pl.concat([empty, *pieces.pop(symbol)], how="diagonal_relaxed").sort("ts")
        if "available_ms" in empty.columns:
            # After the join: rows of a month without the column count as unavailable.
            available = pl.col("available_ms")
            bars = bars.filter(available <= end_ms, available >= pl.col("ts").dt.epoch("ms"))
        if bars.height:
            by_symbol[symbol] = bars.with_columns(change)
    return empty.with_columns(change), by_symbol


def _loaded_months(
    bridge: CryptoLegacyDataBridge,
    dataset: str,
    venue: str,
    start: datetime,
    end: datetime,
) -> Iterator[tuple[pl.DataFrame, str]]:
    if end >= _CUTOFF:
        raise SealedAccessError("Requested time exceeds the Zone A cutoff")
    if start > end or start < datetime(2020, 1, 1, tzinfo=UTC):
        raise ValueError("Invalid Campaign 1 observation window")
    for lower, upper in _month_windows(start, end):
        logical: Literal["discovery", "is"] = "discovery" if lower < _IS_START else "is"
        yield (
            bridge.load_bars_window(
                dataset,
                venue,
                logical_window=logical,
                start_utc=lower.isoformat(),
                end_utc=upper.isoformat(),
            ),
            lower.strftime("%Y-%m"),
        )


def _scope(
    bars: pl.DataFrame,
    *,
    dataset: str,
    venue: str,
    version: str,
    month: str,
    source: str,
) -> dict[str, Any]:
    instruments = bars["symbol"].drop_nulls().unique().sort().to_list()
    return {
        "dataset_id": dataset,
        "dataset_version": version,
        "venue": venue,
        "instrument_set_hash": canonical_json_hash({"instruments": instruments}),
        "month_bucket": month,
        "zone": ZoneId.ZONE_A.value,
        "source_kind": source,
        "data_accessed": True,
    }


def _record_exposure(
    ledger: _ObservationLedger,
    query_id: str,
    scope: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    exposure_id = canonical_json_hash({"query_id": query_id, "scope": scope})
    ledger.insert_record(
        "exposures",
        {
            "exposure_id": exposure_id,
            "evidence_scope_json": scope,
            "source": scope["source_kind"],
            "payload_json": {"query_id": query_id, **payload},
        },
        idempotency_key=exposure_id,
    )


@dataclass(frozen=True)
class _Panel:
    name: str
    instruments: str | list[str]
    transform: str
    window: list[str | int]
    statistic: str
    soft_diagnostic_only: bool = False


@dataclass(frozen=True)
class _Cell:
    symbol: str
    window: str | int
    value: float | None
    metrics: dict[str, Any]


def _window_key(window: str | int) -> str | int:
    if isinstance(window, bool) or not isinstance(window, (str, int)):
        raise TypeError(f"Panel window must be a string or integer: {window!r}")
    if isinstance(window, int):
        return window
    normalized = window.strip()
    if not normalized:
        raise ValueError("Panel window must be non-empty")
    if _INT_WINDOW.fullmatch(normalized):
        return int(normalized)
    return normalized


def _policy(path: Path) -> tuple[str, str, list[_Panel]]:
    policy = yaml.safe_load(path.read_text(encoding="utf-8"))
    dataset, venue = policy["dataset"], policy["venue"]
    panels = []
    for item in policy["panels"]:
        if item["notable_rule"] != {"top_k_abs_z": 3}:
            raise ValueError("Fixed monitoring requires top_k_abs_z of 3")
        raw_windows = item["window"]
        if not isinstance(raw_windows, list):
            raise TypeError(f"Panel windows must be a list: {item['name']}")
        panel = _Panel(
            name=item["name"],
            instruments=item["instruments"],
            transform=item["transform"],
            window=[_window_key(window) for window in raw_windows],
            statistic=item["statistic"],
            soft_diagnostic_only=item.get("soft_diagnostic_only", False),
        )
        if not panel.window or len(set(panel.window)) != len(panel.window):
            raise ValueError(f"Panel windows must be nonempty and unique: {panel.name}")
        panels.append(panel)
    if len({panel.name for panel in panels}) != len(panels):
        raise ValueError("Fixed monitoring panel names must be unique")
    return str(dataset), str(venue), panels


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and isfinite(value) else None


def _tail(series: pl.Series) -> float | None:
    return _number(series[-1]) if len(series) else None


def _rolling_z(value: pl.Expr, window: int) -> pl.Expr:
    return (value - value.rolling_mean(window).shift(1)) / value.rolling_std(window).shift(1)


def _paired_returns(bars: pl.DataFrame, reference: pl.DataFrame) -> pl.DataFrame:
    return bars.select("ts", "_return").join(
        reference.select("ts", pl.col("_return").alias("_major")),
        on="ts",
        how="left",
    )


def _same_sign_recently(residual: pl.Series, window: int, latest: float) -> dict[str, Any]:
    """Persistence of the latest residual: share of the trailing window sharing its sign."""
    recent = residual.tail(window).drop_nulls()
    recent = recent.filter(recent.is_finite())
    evidence: dict[str, Any] = {"n_obs": len(recent)}
    if latest and len(recent):
        evidence["sign_consistency"] = cast(
            float, (recent.sign() == (1 if latest > 0 else -1)).mean()
        )
    return evidence


def _correlation_persistence(paired: pl.DataFrame, window: int, overall: float) -> dict[str, Any]:
    """Sample size and whether both halves of the history agree with the correlation sign."""
    lagged = paired.select(
        pl.col("_return"), pl.col("_major").shift(window).alias("_lagged")
    ).drop_nulls()
    evidence: dict[str, Any] = {"n_obs": lagged.height}
    half = lagged.height // 2
    if overall and half >= 2:
        halves = [
            _number(part.select(pl.corr("_return", "_lagged")).item())
            for part in (lagged.head(half), lagged.tail(half))
        ]
        evidence["subperiod_consistent"] = all(
            part is not None and part * overall > 0 for part in halves
        )
    return evidence


def _relationship_metrics(
    bars: pl.DataFrame,
    references: dict[str, pl.DataFrame],
    transform: str,
    window: int,
) -> tuple[float | None, dict[str, Any]]:
    measurements: dict[str, float] = {}
    evidence: list[dict[str, Any]] = []
    for symbol, reference in references.items():
        paired = _paired_returns(bars, reference)
        response, major = pl.col("_return"), pl.col("_major")
        if transform == "past_major_returns":
            value = _number(paired.select(pl.corr(response, major.shift(window))).item())
            if value is not None:
                measurements[f"{symbol}_correlation"] = value
                evidence.append(_correlation_persistence(paired, window, value))
            continue
        if transform == "large_btc_moves" and not symbol.upper().startswith("BTC"):
            continue
        beta = pl.rolling_cov(response, major, window_size=window) / major.rolling_var(window)
        if transform == "large_btc_moves":
            shortfall = (major * beta.shift(1) - response) * major.sign()
            extreme = _rolling_z(major.abs(), window)
            event = extreme.is_finite() & (extreme >= 2)
            # Calculate beta on the full history before selecting event rows.
            value = _number(paired.select(shortfall.filter(event).mean()).item())
            measurements[f"{symbol}_events"] = float(paired.select(event.sum()).item())
            if value is not None:
                measurements[f"{symbol}_shortfall"] = value
                evidence.append(_persistence(paired.select(shortfall.filter(event)).to_series()))
            continue
        if transform == "rolling_relationship_break":
            correlation = pl.rolling_corr(response, major, window_size=window)
            for name, expr in (("correlation_change", correlation), ("beta_change", beta)):
                value = _tail(paired.select((expr - expr.shift(window)).alias(name))[name])
                if value is not None:
                    measurements[f"{symbol}_{name}"] = value
            continue
        residual = paired.select((response - beta.shift(1) * major).alias("residual"))["residual"]
        value = _tail(residual)
        prior = _tail(residual.shift(window))
        if value is not None:
            measurements[f"{symbol}_residual"] = value
            evidence.append(_same_sign_recently(residual, window, value))
        if prior is not None:
            measurements[f"{symbol}_prior_residual"] = prior
    if transform == "large_btc_moves":
        scores = [value for key, value in measurements.items() if key.endswith("_shortfall")]
    elif transform == "major_beta_residual":
        scores = [
            value
            for key, value in measurements.items()
            if key.endswith("_residual") and not key.endswith("_prior_residual")
        ]
        prior_scores = [
            value for key, value in measurements.items() if key.endswith("_prior_residual")
        ]
        if prior_scores:
            measurements["prior_residual"] = mean(prior_scores)
    else:
        scores = list(measurements.values())
    score = mean(scores) if scores else None
    if scores and transform == "rolling_relationship_break":
        score = sqrt(mean(value**2 for value in scores))
    return score, {**measurements, **_combined_persistence(evidence)}


def _session(bars: pl.DataFrame, symbol: str, window: str) -> list[_Cell]:
    if window == "utc_hour":
        key = pl.col("ts").dt.hour()
    elif window == "weekday":
        key = pl.col("ts").dt.weekday()
    elif window == "funding_settlement":
        if "is_funding_settlement" not in bars.columns:
            return []
        direction = pl.when(pl.col("is_funding_settlement")).then(pl.lit("settlement"))
        key = (
            direction.when(pl.col("is_funding_settlement").shift(-1))
            .then(pl.lit("before"))
            .when(pl.col("is_funding_settlement").shift(1))
            .then(pl.lit("after"))
        )
    else:
        raise ValueError(f"Unknown session window: {window}")
    groups = (
        bars.group_by(key.alias("bucket"))
        .agg(
            pl.col("_return").mean().alias("mean_return"),
            pl.col("_return").std().alias("volatility"),
            pl.col("_return").count().alias("n_obs"),
            (pl.col("_return").sign() == pl.col("_return").mean().sign())
            .mean()
            .alias("sign_consistency"),
        )
        .filter(pl.col("bucket").is_not_null())
        .sort("bucket")
        .to_dicts()
    )
    return [
        _Cell(symbol, f"{window}:{group['bucket']}", _number(group["mean_return"]), _bucket(group))
        for group in groups
    ]


def _bucket(group: dict[str, Any]) -> dict[str, Any]:
    mean_return = _number(group["mean_return"])
    metrics: dict[str, Any] = {
        "mean_return": mean_return,
        "volatility": _number(group["volatility"]),
        "n_obs": int(group["n_obs"]),
    }
    consistency = _number(group["sign_consistency"])
    if mean_return and consistency is not None:
        metrics["sign_consistency"] = consistency
    return metrics


def _cost_to_move(
    bars: pl.DataFrame,
    window: str,
    tick_bp: float | None,
) -> tuple[float | None, dict[str, Any]]:
    if tick_bp is None:
        return None, {}
    prior = bars.select(pl.col("ts").dt.offset_by(window), pl.col("close").alias("_prior"))
    movement = (
        bars.select("ts", "close")
        .join(prior, on="ts", how="inner")
        .select(
            (pl.col("close") / pl.col("_prior") - 1).abs().alias("move"),
        )["move"]
    )
    cost = (10 + 2 * tick_bp) / 10_000
    median = _number(movement.median())
    p75 = _number(movement.quantile(0.75, interpolation="linear"))
    moves = movement.drop_nulls()
    metrics: dict[str, Any] = {
        "round_trip_cost": cost,
        "median_over_cost": median / cost if median is not None else None,
        "p75_over_cost": p75 / cost if p75 is not None else None,
        "n_obs": len(moves),
    }
    if median is not None and len(moves):
        # Share of moves on the same side of the round-trip cost as the median move.
        same_side = (moves > cost) if median > cost else (moves <= cost)
        metrics["sign_consistency"] = cast(float, same_side.mean())
    return median / cost if median is not None else None, metrics


def _measured_panel(
    bars: pl.DataFrame,
    transform: str,
    window: int,
) -> tuple[float | None, dict[str, Any]]:
    if transform == "funding_basis_and_oi":
        fields = ["funding_rate", "open_interest", "basis", "basis_bp"]
        metrics: dict[str, Any] = {}
        for field in fields:
            if field in bars.columns:
                value = pl.col(field).cast(pl.Float64)
                z = _rolling_z(value, window)
                metrics[field] = _number(bars.select(z.filter(z.is_finite()).abs().max()).item())
        peak = max((value for value in metrics.values() if value is not None), default=None)
        counts = [
            bars.select(_rolling_z(pl.col(field).cast(pl.Float64), window).is_finite().sum()).item()
            for field in fields
            if field in bars.columns
        ]
        if counts:
            metrics["n_obs"] = int(min(counts))
        return peak, metrics
    if transform == "range_volume_reversal":
        range_z = _rolling_z((pl.col("high") - pl.col("low")) / pl.col("close"), window)
        volume_z = _rolling_z(pl.col("volume").cast(pl.Float64), window)
        spike = range_z.is_finite() & volume_z.is_finite() & (range_z >= 2) & (volume_z >= 2)
        reversal = -pl.col("_return").sign() * pl.col("_return").shift(-1)
        effect = _number(bars.select(reversal.filter(spike).mean()).item())
        events = bars.select(reversal.filter(spike)).to_series()
        return effect, {"mean_reversal": effect, **_persistence(events)}
    if transform == "realized_volatility":
        volatility = pl.col("_return").rolling_std(window)
        low = volatility.rolling_quantile(0.25, window_size=window).shift(1)
        high = volatility.rolling_quantile(0.75, window_size=window).shift(1)
        regime = pl.when(high.is_not_null() & low.is_not_null()).then(
            pl.when(volatility > high).then(2).when(volatility < low).then(0).otherwise(1)
        )
        changed = regime != regime.shift(1)
        # One projection, so the rolling quantiles are evaluated once.
        rate, compared = bars.select(
            changed.mean().alias("rate"), changed.is_not_null().sum().alias("compared")
        ).row(0)
        fraction = _number(rate)
        return fraction, {"transition_rate": fraction, "n_obs": int(compared)}
    raise ValueError(f"Unknown panel transform: {transform}")


def _available(bars: pl.DataFrame, field: str) -> bool:
    return field in bars.columns and bars[field].null_count() < bars.height


def _listing_events(bars: pl.DataFrame) -> tuple[float | None, dict[str, Any]]:
    counts = {}
    for event, flag in (("listing_event", "is_listed"), ("delisting_event", "is_delisted")):
        if _available(bars, event):
            counts[event] = int(bars[event].cast(pl.Boolean).sum())
        elif _available(bars, flag):
            flags = bars[flag].cast(pl.Boolean)
            counts[event] = int((flags & ~flags.shift(1)).sum())
    return float(sum(counts.values())) if counts else None, counts


def _cell(
    bars: pl.DataFrame,
    panel: _Panel,
    symbol: str,
    window: str | int,
    references: dict[str, pl.DataFrame],
    ticks: dict[str, float],
) -> _Cell:
    transform = panel.transform
    if bars.is_empty():
        return _Cell(symbol, window, None, {})
    if transform == "absolute_period_return":
        result = _cost_to_move(bars, str(window), ticks.get(symbol))
    elif transform == "point_in_time_listing_events":
        result = _listing_events(bars)
    elif transform == "past_major_returns":
        major, lag = str(window).split(":")
        matching = {
            key: value for key, value in references.items() if key.upper().startswith(major)
        }
        result = _relationship_metrics(bars, matching, transform, int(lag))
    elif transform in {
        "major_beta_residual",
        "rolling_relationship_break",
        "large_btc_moves",
    }:
        result = _relationship_metrics(bars, references, transform, int(window))
    else:
        result = _measured_panel(bars, transform, int(window))
    return _Cell(symbol, window, *result)


_VISIBLE_CAP = 3
_WEAK_Z_RANGE = (0.5, 2.0)
_MIN_PERSISTENT_OBS = 20
_MIN_SIGN_CONSISTENCY = 0.55


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if isfinite(value) else None


def _row_key(row: dict[str, Any]) -> tuple[str, str]:
    return row["symbol"], str(_window_key(row["window"]))


def _sign_consistency(values: pl.Series) -> float | None:
    """Share of all finite observations (zeros included) with the sign of their non-zero mean."""
    clean = values.drop_nulls().filter(values.drop_nulls().is_finite())
    center = _number(clean.mean()) if len(clean) else None
    if not center:
        return None
    return _number((clean.sign() == (1 if center > 0 else -1)).mean())


def _persistence(values: pl.Series) -> dict[str, Any]:
    """Repeat-observation evidence for a mean effect: sample size and sign consistency."""
    clean = values.drop_nulls().filter(values.drop_nulls().is_finite())
    evidence: dict[str, Any] = {"n_obs": len(clean)}
    consistency = _sign_consistency(clean)
    if consistency is not None:
        evidence["sign_consistency"] = consistency
    return evidence


def _combined_persistence(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Conservative merge across references: smallest sample, weakest consistency."""
    if not parts:
        return {}
    merged: dict[str, Any] = {"n_obs": min(int(part["n_obs"]) for part in parts)}
    if all("sign_consistency" in part for part in parts):
        merged["sign_consistency"] = min(float(part["sign_consistency"]) for part in parts)
    if all("subperiod_consistent" in part for part in parts):
        merged["subperiod_consistent"] = all(part["subperiod_consistent"] is True for part in parts)
    return merged


def _has_persistence(metrics: dict[str, Any]) -> bool:
    count = _finite(metrics.get("n_obs"))
    if count is None or count < _MIN_PERSISTENT_OBS:
        return False
    consistency = _finite(metrics.get("sign_consistency"))
    return (consistency is not None and consistency >= _MIN_SIGN_CONSISTENCY) or metrics.get(
        "subperiod_consistent"
    ) is True


def _unique_cells(cells: list[_Cell], window: str | int) -> list[_Cell]:
    """Finite cells of one window, one per symbol, chosen independently of input order."""
    target = _window_key(window)
    chosen: dict[str, tuple[Any, _Cell]] = {}
    for cell in cells:
        value = _finite(cell.value)
        if _window_key(cell.window) != target or value is None:
            continue
        tie = (-abs(value), value, json.dumps(cell.metrics, sort_keys=True, default=str))
        if cell.symbol not in chosen or tie < chosen[cell.symbol][0]:
            chosen[cell.symbol] = (tie, cell)
    return [chosen[symbol][1] for symbol in sorted(chosen)]


def _z_score(value: float, center: float, scale: float) -> float | None:
    try:
        z = (value - center) / scale
    except (OverflowError, ZeroDivisionError):
        return None
    return z if isfinite(z) else None


def _scored_rows(cells: list[_Cell], *, residuals: bool) -> list[dict[str, Any]]:
    """Z-score every finite cell per window (one cell per symbol); never emit a non-finite z."""
    scored: list[dict[str, Any]] = []
    for window in dict.fromkeys(_window_key(cell.window) for cell in cells):
        group = _unique_cells(cells, window)
        values = [cast(float, _finite(cell.value)) for cell in group]
        if not values:
            continue
        try:
            center, scale = mean(values), pstdev(values)
        except (OverflowError, ValueError):
            continue
        if not (isfinite(center) and isfinite(scale) and scale > 0):
            continue
        current = {
            cell.symbol: rank
            for rank, cell in enumerate(
                sorted(group, key=lambda cell: (cast(float, cell.value), cell.symbol)),
                1,
            )
        }
        previous = {
            cell.symbol: rank
            for rank, cell in enumerate(
                sorted(
                    (
                        cell
                        for cell in group
                        if _finite(cell.metrics.get("prior_residual")) is not None
                    ),
                    key=lambda cell: (cell.metrics["prior_residual"], cell.symbol),
                ),
                1,
            )
        }
        for cell, value in zip(group, values, strict=True):
            z = _z_score(value, center, scale)
            if z is None:
                continue
            metrics = dict(cell.metrics)
            if residuals:
                metrics["cross_sectional_dispersion"] = scale
                if len(previous) == len(current):
                    metrics["rank_change"] = previous[cell.symbol] - current[cell.symbol]
            scored.append(
                {
                    "symbol": cell.symbol,
                    "window": window,
                    "value": value,
                    "z_score": z,
                    "metrics": metrics,
                }
            )
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for row in sorted(scored, key=lambda row: (-abs(row["z_score"]), *_row_key(row), row["value"])):
        best.setdefault(_row_key(row), row)
    return sorted(best.values(), key=lambda row: (-abs(row["z_score"]), *_row_key(row)))


def _rank_cells(cells: list[_Cell], *, residuals: bool) -> list[dict[str, Any]]:
    """Exact top-``_VISIBLE_CAP`` rows by ``abs(z_score)`` (the declared ``top_k_abs_z(3)``)."""
    ranked = _scored_rows(cells, residuals=residuals)[:_VISIBLE_CAP]
    return [{**row, "observation_kind": "EXTREME_ANOMALY"} for row in ranked]


def _persistent_weak(pool: list[dict[str, Any]]) -> dict[str, Any] | None:
    low, high = _WEAK_Z_RANGE
    weak = [
        row
        for row in pool
        if low <= abs(row["z_score"]) < high and _has_persistence(row["metrics"])
    ]
    return min(
        weak,
        key=lambda row: (
            -cast(float, _finite(row["metrics"]["n_obs"])),
            abs(abs(row["z_score"]) - 1.0),
            *_row_key(row),
        ),
        default=None,
    )


def _regime_shift(pool: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Largest verified change: a rank change, else a current-vs-prior residual change."""

    def rank_change(row: dict[str, Any]) -> float:
        return abs(_finite(row["metrics"].get("rank_change")) or 0.0)

    def residual_delta(row: dict[str, Any]) -> float:
        prior = _finite(row["metrics"].get("prior_residual"))
        if prior is None:
            return 0.0
        try:
            delta = abs(row["value"] - prior)
        except OverflowError:
            return 0.0
        return delta if isfinite(delta) else 0.0

    for magnitude in (rank_change, residual_delta):
        movers = [row for row in pool if magnitude(row) > 0]
        if movers:
            return min(movers, key=lambda row: (-magnitude(row), *_row_key(row)))
    return None


def _secondary_cells(
    cells: list[_Cell], visible: list[dict[str, Any]], *, residuals: bool
) -> list[dict[str, Any]]:
    """Verified PERSISTENT_WEAK / REGIME_SHIFT findings outside the visible top-k rows."""
    shown = {_row_key(row) for row in visible}
    pool = [row for row in _scored_rows(cells, residuals=residuals) if _row_key(row) not in shown]
    secondary: list[dict[str, Any]] = []
    weak = _persistent_weak(pool)
    if weak is not None:
        secondary.append({**weak, "observation_kind": "PERSISTENT_WEAK"})
    regime = _regime_shift([row for row in pool if row is not weak])
    if regime is not None:
        secondary.append({**regime, "observation_kind": "REGIME_SHIFT"})
    return secondary


def _panel_rows(
    panel: _Panel,
    empty: pl.DataFrame,
    by_symbol: dict[str, pl.DataFrame],
    ticks: dict[str, float],
) -> tuple[int, str, list[dict[str, Any]], list[dict[str, Any]]]:
    majors = {key: value for key, value in by_symbol.items() if key.upper() in _MAJORS}
    if isinstance(panel.instruments, list):
        symbols = sorted(set(panel.instruments))
    elif panel.instruments == "ALL":
        symbols = sorted(by_symbol)
    elif panel.instruments == "ALTS":
        symbols = sorted(by_symbol.keys() - majors.keys())
    else:
        raise ValueError(f"Unknown instrument scope: {panel.instruments!r}")
    evaluated = len(symbols) * len(panel.window)
    transform = panel.transform
    if transform == "session_returns":
        evaluated = len(symbols) * sum(
            _SESSION_BUCKET_COUNTS[str(window)] for window in panel.window
        )
        cells = [
            cell
            for symbol in symbols
            if symbol in by_symbol
            for window in panel.window
            for cell in _session(by_symbol[symbol], symbol, str(window))
        ]
        status = "OK" if any(cell.value is not None for cell in cells) else "INSUFFICIENT_DATA"
        visible = _rank_cells(cells, residuals=False)
        return evaluated, status, visible, _secondary_cells(cells, visible, residuals=False)
    required_fields = {
        "funding_basis_and_oi": ("funding_rate", "open_interest"),
        "range_volume_reversal": ("high", "low", "volume"),
    }
    if transform == "point_in_time_listing_events" and not any(
        _available(bars, field)
        for bars in by_symbol.values()
        for field in ("listing_event", "delisting_event", "is_listed", "is_delisted")
    ):
        return evaluated, "DATA_UNAVAILABLE_IN_PERIOD", [], []
    if any(
        not any(_available(bars, field) for bars in by_symbol.values())
        for field in required_fields.get(transform, ())
    ):
        return evaluated, "DATA_UNAVAILABLE_IN_PERIOD", [], []
    cells = [
        _cell(by_symbol.get(symbol, empty), panel, symbol, window, majors, ticks)
        for symbol in symbols
        for window in panel.window
    ]
    residuals = transform == "major_beta_residual"
    visible = _rank_cells(cells, residuals=residuals)
    status = "OK" if any(cell.value is not None for cell in cells) else "INSUFFICIENT_DATA"
    return evaluated, status, visible, _secondary_cells(cells, visible, residuals=residuals)


def run_fixed_monitoring(
    data_bridge: CryptoLegacyDataBridge,
    panels_yaml: Path,
    *,
    start_utc: str,
    end_utc: str,
    ledger: LedgerProtocol,
) -> list[ObservationRecord]:
    """Run the configured monitoring grid and persist its visible cells and exposure."""
    target = _zone_a_ledger(ledger)
    dataset, venue, panels = _policy(panels_yaml)
    start, end = _utc(start_utc), _utc(end_utc, end=True)
    scopes: list[dict[str, Any]] = []

    def months() -> Iterator[pl.DataFrame]:
        for bars, month in _loaded_months(data_bridge, dataset, venue, start, end):
            # The bridge validates the archive identity when it resolves the data root.
            _, root_id = data_bridge._data_root()
            scopes.append(
                _scope(
                    bars,
                    dataset=dataset,
                    venue=venue,
                    version=f"{root_id}:{dataset}:{venue}",
                    month=month,
                    source="FIXED_MONITORING",
                )
            )
            yield bars

    empty, by_symbol = _split_by_symbol(months(), end)
    ticks: dict[str, float] = {}
    if any(panel.transform == "absolute_period_return" for panel in panels):
        try:
            ticks = data_bridge.load_tick_bp_table()
        except FileNotFoundError:
            # Cost-to-Move reports insufficient data when the bridge has no tick table.
            ticks = {}

    records = []
    for panel in panels:
        evaluated, status, visible, secondary = _panel_rows(panel, empty, by_symbol, ticks)
        payload = {
            "status": status,
            "statistic": panel.statistic,
            "notable_cells": visible,
            "secondary_cells": secondary,
            "transform": panel.transform,
            "requested_dimensions": {
                "panel": panel.name,
                "instruments": panel.instruments,
                "windows": panel.window,
            },
            "visible_cells": len(visible),
            "selection_rule": _RULE,
            "soft_diagnostic_only": panel.soft_diagnostic_only,
        }
        query_id = canonical_json_hash(
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "scopes": scopes,
                "payload": payload,
                "evaluated_cells": evaluated,
            }
        )
        records.append(
            ObservationRecord(
                query_id,
                panel.name,
                bool(visible),
                visible[0]["z_score"] if visible else None,
                evaluated,
                len(visible),
                _RULE,
                payload,
            )
        )
        target.insert_record(
            "eda_queries",
            {
                "eda_query_id": query_id,
                "eda_request_id": query_id,
                "evaluated_cells": evaluated,
                "status": status,
                "result_json": visible,
                "payload_json": payload,
            },
            idempotency_key=query_id,
        )
        for scope in scopes:
            _record_exposure(target, query_id, scope, {"panel_id": panel.name, "status": status})
    return records
