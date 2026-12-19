"""Peer Research Export importer with quarantine and UD-02 evidence warnings (07 §3; 04 §3)."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import ValidationError

from collaboration.export.exporter import ENVELOPE_VERSION, find_sensitive_markers
from collaboration.schema.export_models import (
    EVIDENCE_WARNING_CODES,
    Namespace,
    PeerAcl,
    ResearchExport,
    load_peer_acl,
)
from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError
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
_QUERY_LIMIT: Final = 100_000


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


class PeerImporter:
    """Import peer exports into the researcher-local ledger; nothing central is written."""

    def __init__(
        self,
        acl_path: Path,
        ledger: AppendOnlyLedger,
        exposure_graph: ExposureGraph,
        quarantine_dir: Path,
    ) -> None:
        acl = load_peer_acl(acl_path)
        quarantine = quarantine_dir.resolve(strict=False)
        namespaces: tuple[Namespace, ...] = ("OWN_DEV", "WQ_COMMERCIAL")
        for namespace in namespaces:
            exchange = acl.exchange_dir(namespace)
            if _inside(quarantine, exchange) or _inside(exchange, quarantine):
                raise PolicyViolationError(
                    f"quarantine_dir {quarantine} must lie outside the {namespace} exchange"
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

        1. Envelope, hash, secret scan, schema, namespace and path identity failures move the
           file to ``quarantine_dir``.
        2. Researchers outside the peer ACL are refused and quarantined.
        3. The key namespace+researcher+run+version is idempotent; a rewritten version is a
           conflict and is quarantined.
        4. UD-02 warnings are computed and attached; they never restore independence.
        """
        acl = load_peer_acl(self._acl_path)
        required_zone = _NAMESPACE_ZONES[active_namespace]
        if self._ledger.zone is not required_zone:
            raise PolicyViolationError(
                f"{active_namespace} imports require a {required_zone.value} ledger, "
                f"got {self._ledger.zone.value}"
            )
        exchange = acl.exchange_dir(active_namespace)
        resolved = peer_json_path.resolve(strict=False)
        if not resolved.is_relative_to(exchange):
            raise PolicyViolationError(
                f"{peer_json_path} is not inside the {active_namespace} exchange {exchange}"
            )
        if not resolved.is_file():
            raise FileNotFoundError(f"peer export {peer_json_path} is not a file")
        raw = resolved.read_bytes()
        try:
            record, digest = self._validate(raw, resolved, exchange, active_namespace, acl)
        except _Rejected as rejected:
            return False, self._quarantine(peer_json_path, resolved, raw, rejected)
        if not record.sharing.eligible_for_peer_import:
            return False, {
                "status": "NOT_ELIGIBLE",
                "record_key": record.record_key,
                "source_path": str(peer_json_path),
                "evidence_warnings": [],
                "independence_restored_by_warnings": False,
            }
        with exclusive_file_lock(self._ledger.db_path.with_suffix(".peer_import.lock")):
            rows = self._peer_rows()
            exposure_id = f"peer_import:{record.record_key}"
            stored = next((row for row in rows if row["exposure_id"] == exposure_id), None)
            if stored is not None:
                payload = json.loads(stored["payload_json"])
                if payload["peer_import"]["record_sha256"] != digest:
                    conflict = _Rejected(
                        "VERSION_CONFLICT",
                        f"{record.record_key} was already imported with different content",
                    )
                    return False, self._quarantine(peer_json_path, resolved, raw, conflict)
                return True, self._result("DUPLICATE_IGNORED", record, payload, exposure_id)
            payload = self._record_exposure(record, digest, exposure_id, rows)
        return True, self._result("IMPORTED", record, payload, exposure_id)

    # ------------------------------------------------------------------ validation
    def _validate(
        self, raw: bytes, path: Path, exchange: Path, namespace: Namespace, acl: PeerAcl
    ) -> tuple[ResearchExport, str]:
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise _Rejected("INVALID_JSON", str(exc)) from exc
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
        return record, digest

    def _quarantine(
        self, original: Path, resolved: Path, raw: bytes, rejected: _Rejected
    ) -> dict[str, Any]:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        target_dir = self._quarantine_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{stamp}_{sha256(raw).hexdigest()[:16]}_{resolved.name}"
        reason_path = target.with_name(target.name + ".reason.json")
        if target.exists() or reason_path.exists():
            raise FileExistsError(f"quarantine entry {target} already exists")
        shutil.move(resolved, target)
        sidecar = {
            "reason": rejected.reason,
            "detail": rejected.detail,
            "source_path": str(original),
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
    def _peer_rows(self) -> list[dict[str, Any]]:
        return self._ledger.query_events(table="exposures", limit=_QUERY_LIMIT)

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
    def _network_trials(record: ResearchExport, rows: list[dict[str, Any]]) -> tuple[int, bool]:
        """Sum of verifiable peer search trials and whether any peer count is unknown."""
        entries: list[dict[str, Any]] = []
        for row in rows:
            meta = json.loads(row["payload_json"]).get("peer_import")
            if isinstance(meta, dict) and meta.get("namespace") == record.namespace:
                entries.append(meta)
        accounting = record.evaluation_accounting
        entries.append(
            {
                "record_key": record.record_key,
                "researcher_id": record.researcher_id,
                "run_id": record.run_id,
                "version": record.version,
                "search_trials_total": accounting.search_trials_total,
                "peer_records_referenced": list(accounting.peer_records_referenced),
            }
        )
        known_keys = {entry["record_key"] for entry in entries}
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for entry in entries:
            run = (entry["researcher_id"], entry["run_id"])
            if run not in latest or entry["version"] > latest[run]["version"]:
                latest[run] = entry
        total = 0
        unknown = False
        for entry in latest.values():
            trials = entry["search_trials_total"]
            if isinstance(trials, int):
                total += trials
            else:
                unknown = True
            if any(key not in known_keys for key in entry["peer_records_referenced"]):
                unknown = True
        return total, unknown

    def _record_exposure(
        self, record: ResearchExport, digest: str, exposure_id: str, rows: list[dict[str, Any]]
    ) -> dict[str, Any]:
        accounting = record.evaluation_accounting
        scope = self._scope(record)
        shared = record.evaluation is not None or bool(accounting.peer_evaluation_info_used)
        overlapping = self._overlaps(record, scope, rows)
        trials_sum, unknown_peers = self._network_trials(record, rows)
        warnings = set(accounting.evidence_warnings)
        if shared:
            warnings.add("SHARED_EVALUATION_EXPOSURE")
        if overlapping:
            warnings.add("OVERLAPPING_MARKET_SAMPLE")
        if overlapping and record.evaluation is not None:
            warnings.add("CROSS_RESEARCH_MULTIPLE_TESTING")
        if unknown_peers:
            warnings.add("UNKNOWN_NETWORK_TRIAL_COUNT")
        if accounting.window_exposed_before_evaluation is not False:
            warnings.add("POST_SELECTION_COMPARISON")
        ordered = [code for code in EVIDENCE_WARNING_CODES if code in warnings]
        # Peer-local exposure IDs cannot be verified here, so the graph reports them UNKNOWN.
        parents = sorted(
            {f"peer_import:{key}" for key in accounting.peer_records_referenced}
            | {f"peer:{record.researcher_id}:{ref}" for ref in record.provenance.exposure_ids}
        )
        source = _EVALUATED_SOURCE if shared else _CONTEXT_SOURCE
        payload: dict[str, Any] = {
            "artifact_refs": [record.record_key],
            "parent_exposure_ids": parents,
            "evidence_warnings": ordered,
            "independence_restored_by_warnings": False,
            "network_trials_sum": trials_sum,
            "has_unknown_peers": unknown_peers,
            "peer_import": {
                "namespace": record.namespace,
                "researcher_id": record.researcher_id,
                "run_id": record.run_id,
                "version": record.version,
                "record_key": record.record_key,
                "record_sha256": digest,
                "search_trials_total": accounting.search_trials_total,
                "peer_records_referenced": list(accounting.peer_records_referenced),
                "hypothesis_root_id": accounting.hypothesis_root_id,
                "campaign_id": record.campaign_id,
            },
        }
        evidence_scope = {
            **scope,
            "namespace": record.namespace,
            "dataset_manifest_id": accounting.dataset_manifest_id,
            "source_kind": source,
            "data_accessed": True,
            "shared_evaluation": shared,
            "window_exposed_before_evaluation": accounting.window_exposed_before_evaluation,
        }
        self._ledger.insert_record(
            "exposures",
            {
                "exposure_id": exposure_id,
                "evidence_scope_json": evidence_scope,
                "actor": record.researcher_id,
                "source": source,
                "exposed_at_utc": _utc_now(),
                "payload_json": payload,
            },
            idempotency_key=record.record_key,
        )
        return payload

    def _result(
        self, status: str, record: ResearchExport, payload: dict[str, Any], exposure_id: str
    ) -> dict[str, Any]:
        inherited, exposure_warnings = self._graph.propagate_system_exposure(
            record.record_key, used_artifact_refs=[], parent_card_ids=[]
        )
        unknown = bool(payload["has_unknown_peers"])
        return {
            "status": status,
            "record_key": record.record_key,
            "exposure_id": exposure_id,
            "evidence_warnings": list(payload["evidence_warnings"]),
            "independence_restored_by_warnings": False,
            "inherited_exposure_ids": inherited,
            "exposure_warnings": exposure_warnings,
            "network_trials_sum": payload["network_trials_sum"],
            "has_unknown_peers": unknown,
            "network_trial_count": "UNKNOWN" if unknown else payload["network_trials_sum"],
        }
