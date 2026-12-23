"""Deterministic Crypto monitoring panels and Zone A exposure accounting."""

from __future__ import annotations

import re
from collections.abc import Iterator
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
_UTC_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}(?::\d{2}(?:[.,](?P<frac>\d+))?)?"
    r"(?P<tz>[Zz]|[+-]00:?00(?::?00(?:[.,](?P<tzfrac>\d+))?)?)",
    re.ASCII,
)
_UTC_PRECISION_ERROR = "Window timestamps must be UTC with millisecond precision or coarser"
_RULE = "top_k_abs_z(3)"
_MAJORS = frozenset({"BTC", "BTCUSDT", "BTC-USDT", "ETH", "ETHUSDT", "ETH-USDT"})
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


def _policy(path: Path) -> tuple[str, str, list[_Panel]]:
    policy = yaml.safe_load(path.read_text(encoding="utf-8"))
    dataset, venue = policy["dataset"], policy["venue"]
    panels = []
    for item in policy["panels"]:
        if item["notable_rule"] != {"top_k_abs_z": 3}:
            raise ValueError("Fixed monitoring requires top_k_abs_z of 3")
        panel = _Panel(
            name=item["name"],
            instruments=item["instruments"],
            transform=item["transform"],
            window=item["window"],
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


def _relationship_metrics(
    bars: pl.DataFrame,
    references: dict[str, pl.DataFrame],
    transform: str,
    window: int,
) -> tuple[float | None, dict[str, Any]]:
    measurements: dict[str, float] = {}
    for symbol, reference in references.items():
        paired = _paired_returns(bars, reference)
        response, major = pl.col("_return"), pl.col("_major")
        if transform == "past_major_returns":
            value = _number(paired.select(pl.corr(response, major.shift(window))).item())
            if value is not None:
                measurements[f"{symbol}_correlation"] = value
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
    return score, measurements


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
        )
        .filter(pl.col("bucket").is_not_null())
        .sort("bucket")
        .to_dicts()
    )
    return [
        _Cell(
            symbol,
            f"{window}:{group['bucket']}",
            _number(group["mean_return"]),
            {
                "mean_return": _number(group["mean_return"]),
                "volatility": _number(group["volatility"]),
            },
        )
        for group in groups
    ]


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
    return median / cost if median is not None else None, {
        "round_trip_cost": cost,
        "median_over_cost": median / cost if median is not None else None,
        "p75_over_cost": p75 / cost if p75 is not None else None,
    }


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
        return peak, metrics
    if transform == "range_volume_reversal":
        range_z = _rolling_z((pl.col("high") - pl.col("low")) / pl.col("close"), window)
        volume_z = _rolling_z(pl.col("volume").cast(pl.Float64), window)
        spike = range_z.is_finite() & volume_z.is_finite() & (range_z >= 2) & (volume_z >= 2)
        reversal = -pl.col("_return").sign() * pl.col("_return").shift(-1)
        effect = _number(bars.select(reversal.filter(spike).mean()).item())
        return effect, {"mean_reversal": effect}
    if transform == "realized_volatility":
        volatility = pl.col("_return").rolling_std(window)
        low = volatility.rolling_quantile(0.25, window_size=window).shift(1)
        high = volatility.rolling_quantile(0.75, window_size=window).shift(1)
        regime = pl.when(high.is_not_null() & low.is_not_null()).then(
            pl.when(volatility > high).then(2).when(volatility < low).then(0).otherwise(1)
        )
        fraction = _number(bars.select((regime != regime.shift(1)).mean()).item())
        return fraction, {"transition_rate": fraction}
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
_EXTREME_RESERVED = 2
_WEAK_Z_RANGE = (0.5, 2.0)
_COUNT_KEYS = ("n_obs", "count", "sample_size", "observations")


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if isfinite(value) else None


def _row_key(row: dict[str, Any]) -> tuple[str, str]:
    return row["symbol"], str(row["window"])


def _sample_count(row: dict[str, Any]) -> float | None:
    for key in _COUNT_KEYS:
        count = _finite(row["metrics"].get(key))
        if count is not None:
            return count
    return None


def _persistent_weak(pool: list[dict[str, Any]]) -> dict[str, Any] | None:
    low, high = _WEAK_Z_RANGE
    weak = [row for row in pool if low <= abs(row["z_score"]) < high]

    def rank(row: dict[str, Any]) -> tuple[float, float, float, str, str]:
        count = _sample_count(row)
        return (
            0.0 if count is not None else 1.0,
            -(count or 0.0),
            abs(abs(row["z_score"]) - 1.0),
            *_row_key(row),
        )

    return min(weak, key=rank, default=None)


def _regime_shift(pool: list[dict[str, Any]]) -> dict[str, Any] | None:
    def rank_change(row: dict[str, Any]) -> float:
        return abs(_finite(row["metrics"].get("rank_change")) or 0.0)

    def residual_delta(row: dict[str, Any]) -> float:
        prior = _finite(row["metrics"].get("prior_residual"))
        return 0.0 if prior is None else abs(row["value"] - prior)

    def dispersion(row: dict[str, Any]) -> float:
        return _finite(row["metrics"].get("cross_sectional_dispersion")) or 0.0

    for magnitude in (rank_change, residual_delta, dispersion):
        movers = [row for row in pool if magnitude(row) > 0]
        if movers:
            return min(movers, key=lambda row: (-magnitude(row), *_row_key(row)))
    return None


def _diversify(scored: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pick up to ``_VISIBLE_CAP`` rows: extremes first, then one weak/regime row.

    Two extreme anomalies are reserved; the remaining slot goes to a persistent weak effect,
    else a regime shift, else the third extreme anomaly. Rows are unique per (symbol, window).
    """
    ordered = sorted(scored, key=lambda row: (-abs(row["z_score"]), *_row_key(row)))
    picked = [{**row, "observation_kind": "EXTREME_ANOMALY"} for row in ordered[:_EXTREME_RESERVED]]
    taken = {_row_key(row) for row in picked}
    pool = [row for row in ordered if _row_key(row) not in taken]
    weak = _persistent_weak(pool)
    if weak is not None:
        picked.append({**weak, "observation_kind": "PERSISTENT_WEAK"})
    else:
        regime = _regime_shift(pool)
        if regime is not None:
            picked.append({**regime, "observation_kind": "REGIME_SHIFT"})
    for row in pool:
        if len(picked) >= _VISIBLE_CAP:
            break
        if _row_key(row) not in {_row_key(item) for item in picked}:
            picked.append({**row, "observation_kind": "EXTREME_ANOMALY"})
    return picked


def _rank_cells(cells: list[_Cell], *, residuals: bool) -> list[dict[str, Any]]:
    scored: list[dict[str, Any]] = []
    for window in dict.fromkeys(cell.window for cell in cells):
        group = [cell for cell in cells if cell.window == window and cell.value is not None]
        values = [cast(float, cell.value) for cell in group]
        if not values:
            continue
        center, scale = mean(values), pstdev(values)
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
                    (cell for cell in group if "prior_residual" in cell.metrics),
                    key=lambda cell: (cell.metrics["prior_residual"], cell.symbol),
                ),
                1,
            )
        }
        for cell, value in zip(group, values, strict=True):
            metrics = dict(cell.metrics)
            if residuals:
                metrics["cross_sectional_dispersion"] = scale
                if len(previous) == len(current):
                    metrics["rank_change"] = previous[cell.symbol] - current[cell.symbol]
            if scale:
                scored.append(
                    {
                        "symbol": cell.symbol,
                        "window": window,
                        "value": value,
                        "z_score": (value - center) / scale,
                        "metrics": metrics,
                    }
                )
    return _diversify(scored)


def _panel_rows(
    panel: _Panel,
    bars: pl.DataFrame,
    by_symbol: dict[str, pl.DataFrame],
    ticks: dict[str, float],
) -> tuple[int, str, list[dict[str, Any]]]:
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
        return evaluated, status, _rank_cells(cells, residuals=False)
    required_fields = {
        "funding_basis_and_oi": ("funding_rate", "open_interest"),
        "range_volume_reversal": ("high", "low", "volume"),
    }
    if transform == "point_in_time_listing_events" and not any(
        _available(bars, field)
        for field in ("listing_event", "delisting_event", "is_listed", "is_delisted")
    ):
        return evaluated, "DATA_UNAVAILABLE_IN_PERIOD", []
    if any(not _available(bars, field) for field in required_fields.get(transform, ())):
        return evaluated, "DATA_UNAVAILABLE_IN_PERIOD", []
    cells = [
        _cell(by_symbol.get(symbol, bars.clear()), panel, symbol, window, majors, ticks)
        for symbol in symbols
        for window in panel.window
    ]
    visible = _rank_cells(cells, residuals=transform == "major_beta_residual")
    status = "OK" if any(cell.value is not None for cell in cells) else "INSUFFICIENT_DATA"
    return evaluated, status, visible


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
    parts = list(_loaded_months(data_bridge, dataset, venue, start, end))
    # The bridge validates the archive identity when it resolves the data root.
    _, root_id = data_bridge._data_root()
    version = f"{root_id}:{dataset}:{venue}"
    scopes = [
        _scope(
            bars,
            dataset=dataset,
            venue=venue,
            version=version,
            month=month,
            source="FIXED_MONITORING",
        )
        for bars, month in parts
    ]
    bars = pl.concat([frame for frame, _ in parts], how="diagonal_relaxed").sort("symbol", "ts")
    if "available_ms" in bars.columns:
        end_ms = (end - datetime(1970, 1, 1, tzinfo=UTC)) // _MILLISECOND
        available = pl.col("available_ms")
        bars = bars.filter(available <= end_ms, available >= pl.col("ts").dt.epoch("ms"))
    close = pl.col("close").cast(pl.Float64)
    bars = bars.with_columns(
        (close / close.shift(1) - 1).over("symbol").alias("_return"),
    )
    by_symbol = {
        cast(str, key[0]): part for key, part in bars.partition_by("symbol", as_dict=True).items()
    }
    ticks: dict[str, float] = {}
    if any(panel.transform == "absolute_period_return" for panel in panels):
        try:
            ticks = data_bridge.load_tick_bp_table()
        except FileNotFoundError:
            # Cost-to-Move reports insufficient data when the bridge has no tick table.
            ticks = {}

    records = []
    for panel in panels:
        evaluated, status, visible = _panel_rows(panel, bars, by_symbol, ticks)
        payload = {
            "status": status,
            "statistic": panel.statistic,
            "notable_cells": visible,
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
