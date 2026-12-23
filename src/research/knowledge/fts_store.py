"""SQLite FTS5 (unicode61) knowledge store with manifest-driven index gating (T1B_02)."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

import yaml

from core.exceptions import SchemaValidationError
from research.knowledge.atom_loader import KnowledgeAtom, load_atoms_from_yaml

# doc_type values that can never be indexed, regardless of the researcher_indexable flag.
_BLOCKED_DOC_TYPES = frozenset({"ARCHIVE", "ACTIVE_SPEC", "RUNTIME_POLICY", "PROMPT"})
_OWN_PRIVATE_SEGMENTS = frozenset({"own", "private"})
_VALID_POOLS = frozenset({"A", "B", "C"})


class ArchiveIndexingForbiddenError(PermissionError):
    """Raised when a source path is not an explicitly allowed researcher-indexable path."""


class _ManifestEntry:
    def __init__(self, pattern: str, doc_type: str, indexable: bool) -> None:
        self.pattern = pattern.replace("\\", "/").strip().casefold()
        self.doc_type = doc_type
        self.indexable = indexable

    def matches(self, rel: str) -> bool:
        if self.pattern.endswith("/"):
            return rel == self.pattern.rstrip("/") or rel.startswith(self.pattern)
        if any(ch in self.pattern for ch in "*?["):
            return any(fnmatch.fnmatchcase(rel, variant) for variant in self._glob_variants())
        return rel == self.pattern

    def _glob_variants(self) -> set[str]:
        """Expand each POSIX ``/**/`` into 'one or more dirs' and 'zero dirs' forms."""
        variants = {self.pattern}
        while True:
            expanded = {v.replace("/**/", "/", 1) for v in variants if "/**/" in v}
            if expanded <= variants:
                return variants
            variants |= expanded

    @property
    def blocks(self) -> bool:
        return (not self.indexable) or self.doc_type in _BLOCKED_DOC_TYPES


def _sanitize_fts_query(query: str) -> str:
    """Reduce free text to quoted prefix tokens so FTS5 syntax characters cannot raise."""
    tokens = re.findall(r"\w+", query, flags=re.UNICODE)
    return " AND ".join(f'"{token}"*' for token in tokens)


def _reraise(error: OSError) -> NoReturn:
    """``os.walk`` onerror hook: directory enumeration failures must never look like "empty"."""
    raise error


def _atom_files(directory: Path) -> list[Path]:
    """Sorted ``*.yaml`` / ``*.yml`` paths below ``directory``; I/O errors propagate."""
    found: list[Path] = []
    for current, dirnames, filenames in os.walk(directory, onerror=_reraise, followlinks=False):
        dirnames.sort()
        found.extend(
            Path(current) / name
            for name in filenames
            if Path(name).suffix.lower() in {".yaml", ".yml"}
        )
    return sorted(found)


def _has_private_own_field(value: Any) -> bool:
    if isinstance(value, dict):
        for key, inner in value.items():
            if _OWN_PRIVATE_SEGMENTS.intersection(str(key).casefold().split("_")):
                return True
            if _has_private_own_field(inner):
                return True
    elif isinstance(value, list):
        return any(_has_private_own_field(item) for item in value)
    return False


class FTSKnowledgeStore:
    """Zero-vector-DB knowledge store; allow/deny rules come only from the doc manifest."""

    def __init__(self, db_path: Path, doc_manifest_path: Path) -> None:
        self._db_path = db_path
        self._manifest_path = doc_manifest_path
        self._root = doc_manifest_path.resolve().parent.parent
        self._entries = self._load_manifest(doc_manifest_path)

    # ------------------------------------------------------------------ manifest
    @staticmethod
    def _load_manifest(path: Path) -> list[_ManifestEntry]:
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle)
        except (OSError, yaml.YAMLError) as exc:
            raise SchemaValidationError(f"cannot load doc manifest {path}: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise SchemaValidationError(f"{path}: 'entries' list is required")
        entries: list[_ManifestEntry] = []
        for index, raw in enumerate(data["entries"]):
            if (
                not isinstance(raw, dict)
                or not isinstance(raw.get("path"), str)
                or not raw["path"].strip()
                or not isinstance(raw.get("doc_type"), str)
                or not isinstance(raw.get("researcher_indexable"), bool)
            ):
                raise SchemaValidationError(f"{path}: entries[{index}] malformed")
            entries.append(
                _ManifestEntry(raw["path"], raw["doc_type"], raw["researcher_indexable"])
            )
        if not entries:
            raise SchemaValidationError(f"{path}: manifest has no entries")
        return entries

    def _relative_forms(self, source_path: Path) -> list[str]:
        raw = str(source_path).replace("\\", "/")
        if ".." in PurePosixPath(raw).parts:
            raise ArchiveIndexingForbiddenError(f"path traversal rejected: {source_path}")
        candidate = source_path if source_path.is_absolute() else self._root / source_path
        try:
            lexical = candidate.relative_to(self._root)
            resolved = candidate.resolve().relative_to(self._root.resolve())
        except ValueError as exc:
            raise ArchiveIndexingForbiddenError(
                f"path escapes repository root: {source_path}"
            ) from exc
        forms = {lexical.as_posix().casefold(), resolved.as_posix().casefold()}
        return sorted(forms)

    def _check_source_path(self, source_path: Path) -> None:
        forms = self._relative_forms(source_path)
        for rel in forms:
            for entry in self._entries:
                if entry.blocks and entry.matches(rel):
                    raise ArchiveIndexingForbiddenError(
                        f"indexing forbidden by manifest ({entry.doc_type}): {source_path}"
                    )
        for rel in forms:
            if not any(e.indexable and not e.blocks and e.matches(rel) for e in self._entries):
                raise ArchiveIndexingForbiddenError(
                    f"path is not an explicitly allowed indexable path: {source_path}"
                )

    # ------------------------------------------------------------------ database
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def initialize(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS atoms_meta (
                    id INTEGER PRIMARY KEY,
                    atom_id TEXT NOT NULL UNIQUE,
                    pool TEXT NOT NULL,
                    name TEXT NOT NULL,
                    claim_type TEXT NOT NULL,
                    source_locator TEXT NOT NULL,
                    source_family TEXT NOT NULL,
                    evidence_scope_json TEXT NOT NULL,
                    transfer_status TEXT NOT NULL,
                    contradictory_evidence_json TEXT NOT NULL,
                    is_public_literature INTEGER NOT NULL,
                    body_text TEXT NOT NULL,
                    raw_payload_json TEXT NOT NULL,
                    suspect_reason TEXT,
                    indexed_source_path TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS atoms_fts USING fts5(
                    atom_id UNINDEXED, name, body_text, tokenize = 'unicode61'
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS dev_notes_fts USING fts5(
                    note_id UNINDEXED, title, body_text, tokenize = 'unicode61'
                );
                """
            )
            self._migrate_atoms_meta_id(conn)

    @staticmethod
    def _migrate_atoms_meta_id(conn: sqlite3.Connection) -> None:
        """Rebuild a legacy atoms_meta (implicit rowid) with explicit id, preserving rowids."""
        columns = [row["name"] for row in conn.execute("PRAGMA table_info(atoms_meta)")]
        if "id" in columns:
            return
        cols = ", ".join(columns)
        create_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='atoms_meta'"
        ).fetchone()["sql"]
        new_sql = create_sql.replace("atoms_meta", "atoms_meta_new", 1).replace(
            "(", "(id INTEGER PRIMARY KEY, ", 1
        )
        conn.execute(new_sql)
        conn.execute(
            f"INSERT INTO atoms_meta_new (id, {cols}) SELECT rowid, {cols} FROM atoms_meta"
        )
        conn.execute("DROP TABLE atoms_meta")
        conn.execute("ALTER TABLE atoms_meta_new RENAME TO atoms_meta")

    @staticmethod
    def _insert_atoms(
        conn: sqlite3.Connection, atoms: list[KnowledgeAtom], source_path: Path
    ) -> None:
        for atom in atoms:
            cur = conn.execute(
                "INSERT INTO atoms_meta (atom_id, pool, name, claim_type, source_locator,"
                " source_family, evidence_scope_json, transfer_status,"
                " contradictory_evidence_json, is_public_literature, body_text,"
                " raw_payload_json, indexed_source_path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    atom.atom_id,
                    atom.pool,
                    atom.name,
                    atom.claim_type,
                    atom.source_locator,
                    atom.source_family,
                    json.dumps(atom.evidence_scope, ensure_ascii=False),
                    atom.transfer_status,
                    json.dumps(atom.contradictory_evidence, ensure_ascii=False),
                    1 if atom.is_public_literature else 0,
                    atom.body_text,
                    json.dumps(atom.raw_payload, ensure_ascii=False, default=str),
                    source_path.as_posix(),
                ),
            )
            conn.execute(
                "INSERT INTO atoms_fts (rowid, atom_id, name, body_text) VALUES (?,?,?,?)",
                (cur.lastrowid, atom.atom_id, atom.name, atom.body_text),
            )

    def _seed_new_atoms(self, atoms: list[KnowledgeAtom], source_path: Path) -> int:
        """Insert the not-yet-indexed atoms; check and insert share one write transaction."""
        conn = self._connect()
        conn.isolation_level = None  # explicit transaction control
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                indexed = {row["atom_id"] for row in conn.execute("SELECT atom_id FROM atoms_meta")}
                fresh = [atom for atom in atoms if atom.atom_id not in indexed]
                if fresh:
                    self._insert_atoms(conn, fresh, source_path)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        return len(fresh)

    def index_atoms(self, atoms: list[KnowledgeAtom], *, source_path: Path) -> int:
        self._check_source_path(source_path)
        if not atoms:
            raise SchemaValidationError("index_atoms requires at least one atom")
        ids = [atom.atom_id for atom in atoms]
        if len(set(ids)) != len(ids):
            raise SchemaValidationError("duplicate atom_id within batch")
        with closing(self._connect()) as conn, conn:
            marks = ",".join("?" for _ in ids)
            existing = conn.execute(
                f"SELECT atom_id FROM atoms_meta WHERE atom_id IN ({marks})", ids
            ).fetchall()
            if existing:
                dupes = sorted(row["atom_id"] for row in existing)
                raise SchemaValidationError(f"atoms already indexed: {dupes}")
            self._insert_atoms(conn, atoms, source_path)
        return len(atoms)

    def seed_default_atoms(self, atoms_dir: Path | None = None) -> int:
        """Idempotently index every manifest-allowed atom file; return newly indexed count.

        Each file must pass the doc-manifest gate and the atom schema; failures are raised,
        never skipped. Atoms whose ``atom_id`` is already indexed are left untouched.
        """
        directory = self._root / "knowledge" / "atoms" if atoms_dir is None else atoms_dir
        if not directory.exists():
            return 0
        if not directory.is_dir():
            raise NotADirectoryError(f"atoms_dir is not a directory: {directory}")
        inserted = 0
        for file_path in _atom_files(directory):
            self._check_source_path(file_path)
            inserted += self._seed_new_atoms(load_atoms_from_yaml(file_path), file_path)
        return inserted

    def search(
        self,
        query: str,
        *,
        pool: str | None = None,
        limit: int = 10,
        public_only_for_wq: bool = False,
    ) -> list[dict[str, Any]]:
        if pool is not None and pool not in _VALID_POOLS:
            raise ValueError(f"invalid pool: {pool!r}")
        if limit <= 0:
            raise ValueError("limit must be positive")
        match = _sanitize_fts_query(query)
        if not match:
            return []
        sql = (
            "SELECT m.*, bm25(atoms_fts) AS score FROM atoms_fts"
            " JOIN atoms_meta m ON m.id = atoms_fts.rowid WHERE atoms_fts MATCH ?"
        )
        params: list[Any] = [match]
        if pool is not None:
            sql += " AND m.pool = ?"
            params.append(pool)
        if public_only_for_wq:
            sql += " AND m.pool = 'A' AND m.is_public_literature = 1"
        sql += " ORDER BY score, m.atom_id"
        results: list[dict[str, Any]] = []
        with closing(self._connect()) as conn:
            for row in conn.execute(sql, params):
                payload = json.loads(row["raw_payload_json"])
                evidence_scope = json.loads(row["evidence_scope_json"])
                if public_only_for_wq and (
                    _has_private_own_field(payload) or _has_private_own_field(evidence_scope)
                ):
                    continue
                results.append(
                    {
                        "atom_id": row["atom_id"],
                        "pool": row["pool"],
                        "name": row["name"],
                        "claim_type": row["claim_type"],
                        "source_locator": row["source_locator"],
                        "source_family": row["source_family"],
                        "evidence_scope": evidence_scope,
                        "transfer_status": row["transfer_status"],
                        "contradictory_evidence": json.loads(row["contradictory_evidence_json"]),
                        "is_public_literature": bool(row["is_public_literature"]),
                        "body_text": row["body_text"],
                        "suspect_reason": row["suspect_reason"],
                        "raw_payload": payload,
                        "score": float(row["score"]),
                        "data_only_untrusted": True,
                    }
                )
                if len(results) >= limit:
                    break
        return results

    def update_transfer_status_suspect(self, atom_ids: list[str], reason: str) -> None:
        if not reason.strip():
            raise SchemaValidationError("suspect reason must not be blank")
        if not atom_ids:
            raise SchemaValidationError("atom_ids must not be empty")
        unique = sorted(set(atom_ids))
        with closing(self._connect()) as conn, conn:
            marks = ",".join("?" for _ in unique)
            found = {
                row["atom_id"]
                for row in conn.execute(
                    f"SELECT atom_id FROM atoms_meta WHERE atom_id IN ({marks})", unique
                )
            }
            missing = [a for a in unique if a not in found]
            if missing:
                raise SchemaValidationError(f"unknown atom_ids: {missing}")
            conn.execute(
                f"UPDATE atoms_meta SET transfer_status = 'SUSPECT', suspect_reason = ?"
                f" WHERE atom_id IN ({marks})",
                [reason, *unique],
            )
