"""Researcher-local exposure records and system artifact lineage."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Any

from pydantic import JsonValue

from core.contracts import SiloId, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError
from core.file_lock import exclusive_file_lock
from core.schemas import LedgerEvent
from registry.ledger import AppendOnlyLedger

_LINEAGE = "ARTIFACT_LINEAGE"
_SHARED = "SHARED_EVALUATION_EXPOSURE"
_UNKNOWN = "UNKNOWN_EXPOSURE"
_MONTH_PATTERN = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_EVALUATION_SOURCES = {
    "EVALUATION",
    "EVALUATION_RELEASE",
    "PEER",
    "PEER_EXPORT",
    "PEER_IMPORT",
    "RELEASE",
}


class HumanDirectionRequiredError(PolicyViolationError):
    """A mandate change requires a recorded human direction for the new mandate."""


def _require_id(value: str, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a nonblank string")


def _ids(values: list[str], label: str) -> list[str]:
    for value in values:
        _require_id(value, label)
    return sorted(set(values))


def _refs(value: object) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise PolicyViolationError("Local artifact and exposure references must be string arrays")
    return list(value)


def _month(value: str) -> str:
    if not _MONTH_PATTERN.fullmatch(value) or value.startswith("0000"):
        raise ValueError("month_bucket must be a calendar month in YYYY-MM form")
    return value


def scope_time(value: object, *, end: bool = False, allow_date: bool = True) -> datetime | None:
    """Parse a UTC scope bound, including an inclusive date-only end."""
    if not isinstance(value, str):
        return None
    try:
        point = datetime.fromisoformat(value)
    except ValueError:
        return None
    if point.tzinfo is not None:
        return point.astimezone(UTC)
    if allow_date and len(value) == 10:
        return datetime.combine(point.date(), time.max if end else time.min, UTC)
    return None


def known_scope_terms(value: object) -> set[str]:
    """Normalize a scope dimension when its full set of terms is known."""
    if not isinstance(value, list) or any(
        not isinstance(item, str) or item.strip().upper() in {"", "UNKNOWN", "*"} for item in value
    ):
        return set()
    return {item.strip().casefold() for item in value}


def _windows_overlap(scope: dict[str, Any], seen: dict[str, Any]) -> bool:
    start = scope_time(scope.get("start_utc"))
    end = scope_time(scope.get("end_utc"), end=True)
    seen_start = scope_time(seen.get("start_utc"))
    seen_end = scope_time(seen.get("end_utc"), end=True)
    bucket = seen.get("month_bucket")
    if (
        isinstance(bucket, str)
        and start is not None
        and end is not None
        and _MONTH_PATTERN.fullmatch(bucket)
        and not start.strftime("%Y-%m") <= bucket <= end.strftime("%Y-%m")
    ):
        return False
    return not (
        (start and seen_end and start > seen_end) or (end and seen_start and end < seen_start)
    )


def evidence_scopes_overlap(scope: dict[str, Any], seen: dict[str, Any]) -> bool:
    """Return whether the scopes could share market observations."""
    for dimension in ("markets", "instruments"):
        requested = known_scope_terms(scope.get(dimension))
        observed = known_scope_terms(seen.get(dimension))
        if requested and observed and requested.isdisjoint(observed):
            return False
    # Unequal instrument-set hashes cannot establish that two sets are disjoint.
    return _windows_overlap(scope, seen)


def _mandate_context(connection: sqlite3.Connection, mandate_id: str) -> sqlite3.Row:
    mandate: sqlite3.Row | None = connection.execute(
        "SELECT campaign_id, silo, policy_version, created_at_utc FROM mandates "
        "WHERE mandate_id = ? ORDER BY seq_id DESC LIMIT 1",
        (mandate_id,),
    ).fetchone()
    if mandate is None:
        raise HumanDirectionRequiredError(f"Local mandate {mandate_id!r} does not exist")
    campaign_id = mandate["campaign_id"]
    if not isinstance(campaign_id, str) or not campaign_id.strip():
        raise HumanDirectionRequiredError(f"Local mandate {mandate_id!r} has no campaign")
    return mandate


def _ledger_time(value: object) -> datetime:
    timestamp = scope_time(value, allow_date=False)
    if timestamp is None:
        raise HumanDirectionRequiredError(
            "A local mandate or evaluation record lacks a valid UTC time"
        )
    return timestamp


def _latest_mandate_evaluation(
    connection: sqlite3.Connection, mandate_id: str, since: datetime
) -> datetime:
    rows = connection.execute(
        """
        SELECT v.created_at_utc, v.decided_at_utc
        FROM verdicts AS v LEFT JOIN cohorts AS c ON c.cohort_id = v.cohort_id
        WHERE json_extract(v.payload_json, '$.mandate_id') = :mandate
           OR json_extract(v.payload_json, '$.evidence_scope.mandate_id') = :mandate
           OR json_extract(c.evidence_scope_json, '$.mandate_id') = :mandate
        UNION ALL
        SELECT e.created_at_utc, e.exposed_at_utc
        FROM exposures AS e LEFT JOIN cohorts AS c ON c.cohort_id = e.cohort_id
        WHERE upper(e.source) IN ('RELEASE', 'EVALUATION_RELEASE')
          AND (
              json_extract(e.payload_json, '$.mandate_id') = :mandate
              OR json_extract(e.evidence_scope_json, '$.mandate_id') = :mandate
              OR json_extract(c.evidence_scope_json, '$.mandate_id') = :mandate
              OR EXISTS (
                  SELECT 1 FROM json_each(e.payload_json, '$.artifact_refs') WHERE value = :mandate
              )
          )
        UNION ALL
        SELECT created_at_utc, event_timestamp_utc
        FROM events
        WHERE upper(event_type) IN ('RELEASE', 'EVALUATION_RELEASE')
          AND (correlation_id = :mandate OR json_extract(payload_json, '$.mandate_id') = :mandate)
        """,
        {"mandate": mandate_id},
    )
    return max(
        (_ledger_time(value) for row in rows for value in row if value is not None),
        default=since,
    )


@dataclass(frozen=True)
class _Exposure:
    source: str
    scope: dict[str, Any]
    parents: list[str]
    warnings: set[str]


@dataclass
class _LineageSnapshot:
    exposures: dict[str, _Exposure]
    artifact_parents: dict[str, set[str]]
    artifact_exposures: dict[str, set[str]]
    release_exposures: dict[str, set[str]]

    def walk(self, artifact_ids: list[str]) -> tuple[list[str], list[str]]:
        pending = deque(("artifact", ref) for ref in artifact_ids)
        visited: set[tuple[str, str]] = set()
        evidence: set[str] = set()
        warnings: set[str] = set()
        while pending:
            node = pending.popleft()
            if node in visited:
                continue
            visited.add(node)
            kind, identifier = node
            if kind == "artifact":
                pending.extend(
                    ("artifact", ref) for ref in self.artifact_parents.get(identifier, ())
                )
                pending.extend(
                    ("exposure", ref) for ref in self.artifact_exposures.get(identifier, ())
                )
                if identifier in self.exposures or identifier in self.release_exposures:
                    pending.append(("exposure", identifier))
            else:
                exposure = self.exposures.get(identifier)
                releases = self.release_exposures.get(identifier)
                if exposure is not None:
                    evidence.add(identifier)
                    warnings.update(exposure.warnings)
                    pending.extend(("exposure", ref) for ref in exposure.parents)
                if releases:
                    pending.extend(("exposure", ref) for ref in releases)
                if exposure is None and not releases:
                    warnings.add(_UNKNOWN)
        return sorted(evidence), sorted(warnings)


class ExposureGraph:
    def __init__(self, ledger: AppendOnlyLedger) -> None:
        self._ledger = ledger

    def record_manifest_exposure(
        self,
        *,
        actor_node: str,
        zone: ZoneId,
        dataset_version: str,
        instrument_set_hash: str,
        month_bucket: str,
        source_kind: str,
        artifact_refs: list[str],
        parent_exposure_ids: list[str],
    ) -> str:
        """Record one manifest's dataset, instrument set, month, zone and source."""
        if zone is not self._ledger.zone:
            raise PolicyViolationError("Manifest exposure must be recorded in its local zone")
        _require_id(actor_node, "actor_node")
        _require_id(dataset_version, "dataset_version")
        _require_id(instrument_set_hash, "instrument_set_hash")
        _require_id(source_kind, "source_kind")
        scope = {
            "dataset_version": dataset_version,
            "instrument_set_hash": instrument_set_hash,
            "month_bucket": _month(month_bucket),
            "zone": zone.value,
            "source_kind": source_kind,
            "data_accessed": True,
        }
        payload = {
            "artifact_refs": _ids(artifact_refs, "artifact_ref"),
            "parent_exposure_ids": _ids(parent_exposure_ids, "parent_exposure_id"),
        }
        record = {
            "actor": actor_node,
            "source": source_kind,
            "evidence_scope_json": scope,
            "payload_json": payload,
        }
        exposure_id = canonical_json_hash(record)
        # Keep the first observed timestamp when the same manifest is retried.
        with exclusive_file_lock(self._ledger.db_path.with_suffix(".manifest.lock")):
            if not self._ledger.query_events(
                table="exposures", filters={"exposure_id": exposure_id}, limit=1
            ):
                self._ledger.insert_record(
                    "exposures",
                    {
                        "exposure_id": exposure_id,
                        "exposed_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                        **record,
                    },
                    idempotency_key=exposure_id,
                )
        return exposure_id

    def record_human_direction(
        self, *, actor: str, mandate_id: str, rationale: str, seen_release_ids: list[str]
    ) -> str:
        """Record the human decision and the releases it took into account."""
        with self._ledger._reader() as connection:
            mandate = _mandate_context(connection, mandate_id)
        _require_id(rationale, "rationale")
        payload: dict[str, JsonValue] = {
            "mandate_id": mandate_id,
            "rationale": rationale,
            "seen_release_ids": list(_ids(seen_release_ids, "seen_release_id")),
        }
        spec_hash = canonical_json_hash(payload)
        event_id = "human_direction:" + canonical_json_hash(
            {
                "actor": actor,
                "campaign_id": mandate["campaign_id"],
                "silo": mandate["silo"],
                "policy_version": mandate["policy_version"],
                "mandate_recorded_at_utc": mandate["created_at_utc"],
                "spec_hash": spec_hash,
            }
        )
        return self._ledger.append_event(
            LedgerEvent(
                event_id=event_id,
                event_type="human_direction",
                timestamp=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                actor=actor,
                node_id=actor,
                campaign_id=mandate["campaign_id"],
                silo=SiloId(mandate["silo"]),
                spec_hash=spec_hash,
                policy_version=mandate["policy_version"],
                visibility="LOCAL",
                correlation_id=mandate_id,
                idempotency_key=event_id,
                payload=payload,
            )
        )

    def propagate_system_exposure(
        self,
        target_artifact_id: str,
        *,
        used_artifact_refs: list[str],
        parent_card_ids: list[str],
    ) -> tuple[list[str], list[str]]:
        """Append the artifact's dependencies and resolve their local exposure union."""
        _require_id(target_artifact_id, "target_artifact_id")
        parents = _ids(used_artifact_refs + parent_card_ids, "parent artifact")
        if parents:
            payload = {"target_artifact_id": target_artifact_id, "used_artifact_refs": parents}
            lineage_id = "artifact_lineage:" + canonical_json_hash(payload)
            self._ledger.insert_record(
                "exposures",
                {
                    "exposure_id": lineage_id,
                    "evidence_scope_json": {"data_accessed": False},
                    "source": _LINEAGE,
                    "payload_json": payload,
                },
                idempotency_key=lineage_id,
            )
        return self._snapshot().walk([target_artifact_id])

    def assert_mandate_change_authorized(
        self, new_mandate_id: str, prev_mandate_id: str, *, has_human_direction_event: bool
    ) -> None:
        """Require local human direction when the mandate ID changes."""
        if new_mandate_id == prev_mandate_id:
            return
        if has_human_direction_event:
            with self._ledger._reader() as connection:
                previous = _mandate_context(connection, prev_mandate_id)
                target = _mandate_context(connection, new_mandate_id)
                direction = connection.execute(
                    "SELECT created_at_utc, event_timestamp_utc FROM events "
                    "WHERE event_type = 'human_direction' AND correlation_id = ? "
                    "AND campaign_id = ? AND silo = ? AND policy_version = ? "
                    "ORDER BY seq_id DESC LIMIT 1",
                    (
                        new_mandate_id,
                        target["campaign_id"],
                        target["silo"],
                        target["policy_version"],
                    ),
                ).fetchone()
                if direction is not None:
                    # Require both the event time and durable ledger time to postdate the prior evidence.
                    recorded = _ledger_time(direction["created_at_utc"])
                    stated = _ledger_time(direction["event_timestamp_utc"])
                    previous_start = _ledger_time(previous["created_at_utc"])
                    cutoff = max(
                        previous_start,
                        _ledger_time(target["created_at_utc"]),
                        _latest_mandate_evaluation(connection, prev_mandate_id, previous_start),
                    )
                    if min(recorded, stated) > cutoff:
                        return
        raise HumanDirectionRequiredError(f"Mandate {new_mandate_id!r} requires human_direction")

    def _snapshot(self) -> _LineageSnapshot:
        exposures: dict[str, _Exposure] = {}
        artifact_parents: defaultdict[str, set[str]] = defaultdict(set)
        artifact_exposures: defaultdict[str, set[str]] = defaultdict(set)
        release_exposures: defaultdict[str, set[str]] = defaultdict(set)
        with self._ledger._reader() as connection:
            for row in connection.execute(
                "SELECT exposure_id, source, evidence_scope_json, payload_json FROM exposures"
            ):
                exposure_id = row["exposure_id"]
                source = row["source"] or ""
                scope = json.loads(row["evidence_scope_json"])
                payload = json.loads(row["payload_json"])
                if source == _LINEAGE and exposure_id.startswith("artifact_lineage:"):
                    artifact_parents[payload["target_artifact_id"]].update(
                        _refs(payload["used_artifact_refs"])
                    )
                if scope.get("data_accessed") is False:
                    continue
                warnings = set(_refs(payload.get("evidence_warnings", [])))
                source_label = (scope.get("source_kind") or source).upper()
                if (
                    source.upper() in _EVALUATION_SOURCES
                    or source_label in _EVALUATION_SOURCES
                    or scope.get("shared_evaluation") is True
                ):
                    warnings.add(_SHARED)
                if scope.get("window_exposed_before_evaluation") == "UNKNOWN":
                    warnings.add(_UNKNOWN)
                exposures[exposure_id] = _Exposure(
                    source_label,
                    scope,
                    _refs(payload.get("parent_exposure_ids", [])),
                    warnings,
                )
                for ref in _refs(payload.get("artifact_refs", [])):
                    artifact_exposures[ref].add(exposure_id)
                if release_id := payload.get("release_id"):
                    release_exposures[release_id].add(exposure_id)
            for row in connection.execute(
                "SELECT artifact_ref_id, exposure_id FROM artifact_refs WHERE exposure_id IS NOT NULL"
            ):
                artifact_exposures[row["artifact_ref_id"]].add(row["exposure_id"])
            for row in connection.execute(
                "SELECT card_id, parents_json, model_manifest, skill_version, payload_json FROM cards"
            ):
                card_id = row["card_id"]
                card = json.loads(row["payload_json"])
                artifact_parents[card_id].update(_refs(json.loads(row["parents_json"])))
                artifact_parents[card_id].update(_refs(card.get("artifact_refs", [])))
                artifact_parents[card_id].update(
                    ref
                    for ref in (
                        row["model_manifest"],
                        row["skill_version"],
                        card.get("lock", {}).get("mandate_id"),
                        card.get("card", {}).get("context_snapshot_id"),
                    )
                    if isinstance(ref, str) and ref
                )
                artifact_exposures[card_id].update(_refs(card.get("peer_exposure_refs", [])))
            for row in connection.execute(
                "SELECT event_id, correlation_id, payload_json FROM events "
                "WHERE event_type = 'human_direction'"
            ):
                payload = json.loads(row["payload_json"])
                release_ids = _refs(payload["seen_release_ids"])
                artifact_exposures[row["event_id"]].update(release_ids)
                artifact_exposures[row["correlation_id"]].update(release_ids)
        return _LineageSnapshot(exposures, artifact_parents, artifact_exposures, release_exposures)

    def scope_exposure(
        self, scope: dict[str, Any], candidate_ids: list[str]
    ) -> tuple[bool, list[str]]:
        """Report possible graph exposure and recent observation months to exclude."""
        snapshot = self._snapshot()
        _, warnings = snapshot.walk(candidate_ids)
        exposed = _UNKNOWN in warnings
        excluded_months: set[str] = set()
        for exposure in snapshot.exposures.values():
            family = exposure.scope.get("mechanism_family")
            bucket = exposure.scope.get("month_bucket")
            if (
                (
                    exposure.source == "RECENT_OBS"
                    or exposure.scope.get("zone_label") == "RECENT_OBS"
                )
                and (family is None or family == scope.get("mechanism_family"))
                and isinstance(bucket, str)
                and _MONTH_PATTERN.fullmatch(bucket)
                and _windows_overlap(scope, exposure.scope)
            ):
                excluded_months.add(bucket)
            elif evidence_scopes_overlap(scope, exposure.scope):
                exposed = True
        return exposed or bool(excluded_months), sorted(excluded_months)
