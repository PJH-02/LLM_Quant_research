"""W0.5 headless 0-LLM runner: two-tier WorldQuant simulation without any web server.

Reuses the pure GenomicWQB lint/canonicalisation modules through ``module_guard`` (R-22) and
drives the Tier-1 (multi-account) -> Tier-2 (research_consultant only) flow of 06 §8.1.
Every client must be a :class:`SafeWqbSessionFacade`; nothing here can reach the BRAIN
submission endpoint (UD-04 / D-16 / R-28), and a Tier-2 result is never cached into a grant.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade
from core.budget import BudgetManager
from core.contracts import WQLifecycleState
from core.exceptions import PolicyViolationError
from core.schemas import BudgetDelta, BudgetRequest
from silos.worldquant.account_router import WQAccountRouter
from silos.worldquant.judge import (
    WQEvaluationResult,
    evaluate_tier1_metrics,
    evaluate_tier2_submission_checks,
)
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror

__all__ = ["HeadlessGenomicRunner", "WQCandidateSpec", "WQSimOutcome"]

_NO_ACCOUNT = "-"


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
    if isinstance(alpha, str) and alpha.strip():
        return alpha
    return None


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


_FALLBACK_FLAG_KEYS = frozenset({"is_summary_fallback", "summary_fallback", "fallback"})
_FALLBACK_FALSE_LITERALS = frozenset({"false", "0", "no", "off", "none", "null", ""})


def _flag_is_explicitly_false(value: object) -> bool:
    if value is None or value is False:
        return True
    if isinstance(value, int | float) and not isinstance(value, bool):
        return value == 0
    return isinstance(value, str) and value.strip().lower() in _FALLBACK_FALSE_LITERALS


def _has_fallback_marker(node: object) -> bool:
    """Fail-closed UD-04 scan: any embedded summary-fallback marker, at any depth, wins.

    Only an explicit false-like literal clears a flag; truthy or ambiguous encodings
    (``"true"``, ``1``, objects, lists) count as fallback. The walk is iterative with a
    visited-container set, so cyclic payloads and arbitrarily deep nesting terminate
    without growing the Python call stack.
    """
    stack: list[object] = [node]
    visited: set[int] = set()
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if id(current) in visited:
                continue
            visited.add(id(current))
            for key, value in current.items():
                name = str(key).strip().lower()
                if name in _FALLBACK_FLAG_KEYS and not _flag_is_explicitly_false(value):
                    return True
                if name == "fallback_reason" and not _flag_is_explicitly_false(value):
                    return True
                if (
                    name == "source"
                    and isinstance(value, str)
                    and value.strip().upper() == "FALLBACK"
                ):
                    return True
                if isinstance(value, dict | list | tuple):
                    stack.append(value)
        elif isinstance(current, list | tuple):
            if id(current) in visited:
                continue
            visited.add(id(current))
            stack.extend(item for item in current if isinstance(item, dict | list | tuple))
    return False


def _bucket(harvest: dict[str, Any], name: str) -> list[Any]:
    status = harvest.get("is_status")
    items = status.get(name) if isinstance(status, dict) else None
    return list(items) if isinstance(items, list) else []


def _check_names(items: list[Any]) -> list[str]:
    names: list[str] = []
    for item in items:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip():
            names.append(name.strip().upper())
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
        self._wqb_root = wqb_root
        self._alpha_lint = module_guard.load_pure_module("alpha_lint", wqb_root=wqb_root)
        self._research_v2 = module_guard.load_pure_module("research_v2", wqb_root=wqb_root)
        self._cache: dict[str, WQSimOutcome] = {}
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
        """Reserve one slot, run the simulation and settle the lease in every outcome."""
        alias = client.account_alias
        reservation = self._budget.reserve(
            BudgetRequest(request_id=f"wqsim-{uuid.uuid4().hex}", wq_sim_slots=1),
            campaign_id=campaign_id,
        )
        settled = False
        try:
            settings = dict(spec.settings)
            settings.setdefault("region", "USA")
            settings.setdefault("delay", 1)
            progress_url = client.submit_simulation(spec.expression, settings)
            if progress_url == "RATE_LIMITED":
                raise _SimFailure("BRAIN concurrency or rate limit (HTTP 429). Retry later.")
            if not isinstance(progress_url, str) or not progress_url.strip():
                raise _SimFailure(client.request_error or "BRAIN returned no simulation Location")
            poll = client.poll(progress_url)
            alpha_id = _alpha_id_of(poll)
            if alpha_id is None:
                if not isinstance(poll, dict):
                    raise _SimFailure("Invalid simulation poll response")
                detail = poll.get("message") or client.request_error or "no alpha id"
                if "auth dead" in str(detail):
                    detail = "Session expired. Run login again."
                raise _SimFailure(f"Simulation {poll.get('status')}: {detail}")
            self._budget.settle(reservation.reservation_id, BudgetDelta(wq_sim_slots=1))
            settled = True
            self._router.record_sim_usage(alias, 1)
            return alpha_id
        finally:
            if not settled:
                self._budget.settle(reservation.reservation_id, BudgetDelta(), "CANCELLED")

    def _tier1(
        self, spec: WQCandidateSpec, campaign_id: str, account: str | None
    ) -> tuple[str, str | None, WQLifecycleState, dict[str, Any], int]:
        region = str(spec.settings.get("region", "USA"))
        delay = int(spec.settings.get("delay", 1))
        alias = self._router.pick_tier1_sim_account(region, delay, account=account)
        client = self._client(alias)
        try:
            alpha_id = self._simulate(client, spec, campaign_id)
        except _SimFailure as exc:
            return alias, None, WQLifecycleState.SYNTAX_VALID, {"error": str(exc)}, 0
        harvest = client.harvest_alpha(alpha_id)
        if not isinstance(harvest, dict) or not isinstance(harvest.get("metrics"), dict):
            return (
                alias,
                alpha_id,
                WQLifecycleState.SIMULATED,
                {"error": client.request_error or "harvest returned no metrics"},
                1,
            )
        errored = _bucket(harvest, "error")
        pending = _bucket(harvest, "pending")
        failed = _failed_check_names(harvest)
        payload: dict[str, Any] = _normalize_metrics(dict(harvest["metrics"]))
        if failed or errored or pending or _has_fallback_marker(harvest) or client.request_error:
            payload["passed"] = False
        state, report = evaluate_tier1_metrics(alpha_id, alias, payload)
        if client.request_error:
            report["error"] = client.request_error
        elif errored or pending:
            kind = "error" if errored else "pending"
            report["error"] = f"harvest is_status {kind} checks: {_check_names(errored or pending)}"
        report["failed_checks"] = failed
        return alias, alpha_id, state, report, 1

    def _tier2(
        self,
        spec: WQCandidateSpec,
        campaign_id: str,
        alias: str,
        alpha_id: str,
        state: WQLifecycleState,
        report: dict[str, Any],
    ) -> tuple[WQEvaluationResult, int]:
        region = str(spec.settings.get("region", "USA"))
        rc_alias = self._router.pick_tier2_check_account(region)
        self._router.assert_tier2_allowed(rc_alias)
        client = self._client(rc_alias)
        if client.account_role != "research_consultant":
            raise PolicyViolationError(f"Tier-2 client {rc_alias!r} is not research_consultant")
        extra_slots = 0
        if alias != rc_alias:
            try:
                alpha_id = self._simulate(client, spec, campaign_id)
            except _SimFailure as exc:
                report["error"] = str(exc)
                return self._unverified(f"rc-unsimulated-{uuid.uuid4().hex[:8]}", rc_alias), 0
            extra_slots = 1
        errors = []
        if state is not WQLifecycleState.METRIC_CHECKED:
            errors.append(report.get("error") or f"Tier-1: {state.value}")
        check = client.check_alpha(alpha_id)
        if not isinstance(check, dict):
            errors.append(client.request_error or "No official check response")
            check = {}
        correlations: dict[str, float | None] = {}
        for name, read in (
            ("self", client.read_self_correlation),
            ("prod", client.read_prod_correlation),
        ):
            value = read(alpha_id)
            if (
                client.request_error
                or type(value) not in (float, int)
                or not math.isfinite(value)
                or not -1 <= value <= 1
            ):
                errors.append(f"{name} correlation: {client.request_error or 'unverified'}")
                value = None
            elif value >= 0.70:
                errors.append(f"{name} correlation requires review (>= 0.70)")
            correlations[name] = value
        # Never manufacture required_checks or replace /check with provisional harvest checks.
        context = {key: spec.settings.get(key) for key in ("region", "universe", "delay")}
        if alias == rc_alias:
            context.update({k.lower(): v for k, v in report.get("metrics", {}).items()})
            context["returns"] = context.pop("return", None)
        evidence = {**check, **context, "settings": check.get("settings", spec.settings)}
        result = evaluate_tier2_submission_checks(
            alpha_id,
            rc_alias,
            "research_consultant",
            evidence,
            is_summary_fallback=_has_fallback_marker(check),
            self_corr=correlations["self"],
            prod_corr=correlations["prod"],
            verification_errors=tuple(errors),
        )
        result.report_summary["expression"] = spec.expression
        self._mirror.record_evaluation(
            result,
            cost_calls=5 + int(alias == rc_alias),
            sim_slots_used=1,
            campaign_id=campaign_id,
        )
        return result, extra_slots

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
        outcomes: list[WQSimOutcome] = []
        for spec in candidates:
            if check_account is not None:
                self._router.assert_tier2_allowed(check_account)
                if check_account != self._router.pick_tier2_check_account(
                    spec.settings.get("region", "USA")
                ):
                    raise PolicyViolationError("Account is not the configured Tier-2 route")
            ok, issues, key = self.lint_and_canonicalize(spec)
            if not ok:
                outcomes.append(
                    WQSimOutcome(
                        candidate=spec,
                        tier1_account=_NO_ACCOUNT,
                        tier1_alpha_id=None,
                        tier1_state=WQLifecycleState.GENERATED,
                        tier1_metrics={"lint_issues": issues},
                        tier2_result=None,
                        cache_hit=False,
                        sim_slots_consumed=0,
                    )
                )
                continue
            cached = self._cache.get(key)
            if cached is not None:
                outcomes.append(
                    WQSimOutcome(
                        candidate=spec,
                        tier1_account=cached.tier1_account,
                        tier1_alpha_id=cached.tier1_alpha_id,
                        tier1_state=cached.tier1_state,
                        tier1_metrics=dict(cached.tier1_metrics),
                        tier2_result=None,  # never re-grant SUBMITTABLE from cache
                        cache_hit=True,
                        sim_slots_consumed=0,
                    )
                )
                continue
            alias, alpha_id, state, metrics, slots = self._tier1(spec, campaign_id, check_account)
            tier2: WQEvaluationResult | None = None
            # Diagnostic checks on a consultant's own simulation also show failed metrics.
            if alpha_id and (state is WQLifecycleState.METRIC_CHECKED or check_account is not None):
                tier2, tier2_slots = self._tier2(spec, campaign_id, alias, alpha_id, state, metrics)
                slots += tier2_slots
            outcome = WQSimOutcome(
                candidate=spec,
                tier1_account=alias,
                tier1_alpha_id=alpha_id,
                tier1_state=state,
                tier1_metrics=metrics,
                tier2_result=tier2,
                cache_hit=False,
                sim_slots_consumed=slots,
            )
            if "error" not in metrics:
                self._cache[key] = WQSimOutcome(
                    candidate=spec,
                    tier1_account=alias,
                    tier1_alpha_id=alpha_id,
                    tier1_state=state,
                    tier1_metrics=dict(metrics),
                    tier2_result=None,
                    cache_hit=False,
                    sim_slots_consumed=0,
                )
            outcomes.append(outcome)
        return outcomes
