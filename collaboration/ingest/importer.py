"""Peer Research Export importer with quarantine and UD-02 evidence warnings (07 §3; 04 §3)."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import ValidationError

from collaboration.export.exporter import (
    ENVELOPE_VERSION,
    find_restricted_content,
    find_sensitive_markers,
    verify_artifacts,
)
from collaboration.schema.export_models import (
    EVIDENCE_WARNING_CODES,
    NAMESPACES,
    ArtifactVerificationError,
    CollaborationPolicyError,
    ExposureLineageError,
    LedgerMismatchError,
    Namespace,
    PeerAcl,
    ResearchExport,
    load_peer_acl,
    path_key,
)
from core.contracts import ZoneId, canonical_json_hash
from core.file_lock import exclusive_file_lock
from evaluation.exposure import ExposureGraph, evidence_scopes_overlap
from registry.ledger import AppendOnlyLedger

__all__ = ["PeerImporter"]

_NAMESPACE_ZONES: Final[dict[str, ZoneId]] = {
    "OWN_DEV": ZoneId.ZONE_A,
    "WQ_COMMERCIAL": ZoneId.ZONE_C,
}
_ENVELOPE_KEYS: Final = frozenset({"envelope_version", "record", "record_sha256"})
_EVALUATED_SOURCE: Final = "PEER_IMPORT"
_CONTEXT_SOURCE: Final = "PEER_CONTEXT"
_UNKNOWN_TRIALS: Final = "UNKNOWN_NETWORK_TRIAL_COUNT"
_SHARED: Final = "SHARED_EVALUATION_EXPOSURE"
# Rows are read in pages of this size inside one read transaction (a consistent snapshot).
_PAGE_SIZE: Final = 1000
_MAX_FILE_BYTES: Final = 8 * 1024 * 1024
_MAX_DEPTH: Final = 64
# 07 §3: peers whose data or versions differ are not comparable.
_COMPARISON_FIELDS: Final = (
    "dataset_manifest_id",
    "data_manifest_id",
    "evaluation_policy_version",
    "policy_version",
)


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _inside(path: Path, root: Path) -> bool:
    return path == root or path.is_relative_to(root)


class _Rejected(Exception):
    """Internal signal: the peer file failed validation and goes to quarantine."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    members: dict[str, Any] = {}
    for key, value in pairs:
        if key in members:
            raise _Rejected("DUPLICATE_KEY", f"object member {key!r} appears more than once")
        members[key] = value
    return members


def _reject_constant(name: str) -> float:
    raise _Rejected("NONFINITE_NUMBER", f"{name} is not a finite number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise _Rejected("NONFINITE_NUMBER", f"{text} is not a finite number")
    return value


def _check_tree(value: Any) -> None:
    """Reject nesting deeper than ``_MAX_DEPTH`` and strings that are not valid Unicode."""
    pending: list[tuple[Any, int]] = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        if depth > _MAX_DEPTH:
            raise _Rejected("NESTING_TOO_DEEP", f"nesting exceeds {_MAX_DEPTH} levels")
        texts: list[str] = []
        if isinstance(item, str):
            texts.append(item)
        elif isinstance(item, dict):
            texts.extend(item)
            pending.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        for text in texts:
            try:
                text.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise _Rejected("INVALID_UNICODE", f"string is not valid Unicode: {exc}") from exc


def _parse_envelope(raw: bytes) -> Any:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Rejected("INVALID_JSON", f"not UTF-8: {exc}") from exc
    try:
        envelope = json.loads(
            text,
            object_pairs_hook=_unique_members,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except RecursionError as exc:
        raise _Rejected("NESTING_TOO_DEEP", "nesting exceeds the parser limit") from exc
    except ValueError as exc:
        raise _Rejected("INVALID_JSON", str(exc)) from exc
    _check_tree(envelope)
    return envelope


class PeerImporter:
    """Import peer exports into the researcher-local ledger; nothing central is written."""

    def __init__(
        self,
        acl_path: Path,
        ledger: AppendOnlyLedger,
        exposure_graph: ExposureGraph,
        quarantine_dir: Path,
    ) -> None:
        if not isinstance(ledger, AppendOnlyLedger):
            raise TypeError(f"ledger must be an AppendOnlyLedger, got {type(ledger).__name__}")
        if not isinstance(exposure_graph, ExposureGraph):
            raise TypeError(
                f"exposure_graph must be an ExposureGraph, got {type(exposure_graph).__name__}"
            )
        graph_ledger = exposure_graph._ledger
        if path_key(graph_ledger.db_path) != path_key(ledger.db_path):
            raise LedgerMismatchError(
                f"exposure graph reads {graph_ledger.db_path}, not the importer ledger "
                f"{ledger.db_path}"
            )
        if graph_ledger.zone is not ledger.zone:
            raise LedgerMismatchError(
                f"exposure graph zone {graph_ledger.zone.value} differs from the importer "
                f"ledger zone {ledger.zone.value}"
            )
        acl = load_peer_acl(acl_path)
        quarantine = quarantine_dir.resolve(strict=False)
        for namespace in NAMESPACES:
            exchange = acl.exchange_dir(namespace)
            if _inside(quarantine, exchange):
                raise CollaborationPolicyError(
                    f"quarantine_dir {quarantine} must lie outside the {namespace} exchange"
                )
            if _inside(exchange, quarantine):
                raise CollaborationPolicyError(
                    f"quarantine_dir {quarantine} must not contain the {namespace} exchange"
                )
        self._acl_path = acl_path
        self._ledger = ledger
        self._graph = exposure_graph
        self._quarantine_dir = quarantine

    def import_peer_file(
        self, peer_json_path: Path, *, active_namespace: Literal["OWN_DEV", "WQ_COMMERCIAL"]
    ) -> tuple[bool, dict[str, Any]]:
        """Validate, de-duplicate and record one peer export with its UD-02 warnings.

        Returns ``(True, result)`` when the record is in the local ledger (newly imported or an
        exact duplicate) and ``(False, result)`` when it was quarantined or is not shareable.

        1. Envelope, parse, hash, restricted content, secret scan, schema, namespace, path
           identity and artifact failures move the file to ``quarantine_dir``.
        2. Researchers outside the peer ACL are refused and quarantined.
        3. The key namespace+researcher+run+version is idempotent; a rewritten version is a
           conflict and is quarantined, whether or not the rewrite is still eligible.
        4. UD-02 warnings are computed and attached; they never restore independence.
        """
        acl = load_peer_acl(self._acl_path)
        required_zone = _NAMESPACE_ZONES[active_namespace]
        if self._ledger.zone is not required_zone:
            raise LedgerMismatchError(
                f"{active_namespace} imports require a {required_zone.value} ledger, "
                f"got {self._ledger.zone.value}"
            )
        exchange = acl.exchange_dir(active_namespace)
        resolved = peer_json_path.resolve(strict=False)
        if not resolved.is_relative_to(exchange):
            raise CollaborationPolicyError(
                f"{peer_json_path} is not inside the {active_namespace} exchange {exchange}"
            )
        if not resolved.is_file():
            raise FileNotFoundError(f"peer export {peer_json_path} is not a file")
        try:
            record, digest = self._validate(resolved, exchange, active_namespace, acl)
        except _Rejected as rejected:
            return False, self._quarantine(peer_json_path, resolved, rejected)
        exposure_id = f"peer_import:{record.record_key}"
        with exclusive_file_lock(self._ledger.db_path.with_suffix(".peer_import.lock")):
            stored = self._ledger.query_events(
                table="exposures", filters={"exposure_id": exposure_id}, limit=1
            )
            if stored:
                payload = json.loads(stored[0]["payload_json"])
                if payload["peer_import"]["record_sha256"] != digest:
                    conflict = _Rejected(
                        "VERSION_CONFLICT",
                        f"{record.record_key} was already imported with different content",
                    )
                    return False, self._quarantine(peer_json_path, resolved, conflict)
                rows = self._exposure_rows()
                return True, self._result("DUPLICATE_IGNORED", record, payload, exposure_id, rows)
            if not record.sharing.eligible_for_peer_import:
                return False, {
                    "status": "NOT_ELIGIBLE",
                    "record_key": record.record_key,
                    "source_path": str(peer_json_path),
                    "evidence_warnings": [],
                    "independence_restored_by_warnings": False,
                }
            rows = self._exposure_rows()
            payload, evidence_scope = self._build_exposure(record, digest, rows)
            self._ledger.insert_record(
                "exposures",
                {
                    "exposure_id": exposure_id,
                    "evidence_scope_json": evidence_scope,
                    "actor": record.researcher_id,
                    "source": evidence_scope["source_kind"],
                    "exposed_at_utc": _utc_now(),
                    "payload_json": payload,
                },
                idempotency_key=record.record_key,
            )
            return True, self._result("IMPORTED", record, payload, exposure_id, rows)

    # ------------------------------------------------------------------ validation
    def _validate(
        self, path: Path, exchange: Path, namespace: Namespace, acl: PeerAcl
    ) -> tuple[ResearchExport, str]:
        size = path.stat().st_size
        if size > _MAX_FILE_BYTES:
            raise _Rejected("FILE_TOO_LARGE", f"{size} bytes exceeds {_MAX_FILE_BYTES}")
        envelope = _parse_envelope(path.read_bytes())
        if (
            not isinstance(envelope, dict)
            or set(envelope) != _ENVELOPE_KEYS
            or envelope["envelope_version"] != ENVELOPE_VERSION
            or not isinstance(envelope["record"], dict)
            or not isinstance(envelope["record_sha256"], str)
        ):
            raise _Rejected("ENVELOPE_INVALID", f"expected keys {sorted(_ENVELOPE_KEYS)}")
        digest = canonical_json_hash(envelope["record"])
        if digest != envelope["record_sha256"]:
            raise _Rejected("HASH_MISMATCH", f"record hashes to {digest}")
        markers = find_sensitive_markers(envelope["record"])
        if markers:
            raise _Rejected("SECRET_DETECTED", ", ".join(markers))
        try:
            record = ResearchExport.model_validate(envelope["record"])
        except ValidationError as exc:
            raise _Rejected("SCHEMA_INVALID", str(exc)) from exc
        restricted = find_restricted_content(record)
        if restricted:
            raise _Rejected("RESTRICTED_CONTENT", "; ".join(restricted))
        if record.namespace != namespace:
            raise _Rejected(
                "NAMESPACE_MISMATCH",
                f"{record.namespace} record found in the {namespace} exchange",
            )
        expected = ("export", record.researcher_id, record.file_name)
        if path.relative_to(exchange).parts != expected:
            raise _Rejected("PATH_IDENTITY_MISMATCH", f"expected {'/'.join(expected)}")
        if not acl.is_allowed(record.researcher_id):
            raise _Rejected("ACL_REJECTED", f"researcher {record.researcher_id!r} is not permitted")
        try:
            verify_artifacts(record, acl)
        except ArtifactVerificationError as exc:
            raise _Rejected(exc.reason, exc.detail) from exc
        return record, digest

    def _quarantine(self, original: Path, resolved: Path, rejected: _Rejected) -> dict[str, Any]:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        with resolved.open("rb") as handle:
            content_hash = hashlib.file_digest(handle, "sha256").hexdigest()
        target_dir = self._quarantine_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{stamp}_{content_hash[:16]}_{resolved.name}"
        reason_path = target.with_name(target.name + ".reason.json")
        if target.exists() or reason_path.exists():
            raise FileExistsError(f"quarantine entry {target} already exists")
        shutil.move(resolved, target)
        sidecar = {
            "reason": rejected.reason,
            "detail": rejected.detail,
            "source_path": str(original),
            "sha256": content_hash,
            "quarantined_at_utc": _utc_now(),
        }
        with reason_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n")
        return {
            "status": "QUARANTINED",
            "reason": rejected.reason,
            "detail": rejected.detail,
            "source_path": str(original),
            "quarantine_path": str(target),
            "reason_path": str(reason_path),
            "evidence_warnings": [],
            "independence_restored_by_warnings": False,
        }

    # ------------------------------------------------------------------ UD-02 accounting
    def _exposure_rows(self) -> list[dict[str, Any]]:
        """Every exposure row, paged by ``seq_id`` inside one read transaction."""
        sql = (
            "SELECT seq_id, exposure_id, evidence_scope_json, payload_json FROM exposures "
            "WHERE seq_id > ? ORDER BY seq_id LIMIT ?"
        )
        rows: list[dict[str, Any]] = []
        with self._ledger._reader() as connection:
            page = connection.execute(sql, (0, _PAGE_SIZE)).fetchall()
            while page:
                rows.extend(dict(row) for row in page)
                page = connection.execute(sql, (page[-1]["seq_id"], _PAGE_SIZE)).fetchall()
        return rows

    @staticmethod
    def _peer_entries(namespace: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for row in rows:
            meta = json.loads(row["payload_json"]).get("peer_import")
            if isinstance(meta, dict) and meta.get("namespace") == namespace:
                entries.append(meta)
        return entries

    @staticmethod
    def _scope(record: ResearchExport) -> dict[str, Any]:
        scope = record.evaluation_accounting.evidence_scope
        return {
            "markets": list(scope.markets),
            "instruments": list(scope.instruments),
            "start_utc": scope.period.start,
            "end_utc": scope.period.end,
        }

    @staticmethod
    def _overlaps(
        record: ResearchExport, scope: dict[str, Any], rows: list[dict[str, Any]]
    ) -> bool:
        for row in rows:
            seen = json.loads(row["evidence_scope_json"])
            if seen.get("data_accessed") is False:
                continue
            meta = json.loads(row["payload_json"]).get("peer_import")
            if isinstance(meta, dict) and (
                meta.get("namespace"),
                meta.get("researcher_id"),
                meta.get("run_id"),
            ) == (record.namespace, record.researcher_id, record.run_id):
                continue  # an earlier version of the same run is not another sample
            if evidence_scopes_overlap(scope, seen):
                return True
        return False

    @staticmethod
    def _network_trials(entries: list[dict[str, Any]]) -> tuple[int, bool]:
        """Known sum of the latest versions' trials, and whether the network count is unknown.

        Uncertainty is tracked apart from the sum: a declared or ``UNKNOWN`` count, or a
        reference to a record not imported here, anywhere in the latest versions or in what
        they reference (older versions included), keeps the network count ``UNKNOWN``.
        """
        by_key = {entry["record_key"]: entry for entry in entries}
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for entry in entries:
            run = (entry["researcher_id"], entry["run_id"])
            if run not in latest or entry["version"] > latest[run]["version"]:
                latest[run] = entry
        total = sum(
            entry["search_trials_total"]
            for entry in latest.values()
            if isinstance(entry["search_trials_total"], int)
        )
        unknown = False
        pending = list(latest.values())
        visited: set[str] = set()
        while pending:
            entry = pending.pop()
            if entry["record_key"] in visited:
                continue
            visited.add(entry["record_key"])
            if entry.get("network_unknown_declared") is not False:
                unknown = True
            for reference in entry["peer_records_referenced"]:
                if reference in by_key:
                    pending.append(by_key[reference])
                else:
                    unknown = True
        return total, unknown

    def _inherited_warnings(self, record_key: str, parents: list[str]) -> set[str]:
        """UD-02 warnings of the resolved parents, read before anything is written.

        The first walk also validates the whole local graph, so a malformed exposure stops
        the import before the ledger changes.
        """
        self._graph.propagate_system_exposure(record_key, used_artifact_refs=[], parent_card_ids=[])
        found: set[str] = set()
        for parent in parents:
            _, warnings = self._graph.propagate_system_exposure(
                parent, used_artifact_refs=[], parent_card_ids=[]
            )
            found.update(warnings)
        return found.intersection(EVIDENCE_WARNING_CODES)

    def _build_exposure(
        self, record: ResearchExport, digest: str, rows: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        accounting = record.evaluation_accounting
        scope = self._scope(record)
        # A superseded version stays in the lineage; unresolved parents are UNKNOWN in the graph.
        parent_keys = set(accounting.peer_records_referenced)
        if record.supersedes is not None:
            parent_keys.add(record.supersedes)
        parents = sorted(
            {f"peer_import:{key}" for key in parent_keys}
            | {f"peer:{record.researcher_id}:{ref}" for ref in record.provenance.exposure_ids}
        )
        inherited = self._inherited_warnings(record.record_key, parents)
        declared_unknown = (
            accounting.search_trials_total == "UNKNOWN"
            or _UNKNOWN_TRIALS in accounting.evidence_warnings
        )
        meta: dict[str, Any] = {
            "namespace": record.namespace,
            "researcher_id": record.researcher_id,
            "run_id": record.run_id,
            "version": record.version,
            "supersedes": record.supersedes,
            "record_key": record.record_key,
            "record_sha256": digest,
            "search_trials_total": accounting.search_trials_total,
            "network_unknown_declared": declared_unknown,
            "peer_records_referenced": list(accounting.peer_records_referenced),
            "hypothesis_root_id": accounting.hypothesis_root_id,
            "hypothesis_id": record.hypothesis.id,
            "spec_hash": record.hypothesis.spec_hash,
            "campaign_id": record.campaign_id,
            "dataset_manifest_id": accounting.dataset_manifest_id,
            "data_manifest_id": record.provenance.data_manifest_id,
            "evaluation_policy_version": accounting.evaluation_policy_version,
            "policy_version": record.provenance.policy_version,
        }
        shared = (
            record.evaluation is not None
            or bool(accounting.peer_evaluation_info_used)
            or _SHARED in inherited
        )
        overlapping = self._overlaps(record, scope, rows)
        trials_sum, unknown = self._network_trials(
            [*self._peer_entries(record.namespace, rows), meta]
        )
        warnings = set(accounting.evidence_warnings) | inherited
        if shared:
            warnings.add(_SHARED)
        if overlapping:
            warnings.add("OVERLAPPING_MARKET_SAMPLE")
        if overlapping and record.evaluation is not None:
            warnings.add("CROSS_RESEARCH_MULTIPLE_TESTING")
        if unknown:
            warnings.add(_UNKNOWN_TRIALS)
        if accounting.window_exposed_before_evaluation is not False:
            warnings.add("POST_SELECTION_COMPARISON")
        ordered = [code for code in EVIDENCE_WARNING_CODES if code in warnings]
        payload: dict[str, Any] = {
            "artifact_refs": [record.record_key],
            "parent_exposure_ids": parents,
            "evidence_warnings": ordered,
            "independence_restored_by_warnings": False,
            "network_trials_sum": trials_sum,
            "has_unknown_peers": _UNKNOWN_TRIALS in warnings,
            "peer_import": meta,
        }
        evidence_scope = {
            **scope,
            "namespace": record.namespace,
            "dataset_manifest_id": accounting.dataset_manifest_id,
            "source_kind": _EVALUATED_SOURCE if shared else _CONTEXT_SOURCE,
            "data_accessed": True,
            "shared_evaluation": shared,
            "window_exposed_before_evaluation": accounting.window_exposed_before_evaluation,
        }
        return payload, evidence_scope

    @staticmethod
    def _comparison(
        record: ResearchExport, payload: dict[str, Any], rows: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """07 §3 comparable flag against the latest peer runs of the same hypothesis."""
        mine = payload["peer_import"]
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for entry in PeerImporter._peer_entries(record.namespace, rows):
            run = (entry["researcher_id"], entry["run_id"])
            if run == (record.researcher_id, record.run_id):
                continue
            same_hypothesis = (
                entry.get("hypothesis_root_id") == mine["hypothesis_root_id"]
                or entry.get("hypothesis_id") == mine["hypothesis_id"]
                or (mine["spec_hash"] is not None and entry.get("spec_hash") == mine["spec_hash"])
            )
            if not same_hypothesis:
                continue
            if run not in latest or entry["version"] > latest[run]["version"]:
                latest[run] = entry
        mismatches: dict[str, list[str]] = {}
        for entry in latest.values():
            differing = [field for field in _COMPARISON_FIELDS if entry.get(field) != mine[field]]
            if differing:
                mismatches[entry["record_key"]] = differing
        # No counterpart is no evidence of comparability: stay conservative.
        return {
            "comparable": bool(latest) and not mismatches,
            "counterparts": sorted(entry["record_key"] for entry in latest.values()),
            "mismatches": mismatches,
        }

    def _result(
        self,
        status: str,
        record: ResearchExport,
        payload: dict[str, Any],
        exposure_id: str,
        rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        inherited, exposure_warnings = self._graph.propagate_system_exposure(
            record.record_key, used_artifact_refs=[], parent_card_ids=[]
        )
        if exposure_id not in inherited:
            raise ExposureLineageError(
                f"the local exposure graph did not resolve {exposure_id} for {record.record_key}"
            )
        warnings = set(payload["evidence_warnings"]) | set(exposure_warnings)
        ordered = [code for code in EVIDENCE_WARNING_CODES if code in warnings]
        unknown = _UNKNOWN_TRIALS in warnings
        comparison = self._comparison(record, payload, rows)
        return {
            "status": status,
            "record_key": record.record_key,
            "exposure_id": exposure_id,
            "evidence_warnings": ordered,
            "independence_restored_by_warnings": False,
            "inherited_exposure_ids": inherited,
            "exposure_warnings": exposure_warnings,
            "network_trials_sum": payload["network_trials_sum"],
            "has_unknown_peers": unknown,
            "network_trial_count": "UNKNOWN" if unknown else payload["network_trials_sum"],
            "comparable": comparison["comparable"],
            "comparison": comparison,
        }
