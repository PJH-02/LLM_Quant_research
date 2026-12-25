"""Fail-closed WorldQuant Commercial Judge (UD-04 / 03 §7 / 06 §8.2)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.clock import utc_now_iso
from core.contracts import WQLifecycleState
from core.paths import REPO_ROOT
from core.schemas import WQCheckSnapshot
from silos.worldquant.account_router import AccountRoleError
from silos.worldquant.check_response import (
    CheckResponse,
    finite_number,
    identifier,
    is_correlation_value,
    read_check_response,
)

__all__ = [
    "RequiredChecks",
    "WQEvaluationResult",
    "evaluate_tier1_metrics",
    "evaluate_tier2_submission_checks",
    "load_required_checks",
]

_HAS_PEERS = frozenset({"SELF_CORRELATION"})
_NOT_BLOCKING = frozenset({"PASS", "WARNING"})
_REQUIRED_CHECKS_PATH = REPO_ROOT / "policies" / "wq_required_checks.yaml"

_TIER1_METRIC_ALIASES: dict[str, tuple[str, ...]] = {
    "Sharpe": ("Sharpe", "sharpe"),
    "Turnover": ("Turnover", "turnover"),
    "Return": ("Return", "return", "returns", "Returns"),
    "Fitness": ("Fitness", "fitness"),
    "Drawdown": ("Drawdown", "drawdown"),
}
_SnapshotStatus = Literal[
    WQLifecycleState.METRIC_CHECKED,
    WQLifecycleState.SUBMISSION_CHECKED,
    WQLifecycleState.SUBMITTABLE,
    WQLifecycleState.CHECKS_PENDING,
    WQLifecycleState.CHECK_UNVERIFIED,
    WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT,
    WQLifecycleState.CHECKS_FAIL,
    WQLifecycleState.CORR_BLOCKED,
]


@dataclass(frozen=True)
class WQEvaluationResult:
    alpha_id: str
    account_alias: str
    account_role: str
    checked_at_utc: str
    lifecycle_state: WQLifecycleState
    check_snapshot: WQCheckSnapshot
    corr_blocked_ids: tuple[str, ...]
    report_summary: dict[str, Any]


class RequiredChecks(BaseModel):
    """What the official checks of one grid mean (policies/wq_required_checks.yaml)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)

    region: str = Field(min_length=1)
    delay: int = Field(ge=0)
    universes: list[str] = Field(min_length=1)
    evidence_date: str = Field(min_length=1)
    evidence_source: str = Field(min_length=1)
    correlation_limit: float = Field(gt=0, le=1)
    required: dict[str, str] = Field(min_length=1)
    exactly_one: dict[str, str]
    when_present: dict[str, str]
    informational: dict[str, str]

    @model_validator(mode="after")
    def _one_group_per_name(self) -> RequiredChecks:
        names = [*self.required, *self.exactly_one, *self.when_present, *self.informational]
        if len(set(names)) != len(names):
            raise ValueError("a check name may be in only one group")
        if not {"SELF_CORRELATION", "PROD_CORRELATION"} <= self.required.keys():
            raise ValueError("both correlation checks must be required")
        if len(self.exactly_one) == 1:
            raise ValueError("exactly_one needs at least two names")
        return self

    def always(self, response: CheckResponse) -> list[str]:
        """Every name that must be PASS, with the one of ``exactly_one`` that BRAIN sent."""
        sent = [name for name in self.exactly_one if name in response.checks]
        return [*self.required, *(sent or self.exactly_one)]


class _RequiredChecksPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1]
    version: str = Field(min_length=1)
    grids: list[RequiredChecks]


@lru_cache
def _read_policy(path: Path) -> _RequiredChecksPolicy:
    return _RequiredChecksPolicy.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_required_checks(
    region: object, delay: object, path: Path = _REQUIRED_CHECKS_PATH, *, universe: object = None
) -> RequiredChecks | None:
    """The rules for one grid, or None when no real response has been seen for it."""
    policy = _read_policy(path)
    if type(delay) is not int:
        return None
    grids = [grid for grid in policy.grids if (grid.region, grid.delay) == (region, delay)]
    if len(grids) > 1:
        raise ValueError(f"{path.name} lists {region}/delay {delay} more than once")
    if not grids or (universe is not None and universe not in grids[0].universes):
        return None
    return grids[0]


def evaluate_tier1_metrics(
    alpha_id: str, account_alias: str, raw_sim_payload: dict[str, Any]
) -> tuple[WQLifecycleState, dict[str, Any]]:
    """Validate Tier-1 simulation metrics without hiding NaN, Inf, or missing fields."""
    if not isinstance(alpha_id, str) or not alpha_id.strip():
        raise ValueError("alpha_id must be a non-blank string")
    if not isinstance(account_alias, str) or not account_alias.strip():
        raise ValueError("account_alias must be a non-blank string")

    extracted: dict[str, float] = {}
    missing_metrics: list[str] = []
    invalid_metrics: list[str] = []

    for canonical, aliases in _TIER1_METRIC_ALIASES.items():
        found_key = next((k for k in aliases if k in raw_sim_payload), None)
        if found_key is None:
            missing_metrics.append(canonical)
            continue
        parsed = finite_number(raw_sim_payload[found_key])
        if parsed is None:
            invalid_metrics.append(canonical)
            continue
        extracted[canonical] = parsed

    passed_raw = raw_sim_payload.get("passed")
    explicit_fail = passed_raw is not None and passed_raw is not True
    raw_checks = raw_sim_payload.get("checks")
    if isinstance(raw_checks, list):
        for item in raw_checks:
            if not isinstance(item, dict) or str(item.get("result", "")).strip().upper() != "PASS":
                explicit_fail = True
    elif isinstance(raw_checks, dict):
        for val in raw_checks.values():
            if str(val).strip().upper() != "PASS":
                explicit_fail = True
    elif raw_checks is not None:
        explicit_fail = True

    passed = not missing_metrics and not invalid_metrics and not explicit_fail
    state = WQLifecycleState.METRIC_CHECKED if passed else WQLifecycleState.CHECKS_FAIL
    report: dict[str, Any] = {
        "alpha_id": alpha_id,
        "account_alias": account_alias,
        "lifecycle_state": state.value,
        "metrics": extracted,
        "missing_metrics": missing_metrics,
        "invalid_metrics": invalid_metrics,
        "explicit_fail": explicit_fail,
        "metric_threshold_fail": False,
    }
    return state, report


def _limit(name: str, response: CheckResponse, policy: RequiredChecks | None) -> float | None:
    """The stricter of the policy limit and the limit in the response."""
    limits = [policy.correlation_limit] if policy else []
    for detail in response.details:
        own = finite_number(detail.get("limit"))
        if detail["name"] == name and own is not None:
            limits.append(own)
    return min(limits, default=None)


def _high_correlations(
    response: CheckResponse,
    policy: RequiredChecks | None,
    endpoint: Mapping[str, float | None],
    peers: tuple[tuple[str, float], ...],
) -> dict[str, str]:
    """Correlations at or above the limit that /check does not call a FAIL. Can only block."""
    found = {}
    values = dict.fromkeys(filter(is_correlation_value, response.checks)) | dict(endpoint)
    for name, value in values.items():
        limit, result = _limit(name, response, policy), response.checks.get(name, "nothing")
        if limit is None or result == "FAIL":
            continue
        if value is not None and value >= limit:
            above = [peer for peer, corr in peers if corr >= limit]
            with_peers = f" (with {', '.join(above)})" if above and name in _HAS_PEERS else ""
            found[name] = (
                f"{name} {value} >= {limit}{with_peers}. The number comes from the correlation "
                f"endpoint while /check says {result}. BRAIN's Sharpe exception was not applied"
            )
            continue
        for detail in response.details:
            own = finite_number(detail.get("value")) if detail["name"] == name else None
            if result in _NOT_BLOCKING and own is not None and own >= limit:
                found[name] = f"{name} {own} >= {limit}, but /check says {result}"
    return found


def _decide(
    response: CheckResponse,
    policy: RequiredChecks | None,
    high: Mapping[str, str],
    errors: list[str],
) -> tuple[_SnapshotStatus, str, list[str]]:
    """Verdict, its reason, and the unexplained warnings if they alone prevent SUBMITTABLE.

    SUBMITTABLE is the last line, after every way to refuse it.
    """
    required = {*(policy.always(response) if policy else ()), *response.required}
    blocking = required | {"SELF_CORRELATION", "PROD_CORRELATION"}
    blocking |= policy.when_present.keys() if policy else set()
    informational = policy.informational.keys() - blocking if policy else set()

    unusable = [
        name
        for name in response.malformed_numbers
        if name in blocking or is_correlation_value(name)
    ]
    problems = [
        *response.problems,
        *(f"{name}: value or limit is not a number" for name in unusable),
        *(
            f"{name} appears more than once"
            for name in response.repeated
            if name not in informational
        ),
    ]
    if problems:
        return WQLifecycleState.CHECK_UNVERIFIED, f"Response refused: {'; '.join(problems)}", []

    contradictions = [
        text for name, text in high.items() if response.checks.get(name) in _NOT_BLOCKING
    ]
    unconfirmed = [n for n in response.named("WARNING") if n not in blocking | informational]
    notes = [f"Contradiction: {text}" for text in contradictions]
    if policy is None:
        names = [str(v) for k, v in response.grid.items() if k != "delay"]
        grid = "/".join([*names, f"delay {response.grid.get('delay')}"])
        notes.append(
            f"No required checks are known for {grid} (policies/wq_required_checks.yaml), "
            "so it can never be SUBMITTABLE"
        )
    if unconfirmed:
        notes.append(
            f"The meaning of these warnings is unconfirmed: {', '.join(unconfirmed)}. Look at the "
            "alpha in BRAIN and decide whether policies/wq_required_checks.yaml may ignore them"
        )

    def verdict(
        state: _SnapshotStatus, text: str = "", only: Sequence[str] = ()
    ) -> tuple[_SnapshotStatus, str, list[str]]:
        return state, ". ".join([*([text] if text else []), *notes]), list(only)

    if failed := response.named("FAIL"):
        blocked = response.corr_failed
        state = WQLifecycleState.CORR_BLOCKED if blocked else WQLifecycleState.CHECKS_FAIL
        return verdict(state, f"Official FAIL: {', '.join(failed)}")  # type: ignore[arg-type]
    if contradictions:
        return verdict(WQLifecycleState.CHECK_UNVERIFIED)
    if waiting := [text for name, text in high.items() if response.checks.get(name) == "PENDING"]:
        return verdict(WQLifecycleState.CORR_BLOCKED, "; ".join(waiting))
    if policy is None:
        return verdict(WQLifecycleState.CHECK_UNVERIFIED)
    pending = response.named("PENDING")
    choice = set(policy.exactly_one)
    expected = {*policy.required, *response.required}
    gaps = [f"{name} is missing" for name in sorted(expected - response.checks.keys())]
    if choice and len(sent := sorted(choice & response.checks.keys())) != 1:
        found = f"{' and '.join(sent) or 'none'} in the response"
        gaps.append(f"exactly one of {', '.join(sorted(choice))} is expected, {found}")
    gaps += [f"{name} is WARNING" for name in response.named("WARNING") if name in blocking]
    gaps += [
        f"{name} is PENDING and not in the policy"
        for name in pending
        if name not in blocking | informational
    ]
    if gaps:
        return verdict(WQLifecycleState.CHECK_UNVERIFIED, "; ".join(gaps))
    if pending:
        return verdict(
            WQLifecycleState.CHECKS_PENDING, f"BRAIN has not finished: {', '.join(pending)}"
        )
    if response.submit_only:
        return verdict(
            WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT,
            "BRAIN evaluates a check only at submission",
        )
    if unverified := response.named("UNVERIFIED"):
        return verdict(WQLifecycleState.CHECK_UNVERIFIED, f"Unverified: {', '.join(unverified)}")
    if errors:
        return verdict(
            WQLifecycleState.CHECK_UNVERIFIED, f"Evidence is missing: {'; '.join(errors)}"
        )
    if unconfirmed:
        return verdict(WQLifecycleState.CHECK_UNVERIFIED, "All required checks passed", unconfirmed)
    return WQLifecycleState.SUBMITTABLE, "Every required check is an official PASS", []


# Every other state, for whatever reason, says that something is still to be read or decided.
_FINAL_STATES = frozenset(
    {
        WQLifecycleState.SUBMITTABLE,
        WQLifecycleState.CHECKS_FAIL,
        WQLifecycleState.CORR_BLOCKED,
        WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT,
    }
)


def is_final(state: str, summary: Mapping[str, Any]) -> bool:
    """Whether a verdict may close the simulation that it is about."""
    return state in _FINAL_STATES and "not_read" not in summary


def evaluate_tier2_submission_checks(
    alpha_id: str,
    account_alias: str,
    account_role: str,
    check_response: dict[str, Any] | None,
    *,
    requested: Mapping[str, Any] | None = None,
    expression: str | None = None,
    metrics: Mapping[str, Any] | None = None,
    is_summary_fallback: bool = False,
    self_corr: float | None = None,
    prod_corr: float | None = None,
    self_peers: tuple[tuple[str, float], ...] = (),
    verification_errors: tuple[str, ...] = (),
    identity_problems: tuple[str, ...] = (),
    policy_version: str = "wqb-live-policy",
) -> WQEvaluationResult:
    """UD-04 Fail-Closed Tier-2 evaluation; only research_consultant accounts may run it.

    ``check_response`` is the raw /check body. ``requested`` holds the simulation settings and
    ``expression`` its code, which the body may confirm but not contradict. With ``identity_problems`` it is not known which alpha
    was checked, so no other verdict than CHECK_UNVERIFIED is possible.
    """
    if account_role != "research_consultant":
        raise AccountRoleError(
            f"Tier-2 submission check requires research_consultant role, got {account_role!r}"
        )
    if not isinstance(alpha_id, str) or not alpha_id.strip():
        raise ValueError("alpha_id must be a non-blank string")
    if not isinstance(account_alias, str) or not account_alias.strip():
        raise ValueError("account_alias must be a non-blank string")

    checked_at_utc = utc_now_iso()
    response = read_check_response(check_response, alpha_id, requested, expression)
    policy = load_required_checks(
        response.grid.get("region"),
        response.grid.get("delay"),
        universe=response.grid.get("universe"),
    )
    fallback = response.fallback or is_summary_fallback not in (None, False)

    errors = list(verification_errors)
    correlations: dict[str, float | None] = {}
    for name, raw in (("SELF_CORRELATION", self_corr), ("PROD_CORRELATION", prod_corr)):
        number = finite_number(raw)
        correlations[name] = number if number is not None and -1 <= number <= 1 else None
        if correlations[name] is None:
            errors.append(f"no usable endpoint number for {name}")
    high = _high_correlations(response, policy, correlations, self_peers)

    source: Literal["OFFICIAL", "FALLBACK", "UNVERIFIED"] = "UNVERIFIED"
    lifecycle_state: _SnapshotStatus = WQLifecycleState.CHECK_UNVERIFIED
    only_warnings: list[str] = []
    if fallback:
        source, reason = "FALLBACK", "The response is a summary fallback, not an official check"
    elif identity_problems:
        reason = f"Not shown to be the alpha that was asked for: {'; '.join(identity_problems)}"
    else:
        lifecycle_state, reason, only_warnings = _decide(response, policy, high, errors)
        if lifecycle_state is not WQLifecycleState.CHECK_UNVERIFIED:
            source = "OFFICIAL"

    blocked_ids = list(response.blocked_ids)
    self_limit = _limit("SELF_CORRELATION", response, policy)
    if lifecycle_state is WQLifecycleState.CORR_BLOCKED and self_limit is not None:
        blocked_ids += [
            peer for peer, value in self_peers if value >= self_limit and peer not in blocked_ids
        ]
    required = list(
        dict.fromkeys([*(policy.always(response) if policy else ()), *response.required])
    )
    # The snapshot has no WARNING, and W2 and the diagnoser read UNVERIFIED as a technical fault.
    # A warning on a check that blocks is one. Others stay in warnings and check_details, which
    # the ledger row keeps as well.
    blocking = {*required, *(policy.when_present if policy else ())}
    snapshot_checks: dict[str, Any] = {
        name: "UNVERIFIED" if result == "WARNING" else result
        for name, result in response.checks.items()
        if result != "WARNING" or name in blocking
    }
    body = check_response if isinstance(check_response, dict) else {}
    values = body if metrics is None else metrics
    response_ids = body.get("response_ids")

    snapshot = WQCheckSnapshot(
        alpha_id=alpha_id,
        account=account_alias,
        account_role=account_role,
        region=response.grid.get("region"),
        universe=response.grid.get("universe"),
        delay=response.grid.get("delay"),
        alpha_type=identifier(body.get("alpha_type")),
        settings=dict(requested or response.grid),
        sharpe=finite_number(values.get("sharpe")),
        returns=finite_number(values.get("returns")),
        fitness=finite_number(values.get("fitness")),
        drawdown=finite_number(values.get("drawdown")),
        turnover=finite_number(values.get("turnover")),
        checks=snapshot_checks,
        required_checks=required,
        source=source,
        status=lifecycle_state,
        checked_at=checked_at_utc,
        check_version=identifier(body.get("check_version")),
        policy_version=policy_version,
        response_ids=[i for i in response_ids if identifier(i)]
        if isinstance(response_ids, list)
        else [],
    )

    report_summary: dict[str, Any] = {
        "alpha_id": alpha_id,
        "account_alias": account_alias,
        "lifecycle_state": lifecycle_state.value,
        "source": source,
        "is_summary_fallback": fallback,
        "reason": reason,
        "self_corr": correlations["SELF_CORRELATION"],
        "prod_corr": correlations["PROD_CORRELATION"],
        "correlation_limits": {name: _limit(name, response, policy) for name in correlations},
        "failed_names": response.named("FAIL"),
        "warnings": response.named("WARNING"),
        "corr_blocked_ids": blocked_ids,
        "check_details": response.details,
    }
    if high:
        report_summary["high_correlations"] = list(high)
    if only_warnings:  # everything else is verified
        report_summary["unconfirmed_warnings"] = only_warnings
    if identity_problems:
        report_summary["identity_problems"] = list(identity_problems)
    if verification_errors:
        report_summary["verification_errors"] = list(verification_errors)
    return WQEvaluationResult(
        alpha_id=alpha_id,
        account_alias=account_alias,
        account_role=account_role,
        checked_at_utc=checked_at_utc,
        lifecycle_state=lifecycle_state,
        check_snapshot=snapshot,
        corr_blocked_ids=tuple(blocked_ids),
        report_summary=report_summary,
    )
