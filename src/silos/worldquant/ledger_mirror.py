"""Zone C append-only ledger mirroring for WorldQuant evaluations, manual submissions, and rewards."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import JsonValue

from core.clock import utc_now_iso
from core.contracts import SiloId, ZoneId, canonical_json_hash
from core.exceptions import ZoneAccessDeniedError
from core.schemas import LedgerEvent, WQManualSubmitRecord
from registry.ledger import AppendOnlyLedger
from silos.worldquant.identity import IDENTITY_CHECK, same_expression
from silos.worldquant.judge import WQEvaluationResult, is_final
from silos.worldquant.sim_settings import differences

__all__ = ["OpenSimulation", "WQZoneCLedgerMirror"]

_SIM_ACCEPTED = "WQ_SIM_ACCEPTED"
_SIM_UNKNOWN = "WQ_SIM_UNKNOWN"  # sent, but the answer was lost: counted, never sent again
_SIM_FINISHED = "WQ_SIM_FINISHED"
# Written before the POST. One without any of the answers above or a refusal was cut off by a
# crash, so it is as unknown as a lost answer.
_SIM_SENDING = "WQ_SIM_SENDING"
_SIM_REFUSED = "WQ_SIM_REFUSED"
_ALL = 100_000


@dataclass(frozen=True)
class OpenSimulation:
    """A simulation that BRAIN accepted and whose result is not in the ledger.

    With ``answer_lost`` BRAIN only may have accepted it. ``location`` is then a name of our own.
    """

    location: str
    accepted_at_utc: str
    campaign_id: str
    expression: str | None  # None for simulations recorded before this was written down
    settings: dict[str, Any] | None
    answer_lost: bool = False
    reservation_id: str | None = None


def _require_nonneg_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer, got {value!r}")
    return value


def _require_nonblank(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    return value


def _account_day(account_alias: str, now_utc: str) -> str:
    return f"{account_alias}:{now_utc[:10]}"


class WQZoneCLedgerMirror:
    """Mirrors WQ check snapshots, manual submission records, and rewards into Zone C ledger."""

    def __init__(self, zone_c_ledger: AppendOnlyLedger) -> None:
        if not isinstance(zone_c_ledger, AppendOnlyLedger):
            raise TypeError(
                f"zone_c_ledger must be an AppendOnlyLedger, got {type(zone_c_ledger).__name__}"
            )
        if zone_c_ledger.zone is not ZoneId.ZONE_C:
            raise ZoneAccessDeniedError(
                f"WQZoneCLedgerMirror requires ZONE_C ledger, got {zone_c_ledger.zone.value}"
            )
        self._ledger = zone_c_ledger

    def record_evaluation(
        self,
        result: WQEvaluationResult,
        *,
        cost_calls: int,
        sim_slots_used: int,
        campaign_id: str = "wq_commercial",
    ) -> str:
        """Persist WQ evaluation snapshot in wq_checks and append a Zone C LedgerEvent."""
        _require_nonneg_int(cost_calls, "cost_calls")
        _require_nonneg_int(sim_slots_used, "sim_slots_used")

        snap = result.check_snapshot
        if result.lifecycle_state is not snap.status:
            raise ValueError(
                f"WQEvaluationResult lifecycle_state {result.lifecycle_state!r} != snapshot status {snap.status!r}"
            )
        if result.account_alias != snap.account:
            raise ValueError(
                f"WQEvaluationResult account_alias {result.account_alias!r} != snapshot account {snap.account!r}"
            )
        if result.checked_at_utc != snap.checked_at:
            raise ValueError(
                f"WQEvaluationResult checked_at_utc {result.checked_at_utc!r} != snapshot checked_at {snap.checked_at!r}"
            )
        if result.alpha_id != snap.alpha_id:
            raise ValueError(
                f"WQEvaluationResult alpha_id {result.alpha_id!r} != snapshot alpha_id {snap.alpha_id!r}"
            )
        extra_payload: dict[str, JsonValue] = {
            "alpha_type": snap.alpha_type,
            "settings": snap.settings,
            "returns": snap.returns,
            "drawdown": snap.drawdown,
            "response_ids": list(snap.response_ids),
            "corr_blocked_ids": list(result.corr_blocked_ids),
            "report_summary": result.report_summary,
        }
        wq_check_row: dict[str, Any] = {
            "alpha_id": snap.alpha_id,
            "account": snap.account,
            "account_role": snap.account_role,
            "region": snap.region,
            "universe": snap.universe,
            "delay": snap.delay,
            "source": snap.source,
            "status": snap.status.value,
            "checks_json": dict(snap.checks),
            "required_checks_json": list(snap.required_checks),
            "sharpe": snap.sharpe,
            "fitness": snap.fitness,
            "turnover": snap.turnover,
            "checked_at_utc": snap.checked_at,
            "check_version": snap.check_version,
            "policy_version": snap.policy_version,
            "payload_json": extra_payload,
        }
        spec_hash = canonical_json_hash(wq_check_row)
        check_idem = f"wq_check:{snap.alpha_id}:{snap.account}:{snap.checked_at}:{spec_hash}"
        seq_id = self._ledger.insert_record("wq_checks", wq_check_row, idempotency_key=check_idem)

        event_payload: dict[str, JsonValue] = {
            "wq_check_seq_id": seq_id,
            "alpha_id": snap.alpha_id,
            "account": snap.account,
            "account_role": snap.account_role,
            "lifecycle_state": result.lifecycle_state.value,
            "source": snap.source,
            "checked_at_utc": result.checked_at_utc,
            "corr_blocked_ids": list(result.corr_blocked_ids),
            "cost_calls": cost_calls,
            "sim_slots_used": sim_slots_used,
        }
        event_id = f"wq_eval_{canonical_json_hash(event_payload)}"
        event = LedgerEvent(
            event_id=event_id,
            event_type="WQ_EVALUATION",
            timestamp=result.checked_at_utc,
            actor="wq_judge",
            node_id="local",
            campaign_id=campaign_id,
            silo=SiloId.WQ,
            spec_hash=spec_hash,
            policy_version=snap.policy_version or "wqb-live-policy",
            visibility="ZONE_C",
            correlation_id=snap.alpha_id,
            idempotency_key=f"wq_eval_evt:{snap.alpha_id}:{snap.account}:{snap.checked_at}:{spec_hash}",
            payload=event_payload,
        )
        return self._ledger.append_event(event)

    def record_search_trial(self, trial: dict[str, JsonValue], *, campaign_id: str) -> str:
        """Append how one expression was made and how it did, also when BRAIN never ran it."""
        now_utc = utc_now_iso()
        spec_hash = canonical_json_hash(trial)
        key = f"wq_search_trial:{campaign_id}:{now_utc}:{spec_hash}"
        event = LedgerEvent(
            event_id=f"wq_trial_{canonical_json_hash({'key': key})}",
            event_type="WQ_SEARCH_TRIAL",
            timestamp=now_utc,
            actor="wq_evolve",
            node_id="local",
            campaign_id=campaign_id,
            silo=SiloId.WQ,
            spec_hash=spec_hash,
            policy_version="wq-evolve",
            visibility="ZONE_C",
            idempotency_key=key,
            payload=trial,
        )
        return self._ledger.append_event(event)

    def record_simulation(
        self,
        account_alias: str,
        location: str,
        *,
        accepted_at_utc: str,
        reservation_id: str,
        campaign_id: str,
        expression: str,
        settings: dict[str, Any],
        answer_lost: bool = False,
    ) -> str:
        """Record that BRAIN accepted one simulation. ``location`` is its path, not a full URL."""
        return self._record_send(
            _SIM_UNKNOWN if answer_lost else _SIM_ACCEPTED,
            account_alias,
            reservation_id,
            accepted_at_utc,
            campaign_id,
            location=_require_nonblank(location, "location"),
            sim_slots_used=1,
            expression=expression,
            settings=dict(settings),
        )

    def record_sending(
        self,
        account_alias: str,
        *,
        reservation_id: str,
        campaign_id: str,
        expression: str,
        settings: dict[str, Any],
        search: dict[str, JsonValue] | None = None,
    ) -> str:
        """Record that one simulation is about to be sent, so that a crash cannot hide it.

        ``search`` is the kind and the hypotheses of a proposal of evolve.
        """
        return self._record_send(
            _SIM_SENDING,
            account_alias,
            reservation_id,
            utc_now_iso(),
            campaign_id,
            location=f"unknown:{reservation_id}",
            expression=expression,
            settings=dict(settings),
            search=search,
        )

    def record_refused(self, account_alias: str, *, reservation_id: str, campaign_id: str) -> str:
        """Record that BRAIN certainly did not take what ``record_sending`` announced."""
        return self._record_send(
            _SIM_REFUSED, account_alias, reservation_id, utc_now_iso(), campaign_id
        )

    def _record_send(
        self,
        kind: str,
        account_alias: str,
        reservation_id: str,
        at_utc: str,
        campaign_id: str,
        **what: JsonValue,
    ) -> str:
        payload: dict[str, JsonValue] = {
            "account": _require_nonblank(account_alias, "account_alias"),
            "reservation_id": _require_nonblank(reservation_id, "reservation_id"),
            **what,
        }
        key = f"{kind.lower()}:{reservation_id}"
        return self._ledger.append_event(
            LedgerEvent(
                event_id=key,
                event_type=kind,
                timestamp=at_utc,
                actor="wq_headless_runner",
                node_id="local",
                campaign_id=campaign_id,
                silo=SiloId.WQ,
                spec_hash=canonical_json_hash(payload),
                policy_version="wqb-live-policy",
                visibility="ZONE_C",
                # Ledger queries match whole values only, so the day is part of the value.
                correlation_id=_account_day(account_alias, at_utc),
                idempotency_key=key,
                payload=payload,
            )
        )

    def record_simulation_finished(
        self,
        account_alias: str,
        location: str,
        *,
        alpha_id: str | None,
        state: str,
        campaign_id: str,
    ) -> str:
        """Record that nothing is left to read for this location."""
        payload: dict[str, JsonValue] = {
            "account": _require_nonblank(account_alias, "account_alias"),
            "location": _require_nonblank(location, "location"),
            "alpha_id": alpha_id,
            "state": state,
        }
        now_utc = utc_now_iso()
        key = f"wq_sim_finished:{account_alias}:{location}:{now_utc}"
        return self._ledger.append_event(
            LedgerEvent(
                event_id=key,
                event_type=_SIM_FINISHED,
                timestamp=now_utc,
                actor="wq_headless_runner",
                node_id="local",
                campaign_id=campaign_id,
                silo=SiloId.WQ,
                spec_hash=canonical_json_hash(payload),
                policy_version="wqb-live-policy",
                visibility="ZONE_C",
                correlation_id=account_alias,
                idempotency_key=key,
                payload=payload,
            )
        )

    def _payloads(self, event_type: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        rows = self._ledger.query_events(filters={"event_type": event_type}, limit=_ALL)
        if len(rows) == _ALL:
            raise ValueError(f"more than {_ALL} {event_type} events: the list would be incomplete")
        return [(row, json.loads(row["payload_json"])) for row in rows]

    def open_simulations(self, account_alias: str) -> list[OpenSimulation]:
        """Accepted simulations of this account without a recorded result, oldest first."""
        done = {
            item["location"]
            for _, item in self._payloads(_SIM_FINISHED)
            if item["account"] == account_alias
        }
        return [sim for sim in self.simulations(account_alias) if sim.location not in done]

    def simulations(self, account_alias: str | None = None) -> list[OpenSimulation]:
        """Every simulation that was sent and not refused, with a result or without."""
        sending = self._payloads(_SIM_SENDING)  # first: another process may answer one meanwhile
        rows = {kind: self._payloads(kind) for kind in (_SIM_ACCEPTED, _SIM_UNKNOWN)}
        answered = {
            item["reservation_id"]
            for answers in (*rows.values(), self._payloads(_SIM_REFUSED))
            for _, item in answers
        }
        rows[_SIM_SENDING] = [r for r in sending if r[1]["reservation_id"] not in answered]
        found = [
            OpenSimulation(
                item["location"],
                row["event_timestamp_utc"],
                row["campaign_id"],
                item.get("expression"),
                item.get("settings"),
                kind != _SIM_ACCEPTED,
                item["reservation_id"],
            )
            for kind, sent in rows.items()
            for row, item in sent
            if account_alias in (None, item["account"])
        ]
        return sorted(found, key=lambda sim: sim.accepted_at_utc)

    def searches(self) -> list[dict[str, Any]]:
        """Kind, hypotheses and settings of every proposal of evolve that BRAIN may have run."""
        sending = self._payloads(_SIM_SENDING)  # first: another process may answer one meanwhile
        refused = {item["reservation_id"] for _, item in self._payloads(_SIM_REFUSED)}
        return [
            {**item["search"], "settings": item["settings"]}
            for _, item in sending
            if item.get("search") and item["reservation_id"] not in refused
        ]

    def has_final_check(
        self, alpha_id: str, account_alias: str, *, expression: str, settings: dict[str, Any]
    ) -> bool:
        """Whether a final official answer about exactly this request is in the ledger.

        No answer for another expression or setting is one, and none that was recorded without
        comparing the alpha on BRAIN with the request.
        """
        filters = {"alpha_id": alpha_id, "account": account_alias, "source": "OFFICIAL"}
        for row in self._ledger.query_events(table="wq_checks", filters=filters, limit=_ALL):
            payload = json.loads(row["payload_json"])
            summary = payload.get("report_summary", {})
            if (
                summary.get("identity_check") == IDENTITY_CHECK
                and is_final(row["status"], summary)
                and same_expression(summary.get("expression"), expression)
                and not differences(settings, payload.get("settings"))
            ):
                return True
        return False

    def simulations_today(self, account_alias: str) -> int:
        """Simulations of this account today (UTC, as the budget), lost answers included."""
        day = _account_day(account_alias, utc_now_iso())

        def sent(kind: str) -> set[str]:
            filters = {"event_type": kind, "correlation_id": day}
            rows = self._ledger.query_events(filters=filters, limit=_ALL)
            return {json.loads(row["payload_json"])["reservation_id"] for row in rows}

        # In this order, because another process may answer one meanwhile.
        return len(
            (sent(_SIM_SENDING) | sent(_SIM_ACCEPTED) | sent(_SIM_UNKNOWN)) - sent(_SIM_REFUSED)
        )

    def record_manual_submission(
        self,
        alpha_id: str,
        account_alias: str,
        *,
        platform_confirmed: bool = False,
        note: str = "",
    ) -> str:
        """Record a human-executed manual BRAIN submission in wq_submission_history."""
        _require_nonblank(alpha_id, "alpha_id")
        _require_nonblank(account_alias, "account_alias")
        if not isinstance(note, str):
            raise TypeError("note must be a string")

        recorded_at = utc_now_iso()
        verification: Literal["PLATFORM_CONFIRMED", "USER_REPORTED"] = (
            "PLATFORM_CONFIRMED" if platform_confirmed else "USER_REPORTED"
        )
        record = WQManualSubmitRecord(
            alpha_id=alpha_id,
            account=account_alias,
            submission_method="MANUAL",
            recorded_by="HUMAN",
            submission_verification=verification,
            recorded_at=recorded_at,
        )
        submission_id = self._ledger.append_wq_manual_submit(record)

        event_payload: dict[str, JsonValue] = {
            "submission_id": submission_id,
            "alpha_id": alpha_id,
            "account": account_alias,
            "submission_method": "MANUAL",
            "recorded_by": "HUMAN",
            "submission_verification": verification,
            "note": note,
        }
        event_id = f"wq_manual_{canonical_json_hash(event_payload)}"
        event = LedgerEvent(
            event_id=event_id,
            event_type="WQ_MANUAL_SUBMISSION",
            timestamp=recorded_at,
            actor="human",
            node_id="local",
            campaign_id="wq_commercial",
            silo=SiloId.WQ,
            spec_hash=canonical_json_hash(event_payload),
            policy_version="ud-04",
            visibility="ZONE_C",
            correlation_id=alpha_id,
            idempotency_key=f"wq_manual_evt:{submission_id}",
            payload=event_payload,
        )
        self._ledger.append_event(event)
        return submission_id

    def record_reward(
        self, account_alias: str, period: str, amount_usd: float, alpha_ids: list[str]
    ) -> str:
        """Record a realized WQ compensation payout in Zone C ledger."""
        _require_nonblank(account_alias, "account_alias")
        _require_nonblank(period, "period")
        if isinstance(amount_usd, bool) or not isinstance(amount_usd, (int, float)):
            raise TypeError(f"amount_usd must be a finite non-negative float, got {amount_usd!r}")
        amount = float(amount_usd)
        if not math.isfinite(amount) or amount < 0:
            raise ValueError(f"amount_usd must be finite and >= 0, got {amount_usd!r}")
        if not isinstance(alpha_ids, list) or any(
            not isinstance(a, str) or not a.strip() for a in alpha_ids
        ):
            raise ValueError("alpha_ids must be a list of non-blank strings")

        now_utc = utc_now_iso()
        event_payload: dict[str, JsonValue] = {
            "account": account_alias,
            "period": period,
            "amount_usd": amount,
            "alpha_ids": list(alpha_ids),
        }
        spec_hash = canonical_json_hash(event_payload)
        event_id = f"wq_reward_{spec_hash}"
        event = LedgerEvent(
            event_id=event_id,
            event_type="WQ_REWARD",
            timestamp=now_utc,
            actor="wq_ledger_mirror",
            node_id="local",
            campaign_id="wq_commercial",
            silo=SiloId.WQ,
            spec_hash=spec_hash,
            policy_version="wqb-live-policy",
            visibility="ZONE_C",
            idempotency_key=f"wq_reward_evt:{account_alias}:{period}:{spec_hash}",
            payload=event_payload,
        )
        return self._ledger.append_event(event)
