"""Build an O0 manifest from approved Parquet schemas and campaign metadata."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from core.contracts import ZoneId, canonical_json_hash
from core.schemas import DataManifest

from .data_bridge import (
    _CAMPAIGN_DISCOVERY_END_MS,
    _CAMPAIGN_IS_START_MS,
    _COMPONENT,
    _DISCOVERY_START_MS,
    ZONE_A_ALLOWED_END_MS,
    CryptoLegacyDataBridge,
    _checked_path,
    _months,
)


def _approved_partitions(root: Path) -> dict[str, dict[str, str]]:
    partitions: dict[str, dict[str, str]] = {}
    for store, start, end in (
        ("discovery", _DISCOVERY_START_MS, _CAMPAIGN_DISCOVERY_END_MS),
        ("is", _CAMPAIGN_IS_START_MS, ZONE_A_ALLOWED_END_MS),
    ):
        store_path = _checked_path(root / store, within=root)
        if not store_path.is_dir():
            continue
        months = _months(start, end)
        for dataset in sorted(store_path.iterdir()):
            if _COMPONENT.fullmatch(dataset.name) is None:
                continue
            dataset_path = _checked_path(dataset, within=store_path)
            if not dataset_path.is_dir():
                continue
            for venue in sorted(dataset_path.iterdir()):
                if not venue.name.startswith("venue="):
                    continue
                venue_path = _checked_path(venue, within=dataset_path)
                if not venue_path.is_dir():
                    continue
                for month in months:
                    candidate = venue_path / f"month={month}" / "part.parquet"
                    path = _checked_path(candidate, within=venue_path)
                    if path.is_file():
                        schema = pl.read_parquet_schema(path)
                        partitions[path.relative_to(root).as_posix()] = {
                            name: str(dtype) for name, dtype in schema.items()
                        }
    return partitions


def build_o0_inventory(legacy_root: Path, data_root: Path | None) -> DataManifest:
    bridge = CryptoLegacyDataBridge(legacy_root, data_root=data_root)
    root, data_version = bridge._data_root()
    partitions = _approved_partitions(root)
    lineage = [
        "crypto_research:59e13d6",
        "Campaign 1 Discovery: 2020-01-01T00:00:00Z to 2021-12-31T23:59:59.999Z",
        "Campaign 1 IS: 2022-01-01T00:00:00Z to 2024-12-31T23:59:59.999Z",
        "2020 low_breadth_warning: documented universe breadth is 11–25 symbols",
        "Documented missing coverage includes BTCST and JUP (legacy data status)",
        "PIT bar columns: symbol and UTC ts (bar start); available_ms when provided",
        "Inventory fingerprints partition paths and schemas; coverage is archive metadata",
    ]
    schemas = {tuple(schema.items()) for schema in partitions.values()}
    lineage.extend(
        "Observed Parquet schema: " + ", ".join(f"{name} [{dtype}]" for name, dtype in schema)
        for schema in sorted(schemas)
    )
    if not partitions:
        lineage.append("No approved Parquet partitions were present in the supplied data root")
    fingerprint = canonical_json_hash(
        {
            "data_version": data_version,
            "lineage": lineage,
            "partition_schemas": partitions,
        }
    )
    return DataManifest(
        manifest_id=f"crypto-legacy-o0:{fingerprint}",
        dataset_id="crypto_legacy_campaign_1",
        data_version=data_version,
        content_hash=fingerprint,
        zone=ZoneId.ZONE_A,
        created_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        artifact_refs=list(partitions),
        lineage=lineage,
    )
