"""Maintain scope verdicts and the current projection of their map cells.

Two Cards are linked as similar when their backtests moved together: the controller records
that as a BEHAVIORAL_OVERLAP event. A boolean ``similar_link`` in ``cards.payload_json`` counts
as well. Without either a Card contributes no link and cannot trigger CROWDED by itself.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from typing import Any

from core.clock import utc_now_iso
from core.contracts import (
    EvidenceStatus,
    ExecutionStatus,
    VerdictDecision,
    ZoneId,
    canonical_json_hash,
)
from core.exceptions import AppendOnlyViolationError, ZoneAccessDeniedError
from core.schemas import LedgerEvent, LessonRecord, MapCellRecord, VerdictRecord
from registry.ledger import AppendOnlyLedger
from research.cycle.controller import BEHAVIORAL_OVERLAP, _CycleLedger

_COORDINATES = ("silo", "mechanism_family", "data_category", "horizon_bucket", "representation")
_OUTCOMES = {
    EvidenceStatus.REFUTED_IN_SCOPE: "REFUTED",
    EvidenceStatus.INCONCLUSIVE: "REJECTED_INCONCLUSIVE",
    EvidenceStatus.SUPPORTED_IN_SCOPE: "SUPPORTED",
}
_BLOCKED = {"BLOCKED_DATA", "BLOCKED_CAPABILITY", "BLOCKED_POLICY", "BLOCKED_EXECUTION"}
_CANDIDATE = {"FREEZE_PENDING", "FROZEN", "OOS_EVALUATED", "LIVE_PILOT_READY", "REPORTED"}
_Cell = tuple[str, ...]
_Row = dict[str, Any]


def _require_dev(ledger: AppendOnlyLedger) -> None:
    if ledger.zone is not ZoneId.ZONE_A:
        raise ZoneAccessDeniedError("research map requires a Zone A ledger")


@contextmanager
def _atomic(ledger: AppendOnlyLedger) -> Iterator[_CycleLedger]:
    # A controller UPDATE already runs on a private snapshot that it publishes as a
    # whole. Registry exposes single writes publicly. Until it offers public batch
    # transactions and Controller exposes a projection hook, reuse its snapshot journal
    # so the append-only records and current projection always publish together.
    if isinstance(ledger, _CycleLedger):
        yield ledger
    else:
        with ledger._writer() as connection:
            yield _CycleLedger(ledger, connection)


def _rows(ledger: AppendOnlyLedger, table: str) -> list[_Row]:
    # Callers supply fixed registry table names. Read complete lineage, including old rows.
    with ledger._reader() as connection:
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY seq_id")]


def _payload(row: _Row) -> _Row:
    value: _Row = json.loads(row["payload_json"])
    return value


def _version(card_id: str, version: int) -> str:
    return f"{card_id}:v{version}"


def _key(row: _Row) -> _Cell | None:
    values = tuple(row.get(field) for field in _COORDINATES)
    if any(not isinstance(value, str) or not value.strip() for value in values):
        return None
    return tuple(str(value) for value in values)


def _card_key(row: _Row) -> _Cell | None:
    payload = _payload(row)
    card = payload.get("card", payload)
    cell = card.get("map_cell") or {}
    return _key({**cell, "silo": row["silo"], "representation": row["representation"]})


def _scope_key(scope: _Row) -> _Cell | None:
    return _key({**(scope.get("map_cell") or {}), **scope})


def _refs(payload: _Row, *keys: str) -> set[str]:
    result: set[str] = set()
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str):
            result.add(value)
        elif isinstance(value, list):
            result.update(item for item in value if isinstance(item, str))
    return result


def _clone(row: _Row, **changes: Any) -> _Row:
    return {**{k: v for k, v in row.items() if k not in {"seq_id", "created_at_utc"}}, **changes}


def _write_projection(old: _Row, current: _Row, ledger: AppendOnlyLedger) -> None:
    # The schema uses a unique current lookup table for Controller and Triage. All
    # historical states are kept in map_cells_history before replacing this projection.
    refs = json.dumps(current["scope_verdict_refs_json"], separators=(",", ":"), ensure_ascii=False)
    payload = json.dumps(
        current["payload_json"], sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    with ledger._writer() as connection:
        cursor = connection.execute(
            """UPDATE map_cells SET label = ?, scope_verdict_refs_json = ?, payload_json = ?
            WHERE seq_id = ? AND label = ? AND scope_verdict_refs_json = ? AND payload_json = ?""",
            (
                current["label"],
                refs,
                payload,
                old["seq_id"],
                old["label"],
                old["scope_verdict_refs_json"],
                old["payload_json"],
            ),
        )
        if cursor.rowcount != 1:
            raise AppendOnlyViolationError("map cell projection changed during publication")


class DeterministicResearchMap:
    def __init__(
        self, ledger: AppendOnlyLedger, *, crowded_similarity_threshold: float = 0.50
    ) -> None:
        _require_dev(ledger)
        if (
            type(crowded_similarity_threshold) not in (int, float)
            or not 0 <= crowded_similarity_threshold <= 1
        ):
            raise ValueError("crowded_similarity_threshold must be between zero and one")
        self._ledger = ledger
        self._threshold = crowded_similarity_threshold

    def update_from_verdicts(
        self,
        verdicts: list[VerdictRecord],
        lessons: list[LessonRecord],
        ledger: AppendOnlyLedger,
    ) -> dict[str, Any]:
        # Distinct handles can name the same path and request different zones.
        # Reject the foreign handle before accessing its initialization or SQLite state.
        _require_dev(ledger)
        if ledger.db_path != self._ledger.db_path:
            raise ValueError("map update requires the same local ledger")
        for verdict in verdicts:
            if (verdict.evidence_scope or {}).get("zone") != ZoneId.ZONE_A.value:
                raise ZoneAccessDeniedError("map verdict requires Zone A evidence")

        with _atomic(ledger) as staged:
            current_scopes = {row["verdict_id"]: row for row in _rows(staged, "scope_verdicts")}
            count = 0
            for verdict in verdicts:
                if (
                    verdict.execution_status is not ExecutionStatus.VALID
                    or verdict.evidence_status not in _OUTCOMES
                    or (
                        verdict.evidence_status is EvidenceStatus.INCONCLUSIVE
                        and verdict.decision is not VerdictDecision.REJECT
                    )
                    or not verdict.verdict_id
                ):
                    continue
                scope: _Row = dict(verdict.evidence_scope or {})
                version = _version(scope["card_id"], scope["card_version"])
                outcome = _OUTCOMES[verdict.evidence_status]
                previous = current_scopes.get(verdict.verdict_id)
                if previous is not None:
                    if (
                        previous["hypothesis_version"] != version
                        or previous["outcome"] != outcome
                        or json.loads(previous["scope_json"]) != scope
                    ):
                        raise AppendOnlyViolationError(
                            "verdict identity already records a different scope or outcome"
                        )
                    continue
                record = {
                    "hypothesis_version": version,
                    "scope_json": scope,
                    "outcome": outcome,
                    "verdict_id": verdict.verdict_id,
                    "root_id": scope["root_id"],
                    "campaign_id": scope["campaign_id"],
                    "payload_json": {
                        "run_id": verdict.run_id,
                        "failure_tags": verdict.failure_tags,
                        "lessons": sorted(
                            {
                                lesson.lesson_id
                                for lesson in lessons
                                if lesson.hypothesis_version == version
                                and verdict.run_id in lesson.source_runs
                            }
                        ),
                        "active_candidate": scope.get("stage") == 3
                        and verdict.decision is VerdictDecision.ADVANCE,
                        "sharpe": verdict.sharpe,
                    },
                }
                staged.insert_record("scope_verdicts", record, idempotency_key=verdict.verdict_id)
                current_scopes[verdict.verdict_id] = {**record, "scope_json": json.dumps(scope)}
                count += 1

            sources = {
                verdict.run_id: "INVALID verdict"
                for verdict in verdicts
                if verdict.execution_status is ExecutionStatus.INVALID and verdict.run_id
            }
            stored = {row["verdict_id"]: row for row in _rows(staged, "verdicts")}
            for row in stored.values():
                if row["execution_status"] != "INVALID":
                    continue
                original = stored.get(row["supersedes_verdict_id"], row)
                if original["run_id"]:
                    sources.setdefault(original["run_id"], "INVALID verdict")
            for row in _rows(staged, "runs"):
                if row["execution_status"] == "INVALID":
                    sources.setdefault(row["run_id"], "INVALID run")
            events = {row["event_id"]: row for row in _rows(staged, "events")}
            for row in events.values():
                if (
                    row["event_type"] == "PEER_IMPORT"
                    and (old := events.get(row["supersedes_event_id"]))
                    and (run := _payload(old).get("run_id"))
                ):
                    sources.setdefault(run, f"superseded event {old['event_id']}")
            for run_id, reason in sorted(sources.items()):
                self._propagate(staged, run_id, reason)
            changed = self._refresh_cells(staged, {}, "Zone A evidence update")
        return {"scope_verdicts": count, "map_cells": len(changed)}

    def _refresh_cells(
        self,
        ledger: _CycleLedger,
        suspect: dict[_Cell, str],
        reason: str,
    ) -> list[str]:
        previous = {_key(row): row for row in _rows(ledger, "map_cells")}
        scopes = {row["verdict_id"]: row for row in _rows(ledger, "scope_verdicts")}
        cards = defaultdict(list)
        by_version: dict[str, _Cell] = {}
        for row in _rows(ledger, "cards"):
            if key := _card_key(row):
                cards[key].append(row)
                by_version[_version(row["card_id"], row["version"])] = key
        by_cell: dict[_Cell, list[_Row]] = defaultdict(list)
        flagged_versions: set[str] = set()
        usable_versions: set[str] = set()
        for scope in scopes.values():
            version = scope["hypothesis_version"]
            key = by_version.get(version) or _scope_key(json.loads(scope["scope_json"]))
            if _payload(scope).get("status") == "SUSPECT":
                flagged_versions.add(version)
            else:
                usable_versions.add(version)
                if key:
                    by_cell[key].append(scope)
        flagged_versions.difference_update(usable_versions)
        flagged_versions.update(
            _payload(event)["hypothesis_version"]
            for event in _rows(ledger, "events")
            if event["event_type"] == "CARD_SUSPECT"
        )

        linked = {
            link["hypothesis_version"]
            for event in _rows(ledger, "events")
            if event["event_type"] == BEHAVIORAL_OVERLAP
            # Similar to a run that turned out invalid is similar to nothing.
            and not {(link := _payload(event))["hypothesis_version"], link["other_version"]}
            & flagged_versions
        }

        changed = []
        for key in sorted(set(cards) | set(by_cell) | set(suspect)):
            old = previous.get(key)
            if old is None and key not in cards and key not in by_cell:
                continue
            payload = _payload(old) if old else {}
            if key in suspect:
                # Keep invalidated provenance visible as an audit marker while the
                # label and usable references are recalculated from surviving evidence.
                runs = sorted(set(payload.get("suspect_run_ids", [])) | {suspect[key]})
                payload.update(status="SUSPECT", suspect_run_ids=runs)
            members = cards[key]
            usable = by_cell[key]
            label = self._label(members, usable, payload, flagged_versions, linked)
            coords = dict(zip(_COORDINATES, key, strict=True))
            refs = sorted({row["verdict_id"] for row in usable})
            # A preexisting cell may refer to a peer or legacy scope without a current Card.
            if old:
                refs = sorted(
                    set(refs)
                    | {
                        ref
                        for ref in json.loads(old["scope_verdict_refs_json"])
                        if ref not in scopes or _payload(scopes[ref]).get("status") != "SUSPECT"
                    }
                )
            MapCellRecord.model_validate({**coords, "label": label, "scope_verdict_refs": refs})
            if old and (label, refs, payload) == (
                old["label"],
                json.loads(old["scope_verdict_refs_json"]),
                _payload(old),
            ):
                continue
            record = {
                **coords,
                "label": label,
                "scope_verdict_refs_json": refs,
                "payload_json": payload,
            }
            ledger.insert_record(
                "map_cells_history",
                {
                    **record,
                    "previous_label": old["label"] if old else None,
                    "reason": reason,
                },
            )
            if old:
                _write_projection(old, record, ledger)
                ledger._journal.append(partial(_write_projection, old, record))
            else:
                ledger.insert_record("map_cells", record)
            changed.append(canonical_json_hash(coords))
        return changed

    def _label(
        self,
        cards: list[_Row],
        scopes: list[_Row],
        payload: _Row,
        flagged_versions: set[str],
        linked: set[str],
    ) -> str:
        states = {row["lifecycle_state"] for row in cards}
        if payload.get("data_available") is False or (states and states <= _BLOCKED and not scopes):
            return "BLOCKED"
        eligible_cards = [
            row for row in cards if _version(row["card_id"], row["version"]) not in flagged_versions
        ]
        # The scope-level flag records the disposition at decision time. Only
        # currently usable scopes are passed in, so a SUSPECT flag cannot promote a cell.
        if any(_payload(row).get("active_candidate") is True for row in scopes) or any(
            row["lifecycle_state"] in _CANDIDATE for row in eligible_cards
        ):
            return "ACTIVE_CANDIDATE"
        latest = max(cards, key=lambda row: row["seq_id"], default=None)
        sample = (
            [
                row
                for row in eligible_cards
                if (row["campaign_id"], row["cycle_id"])
                == (latest["campaign_id"], latest["cycle_id"])
            ]
            if latest is not None
            else []
        )
        if (
            sample
            and sum(
                _payload(row).get("similar_link") is True
                or _version(row["card_id"], row["version"]) in linked
                for row in sample
            )
            / len(sample)
            > self._threshold
        ):
            return "CROWDED"
        if any(row["outcome"] in {"REFUTED", "REJECTED_INCONCLUSIVE"} for row in scopes):
            return "HAS_REJECTED_SCOPES"
        if scopes or states - {"PROPOSED", "EXACT_DUPLICATE", "DEFERRED"}:
            return "OPEN"
        return "UNEXPLORED"

    def propagate_suspect(self, invalid_run_id: str, reason: str) -> dict[str, list[str]]:
        if not invalid_run_id.strip():
            raise ValueError("invalid_run_id must be non-blank")
        if not reason.strip():
            raise ValueError("reason must be non-blank")
        with _atomic(self._ledger) as staged:
            return self._propagate(staged, invalid_run_id, reason)

    def _propagate(self, ledger: _CycleLedger, run_id: str, reason: str) -> dict[str, list[str]]:
        cards = {_version(row["card_id"], row["version"]): row for row in _rows(ledger, "cards")}
        scopes = {row["verdict_id"]: row for row in _rows(ledger, "scope_verdicts")}
        verdict_runs = {row["verdict_id"]: row["run_id"] for row in _rows(ledger, "verdicts")}
        runs = _rows(ledger, "runs")
        lessons = {row["lesson_id"]: row for row in _rows(ledger, "lessons")}
        atoms = {row["atom_id"]: row for row in _rows(ledger, "knowledge_atoms_meta")}
        bad_runs = {run_id}
        roots = {
            _version(row["card_id"], row["card_version"])
            for row in runs
            if row["run_id"] == run_id and row["card_id"] and row["card_version"]
        }
        roots.update(
            row["hypothesis_version"]
            for vid, row in scopes.items()
            if (_payload(row).get("run_id") or verdict_runs.get(vid)) == run_id
        )
        derived: set[str] = set()
        scope_ids: set[str] = set()
        lesson_ids: set[str] = set()
        atom_ids: set[str] = set()
        while True:
            before = (len(bad_runs), len(derived), len(scope_ids), len(lesson_ids), len(atom_ids))
            bad_runs.update(
                row["run_id"]
                for row in runs
                if _version(row["card_id"], row["card_version"]) in derived
            )
            scope_ids.update(
                vid
                for vid, row in scopes.items()
                if (
                    (_payload(row).get("run_id") or verdict_runs.get(vid)) in bad_runs
                    or row["hypothesis_version"] in derived
                )
            )
            lesson_ids.update(
                lid
                for lid, row in lessons.items()
                if (
                    bad_runs.intersection(json.loads(row["source_runs_json"]))
                    or row["hypothesis_version"] in derived
                )
            )
            for aid, row in atoms.items():
                payload = _payload(row)
                scope = json.loads(row["evidence_scope_json"] or "{}") or {}
                if (
                    bad_runs
                    & (
                        _refs(payload, "source_runs", "run_id")
                        | _refs(scope, "source_runs", "run_id")
                    )
                    or lesson_ids & _refs(payload, "lesson_refs", "lesson_id")
                    or scope_ids & _refs(payload, "scope_verdict_refs", "verdict_id")
                ):
                    atom_ids.add(aid)
            for version, row in cards.items():
                payload = _payload(row)
                card = payload.get("card", payload)
                lineage = set(json.loads(row["parents_json"]))
                if version not in roots and (
                    lineage & (roots | derived)
                    or bad_runs & _refs(card, "source_runs", "run_id")
                    or lesson_ids & _refs(card, "lesson_refs")
                    or atom_ids & _refs(card, "atom_refs")
                ):
                    derived.add(version)
            if before == (
                len(bad_runs),
                len(derived),
                len(scope_ids),
                len(lesson_ids),
                len(atom_ids),
            ):
                break

        marker = {"status": "SUSPECT", "invalid_run_id": run_id, "suspect_reason": reason}
        suspect_cells: dict[_Cell, str] = {}
        for vid in sorted(scope_ids):
            row = scopes[vid]
            if _payload(row).get("status") != "SUSPECT":
                ledger.insert_record(
                    "scope_verdicts",
                    _clone(
                        row,
                        payload_json={
                            **_payload(row),
                            **marker,
                            "supersedes_seq_id": row["seq_id"],
                        },
                    ),
                )
            key = _scope_key(json.loads(row["scope_json"]))
            if key:
                suspect_cells[key] = run_id
        for lid in sorted(lesson_ids):
            row = lessons[lid]
            if row["status"] == "ACTIVE":
                ledger.insert_record(
                    "lessons",
                    _clone(
                        row,
                        status="SUSPECT",
                        supersedes_seq_id=row["seq_id"],
                        payload_json={**_payload(row), **marker},
                    ),
                )
        for aid in sorted(atom_ids):
            row = atoms[aid]
            if row["transfer_status"] != "SUSPECT":
                ledger.insert_record(
                    "knowledge_atoms_meta",
                    _clone(
                        row,
                        transfer_status="SUSPECT",
                        payload_json={**_payload(row), **marker},
                    ),
                )
        if scope_ids or lesson_ids or atom_ids or derived:
            for version in sorted(roots | derived):
                if version in cards and (key := _card_key(cards[version])):
                    suspect_cells[key] = run_id
        for row in _rows(ledger, "map_cells"):
            if scope_ids.intersection(json.loads(row["scope_verdict_refs_json"])) and (
                key := _key(row)
            ):
                suspect_cells[key] = run_id
        if derived:
            contexts = {
                (event["campaign_id"], event["silo"]): event
                for event in _rows(ledger, "events")
                if event["event_type"] not in {"CARD_SUSPECT", "PEER_IMPORT"}
            }
            for version in sorted(derived):
                card = cards[version]
                self._mark_card(
                    ledger,
                    card,
                    version,
                    marker,
                    contexts.get((card["campaign_id"], card["silo"]), {}),
                )
        changed = self._refresh_cells(ledger, suspect_cells, reason) if suspect_cells else []
        return {
            "scope_verdicts": sorted(scope_ids),
            "map_cells": changed,
            "lessons": sorted(lesson_ids),
            "atoms": sorted(atom_ids),
            "cards": sorted(derived),
        }

    @staticmethod
    def _mark_card(
        ledger: _CycleLedger, card: _Row, version: str, marker: _Row, context: _Row
    ) -> None:
        payload = {
            **marker,
            "hypothesis_version": version,
            "card_id": card["card_id"],
            "card_version": card["version"],
        }
        event_id = "card_suspect:" + canonical_json_hash(
            {"card": version, "run": marker["invalid_run_id"]}
        )
        if ledger.query_events(filters={"event_id": event_id}):
            return
        metadata = _payload(card)
        ledger.append_event(
            LedgerEvent(
                event_id=event_id,
                event_type="CARD_SUSPECT",
                timestamp=utc_now_iso(),
                actor="research_map",
                node_id=context.get("node_id") or metadata.get("node_id") or "UNKNOWN",
                campaign_id=card["campaign_id"],
                silo=card["silo"],
                spec_hash=card["spec_hash"],
                policy_version=metadata.get("lock", {}).get("policy_version")
                or context.get("policy_version")
                or "UNKNOWN",
                visibility="LOCAL",
                idempotency_key=event_id,
                payload=payload,
            )
        )

    def is_refuted_scope_reopenable(
        self,
        scope_verdict_id: str,
        *,
        new_data_months: int,
        cost_changed: bool,
        structural_event: bool,
        replication_conflict: bool,
    ) -> bool:
        rows = _rows(self._ledger, "scope_verdicts")
        # An exact logical identifier takes precedence over a legacy numeric row reference.
        history = [row for row in rows if row["verdict_id"] == scope_verdict_id]
        if not history:
            logical_id = next(
                (row["verdict_id"] for row in rows if str(row["seq_id"]) == scope_verdict_id), None
            )
            history = [row for row in rows if row["verdict_id"] == logical_id]
        current = history[-1] if history else None
        return bool(
            current is not None
            and current["outcome"] == "REFUTED"
            and all(row["outcome"] == current["outcome"] for row in history)
            and _payload(current).get("status") != "SUSPECT"
            and (new_data_months >= 6 or cost_changed or structural_event or replication_conflict)
        )
