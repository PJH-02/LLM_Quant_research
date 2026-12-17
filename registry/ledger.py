"""Append-only, zone-local SQLite research ledger (09 §5, 05 §4, UD-01/02/04).

Every zone (and every researcher, UD-02) owns a separate SQLite file. Writers serialize on
an ``exclusive_file_lock`` held on a sidecar ``.lock`` file and run each write inside a
``BEGIN IMMEDIATE`` transaction; readers use plain WAL snapshots and never take the lock.
Append-only tables are protected by SQLite triggers (``001_init.sql``), so corrections are
new rows rather than updates.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Final

from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import AppendOnlyViolationError, PolicyViolationError, ZoneAccessDeniedError
from core.file_lock import exclusive_file_lock
from core.schemas import LedgerEvent, WQManualSubmitRecord

__all__ = [
    "ALLOWED_TABLES",
    "APPEND_ONLY_TABLES",
    "INSERTABLE_TABLES",
    "QUERYABLE_RELATIONS",
    "AppendOnlyLedger",
]

MIGRATION_PATH: Final = Path(__file__).resolve().parent / "migrations" / "001_init.sql"
SCHEMA_VERSION: Final = 1
APPEND_ONLY_MESSAGE: Final = "append_only_table_mutation_forbidden"

ALLOWED_TABLES: Final[frozenset[str]] = frozenset(
    {
        "events",
        "mandates",
        "cycle_plans",
        "observations",
        "eda_requests",
        "eda_queries",
        "data_opportunities",
        "cards",
        "runs",
        "trials",
        "verdicts",
        "scope_verdicts",
        "cohorts",
        "exposures",
        "artifact_refs",
        "evidence_warnings",
        "lessons",
        "map_cells",
        "map_cells_history",
        "budget_reservations",
        "prompt_jobs",
        "wq_checks",
        "wq_submission_history",
        "skill_proposals",
        "knowledge_atoms_meta",
    }
)
APPEND_ONLY_TABLES: Final[frozenset[str]] = frozenset(
    {
        "events",
        "runs",
        "trials",
        "verdicts",
        "scope_verdicts",
        "exposures",
        "lessons",
        "map_cells_history",
        "budget_reservations",
        "wq_checks",
        "wq_submission_history",
        "prompt_jobs",
    }
)
# events and wq_submission_history only accept validated models through their own methods.
INSERTABLE_TABLES: Final[frozenset[str]] = ALLOWED_TABLES - {"events", "wq_submission_history"}
QUERYABLE_RELATIONS: Final[frozenset[str]] = ALLOWED_TABLES | {"process_stats_view"}
_VIEW_ORDER: Final = (
    "campaign_id",
    "route",
    "operator",
    "model_manifest",
    "skill_version",
    "context_mode",
)
_GENERATED_COLUMNS: Final = frozenset({"seq_id"})
_MAX_QUERY_LIMIT: Final = 100_000
_IDENTIFIER: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DB_SUFFIXES: Final = frozenset({".sqlite", ".sqlite3", ".db"})

# Cloud-sync and network-share markers, compared after lowercasing and dropping
# spaces, dots, hyphens and underscores ("Google Drive" -> "googledrive").
_REMOTE_MARKERS: Final = (
    "gdrive",
    "googledrive",
    "mydrive",
    "shareddrives",
    "drivefs",
    "내드라이브",
    "공유드라이브",
    "onedrive",
    "dropbox",
    "sharepoint",
    "icloud",
    "boxsync",
    "boxdrive",
    "pcloud",
    "megasync",
    "nextcloud",
    "owncloud",
    "syncthing",
    "rclone",
)
_ZONE_TOKEN: Final = re.compile(r"(?<![a-z0-9])zone[ _.-]?([abc])(?![a-z0-9])", re.IGNORECASE)
_EVENT_IDEMPOTENCY_FIELDS: Final = ("event_type", "campaign_id", "silo", "spec_hash")


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def _quote(identifier: str) -> str:
    if not _IDENTIFIER.fullmatch(identifier):
        raise ValueError(f"invalid SQL identifier {identifier!r}")
    return f'"{identifier}"'


def _compact(text: str) -> str:
    return re.sub(r"[\s._-]+", "", text.lower())


def _windows_volume_is_remote(path: Path) -> str | None:
    """Return a reason when the volume holding ``path`` is a network or sync drive."""
    if sys.platform != "win32":
        return None
    import ctypes

    anchor = path.anchor
    if not re.fullmatch(r"[A-Za-z]:\\", anchor):
        return f"cannot verify that {anchor!r} is a local drive"
    kernel32 = ctypes.windll.kernel32
    drive_remote = 4
    drive_type = int(kernel32.GetDriveTypeW(ctypes.c_wchar_p(anchor)))
    if drive_type == drive_remote:
        return f"{anchor} is a network drive"
    label = ctypes.create_unicode_buffer(261)
    fs_name = ctypes.create_unicode_buffer(261)
    ok = kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(anchor), label, 261, None, None, None, fs_name, 261
    )
    if not ok:
        return f"cannot inspect volume {anchor} to verify it is local"
    descriptor = _compact(f"{label.value} {fs_name.value}")
    for marker in _REMOTE_MARKERS:
        if marker in descriptor:
            return f"volume {anchor} ({label.value!r}) is a cloud-sync drive"
    return None


def _reject_remote_path(raw: Path, resolved: Path) -> None:
    for candidate in (str(raw), str(resolved)):
        normalized = candidate.replace("/", "\\")
        if normalized.startswith("\\\\"):
            raise PolicyViolationError(
                f"SQLite ledger must be on a local disk; UNC/device path refused: {candidate}"
            )
        if "://" in candidate:
            raise PolicyViolationError(f"SQLite ledger path must not be a URL: {candidate}")
        compact = _compact(candidate)
        for marker in _REMOTE_MARKERS:
            if marker in compact:
                raise PolicyViolationError(
                    f"SQLite ledger must not live on a network or cloud-sync drive "
                    f"({marker!r} in {candidate})"
                )
    reason = _windows_volume_is_remote(resolved)
    if reason is not None:
        raise PolicyViolationError(f"SQLite ledger must be on a local disk: {reason}")


def _reject_zone_mismatch(raw: Path, resolved: Path, zone: ZoneId) -> None:
    own = zone.value[-1].lower()
    for candidate in (raw, resolved):
        for part in candidate.parts:
            for match in _ZONE_TOKEN.finditer(part):
                if match.group(1).lower() != own:
                    raise ZoneAccessDeniedError(
                        f"zone_mismatch: {zone.value} ledger path {candidate} contains "
                        f"{match.group(0)!r}"
                    )


def _sql_value(column: str, value: Any) -> Any:
    if isinstance(value, Enum):
        value = value.value
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"column {column!r} must be finite, got {value!r}")
        return value
    if isinstance(value, (dict, list)):
        if not column.endswith("_json"):
            raise ValueError(f"column {column!r} does not take JSON values")
        return _canonical_json(value)
    raise ValueError(f"unsupported value type {type(value).__name__} for column {column!r}")


def _check_filter_value(column: str, value: Any) -> Any:
    if isinstance(value, (dict, list)):
        raise TypeError(f"filter on {column!r} must be a scalar, got {type(value).__name__}")
    return _sql_value(column, value)


class AppendOnlyLedger:
    """Zone-local append-only ledger conforming to ``core.contracts.LedgerProtocol``."""

    def __init__(self, db_path: Path, zone: ZoneId, *, lock_timeout_sec: float = 10.0) -> None:
        if not isinstance(zone, ZoneId):
            raise TypeError(f"zone must be a ZoneId, got {zone!r}")
        if not isinstance(db_path, Path):
            raise TypeError(f"db_path must be a pathlib.Path, got {type(db_path).__name__}")
        raw = db_path
        resolved = raw.resolve(strict=False)
        _reject_remote_path(raw, resolved)
        _reject_zone_mismatch(raw, resolved, zone)
        if resolved.suffix.lower() not in _DB_SUFFIXES:
            raise ValueError(
                f"ledger file must end with one of {sorted(_DB_SUFFIXES)}, got {resolved.name}"
            )
        if resolved.is_dir():
            raise ValueError(f"ledger path is a directory: {resolved}")
        self.db_path: Final = resolved
        self.zone: Final = zone
        self.lock_path: Final = resolved.with_suffix(".lock")
        self._lock_timeout_sec = lock_timeout_sec
        self._columns: dict[str, frozenset[str]] = {}

    # ------------------------------------------------------------------ connections
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=self._lock_timeout_sec, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA recursive_triggers=ON")
        return conn

    @contextmanager
    def _reader(self) -> Iterator[sqlite3.Connection]:
        self._require_initialized()
        conn = self._connect()
        try:
            conn.execute("PRAGMA query_only=ON")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _writer(self) -> Iterator[sqlite3.Connection]:
        self._require_initialized()
        with exclusive_file_lock(self.lock_path, timeout_sec=self._lock_timeout_sec):
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                except sqlite3.DatabaseError as exc:
                    if conn.in_transaction:
                        conn.rollback()
                    if APPEND_ONLY_MESSAGE in str(exc):
                        raise AppendOnlyViolationError(str(exc)) from exc
                    raise
                except BaseException:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
                conn.commit()
            finally:
                conn.close()

    def _require_initialized(self) -> None:
        if not self._columns:
            raise RuntimeError(f"ledger {self.db_path} is not initialized; call initialize()")

    # ------------------------------------------------------------------ schema
    def initialize(self) -> None:
        """Apply ``001_init.sql`` idempotently and bind the file to this ledger's zone."""
        if not self.db_path.parent.is_dir():
            raise FileNotFoundError(f"ledger directory does not exist: {self.db_path.parent}")
        script = MIGRATION_PATH.read_text(encoding="utf-8")
        with exclusive_file_lock(self.lock_path, timeout_sec=self._lock_timeout_sec):
            conn = self._connect()
            try:
                try:
                    conn.executescript(script)
                except BaseException:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
                mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                if str(mode).lower() != "wal":
                    raise RuntimeError(f"ledger journal_mode must be WAL, got {mode!r}")
                conn.execute("BEGIN IMMEDIATE")
                try:
                    row = conn.execute("SELECT zone FROM ledger_identity").fetchone()
                    if row is None:
                        conn.execute(
                            "INSERT INTO ledger_identity (singleton, zone, created_at_utc) "
                            "VALUES (1, ?, ?)",
                            (self.zone.value, _utc_now()),
                        )
                    elif row["zone"] != self.zone.value:
                        raise ZoneAccessDeniedError(
                            f"zone_mismatch: {self.db_path} belongs to {row['zone']}, "
                            f"not {self.zone.value}"
                        )
                    versions = {
                        r["version"] for r in conn.execute("SELECT version FROM schema_migrations")
                    }
                    if SCHEMA_VERSION not in versions:
                        raise RuntimeError(f"migration version {SCHEMA_VERSION} was not recorded")
                    columns = {
                        name: frozenset(
                            r["name"]
                            for r in conn.execute("SELECT name FROM pragma_table_info(?)", (name,))
                        )
                        for name in sorted(QUERYABLE_RELATIONS)
                    }
                except BaseException:
                    conn.rollback()
                    raise
                conn.commit()
            finally:
                conn.close()
        missing = sorted(name for name, cols in columns.items() if not cols)
        if missing:
            raise RuntimeError(f"ledger schema is missing relations: {missing}")
        self._columns = columns

    def _table(self, table: str, allowed: frozenset[str]) -> str:
        if not isinstance(table, str) or table not in allowed:
            raise ValueError(f"table {table!r} is not an allowed ledger table")
        return table

    def _column(self, table: str, column: str) -> str:
        if not isinstance(column, str) or column not in self._columns[table]:
            raise ValueError(f"unknown column {column!r} for table {table!r}")
        return column

    # ------------------------------------------------------------------ writes
    def append_event(self, event: LedgerEvent) -> str:
        """Append ``event``; a repeated ``idempotency_key`` returns the stored event_id."""
        if not isinstance(event, LedgerEvent):
            raise TypeError(f"event must be a LedgerEvent, got {type(event).__name__}")
        # Re-validate: model_construct() can build an instance that skipped validation.
        event = LedgerEvent.model_validate(event.model_dump(mode="python", exclude_none=False))
        payload_json = _canonical_json(event.payload)
        supersedes = event.payload.get("supersedes_event_id")
        if supersedes is not None and (not isinstance(supersedes, str) or not supersedes.strip()):
            raise ValueError("payload.supersedes_event_id must be a non-blank string")
        with self._writer() as conn:
            existing = conn.execute(
                "SELECT event_id, event_type, campaign_id, silo, spec_hash, payload_json "
                "FROM events WHERE idempotency_key = ?",
                (event.idempotency_key,),
            ).fetchone()
            if existing is not None:
                current = (
                    event.event_type,
                    event.campaign_id,
                    event.silo.value,
                    event.spec_hash,
                    payload_json,
                )
                stored = tuple(existing[f] for f in _EVENT_IDEMPOTENCY_FIELDS) + (
                    existing["payload_json"],
                )
                if stored != current:
                    raise AppendOnlyViolationError(
                        f"idempotency_key {event.idempotency_key!r} already records a different "
                        f"event ({existing['event_id']!r})"
                    )
                return str(existing["event_id"])
            if supersedes is not None and (
                conn.execute("SELECT 1 FROM events WHERE event_id = ?", (supersedes,)).fetchone()
                is None
            ):
                raise ValueError(f"supersedes_event_id {supersedes!r} does not exist")
            conn.execute(
                "INSERT INTO events (event_id, seq_id, idempotency_key, zone, event_type, "
                "event_timestamp_utc, actor, node_id, campaign_id, silo, spec_hash, "
                "policy_version, visibility, causation_id, correlation_id, attempt, "
                "supersedes_event_id, schema_version, payload_json, event_json, created_at_utc) "
                "VALUES (?, (SELECT COALESCE(MAX(seq_id), 0) + 1 FROM events), "
                "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event.event_id,
                    event.idempotency_key,
                    self.zone.value,
                    event.event_type,
                    event.timestamp,
                    event.actor,
                    event.node_id,
                    event.campaign_id,
                    event.silo.value,
                    event.spec_hash,
                    event.policy_version,
                    event.visibility,
                    event.causation_id,
                    event.correlation_id,
                    event.attempt,
                    supersedes,
                    event.schema_version,
                    payload_json,
                    event.model_dump_json(exclude_none=False),
                    _utc_now(),
                ),
            )
            return event.event_id

    def insert_record(
        self, table: str, record: dict[str, Any], *, idempotency_key: str | None = None
    ) -> int:
        """Insert one row into a whitelisted table and return its ``seq_id``.

        With ``idempotency_key``, a retry of the same record returns the original row id;
        reusing the key for a different record raises ``AppendOnlyViolationError``.
        """
        self._require_initialized()
        table = self._table(table, INSERTABLE_TABLES)
        if not isinstance(record, Mapping) or not record:
            raise ValueError("record must be a non-empty mapping")
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not idempotency_key.strip()
        ):
            raise ValueError("idempotency_key must be a non-blank string")
        row: dict[str, Any] = {}
        for column, value in record.items():
            self._column(table, column)
            if column in _GENERATED_COLUMNS:
                raise ValueError(f"column {column!r} is assigned by the ledger")
            row[column] = _sql_value(column, value)
        record_hash = canonical_json_hash(row)
        if "created_at_utc" in self._columns[table] and row.get("created_at_utc") is None:
            row["created_at_utc"] = _utc_now()
        columns = list(row)
        sql = (
            f"INSERT INTO {_quote(table)} ({', '.join(_quote(c) for c in columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})"
        )
        with self._writer() as conn:
            if idempotency_key is not None:
                existing = conn.execute(
                    "SELECT row_seq_id, record_hash FROM record_idempotency "
                    "WHERE table_name = ? AND idempotency_key = ?",
                    (table, idempotency_key),
                ).fetchone()
                if existing is not None:
                    if existing["record_hash"] != record_hash:
                        raise AppendOnlyViolationError(
                            f"idempotency_key {idempotency_key!r} already records a different "
                            f"{table} row (seq_id={existing['row_seq_id']})"
                        )
                    return int(existing["row_seq_id"])
            cursor = conn.execute(sql, [row[c] for c in columns])
            seq_id = cursor.lastrowid
            if seq_id is None:
                raise RuntimeError(f"SQLite did not report a row id for {table}")
            if idempotency_key is not None:
                conn.execute(
                    "INSERT INTO record_idempotency "
                    "(table_name, idempotency_key, row_seq_id, record_hash, created_at_utc) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (table, idempotency_key, seq_id, record_hash, _utc_now()),
                )
            return int(seq_id)

    def append_wq_manual_submit(self, record: WQManualSubmitRecord) -> str:
        """Record a human-reported manual BRAIN submission (UD-04); returns submission_id.

        This only writes history. Nothing here (or anywhere in the OS) submits to BRAIN.
        """
        if not isinstance(record, WQManualSubmitRecord):
            raise TypeError(f"record must be a WQManualSubmitRecord, got {type(record).__name__}")
        record = WQManualSubmitRecord.model_validate(
            record.model_dump(mode="python", exclude_none=False)
        )
        submission_id = f"wqsub_{canonical_json_hash(record)}"
        with self._writer() as conn:
            existing = conn.execute(
                "SELECT submission_id FROM wq_submission_history WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
            if existing is not None:
                return submission_id
            conn.execute(
                "INSERT INTO wq_submission_history (submission_id, alpha_id, account, "
                "submission_status, submission_method, recorded_by, submission_verification, "
                "recorded_at_utc, schema_version, record_json, created_at_utc) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    submission_id,
                    record.alpha_id,
                    record.account,
                    record.submission_status.value,
                    record.submission_method,
                    record.recorded_by,
                    record.submission_verification,
                    record.recorded_at,
                    record.schema_version,
                    record.model_dump_json(exclude_none=False),
                    _utc_now(),
                ),
            )
        return submission_id

    # ------------------------------------------------------------------ reads
    def query_events(
        self,
        *,
        table: str = "events",
        filters: dict[str, Any] | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Return rows of a whitelisted table or view matching equality ``filters``.

        A ``None`` filter value matches SQL NULL (never zero). Tables are ordered by
        ``seq_id``; ``process_stats_view`` by its grouping columns.
        """
        self._require_initialized()
        table = self._table(table, QUERYABLE_RELATIONS)
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError(f"limit must be an integer, got {limit!r}")
        if not 1 <= limit <= _MAX_QUERY_LIMIT:
            raise ValueError(f"limit must be between 1 and {_MAX_QUERY_LIMIT}, got {limit}")
        if filters is not None and not isinstance(filters, Mapping):
            raise ValueError("filters must be a mapping of column -> value")
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (filters or {}).items():
            quoted = _quote(self._column(table, column))
            checked = _check_filter_value(column, value)
            if checked is None:
                clauses.append(f"{quoted} IS NULL")
            else:
                clauses.append(f"{quoted} = ?")
                params.append(checked)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        order = (
            ", ".join(_quote(c) for c in _VIEW_ORDER)
            if table == "process_stats_view"
            else _quote("seq_id")
        )
        sql = f"SELECT * FROM {_quote(table)}{where} ORDER BY {order} LIMIT ?"
        params.append(limit)
        with self._reader() as conn:
            return [dict(row) for row in conn.execute(sql, params)]

    def get_card_refinement_count(self, root_id: str, campaign_id: str) -> int:
        """Count refinements of a hypothesis root within a campaign (09 §3.6).

        Both explicit refinements and regenerated versions (``version > 1``) count, so a
        version bump cannot bypass the per-root cap.
        """
        for name, value in (("root_id", root_id), ("campaign_id", campaign_id)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-blank string")
        with self._reader() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM cards WHERE root_id = ? AND campaign_id = ? "
                "AND (is_refinement = 1 OR version > 1)",
                (root_id, campaign_id),
            ).fetchone()
        return int(row[0])
