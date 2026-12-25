"""Collect the BRAIN operators and data fields of one account into a WQCatalog file.

BRAIN caps one /data-fields query at 10,000 rows and 50 rows per page, so the fields are read
dataset by dataset. Each finished dataset is one line of a partial file. A stopped run continues
from there, and the catalogue itself is only written at the end, in one rename.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from pydantic import ValidationError

from adapters.genomic_wqb.brain_reads import BrainReadError, BrainStopError, PoliteReader
from core.clock import utc_now_iso
from core.exceptions import PolicyViolationError
from silos.worldquant.catalog import CatalogField, CatalogOperator, WQCatalog, load_catalog
from silos.worldquant.sim_settings import AllowedSettings, SettingsError, parse_options

__all__ = ["add_settings", "catalog_status", "collect_catalog", "partial_path"]

_PAGE = 50
_QUERY_CAP = 10_000
_PARTIAL_MAX_AGE = timedelta(days=7)
_ESTIMATE_AFTER = 3
_PROGRESS_EVERY = 10
_DATASET = re.compile(r"[A-Za-z0-9_.-]{1,100}", re.ASCII)
_NAME = re.compile(r"[A-Za-z0-9_-]+", re.ASCII)


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def partial_path(directory: Path, account: str, region: str, universe: str, delay: int) -> Path:
    """Fields depend on the account, so its partial results are never mixed with another's."""
    for part in (account, region, universe):
        if not _NAME.fullmatch(part):
            raise ValueError(f"{part!r} cannot be part of a catalogue file name")
    return directory / f"{region}_{universe}_D{delay}.{account}.partial.jsonl"


class _Partial:
    """Append-only lines: a header, then one line for each finished dataset."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.header: dict[str, Any] | None = None
        self.fields: dict[str, list[CatalogField]] = {}
        if not path.exists():
            return
        raw = path.read_bytes()
        whole = raw[: raw.rfind(b"\n") + 1]
        if whole != raw:  # the last write was cut off
            with path.open("r+b") as handle:
                handle.truncate(len(whole))
        lines = [json.loads(line) for line in whole.decode("utf-8").splitlines()]
        if not lines:
            return
        started = datetime.fromisoformat(lines[0]["started_at_utc"])
        if datetime.now(UTC) - started > _PARTIAL_MAX_AGE:
            _say(
                f"The partial catalogue of {lines[0]['started_at_utc']} is too old. Starting over."
            )
            path.unlink()
            return
        self.header = lines[0]
        for line in lines[1:]:
            self.fields[line["dataset"]] = [CatalogField(**row) for row in line["fields"]]

    def _append(self, line: dict[str, Any]) -> None:
        with self.path.open("ab") as handle:
            handle.write((json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())

    def start(self, operators: list[CatalogOperator], datasets: dict[str, int]) -> dict[str, Any]:
        self.header = {
            "started_at_utc": utc_now_iso(),
            "operators": [item.model_dump(mode="json") for item in operators],
            "datasets": datasets,
        }
        self._append(self.header)
        return self.header

    def add(self, dataset: str, fields: list[CatalogField]) -> None:
        self._append({"dataset": dataset, "fields": [f.model_dump(mode="json") for f in fields]})
        self.fields[dataset] = fields


def _rows(reader: PoliteReader, path: str, query: dict[str, Any]) -> list[dict[str, Any]]:
    """Every row of a paged query, or an error when a page does not match ``count``."""
    rows: list[dict[str, Any]] = []
    count: int | None = None
    while count is None or len(rows) < count:
        page = reader.get(f"{path}?{urlencode({**query, 'limit': _PAGE, 'offset': len(rows)})}")
        found = page.get("results") if isinstance(page, dict) else None
        total = page.get("count") if isinstance(page, dict) else None
        if not isinstance(found, list) or type(total) is not int or total < 0:
            raise BrainReadError(f"{path}: a page has no results or count")
        if total >= _QUERY_CAP:
            raise BrainReadError(f"{path}: {total} rows reach the {_QUERY_CAP} cap of one query")
        if count is not None and total != count:
            raise BrainReadError(f"{path}: count changed from {count} to {total}")
        count = total
        if len(found) != min(_PAGE, count - len(rows)):
            raise BrainReadError(f"{path}: received {len(rows) + len(found)} of {count} rows")
        if not all(isinstance(row, dict) for row in found):
            raise BrainReadError(f"{path}: a row is not an object")
        rows += found
        if len(rows) == count and page.get("next"):
            raise BrainReadError(f"{path}: there is a next page after all {count} rows")
    return rows


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _operators(reader: PoliteReader) -> list[CatalogOperator]:
    body = reader.get("/operators")
    rows = body.get("results") if isinstance(body, dict) else body
    if not isinstance(rows, list) or not rows:
        raise BrainReadError("/operators: no operators")
    if isinstance(body, dict) and (body.get("next") or body.get("count") != len(rows)):
        raise BrainReadError("/operators: the list is not complete")
    operators = []
    for row in rows:
        if not isinstance(row, dict):
            raise BrainReadError("/operators: a row is not an object")
        scope = row.get("scope")
        operators.append(
            CatalogOperator(
                name=row.get("name"),  # type: ignore[arg-type]
                category=_text(row.get("category")),
                scope=tuple([scope] if isinstance(scope, str) else scope or ()),
                definition=_text(row.get("definition")),
                description=_text(row.get("description")),
            )
        )
    if len({operator.name for operator in operators}) != len(operators):
        raise BrainReadError("/operators: the same operator came twice")
    return operators


def _allowed_settings(
    reader: PoliteReader, region: str
) -> tuple[AllowedSettings | None, str | None]:
    """The allowed settings, or why there are none. Then only the defaults can be simulated."""
    body = reader.read(lambda client: client.simulation_options())
    try:
        if reader.client.request_error or body is None:
            raise SettingsError(reader.client.request_error or "BRAIN returned no JSON")
        return parse_options(body, region), None
    except SettingsError as exc:
        reason = reader.client.explain(str(exc))
        _say(f"No allowed settings: {reason}. Only the default settings can be simulated.")
        return None, reason


def _field(reader: PoliteReader, row: dict[str, Any], dataset: str) -> CatalogField:
    owner, category = row.get("dataset"), row.get("category")
    name = reader.client.explain(row.get("id"))[:100]
    # A filter that BRAIN ignored would return fields of every dataset.
    if not isinstance(owner, dict) or owner.get("id") != dataset:
        raise BrainReadError(f"field {name} does not belong to dataset {dataset}")
    try:
        return CatalogField(
            id=row.get("id"),  # type: ignore[arg-type]
            description=_text(row.get("description")),
            dataset_id=dataset,
            category=_text(category.get("id") if isinstance(category, dict) else category),
            type=row.get("type"),  # type: ignore[arg-type]
            coverage=row.get("coverage"),
            user_count=row.get("userCount"),
            alpha_count=row.get("alphaCount"),
        )
    except ValidationError as exc:
        bad = exc.errors()[0]
        raise BrainReadError(
            f"field {name} has an unknown {bad['loc'][0]}: "
            f"{reader.client.explain(bad['input'])[:100]}"
        ) from exc


def _dataset_fields(
    reader: PoliteReader, grid: dict[str, Any], dataset: str, expected: int
) -> list[CatalogField]:
    rows = _rows(reader, "/data-fields", {**grid, "dataset.id": dataset})
    fields = [_field(reader, row, dataset) for row in rows]
    _verify(fields, dataset, expected)
    return fields


def _verify(fields: list[CatalogField], dataset: str, expected: int | None) -> None:
    """Fresh and resumed datasets pass the same test."""
    if any(field.dataset_id != dataset for field in fields):
        raise BrainReadError("a field belongs to another dataset")
    if len({field.id for field in fields}) != len(fields):
        raise BrainReadError("the same field came twice, so another one is missing")
    # No reason for a difference is known yet, so none is accepted.
    if len(fields) != expected:
        raise BrainReadError(f"received {len(fields)} fields, but /data-sets announces {expected}")


def _pages(count: int) -> int:
    return max(1, math.ceil(count / _PAGE))


def _write_new(path: Path, catalog: WQCatalog) -> None:
    """Publish in one step. The caller holds the lock of ``path``."""
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(catalog.model_dump_json(), encoding="utf-8")
        load_catalog(temporary)
        if path.exists():
            raise PolicyViolationError(f"Catalogue already exists: {path}")
        os.rename(temporary, path)  # on Windows this also refuses an existing file
    finally:
        temporary.unlink(missing_ok=True)


def collect_catalog(
    reader: PoliteReader,
    *,
    partial: Path,
    out: Path,
    region: str,
    universe: str,
    delay: int,
    datasets: Sequence[str] = (),
) -> dict[str, Any]:
    """Collect what the partial file lacks, then write ``out`` and name every gap in it."""
    began = time.monotonic()
    grid = {"region": region, "universe": universe, "delay": delay, "instrumentType": "EQUITY"}
    state = _Partial(partial)
    header = state.header
    if header is None:
        operators = _operators(reader)
        listed: dict[str, int] = {}
        for row in _rows(reader, "/data-sets", grid):
            name, size = row.get("id"), row.get("fieldCount")
            if not isinstance(name, str) or not _DATASET.fullmatch(name) or name in listed:
                raise BrainReadError("/data-sets: an unusable or repeated dataset id")
            if type(size) is not int or size < 0:
                raise BrainReadError(f"/data-sets: {name} has no usable fieldCount")
            listed[name] = size
        header = state.start(operators, listed)
    allowed, settings_error = _allowed_settings(reader, region)
    available: dict[str, int] = header["datasets"]
    for name, kept in list(state.fields.items()):
        try:
            _verify(kept, name, available.get(name))
        except BrainReadError as exc:
            _say(f"Dataset {name} is collected again: {exc}")
            del state.fields[name]
    if unknown := sorted(set(datasets) - available.keys()):
        raise PolicyViolationError(f"This account has no dataset {', '.join(unknown)}")
    wanted = [name for name in available if not datasets or name in datasets]
    todo = [name for name in wanted if name not in state.fields]
    _say(f"{len(wanted)} datasets, {len(wanted) - len(todo)} already collected.")

    failures: dict[str, str] = {}
    pages_total = sum(_pages(available[name]) for name in todo)
    pages_done = 0
    fields_began = time.monotonic()
    try:
        for number, name in enumerate(todo, 1):
            try:
                state.add(name, _dataset_fields(reader, grid, name, available[name]))
            except BrainStopError:
                raise
            except BrainReadError as exc:
                failures[name] = str(exc)
                _say(f"Dataset {name} failed: {exc}")
            pages_done += _pages(available[name])
            if number == _ESTIMATE_AFTER or number % _PROGRESS_EVERY == 0:
                rate = (time.monotonic() - fields_began) / pages_done
                left = rate * (pages_total - pages_done) / 60
                _say(f"{number}/{len(todo)} datasets, about {left:.0f} minutes left.")
    except (BrainStopError, KeyboardInterrupt) as exc:
        raise PolicyViolationError(
            f"Stopped: {str(exc) or 'interrupted'}. {len(state.fields)} datasets are kept in "
            f"{partial}. Run the same command again to continue"
        ) from exc

    if failures and not any(state.fields.get(name) for name in wanted):
        reasons = "; ".join(f"{name}: {reason}" for name, reason in failures.items())
        raise PolicyViolationError(f"No dataset could be collected. {reasons}")

    fields: dict[str, CatalogField] = {}
    repeated = []
    for name in wanted:
        for field in state.fields.get(name, []):
            first = fields.setdefault(field.id, field)
            if first is not field:
                repeated.append(field.id)
                if first.type != field.type:
                    raise PolicyViolationError(f"Field {field.id} has two types in two datasets")
    missing = [name for name in available if name not in wanted or name in failures]
    catalog = WQCatalog(
        region=region,
        universe=universe,
        delay=delay,  # type: ignore[arg-type]
        collected_at_utc=header["started_at_utc"],
        operators=tuple(CatalogOperator(**item) for item in header["operators"]),
        fields=tuple(fields.values()),
        missing_datasets=tuple(missing),
        allowed_settings=allowed,
    )
    _write_new(out, catalog)
    if not missing:
        partial.unlink()
    return {
        "status": "INCOMPLETE" if failures else "SUBSET" if missing else "COMPLETE",
        "path": str(out),
        "collected_at_utc": catalog.collected_at_utc,
        "operators": len(catalog.operators),
        "fields": len(catalog.fields),
        "datasets": len(wanted) - len(failures),
        "failed_datasets": failures,
        "missing_dataset_count": len(missing),
        "settings_error": settings_error,
        "fields_in_two_datasets": repeated,
        "requests": reader.requests,
        "elapsed_seconds": round(time.monotonic() - began, 1),
    }


def add_settings(reader: PoliteReader, catalog: WQCatalog, out: Path) -> dict[str, Any]:
    """A copy of ``catalog`` with the settings that BRAIN allows now. Needs one request."""
    allowed, reason = _allowed_settings(reader, catalog.region)
    if allowed is None:
        raise PolicyViolationError(f"No allowed settings, so nothing was written. {reason}")
    _write_new(out, catalog.model_copy(update={"allowed_settings": allowed}))
    return {
        "status": "SETTINGS_ADDED",
        "path": str(out),
        "allowed_settings": allowed.model_dump(mode="json"),
        "requests": reader.requests,
    }


def catalog_status(directory: Path) -> dict[str, Any]:
    """The catalogues in ``directory``. An unreadable file is listed with its error."""
    finished: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            catalog = load_catalog(path)
        except (OSError, ValueError) as exc:
            finished.append({"path": str(path), "error": type(exc).__name__})
            continue
        finished.append(
            {
                "path": str(path),
                "region": catalog.region,
                "universe": catalog.universe,
                "delay": catalog.delay,
                "collected_at_utc": catalog.collected_at_utc,
                "operators": len(catalog.operators),
                "fields": len(catalog.fields),
                "missing_datasets": len(catalog.missing_datasets),
                "allowed_settings": catalog.allowed_settings is not None,
            }
        )
    return {
        "finished": finished,
        "unfinished": [str(path) for path in sorted(directory.glob("*.partial.jsonl"))],
    }
