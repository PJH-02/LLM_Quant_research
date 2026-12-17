"""Import prior market exposure from registry records and AG cycle metadata."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from pydantic import JsonValue

from core.contracts import LedgerProtocol, SiloId, canonical_json_hash
from core.schemas import ExposureEvent, LedgerEvent

from .data_bridge import ZONE_A_ALLOWED_END_MS, _checked_path

_LOG = logging.getLogger(__name__)
_SOURCE = "LEGACY_IMPORT"
_SCOPE_KEYS = (
    "family",
    "strategy_family",
    "symbols",
    "start",
    "end",
    "start_utc",
    "end_utc",
    "start_date",
    "end_date",
    "start_ms",
    "end_ms",
    "date_range",
    "window",
    "logical_window",
    "year",
    "lane",
    "cycle",
    "spec",
    "spec_id",
    "data_path",
    "evidence_scope",
)
_RESTRICTED = re.compile(r"(?<![a-z0-9])(?:sealed|oos|zone_b)(?![a-z0-9])", re.IGNORECASE)
_YEAR = re.compile(r"\b(\d{4})(?=$|[-/_])")
_CYCLE = re.compile(r"\bCycle (\d+)\b", re.IGNORECASE)
_AG_FAMILY = re.compile(r"\bag_[a-z0-9_]+\b")


def _restricted(value: JsonValue) -> bool:
    if isinstance(value, str):
        return bool(_RESTRICTED.search(value)) or any(
            int(year) >= 2025 for year in _YEAR.findall(value)
        )
    if isinstance(value, list):
        return any(_restricted(item) for item in value)
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, int) and (
                (key == "year" and item >= 2025)
                or (key in {"start_ms", "end_ms"} and item > ZONE_A_ALLOWED_END_MS)
            ):
                return True
            if _restricted(key) or _restricted(item):
                return True
    return False


def _utc_timestamp(raw: JsonValue) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise TypeError("Legacy exposure timestamp must be an ISO datetime")
    at = datetime.fromisoformat(raw)
    if at.tzinfo is None:
        raise ValueError("Legacy exposure timestamp has no timezone")
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _registry_exposures(root: Path, source_repo: str) -> Iterator[ExposureEvent]:
    path = _checked_path(root / "registry" / "runs.jsonl", within=root)
    records: dict[str, tuple[int, dict[str, JsonValue]]] = {}
    restricted_runs: set[str] = set()
    with path.open(encoding="utf-8") as registry:
        for lineno, line in enumerate(registry, 1):
            if not line.strip():
                continue
            raw = json.loads(line)
            if not isinstance(raw, dict):
                raise TypeError(f"{path}:{lineno}: expected a run registry object")
            if raw.get("event", "run") != "run":
                continue
            run_id = raw.get("run_id")
            if not isinstance(run_id, str) or not run_id.strip():
                raise ValueError(f"{path}:{lineno}: run_id is required")
            scope = {key: raw[key] for key in _SCOPE_KEYS if raw.get(key) is not None}
            if _restricted(scope) or _restricted(run_id):
                restricted_runs.add(run_id)
                continue
            _, merged = records.setdefault(run_id, (lineno, {}))
            for key, value in scope.items():
                if key != "data_path":
                    merged.setdefault(key, value)
            for key in ("logged_at", "spec_sha256"):
                if raw.get(key) is not None:
                    merged.setdefault(key, raw[key])
    for run_id, (lineno, record) in records.items():
        if run_id in restricted_runs:
            continue
        logged_at = _utc_timestamp(record.pop("logged_at", None))
        warnings = []
        if "symbols" not in record:
            warnings.append("Legacy registry does not record the symbol universe")
        if not (
            {"start", "end"} <= record.keys()
            or {"start_utc", "end_utc"} <= record.keys()
            or {"start_date", "end_date"} <= record.keys()
            or {"start_ms", "end_ms"} <= record.keys()
            or "date_range" in record
            or isinstance(record.get("window"), dict)
        ):
            warnings.append("Legacy registry does not record exact market date bounds")
        yield ExposureEvent(
            exposure_id=f"legacy:{source_repo}:{run_id}",
            evidence_scope={
                "source_kind": _SOURCE,
                "source_repo": source_repo,
                "run_id": run_id,
                **record,
            },
            source=_SOURCE,
            exposed_at=logged_at,
            artifact_refs=[f"{source_repo}/registry/runs.jsonl#L{lineno}"],
            evidence_warnings=warnings,
        )


def _ag_cycle_exposures(root: Path) -> Iterator[ExposureEvent]:
    if not _checked_path(root / ".git", within=root).exists():
        return
    result = subprocess.run(
        [
            "git",
            "--no-optional-locks",
            "-C",
            str(root),
            "log",
            "--reverse",
            "--no-notes",
            "--no-show-signature",
            "--regexp-ignore-case",
            "--grep=Cycle [0-9]",
            "--format=%H%x09%aI%x09%s",
            "HEAD",
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"},
    )
    seen: set[tuple[int, str]] = set()
    for line in result.stdout.splitlines():
        sha, authored, subject = line.split("\t", 2)
        if _restricted(subject):
            continue
        cycles = list(_CYCLE.finditer(subject))
        for index, cycle in enumerate(cycles):
            stop = cycles[index + 1].start() if index + 1 < len(cycles) else len(subject)
            family = _AG_FAMILY.search(subject, cycle.end(), stop)
            if family is None and len(cycles) == 1:
                family = _AG_FAMILY.search(subject)
            if family is None:
                continue
            number, name = int(cycle[1]), family[0]
            if (number, name) in seen:
                continue
            seen.add((number, name))
            yield ExposureEvent(
                exposure_id=f"legacy:crypto_research_ag:cycle:{number}:{name}",
                evidence_scope={
                    "source_kind": _SOURCE,
                    "source_repo": "crypto_research_ag",
                    "cycle": number,
                    "family": name,
                    "git_sha": sha,
                },
                source=_SOURCE,
                exposed_at=_utc_timestamp(authored),
                artifact_refs=[f"crypto_research_ag.git#{sha}"],
                evidence_warnings=[
                    "Cycle commit metadata does not establish market dates or symbols"
                ],
            )


def import_legacy_exposures(
    crypto_research_root: Path, crypto_ag_root: Path | None, ledger: LedgerProtocol
) -> list[ExposureEvent]:
    root = _checked_path(crypto_research_root)
    exposures = list(_registry_exposures(root, "crypto_research"))
    ag_root = _checked_path(crypto_ag_root) if crypto_ag_root is not None else None
    if ag_root is None or not ag_root.is_dir():
        _LOG.warning("crypto_research_ag root is unavailable; importing crypto_research only")
    else:
        if _checked_path(ag_root / "registry" / "runs.jsonl", within=ag_root).is_file():
            exposures.extend(_registry_exposures(ag_root, "crypto_research_ag"))
        else:
            _LOG.warning("crypto_research_ag registry/runs.jsonl is unavailable")
        exposures.extend(_ag_cycle_exposures(ag_root))

    append_event = getattr(ledger, "append_event", None)
    if callable(append_event):
        for event in exposures:
            identity = canonical_json_hash({"exposure_id": event.exposure_id})
            spec_hash = event.evidence_scope.get("spec_sha256")
            append_event(
                LedgerEvent(
                    event_id=identity,
                    event_type="EXPOSURE_IMPORTED",
                    timestamp=event.exposed_at
                    or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                    actor="crypto_legacy.exposure_importer",
                    node_id="local",
                    campaign_id="CR_CAMPAIGN_1",
                    silo=SiloId.CR,
                    spec_hash=spec_hash if isinstance(spec_hash, str) and spec_hash else "UNKNOWN",
                    policy_version="V4.3.1-E1",
                    visibility="LOCAL",
                    idempotency_key=identity,
                    payload=event.model_dump(mode="json"),
                )
            )
    return exposures
