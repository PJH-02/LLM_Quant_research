"""W0.5 headless 0-LLM runner: two-tier WorldQuant simulation without any web server.

Reuses the pure GenomicWQB lint/canonicalisation modules through ``module_guard`` (R-22) and
drives the Tier-1 (multi-account) -> Tier-2 (research_consultant only) flow of 06 §8.1.
Every client must be a :class:`SafeWqbSessionFacade`; nothing here can reach the BRAIN
submission endpoint (UD-04 / D-16 / R-28), and a Tier-2 result is never cached into a grant.
"""

from __future__ import annotations

import math
import re
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.brain_reads import (
    BrainReadError,
    BrainStopError,
    Correlation,
    PoliteReader,
    parse_correlation,
)
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade
from core.budget import BudgetManager
from core.clock import utc_now_iso
from core.contracts import WQLifecycleState
from core.exceptions import PolicyViolationError
from core.schemas import BudgetDelta, BudgetRequest
from silos.worldquant.account_router import WQAccountRouter
from silos.worldquant.check_response import (
    has_fallback_marker,
    identifier,
    read_check_response,
)
from silos.worldquant.judge import (
    WQEvaluationResult,
    evaluate_tier1_metrics,
    evaluate_tier2_submission_checks,
)
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror

__all__ = ["HeadlessGenomicRunner", "WQCandidateSpec", "WQSimOutcome"]

_NO_ACCOUNT = "-"
_DEFAULT_GRID: dict[str, Any] = {"region": "USA", "delay": 1}
_ALPHA_ID = re.compile(r"[A-Za-z0-9]{1,32}", re.ASCII)
_ALPHA_WAIT_SEC = 240.0  # every read of one alpha together
_CORRELATION_WAIT_SEC = 120.0  # part of it that both correlations may take to calculate
_RECHECK_INTERVAL_SEC = 15.0
_PEERS_SHOWN = 5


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
    """A simulation that produced no usable result (kept distinct from policy errors)."""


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
    ) -> None:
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
        # Locations of every simulation that BRAIN accepted. All slot numbers come from here.
        self._accepted: list[str] = []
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
        delay = spec.settings.get("delay", 1)
        canon = self._research_v2.canonicalize(spec.expression, spec.settings, delay)
        return (not issues, issues, str(canon["canonical_key"]))

    def _simulate(
        self, client: SafeWqbSessionFacade, spec: WQCandidateSpec, campaign_id: str
    ) -> str:
        """Reserve one slot, run the simulation and settle the lease in every outcome.

        A returned Location means the simulation exists on BRAIN: the slot is used and the
        location is recorded before polling, whatever happens afterwards.
        """
        alias = client.account_alias
        if self._router.remaining_sim_quota(alias) <= 0:
            raise _SimFailure(f"Account {alias} has used its daily simulations")
        reservation = self._budget.reserve(
            BudgetRequest(request_id=f"wqsim-{uuid.uuid4().hex}", wq_sim_slots=1),
            campaign_id=campaign_id,
        )
        accepted = False
        try:
            settings = _DEFAULT_GRID | spec.settings
            progress_url = client.submit_simulation(spec.expression, settings)
            if progress_url == "RATE_LIMITED":
                raise _SimFailure("BRAIN concurrency or rate limit (HTTP 429). Retry later.")
            if not isinstance(progress_url, str) or not progress_url.strip():
                raise _SimFailure(client.request_error or "BRAIN returned no simulation Location")
            accepted = True
        finally:
            if not accepted:
                self._budget.settle(reservation.reservation_id, BudgetDelta(), "CANCELLED")
        accepted_at = utc_now_iso()
        location = urlsplit(progress_url).path
        self._accepted.append(location)
        note = f"(accepted by BRAIN as {location}, 1 slot used)"
        try:
            try:
                self._mirror.record_simulation(
                    alias,
                    location,
                    accepted_at_utc=accepted_at,
                    reservation_id=reservation.reservation_id,
                    campaign_id=campaign_id,
                )
            finally:
                self._budget.settle(reservation.reservation_id, BudgetDelta(wq_sim_slots=1))
            return self._wait_for_alpha(client, progress_url)
        except _SimFailure as exc:
            raise _SimFailure(f"{exc} {note}") from exc
        except Exception as exc:
            text = f"{type(exc).__name__}: {client.explain(str(exc))}"
            raise PolicyViolationError(f"{text} {note}") from exc
        except BaseException as exc:
            exc.add_note(note)
            raise

    @staticmethod
    def _wait_for_alpha(client: SafeWqbSessionFacade, progress_url: str) -> str:
        poll = client.poll(progress_url)
        alpha_id = _alpha_id_of(poll)
        if alpha_id is not None:
            return alpha_id
        if not isinstance(poll, dict):
            raise _SimFailure("Invalid simulation poll response")
        detail = poll.get("message") or client.request_error
        if not detail and poll.get("status") in ("FAIL", "ERROR"):
            detail = client.simulation_details(progress_url)
        detail = detail or "no usable alpha id"
        if "auth dead" in str(detail):
            detail = "Session expired. Run login again."
        status = identifier(poll.get("status")) or "without a status"
        raise _SimFailure(f"Simulation {status}: {detail}")

    def _tier1(
        self, spec: WQCandidateSpec, campaign_id: str, account: str | None
    ) -> tuple[str, str | None, WQLifecycleState, dict[str, Any], PoliteReader | None]:
        region = str(spec.settings.get("region", "USA"))
        delay = int(spec.settings.get("delay", 1))
        alias = self._router.pick_tier1_sim_account(region, delay, account=account)
        client = self._client(alias)
        try:
            alpha_id = self._simulate(client, spec, campaign_id)
        except _SimFailure as exc:
            return alias, None, WQLifecycleState.SYNTAX_VALID, {"error": str(exc)}, None
        reader = PoliteReader(client, wait_sec=_ALPHA_WAIT_SEC, shared=True)
        state, report = self._harvest(reader, alpha_id)
        return alias, alpha_id, state, report, reader

    @staticmethod
    def _harvest(reader: PoliteReader, alpha_id: str) -> tuple[WQLifecycleState, dict[str, Any]]:
        client = reader.client
        try:
            harvest = reader.read(lambda guarded: guarded.harvest_alpha(alpha_id))
        except BrainStopError as exc:
            return WQLifecycleState.SIMULATED, {"error": str(exc)}
        if not isinstance(harvest, dict) or not isinstance(harvest.get("metrics"), dict):
            error = client.request_error or "harvest returned no metrics"
            return WQLifecycleState.SIMULATED, {"error": error}
        errored = _bucket(harvest, "error")
        failed = _failed_check_names(harvest)
        payload: dict[str, Any] = _normalize_metrics(dict(harvest["metrics"]))
        if failed or errored or has_fallback_marker(harvest) or client.request_error:
            payload["passed"] = False
        state, report = evaluate_tier1_metrics(alpha_id, client.account_alias, payload)
        if client.request_error:
            report["error"] = client.request_error
        elif errored:
            report["error"] = f"harvest is_status error checks: {_check_names(errored)}"
        report["failed_checks"] = failed
        # Always provisional right after a simulation. Only /check decides about them.
        report["pending_checks"] = _check_names(_bucket(harvest, "pending"))
        return state, report

    def _tier2(
        self,
        spec: WQCandidateSpec,
        campaign_id: str,
        alias: str,
        alpha_id: str,
        state: WQLifecycleState,
        report: dict[str, Any],
        reader: PoliteReader,
    ) -> WQEvaluationResult:
        region = str(spec.settings.get("region", "USA"))
        rc_alias = self._router.pick_tier2_check_account(region)
        self._router.assert_tier2_allowed(rc_alias)
        client = self._client(rc_alias)
        if client.account_role != "research_consultant":
            raise PolicyViolationError(f"Tier-2 client {rc_alias!r} is not research_consultant")
        if alias != rc_alias:
            try:
                alpha_id = self._simulate(client, spec, campaign_id)
            except _SimFailure as exc:
                report["error"] = str(exc)
                unsimulated = f"rc-unsimulated-{uuid.uuid4().hex[:8]}"
                return self._unverified(unsimulated, rc_alias)
            reader = PoliteReader(client, wait_sec=_ALPHA_WAIT_SEC, shared=True)
        return self._verdict(
            reader,
            alpha_id,
            _DEFAULT_GRID | spec.settings,
            state,
            report,
            expression=spec.expression,
            own_metrics=alias == rc_alias,
            sim_slots=1,
            campaign_id=campaign_id,
        )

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
    ) -> WQEvaluationResult:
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
                    body = reader.get(
                        f"/alphas/{alpha_id}/correlations/{kind}", pending_until=until
                    )
                    correlations[kind] = parse_correlation(kind, body, alpha_id, client.explain)
                except BrainStopError:
                    raise
                except BrainReadError as exc:
                    errors.append(f"{kind} correlation: {exc}")
            check = self._read_checks(reader, alpha_id, settings, errors)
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
    ) -> Any:
        """/check, read again within the time of this alpha while only a correlation is open."""
        path = f"/alphas/{alpha_id}/check"
        check = reader.get(path)
        while (
            read_check_response(check, alpha_id, settings).waits_for_correlation
            and reader.remaining() > _RECHECK_INTERVAL_SEC
        ):
            time.sleep(_RECHECK_INTERVAL_SEC)
            try:
                check = reader.get(path)
            except BrainReadError as exc:
                errors.append(f"repeated check: {exc}")
                break  # still PENDING, which can never become SUBMITTABLE
        return check

    def check_existing(
        self, alpha_id: str, *, account: str, settings: dict[str, Any], campaign_id: str
    ) -> tuple[WQEvaluationResult, dict[str, Any]]:
        """Judge an alpha that is already on BRAIN. Uses no simulation slot."""
        if not _ALPHA_ID.fullmatch(alpha_id):
            raise PolicyViolationError("alpha id must be 1 to 32 ASCII letters or digits")
        self._assert_check_route(account, str(settings["region"]))
        client = self._client(account)
        reader = PoliteReader(client, wait_sec=_ALPHA_WAIT_SEC, shared=True)
        alpha = reader.get(f"/alphas/{alpha_id}")
        actual = alpha.get("settings") if isinstance(alpha, dict) else None
        if not isinstance(actual, dict) or alpha.get("id") != alpha_id:
            raise PolicyViolationError(f"BRAIN returned no settings for alpha {alpha_id}")
        if alpha.get("type") != "REGULAR":
            raise PolicyViolationError("Only REGULAR alphas are judged, and this is another type")
        # The policy depends on the grid, so a wrong option must not pick another grid's rules.
        for key, wanted in settings.items():
            if type(actual.get(key)) is not type(wanted) or actual[key] != wanted:
                raise PolicyViolationError(f"Alpha {alpha_id} has another {key} than {wanted!r}")
        code = alpha.get("regular")
        code = code.get("code") if isinstance(code, dict) else code
        state, report = self._harvest(reader, alpha_id)
        result = self._verdict(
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
        return list(
            self.iter_batch(candidates, campaign_id=campaign_id, check_account=check_account)
        )

    def iter_batch(
        self,
        candidates: list[WQCandidateSpec],
        *,
        campaign_id: str,
        check_account: str | None = None,
    ) -> Iterator[WQSimOutcome]:
        """One outcome at a time, so that a later error cannot take an earlier one with it.

        If an accepted simulation raises, its outcome comes first, with ``error`` and without a
        verdict. The next step of the iterator raises the error itself.
        """
        for spec in candidates:
            if check_account is not None:
                self._assert_check_route(check_account, spec.settings.get("region", "USA"))
            ok, issues, key = self.lint_and_canonicalize(spec)
            if not ok:
                yield WQSimOutcome(
                    candidate=spec,
                    tier1_account=_NO_ACCOUNT,
                    tier1_alpha_id=None,
                    tier1_state=WQLifecycleState.GENERATED,
                    tier1_metrics={"lint_issues": issues},
                    tier2_result=None,
                    cache_hit=False,
                    sim_slots_consumed=0,
                )
                continue
            cached = self._cache.get(key)
            if cached is not None:
                yield WQSimOutcome(
                    candidate=spec,
                    tier1_account=cached.tier1_account,
                    tier1_alpha_id=cached.tier1_alpha_id,
                    tier1_state=cached.tier1_state,
                    tier1_metrics=dict(cached.tier1_metrics),
                    tier2_result=None,  # never re-grant SUBMITTABLE from cache
                    cache_hit=True,
                    sim_slots_consumed=0,
                )
                continue
            start = len(self._accepted)
            alias, alpha_id = _NO_ACCOUNT, None
            state, metrics = WQLifecycleState.SYNTAX_VALID, dict[str, Any]()
            tier2: WQEvaluationResult | None = None
            failure: BaseException | None = None
            try:
                alias, alpha_id, state, metrics, reader = self._tier1(
                    spec, campaign_id, check_account
                )
                # Diagnostic checks on a consultant's own simulation also show failed metrics.
                judged = state is WQLifecycleState.METRIC_CHECKED or check_account is not None
                if alpha_id and reader and judged:
                    tier2 = self._tier2(spec, campaign_id, alias, alpha_id, state, metrics, reader)
            except (Exception, KeyboardInterrupt) as exc:
                if len(self._accepted) == start:
                    raise
                failure = exc
                metrics["error"] = f"{type(exc).__name__}: {exc}"
            locations = self._accepted[start:]
            if "error" in metrics and locations:
                metrics["locations"] = locations
            outcome = WQSimOutcome(
                candidate=spec,
                tier1_account=alias,
                tier1_alpha_id=alpha_id,
                tier1_state=state,
                tier1_metrics=metrics,
                tier2_result=tier2,
                cache_hit=False,
                sim_slots_consumed=len(locations),
            )
            if "error" not in metrics:
                self._cache[key] = replace(
                    outcome, tier1_metrics=dict(metrics), tier2_result=None, sim_slots_consumed=0
                )
            yield outcome
            if failure is not None:
                raise failure
