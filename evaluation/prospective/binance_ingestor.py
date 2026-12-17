"""Binance USD-M Futures public REST prospective ingestor (Zone B vault)."""

from __future__ import annotations

import argparse
import re
import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse
from uuid import uuid4

import polars as pl
import requests
import yaml

from core.contracts import LedgerProtocol, SiloId, ZoneId, canonical_json_hash
from core.schemas import LedgerEvent
from core.zones import ZonePaths, assert_zone_boundary
from evaluation.prospective.vault_storage import (
    append_manifest_entry,
    append_prospective_manifest,
    atomic_write_parquet_to_vault,
    check_vault_capacity,
    utc_now_iso,
)

_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ENDPOINTS = ("klines_1m", "funding_rate", "open_interest_hist")


class BinancePublicFetcher(Protocol):
    """Protocol for public Binance USD-M Futures market data fetchers."""

    def fetch_klines_1m(self, symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]: ...

    def fetch_funding_rate(
        self, symbol: str, start_ms: int, end_ms: int
    ) -> list[dict[str, Any]]: ...

    def fetch_open_interest(
        self, symbol: str, period: str, start_ms: int, end_ms: int
    ) -> list[dict[str, Any]]: ...


def _validate_segment(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"Invalid {label}: {value!r}")
    if (
        ".." in value
        or "/" in value
        or "\\" in value
        or ":" in value
        or "\x00" in value
        or not _SEGMENT_RE.fullmatch(value)
    ):
        raise ValueError(f"Unsafe {label} segment: {value!r}")
    return value


def _validate_date_utc(date_utc: str) -> datetime:
    if not isinstance(date_utc, str) or not _DATE_RE.fullmatch(date_utc):
        raise ValueError(f"date_utc must be YYYY-MM-DD, got {date_utc!r}")
    try:
        return datetime.strptime(date_utc, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date_utc: {date_utc!r}") from exc


def _safe_partition_path(vault_root: Path, endpoint: str, symbol: str, date_utc: str) -> Path:
    clean_endpoint = _validate_segment(endpoint, "endpoint")
    clean_symbol = _validate_segment(symbol, "symbol")
    _validate_date_utc(date_utc)

    resolved_root = vault_root.resolve(strict=False)
    target = (
        resolved_root
        / clean_endpoint
        / f"symbol={clean_symbol}"
        / f"date={date_utc}"
        / "part-000.parquet"
    )
    resolved_target = target.resolve(strict=False)
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError(f"Partition path escapes vault_root: {resolved_target}")
    return target


def _extract_event_time_bounds(rows: list[dict[str, Any]], endpoint: str) -> tuple[int, int]:
    if endpoint == "klines_1m":
        mins = [int(r["open_time"]) for r in rows]
        maxs = [int(r.get("close_time", r["open_time"])) for r in rows]
        return min(mins), max(maxs)
    if endpoint == "funding_rate":
        times = [int(r["fundingTime"]) for r in rows]
        return min(times), max(times)
    if endpoint == "open_interest_hist":
        times = [int(r["timestamp"]) for r in rows]
        return min(times), max(times)
    raise ValueError(f"Unsupported endpoint: {endpoint}")


class HttpBinanceFetcher:
    """Public-only Binance USD-M Futures REST client (no API keys, no order endpoints)."""

    def __init__(
        self,
        base_url: str = "https://fapi.binance.com",
        *,
        timeout_sec: float = 15.0,
        session: requests.Session | None = None,
    ) -> None:
        parsed = urlparse(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError(f"base_url must be a clean https:// URL, got {base_url!r}")
        if isinstance(timeout_sec, bool) or timeout_sec <= 0.0:
            raise ValueError(f"timeout_sec must be > 0, got {timeout_sec!r}")

        self.base_url = base_url.rstrip("/")
        self.timeout_sec = float(timeout_sec)
        self.session = session if session is not None else requests.Session()
        for forbidden in ("X-MBX-APIKEY", "Authorization"):
            self.session.headers.pop(forbidden, None)

    def _get_json(self, path: str, params: dict[str, Any]) -> list[Any]:
        resp = self.session.get(
            f"{self.base_url}{path}",
            params=params,
            timeout=self.timeout_sec,
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list):
            raise TypeError(f"Expected JSON list from {path}, got {type(payload).__name__}")
        return payload

    def fetch_klines_1m(self, symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
        clean_symbol = _validate_segment(symbol, "symbol")
        if start_ms > end_ms:
            raise ValueError(f"start_ms ({start_ms}) must be <= end_ms ({end_ms})")

        limit = 1500
        cursor = start_ms
        out: list[dict[str, Any]] = []
        while cursor <= end_ms:
            raw_rows = self._get_json(
                "/fapi/v1/klines",
                {
                    "symbol": clean_symbol,
                    "interval": "1m",
                    "startTime": cursor,
                    "endTime": end_ms,
                    "limit": limit,
                },
            )
            if not raw_rows:
                break
            for row in raw_rows:
                out.append(
                    {
                        "open_time": int(row[0]),
                        "open": float(row[1]),
                        "high": float(row[2]),
                        "low": float(row[3]),
                        "close": float(row[4]),
                        "volume": float(row[5]),
                        "close_time": int(row[6]),
                        "quote_asset_volume": float(row[7]),
                        "number_of_trades": int(row[8]),
                        "taker_buy_base_asset_volume": float(row[9]),
                        "taker_buy_quote_asset_volume": float(row[10]),
                    }
                )
            if len(raw_rows) < limit:
                break
            next_cursor = int(raw_rows[-1][0]) + 1
            if next_cursor <= cursor:
                break
            cursor = next_cursor
        return out

    def fetch_funding_rate(self, symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
        clean_symbol = _validate_segment(symbol, "symbol")
        if start_ms > end_ms:
            raise ValueError(f"start_ms ({start_ms}) must be <= end_ms ({end_ms})")

        limit = 1000
        cursor = start_ms
        out: list[dict[str, Any]] = []
        while cursor <= end_ms:
            raw_rows = self._get_json(
                "/fapi/v1/fundingRate",
                {
                    "symbol": clean_symbol,
                    "startTime": cursor,
                    "endTime": end_ms,
                    "limit": limit,
                },
            )
            if not raw_rows:
                break
            out.extend(dict(row) for row in raw_rows)
            if len(raw_rows) < limit:
                break
            next_cursor = int(raw_rows[-1]["fundingTime"]) + 1
            if next_cursor <= cursor:
                break
            cursor = next_cursor
        return out

    def fetch_open_interest(
        self, symbol: str, period: str, start_ms: int, end_ms: int
    ) -> list[dict[str, Any]]:
        clean_symbol = _validate_segment(symbol, "symbol")
        clean_period = _validate_segment(period, "period")
        if start_ms > end_ms:
            raise ValueError(f"start_ms ({start_ms}) must be <= end_ms ({end_ms})")

        limit = 500
        cursor = start_ms
        out: list[dict[str, Any]] = []
        while cursor <= end_ms:
            raw_rows = self._get_json(
                "/futures/data/openInterestHist",
                {
                    "symbol": clean_symbol,
                    "period": clean_period,
                    "startTime": cursor,
                    "endTime": end_ms,
                    "limit": limit,
                },
            )
            if not raw_rows:
                break
            out.extend(dict(row) for row in raw_rows)
            if len(raw_rows) < limit:
                break
            next_cursor = int(raw_rows[-1]["timestamp"]) + 1
            if next_cursor <= cursor:
                break
            cursor = next_cursor
        return out


class ProspectiveIngestor:
    """Daily prospective Binance USD-M Futures ingestor targeting Zone B vault."""

    def __init__(
        self,
        vault_root: Path,
        fetcher: BinancePublicFetcher,
        ledger: LedgerProtocol | None = None,
        *,
        min_free_gb: float = 20.0,
        max_used_pct: float = 85.0,
        offload_callback: Callable[[Path], None] | None = None,
        zone_map: dict[ZoneId, ZonePaths] | None = None,
        nul_threshold: int = 512,
    ) -> None:
        self.vault_root = Path(vault_root)
        self.fetcher = fetcher
        self.ledger = ledger
        self.min_free_gb = min_free_gb
        self.max_used_pct = max_used_pct
        self.offload_callback = offload_callback
        self.zone_map = zone_map
        self.nul_threshold = nul_threshold

    def _assert_zone_b(self, path: Path) -> None:
        if self.zone_map is not None:
            assert_zone_boundary(ZoneId.ZONE_B, path, self.zone_map)

    def _handle_capacity_check(self, date_utc: str) -> None:
        status = check_vault_capacity(
            self.vault_root,
            min_free_gb=self.min_free_gb,
            max_used_pct=self.max_used_pct,
        )
        if status.alert_triggered:
            if self.ledger is not None:
                payload: dict[str, Any] = {
                    "total_gb": round(status.total_gb, 4),
                    "free_gb": round(status.free_gb, 4),
                    "used_pct": round(status.used_pct, 4),
                    "vault_root": str(self.vault_root),
                    "date_utc": date_utc,
                    "message": status.message,
                }
                event = LedgerEvent(
                    event_id=f"vault-cap-{date_utc}-{uuid4().hex[:12]}",
                    event_type="VAULT_CAPACITY_ALERT",
                    timestamp=utc_now_iso(),
                    actor="prospective_ingestor",
                    node_id=socket.gethostname() or "zone_b_vault",
                    campaign_id="day1_prospective",
                    silo=SiloId.CR,
                    spec_hash=canonical_json_hash(
                        {"vault_root": str(self.vault_root), "date_utc": date_utc}
                    ),
                    policy_version="1.0",
                    visibility="ZONE_B",
                    idempotency_key=f"vault_cap:{date_utc}:{uuid4().hex[:8]}",
                    payload=payload,
                )
                self.ledger.append_event(event)
            if self.offload_callback is not None:
                self.offload_callback(self.vault_root)

        if status.total_gb > 0.0 and status.free_gb <= 0.0:
            raise OSError(f"Vault volume has 0 free bytes: {self.vault_root}")

    def _fetch_endpoint(
        self, endpoint: str, symbol: str, start_ms: int, end_ms: int
    ) -> list[dict[str, Any]]:
        if endpoint == "klines_1m":
            return self.fetcher.fetch_klines_1m(symbol, start_ms, end_ms)
        if endpoint == "funding_rate":
            return self.fetcher.fetch_funding_rate(symbol, start_ms, end_ms)
        if endpoint == "open_interest_hist":
            return self.fetcher.fetch_open_interest(symbol, "5m", start_ms, end_ms)
        raise ValueError(f"Unsupported endpoint: {endpoint}")

    def ingest_date(self, symbols: list[str], date_utc: str) -> dict[str, Any]:
        """Ingest 1m klines, funding rate, and open interest for `symbols` on `date_utc`."""
        day_start = _validate_date_utc(date_utc)
        clean_symbols = [_validate_segment(sym, "symbol") for sym in symbols]

        self._assert_zone_b(self.vault_root)
        self._assert_zone_b(self.vault_root / "prospective_manifest.jsonl")
        self._handle_capacity_check(date_utc)

        start_ms = int(day_start.timestamp() * 1000)
        end_ms = start_ms + 86_400_000 - 1

        partitions_written = 0
        missing_remote_data = 0

        for symbol in clean_symbols:
            for endpoint in _ENDPOINTS:
                rows = self._fetch_endpoint(endpoint, symbol, start_ms, end_ms)
                if not rows:
                    append_manifest_entry(
                        self.vault_root,
                        {
                            "status": "MISSING_REMOTE_DATA",
                            "reason": "MISSING_REMOTE_DATA",
                            "symbol": symbol,
                            "endpoint": endpoint,
                            "date_utc": date_utc,
                            "row_count": 0,
                            "captured_at_utc": utc_now_iso(),
                        },
                    )
                    missing_remote_data += 1
                    continue

                min_ms, max_ms = _extract_event_time_bounds(rows, endpoint)
                target_path = _safe_partition_path(self.vault_root, endpoint, symbol, date_utc)
                self._assert_zone_b(target_path)

                df = pl.DataFrame(rows)
                receipt = atomic_write_parquet_to_vault(
                    df, target_path, nul_threshold=self.nul_threshold
                )
                append_prospective_manifest(
                    self.vault_root,
                    receipt,
                    metadata={
                        "status": "OK",
                        "symbol": symbol,
                        "endpoint": endpoint,
                        "date_utc": date_utc,
                        "data_min_event_time_ms": min_ms,
                        "data_max_event_time_ms": max_ms,
                    },
                )
                partitions_written += 1

        return {
            "date_utc": date_utc,
            "symbols": clean_symbols,
            "partitions_written": partitions_written,
            "missing_remote_data": missing_remote_data,
        }


def _resolve_cli_date(raw_date: str) -> str:
    if raw_date == "yesterday":
        return (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%d")
    _validate_date_utc(raw_date)
    return raw_date


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for scheduled daily prospective ingestion."""
    parser = argparse.ArgumentParser(description="Day-1 Prospective Zone B Vault Ingestor")
    parser.add_argument("--date", default="yesterday", help="UTC date (YYYY-MM-DD or 'yesterday')")
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=["BTCUSDT", "ETHUSDT"],
        help="Binance USD-M Futures symbols to ingest",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("policies/prospective_vault.yaml"),
        help="Path to prospective_vault.yaml",
    )
    parser.add_argument(
        "--vault-root", type=Path, default=None, help="Optional vault root override"
    )
    args = parser.parse_args(argv)

    cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    vault_root = args.vault_root if args.vault_root is not None else Path(cfg["vault_root"])
    disk_cfg = cfg.get("disk_alert", {})
    nul_cfg = cfg.get("nul_guard", {})

    fetcher = HttpBinanceFetcher(base_url=cfg["binance_fapi_base"])
    ingestor = ProspectiveIngestor(
        vault_root=vault_root,
        fetcher=fetcher,
        min_free_gb=float(disk_cfg.get("min_free_gb", 20.0)),
        max_used_pct=float(disk_cfg.get("max_used_pct", 85.0)),
        nul_threshold=int(nul_cfg.get("contiguous_nul_threshold_bytes", 512)),
    )
    target_date = _resolve_cli_date(args.date)
    ingestor.ingest_date(args.symbols, target_date)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
