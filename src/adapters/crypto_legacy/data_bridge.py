"""Campaign 1 data access using the legacy loader's approved partition layout."""

from __future__ import annotations

import math
import os
import re
import tomllib
import warnings
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, cast

import polars as pl

from core.exceptions import ZoneAccessDeniedError

from . import _legacy_module

ZONE_A_ALLOWED_END_MS: int = 1735689599999
_DISCOVERY_START_MS = 1577836800000
_LEGACY_DISCOVERY_END_MS = 1609459199999
_CAMPAIGN_DISCOVERY_END_MS = 1640995199999
_CAMPAIGN_IS_START_MS = 1640995200000
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Mandates and panels name the perp market logically; the archive stores Binance USD-M
# partitions under its own dataset and venue names.
_ARCHIVE_LAYOUT: dict[tuple[str, str], tuple[str, str]] = {
    ("bars_1m", "perp"): ("kline_1m", "binance_um"),
    ("funding", "perp"): ("funding", "binance_um"),
}
_UTC_MS = pl.Datetime("ms", "UTC")
_COMPONENT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
_YEAR_PARTITION = re.compile(r"(?:year=|month=)?(20\d{2})(?:[-_]\d{2}(?:[-_]\d{2})?)?$")


class SealedAccessError(ZoneAccessDeniedError):
    """A request touches the sealed archive or exceeds the approved cutoff."""


class LowBreadthWarning(UserWarning):
    """The research window includes 2020's low-breadth market data."""


def _guard_path(path: Path) -> None:
    for part in path.parts:
        component = part.casefold().rstrip(" .")
        if component.split("=", 1)[-1] in {"sealed", "oos"}:
            raise SealedAccessError(f"Restricted path: {path}")
        match = _YEAR_PARTITION.fullmatch(component)
        if match and int(match[1]) >= 2025:
            raise SealedAccessError(f"Unapproved market partition: {path}")


def _checked_path(path: Path, *, within: Path | None = None) -> Path:
    _guard_path(path)
    resolved = path.resolve()
    _guard_path(resolved)
    if within is not None and not resolved.is_relative_to(within):
        raise SealedAccessError(f"Path escapes the approved data root: {path}")
    return resolved


def _validate_component(value: str) -> None:
    _guard_path(Path(value.replace("\\", "/")))
    if _COMPONENT.fullmatch(value) is None or value.endswith("."):
        raise ValueError(f"Expected a single dataset or venue name, got {value!r}")


def _to_ms(value: str, *, end_of_day: bool = False) -> int:
    value_dt = datetime.fromisoformat(value)
    if value_dt.tzinfo is None:
        value_dt = value_dt.replace(tzinfo=UTC)
    if end_of_day and len(value) == 10:
        value_dt += timedelta(days=1, milliseconds=-1)
    elapsed = (value_dt - _EPOCH) // timedelta(milliseconds=1)
    # Round an inclusive upper boundary outward for the firewall at 2024-12-31.
    if elapsed == ZONE_A_ALLOWED_END_MS and value_dt.microsecond > 999_000:
        raise SealedAccessError("Requested time exceeds the Zone A cutoff")
    return elapsed


def _months(start_ms: int, end_ms: int) -> list[str]:
    first = _EPOCH + timedelta(milliseconds=start_ms)
    last = _EPOCH + timedelta(milliseconds=end_ms)
    return [
        f"{index // 12:04}-{index % 12 + 1:02}"
        for index in range(first.year * 12 + first.month - 1, last.year * 12 + last.month)
    ]


class MissingPartitionError(FileNotFoundError):
    """A month of an approved dataset is not in the archive, which itself is readable."""


class CryptoLegacyDataBridge:
    def __init__(
        self,
        legacy_repo_root: Path,
        *,
        data_root: Path | None = None,
        allow_zone_b_sealed: bool = False,
    ) -> None:
        self._legacy_root = legacy_repo_root
        self._root_override = data_root
        self._allow_zone_b_sealed = allow_zone_b_sealed

    @staticmethod
    def serves(dataset_id: str) -> bool:
        """Whether ``dataset[@venue]`` (perp by default) has a partition layout to read."""
        dataset, _, venue = dataset_id.partition("@")
        return (dataset, venue or "perp") in _ARCHIVE_LAYOUT

    def _guard_environment(self) -> None:
        if not self._allow_zone_b_sealed and os.environ.get("ALPHA_UNSEAL") is not None:
            raise SealedAccessError("ALPHA_UNSEAL is set in a Zone A process")

    def _data_root(self) -> tuple[Path, str]:
        self._guard_environment()
        expected_id = None
        if self._root_override is not None:
            root = _checked_path(self._root_override)
        else:
            legacy_root = _checked_path(self._legacy_root)
            config = _checked_path(legacy_root / "config" / "local.toml", within=legacy_root)
            settings = tomllib.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
            expected_id = settings.get("data_root_id")
            configured = os.environ.get("ALPHA_DATA_ROOT") or settings.get("data_root")
            if not isinstance(configured, str) or not configured:
                raise FileNotFoundError("Set ALPHA_DATA_ROOT or specify an approved data_root")
            root = _checked_path(Path(configured))
        marker = _checked_path(root / "DATA_ROOT_ID", within=root)
        root_id = marker.read_text(encoding="utf-8").strip()
        if not root_id or (expected_id is not None and root_id != expected_id):
            raise ValueError(f"Invalid DATA_ROOT_ID at {marker}")
        return root, root_id

    def _validate_request(self, dataset: str, venue: str, start_ms: int, end_ms: int) -> None:
        self._guard_environment()
        if end_ms > ZONE_A_ALLOWED_END_MS:
            raise SealedAccessError("Requested time exceeds the Zone A cutoff")
        if start_ms > end_ms:
            raise ValueError("start_utc must be at or before end_utc")
        _validate_component(dataset)
        _validate_component(venue)

    def _scan(self, dataset: str, venue: str, start_ms: int, end_ms: int) -> pl.LazyFrame:
        root, root_id = self._data_root()
        dataset, venue = _ARCHIVE_LAYOUT.get((dataset, venue), (dataset, venue))
        # Check every partition before legacy is_partition_paths performs its own file probes.
        approved = [
            _checked_path(
                root
                / ("discovery" if month < "2022-01" else "is")
                / dataset
                / f"venue={venue}"
                / f"month={month}"
                / "part.parquet",
                within=root,
            )
            for month in _months(start_ms, end_ms)
        ]
        if missing := [path for path in approved if not path.is_file()]:
            raise MissingPartitionError(
                f"The archive has no {dataset} partition for {len(missing)} of {len(approved)} "
                f"months, first {missing[0].parent.name}"
            )
        legacy_root = _checked_path(self._legacy_root)
        _checked_path(legacy_root / "src" / "alpha" / "data" / "load.py", within=legacy_root)
        loader = _legacy_module("alpha.data.load", legacy_root)
        legacy_paths = _legacy_module("alpha.data.paths", legacy_root)
        if legacy_paths.IS_END_MS != ZONE_A_ALLOWED_END_MS:
            raise SealedAccessError("Legacy IS cutoff differs from Campaign 1")
        legacy_data_root = legacy_paths.DataRoot(root, root_id)
        partitions: list[Path] = []
        # The legacy discovery loader covers 2020. Its IS partition API covers 2021–2024.
        if start_ms <= _LEGACY_DISCOVERY_END_MS:
            partitions.extend(
                loader.is_partition_paths(
                    legacy_data_root,
                    dataset,
                    venue,
                    start_ms,
                    min(end_ms, _LEGACY_DISCOVERY_END_MS),
                    window="discovery",
                )
            )
        if end_ms > _LEGACY_DISCOVERY_END_MS:
            partitions.extend(
                loader.is_partition_paths(
                    legacy_data_root,
                    dataset,
                    venue,
                    max(start_ms, _LEGACY_DISCOVERY_END_MS + 1),
                    end_ms,
                    window="is",
                )
            )
        if [_checked_path(path, within=root) for path in partitions] != approved:
            raise SealedAccessError("Legacy partitions differ from the approved Campaign 1 layout")
        return pl.scan_parquet(approved).filter(
            pl.col("ts").is_between(pl.lit(start_ms).cast(_UTC_MS), pl.lit(end_ms).cast(_UTC_MS))
        )

    def scan_window(
        self, dataset: str, venue: str, *, start_utc: str, end_utc: str
    ) -> pl.LazyFrame:
        """The approved partitions of a period, unread, for a query that shrinks them."""
        start_ms, end_ms = _to_ms(start_utc), _to_ms(end_utc)
        self._validate_request(dataset, venue, start_ms, end_ms)
        if start_ms < _DISCOVERY_START_MS:
            raise ValueError("start_utc precedes Campaign 1")
        return self._scan(dataset, venue, start_ms, end_ms)

    def load_bars_window(
        self,
        dataset: str,
        venue: str,
        *,
        logical_window: Literal["discovery", "is"],
        start_utc: str,
        end_utc: str,
        symbols: list[str] | None = None,
    ) -> pl.DataFrame:
        start_ms, end_ms = _to_ms(start_utc), _to_ms(end_utc)
        self._validate_request(dataset, venue, start_ms, end_ms)
        windows = {
            "discovery": (_DISCOVERY_START_MS, _CAMPAIGN_DISCOVERY_END_MS),
            "is": (_CAMPAIGN_IS_START_MS, ZONE_A_ALLOWED_END_MS),
        }
        if logical_window not in windows:
            raise ValueError(f"Unknown Campaign 1 window: {logical_window}")
        low, high = windows[logical_window]
        if start_ms < low or end_ms > high:
            raise ValueError(f"Requested range is outside the Campaign 1 {logical_window} window")
        bars = self._scan(dataset, venue, start_ms, end_ms)
        if symbols is not None:
            bars = bars.filter(pl.col("symbol").is_in(symbols))
        result = bars.collect()
        if start_ms <= _LEGACY_DISCOVERY_END_MS:
            warnings.warn(
                "2020 low_breadth_warning: legacy universe covers 11–25 symbols",
                LowBreadthWarning,
                stacklevel=2,
            )
        return result

    def get_pit_universe(
        self, dataset: str, venue: str, as_of_date: str, history_start: str
    ) -> list[str]:
        """Return symbols observed from history_start through the as-of cutoff."""
        start_ms, end_ms = _to_ms(history_start), _to_ms(as_of_date, end_of_day=True)
        self._validate_request(dataset, venue, start_ms, end_ms)
        if start_ms < _DISCOVERY_START_MS:
            raise ValueError("history_start precedes Campaign 1")
        bars = self._scan(dataset, venue, start_ms, end_ms)
        if "available_ms" in bars.collect_schema():
            bars = bars.filter(pl.col("available_ms") <= end_ms)
        return cast(
            list[str],
            bars.select(pl.col("symbol").drop_nulls().unique().sort())
            .collect()
            .get_column("symbol")
            .to_list(),
        )

    def load_tick_bp_table(self) -> dict[str, float]:
        """Tick cost per symbol; a symbol the archive marks unavailable (null) is absent."""
        root, _ = self._data_root()
        path = _checked_path(root / "derived" / "tick_size" / "tick_bp.parquet", within=root)
        rows = pl.read_parquet(path, columns=["symbol", "tick_bp"]).iter_rows()
        ticks: dict[str, float] = {}
        unavailable: set[str] = set()
        for symbol, tick in rows:
            if (
                not isinstance(symbol, str)
                or not symbol
                or symbol in ticks
                or symbol in unavailable
            ):
                raise ValueError(f"Missing or duplicate tick symbol: {symbol!r}")
            if tick is None:
                unavailable.add(symbol)
                continue
            if not isinstance(tick, (int, float)) or not math.isfinite(tick) or tick <= 0:
                raise ValueError(f"Invalid tick_bp for {symbol}: {tick!r}")
            ticks[symbol] = float(tick)
        return ticks
