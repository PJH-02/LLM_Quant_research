"""Append-only, zone-local SQLite research ledger (09 §5, 05 §4, UD-01/02/04).

Every zone (and every researcher, UD-02) owns a separate SQLite file. Writers serialize on
an ``exclusive_file_lock`` held on a sidecar ``.lock`` file and run each write inside a
``BEGIN IMMEDIATE`` transaction; readers use plain WAL snapshots and never take the lock.
Append-only tables are protected by SQLite migration triggers, so corrections are
new rows rather than updates.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import Any, Final

from core.clock import utc_now_iso as _utc_now
from core.contracts import ZoneId, canonical_json, canonical_json_hash
from core.exceptions import AppendOnlyViolationError, PolicyViolationError, ZoneAccessDeniedError
from core.file_lock import exclusive_file_lock
from core.schemas import LedgerEvent, VerdictRecord, WQCheckSnapshot, WQManualSubmitRecord

__all__ = [
    "ALLOWED_TABLES",
    "APPEND_ONLY_TABLES",
    "INSERTABLE_TABLES",
    "QUERYABLE_RELATIONS",
    "AppendOnlyLedger",
]

MIGRATION_PATH: Final = Path(__file__).resolve().parent / "migrations" / "001_init.sql"
MIGRATIONS: Final[tuple[tuple[int, str, Path], ...]] = (
    (1, "001_init", MIGRATION_PATH),
    (
        2,
        "002_skill_proposals_append_only",
        MIGRATION_PATH.with_name("002_skill_proposals_append_only.sql"),
    ),
    (3, "003_eda_append_only", MIGRATION_PATH.with_name("003_eda_append_only.sql")),
    (4, "004_cohorts_append_only", MIGRATION_PATH.with_name("004_cohorts_append_only.sql")),
)
SCHEMA_VERSION: Final = 4
APPEND_ONLY_MESSAGE: Final = "append_only_table_mutation_forbidden"
ZONE_MISMATCH_MESSAGE: Final = "zone_mismatch"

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
        "eda_requests",
        "eda_queries",
        "runs",
        "trials",
        "verdicts",
        "scope_verdicts",
        "cohorts",
        "exposures",
        "lessons",
        "map_cells_history",
        "budget_reservations",
        "wq_checks",
        "wq_submission_history",
        "prompt_jobs",
        "skill_proposals",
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


def _reject_remote_text(candidate: str) -> None:
    """Purely lexical refusal of UNC, device, URL and sync-drive paths (no filesystem I/O)."""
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


def _reject_zone_mismatch(candidate: Path, zone: ZoneId) -> None:
    own = zone.value[-1].lower()
    for part in candidate.parts:
        for match in _ZONE_TOKEN.finditer(part):
            if match.group(1).lower() != own:
                raise ZoneAccessDeniedError(
                    f"zone_mismatch: {zone.value} ledger path {candidate} contains "
                    f"{match.group(0)!r}"
                )


def _split_sql(script: str) -> list[str]:
    """Split a migration into complete statements (trigger bodies stay whole)."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in script.splitlines(keepends=True):
        buffer.append(line)
        chunk = "".join(buffer)
        if sqlite3.complete_statement(chunk):
            statements.append(chunk.strip())
            buffer = []
    leftover = [ln for ln in "".join(buffer).splitlines() if ln.strip()]
    if any(not ln.strip().startswith("--") for ln in leftover):
        raise RuntimeError("migration script ends with an incomplete SQL statement")
    return statements


def _sql_keyword(statement: str) -> str:
    body = " ".join(
        ln.strip()
        for ln in statement.splitlines()
        if ln.strip() and not ln.strip().startswith("--")
    )
    return body.rstrip(";").strip().upper()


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
        return canonical_json(value)
    raise ValueError(f"unsupported value type {type(value).__name__} for column {column!r}")


def _json_input(column: str, value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"column {column!r} must hold valid JSON") from exc
    return value


def _model_input(record: Mapping[str, Any], fields: Mapping[str, str]) -> dict[str, Any]:
    return {
        field: _json_input(column, record[column]) if column.endswith("_json") else record[column]
        for column, field in fields.items()
        if column in record
    }


_VERDICT_FIELDS: Final = {
    "verdict_id": "verdict_id",
    "run_id": "run_id",
    "execution_status": "execution_status",
    "evidence_status": "evidence_status",
    "decision": "decision",
    "evidence_class": "evidence_class",
    "cohort_id": "cohort_id",
    "policy_version": "policy_version",
    "failure_tags_json": "failure_tags",
    "refutation_ci_upper": "refutation_ci_upper",
    "refutation_evidence_ref": "refutation_evidence_ref",
    "decided_at_utc": "decided_at",
}
_WQ_CHECK_FIELDS: Final = {
    "alpha_id": "alpha_id",
    "account": "account",
    "account_role": "account_role",
    "region": "region",
    "universe": "universe",
    "delay": "delay",
    "source": "source",
    "status": "status",
    "checks_json": "checks",
    "required_checks_json": "required_checks",
    "sharpe": "sharpe",
    "fitness": "fitness",
    "turnover": "turnover",
    "checked_at_utc": "checked_at",
    "check_version": "check_version",
    "policy_version": "policy_version",
}


def _validate_verdict(record: Mapping[str, Any]) -> None:
    """Apply ``VerdictRecord`` rules (UD-01) to the raw caller values."""
    VerdictRecord.model_validate(
        {"evidence_status": None, "decision": None, **_model_input(record, _VERDICT_FIELDS)}
    )


def _validate_wq_check(record: Mapping[str, Any]) -> None:
    """Apply ``WQCheckSnapshot`` rules (UD-04) to the raw caller values."""
    WQCheckSnapshot.model_validate(_model_input(record, _WQ_CHECK_FIELDS))


_RECORD_VALIDATORS: Final[dict[str, Callable[[Mapping[str, Any]], None]]] = {
    "verdicts": _validate_verdict,
    "wq_checks": _validate_wq_check,
}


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
        # Lexical checks run before Path.resolve(), which may touch a remote share.
        _reject_remote_text(str(db_path))
        _reject_zone_mismatch(db_path, zone)
        resolved = db_path.resolve(strict=False)
        _reject_remote_text(str(resolved))
        _reject_zone_mismatch(resolved, zone)
        reason = _windows_volume_is_remote(resolved)
        if reason is not None:
            raise PolicyViolationError(f"SQLite ledger must be on a local disk: {reason}")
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
    def _connect(self, *, create: bool = False) -> sqlite3.Connection:
        # mode=rw never creates a file, so a deleted or moved ledger is an error, not a new DB.
        uri = f"{self.db_path.as_uri()}?mode={'rwc' if create else 'rw'}"
        conn = sqlite3.connect(uri, uri=True, timeout=self._lock_timeout_sec, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA recursive_triggers=ON")
        return conn

    @staticmethod
    def _stored_zone(conn: sqlite3.Connection) -> str | None:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ledger_identity'"
        ).fetchone()
        if exists is None:
            return None
        row = conn.execute("SELECT zone FROM ledger_identity WHERE singleton = 1").fetchone()
        return None if row is None else str(row[0])

    def _verify_identity(self, conn: sqlite3.Connection) -> None:
        stored = self._stored_zone(conn)
        if stored != self.zone.value:
            self._columns = {}
            raise ZoneAccessDeniedError(
                f"zone_mismatch: {self.db_path} is bound to {stored or 'no zone'}, "
                f"not {self.zone.value}"
            )

    @contextmanager
    def _reader(self) -> Iterator[sqlite3.Connection]:
        """Read snapshot whose zone identity is checked inside the same transaction."""
        self._require_initialized()
        conn = self._connect()
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            self._verify_identity(conn)
            yield conn
        finally:
            if conn.in_transaction:
                conn.rollback()
            conn.close()

    @contextmanager
    def _writer(self) -> Iterator[sqlite3.Connection]:
        """Locked ``BEGIN IMMEDIATE`` transaction that re-checks the zone identity first."""
        self._require_initialized()
        with exclusive_file_lock(self.lock_path, timeout_sec=self._lock_timeout_sec):
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._verify_identity(conn)
                    yield conn
                except sqlite3.DatabaseError as exc:
                    if conn.in_transaction:
                        conn.rollback()
                    if APPEND_ONLY_MESSAGE in str(exc):
                        raise AppendOnlyViolationError(str(exc)) from exc
                    if ZONE_MISMATCH_MESSAGE in str(exc):
                        raise ZoneAccessDeniedError(str(exc)) from exc
                    raise
                except BaseException:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
                conn.commit()
            finally:
                conn.close()

    def _require_initialized(self) -> dict[str, frozenset[str]]:
        columns = self._columns
        if not columns:
            raise RuntimeError(f"ledger {self.db_path} is not initialized; call initialize()")
        return columns

    # ------------------------------------------------------------------ schema
    def initialize(self) -> None:
        """Apply the schema migrations in order, binding the zone in the first transaction.

        An existing file that belongs to another zone (or is not a ledger) is refused before
        any statement of the migration runs. Any failure leaves this handle uninitialized.
        """
        self._columns = {}
        if not self.db_path.parent.is_dir():
            raise FileNotFoundError(f"ledger directory does not exist: {self.db_path.parent}")
        with exclusive_file_lock(self.lock_path, timeout_sec=self._lock_timeout_sec):
            scripts = []
            for version, name, path in sorted(MIGRATIONS):
                statements = _split_sql(path.read_text(encoding="utf-8"))
                keywords = [_sql_keyword(statement) for statement in statements]
                if keywords.count("BEGIN IMMEDIATE") != 1 or keywords.count("COMMIT") != 1:
                    raise RuntimeError(
                        f"migration {name} must contain exactly one BEGIN IMMEDIATE and COMMIT"
                    )
                scripts.append((version, statements, keywords))
            if self.db_path.exists():
                self._precheck_existing()
            conn = self._connect(create=True)
            try:
                for version, statements, keywords in scripts:
                    for statement, keyword in zip(statements, keywords, strict=True):
                        if keyword == "COMMIT":
                            if version == 1:
                                self._bind_identity(conn)
                            elif version not in self._schema_versions(conn):
                                raise RuntimeError(f"migration version {version} was not recorded")
                        conn.execute(statement)
                if self._schema_versions(conn) != set(range(1, SCHEMA_VERSION + 1)):
                    raise RuntimeError("ledger schema migration versions are incomplete")
                columns = self._load_columns(conn)
                mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                if str(mode).lower() != "wal":
                    raise RuntimeError(f"ledger journal_mode must be WAL, got {mode!r}")
            except BaseException:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()
        self._columns = columns

    def _precheck_existing(self) -> None:
        conn = self._connect()
        try:
            stored = self._stored_zone(conn)
            tables = conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'"
            ).fetchone()[0]
            if stored is not None:
                latest = max(self._schema_versions(conn), default=0)
                if latest > SCHEMA_VERSION:
                    raise RuntimeError(f"ledger schema version {latest} is newer than this build")
        finally:
            conn.close()
        if stored is not None and stored != self.zone.value:
            raise ZoneAccessDeniedError(
                f"zone_mismatch: {self.db_path} belongs to {stored}, not {self.zone.value}"
            )
        if stored is None and tables:
            raise PolicyViolationError(
                f"{self.db_path} holds tables but no ledger zone identity; refusing to adopt it"
            )

    @staticmethod
    def _schema_versions(conn: sqlite3.Connection) -> set[int]:
        return {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}

    def _bind_identity(self, conn: sqlite3.Connection) -> None:
        """Claim or verify the zone inside the first migration transaction."""
        stored = self._stored_zone(conn)
        if stored is None:
            conn.execute(
                "INSERT INTO ledger_identity (singleton, zone, created_at_utc) VALUES (1, ?, ?)",
                (self.zone.value, _utc_now()),
            )
        elif stored != self.zone.value:
            raise ZoneAccessDeniedError(
                f"zone_mismatch: {self.db_path} belongs to {stored}, not {self.zone.value}"
            )
        if 1 not in self._schema_versions(conn):
            raise RuntimeError("migration version 1 was not recorded")

    @staticmethod
    def _load_columns(conn: sqlite3.Connection) -> dict[str, frozenset[str]]:
        columns = {
            name: frozenset(
                r["name"] for r in conn.execute("SELECT name FROM pragma_table_info(?)", (name,))
            )
            for name in sorted(QUERYABLE_RELATIONS)
        }
        missing = sorted(name for name, cols in columns.items() if not cols)
        if missing:
            raise RuntimeError(f"ledger schema is missing relations: {missing}")
        return columns

    def _table(self, table: str, allowed: frozenset[str]) -> str:
        if not isinstance(table, str) or table not in allowed:
            raise ValueError(f"table {table!r} is not an allowed ledger table")
        return table

    @staticmethod
    def _column(table: str, table_columns: frozenset[str], column: str) -> str:
        if not isinstance(column, str) or column not in table_columns:
            raise ValueError(f"unknown column {column!r} for table {table!r}")
        return column

    # ------------------------------------------------------------------ writes
    def append_event(
        self, event: LedgerEvent, *, guard: Callable[[sqlite3.Connection], None] | None = None
    ) -> str:
        """Append ``event``; a repeated ``idempotency_key`` returns the stored event_id.

        ``guard`` runs in the same write transaction just before a new event is inserted, and
        prevents it by raising. It must only read.
        """
        if not isinstance(event, LedgerEvent):
            raise TypeError(f"event must be a LedgerEvent, got {type(event).__name__}")
        # Re-validate: model_construct() can build an instance that skipped validation.
        event = LedgerEvent.model_validate(event.model_dump(mode="python", exclude_none=False))
        payload_json = canonical_json(event.payload)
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
            if guard is not None:
                guard(conn)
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
        columns_by_table = self._require_initialized()
        table = self._table(table, INSERTABLE_TABLES)
        table_columns = columns_by_table[table]
        if not isinstance(record, Mapping) or not record:
            raise ValueError("record must be a non-empty mapping")
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not idempotency_key.strip()
        ):
            raise ValueError("idempotency_key must be a non-blank string")
        for column in record:
            self._column(table, table_columns, column)
            if column in _GENERATED_COLUMNS:
                raise ValueError(f"column {column!r} is assigned by the ledger")
        validator = _RECORD_VALIDATORS.get(table)
        if validator is not None:
            validator(record)
        row = {column: _sql_value(column, value) for column, value in record.items()}
        if "zone" in table_columns:
            if "zone" not in row:
                row["zone"] = self.zone.value
            elif row["zone"] is not None and row["zone"] != self.zone.value:
                raise ZoneAccessDeniedError(
                    f"zone_mismatch: {table} row names {row['zone']!r} in a "
                    f"{self.zone.value} ledger"
                )
        record_hash = canonical_json_hash(row)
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
            # One reading, taken while holding the write lock: times follow the commit order.
            now = _utc_now()
            if "created_at_utc" in table_columns and row.get("created_at_utc") is None:
                row["created_at_utc"] = now
            columns = list(row)
            sql = (
                f"INSERT INTO {_quote(table)} ({', '.join(_quote(c) for c in columns)}) "
                f"VALUES ({', '.join('?' for _ in columns)})"
            )
            cursor = conn.execute(sql, [row[c] for c in columns])
            seq_id = cursor.lastrowid
            if seq_id is None:
                raise RuntimeError(f"SQLite did not report a row id for {table}")
            if idempotency_key is not None:
                conn.execute(
                    "INSERT INTO record_idempotency "
                    "(table_name, idempotency_key, row_seq_id, record_hash, created_at_utc) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (table, idempotency_key, seq_id, record_hash, now),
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
    @contextmanager
    def snapshot(self) -> Iterator[sqlite3.Connection]:
        """One read snapshot, for SQL that ``query_events`` cannot express."""
        with self._reader() as conn:
            yield conn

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
        columns_by_table = self._require_initialized()
        table = self._table(table, QUERYABLE_RELATIONS)
        table_columns = columns_by_table[table]
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError(f"limit must be an integer, got {limit!r}")
        if not 1 <= limit <= _MAX_QUERY_LIMIT:
            raise ValueError(f"limit must be between 1 and {_MAX_QUERY_LIMIT}, got {limit}")
        if filters is not None and not isinstance(filters, Mapping):
            raise ValueError("filters must be a mapping of column -> value")
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (filters or {}).items():
            quoted = _quote(self._column(table, table_columns, column))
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
