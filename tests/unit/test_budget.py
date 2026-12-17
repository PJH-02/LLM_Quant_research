"""Verify local budget accounting, throttling, and append-only recovery."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import IntegrityError, connect
from threading import Barrier
from typing import Any

import pytest

from core import budget
from core.budget import BudgetManager, ThrottleStatus
from core.contracts import CliProvider
from core.exceptions import BudgetExceededError, CliQuotaExhaustedError
from core.schemas import BudgetDelta, BudgetRequest, LedgerEvent

DEFAULTS = Path(__file__).resolve().parents[2] / "policies" / "budget_defaults.yaml"


@pytest.fixture
def manager(tmp_path: Path) -> BudgetManager:
    return BudgetManager(tmp_path / "budget.sqlite", DEFAULTS)


def throttle(manager: BudgetManager, resource: str) -> ThrottleStatus:
    return next(
        status for status in manager.get_throttle_status() if status.resource_kind == resource
    )


def test_reserve_all_or_nothing_fails_if_any_dimension_short(manager: BudgetManager) -> None:
    manager.init_campaign_limits("default", {"eda_cells": 100})
    with pytest.raises(BudgetExceededError, match="SEARCH"):
        manager.reserve(
            BudgetRequest(
                request_id="too-many-cells",
                cpu_sec=400,
                cli_provider=CliProvider.AGY,
                calls=10,
                eda_cells=101,
            )
        )
    assert all(status.usage_pct == 0 for status in manager.get_throttle_status())


def test_settle_releases_unused_reservation(manager: BudgetManager) -> None:
    manager.init_campaign_limits("default", {"eda_cells": 110})
    reservation = manager.reserve(BudgetRequest(request_id="first", eda_cells=100))
    manager.settle(reservation.reservation_id, BudgetDelta(eda_cells=30))
    assert manager.reserve(BudgetRequest(request_id="second", eda_cells=70)).eda_cells == 70


def test_throttle_80_warns_and_95_blocks_specific_resource(manager: BudgetManager) -> None:
    manager.reserve(BudgetRequest(request_id="warn", cli_provider=CliProvider.AGY, calls=160))
    assert throttle(manager, "MODEL_CLI").level == "WARN_80"
    with pytest.raises(BudgetExceededError, match="MODEL_CLI"):
        manager.reserve(
            BudgetRequest(request_id="would-cross", cli_provider=CliProvider.AGY, calls=31)
        )
    manager.reserve(BudgetRequest(request_id="hard-stop", cli_provider=CliProvider.AGY, calls=30))
    status = throttle(manager, "MODEL_CLI")
    assert status.usage_pct == 95
    assert status.level == "THROTTLE_95"
    assert status.blocked_actions
    with pytest.raises(BudgetExceededError, match="MODEL_CLI"):
        manager.reserve(BudgetRequest(request_id="provider-only", cli_provider=CliProvider.AGY))
    manager.reserve(BudgetRequest(request_id="deterministic", cpu_sec=1, eda_cells=5))


def test_cli_circuit_breaker_and_all_exhausted(manager: BudgetManager) -> None:
    now = "2099-04-30T10:00:00Z"
    expiration = "2099-04-30T12:00:00Z"
    assert all(manager.is_cli_available(provider, now) for provider in CliProvider)
    manager.mark_cli_quota_exhausted(CliProvider.AGY, expiration)
    assert not manager.is_cli_available(CliProvider.AGY, now)
    assert manager.is_cli_available(CliProvider.CLAUDE, now)
    assert not manager.all_clis_exhausted(now)
    with pytest.raises(CliQuotaExhaustedError) as exc:
        manager.reserve(BudgetRequest(request_id="blocked", cli_provider=CliProvider.AGY, calls=1))
    assert exc.value.provider == "agy"
    assert exc.value.cooldown_until_utc == "2099-04-30T12:00:00.000000Z"
    manager.reserve(BudgetRequest(request_id="alt", cli_provider=CliProvider.CLAUDE, calls=1))
    manager.mark_cli_quota_exhausted(CliProvider.CLAUDE, expiration)
    manager.mark_cli_quota_exhausted(CliProvider.CODEX, expiration)
    assert manager.all_clis_exhausted(now)
    assert not manager.all_clis_exhausted(expiration)


def test_orphan_recovery_settles_unclosed_reservations(tmp_path: Path) -> None:
    path = tmp_path / "budget.sqlite"
    before_restart = BudgetManager(path, DEFAULTS)
    orphan = before_restart.reserve(
        BudgetRequest(request_id="orphan", eda_cells=50), campaign_id="a"
    )
    before_restart.reserve(BudgetRequest(request_id="outside-scope", eda_cells=20), campaign_id="b")

    after_restart = BudgetManager(path, DEFAULTS)
    assert after_restart.recover_orphaned_reservations("a") == 1
    assert after_restart.recover_orphaned_reservations("a") == 0
    with closing(connect(path)) as conn:
        assert conn.execute(
            "SELECT status, eda_cells, partial_commit_forbidden FROM budget_reservations "
            "WHERE reservation_id = ? ORDER BY seq_id",
            (orphan.reservation_id,),
        ).fetchall() == [("RESERVED", 50, 0), ("ABORTED_ORPHAN", 50, 1)]
    assert after_restart.recover_orphaned_reservations() == 1


def test_no_update_delete_on_budget_table(tmp_path: Path) -> None:
    path = tmp_path / "budget.sqlite"
    manager = BudgetManager(path, DEFAULTS)
    manager.init_campaign_limits("default", {"eda_cells": 50})
    manager.mark_cli_quota_exhausted(CliProvider.AGY, "2099-04-30T12:00:00Z")
    reservation = manager.reserve(BudgetRequest(request_id="reserved", eda_cells=10))
    manager.settle(reservation.reservation_id, BudgetDelta(eda_cells=2))
    with closing(connect(path)) as conn:
        with pytest.raises(IntegrityError, match="append_only_table_mutation_forbidden"):
            conn.execute("UPDATE budget_reservations SET status = 'CORRUPT'")
        with pytest.raises(IntegrityError, match="append_only_table_mutation_forbidden"):
            conn.execute("DELETE FROM budget_reservations")
        assert conn.execute(
            "SELECT status, eda_cells FROM budget_reservations WHERE reservation_id = ? ORDER BY seq_id",
            (reservation.reservation_id,),
        ).fetchall() == [("RESERVED", 10), ("SETTLED", 2)]
    assert throttle(manager, "SEARCH").usage_pct == 4


def test_concurrent_reservations_are_serialized_across_managers(tmp_path: Path) -> None:
    path = tmp_path / "budget.sqlite"
    managers = [BudgetManager(path, DEFAULTS) for _ in range(8)]
    managers[0].init_campaign_limits("default", {"eda_cells": 100})
    barrier = Barrier(len(managers), timeout=10)

    def reserve(index: int) -> bool:
        barrier.wait()
        try:
            managers[index].reserve(BudgetRequest(request_id=str(index), eda_cells=23))
        except BudgetExceededError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=len(managers)) as pool:
        assert sum(pool.map(reserve, range(len(managers)))) == 4
    assert throttle(managers[0], "SEARCH").usage_pct == 92


@pytest.mark.parametrize(("status", "flag"), [("ABORTED_LIMIT", 1), ("CANCELLED", 0)])
def test_failed_reservations_record_only_actual_usage(
    tmp_path: Path, status: str, flag: int
) -> None:
    path = tmp_path / "budget.sqlite"
    manager = BudgetManager(path, DEFAULTS)
    reservation = manager.reserve(BudgetRequest(request_id="attempt", eda_cells=50))
    with pytest.raises(BudgetExceededError):
        manager.settle(reservation.reservation_id, BudgetDelta(eda_cells=51), status)
    with pytest.raises(ValueError):
        manager.settle(reservation.reservation_id, BudgetDelta(), "NOT_A_STATUS")
    manager.settle(reservation.reservation_id, BudgetDelta(eda_cells=10), status)
    with pytest.raises(ValueError):
        manager.settle(reservation.reservation_id, BudgetDelta())
    with pytest.raises(ValueError):
        manager.settle("unknown", BudgetDelta())
    with closing(connect(path)) as conn:
        assert conn.execute(
            "SELECT status, partial_commit_forbidden, eda_cells FROM budget_reservations "
            "WHERE reservation_id = ? ORDER BY seq_id",
            (reservation.reservation_id,),
        ).fetchall() == [("RESERVED", 0, 50), (status, flag, 10)]


def test_daily_quotas_are_shared_by_campaigns_and_reset_at_utc_midnight(
    manager: BudgetManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(budget, "_now", lambda: datetime(2026, 12, 18, 23, 59, tzinfo=UTC))
    first = manager.reserve(
        BudgetRequest(
            request_id="first",
            cli_provider=CliProvider.CODEX,
            calls=190,
            wq_sim_slots=380,
        ),
        campaign_id="a",
    )
    manager.settle(
        first.reservation_id,
        BudgetDelta(
            cli_provider=CliProvider.CODEX,
            calls=190,
            wq_sim_slots=380,
        ),
    )
    with pytest.raises(BudgetExceededError, match="MODEL_CLI"):
        manager.reserve(
            BudgetRequest(request_id="cli", cli_provider=CliProvider.CODEX, calls=1),
            campaign_id="b",
        )
    with pytest.raises(BudgetExceededError, match="WQ_SIM"):
        manager.reserve(BudgetRequest(request_id="wq", wq_sim_slots=1), campaign_id="b")

    monkeypatch.setattr(budget, "_now", lambda: datetime(2026, 12, 19, tzinfo=UTC))
    manager.reserve(
        BudgetRequest(
            request_id="new-day",
            cli_provider=CliProvider.CODEX,
            calls=1,
            wq_sim_slots=1,
        ),
        campaign_id="b",
    )


def test_rss_is_a_live_capacity_and_campaign_search_is_isolated(manager: BudgetManager) -> None:
    manager.init_campaign_limits("a", {"rss_mb": 100, "eda_cells": 10})
    first = manager.reserve(
        BudgetRequest(request_id="first", rss_mb=95, eda_cells=9), campaign_id="a"
    )
    with pytest.raises(BudgetExceededError, match="COMPUTE"):
        manager.reserve(BudgetRequest(request_id="second", rss_mb=1), campaign_id="a")
    manager.reserve(BudgetRequest(request_id="first", eda_cells=10), campaign_id="b")
    manager.settle(first.reservation_id, BudgetDelta(rss_mb=90, eda_cells=9))
    manager.reserve(BudgetRequest(request_id="second", rss_mb=95), campaign_id="a")
    with pytest.raises(BudgetExceededError, match="SEARCH"):
        manager.reserve(BudgetRequest(request_id="third", eda_cells=1), campaign_id="a")


class RecordingLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.fail_once = False
        with closing(connect(path)) as conn, conn:
            conn.execute("CREATE TABLE recorded_events (key TEXT PRIMARY KEY, payload TEXT)")

    def append_event(self, event: LedgerEvent) -> str:
        with closing(connect(self.path, timeout=1)) as conn, conn:
            conn.execute(
                "INSERT INTO recorded_events VALUES (?, ?) ON CONFLICT DO NOTHING",
                (event.idempotency_key, event.model_dump_json()),
            )
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("lost ledger acknowledgement")
        return event.event_id

    def query_events(
        self, *, table: str, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        assert table == "recorded_events" and filters is None
        with closing(connect(self.path)) as conn:
            rows = conn.execute("SELECT payload FROM recorded_events ORDER BY rowid").fetchall()
        return [LedgerEvent.model_validate_json(payload).model_dump() for (payload,) in rows]


def test_ledger_delivery_replays_with_stable_key_and_reuses_open_reservation(
    tmp_path: Path,
) -> None:
    path = tmp_path / "budget.sqlite"
    ledger = RecordingLedger(path)
    ledger.fail_once = True
    manager = BudgetManager(path, DEFAULTS, ledger)
    req = BudgetRequest(request_id="recorded", eda_cells=40)
    with pytest.raises(RuntimeError, match="lost ledger acknowledgement"):
        manager.reserve(req)
    manager = BudgetManager(path, DEFAULTS, ledger)
    reservation = manager.reserve(req)
    assert manager.reserve(req) == reservation
    assert len(ledger.query_events(table="recorded_events")) == 1
    assert manager.recover_orphaned_reservations() == 1
    assert [
        event["payload"]["status"] for event in ledger.query_events(table="recorded_events")
    ] == [
        "RESERVED",
        "ABORTED_ORPHAN",
    ]
