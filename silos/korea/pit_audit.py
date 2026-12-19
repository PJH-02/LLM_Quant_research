"""Audit supplied Korea data in Zone A and evaluate the local activation gate."""

from __future__ import annotations

import csv
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from importlib import import_module
from pathlib import Path
from typing import Any, cast
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import polars as pl

from core.contracts import SiloStatus
from core.exceptions import LookaheadViolationError, ZoneAccessDeniedError

from .data_adapter import (
    _IS_END_DATE,
    SEALED_FILENAME_TOKENS,
    _checked_zone_a_path,
    _read_csv,
    _source_frame,
)

__all__ = ["SEALED_FILENAME_TOKENS", "KoreaPitAuditReport", "audit_korea_sources"]

_UNAVAILABLE = ("pre_2025_futures_1m", "intraday_investor_flow_is", "options_iv_history")


@dataclass(frozen=True)
class KoreaPitAuditReport:
    pit_audit_passed: bool
    external_execution_confirmed: bool
    silo_effective_status: SiloStatus
    verified_sources: list[dict[str, Any]]
    unavailable_categories: list[str]
    issues: list[str]


class _ExcelReaderUnavailable(ValueError):
    """An optional Excel format or reader is unavailable."""


def _read_excel(path: Path, cutoff: date) -> pl.DataFrame:
    if path.suffix.casefold() == ".xls":
        raise _ExcelReaderUnavailable("MISSING_EXCEL_READER: convert BIFF .xls to CSV")
    try:
        engine = import_module("openpyxl")
    except ModuleNotFoundError as exc:
        raise _ExcelReaderUnavailable(
            "MISSING_EXCEL_READER: install openpyxl or convert to CSV"
        ) from exc
    with path.open("rb") as source:
        try:
            workbook = engine.load_workbook(
                source, read_only=True, data_only=True, keep_links=False
            )
        except KeyError as exc:
            raise ValueError("INVALID_EXCEL_WORKBOOK") from exc
        try:
            sheet = workbook.active
            if sheet is None:
                raise ValueError("INVALID_HEADER: workbook has no active worksheet")
            return _source_frame(
                cast(Iterable[Sequence[object]], sheet.iter_rows(values_only=True)),
                date_col=None,
                is_bar_end_kst=None,
                cutoff=cutoff,
                encoding="utf-8",
            )
        finally:
            workbook.close()


def audit_korea_sources(
    source_paths: list[Path],
    *,
    is_end_date: str = "2024-12-31",
    external_execution_confirmed: bool = False,
) -> KoreaPitAuditReport:
    """Verify admitted IS rows and apply the activation gate.

    The cutoff applies before row payload validation. The caller supplies the
    execution confirmation from the KR entry in policies/silo_backlog.yaml.
    """
    if type(external_execution_confirmed) is not bool:
        raise TypeError("external_execution_confirmed must be a bool")
    cutoff = date.fromisoformat(is_end_date)
    if cutoff > _IS_END_DATE:
        raise ZoneAccessDeniedError("Requested audit cutoff exceeds Zone A IS_END")

    verified: list[dict[str, Any]] = []
    issues: list[str] = []
    failed = False
    for path in source_paths:
        try:
            source = _checked_zone_a_path(path)
        except ZoneAccessDeniedError as exc:
            issues.append(str(exc))
            continue
        except (OSError, RuntimeError) as exc:
            issues.append(f"SOURCE_PATH_ERROR: {path.name} ({type(exc).__name__})")
            failed = True
            continue
        try:
            suffix = path.suffix.casefold()
            if suffix == ".csv":
                stem = source.stem.casefold()
                toss_minute = "toss" in stem and "1m" in stem
                data = _read_csv(
                    source,
                    date_col=None,
                    is_bar_end_kst=True if toss_minute else None,
                    cutoff=cutoff,
                )
            elif suffix in {".xlsx", ".xls"}:
                data = _read_excel(source, cutoff)
            else:
                raise ValueError("UNSUPPORTED_SOURCE_TYPE")
        except (
            OSError,
            UnicodeError,
            csv.Error,
            BadZipFile,
            ParseError,
            pl.exceptions.PolarsError,
        ) as exc:
            issues.append(f"SOURCE_READ_ERROR: {path.name} ({type(exc).__name__})")
            failed = True
            continue
        except (ValueError, LookaheadViolationError) as exc:
            issues.append(f"{exc} ({path.name})")
            failed = True
            continue
        if data.is_empty():
            issues.append(f"NO_IS_ROWS: {path.name}")
            failed = True
            continue
        verified.append(
            {
                "path": str(path),
                "rows": data.height,
                "columns": data.columns,
                "first_ts": data["ts"][0].isoformat(),
                "last_ts": data["ts"][-1].isoformat(),
                "has_available_time": "available_time" in data.columns,
            }
        )

    if not verified:
        issues.append("NO_VERIFIED_SOURCES")
    passed = bool(verified) and not failed
    status = SiloStatus.BLOCKED_DATA
    if passed:
        status = SiloStatus.ACTIVE if external_execution_confirmed else SiloStatus.STAGED
    return KoreaPitAuditReport(
        passed, external_execution_confirmed, status, verified, list(_UNAVAILABLE), issues
    )
