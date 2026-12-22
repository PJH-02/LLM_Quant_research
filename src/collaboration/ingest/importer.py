"""Peer Research Export importer with quarantine and UD-02 evidence warnings (07 §3; 04 §3)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unicodedata
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import ValidationError

from collaboration.export.exporter import (
    ENVELOPE_VERSION,
    find_restricted_content,
    verify_artifacts,
)
from collaboration.schema.export_models import (
    EVIDENCE_WARNING_CODES,
    ArtifactVerificationError,
    EvidencePeriod,
    ExchangePathError,
    ExposureLineageError,
    InvalidRootPathError,
    LedgerMismatchError,
    Namespace,
    PeerAcl,
    QuarantinePathError,
    ResearchExport,
    StrictJSONError,
    check_path_length,
    check_root_path,
    check_root_set_at_use,
    content_rejection,
    is_record_key,
    load_peer_acl,
    loads_strict,
    path_key,
    period_bound,
    roots_disjoint,
    scan_content,
)
from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import SchemaValidationError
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
COMPARISON_FIELDS: Final = (
    "code_version",
    "markets",
    "instruments",
    "periods_used",
    "evidence_period",
    "windows",
    "data_manifest_id",
    "dataset_manifest_id",
    "policy_version",
    "evaluation_policy_version",
)


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class _Rejected(Exception):
    """Internal signal: the peer file failed validation and goes to quarantine."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _write_exclusive(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _copy_exclusive(source: Path, target: Path) -> None:
    with source.open("rb") as original, target.open("xb") as copy:
        shutil.copyfileobj(original, copy)
        copy.flush()
        os.fsync(copy.fileno())


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _comparison_period(period: EvidencePeriod) -> list[str]:
    return [
        period_bound(value, end=end).isoformat().replace("+00:00", "Z")
        for value, end in ((period.start, False), (period.end, True))
    ]


def _comparison_basis(record: ResearchExport) -> dict[str, Any]:
    provenance = record.provenance
    accounting = record.evaluation_accounting
    scope = accounting.evidence_scope
    return {
        "code_version": provenance.code_hash,
        "markets": sorted(
            {unicodedata.normalize("NFKC", term).casefold() for term in scope.markets}
        ),
        "instruments": sorted(
            {unicodedata.normalize("NFKC", term).upper() for term in scope.instruments}
        ),
        "periods_used": _comparison_period(accounting.periods_used),
        "evidence_period": _comparison_period(scope.period),
        "windows": {
            name: _comparison_period(period) for name, period in accounting.windows.items()
        },
        "data_manifest_id": provenance.data_manifest_id,
        "dataset_manifest_id": accounting.dataset_manifest_id,
        "policy_version": unicodedata.normalize("NFKC", provenance.policy_version).casefold(),
        "evaluation_policy_version": unicodedata.normalize(
            "NFKC",
            accounting.evaluation_policy_version,
        ).casefold(),
    }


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
        try:
            roots_disjoint((*acl.repos.roots(), quarantine_dir))
        except InvalidRootPathError as exc:
            raise QuarantinePathError(str(exc)) from exc
        except ValueError as exc:
            raise SchemaValidationError(f"invalid quarantine configuration: {exc}") from exc
        self._acl_path = acl_path
        self._ledger = ledger
        self._graph = exposure_graph
        self._quarantine_dir = quarantine_dir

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
        check_path_length(peer_json_path)
        required_zone = _NAMESPACE_ZONES[active_namespace]
        if self._ledger.zone is not required_zone:
            raise LedgerMismatchError(
                f"{active_namespace} imports require a {required_zone.value} ledger, "
                f"got {self._ledger.zone.value}"
            )
        exchange = acl.exchange_dir(active_namespace)
        source = peer_json_path.absolute()
        check_root_path(exchange, source)
        if not source.is_file():
            raise FileNotFoundError(f"peer export {peer_json_path} is not a file")
        try:
            record, digest = self._validate(source, exchange, active_namespace, acl)
        except _Rejected as rejected:
            return False, self._quarantine(source, rejected)

        exposure_id = f"peer_import:{record.record_key}"
        with exclusive_file_lock(self._ledger.db_path.with_suffix(".peer_import.lock")):
            with self._ledger._reader() as snapshot:
                rows = self._exposure_rows(snapshot)
                row_ids = {row["exposure_id"] for row in rows}
                stored = next((row for row in rows if row["exposure_id"] == exposure_id), None)
                if stored is not None:
                    payload = json.loads(stored["payload_json"])
                    if payload["peer_import"]["record_sha256"] != digest:
                        conflict = _Rejected(
                            "VERSION_CONFLICT",
                            f"{record.record_key} was already imported with different content",
                        )
                        return False, self._quarantine(source, conflict)
                    walk = self._verified_walk(self._graph, record, exposure_id, payload, row_ids)
                    return True, self._result(
                        "DUPLICATE_IGNORED",
                        record,
                        payload,
                        exposure_id,
                        rows,
                        walk,
                    )
                if not record.sharing.eligible_for_peer_import:
                    return False, {
                        "status": "NOT_ELIGIBLE",
                        "record_key": record.record_key,
                        "source_path": str(peer_json_path),
                        "evidence_warnings": [],
                        "independence_restored_by_warnings": False,
                    }
                with tempfile.TemporaryDirectory(
                    dir=self._ledger.db_path.parent,
                    prefix="peer_import_verify_",
                ) as temp:
                    shadow_ledger, shadow_graph = self._shadow(snapshot, Path(temp))
                    payload, evidence_scope = self._build_exposure(
                        record, digest, rows, shadow_graph
                    )
                    proposed = {
                        "exposure_id": exposure_id,
                        "evidence_scope_json": evidence_scope,
                        "actor": record.researcher_id,
                        "source": evidence_scope["source_kind"],
                        "exposed_at_utc": _utc_now(),
                        "payload_json": payload,
                    }
                    shadow_ledger.insert_record(
                        "exposures", proposed, idempotency_key=record.record_key
                    )
                    walk = self._verified_walk(shadow_graph, record, exposure_id, payload, row_ids)
                    result = self._result("IMPORTED", record, payload, exposure_id, rows, walk)
            self._ledger.insert_record("exposures", proposed, idempotency_key=record.record_key)
            return True, result

    def _shadow(
        self,
        source: sqlite3.Connection,
        directory: Path,
    ) -> tuple[AppendOnlyLedger, ExposureGraph]:
        target = directory / "snapshot.sqlite"
        try:
            with closing(sqlite3.connect(target)) as destination:
                source.backup(destination)
            ledger = AppendOnlyLedger(target, self._ledger.zone)
            ledger.initialize()
            return ledger, type(self._graph)(ledger)
        except Exception as exc:
            raise LedgerMismatchError(
                f"could not construct the shadow ledger and graph: {exc}"
            ) from exc

    @staticmethod
    def _verified_walk(
        graph: ExposureGraph,
        record: ResearchExport,
        exposure_id: str,
        payload: dict[str, Any],
        row_ids: set[str],
    ) -> tuple[list[str], list[str]]:
        inherited, warnings = graph.propagate_system_exposure(
            record.record_key,
            used_artifact_refs=[],
            parent_card_ids=[],
        )
        required = {exposure_id} | row_ids.intersection(payload["parent_exposure_ids"])
        if missing := required.difference(inherited):
            raise ExposureLineageError(
                f"the local exposure graph did not resolve {sorted(missing)} for {record.record_key}"
            )
        return inherited, warnings

    # ------------------------------------------------------------------ validation
    def _validate(
        self, path: Path, exchange: Path, namespace: Namespace, acl: PeerAcl
    ) -> tuple[ResearchExport, str]:
        size = path.stat().st_size
        if size > _MAX_FILE_BYTES:
            raise _Rejected("FILE_TOO_LARGE", f"{size} bytes exceeds {_MAX_FILE_BYTES}")
        try:
            envelope = loads_strict(path.read_bytes())
        except StrictJSONError as exc:
            raise _Rejected(exc.reason, exc.detail) from exc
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
        markers = scan_content(envelope["record"])
        if rejection := content_rejection(markers):
            reason, _ = rejection
            raise _Rejected(reason, ", ".join(markers))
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
            verify_artifacts(record, self._acl_path, quarantine=self._quarantine_dir)
        except ArtifactVerificationError as exc:
            raise _Rejected(exc.reason, exc.detail) from exc
        except ExchangePathError as exc:
            raise _Rejected("ARTIFACT_PATH_INVALID", str(exc)) from exc
        return record, digest

    def _check_quarantine_path(self, path: Path) -> None:
        acl = load_peer_acl(self._acl_path)
        try:
            check_root_set_at_use(acl, self._quarantine_dir)
            check_path_length(path)
            check_root_path(self._quarantine_dir, path)
        except ExchangePathError as exc:
            raise QuarantinePathError(str(exc)) from exc

    def _quarantine(self, source: Path, rejected: _Rejected) -> dict[str, Any]:
        now = datetime.now(UTC)
        stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
        self._check_quarantine_path(self._quarantine_dir)
        template = self._quarantine_dir / f"{stamp}_{'0' * 30}"
        for suffix in (".quarantine", ".reason.json"):
            try:
                check_path_length(template.with_suffix(suffix))
            except ExchangePathError as exc:
                raise QuarantinePathError(str(exc)) from exc
        content_hash = _sha256(source)
        stem = self._quarantine_dir / f"{stamp}_{content_hash[:30]}"
        target = stem.with_suffix(".quarantine")
        reason_path = stem.with_suffix(".reason.json")
        for path in (target, reason_path):
            self._check_quarantine_path(path)
            if path.exists():
                raise QuarantinePathError(f"quarantine entry {path} already exists")
        sidecar = {
            "reason": rejected.reason,
            "detail": rejected.detail,
            "source_path": str(source),
            "source_name": source.name,
            "sha256": content_hash,
            "quarantined_at_utc": now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "data_file": target.name,
        }
        self._quarantine_dir.mkdir(parents=True, exist_ok=True)
        self._check_quarantine_path(reason_path)
        try:
            _write_exclusive(reason_path, json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n")
        except FileExistsError as exc:
            raise QuarantinePathError(f"quarantine entry {reason_path} already exists") from exc
        except BaseException:
            reason_path.unlink(missing_ok=True)
            raise
        self._check_quarantine_path(target)
        try:
            _copy_exclusive(source, target)
            if _sha256(target) != content_hash:
                raise QuarantinePathError(f"quarantine copy {target} did not verify")
        except FileExistsError as exc:
            raise QuarantinePathError(f"quarantine entry {target} already exists") from exc
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        source.unlink()
        return {
            "status": "QUARANTINED",
            "reason": rejected.reason,
            "detail": rejected.detail,
            "source_path": str(source),
            "quarantine_path": str(target),
            "reason_path": str(reason_path),
            "evidence_warnings": [],
            "independence_restored_by_warnings": False,
        }

    # ------------------------------------------------------------------ UD-02 accounting
    @staticmethod
    def _exposure_rows(connection: sqlite3.Connection) -> list[dict[str, Any]]:
        """Every exposure row, paged by ``seq_id`` inside one read transaction."""
        sql = (
            "SELECT seq_id, exposure_id, evidence_scope_json, payload_json FROM exposures "
            "WHERE seq_id > ? ORDER BY seq_id LIMIT ?"
        )
        rows: list[dict[str, Any]] = []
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
            # Rows from before the union stored only explicit references and supersedes.
            if "parent_record_keys" in entry:
                references = entry["parent_record_keys"]
            else:
                references = list(entry.get("peer_records_referenced", []))
                if supersedes := entry.get("supersedes"):
                    references.append(supersedes)
            for reference in references:
                if reference in by_key:
                    pending.append(by_key[reference])
                else:
                    unknown = True
        return total, unknown

    @staticmethod
    def _inherited_warnings(graph: ExposureGraph, parents: list[str]) -> set[str]:
        """UD-02 warnings of the parents resolved in the shadow snapshot."""
        found: set[str] = set()
        for parent in parents:
            _, warnings = graph.propagate_system_exposure(
                parent, used_artifact_refs=[], parent_card_ids=[]
            )
            found.update(warnings)
        return found.intersection(EVIDENCE_WARNING_CODES)

    def _build_exposure(
        self,
        record: ResearchExport,
        digest: str,
        rows: list[dict[str, Any]],
        graph: ExposureGraph,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        accounting = record.evaluation_accounting
        scope = self._scope(record)
        declared_parents = set(record.provenance.parents) | set(accounting.parent_ids)
        parent_keys = (
            {ref for ref in declared_parents if is_record_key(ref)}
            | set(accounting.peer_records_referenced)
            | set(accounting.peer_evaluation_info_used)
        )
        if record.supersedes is not None:
            parent_keys.add(record.supersedes)
        peer_local = (declared_parents - parent_keys) | set(record.provenance.exposure_ids)
        parents = sorted(
            {f"peer_import:{key}" for key in parent_keys}
            | {f"peer:{record.researcher_id}:{ref}" for ref in peer_local}
        )
        inherited = self._inherited_warnings(graph, parents)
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
            "parent_record_keys": sorted(parent_keys),
            "hypothesis_root_id": accounting.hypothesis_root_id,
            "hypothesis_id": record.hypothesis.id,
            "spec_hash": record.hypothesis.spec_hash,
            "campaign_id": record.campaign_id,
            "comparison_basis": _comparison_basis(record),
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
        basis = _comparison_basis(record)
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for entry in PeerImporter._peer_entries(record.namespace, rows):
            run = (entry["researcher_id"], entry["run_id"])
            if run == (record.researcher_id, record.run_id):
                continue
            if run not in latest or entry["version"] > latest[run]["version"]:
                latest[run] = entry
        counterparts = [
            entry
            for entry in latest.values()
            if (
                entry.get("hypothesis_root_id") == mine["hypothesis_root_id"]
                or entry.get("hypothesis_id") == mine["hypothesis_id"]
                or (mine["spec_hash"] is not None and entry.get("spec_hash") == mine["spec_hash"])
            )
        ]
        mismatches: dict[str, list[str]] = {}
        for entry in counterparts:
            other_basis = entry.get("comparison_basis")
            differing = []
            for field in COMPARISON_FIELDS:
                if not isinstance(other_basis, dict) or field not in other_basis:
                    differing.append(f"MISSING:{field}")
                elif other_basis[field] != basis[field]:
                    differing.append(field)
            if differing:
                mismatches[entry["record_key"]] = differing
        # No counterpart is no evidence of comparability: stay conservative.
        comparison = {
            "comparable": bool(counterparts) and not mismatches,
            "counterparts": sorted(entry["record_key"] for entry in counterparts),
            "mismatches": mismatches,
        }
        if not counterparts:
            comparison["reason"] = "NO_COUNTERPART"
        return comparison

    def _result(
        self,
        status: str,
        record: ResearchExport,
        payload: dict[str, Any],
        exposure_id: str,
        rows: list[dict[str, Any]],
        walk: tuple[list[str], list[str]],
    ) -> dict[str, Any]:
        inherited, exposure_warnings = walk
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
