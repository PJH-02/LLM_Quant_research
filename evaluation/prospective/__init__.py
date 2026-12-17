"""Day-1 Prospective Vault Ingestor package (T0_06)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from evaluation.prospective.binance_ingestor import (
        BinancePublicFetcher,
        HttpBinanceFetcher,
        ProspectiveIngestor,
    )
    from evaluation.prospective.vault_storage import (
        DiskCapacityStatus,
        VaultCorruptionError,
        VaultWriteReceipt,
        append_prospective_manifest,
        atomic_write_parquet_to_vault,
        check_vault_capacity,
        scan_for_nul_corruption,
    )

__all__ = [
    "BinancePublicFetcher",
    "DiskCapacityStatus",
    "HttpBinanceFetcher",
    "ProspectiveIngestor",
    "VaultCorruptionError",
    "VaultWriteReceipt",
    "append_prospective_manifest",
    "atomic_write_parquet_to_vault",
    "check_vault_capacity",
    "scan_for_nul_corruption",
]

_BINANCE_INGESTOR_EXPORTS = frozenset(
    {"BinancePublicFetcher", "HttpBinanceFetcher", "ProspectiveIngestor"}
)
_VAULT_STORAGE_EXPORTS = frozenset(
    {
        "DiskCapacityStatus",
        "VaultCorruptionError",
        "VaultWriteReceipt",
        "append_prospective_manifest",
        "atomic_write_parquet_to_vault",
        "check_vault_capacity",
        "scan_for_nul_corruption",
    }
)


def __getattr__(name: str) -> Any:
    if name in _BINANCE_INGESTOR_EXPORTS:
        from evaluation.prospective import binance_ingestor

        return getattr(binance_ingestor, name)
    if name in _VAULT_STORAGE_EXPORTS:
        from evaluation.prospective import vault_storage

        return getattr(vault_storage, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
