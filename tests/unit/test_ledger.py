"""T0_03: append-only SQLite ledger and cross-platform file lock (real SQLite, real locks)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import registry.ledger as ledger_module
from core.contracts import LedgerProtocol, SiloId, ZoneId
from core.exceptions import AppendOnlyViolationError, PolicyViolationError, ZoneAccessDeniedError
from core.file_lock import exclusive_file_lock
from core.schemas import LedgerEvent, WQManualSubmitRecord
from registry.ledger import (
    ALLOWED_TABLES,
    APPEND_ONLY_MESSAGE,
    APPEND_ONLY_TABLES,
    AppendOnlyLedger,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TS = "2026-01-02T03:04:05Z"

BUDGET_RESERVATIONS_CONTRACT = [
    ("seq_id", "INTEGER", 0, None, 1),
    ("reservation_id", "TEXT", 1, None, 0),
    ("request_id", "TEXT", 1, None, 0),
    ("campaign_id", "TEXT", 1, "'default'", 0),
    ("event_type", "TEXT", 1, None, 0),
    ("status", "TEXT", 1, None, 0),
    ("cpu_sec", "REAL", 1, "0.0", 0),
    ("wall_sec", "REAL", 1, "0.0", 0),
    ("rss_mb", "REAL", 1, "0.0", 0),
    ("cli_provider", "TEXT", 0, None, 0),
    ("calls", "INTEGER", 1, "0", 0),
    ("session_wall_sec", "REAL", 1, "0.0", 0),
    ("eda_cells", "INTEGER", 1, "0", 0),
    ("cohort_queries", "INTEGER", 1, "0", 0),
    ("wq_sim_slots", "INTEGER", 1, "0", 0),
    ("partial_commit_forbidden", "INTEGER", 1, "0", 0),
    ("cooldown_until_utc", "TEXT", 0, None, 0),
    ("created_at_utc", "TEXT", 1, None, 0),
    ("payload_json", "TEXT", 1, "'{}'", 0),
]

# Minimal valid rows for the append-only tables written through insert_record.
MINIMAL_RECORDS: dict[str, dict[str, Any]] = {
    "eda_requests": {"eda_request_id": "eda-1", "question_id": "q-1", "status": "COMPLETED"},
    "eda_queries": {"eda_query_id": "eda-1", "eda_request_id": "eda-1", "evaluated_cells": 1},
    "runs": {"run_id": "run-1", "attempt": 1, "spec_hash": "spec-1"},
    "trials": {"trial_id": "trial-1", "N_raw": 3, "N_unique": 2, "N_hypothesis": 1},
    "verdicts": {"verdict_id": "verdict-1", "execution_status": "VALID"},
    "scope_verdicts": {
        "hypothesis_version": "hyp-1@1",
        "scope_json": {"universe": "BTCUSDT", "horizon": "1d"},
        "outcome": "SUPPORTED",
        "verdict_id": "verdict-1",
    },
    "cohorts": {"cohort_id": "cohort-1", "evidence_scope_json": {"window": "OOS"}},
    "exposures": {"exposure_id": "exposure-1", "evidence_scope_json": {"window": "IS"}},
    "lessons": {
        "lesson_id": "lesson-1",
        "learning_kind": "MARKET",
        "lesson_type": "DATA_GAP",
        "hypothesis_version": "hyp-1@1",
        "scope_json": {"universe": "BTCUSDT"},
        "status": "ACTIVE",
    },
    "map_cells_history": {
        "silo": "CR",
        "mechanism_family": "carry",
        "data_category": "funding",
        "horizon_bucket": "1d",
        "representation": "TargetPositionPolicy",
        "label": "OPEN",
    },
    "budget_reservations": {
        "reservation_id": "res-1",
        "request_id": "req-1",
        "event_type": "RESERVE",
        "status": "RESERVED",
        "cpu_sec": 1.5,
    },
    "wq_checks": {
        "alpha_id": "alpha-1",
        "account": "pool-1",
        "source": "UNVERIFIED",
        "status": "CHECK_UNVERIFIED",
        "checked_at_utc": TS,
    },
    "prompt_jobs": {"job_id": "job-1", "zone": "ZONE_A"},
    "skill_proposals": {
        "proposal_id": "p1",
        "skill_name": "skills/common/eda_plan.md",
        "status": "PROPOSED",
    },
}


def _event(n: int, **overrides: Any) -> LedgerEvent:
    data: dict[str, Any] = {
        "event_id": f"evt-{n}",
        "event_type": "CARD_PROPOSED",
        "timestamp": TS,
        "actor": "researcher",
        "node_id": "node-1",
        "campaign_id": "campaign-1",
        "silo": SiloId.CR,
        "spec_hash": "spec-1",
        "policy_version": "policy-1",
        "visibility": "LOCAL",
        "idempotency_key": f"idem-{n}",
        "payload": {"n": n, "missing": None, "zero": 0},
    }
    data.update(overrides)
    return LedgerEvent(**data)


def _manual_submit(**overrides: Any) -> WQManualSubmitRecord:
    data: dict[str, Any] = {
        "alpha_id": "alpha-1",
        "account": "research_consultant",
        "submission_method": "MANUAL",
        "recorded_by": "HUMAN",
        "submission_verification": "USER_REPORTED",
        "recorded_at": TS,
    }
    data.update(overrides)
    return WQManualSubmitRecord(**data)


def _count(db_path: Path, table: str) -> int:
    with sqlite3.connect(db_path) as conn:
        return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def _raw(db_path: Path) -> sqlite3.Connection:
    """A plain connection that bypasses the ledger (no lock, no recursive_triggers)."""
    return sqlite3.connect(db_path, isolation_level=None)


@pytest.fixture
def ledger(tmp_path: Path) -> AppendOnlyLedger:
    instance = AppendOnlyLedger(tmp_path / "zone_a_ledger.sqlite", ZoneId.ZONE_A)
    instance.initialize()
    return instance


@pytest.fixture
def populated(ledger: AppendOnlyLedger) -> Iterator[AppendOnlyLedger]:
    ledger.append_event(_event(1))
    ledger.append_wq_manual_submit(_manual_submit())
    for table, record in MINIMAL_RECORDS.items():
        ledger.insert_record(table, record)
    yield ledger


# --------------------------------------------------------------------------- §7.1 schema
def test_schema_initializes_all_tables_and_views(ledger: AppendOnlyLedger) -> None:
    ledger.initialize()  # idempotent re-run
    with sqlite3.connect(ledger.db_path) as conn:
        objects = {
            (row[0], row[1])
            for row in conn.execute(
                "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            )
        }
        tables = {name for kind, name in objects if kind == "table"}
        triggers = {name for kind, name in objects if kind == "trigger"}
        assert ALLOWED_TABLES <= tables
        assert {"schema_migrations", "ledger_identity", "record_idempotency"} <= tables
        assert len(ALLOWED_TABLES) == 25
        assert ("view", "process_stats_view") in objects
        for table in APPEND_ONLY_TABLES:
            assert f"trg_{table}_no_update" in triggers
            assert f"trg_{table}_no_delete" in triggers
            assert f"trg_{table}_no_replace" in triggers
        assert conn.execute("SELECT version, name FROM schema_migrations").fetchall() == [
            (1, "001_init"),
            (2, "002_skill_proposals_append_only"),
            (3, "003_eda_append_only"),
            (4, "004_cohorts_append_only"),
        ]
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("SELECT zone FROM ledger_identity").fetchall() == [("ZONE_A",)]
        budget = [
            (r[1], r[2], r[3], r[4], r[5])
            for r in conn.execute("PRAGMA table_info(budget_reservations)")
        ]
        assert budget == BUDGET_RESERVATIONS_CONTRACT
        view_columns = [r[1] for r in conn.execute("PRAGMA table_info(process_stats_view)")]
    assert view_columns[:6] == [
        "campaign_id",
        "route",
        "operator",
        "model_manifest",
        "skill_version",
        "context_mode",
    ]
    assert len(APPEND_ONLY_TABLES) == 16


def test_v1_ledger_upgrades_to_skill_proposal_triggers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = AppendOnlyLedger(tmp_path / "zone_a_ledger.sqlite", ZoneId.ZONE_A)
    with monkeypatch.context() as patch:
        patch.setattr(ledger_module, "MIGRATIONS", ((1, "001_init", ledger_module.MIGRATION_PATH),))
        patch.setattr(ledger_module, "SCHEMA_VERSION", 1)
        ledger.initialize()
        ledger.insert_record("skill_proposals", MINIMAL_RECORDS["skill_proposals"])
    ledger.initialize()
    with closing(_raw(ledger.db_path)) as conn:
        assert conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall() == [(version,) for version in range(1, ledger_module.SCHEMA_VERSION + 1)]
        triggers = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'skill_proposals'"
        )
        assert {row[0] for row in triggers} == {
            f"trg_skill_proposals_no_{action}" for action in ("update", "delete", "replace")
        }
        for statement in (
            "UPDATE skill_proposals SET status = 'APPROVED'",
            "DELETE FROM skill_proposals",
            "INSERT OR REPLACE INTO skill_proposals SELECT * FROM skill_proposals",
        ):
            with pytest.raises(sqlite3.DatabaseError, match=APPEND_ONLY_MESSAGE):
                conn.execute(statement)
    assert _count(ledger.db_path, "skill_proposals") == 1


def _dump(db_path: Path) -> list[str]:
    """Every schema object and every row of a ledger file."""
    with closing(_raw(db_path)) as conn:
        return list(conn.iterdump())


# What LocalCohortManager ran on every ledger it opened before migration 004.
_FORMER_COHORT_GUARDS = tuple(
    f"CREATE TRIGGER IF NOT EXISTS {head} BEGIN SELECT RAISE(ABORT, '{APPEND_ONLY_MESSAGE}'); END"
    for head in (
        "trg_cohorts_no_update BEFORE UPDATE ON cohorts",
        "trg_cohorts_no_delete BEFORE DELETE ON cohorts",
        (
            "trg_cohorts_no_replace BEFORE INSERT ON cohorts WHEN EXISTS (SELECT 1 FROM cohorts "
            "WHERE seq_id = NEW.seq_id OR cohort_id = NEW.cohort_id)"
        ),
    )
)


@pytest.mark.parametrize("former_guards", [(), _FORMER_COHORT_GUARDS], ids=["bare", "guarded"])
@pytest.mark.parametrize("zone", [ZoneId.ZONE_A, ZoneId.ZONE_C])
def test_v2_ledger_with_rows_upgrades_without_loss_and_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zone: ZoneId, former_guards: tuple[str, ...]
) -> None:
    ledger = AppendOnlyLedger(tmp_path / "ledger.sqlite", zone)
    with monkeypatch.context() as patch:
        patch.setattr(ledger_module, "MIGRATIONS", ledger_module.MIGRATIONS[:2])
        patch.setattr(ledger_module, "SCHEMA_VERSION", 2)
        ledger.initialize()
        ledger.append_event(_event(1))
        ledger.append_wq_manual_submit(_manual_submit())
        for table, record in MINIMAL_RECORDS.items():
            row = {**record, "zone": zone.value} if "zone" in record else record
            ledger.insert_record(table, row, idempotency_key=f"key-{table}")
    with closing(_raw(ledger.db_path)) as conn:
        for statement in former_guards:
            conn.execute(statement)
    before = _dump(ledger.db_path)

    ledger.initialize()
    upgraded = _dump(ledger.db_path)
    assert set(before) <= set(upgraded)
    added = [line for line in upgraded if line not in before]
    assert added and all(
        line.startswith(("CREATE TRIGGER", 'INSERT INTO "schema_migrations"')) for line in added
    )
    ledger.initialize()
    AppendOnlyLedger(ledger.db_path, zone).initialize()
    assert _dump(ledger.db_path) == upgraded

    # The old rows are protected, new ones are still accepted, and a retry is recognised.
    with closing(_raw(ledger.db_path)) as conn:
        for table in APPEND_ONLY_TABLES:
            with pytest.raises(sqlite3.DatabaseError, match=APPEND_ONLY_MESSAGE):
                conn.execute(f'DELETE FROM "{table}"')
    for table in ("eda_requests", "eda_queries"):
        record = MINIMAL_RECORDS[table]
        assert ledger.insert_record(table, record, idempotency_key=f"key-{table}") == 1
        assert ledger.insert_record(table, record) == 2


def test_newer_schema_version_refused(ledger: AppendOnlyLedger) -> None:
    newer = ledger_module.SCHEMA_VERSION + 1
    with closing(_raw(ledger.db_path)) as conn:
        conn.execute("INSERT INTO schema_migrations VALUES (?, ?, ?)", (newer, "future", TS))
    with pytest.raises(
        RuntimeError, match=f"ledger schema version {newer} is newer than this build"
    ):
        ledger.initialize()
    with pytest.raises(RuntimeError, match="not initialized"):
        ledger.query_events()


def test_uninitialized_ledger_refuses_io(tmp_path: Path) -> None:
    fresh = AppendOnlyLedger(tmp_path / "zone_a_ledger.sqlite", ZoneId.ZONE_A)
    with pytest.raises(RuntimeError, match="not initialized"):
        fresh.append_event(_event(1))
    with pytest.raises(RuntimeError, match="not initialized"):
        fresh.query_events()
    assert not (tmp_path / "zone_a_ledger.sqlite").exists()


def test_ledger_conforms_to_ledger_protocol(ledger: AppendOnlyLedger) -> None:
    protocol_view: LedgerProtocol = ledger
    assert protocol_view.append_event(_event(1)) == "evt-1"
    rows = protocol_view.query_events(table="events", filters={"event_id": "evt-1"})
    assert [r["event_id"] for r in rows] == ["evt-1"]


# --------------------------------------------------------------------------- §7.2 triggers
@pytest.mark.parametrize("table", sorted(APPEND_ONLY_TABLES))
def test_append_only_triggers_block_update_and_delete(
    populated: AppendOnlyLedger, table: str
) -> None:
    db = populated.db_path
    before = _count(db, table)
    assert before == 1
    conn = _raw(db)
    try:
        with pytest.raises(sqlite3.DatabaseError, match=APPEND_ONLY_MESSAGE):
            conn.execute(f'UPDATE "{table}" SET created_at_utc = ?', ("tampered",))
        with pytest.raises(sqlite3.DatabaseError, match=APPEND_ONLY_MESSAGE):
            conn.execute(f'DELETE FROM "{table}"')
        # INSERT OR REPLACE would delete the old row without firing the delete trigger.
        with pytest.raises(sqlite3.DatabaseError, match=APPEND_ONLY_MESSAGE):
            conn.execute(f'INSERT OR REPLACE INTO "{table}" SELECT * FROM "{table}"')
        stamps = conn.execute(f'SELECT created_at_utc FROM "{table}"').fetchall()
    finally:
        conn.close()
    assert _count(db, table) == before
    assert stamps != [("tampered",)]


@pytest.mark.parametrize("table", ["schema_migrations", "ledger_identity", "record_idempotency"])
def test_bookkeeping_tables_are_append_only(ledger: AppendOnlyLedger, table: str) -> None:
    ledger.insert_record("runs", MINIMAL_RECORDS["runs"], idempotency_key="k-1")
    before = _count(ledger.db_path, table)
    conn = _raw(ledger.db_path)
    try:
        with pytest.raises(sqlite3.DatabaseError, match=APPEND_ONLY_MESSAGE):
            conn.execute(f'DELETE FROM "{table}"')
        with pytest.raises(sqlite3.DatabaseError, match=APPEND_ONLY_MESSAGE):
            conn.execute(f'INSERT OR REPLACE INTO "{table}" SELECT * FROM "{table}"')
    finally:
        conn.close()
    assert _count(ledger.db_path, table) == before


def test_ledger_duplicate_append_only_key_raises_domain_error(ledger: AppendOnlyLedger) -> None:
    ledger.insert_record("runs", MINIMAL_RECORDS["runs"])
    with pytest.raises(AppendOnlyViolationError, match=APPEND_ONLY_MESSAGE):
        ledger.insert_record("runs", {**MINIMAL_RECORDS["runs"], "spec_hash": "spec-2"})
    with pytest.raises(AppendOnlyViolationError, match=APPEND_ONLY_MESSAGE):
        ledger.append_event(_event(1, event_id="evt-1"))
        ledger.append_event(_event(2, event_id="evt-1"))
    assert _count(ledger.db_path, "runs") == 1
    assert _count(ledger.db_path, "events") == 1


def test_cards_identity_frozen_but_lifecycle_can_advance(ledger: AppendOnlyLedger) -> None:
    ledger.insert_record(
        "cards",
        {
            "card_id": "card-1",
            "version": 1,
            "root_id": "root-1",
            "campaign_id": "campaign-1",
            "lifecycle_state": "PROPOSED",
            "spec_hash": "spec-1",
        },
    )
    conn = _raw(ledger.db_path)
    try:
        conn.execute("UPDATE cards SET lifecycle_state = 'TRIAGED' WHERE card_id = 'card-1'")
        for statement in (
            "UPDATE cards SET version = 2",
            "UPDATE cards SET root_id = 'root-2'",
            "UPDATE cards SET is_refinement = 1",
            "DELETE FROM cards",
        ):
            with pytest.raises(sqlite3.DatabaseError, match=APPEND_ONLY_MESSAGE):
                conn.execute(statement)
    finally:
        conn.close()
    rows = ledger.query_events(table="cards")
    assert [(r["lifecycle_state"], r["version"]) for r in rows] == [("TRIAGED", 1)]


# --------------------------------------------------------------------------- §7.3 idempotency
def test_idempotent_append_event_ignores_duplicate_key(ledger: AppendOnlyLedger) -> None:
    first = ledger.append_event(_event(1))
    again = ledger.append_event(_event(1))
    # A retry may mint a new event_id/timestamp/attempt; the key still maps to the original.
    retry = ledger.append_event(_event(1, event_id="evt-retry", attempt=2, timestamp=TS))
    assert first == again == retry == "evt-1"
    assert _count(ledger.db_path, "events") == 1
    with pytest.raises(AppendOnlyViolationError, match="idempotency_key"):
        ledger.append_event(_event(1, payload={"n": 99}))
    assert _count(ledger.db_path, "events") == 1


def test_idempotent_insert_record(ledger: AppendOnlyLedger) -> None:
    record = MINIMAL_RECORDS["budget_reservations"]
    first = ledger.insert_record("budget_reservations", record, idempotency_key="reserve-1")
    second = ledger.insert_record("budget_reservations", record, idempotency_key="reserve-1")
    assert first == second
    assert _count(ledger.db_path, "budget_reservations") == 1
    with pytest.raises(AppendOnlyViolationError, match="reserve-1"):
        ledger.insert_record(
            "budget_reservations", {**record, "cpu_sec": 9.0}, idempotency_key="reserve-1"
        )
    other = ledger.insert_record("budget_reservations", record, idempotency_key="reserve-2")
    assert other == first + 1
    assert _count(ledger.db_path, "budget_reservations") == 2
    with pytest.raises(ValueError, match="idempotency_key"):
        ledger.insert_record("budget_reservations", record, idempotency_key="  ")


def test_event_round_trip_preserves_null_vs_zero(ledger: AppendOnlyLedger) -> None:
    ledger.append_event(_event(1, causation_id=None, correlation_id="corr-1"))
    (row,) = ledger.query_events(filters={"event_id": "evt-1"})
    assert row["causation_id"] is None
    assert row["correlation_id"] == "corr-1"
    assert row["zone"] == "ZONE_A"
    assert row["payload_json"] == '{"missing":null,"n":1,"zero":0}'
    restored = LedgerEvent.model_validate_json(row["event_json"])
    assert restored == _event(1, causation_id=None, correlation_id="corr-1")
    assert '"causation_id":null' in row["event_json"]

    ledger.insert_record("runs", {"run_id": "r-null", "attempt": 1, "spec_hash": "s", "seed": None})
    ledger.insert_record("runs", {"run_id": "r-zero", "attempt": 1, "spec_hash": "s", "seed": 0})
    assert [r["run_id"] for r in ledger.query_events(table="runs", filters={"seed": None})] == [
        "r-null"
    ]
    assert [r["run_id"] for r in ledger.query_events(table="runs", filters={"seed": 0})] == [
        "r-zero"
    ]


def test_corrections_are_new_rows_referencing_superseded_event(ledger: AppendOnlyLedger) -> None:
    ledger.append_event(_event(1))
    ledger.append_event(_event(2, payload={"supersedes_event_id": "evt-1", "fixed": True}))
    rows = ledger.query_events()
    assert [(r["event_id"], r["supersedes_event_id"], r["seq_id"]) for r in rows] == [
        ("evt-1", None, 1),
        ("evt-2", "evt-1", 2),
    ]
    with pytest.raises(ValueError, match="does not exist"):
        ledger.append_event(_event(3, payload={"supersedes_event_id": "evt-missing"}))
    assert _count(ledger.db_path, "events") == 2


def test_append_event_revalidates_unvalidated_models(ledger: AppendOnlyLedger) -> None:
    forged = LedgerEvent.model_construct(**{**_event(1).model_dump(), "event_id": "  "})
    with pytest.raises(ValidationError):
        ledger.append_event(forged)
    with pytest.raises(TypeError):
        ledger.append_event({"event_id": "evt-1"})  # type: ignore[arg-type]
    assert _count(ledger.db_path, "events") == 0


# --------------------------------------------------------------------------- §7.4 concurrency
def test_concurrent_thread_writes_with_file_lock(ledger: AppendOnlyLedger) -> None:
    second = AppendOnlyLedger(ledger.db_path, ZoneId.ZONE_A)
    second.initialize()
    workers = 50
    barrier = threading.Barrier(workers)

    def write(n: int) -> str:
        barrier.wait(timeout=30)
        return (ledger if n % 2 else second).append_event(_event(n))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(write, n) for n in range(workers)]
        # result() re-raises any lock timeout or SQLite error from the worker thread.
        results = [future.result(timeout=120) for future in futures]
    assert sorted(results) == sorted(f"evt-{n}" for n in range(workers))
    rows = ledger.query_events(limit=1000)
    assert len(rows) == workers
    assert [r["seq_id"] for r in rows] == list(range(1, workers + 1))


def test_file_lock_serializes_threads(tmp_path: Path) -> None:
    lock_path = tmp_path / "serial.lock"
    active = 0
    peak = 0
    guard = threading.Lock()

    def critical() -> None:
        nonlocal active, peak
        for _ in range(5):
            with exclusive_file_lock(lock_path, timeout_sec=30, poll_interval=0.001):
                with guard:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.002)
                with guard:
                    active -= 1

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(critical) for _ in range(8)]
        for future in futures:
            future.result(timeout=120)
    assert peak == 1
    assert lock_path.stat().st_size == 1


def test_file_lock_times_out_while_held(tmp_path: Path) -> None:
    lock_path = tmp_path / "held.lock"
    with exclusive_file_lock(lock_path):
        started = time.monotonic()
        with (
            pytest.raises(TimeoutError, match="held.lock"),
            exclusive_file_lock(lock_path, timeout_sec=0.2, poll_interval=0.01),
        ):
            pytest.fail("second handle acquired a held lock")
        assert time.monotonic() - started >= 0.2
    with exclusive_file_lock(lock_path, timeout_sec=0):
        pass


def test_file_lock_excludes_other_process(tmp_path: Path) -> None:
    lock_path = tmp_path / "process.lock"
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from core.file_lock import exclusive_file_lock\n"
        "with exclusive_file_lock(Path(sys.argv[1])):\n"
        "    print('LOCKED', flush=True)\n"
        "    sys.stdin.readline()\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(lock_path)],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONUTF8": "1"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert child.stdin is not None and child.stdout is not None
    try:
        assert child.stdout.readline().strip() == "LOCKED"
        with (
            pytest.raises(TimeoutError),
            exclusive_file_lock(lock_path, timeout_sec=0.3, poll_interval=0.01),
        ):
            pytest.fail("acquired a lock held by another process")
        child.stdin.write("\n")
        child.stdin.flush()
        assert child.wait(timeout=30) == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=30)
    with exclusive_file_lock(lock_path, timeout_sec=5):
        pass


def test_writer_lock_is_sidecar_and_does_not_block_readers(ledger: AppendOnlyLedger) -> None:
    ledger.append_event(_event(1))
    assert ledger.lock_path == ledger.db_path.with_suffix(".lock")
    assert ledger.lock_path != ledger.db_path
    writer = AppendOnlyLedger(ledger.db_path, ZoneId.ZONE_A, lock_timeout_sec=0.2)
    writer.initialize()
    with exclusive_file_lock(ledger.lock_path):
        # The SQLite file itself is never byte-range locked, so reads proceed.
        assert [r["event_id"] for r in ledger.query_events()] == ["evt-1"]
        with sqlite3.connect(ledger.db_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        # Writers, in contrast, wait for the sidecar lock and time out.
        with pytest.raises(TimeoutError):
            writer.append_event(_event(2))
        with pytest.raises(TimeoutError):
            writer.initialize()
    assert [r["event_id"] for r in ledger.query_events()] == ["evt-1"]
    assert ledger.lock_path.stat().st_size == 1


@pytest.mark.parametrize(
    ("timeout_sec", "poll_interval"),
    [(-1.0, 0.05), (1.0, 0.0), (float("nan"), 0.05), (1.0, float("inf"))],
)
def test_file_lock_rejects_invalid_timing(
    tmp_path: Path, timeout_sec: float, poll_interval: float
) -> None:
    with (
        pytest.raises(ValueError),
        exclusive_file_lock(tmp_path / "x.lock", timeout_sec, poll_interval),
    ):
        pass


# --------------------------------------------------------------------------- §7.5 whitelists
def test_sql_injection_table_name_rejected(ledger: AppendOnlyLedger) -> None:
    for table in ("events; DROP TABLE events", "sqlite_master", "unknown_table", "Events", ""):
        with pytest.raises(ValueError, match="not an allowed ledger table"):
            ledger.insert_record(table, {"run_id": "x"})
        with pytest.raises(ValueError, match="not an allowed ledger table"):
            ledger.query_events(table=table)
    # events / wq_submission_history accept validated models only.
    for table in ("events", "wq_submission_history"):
        with pytest.raises(ValueError, match="not an allowed ledger table"):
            ledger.insert_record(table, {"alpha_id": "a"})
    with pytest.raises(ValueError, match="unknown column"):
        ledger.insert_record("runs", {"run_id": "r", "attempt": 1, "spec_hash": "s", "x; --": 1})
    with pytest.raises(ValueError, match="unknown column"):
        ledger.query_events(filters={"event_id = '' OR 1=1 --": 1})
    with pytest.raises(ValueError, match="assigned by the ledger"):
        ledger.insert_record("runs", {"seq_id": 7, "run_id": "r", "attempt": 1, "spec_hash": "s"})
    with pytest.raises(ValueError, match="JSON"):
        ledger.insert_record("runs", {"run_id": "r", "attempt": 1, "spec_hash": {"a": 1}})
    with pytest.raises(ValueError, match="finite"):
        ledger.insert_record(
            "budget_reservations",
            {**MINIMAL_RECORDS["budget_reservations"], "cpu_sec": float("nan")},
        )
    with pytest.raises(ValueError, match="limit"):
        ledger.query_events(limit=0)
    assert {"events", "runs"} <= {
        row[0] for row in sqlite3.connect(ledger.db_path).execute("SELECT name FROM sqlite_master")
    }
    assert _count(ledger.db_path, "runs") == 0


# --------------------------------------------------------------------------- §7.6 paths/zones
@pytest.mark.parametrize(
    "raw_path",
    [
        r"\\fileserver\research\zone_a_ledger.sqlite",
        "//fileserver/research/zone_a_ledger.sqlite",
        r"\\?\UNC\fileserver\research\zone_a_ledger.sqlite",
        r"G:\My Drive\research\zone_a_ledger.sqlite",
        r"G:\내 드라이브\research\zone_a_ledger.sqlite",
        "gdrive:research/zone_a_ledger.sqlite",
        "file:///C:/research/zone_a_ledger.sqlite",
    ],
)
def test_remote_drive_path_rejected_for_sqlite(raw_path: str) -> None:
    with pytest.raises(PolicyViolationError):
        AppendOnlyLedger(Path(raw_path), ZoneId.ZONE_A)


@pytest.mark.parametrize(
    "folder",
    ["Google Drive", "GoogleDrive", "OneDrive - Org", "Dropbox", "SharePoint", "iCloudDrive"],
)
def test_sync_folder_rejected_for_sqlite(tmp_path: Path, folder: str) -> None:
    target = tmp_path / folder
    target.mkdir()
    with pytest.raises(PolicyViolationError):
        AppendOnlyLedger(target / "zone_a_ledger.sqlite", ZoneId.ZONE_A)
    assert list(target.iterdir()) == []


def test_zone_mismatch_in_path_rejected(tmp_path: Path) -> None:
    other_dir = tmp_path / "zone_b"
    other_dir.mkdir()
    with pytest.raises(ZoneAccessDeniedError, match="zone_mismatch"):
        AppendOnlyLedger(other_dir / "zone_a_ledger.sqlite", ZoneId.ZONE_A)
    with pytest.raises(ZoneAccessDeniedError, match="zone_mismatch"):
        AppendOnlyLedger(tmp_path / "zone_c_ledger.sqlite", ZoneId.ZONE_A)
    with pytest.raises(ZoneAccessDeniedError, match="zone_mismatch"):
        AppendOnlyLedger(tmp_path / "Zone-A" / "zone_b_ledger.sqlite", ZoneId.ZONE_A)
    own = AppendOnlyLedger(other_dir / "zone_b_ledger.sqlite", ZoneId.ZONE_B)
    own.initialize()
    assert own.query_events(table="process_stats_view") == []


def test_reopening_ledger_under_other_zone_rejected(tmp_path: Path) -> None:
    db = tmp_path / "researcher_ledger.sqlite"
    first = AppendOnlyLedger(db, ZoneId.ZONE_A)
    first.initialize()
    first.append_event(_event(1))
    with pytest.raises(ZoneAccessDeniedError, match="zone_mismatch"):
        AppendOnlyLedger(db, ZoneId.ZONE_C).initialize()
    reopened = AppendOnlyLedger(db, ZoneId.ZONE_A)
    reopened.initialize()
    assert [r["event_id"] for r in reopened.query_events()] == ["evt-1"]


def test_constructor_rejects_bad_arguments(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        AppendOnlyLedger(tmp_path / "zone_a_ledger.sqlite", "ZONE_A")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        AppendOnlyLedger(str(tmp_path / "zone_a_ledger.sqlite"), ZoneId.ZONE_A)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must end with"):
        AppendOnlyLedger(tmp_path / "zone_a_ledger.lock", ZoneId.ZONE_A)
    with pytest.raises(FileNotFoundError):
        AppendOnlyLedger(tmp_path / "missing" / "zone_a_ledger.sqlite", ZoneId.ZONE_A).initialize()


# --------------------------------------------------------------------------- WQ (UD-04)
def test_append_wq_manual_submit_records_human_history(ledger: AppendOnlyLedger) -> None:
    submission_id = ledger.append_wq_manual_submit(_manual_submit())
    assert submission_id.startswith("wqsub_")
    assert ledger.append_wq_manual_submit(_manual_submit()) == submission_id
    (row,) = ledger.query_events(table="wq_submission_history")
    assert row["submission_id"] == submission_id
    assert (row["submission_status"], row["submission_method"], row["recorded_by"]) == (
        "SUBMITTED",
        "MANUAL",
        "HUMAN",
    )
    second = ledger.append_wq_manual_submit(_manual_submit(alpha_id="alpha-2", account=None))
    assert second != submission_id
    rows = ledger.query_events(table="wq_submission_history", filters={"account": None})
    assert [r["alpha_id"] for r in rows] == ["alpha-2"]


def test_wq_manual_submit_rejects_automated_records(ledger: AppendOnlyLedger) -> None:
    forged = WQManualSubmitRecord.model_construct(
        **{**_manual_submit().model_dump(), "submission_method": "AUTOMATED"}
    )
    with pytest.raises(ValidationError):
        ledger.append_wq_manual_submit(forged)
    conn = _raw(ledger.db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO wq_submission_history (submission_id, alpha_id, submission_status, "
                "submission_method, recorded_by, submission_verification, schema_version, "
                "record_json, created_at_utc) VALUES ('s', 'a', 'SUBMITTED', 'API', 'LLM', "
                "'USER_REPORTED', '1.0', '{}', 'now')"
            )
    finally:
        conn.close()
    assert _count(ledger.db_path, "wq_submission_history") == 0


def test_wq_checks_never_record_unofficial_submittable(ledger: AppendOnlyLedger) -> None:
    official: dict[str, Any] = {
        "alpha_id": "alpha-1",
        "account": "consultant-1",
        "account_role": "research_consultant",
        "source": "OFFICIAL",
        "status": "SUBMITTABLE",
        "checks_json": {"LOW_SHARPE": "PASS", "SELF_CORRELATION": "PASS"},
        "required_checks_json": ["LOW_SHARPE", "SELF_CORRELATION"],
        "checked_at_utc": TS,
    }
    ledger.insert_record("wq_checks", official)
    ledger.insert_record("wq_checks", {**official, "status": "SUBMISSION_CHECKED"})
    without_role = {k: v for k, v in official.items() if k != "account_role"}
    rejected: list[dict[str, Any]] = [
        {"checks_json": {"LOW_SHARPE": "PASS", "SELF_CORRELATION": "PENDING"}},
        {"checks_json": {"LOW_SHARPE": "PASS", "SELF_CORRELATION": "ERROR"}},
        {"checks_json": {"LOW_SHARPE": "PASS"}},
        {"checks_json": {"LOW_SHARPE": "PASS", "SELF_CORRELATION": None}},
        {"checks_json": {"LOW_SHARPE": "PASS", "SELF_CORRELATION": "PASS", " ": "PASS"}},
        {"required_checks_json": []},
        {"required_checks_json": [None]},
        {"required_checks_json": ["LOW_SHARPE", " "]},
        {"required_checks_json": ["LOW_SHARPE", "\t"]},
        {"source": "FALLBACK"},
        {"account_role": "pool"},
        {"account_role": None},
        {"account_role": None, "status": "SUBMISSION_CHECKED"},
        {"required_checks_json": [" "], "status": "SUBMISSION_CHECKED"},
    ]
    for override in rejected:
        with pytest.raises(ValueError):
            ledger.insert_record("wq_checks", {**official, **override})
    for status in ("SUBMITTABLE", "SUBMISSION_CHECKED"):
        with pytest.raises(ValueError):
            ledger.insert_record("wq_checks", {**without_role, "status": status})
    assert _count(ledger.db_path, "wq_checks") == 2


def _raw_wq_check(conn: sqlite3.Connection, **overrides: Any) -> None:
    row: dict[str, Any] = {
        "alpha_id": "alpha-raw",
        "account": "consultant-1",
        "account_role": "research_consultant",
        "source": "OFFICIAL",
        "status": "SUBMITTABLE",
        "checks_json": '{"A":"PASS"}',
        "required_checks_json": '["A"]',
        "checked_at_utc": TS,
        "created_at_utc": TS,
    }
    row.update(overrides)
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT INTO wq_checks ({columns}) VALUES ({marks})", list(row.values()))


@pytest.mark.parametrize(
    "overrides",
    [
        {"account_role": None},
        {"account_role": None, "status": "SUBMISSION_CHECKED"},
        {"account_role": "pool", "status": "SUBMISSION_CHECKED"},
        {"source": "FALLBACK"},
        {"required_checks_json": "[null]"},
        {"required_checks_json": '[" "]'},
        {"required_checks_json": '["\\t"]'},  # JSON-escaped tab
        {"required_checks_json": "[1]"},
        {"required_checks_json": "[]"},
        {"required_checks_json": '[" "]', "status": "SUBMISSION_CHECKED"},
        {"checks_json": '{"A":"PASS"," ":"PASS"}'},
        {"checks_json": '{"A":null}'},
        {"checks_json": '{"A":"MAYBE"}'},
        {"checks_json": '{"A":"PENDING"}'},
        {"checks_json": '{"A":"PASS"}', "required_checks_json": '["A","B"]'},
        {"checks_json": "{}"},
        {"checks_json": r'{"A":"PASS\u0000ERROR"}'},
        {"required_checks_json": r'["A\u0000B"]'},
        {"checks_json": r'{"A\u0000B":"PASS"}'},
    ],
)
def test_wq_checks_schema_rejects_direct_sql_bypass(
    ledger: AppendOnlyLedger, overrides: dict[str, Any]
) -> None:
    conn = _raw(ledger.db_path)
    try:
        _raw_wq_check(conn)  # positive control: an all-PASS official row is accepted
        with pytest.raises(sqlite3.IntegrityError):
            _raw_wq_check(conn, **overrides)
    finally:
        conn.close()
    assert _count(ledger.db_path, "wq_checks") == 1


@pytest.mark.parametrize(
    "overrides",
    [{"checks_json": '{"A":"PASS"}\0'}, {"required_checks_json": '["A"]\0'}],
)
def test_wq_checks_schema_rejects_raw_nul(
    ledger: AppendOnlyLedger, overrides: dict[str, str]
) -> None:
    with (
        closing(_raw(ledger.db_path)) as conn,
        pytest.raises(sqlite3.IntegrityError, match="wq_check_nul_forbidden"),
    ):
        _raw_wq_check(conn, **overrides)
    assert _count(ledger.db_path, "wq_checks") == 0


@pytest.mark.parametrize("via_sql", [False, True], ids=["ledger", "sql"])
def test_submission_checked_accepts_empty_required_checks(
    ledger: AppendOnlyLedger, via_sql: bool
) -> None:
    if via_sql:
        with closing(_raw(ledger.db_path)) as conn:
            _raw_wq_check(conn, status="SUBMISSION_CHECKED", required_checks_json="[]")
    else:
        ledger.insert_record(
            "wq_checks",
            {
                "alpha_id": "alpha-api",
                "account": "consultant-1",
                "account_role": "research_consultant",
                "source": "OFFICIAL",
                "status": "SUBMISSION_CHECKED",
                "checks_json": {"A": "PASS"},
                "required_checks_json": [],
                "checked_at_utc": TS,
            },
        )
    rows = ledger.query_events(table="wq_checks")
    assert [(row["status"], row["required_checks_json"]) for row in rows] == [
        ("SUBMISSION_CHECKED", "[]")
    ]


# --------------------------------------------------------------------------- domain rules
def test_verdict_rules_enforced_in_schema(ledger: AppendOnlyLedger) -> None:
    base = {"execution_status": "VALID", "evidence_status": "INCONCLUSIVE", "decision": "REJECT"}
    with pytest.raises(ValueError):
        ledger.insert_record("verdicts", {**base, "verdict_id": "v-1"})
    ledger.insert_record(
        "verdicts",
        {**base, "verdict_id": "v-2", "failure_tags_json": ["ECONOMIC_THRESHOLD_NOT_MET"]},
    )
    refuted = {"execution_status": "VALID", "evidence_status": "REFUTED_IN_SCOPE"}
    with pytest.raises(ValueError):
        ledger.insert_record("verdicts", {**refuted, "verdict_id": "v-3"})
    ledger.insert_record("verdicts", {**refuted, "verdict_id": "v-4", "refutation_ci_upper": -0.1})
    ledger.insert_record("verdicts", {**refuted, "verdict_id": "v-5", "refutation_ci_upper": 0})
    ledger.insert_record(
        "verdicts", {**refuted, "verdict_id": "v-6", "refutation_evidence_ref": "report#7"}
    )
    with pytest.raises(sqlite3.IntegrityError):
        ledger.insert_record(
            "trials", {"trial_id": "t", "N_raw": 1, "N_unique": 2, "N_hypothesis": 1}
        )
    assert [r["verdict_id"] for r in ledger.query_events(table="verdicts")] == [
        "v-2",
        "v-4",
        "v-5",
        "v-6",
    ]


@pytest.mark.parametrize(
    "overrides",
    [
        {
            "evidence_status": "INCONCLUSIVE",
            "decision": "REJECT",
            "failure_tags_json": [{"INSUFFICIENT_EVIDENCE": False}],
        },
        {
            "evidence_status": "INCONCLUSIVE",
            "decision": "REJECT",
            "failure_tags_json": ["NOT_INSUFFICIENT_EVIDENCE"],
        },
        {
            "evidence_status": "INCONCLUSIVE",
            "decision": "REJECT",
            "failure_tags_json": [["INSUFFICIENT_EVIDENCE"]],
        },
        {"evidence_status": "REFUTED_IN_SCOPE", "refutation_ci_upper": "unknown"},
        {"evidence_status": "REFUTED_IN_SCOPE", "refutation_ci_upper": False},
        {"evidence_status": "REFUTED_IN_SCOPE", "refutation_ci_upper": float("inf")},
        {"evidence_status": "REFUTED_IN_SCOPE", "refutation_evidence_ref": "\t"},
        {"evidence_status": "REFUTED_IN_SCOPE", "refutation_evidence_ref": "\u3000 \n"},
    ],
)
def test_verdict_malformed_evidence_rejected(
    ledger: AppendOnlyLedger, overrides: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        ledger.insert_record(
            "verdicts", {"verdict_id": "v-bad", "execution_status": "VALID", **overrides}
        )
    assert _count(ledger.db_path, "verdicts") == 0


@pytest.mark.parametrize(
    ("evidence_status", "decision", "tags", "ci_upper", "evidence_ref"),
    [
        ("INCONCLUSIVE", "REJECT", '[{"INSUFFICIENT_EVIDENCE":false}]', None, None),
        ("INCONCLUSIVE", "REJECT", '["NOT_INSUFFICIENT_EVIDENCE"]', None, None),
        ("INCONCLUSIVE", "REJECT", '"INSUFFICIENT_EVIDENCE"', None, None),
        ("INCONCLUSIVE", "REJECT", "[null]", None, None),
        ("INCONCLUSIVE", "REJECT", r'["INSUFFICIENT_EVIDENCE\u0000OTHER"]', None, None),
        ("INCONCLUSIVE", "REJECT", r'["ECONOMIC_THRESHOLD_NOT_MET\u0000OTHER"]', None, None),
        ("INCONCLUSIVE", "REJECT", '["INSUFFICIENT_EVIDENCE"]\0', None, None),
        ("REFUTED_IN_SCOPE", None, "[]", "unknown", None),
        ("REFUTED_IN_SCOPE", None, "[]", 9e999, None),
        ("REFUTED_IN_SCOPE", None, "[]", None, "\t"),
        ("REFUTED_IN_SCOPE", None, "[]", None, "\u3000\u00a0"),
        ("REFUTED_IN_SCOPE", None, "[]", None, None),
        ("REFUTED_IN_SCOPE", None, "[]", 0, "report#7\0other"),
    ],
)
def test_verdict_schema_rejects_direct_sql_bypass(
    ledger: AppendOnlyLedger,
    evidence_status: str,
    decision: str | None,
    tags: str,
    ci_upper: object,
    evidence_ref: str | None,
) -> None:
    conn = _raw(ledger.db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO verdicts (verdict_id, execution_status, evidence_status, decision, "
                "failure_tags_json, refutation_ci_upper, refutation_evidence_ref, created_at_utc) "
                "VALUES ('v-raw', 'VALID', ?, ?, ?, ?, ?, ?)",
                (evidence_status, decision, tags, ci_upper, evidence_ref, TS),
            )
    finally:
        conn.close()
    assert _count(ledger.db_path, "verdicts") == 0


def test_get_card_refinement_count_counts_root_within_campaign(ledger: AppendOnlyLedger) -> None:
    def card(card_id: str, version: int, root: str, campaign: str, refinement: int = 0) -> None:
        ledger.insert_record(
            "cards",
            {
                "card_id": card_id,
                "version": version,
                "root_id": root,
                "campaign_id": campaign,
                "lifecycle_state": "PROPOSED",
                "spec_hash": f"{card_id}@{version}",
                "is_refinement": refinement,
            },
        )

    card("card-1", 1, "root-1", "campaign-1")
    assert ledger.get_card_refinement_count("root-1", "campaign-1") == 0
    card("card-1", 2, "root-1", "campaign-1")  # regenerated version counts (09 §3.6)
    card("card-2", 1, "root-1", "campaign-1", refinement=1)
    card("card-3", 1, "root-1", "campaign-2", refinement=1)
    card("card-4", 1, "root-2", "campaign-1", refinement=1)
    assert ledger.get_card_refinement_count("root-1", "campaign-1") == 2
    assert ledger.get_card_refinement_count("root-1", "campaign-2") == 1
    assert ledger.get_card_refinement_count("root-9", "campaign-1") == 0
    with pytest.raises(ValueError):
        ledger.get_card_refinement_count(" ", "campaign-1")


def test_process_stats_view_aggregates_by_process_arm(ledger: AppendOnlyLedger) -> None:
    arm = {
        "campaign_id": "campaign-1",
        "route": "R05",
        "operator": "op-a",
        "model_manifest": "mm-1",
        "skill_version": "sk-1",
        "context_mode": "FRESH",
        "root_id": "root-1",
        "spec_hash": "s",
    }
    ledger.insert_record(
        "cards",
        {
            **arm,
            "card_id": "c-1",
            "version": 1,
            "lifecycle_state": "TRIAGED",
            "triage_class": "READY",
        },
    )
    ledger.insert_record(
        "cards", {**arm, "card_id": "c-2", "version": 1, "lifecycle_state": "EXACT_DUPLICATE"}
    )
    ledger.insert_record(
        "cards",
        {**arm, "operator": "op-b", "card_id": "c-3", "version": 1, "lifecycle_state": "PROPOSED"},
    )
    for verdict_id, stage, decision in (
        ("v-1", 2, "ADVANCE"),
        ("v-2", 4, "ADVANCE"),
        ("v-3", 1, "REJECT"),
    ):
        ledger.insert_record(
            "verdicts",
            {
                "verdict_id": verdict_id,
                "card_id": "c-1",
                "card_version": 1,
                "stage": stage,
                "execution_status": "VALID",
                "decision": decision,
                "evidence_status": "SUPPORTED_IN_SCOPE",
            },
        )
    ledger.insert_record(
        "trials",
        {
            "trial_id": "t-1",
            "card_id": "c-1",
            "card_version": 1,
            "N_raw": 5,
            "N_unique": 3,
            "N_hypothesis": 1,
        },
    )
    rows = ledger.query_events(table="process_stats_view")
    assert [r["operator"] for r in rows] == ["op-a", "op-b"]
    stats = rows[0]
    assert stats["cards_generated"] == 2
    assert stats["valid_cards"] == 1
    assert stats["exact_duplicate_cards"] == 1
    assert stats["triage_passed_cards"] == 1
    assert stats["verdicts_total"] == 2  # Stage 4 verdict excluded (P18)
    assert stats["verdicts_advance"] == 1
    assert stats["verdicts_reject"] == 1
    assert (stats["trials_n_raw"], stats["trials_n_unique"]) == (5, 3)
    assert stats["sample_status"] == "INSUFFICIENT"
    assert (
        ledger.query_events(table="process_stats_view", filters={"operator": "op-b"})[0][
            "cards_generated"
        ]
        == 1
    )


# --------------------------------------------------------------------------- review 1 regressions
def test_events_hidden_rowid_cannot_replace_existing_event(ledger: AppendOnlyLedger) -> None:
    ledger.append_event(_event(1))
    conn = _raw(ledger.db_path)  # fresh connection, default recursive_triggers=0
    try:
        assert conn.execute("PRAGMA recursive_triggers").fetchone()[0] == 0
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(
                "INSERT OR REPLACE INTO events (rowid, event_id, seq_id, idempotency_key, zone, "
                "event_type, event_timestamp_utc, actor, node_id, campaign_id, silo, spec_hash, "
                "policy_version, visibility, attempt, schema_version, payload_json, event_json, "
                "created_at_utc) "
                "SELECT rowid, 'evt-2', 2, 'idem-2', zone, event_type, event_timestamp_utc, "
                "actor, node_id, campaign_id, silo, spec_hash, policy_version, visibility, "
                "attempt, schema_version, payload_json, event_json, created_at_utc FROM events"
            )
        rows = conn.execute("SELECT event_id, seq_id, idempotency_key FROM events").fetchall()
    finally:
        conn.close()
    assert rows == [("evt-1", 1, "idem-1")]


def _unique_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    columns: set[str] = set()
    for index in conn.execute('SELECT name, "unique" FROM pragma_index_list(?)', (table,)):
        if index[1]:
            columns.update(
                r[0] for r in conn.execute("SELECT name FROM pragma_index_info(?)", (index[0],))
            )
    return columns


@pytest.mark.parametrize(
    "table",
    sorted(
        APPEND_ONLY_TABLES | {"cards", "schema_migrations", "ledger_identity", "record_idempotency"}
    ),
)
@pytest.mark.parametrize("alias", ["rowid", "_rowid_", "oid"])
def test_rowid_alias_replace_with_fresh_keys_is_rejected(
    populated: AppendOnlyLedger, table: str, alias: str
) -> None:
    populated.insert_record(
        "cards",
        {
            "card_id": "c",
            "version": 1,
            "root_id": "r",
            "campaign_id": "p",
            "lifecycle_state": "PROPOSED",
            "spec_hash": "s",
        },
        idempotency_key="card-1",
    )
    conn = _raw(populated.db_path)
    try:
        info = [
            (r[1], str(r[2]).upper(), r[5]) for r in conn.execute(f'PRAGMA table_info("{table}")')
        ]
        pk = [name for name, _, flag in info if flag]
        types = {name: kind for name, kind, _ in info}
        rowid_alias = pk[0] if len(pk) == 1 and types[pk[0]] == "INTEGER" else None
        unique = _unique_columns(conn, table)
        before = conn.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall()
        source = dict(zip([name for name, _, _ in info], before[0], strict=True))
        columns = [name for name, _, _ in info if name != rowid_alias]
        values: list[Any] = []
        for name in columns:
            value = source[name]
            if name in unique and isinstance(value, str):
                value = f"{value}-fresh"
            elif name in unique and isinstance(value, int):
                value = value + 1000
            values.append(value)
        statement = (
            f'INSERT OR REPLACE INTO "{table}" ({alias}, {", ".join(columns)}) '
            f"VALUES (?, {', '.join('?' for _ in columns)})"
        )
        expected = APPEND_ONLY_MESSAGE if rowid_alias else "no column named"
        with pytest.raises(sqlite3.DatabaseError, match=expected):
            conn.execute(statement, [1, *values])
        after = conn.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall()
    finally:
        conn.close()
    assert after == before
    assert table == "events" or rowid_alias is not None  # only events lacks a rowid alias


def test_cards_rowid_update_or_replace_rejected(ledger: AppendOnlyLedger) -> None:
    card = {
        "card_id": "c",
        "root_id": "r",
        "campaign_id": "p",
        "lifecycle_state": "PROPOSED",
        "spec_hash": "s",
    }
    assert ledger.insert_record("cards", {**card, "version": 1}, idempotency_key="1") == 1
    assert ledger.insert_record("cards", {**card, "version": 2}, idempotency_key="2") == 2
    assert ledger.get_card_refinement_count("r", "p") == 1
    conn = _raw(ledger.db_path)
    try:
        for statement in (
            "UPDATE OR REPLACE cards SET rowid=2 WHERE seq_id=1",
            "UPDATE OR REPLACE cards SET _rowid_=2 WHERE seq_id=1",
            "UPDATE OR REPLACE cards SET oid=2 WHERE seq_id=1",
            "UPDATE OR REPLACE cards SET version=2 WHERE seq_id=1",
            "UPDATE cards SET campaign_id=NULL WHERE seq_id=2",
            "UPDATE cards SET spec_hash='other' WHERE seq_id=2",
            (
                "INSERT OR REPLACE INTO cards (rowid, card_id, version, root_id, "
                "lifecycle_state, spec_hash, created_at_utc) "
                "VALUES (1, 'z', 9, 'r', 'PROPOSED', 's', 'now')"
            ),
        ):
            with pytest.raises(sqlite3.DatabaseError, match=APPEND_ONLY_MESSAGE):
                conn.execute(statement)
        conn.execute("UPDATE OR REPLACE cards SET lifecycle_state='TRIAGED' WHERE seq_id=1")
        rows = conn.execute("SELECT seq_id, version, lifecycle_state FROM cards").fetchall()
    finally:
        conn.close()
    assert rows == [(1, 1, "TRIAGED"), (2, 2, "PROPOSED")]
    assert ledger.get_card_refinement_count("r", "p") == 1
    assert ledger.insert_record("cards", {**card, "version": 2}, idempotency_key="2") == 2
    assert ledger.query_events(table="cards", filters={"seq_id": 2})[0]["version"] == 2


@pytest.mark.parametrize(
    "operation",
    ["events", "view", "refinements", "append", "insert", "manual_submit"],
)
def test_swapped_database_file_is_detected_on_every_operation(
    tmp_path: Path, operation: str
) -> None:
    a = AppendOnlyLedger(tmp_path / "local.sqlite", ZoneId.ZONE_A)
    a.initialize()
    a.append_event(_event(1))
    b = AppendOnlyLedger(tmp_path / "other.sqlite", ZoneId.ZONE_B)
    b.initialize()
    b.append_event(_event(5))
    backup = a.db_path.with_name("backup.sqlite")
    a.db_path.replace(backup)
    b.db_path.replace(a.db_path)
    snapshot = a.db_path.read_bytes()
    operations: dict[str, Callable[[], object]] = {
        "events": lambda: a.query_events(),
        "view": lambda: a.query_events(table="process_stats_view"),
        "refinements": lambda: a.get_card_refinement_count("root-1", "campaign-1"),
        "append": lambda: a.append_event(_event(6)),
        "insert": lambda: a.insert_record("runs", MINIMAL_RECORDS["runs"]),
        "manual_submit": lambda: a.append_wq_manual_submit(_manual_submit()),
    }
    with pytest.raises(ZoneAccessDeniedError, match="zone_mismatch"):
        operations[operation]()
    assert a.db_path.read_bytes() == snapshot
    with closing(_raw(a.db_path)) as conn:
        assert conn.execute("SELECT zone, event_id FROM events").fetchall() == [("ZONE_B", "evt-5")]
        assert conn.execute("SELECT zone FROM ledger_identity").fetchall() == [("ZONE_B",)]
    a.db_path.replace(b.db_path)
    backup.replace(a.db_path)
    with pytest.raises(RuntimeError, match="not initialized"):
        a.query_events()
    a.initialize()
    assert [row["event_id"] for row in a.query_events()] == ["evt-1"]


def test_foreign_sqlite_file_is_not_adopted(tmp_path: Path) -> None:
    db = tmp_path / "foreign.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE notes (body TEXT)")
    snapshot = db.read_bytes()
    with pytest.raises(PolicyViolationError, match="no ledger zone identity"):
        AppendOnlyLedger(db, ZoneId.ZONE_A).initialize()
    assert db.read_bytes() == snapshot


def test_row_zone_must_match_ledger_zone(ledger: AppendOnlyLedger) -> None:
    with pytest.raises(ZoneAccessDeniedError, match="zone_mismatch"):
        ledger.insert_record("mandates", {"mandate_id": "m", "campaign_id": "c", "zone": "ZONE_B"})
    with pytest.raises(ZoneAccessDeniedError, match="zone_mismatch"):
        ledger.insert_record("prompt_jobs", {"job_id": "j", "zone": ZoneId.ZONE_C})
    ledger.insert_record("mandates", {"mandate_id": "m-own", "campaign_id": "c", "zone": "ZONE_A"})
    ledger.insert_record("mandates", {"mandate_id": "m-unset", "campaign_id": "c", "zone": None})
    ledger.insert_record("prompt_jobs", {"job_id": "j-default"})
    assert [(r["mandate_id"], r["zone"]) for r in ledger.query_events(table="mandates")] == [
        ("m-own", "ZONE_A"),
        ("m-unset", None),
    ]
    assert ledger.query_events(table="prompt_jobs")[0]["zone"] == "ZONE_A"
    conn = _raw(ledger.db_path)
    try:
        for statement in (
            (
                "INSERT INTO mandates (mandate_id, campaign_id, zone, created_at_utc) "
                "VALUES ('m2', 'c', 'ZONE_B', 'now')"
            ),
            "INSERT INTO prompt_jobs (job_id, zone, created_at_utc) VALUES ('j2', 'ZONE_C', 'now')",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="zone_mismatch"):
                conn.execute(statement)
    finally:
        conn.close()
    assert _count(ledger.db_path, "mandates") == 2
    assert _count(ledger.db_path, "prompt_jobs") == 1


def test_mandate_zone_agreement_on_update(ledger: AppendOnlyLedger) -> None:
    seq_id = ledger.insert_record("mandates", {"mandate_id": "m", "campaign_id": "c"})
    with closing(_raw(ledger.db_path)) as conn:
        assert conn.execute("PRAGMA recursive_triggers").fetchone() == (0,)
        with pytest.raises(sqlite3.IntegrityError, match="zone_mismatch"):
            conn.execute("UPDATE mandates SET zone='ZONE_B' WHERE mandate_id='m'")
        with pytest.raises(sqlite3.IntegrityError, match="zone_mismatch"):
            conn.execute(
                "INSERT INTO mandates (seq_id, mandate_id, campaign_id, zone, created_at_utc) "
                "VALUES (?, 'm', 'c', 'ZONE_A', ?) "
                "ON CONFLICT(seq_id) DO UPDATE SET zone='ZONE_B'",
                (seq_id, TS),
            )
        assert conn.execute("SELECT zone FROM mandates WHERE mandate_id='m'").fetchone() == (
            "ZONE_A",
        )
        conn.execute("UPDATE mandates SET zone=NULL WHERE mandate_id='m'")
        assert conn.execute("SELECT zone FROM mandates WHERE mandate_id='m'").fetchone() == (None,)


@pytest.mark.parametrize(
    "raw_path",
    [
        r"\\fileserver\research\zone_a_ledger.sqlite",
        "//fileserver/research/zone_a_ledger.sqlite",
        r"\\?\UNC\fileserver\research\zone_a_ledger.sqlite",
        r"\\?\C:\research\zone_a_ledger.sqlite",
        r"\\.\pipe\zone_a_ledger.sqlite",
        r"C:\Users\someone\OneDrive\zone_a_ledger.sqlite",
        r"C:\research\zone_b\zone_a_ledger.sqlite",
    ],
)
def test_lexical_rejection_happens_before_path_resolution(
    monkeypatch: pytest.MonkeyPatch, raw_path: str
) -> None:
    def no_resolve(self: Path, strict: bool = False) -> Path:
        raise AssertionError(f"Path.resolve reached for {self}")

    monkeypatch.setattr(Path, "resolve", no_resolve)
    with pytest.raises((PolicyViolationError, ZoneAccessDeniedError)):
        AppendOnlyLedger(Path(raw_path), ZoneId.ZONE_A)


def test_insert_record_reads_the_clock_once_and_inside_the_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = AppendOnlyLedger(tmp_path / "clock.sqlite", ZoneId.ZONE_A)
    ledger.initialize()
    times = iter(f"2026-01-01T00:00:0{n}Z" for n in range(9))
    writer = ledger._writer
    inside: list[bool] = []

    @contextmanager
    def tracked() -> Iterator[sqlite3.Connection]:
        with writer() as conn:
            inside.append(True)
            yield conn
            inside.pop()

    def clock() -> str:
        assert inside  # so that the times follow the order of the commits
        return next(times)

    monkeypatch.setattr(ledger, "_writer", tracked)
    monkeypatch.setattr(ledger_module, "_utc_now", clock)
    seq_id = ledger.insert_record("cohorts", MINIMAL_RECORDS["cohorts"], idempotency_key="c")
    with closing(_raw(ledger.db_path)) as conn:
        [row] = conn.execute("SELECT created_at_utc FROM cohorts WHERE seq_id = ?", (seq_id,))
        [key] = conn.execute("SELECT created_at_utc FROM record_idempotency")
    assert row[0] == key[0] == "2026-01-01T00:00:00Z"
