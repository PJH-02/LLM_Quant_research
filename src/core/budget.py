"""Researcher-local budget reservations and subscription CLI circuit breakers."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

import yaml
from pydantic import JsonValue

from core.contracts import CliProvider, LedgerProtocol, SiloId, canonical_json_hash
from core.exceptions import BudgetExceededError, CliQuotaExhaustedError
from core.schemas import BudgetDelta, BudgetRequest, BudgetReservation, LedgerEvent

_DDL = """
CREATE TABLE IF NOT EXISTS budget_reservations (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    campaign_id TEXT NOT NULL DEFAULT 'default',
    event_type TEXT NOT NULL,
    status TEXT NOT NULL,
    cpu_sec REAL NOT NULL DEFAULT 0.0,
    wall_sec REAL NOT NULL DEFAULT 0.0,
    rss_mb REAL NOT NULL DEFAULT 0.0,
    cli_provider TEXT,
    calls INTEGER NOT NULL DEFAULT 0,
    session_wall_sec REAL NOT NULL DEFAULT 0.0,
    eda_cells INTEGER NOT NULL DEFAULT 0,
    cohort_queries INTEGER NOT NULL DEFAULT 0,
    wq_sim_slots INTEGER NOT NULL DEFAULT 0,
    partial_commit_forbidden INTEGER NOT NULL DEFAULT 0,
    cooldown_until_utc TEXT,
    created_at_utc TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TRIGGER IF NOT EXISTS trg_budget_reservations_no_update
BEFORE UPDATE ON budget_reservations
BEGIN
    SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden');
END;
CREATE TRIGGER IF NOT EXISTS trg_budget_reservations_no_delete
BEFORE DELETE ON budget_reservations
BEGIN
    SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden');
END;

CREATE INDEX IF NOT EXISTS idx_budget_reservations_id_event
    ON budget_reservations (reservation_id, event_type);
CREATE INDEX IF NOT EXISTS idx_budget_reservations_campaign_event
    ON budget_reservations (campaign_id, event_type, request_id);

CREATE VIEW IF NOT EXISTS reservation_ledger AS
    SELECT entry.* FROM budget_reservations AS entry
    WHERE entry.event_type = 'SETTLE' OR (
        entry.event_type = 'RESERVE' AND NOT EXISTS (
            SELECT 1 FROM budget_reservations AS terminal
            WHERE terminal.reservation_id = entry.reservation_id AND terminal.event_type = 'SETTLE'
        )
    );

CREATE TABLE IF NOT EXISTS budget_ledger_delivery (
    seq_id INTEGER PRIMARY KEY REFERENCES budget_reservations (seq_id)
);
CREATE TRIGGER IF NOT EXISTS trg_budget_ledger_delivery_no_update
BEFORE UPDATE ON budget_ledger_delivery
BEGIN
    SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden');
END;
CREATE TRIGGER IF NOT EXISTS trg_budget_ledger_delivery_no_delete
BEFORE DELETE ON budget_ledger_delivery
BEGIN
    SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden');
END;
"""

_RESOURCES = (
    ("COMPUTE", ("cpu_sec", "wall_sec", "rss_mb"), "NEW_COMPUTE"),
    ("MODEL_CLI", ("calls", "session_wall_sec"), "NEW_LLM_CALL"),
    ("SEARCH", ("eda_cells",), "NEW_EDA"),
    ("EVIDENCE", ("cohort_queries",), "NEW_COHORT_QUERY"),
    ("WQ_SIM", ("wq_sim_slots",), "NEW_WQ_SIM"),
)
_AMOUNT_FIELDS = tuple(field for _, fields, _ in _RESOURCES for field in fields)
_COUNTS = {"calls", "eda_cells", "cohort_queries", "wq_sim_slots"}
_TERMINAL_STATUSES = {"SETTLED", "ABORTED_LIMIT", "CANCELLED"}


@dataclass(frozen=True)
class ThrottleStatus:
    resource_kind: str
    usage_pct: float
    level: str
    blocked_actions: tuple[str, ...]


@dataclass(frozen=True)
class _Capacity:
    field: str
    used: int | float
    limit: int | float

    def percentage(self, extra: float = 0) -> float:
        if self.limit == 0:
            return 100.0
        return (self.used + extra) / self.limit * 100.0


def usable_sim_slots(defaults: dict[str, Any]) -> int:
    """Simulations a day until the hard stop, from the parsed budget defaults."""
    slots = _validate_limits({"wq_sim_slots": defaults["wq_sim"]["daily_sim_slots"]})
    return int(slots["wq_sim_slots"] * float(defaults["hard_stop_threshold_pct"]) / 100)


def _now() -> datetime:
    return datetime.now(UTC)


def _timestamp(value: datetime) -> str:
    return value.isoformat(timespec="microseconds").removesuffix("+00:00") + "Z"


def _parse_utc(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.utcoffset() != timedelta(0):
        raise ValueError("expected a UTC timestamp")
    return result


def _identifier(value: str) -> str:
    if not value.strip():
        raise ValueError("campaign_id must be nonblank")
    return value


def _validate_limits(limits: dict[str, Any]) -> dict[str, int | float]:
    validated: dict[str, int | float] = {}
    for field, value in limits.items():
        if field not in _AMOUNT_FIELDS and field != "max_docker_memory_mb":
            raise ValueError(f"unknown budget limit {field!r}")
        if type(value) not in (int, float) or value < 0 or not math.isfinite(value):
            raise ValueError(f"{field} requires a finite nonnegative limit")
        if field in _COUNTS and (type(value) is not int or value > 2**63 - 1):
            raise ValueError(f"{field} requires a SQLite integer limit")
        validated[field] = value
    return validated


def _row_amounts(row: sqlite3.Row) -> dict[str, Any]:
    return {field: row[field] for field in (*_AMOUNT_FIELDS, "cli_provider")}


class BudgetManager:
    """Account for open reservations and terminal usage in a local SQLite database.

    The campaign's max_docker_memory_mb limits each job. The live RSS pool defaults
    to that ceiling times max_concurrent_workers, with rss_mb overriding the pool.
    CLI and WQ daily limits also apply across campaigns sharing the database.
    Outstanding work holds capacity across midnight, and terminal usage is charged
    on its UTC settlement date.
    """

    def __init__(
        self, db_path: Path, defaults_path: Path, ledger: LedgerProtocol | None = None
    ) -> None:
        defaults = yaml.safe_load(defaults_path.read_text(encoding="utf-8"))
        if not isinstance(defaults, dict) or defaults.get("model_mode") != "subscription_cli_only":
            raise ValueError("budget policy requires subscription_cli_only model mode")
        self._policy_version = str(defaults["schema_version"])
        self._warn = float(defaults["warn_threshold_pct"])
        self._hard_stop = float(defaults["hard_stop_threshold_pct"])
        if not 0 < self._warn < self._hard_stop <= 100:
            raise ValueError("invalid budget throttle thresholds")
        compute = defaults["compute"]
        max_concurrent_workers = compute["max_concurrent_workers"]
        if type(max_concurrent_workers) is not int or max_concurrent_workers < 0:
            raise ValueError("max_concurrent_workers requires a nonnegative integer")
        self._max_concurrent_workers = max_concurrent_workers
        self._campaign_defaults = _validate_limits(
            {
                "cpu_sec": compute["default_campaign_cpu_sec"],
                "wall_sec": compute["default_campaign_wall_sec"],
                "max_docker_memory_mb": compute["max_docker_memory_mb"],
                "eda_cells": defaults["search"]["default_campaign_eda_cells"],
                "cohort_queries": defaults["evidence"]["default_cohort_queries"],
            }
        )
        # The most hypotheses that one campaign may register for a test on its IS window.
        self.campaign_hypotheses: int = defaults["search"]["default_campaign_hypotheses"]
        if type(self.campaign_hypotheses) is not int or not 0 < self.campaign_hypotheses <= 100_000:
            raise ValueError("default_campaign_hypotheses requires an integer from 1 to 100000")
        self._cli_limits = {
            provider: _validate_limits(
                {
                    "calls": defaults["subscription_cli"][provider.value]["daily_call_limit"],
                    "session_wall_sec": defaults["subscription_cli"][provider.value][
                        "daily_session_wall_sec"
                    ],
                }
            )
            for provider in CliProvider
        }
        self._sim_limit = _validate_limits({"wq_sim_slots": defaults["wq_sim"]["daily_sim_slots"]})[
            "wq_sim_slots"
        ]
        self._usable_sims = usable_sim_slots(defaults)
        self._db_path = db_path
        self._ledger = ledger
        self._lock = RLock()
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_DDL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn

    @staticmethod
    def _insert(
        conn: sqlite3.Connection,
        *,
        reservation_id: str,
        request_id: str,
        campaign_id: str,
        event_type: str,
        status: str,
        now: datetime,
        amounts: BudgetRequest | BudgetDelta | None = None,
        cooldown: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        values = amounts or BudgetDelta()
        conn.execute(
            """INSERT INTO budget_reservations (
                   reservation_id, request_id, campaign_id, event_type, status,
                   cpu_sec, wall_sec, rss_mb, cli_provider, calls, session_wall_sec,
                   eda_cells, cohort_queries, wq_sim_slots, partial_commit_forbidden,
                   cooldown_until_utc, created_at_utc, payload_json
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                reservation_id,
                request_id,
                campaign_id,
                event_type,
                status,
                values.cpu_sec,
                values.wall_sec,
                values.rss_mb,
                values.cli_provider,
                values.calls,
                values.session_wall_sec,
                values.eda_cells,
                values.cohort_queries,
                values.wq_sim_slots,
                int(status in {"ABORTED_LIMIT", "ABORTED_ORPHAN"}),
                cooldown,
                _timestamp(now),
                json.dumps(payload or {}, allow_nan=False),
            ),
        )

    def _deliver_events(self) -> None:
        ledger = self._ledger
        if ledger is None:
            return
        # Local rows are the durable record. Deliver outside the write transaction so a
        # LedgerProtocol implementation can append to the same database. A lost acknowledgement
        # is retried with the same idempotency key, including after a process restart.
        with self._lock, closing(self._connect()) as conn:
            pending = conn.execute(
                """SELECT entry.* FROM budget_reservations AS entry
                   WHERE entry.event_type IN ('RESERVE', 'SETTLE', 'CAMPAIGN_LIMITS', 'EXHAUST')
                   AND NOT EXISTS (
                       SELECT 1 FROM budget_ledger_delivery AS delivery
                       WHERE delivery.seq_id = entry.seq_id
                   ) ORDER BY entry.seq_id"""
            ).fetchall()
            for row in pending:
                key = f"budget:{row['reservation_id']}:{row['event_type']}"
                payload: dict[str, JsonValue] = {
                    **_row_amounts(row),
                    "reservation_id": row["reservation_id"],
                    "request_id": row["request_id"],
                    "status": row["status"],
                    "partial_commit_forbidden": bool(row["partial_commit_forbidden"]),
                    "cooldown_until_utc": row["cooldown_until_utc"],
                    "details": json.loads(row["payload_json"]),
                }
                ledger.append_event(
                    LedgerEvent(
                        event_id=key,
                        idempotency_key=key,
                        event_type=row["event_type"],
                        timestamp=_timestamp(_parse_utc(row["created_at_utc"])),
                        actor="budget_manager",
                        node_id="local",
                        campaign_id=row["campaign_id"],
                        silo=SiloId.WQ if row["wq_sim_slots"] else SiloId.CR,
                        spec_hash=canonical_json_hash(payload),
                        policy_version=self._policy_version,
                        visibility="LOCAL",
                        correlation_id=row["reservation_id"],
                        payload=payload,
                    )
                )
                with conn:
                    conn.execute(
                        "INSERT INTO budget_ledger_delivery (seq_id) VALUES (?) ON CONFLICT DO NOTHING",
                        (row["seq_id"],),
                    )

    def init_campaign_limits(self, campaign_id: str, limits: dict[str, Any]) -> None:
        """Record one set of flat campaign overrides. Repeating it is idempotent."""
        campaign_id = _identifier(campaign_id)
        overrides = _validate_limits(limits)
        with self._transaction() as conn:
            existing = self._campaign_overrides(conn, campaign_id)
            if existing is None:
                self._insert(
                    conn,
                    reservation_id=uuid4().hex,
                    request_id=campaign_id,
                    campaign_id=campaign_id,
                    event_type="CAMPAIGN_LIMITS",
                    status="CAMPAIGN_LIMITS",
                    now=_now(),
                    payload=overrides,
                )
            elif existing != overrides:
                raise ValueError(f"limits for campaign {campaign_id!r} are already initialized")
        self._deliver_events()

    @staticmethod
    def _campaign_overrides(
        conn: sqlite3.Connection, campaign_id: str
    ) -> dict[str, int | float] | None:
        row = conn.execute(
            "SELECT payload_json FROM budget_reservations WHERE campaign_id = ? "
            "AND event_type = 'CAMPAIGN_LIMITS' ORDER BY seq_id DESC LIMIT 1",
            (campaign_id,),
        ).fetchone()
        return None if row is None else _validate_limits(json.loads(row["payload_json"]))

    def _capacities(
        self, conn: sqlite3.Connection, campaign_id: str, now: datetime
    ) -> tuple[dict[str, list[_Capacity]], dict[CliProvider, list[_Capacity]], int | float]:
        overrides = self._campaign_overrides(conn, campaign_id) or {}
        campaign_limits = self._campaign_defaults | overrides
        job_rss_limit = campaign_limits["max_docker_memory_mb"]
        campaign_limits.setdefault("rss_mb", self._max_concurrent_workers * job_rss_limit)
        campaign_totals = conn.execute(
            """SELECT COALESCE(SUM(cpu_sec), 0) AS cpu_sec,
                      COALESCE(SUM(wall_sec), 0) AS wall_sec,
                      COALESCE(SUM(CASE WHEN status = 'RESERVED' THEN rss_mb END), 0) AS rss_mb,
                      COALESCE(SUM(eda_cells), 0) AS eda_cells,
                      COALESCE(SUM(cohort_queries), 0) AS cohort_queries
               FROM reservation_ledger WHERE campaign_id = ?""",
            (campaign_id,),
        ).fetchone()
        start = f"{now.date()}T00:00:00"
        end = f"{now.date() + timedelta(days=1)}T00:00:00"
        daily_totals = conn.execute(
            """SELECT cli_provider, campaign_id = ? AS in_campaign,
                      SUM(calls) AS calls, SUM(session_wall_sec) AS session_wall_sec,
                      SUM(wq_sim_slots) AS wq_sim_slots
               FROM reservation_ledger
               WHERE status = 'RESERVED' OR (created_at_utc >= ? AND created_at_utc < ?)
               GROUP BY cli_provider, in_campaign""",
            (campaign_id, start, end),
        ).fetchall()
        resources = {
            kind: [
                _Capacity(field, campaign_totals[field], campaign_limits[field]) for field in fields
            ]
            for kind, fields, _ in _RESOURCES
            if kind in {"COMPUTE", "SEARCH", "EVIDENCE"}
        }
        resources["WQ_SIM"] = [
            _Capacity(
                "wq_sim_slots",
                sum(row["wq_sim_slots"] for row in daily_totals),
                self._sim_limit,
            )
        ]
        if "wq_sim_slots" in overrides:
            resources["WQ_SIM"].append(
                _Capacity(
                    "wq_sim_slots",
                    sum(row["wq_sim_slots"] for row in daily_totals if row["in_campaign"]),
                    overrides["wq_sim_slots"],
                )
            )
        cli = {}
        for provider, limits in self._cli_limits.items():
            rows = [row for row in daily_totals if row["cli_provider"] == provider.value]
            cli[provider] = [
                _Capacity(field, sum(row[field] for row in rows), limit)
                for field, limit in limits.items()
            ] + [
                _Capacity(
                    field, sum(row[field] for row in rows if row["in_campaign"]), overrides[field]
                )
                for field in limits
                if field in overrides
            ]
        resources["MODEL_CLI"] = [
            capacity for capacities in cli.values() for capacity in capacities
        ]
        return resources, cli, job_rss_limit

    def _throttle(self, kind: str, action: str, capacities: list[_Capacity]) -> ThrottleStatus:
        usage = max(capacity.percentage() for capacity in capacities)
        if usage >= self._hard_stop:
            return ThrottleStatus(kind, usage, "THROTTLE_95", (action,))
        level = "WARN_80" if usage >= self._warn else "OK"
        return ThrottleStatus(kind, usage, level, ())

    def get_throttle_status(self, campaign_id: str = "default") -> list[ThrottleStatus]:
        campaign_id = _identifier(campaign_id)
        with self._transaction(write=False) as conn:
            resources, _, _ = self._capacities(conn, campaign_id, _now())
        return [self._throttle(kind, action, resources[kind]) for kind, _, action in _RESOURCES]

    def sims_left(self) -> int:
        """Simulations that every account together may still start on this UTC day."""
        with self._transaction(write=False) as conn:
            resources, _, _ = self._capacities(conn, "default", _now())
        return max(0, self._usable_sims - int(resources["WQ_SIM"][0].used))

    def _check_capacity(
        self, conn: sqlite3.Connection, req: BudgetRequest, campaign_id: str, now: datetime
    ) -> None:
        provider = req.cli_provider
        resources, cli, job_rss_limit = self._capacities(conn, campaign_id, now)
        if req.rss_mb > job_rss_limit:
            raise BudgetExceededError(
                "COMPUTE rss_mb would exceed the per-job max_docker_memory_mb"
            )
        for kind, fields, action in _RESOURCES:
            if kind == "MODEL_CLI":
                if provider is None:
                    continue
                projected = cli[provider]
            else:
                if not any(getattr(req, field) > 0 for field in fields):
                    continue
                projected = resources[kind]
            limited = provider.value if provider and kind == "MODEL_CLI" else None
            if self._throttle(kind, action, projected).blocked_actions:
                raise BudgetExceededError(f"{kind} is at its hard-throttle threshold", limited)
            for capacity in projected:
                extra = getattr(req, capacity.field)
                if extra and (
                    capacity.used + extra > capacity.limit
                    or capacity.percentage(extra) > self._hard_stop
                ):
                    raise BudgetExceededError(
                        f"{kind} would exceed the limit for {capacity.field}", limited
                    )

    def reserve(self, req: BudgetRequest, *, campaign_id: str = "default") -> BudgetReservation:
        campaign_id = _identifier(campaign_id)
        with self._transaction() as conn:
            now = _now()
            if req.cli_provider is not None:
                cooldown = self._active_cooldown(conn, req.cli_provider, now)
                if cooldown is not None:
                    raise CliQuotaExhaustedError(req.cli_provider.value, cooldown)
            row = conn.execute(
                "SELECT * FROM reservation_ledger WHERE status = 'RESERVED' "
                "AND campaign_id = ? AND request_id = ?",
                (campaign_id, req.request_id),
            ).fetchone()
            if row is None:
                self._check_capacity(conn, req, campaign_id, now)
                reservation_id = uuid4().hex
                reserved_at = _timestamp(now)
                self._insert(
                    conn,
                    reservation_id=reservation_id,
                    request_id=req.request_id,
                    campaign_id=campaign_id,
                    event_type="RESERVE",
                    status="RESERVED",
                    now=now,
                    amounts=req,
                    payload={"schema_version": req.schema_version},
                )
            else:
                original = BudgetRequest.model_validate(
                    {
                        **_row_amounts(row),
                        "request_id": row["request_id"],
                        "schema_version": json.loads(row["payload_json"]).get(
                            "schema_version", "1.0"
                        ),
                    }
                )
                if original != req:
                    raise ValueError(
                        f"request {req.request_id!r} already holds a different reservation"
                    )
                reservation_id = row["reservation_id"]
                reserved_at = row["created_at_utc"]
            reservation = BudgetReservation.model_validate(
                {
                    **req.model_dump(),
                    "reservation_id": reservation_id,
                    "reserved_at": reserved_at,
                }
            )
        self._deliver_events()
        return reservation

    def settle(self, reservation_id: str, actual: BudgetDelta, status: str = "SETTLED") -> None:
        if status not in _TERMINAL_STATUSES:
            raise ValueError(f"invalid settlement status {status!r}")
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reservation_ledger WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()
            if row is None or row["status"] != "RESERVED":
                raise ValueError(f"reservation {reservation_id!r} is unknown or already settled")
            if actual.cli_provider is not None and actual.cli_provider != row["cli_provider"]:
                raise ValueError("actual CLI provider does not match the reservation")
            for field in _AMOUNT_FIELDS:
                if getattr(actual, field) > row[field]:
                    raise BudgetExceededError(
                        f"actual {field} exceeds reserved amount", row["cli_provider"]
                    )
            self._settle_row(conn, row, actual, status, _now())
        self._deliver_events()

    def reservation_status(self, reservation_id: str) -> str | None:
        """The reservation's latest status, or ``None`` if this ledger does not know it."""
        with self._transaction(write=False) as conn:
            row = conn.execute(
                "SELECT status FROM reservation_ledger WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()
        return None if row is None else str(row["status"])

    def open_reservation(self, reservation_id: str) -> tuple[CliProvider | None, str]:
        """The CLI and the campaign of a reservation. One that is not open is refused."""
        with self._transaction(write=False) as conn:
            row = conn.execute(
                "SELECT status, cli_provider, campaign_id FROM reservation_ledger "
                "WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()
        if row is None or row["status"] != "RESERVED":
            raise ValueError(f"reservation {reservation_id!r} is unknown or already settled")
        provider = row["cli_provider"]
        return None if provider is None else CliProvider(provider), str(row["campaign_id"])

    def cancel_if_open(self, reservation_id: str) -> bool:
        """Cancel an open reservation and return whether it was cancelled."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reservation_ledger WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()
            if row is None or row["status"] != "RESERVED":
                return False
            self._settle_row(conn, row, BudgetDelta(), "CANCELLED", _now())
        self._deliver_events()
        return True

    def settle_stale_sims(self, before: datetime) -> int:
        """Charge WorldQuant simulations reserved before this time and never settled.

        Only the runner reserves them, for one request of about a minute, so its process is gone.
        """
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM reservation_ledger WHERE status = 'RESERVED' "
                "AND wq_sim_slots > 0 AND request_id LIKE 'wqsim-%' AND created_at_utc < ?",
                (_timestamp(before),),
            ).fetchall()
            for row in rows:
                used = BudgetDelta(wq_sim_slots=row["wq_sim_slots"])
                self._settle_row(conn, row, used, "SETTLED", _now())
        self._deliver_events()
        return len(rows)

    def _settle_row(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        actual: BudgetDelta,
        status: str,
        now: datetime,
    ) -> None:
        self._insert(
            conn,
            reservation_id=row["reservation_id"],
            request_id=row["request_id"],
            campaign_id=row["campaign_id"],
            event_type="SETTLE",
            status=status,
            now=now,
            amounts=actual,
        )

    def recover_orphaned_reservations(self, campaign_id: str | None = None) -> int:
        """At startup, close abandoned reservations at their full possible cost."""
        with self._transaction() as conn:
            query = "SELECT * FROM reservation_ledger WHERE status = 'RESERVED'"
            params = () if campaign_id is None else (_identifier(campaign_id),)
            if params:
                query += " AND campaign_id = ?"
            rows = conn.execute(query, params).fetchall()
            now = _now()
            for row in rows:
                actual = BudgetDelta.model_validate(_row_amounts(row))
                self._settle_row(conn, row, actual, "ABORTED_ORPHAN", now)
        self._deliver_events()
        return len(rows)

    def mark_cli_quota_exhausted(self, provider: CliProvider, cooldown_until_utc: str) -> None:
        provider = CliProvider(provider)
        cooldown = _timestamp(_parse_utc(cooldown_until_utc))
        with self._transaction() as conn:
            self._insert(
                conn,
                reservation_id=uuid4().hex,
                request_id=provider.value,
                campaign_id="default",
                event_type="EXHAUST",
                status="CLI_EXHAUST",
                now=_now(),
                amounts=BudgetDelta(cli_provider=provider),
                cooldown=cooldown,
            )
        self._deliver_events()

    @staticmethod
    def _active_cooldown(
        conn: sqlite3.Connection, provider: CliProvider, now: datetime
    ) -> str | None:
        rows = conn.execute(
            "SELECT cooldown_until_utc FROM budget_reservations "
            "WHERE event_type = 'EXHAUST' AND cli_provider = ?",
            (provider.value,),
        ).fetchall()
        latest = max((_parse_utc(row["cooldown_until_utc"]) for row in rows), default=now)
        return _timestamp(latest) if latest > now else None

    def require_capacity(self, req: BudgetRequest, *, campaign_id: str = "default") -> None:
        """Raise as ``reserve`` would for lack of capacity, without reserving anything."""
        campaign_id = _identifier(campaign_id)
        with self._transaction(write=False) as conn:
            self._check_capacity(conn, req, campaign_id, _now())

    def is_cli_available(self, provider: CliProvider, now_utc: str | None = None) -> bool:
        now = _now() if now_utc is None else _parse_utc(now_utc)
        with self._transaction(write=False) as conn:
            return self._active_cooldown(conn, CliProvider(provider), now) is None

    def all_clis_exhausted(self, now_utc: str | None = None) -> bool:
        now = _now() if now_utc is None else _parse_utc(now_utc)
        with self._transaction(write=False) as conn:
            return all(
                self._active_cooldown(conn, provider, now) is not None for provider in CliProvider
            )
