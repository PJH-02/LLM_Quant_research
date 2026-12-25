"""W0.5 headless 0-LLM runner: two-tier WorldQuant simulation without any web server.

Reuses the pure GenomicWQB lint/canonicalisation modules through ``module_guard`` (R-22) and
drives the Tier-1 (multi-account) -> Tier-2 (research_consultant only) flow of 06 §8.1.
Simulations of several candidates run at once, but in one thread: each candidate is a generator
that hands back its waits, and the runner always continues the one whose turn comes first.
Every client must be a :class:`SafeWqbSessionFacade`; nothing here can reach the BRAIN
submission endpoint (UD-04 / D-16 / R-28), and a Tier-2 result is never cached into a grant.
"""

from __future__ import annotations

import json
import math
import re
import time
import uuid
from collections.abc import Callable, Generator, Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.brain_reads import (
    BrainReadError,
    BrainStopError,
    Correlation,
    PoliteReader,
    Steps,
    parse_correlation,
    retry_after_seconds,
    run_steps,
)
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade
from adapters.genomic_wqb.sim_slots import SlotLimit
from core.budget import BudgetManager
from core.clock import utc_now_iso
from core.contracts import WQLifecycleState
from core.exceptions import PolicyViolationError
from core.schemas import BudgetDelta, BudgetRequest
from silos.worldquant.account_router import WQAccountRouter
from silos.worldquant.check_response import (
    GRID_KEYS,
    has_fallback_marker,
    identifier,
    read_check_response,
)
from silos.worldquant.judge import (
    WQEvaluationResult,
    evaluate_tier1_metrics,
    evaluate_tier2_submission_checks,
)
from silos.worldquant.ledger_mirror import OpenSimulation, WQZoneCLedgerMirror
from silos.worldquant.sim_settings import SettingsError, complete_settings, differences

__all__ = ["HeadlessGenomicRunner", "WQCandidateSpec", "WQSimOutcome", "each_outcome"]

_NO_ACCOUNT = "-"
_END: Any = object()
_ALPHA_ID = re.compile(r"[A-Za-z0-9]{1,32}", re.ASCII)
_ALPHA_WAIT_SEC = 240.0  # every read of one alpha together
_CORRELATION_WAIT_SEC = 120.0  # part of it that both correlations may take to calculate
_RECHECK_INTERVAL_SEC = 15.0
_PEERS_SHOWN = 5
_RECOVER_WAIT_SEC = 120.0  # for a rate limit while one location is read
# As in the pinned client, which found that long queues are normal and that a simulation without
# any progress for a quarter of an hour is stuck.
_POLL_DEADLINE_SEC = 3600.0
_POLL_STALL_SEC = 900.0
_POLL_INTERVAL_SEC = 5.0
_POLL_ERROR_INTERVAL_SEC = 20.0


@dataclass(frozen=True)
class WQCandidateSpec:
    expression: str
    settings: dict[str, Any]
    genome: dict[str, Any] | None
    family: str
    source_tag: str  # "w05_ga" | "w1_knowledge" | "random_grammar"


@dataclass(frozen=True)
class WQSimOutcome:
    candidate: WQCandidateSpec
    tier1_account: str
    tier1_alpha_id: str | None
    tier1_state: WQLifecycleState
    tier1_metrics: dict[str, Any]
    tier2_result: WQEvaluationResult | None
    cache_hit: bool
    sim_slots_consumed: int


class _SimFailure(Exception):
    """A simulation that produced no usable result (kept distinct from policy errors).

    ``final`` means that BRAIN has nothing more to say about it.
    """

    def __init__(self, text: str, *, final: bool = False) -> None:
        super().__init__(text)
        self.final = final


class _SessionLost(_SimFailure):
    """No request of this session will work again."""


@dataclass(eq=False)
class _Task:
    """One candidate on its way through the runner, with everything known about it so far."""

    number: int
    spec: WQCandidateSpec
    campaign_id: str
    due: float
    steps: Steps[None] = field(init=False)
    waits_for_slot: bool = False
    account: str = _NO_ACCOUNT
    alpha_id: str | None = None
    state: WQLifecycleState = WQLifecycleState.SYNTAX_VALID
    metrics: dict[str, Any] = field(default_factory=dict)
    tier2: WQEvaluationResult | None = None
    cache_hit: bool = False
    accepted: list[tuple[str, str]] = field(default_factory=list)  # account and location
    closed: set[str] = field(default_factory=set)  # locations with nothing left to read
    session_lost: bool = False

    def note(self) -> str:
        used = len(self.accepted)
        places = ", ".join(location for _, location in self.accepted)
        return f"(accepted by BRAIN as {places}, {used} slot{'s' * (used > 1)} used)"

    def outcome(self) -> WQSimOutcome:
        if "error" in self.metrics and self.accepted:
            self.metrics["locations"] = [location for _, location in self.accepted]
        return WQSimOutcome(
            candidate=self.spec,
            tier1_account=self.account,
            tier1_alpha_id=self.alpha_id,
            tier1_state=self.state,
            tier1_metrics=self.metrics,
            tier2_result=self.tier2,
            cache_hit=self.cache_hit,
            sim_slots_consumed=len(self.accepted),
        )


@dataclass(eq=False)
class _Batch:
    source: Iterator[WQCandidateSpec | None]
    campaign_id: str
    account: str | None
    started: int = 0
    open: bool = True  # more candidates may come
    resting: bool = False  # but none before the next outcome
    stop: BaseException | None = None  # raised once everything that can finish has finished


def each_outcome(
    outcomes: Generator[WQSimOutcome, None, None], handle: Callable[[WQSimOutcome], None]
) -> None:
    """Hand over every outcome. An error of ``handle`` first lets the running ones come through."""
    step: Callable[[], WQSimOutcome] = partial(next, outcomes)
    while True:
        try:
            outcome = step()
        except StopIteration:
            return
        try:
            handle(outcome)
            step = partial(next, outcomes)
        except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001  raised again by the runner
            step = partial(outcomes.throw, exc)


def _assert_guarded(client: object) -> SafeWqbSessionFacade:
    """Reject every client that is not the allowlisted no-submit facade."""
    if type(client) is not SafeWqbSessionFacade:
        raise PolicyViolationError(
            f"WQ client {type(client).__name__} is not a no-submit guarded facade (UD-04)"
        )
    return client


def _alpha_id_of(poll_result: object) -> str | None:
    if not isinstance(poll_result, dict) or poll_result.get("status") not in (
        "COMPLETE",
        "WARNING",
    ):
        return None
    alpha = poll_result.get("alpha")
    if isinstance(alpha, dict):
        alpha = alpha.get("id")
    return alpha if isinstance(alpha, str) and _ALPHA_ID.fullmatch(alpha) else None


_METRIC_KEYS = frozenset(
    {"Sharpe", "sharpe", "Turnover", "turnover", "Return", "return", "returns", "Returns"}
    | {"Fitness", "fitness", "Drawdown", "drawdown"}
)


def _parse_numeric_string(value: object) -> object:
    """Parse a finite numeric string; anything else is returned untouched (judge fails it)."""
    if not isinstance(value, str) or not value.strip():
        return value
    try:
        parsed = float(value.strip())
    except ValueError:
        return value
    return parsed if math.isfinite(parsed) else value


def _normalize_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    """Real ``harvest_alpha`` serialises metrics as strings; bool/NaN/garbage stay invalid."""
    return {k: (_parse_numeric_string(v) if k in _METRIC_KEYS else v) for k, v in metrics.items()}


def _bucket(harvest: dict[str, Any], name: str) -> list[Any]:
    status = harvest.get("is_status")
    items = status.get(name) if isinstance(status, dict) else None
    return list(items) if isinstance(items, list) else []


def _check_names(items: list[Any]) -> list[str]:
    names: list[str] = []
    for item in items:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and (usable := identifier(name.strip().upper())):
            names.append(usable)
    return names


def _failed_check_names(harvest: dict[str, Any]) -> list[str]:
    names = _check_names(_bucket(harvest, "fail"))
    top = harvest.get("fail")
    if isinstance(top, list):
        names += [n for n in _check_names(top) if n not in names]
    return names


class HeadlessGenomicRunner:
    """Two-tier (Q8) simulation orchestrator over per-account guarded clients."""

    def __init__(
        self,
        router: WQAccountRouter,
        client_factory: Callable[[str], SafeWqbSessionFacade],
        budget_mgr: BudgetManager,
        mirror: WQZoneCLedgerMirror,
        *,
        wqb_root: Path | None = None,
        max_parallel: int | None = None,
    ) -> None:
        """``max_parallel`` lowers the number of simulations at once that the policy allows."""
        module_guard.install_import_guard()
        self._router = router
        self._client_factory = client_factory
        self._budget = budget_mgr
        self._mirror = mirror
        router.read_usage_from(mirror.simulations_today)
        self._wqb_root = wqb_root
        self._alpha_lint = module_guard.load_pure_module("alpha_lint", wqb_root=wqb_root)
        self._research_v2 = module_guard.load_pure_module("research_v2", wqb_root=wqb_root)
        self._cache: dict[str, WQSimOutcome] = {}
        self._max_parallel = max_parallel
        self._slots: dict[str, SlotLimit] = {}
        self._tasks: list[_Task] = []
        self._active_keys: set[str] = set()
        self._stopping = False
        self._clients: dict[str, SafeWqbSessionFacade] = {}

    # ------------------------------------------------------------------ helpers

    def _client(self, alias: str) -> SafeWqbSessionFacade:
        client = self._clients.get(alias)
        if client is None:
            client = _assert_guarded(self._client_factory(alias))
            if client.account_alias != alias:
                raise PolicyViolationError(
                    f"client factory returned account {client.account_alias!r} for {alias!r}"
                )
            self._clients[alias] = client
        return client

    def lint_and_canonicalize(self, spec: WQCandidateSpec) -> tuple[bool, list[str], str]:
        """Return (ok, lint issues, canonical_key); never consumes simulation quota."""
        issues = list(self._alpha_lint.validate_alpha(spec.expression))
        try:
            settings = complete_settings(spec.settings)
        except SettingsError as exc:
            return False, [*issues, str(exc)], ""
        canon = self._research_v2.canonicalize(spec.expression, settings, settings["delay"])
        # Every setting is part of an alpha, whatever the pinned key covers.
        key = json.dumps([str(canon["canonical_key"]), settings], sort_keys=True)
        return not issues, issues, key

    def _slot_limit(self, alias: str) -> SlotLimit:
        if alias not in self._slots:
            allowed = self._router.get_account(alias).max_concurrent_sims
            if self._max_parallel is not None:
                allowed = min(allowed, self._max_parallel)
            self._slots[alias] = SlotLimit(allowed)
        return self._slots[alias]

    def _wake_waiting(self) -> None:
        """A slot or an expression became free: whoever waits for one looks again."""
        now = time.monotonic()
        for task in self._tasks:
            if task.due == math.inf or task.waits_for_slot:
                task.due = now

    def _simulate(self, task: _Task, client: SafeWqbSessionFacade) -> Steps[str]:
        """Send one simulation as soon as a slot is free and wait for its alpha.

        A returned Location means the simulation exists on BRAIN: the slot is used and the
        location is recorded before polling, whatever happens afterwards.
        """
        slots = self._slot_limit(client.account_alias)
        progress_url = yield from self._send(task, client, slots)
        try:
            alpha_id: str = yield from self._wait_for_alpha(client, progress_url)
            return alpha_id
        except _SimFailure as exc:
            if exc.final:
                task.closed.add(task.accepted[-1][1])
            text = f"{exc} {task.note()}"
            raise type(exc)(text, final=exc.final) from exc
        finally:
            slots.released()
            self._wake_waiting()

    def _send(self, task: _Task, client: SafeWqbSessionFacade, slots: SlotLimit) -> Steps[str]:
        """HTTP 429 only means that no slot is free: the candidate waits and is sent again."""
        alias = client.account_alias
        settings = complete_settings(task.spec.settings)
        while True:
            while (wait := slots.wait(time.monotonic())) > 0:
                task.waits_for_slot = True
                yield wait
            task.waits_for_slot = False
            if self._stopping:
                raise _SimFailure("Not sent, because the run stops after an error")
            if self._router.remaining_sim_quota(alias) <= 0:
                raise _SimFailure(f"Account {alias} has used its daily simulations")
            reservation = self._budget.reserve(
                BudgetRequest(request_id=f"wqsim-{uuid.uuid4().hex}", wq_sim_slots=1),
                campaign_id=task.campaign_id,
            )
            accepted = False
            try:
                progress_url = client.submit_simulation(task.spec.expression, settings)
                if progress_url != "RATE_LIMITED":
                    if not isinstance(progress_url, str) or not progress_url.strip():
                        text = client.request_error or "BRAIN returned no simulation Location"
                        if client.http_status == 401:
                            raise _SessionLost(f"Session expired. Run login again. {text}")
                        raise _SimFailure(text)
                    accepted = True
                    slots.accepted()
            finally:
                if not accepted:
                    self._budget.settle(reservation.reservation_id, BudgetDelta(), "CANCELLED")
            if accepted:
                break
            slots.refused(time.monotonic(), retry_after_seconds(client.retry_after))
        location = urlsplit(progress_url).path
        task.accepted.append((alias, location))
        try:
            try:
                self._mirror.record_simulation(
                    alias,
                    location,
                    accepted_at_utc=utc_now_iso(),
                    reservation_id=reservation.reservation_id,
                    campaign_id=task.campaign_id,
                    expression=task.spec.expression,
                    settings=settings,
                )
            finally:
                self._budget.settle(reservation.reservation_id, BudgetDelta(wq_sim_slots=1))
        except BaseException:
            slots.released()
            raise
        return str(progress_url)

    @staticmethod
    def _wait_for_alpha(client: SafeWqbSessionFacade, progress_url: str) -> Steps[str]:
        started = changed = time.monotonic()
        seen: object = None
        refused = 0
        while True:
            yield 0.0  # others get a turn before each request
            poll, ended = client.poll_once(progress_url)
            if ended:
                break
            now, wait = time.monotonic(), _POLL_INTERVAL_SEC
            if client.http_status in (401, 403):
                refused += 1
                # Another process may have logged in: read its session once, then give up. The
                # simulation is not cancelled, so its result can still be read later.
                if refused > 1 or not client.reload_session():
                    raise _SessionLost("Session expired. Run login again.")
            else:
                refused = 0
                if client.http_status is None or client.http_status >= 300:
                    wait = _POLL_ERROR_INTERVAL_SEC
                wait = max(wait, retry_after_seconds(client.retry_after) or 0.0)
            # No status is the queue, not a stall. Only the deadline ends that.
            mark = (poll.get("status"), poll.get("progress")) if poll else (None, None)
            if mark[0] is None or mark != seen:
                seen, changed = mark, now
            reason = None
            if now + wait - started > _POLL_DEADLINE_SEC:
                reason = f"no result after {now - started:.0f}s"
            elif now - changed >= _POLL_STALL_SEC:
                reason = f"no progress for {now - changed:.0f}s"
            if reason:
                client.cancel(progress_url)  # gives the slot back
                raise _SimFailure(f"Simulation TIMEOUT: {reason}")
            yield wait
        alpha_id = _alpha_id_of(poll)
        if alpha_id is not None:
            return alpha_id
        if not isinstance(poll, dict):
            raise _SimFailure("Invalid simulation poll response")
        failed = poll.get("status") in ("FAIL", "ERROR")
        detail = poll.get("message") or client.request_error
        if not detail and failed:
            detail = client.simulation_details(progress_url)
        status = identifier(poll.get("status")) or "without a status"
        raise _SimFailure(f"Simulation {status}: {detail or 'no usable alpha id'}", final=failed)

    def _tier1(self, task: _Task, account: str | None) -> Steps[PoliteReader | None]:
        settings = complete_settings(task.spec.settings)
        task.account = self._router.pick_tier1_sim_account(
            settings["region"], settings["delay"], account=account
        )
        client = self._client(task.account)
        try:
            task.alpha_id = yield from self._simulate(task, client)
        except _SimFailure as exc:
            task.metrics["error"] = str(exc)
            task.session_lost = isinstance(exc, _SessionLost)
            return None
        reader = PoliteReader(client, wait_sec=_ALPHA_WAIT_SEC, shared=True)
        task.state, task.metrics = yield from self._harvest(reader, task.alpha_id, settings)
        task.session_lost = reader.session_lost
        return reader

    @staticmethod
    def _harvest(
        reader: PoliteReader, alpha_id: str, requested: dict[str, Any]
    ) -> Steps[tuple[WQLifecycleState, dict[str, Any]]]:
        client = reader.client
        try:
            harvest = yield from reader.read_steps(lambda guarded: guarded.harvest_alpha(alpha_id))
        except BrainStopError as exc:
            return WQLifecycleState.SIMULATED, {"error": str(exc)}
        if not isinstance(harvest, dict) or not isinstance(harvest.get("metrics"), dict):
            error = client.request_error or "harvest returned no metrics"
            return WQLifecycleState.SIMULATED, {"error": error}
        # Another simulation than the one that was asked for proves nothing about this alpha.
        wrong = differences(requested, harvest["settings"]) if "settings" in harvest else []
        errored = _bucket(harvest, "error")
        failed = _failed_check_names(harvest)
        payload: dict[str, Any] = _normalize_metrics(dict(harvest["metrics"]))
        if failed or errored or wrong or has_fallback_marker(harvest) or client.request_error:
            payload["passed"] = False
        state, report = evaluate_tier1_metrics(alpha_id, client.account_alias, payload)
        if client.request_error:
            report["error"] = client.request_error
        elif wrong:
            report["error"] = client.explain("; ".join(wrong))
        elif errored:
            report["error"] = f"harvest is_status error checks: {_check_names(errored)}"
        report["failed_checks"] = failed
        # Always provisional right after a simulation. Only /check decides about them.
        report["pending_checks"] = _check_names(_bucket(harvest, "pending"))
        return state, report

    def _tier2(self, task: _Task, reader: PoliteReader) -> Steps[None]:
        spec, alpha_id = task.spec, task.alpha_id
        settings = complete_settings(spec.settings)
        rc_alias = self._router.pick_tier2_check_account(settings["region"])
        self._router.assert_tier2_allowed(rc_alias)
        client = self._client(rc_alias)
        if client.account_role != "research_consultant":
            raise PolicyViolationError(f"Tier-2 client {rc_alias!r} is not research_consultant")
        own_metrics = task.account == rc_alias
        state, metrics = task.state, task.metrics
        if not own_metrics:
            try:
                alpha_id = yield from self._simulate(task, client)
            except _SimFailure as exc:
                task.metrics["error"] = str(exc)
                task.session_lost = isinstance(exc, _SessionLost)
                task.tier2 = self._unverified(f"rc-unsimulated-{uuid.uuid4().hex[:8]}", rc_alias)
                return
            reader = PoliteReader(client, wait_sec=_ALPHA_WAIT_SEC, shared=True)
            state, metrics = yield from self._harvest(reader, alpha_id, settings)
        assert alpha_id is not None
        task.tier2 = yield from self._verdict(
            reader,
            alpha_id,
            settings,
            state,
            metrics,
            expression=spec.expression,
            own_metrics=own_metrics,
            sim_slots=1,
            campaign_id=task.campaign_id,
        )
        task.session_lost = reader.session_lost

    def _verdict(
        self,
        reader: PoliteReader,
        alpha_id: str,
        settings: dict[str, Any],
        state: WQLifecycleState,
        report: dict[str, Any],
        *,
        expression: str | None,
        own_metrics: bool,
        sim_slots: int,
        campaign_id: str,
    ) -> Steps[WQEvaluationResult]:
        """Read the correlations and the official checks, judge them and record one new row."""
        errors: list[str] = []
        if state is not WQLifecycleState.METRIC_CHECKED:
            errors.append(report.get("error") or f"Tier-1: {state.value}")
        # Correlations come first: asking for them starts the calculation that /check reports.
        client = reader.client
        correlations: dict[str, Correlation] = {}
        until = time.monotonic() + _CORRELATION_WAIT_SEC
        check: Any = None
        try:
            for kind in ("self", "prod"):
                try:
                    body = yield from reader.get_steps(
                        f"/alphas/{alpha_id}/correlations/{kind}", pending_until=until
                    )
                    correlations[kind] = parse_correlation(kind, body, alpha_id, client.explain)
                except BrainStopError:
                    raise
                except BrainReadError as exc:
                    errors.append(f"{kind} correlation: {exc}")
            check = yield from self._read_checks(reader, alpha_id, settings, errors)
        except BrainStopError as exc:
            errors.append(f"Stopped reading: {exc}")
        except BrainReadError as exc:
            errors.append(f"official checks: {exc}")
        # The raw body goes to the judge, which compares it with the requested simulation.
        metrics = None
        if own_metrics:
            metrics = {k.lower(): v for k, v in report.get("metrics", {}).items()}
            metrics["returns"] = metrics.pop("return", None)
        own, prod = correlations.get("self"), correlations.get("prod")
        result = evaluate_tier2_submission_checks(
            alpha_id,
            client.account_alias,
            "research_consultant",
            check,
            requested=settings,
            metrics=metrics,
            self_corr=own.value if own else None,
            prod_corr=prod.value if prod else None,
            self_peers=own.peers if own else (),
            verification_errors=tuple(errors),
        )
        result.report_summary["expression"] = expression
        result.report_summary["most_correlated"] = [
            {"alpha_id": peer, "correlation": value}
            for peer, value in (own.peers if own else ())[:_PEERS_SHOWN]
        ]
        if own and own.note:
            result.report_summary["self_corr_note"] = own.note
        self._mirror.record_evaluation(
            result,
            cost_calls=reader.requests + 2 * sim_slots,
            sim_slots_used=sim_slots,
            campaign_id=campaign_id,
        )
        return result

    @staticmethod
    def _read_checks(
        reader: PoliteReader, alpha_id: str, settings: dict[str, Any], errors: list[str]
    ) -> Steps[Any]:
        """/check, read again within the time of this alpha while only a correlation is open."""
        path = f"/alphas/{alpha_id}/check"
        check = yield from reader.get_steps(path)
        while (
            read_check_response(check, alpha_id, settings).waits_for_correlation
            and reader.remaining() > _RECHECK_INTERVAL_SEC
        ):
            yield _RECHECK_INTERVAL_SEC
            try:
                check = yield from reader.get_steps(path)
            except BrainReadError as exc:
                errors.append(f"repeated check: {exc}")
                break  # still PENDING, which can never become SUBMITTABLE
        return check

    def check_existing(
        self, alpha_id: str, *, account: str, settings: dict[str, Any] | None, campaign_id: str
    ) -> tuple[WQEvaluationResult, dict[str, Any]]:
        """Judge an alpha that is already on BRAIN. Uses no simulation slot.

        Without ``settings`` (nobody wrote down what was requested) its own grid is used.
        """
        if not _ALPHA_ID.fullmatch(alpha_id):
            raise PolicyViolationError("alpha id must be 1 to 32 ASCII letters or digits")
        self._router.assert_tier2_allowed(account)
        if settings is not None:
            self._assert_check_route(account, str(settings["region"]))
        client = self._client(account)
        reader = PoliteReader(client, wait_sec=_ALPHA_WAIT_SEC, shared=True)
        alpha = reader.get(f"/alphas/{alpha_id}")
        actual = alpha.get("settings") if isinstance(alpha, dict) else None
        if not isinstance(actual, dict) or alpha.get("id") != alpha_id:
            raise PolicyViolationError(f"BRAIN returned no settings for alpha {alpha_id}")
        if alpha.get("type") != "REGULAR":
            raise PolicyViolationError("Only REGULAR alphas are judged, and this is another type")
        if settings is None:
            settings = {key: actual.get(key) for key in GRID_KEYS}
            self._assert_check_route(account, str(settings["region"]))
        # The policy depends on the grid, so a wrong option must not pick another grid's rules.
        if wrong := differences(settings, actual):
            raise PolicyViolationError(client.explain(f"Alpha {alpha_id}: {'; '.join(wrong)}"))
        code = alpha.get("regular")
        code = code.get("code") if isinstance(code, dict) else code
        state, report = run_steps(self._harvest(reader, alpha_id, settings))
        result = run_steps(
            self._verdict(
                reader,
                alpha_id,
                settings,
                state,
                report,
                expression=client.explain(code) if isinstance(code, str) else None,
                own_metrics=True,
                sim_slots=0,
                campaign_id=campaign_id,
            )
        )
        return result, report

    def _assert_check_route(self, account: str, region: str) -> None:
        self._router.assert_tier2_allowed(account)
        if account != self._router.pick_tier2_check_account(region):
            raise PolicyViolationError("Account is not the configured Tier-2 route")

    @staticmethod
    def _unverified(alpha_id: str, alias: str) -> WQEvaluationResult:
        # Fail closed: a Tier-2 simulation that never completed is CHECK_UNVERIFIED, not a pass.
        return evaluate_tier2_submission_checks(alpha_id, alias, "research_consultant", None)

    # ------------------------------------------------------------------ batch

    def run_batch(
        self,
        candidates: list[WQCandidateSpec],
        *,
        campaign_id: str,
        check_account: str | None = None,
    ) -> list[WQSimOutcome]:
        """All outcomes in the order of the candidates."""
        outcomes = list(
            self.iter_batch(candidates, campaign_id=campaign_id, check_account=check_account)
        )
        order = {id(spec): number for number, spec in enumerate(candidates)}
        return sorted(outcomes, key=lambda outcome: order[id(outcome.candidate)])

    def _run(self, task: _Task, account: str | None) -> Steps[None]:
        """Everything that happens to one candidate. Its results are written into the task."""
        spec = task.spec
        if account is not None:
            self._assert_check_route(account, spec.settings.get("region", "USA"))
        ok, issues, key = self.lint_and_canonicalize(spec)
        if not ok:
            task.state, task.metrics = WQLifecycleState.GENERATED, {"lint_issues": issues}
            return
        while key in self._active_keys:  # the same alpha is running, so its result is reused
            yield math.inf
        if (cached := self._cache.get(key)) is not None:
            task.account, task.alpha_id = cached.tier1_account, cached.tier1_alpha_id
            task.state, task.metrics = cached.tier1_state, dict(cached.tier1_metrics)
            task.cache_hit = True  # without a verdict: SUBMITTABLE never comes from the cache
            return
        self._active_keys.add(key)
        try:
            reader = yield from self._tier1(task, account)
            # Diagnostic checks on a consultant's own simulation also show failed metrics.
            judged = task.state is WQLifecycleState.METRIC_CHECKED or account is not None
            if reader is not None and judged:
                yield from self._tier2(task, reader)
            self._close_locations(task)
            if "error" not in task.metrics:
                self._cache[key] = replace(
                    task.outcome(),
                    tier1_metrics=dict(task.metrics),
                    tier2_result=None,
                    sim_slots_consumed=0,
                )
        finally:
            self._active_keys.discard(key)
            self._wake_waiting()

    def _close_locations(self, task: _Task) -> None:
        """Record which simulations need no second look. The others stay open for recover."""
        unread = task.tier2 is not None and "verification_errors" in task.tier2.report_summary
        complete = "error" not in task.metrics and not unread
        result = task.tier2
        state = task.state if result is None else result.lifecycle_state
        for alias, location in task.accepted:
            own = result is not None and result.account_alias == alias
            if complete or location in task.closed:
                task.closed.add(location)
                self._mirror.record_simulation_finished(
                    alias,
                    location,
                    alpha_id=result.alpha_id if own and result and complete else task.alpha_id,
                    state=state.value,
                    campaign_id=task.campaign_id,
                )

    def _room(self, account: str | None) -> float:
        """Seconds until the next candidate may be asked for. Late, so that it can use results."""
        if any(task.waits_for_slot for task in self._tasks):
            return math.inf
        return 0.0 if account is None else self._slot_limit(account).wait(time.monotonic())

    def _advance(self, batch: _Batch) -> list[WQSimOutcome]:
        """One request of the candidate whose turn it is, one new candidate, or one pause."""
        now = time.monotonic()
        if ready := [task for task in self._tasks if task.due <= now]:
            return self._step(batch, min(ready, key=lambda task: (task.due, task.number)))
        room = self._room(batch.account) if batch.open and not batch.resting else math.inf
        if room <= 0:
            spec = next(batch.source, _END)
            if spec is _END or (spec is None and not self._tasks):
                batch.open = False
            elif spec is None:
                batch.resting = True
            else:
                batch.started += 1
                task = _Task(batch.started, spec, batch.campaign_id, now)
                task.steps = self._run(task, batch.account)
                self._tasks.append(task)
            return []
        wake = min([now + room, *(task.due for task in self._tasks)])
        if wake == math.inf:
            raise RuntimeError("every candidate waits for another one")
        time.sleep(wake - now)
        return []

    def _step(self, batch: _Batch, task: _Task) -> list[WQSimOutcome]:
        """Continue one candidate until it waits again. Its outcome once it is finished."""
        try:
            task.due = time.monotonic() + next(task.steps)
            return []
        except StopIteration:
            self._tasks.remove(task)
        except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001  _halt keeps it for later
            self._tasks.remove(task)
            if not task.accepted:
                return self._halt(batch, exc)
            text = self._client(task.accepted[-1][0]).explain(str(exc))
            own = self._unfinished(task, f"{type(exc).__name__}: {text}")
            if isinstance(exc, KeyboardInterrupt):
                exc.add_note(task.note())
                return [own, *self._halt(batch, exc)]
            error = PolicyViolationError(own.tier1_metrics["error"])
            error.__cause__ = exc
            return [own, *self._halt(batch, error)]
        if not task.session_lost:
            return [task.outcome()]
        open_places = [
            location
            for owner in (task, *self._tasks)
            for _, location in owner.accepted
            if location not in owner.closed
        ]
        text = "Session expired. Run login again."
        if open_places:
            text += (
                f" Without a full result: {', '.join(open_places)}. The recover command reads them"
            )
        return [task.outcome(), *self._halt(batch, PolicyViolationError(text), at_once=True)]

    @staticmethod
    def _unfinished(task: _Task, reason: str) -> WQSimOutcome:
        task.metrics["error"] = f"{reason} {task.note()}"
        task.metrics["unfinished"] = True
        return task.outcome()

    def _halt(
        self, batch: _Batch, exc: BaseException, *, at_once: bool = False
    ) -> list[WQSimOutcome]:
        """Start nothing new. Running simulations finish, unless ``at_once`` or interrupted."""
        interrupted = isinstance(exc, KeyboardInterrupt)
        if batch.stop is None or interrupted:
            batch.stop = exc
        batch.open = False
        self._stopping = True
        lost = []
        for task in list(self._tasks):
            if task.accepted and not (at_once or interrupted):
                continue
            # What BRAIN has not accepted has cost nothing and is no trial.
            task.steps.close()
            self._tasks.remove(task)
            if task.accepted:
                lost.append(self._unfinished(task, "Not finished: the run was stopped"))
                if interrupted:
                    exc.add_note(task.note())
        self._wake_waiting()
        return lost

    def iter_batch(
        self,
        candidates: Iterable[WQCandidateSpec | None],
        *,
        campaign_id: str,
        check_account: str | None = None,
    ) -> Generator[WQSimOutcome, None, None]:
        """Outcomes in the order in which they finish, with several simulations at once.

        A candidate is asked for only when it can be sent. None means that there is none before
        the next outcome. After an error nothing new starts, the running simulations finish, and
        then the error is raised. After an interrupt or a lost session every running simulation
        is returned at once with ``error`` and its location.
        """
        if self._tasks:
            raise PolicyViolationError("This runner is already working on another batch")
        batch = _Batch(iter(candidates), campaign_id, check_account)
        self._stopping = False
        try:
            while batch.open or self._tasks:
                try:
                    finished = self._advance(batch)
                except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001  raised below
                    finished = self._halt(batch, exc)
                for outcome in finished:
                    batch.resting = False
                    try:
                        yield outcome
                    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001  raised below
                        finished += self._halt(batch, exc)  # read by this same loop
            if batch.stop is not None:
                raise batch.stop
        finally:
            for task in self._tasks:
                task.steps.close()
            self._tasks.clear()

    # ------------------------------------------------------------------ recovery

    def recover(self, account: str) -> list[dict[str, Any]]:
        """Read every accepted simulation without a recorded result. Uses no simulation."""
        self._router.assert_tier2_allowed(account)
        client = self._client(account)
        rows: list[dict[str, Any]] = []
        stopped: str | None = None
        for sim in self._mirror.open_simulations(account):
            row: dict[str, Any] = {
                "location": sim.location,
                "accepted_at_utc": sim.accepted_at_utc,
                "campaign_id": sim.campaign_id,
                "expression": sim.expression,
            }
            rows.append(row)
            if stopped is None:
                try:
                    row |= self._recover_one(client, sim)
                    continue
                except BrainStopError as exc:
                    stopped = str(exc)
                except PolicyViolationError as exc:
                    row |= {"status": "NOT_READABLE", "reason": str(exc)}
                    continue
            row |= {"status": "NOT_READ", "reason": stopped}
        return rows

    def _recover_one(self, client: SafeWqbSessionFacade, sim: OpenSimulation) -> dict[str, Any]:
        alias = client.account_alias
        reader = PoliteReader(client, wait_sec=_RECOVER_WAIT_SEC)
        try:
            body = reader.get(sim.location, pending_until=time.monotonic())
        except BrainStopError:
            raise
        except BrainReadError:
            if client.http_status is not None and client.http_status < 300 and client.retry_after:
                return {"status": "RUNNING"}
            raise
        status = body.get("status") if isinstance(body, dict) else None
        if status in ("FAIL", "ERROR"):
            self._mirror.record_simulation_finished(
                alias, sim.location, alpha_id=None, state=status, campaign_id=sim.campaign_id
            )
            reason = client.explain(body.get("message")) or client.simulation_details(sim.location)
            return {"status": "FAILED", "reason": reason}
        alpha_id = _alpha_id_of(body)
        if alpha_id is None:
            return {"status": "RUNNING" if status is None else "NOT_READABLE"}
        known = self._mirror.has_official_check(alpha_id, alias)
        found: dict[str, Any] = {"status": "ALREADY_RECORDED", "alpha_id": alpha_id}
        state = "RECORDED"
        if not known:
            result, report = self.check_existing(
                alpha_id, account=alias, settings=sim.settings, campaign_id=sim.campaign_id
            )
            summary, state = result.report_summary, result.lifecycle_state.value
            found |= {
                "status": "JUDGED",
                "expression": summary["expression"],
                "lifecycle_state": state,
                "reason": summary["reason"],
                "metrics": report.get("metrics", {}),
            }
            if "verification_errors" in summary:
                return found | {"status": "INCOMPLETE"}  # stays open for another try
        self._mirror.record_simulation_finished(
            alias, sim.location, alpha_id=alpha_id, state=state, campaign_id=sim.campaign_id
        )
        return found
