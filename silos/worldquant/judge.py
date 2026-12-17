"""Fail-closed WorldQuant Commercial Judge (UD-04 / 03 §7 / 06 §8.2)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from core.contracts import WQLifecycleState
from core.schemas import WQCheckSnapshot
from silos.worldquant.account_router import AccountRoleError

__all__ = [
    "WQEvaluationResult",
    "evaluate_tier1_metrics",
    "evaluate_tier2_submission_checks",
]

_TIER1_METRIC_ALIASES: dict[str, tuple[str, ...]] = {
    "Sharpe": ("Sharpe", "sharpe"),
    "Turnover": ("Turnover", "turnover"),
    "Return": ("Return", "return", "returns", "Returns"),
    "Fitness": ("Fitness", "fitness"),
    "Drawdown": ("Drawdown", "drawdown"),
}
_VALID_CHECK_RESULTS = frozenset({"PASS", "FAIL", "PENDING", "ERROR", "UNVERIFIED"})
_CORR_CHECK_NAMES = frozenset({"SELF_CORRELATION", "PROD_CORRELATION", "CORR_TOO_HIGH"})

_CheckResultLiteral = Literal["PASS", "FAIL", "PENDING", "ERROR", "UNVERIFIED"]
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


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _finite_float_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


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
        parsed = _finite_float_or_none(raw_sim_payload[found_key])
        if parsed is None:
            invalid_metrics.append(canonical)
            continue
        extracted[canonical] = parsed

    explicit_fail = raw_sim_payload.get("passed") is False
    raw_checks = raw_sim_payload.get("checks")
    if isinstance(raw_checks, list):
        for item in raw_checks:
            if isinstance(item, dict) and str(item.get("result", "")).upper() in {"FAIL", "ERROR"}:
                explicit_fail = True
    elif isinstance(raw_checks, dict):
        for val in raw_checks.values():
            if str(val).upper() in {"FAIL", "ERROR"}:
                explicit_fail = True

    metric_threshold_fail = False
    if (
        not missing_metrics
        and not invalid_metrics
        and (extracted["Sharpe"] <= 0 or extracted["Fitness"] <= 0)
    ):
        metric_threshold_fail = True

    passed = (
        not missing_metrics
        and not invalid_metrics
        and not explicit_fail
        and not metric_threshold_fail
    )
    state = WQLifecycleState.METRIC_CHECKED if passed else WQLifecycleState.CHECKS_FAIL
    report: dict[str, Any] = {
        "alpha_id": alpha_id,
        "account_alias": account_alias,
        "lifecycle_state": state.value,
        "metrics": extracted,
        "missing_metrics": missing_metrics,
        "invalid_metrics": invalid_metrics,
        "explicit_fail": explicit_fail,
        "metric_threshold_fail": metric_threshold_fail,
    }
    return state, report


def _extract_checks(
    check_response: dict[str, Any],
) -> tuple[dict[str, _CheckResultLiteral], list[str], bool, bool, list[str], list[dict[str, Any]]]:
    """Parse platform check entries into normalized results and fail-closed flags."""
    raw_checks = check_response.get("checks")
    if raw_checks is None and isinstance(check_response.get("is"), dict):
        raw_checks = check_response["is"].get("checks")

    parsed_checks: dict[str, _CheckResultLiteral] = {}
    has_unrecognized_or_error = False
    has_submit_only = False
    corr_blocked_ids: list[str] = []
    corr_failed = False
    check_details: list[dict[str, Any]] = []

    if isinstance(raw_checks, list):
        for item in raw_checks:
            if not isinstance(item, dict):
                has_unrecognized_or_error = True
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                has_unrecognized_or_error = True
                continue
            raw_res = str(item.get("result", "")).strip().upper()
            submit_only = bool(item.get("submit_only") is True)
            if (
                submit_only
                or raw_res == "UNVERIFIABLE_WITHOUT_SUBMIT"
                or name == "UNVERIFIABLE_WITHOUT_SUBMIT"
            ):
                has_submit_only = True
                norm_res: _CheckResultLiteral = (
                    raw_res if raw_res in _VALID_CHECK_RESULTS else "UNVERIFIED"  # type: ignore[assignment]
                )
            elif raw_res in _VALID_CHECK_RESULTS:
                norm_res = raw_res  # type: ignore[assignment]
            else:
                has_unrecognized_or_error = True
                norm_res = "ERROR"

            if norm_res == "ERROR":
                has_unrecognized_or_error = True

            parsed_checks[name] = norm_res
            detail: dict[str, Any] = {"name": name, "result": norm_res}
            if "value" in item:
                detail["value"] = item["value"]
            if "limit" in item:
                detail["limit"] = item["limit"]
            if submit_only:
                detail["submit_only"] = True
            check_details.append(detail)

            upper_name = name.upper()
            if norm_res == "FAIL" and (
                upper_name in _CORR_CHECK_NAMES
                or "CORR" in upper_name
                or "CORRELATION" in upper_name
            ):
                corr_failed = True
                for id_key in ("blocked_ids", "corr_blocked_ids", "alpha_ids", "related_alphas"):
                    ids_val = item.get(id_key)
                    if isinstance(ids_val, list):
                        for alpha_ref in ids_val:
                            if (
                                isinstance(alpha_ref, str)
                                and alpha_ref.strip()
                                and alpha_ref not in corr_blocked_ids
                            ):
                                corr_blocked_ids.append(alpha_ref)
    elif isinstance(raw_checks, dict):
        for name, val in raw_checks.items():
            if not isinstance(name, str) or not name.strip():
                has_unrecognized_or_error = True
                continue
            raw_res = str(val).strip().upper()
            if raw_res == "UNVERIFIABLE_WITHOUT_SUBMIT" or name == "UNVERIFIABLE_WITHOUT_SUBMIT":
                has_submit_only = True
                norm_res = "UNVERIFIED"
            elif raw_res in _VALID_CHECK_RESULTS:
                norm_res = raw_res  # type: ignore[assignment]
            else:
                has_unrecognized_or_error = True
                norm_res = "ERROR"
            if norm_res == "ERROR":
                has_unrecognized_or_error = True
            parsed_checks[name] = norm_res
            check_details.append({"name": name, "result": norm_res})
            upper_name = name.upper()
            if norm_res == "FAIL" and (
                upper_name in _CORR_CHECK_NAMES
                or "CORR" in upper_name
                or "CORRELATION" in upper_name
            ):
                corr_failed = True
    else:
        has_unrecognized_or_error = True

    top_blocked = check_response.get("corr_blocked_ids")
    if isinstance(top_blocked, list):
        for alpha_ref in top_blocked:
            if (
                isinstance(alpha_ref, str)
                and alpha_ref.strip()
                and alpha_ref not in corr_blocked_ids
            ):
                corr_blocked_ids.append(alpha_ref)

    return (
        parsed_checks,
        corr_blocked_ids,
        has_unrecognized_or_error,
        has_submit_only,
        [str(c["name"]) for c in check_details if c["result"] == "FAIL"] if corr_failed else [],
        check_details,
    )


def evaluate_tier2_submission_checks(
    alpha_id: str,
    account_alias: str,
    account_role: str,
    check_response: dict[str, Any] | None,
    *,
    is_summary_fallback: bool = False,
    self_corr: float | None = None,
    prod_corr: float | None = None,
    policy_version: str = "wqb-live-policy",
) -> WQEvaluationResult:
    """UD-04 Fail-Closed Tier-2 evaluation; only research_consultant accounts may run it."""
    if account_role != "research_consultant":
        raise AccountRoleError(
            f"Tier-2 submission check requires research_consultant role, got {account_role!r}"
        )
    if not isinstance(alpha_id, str) or not alpha_id.strip():
        raise ValueError("alpha_id must be a non-blank string")
    if not isinstance(account_alias, str) or not account_alias.strip():
        raise ValueError("account_alias must be a non-blank string")

    checked_at_utc = _utc_now()

    if check_response is None or not isinstance(check_response, dict):
        snapshot = WQCheckSnapshot(
            alpha_id=alpha_id,
            account=account_alias,
            account_role=account_role,
            source="FALLBACK" if is_summary_fallback else "UNVERIFIED",
            status=WQLifecycleState.CHECK_UNVERIFIED,
            checked_at=checked_at_utc,
            policy_version=policy_version,
        )
        return WQEvaluationResult(
            alpha_id=alpha_id,
            account_alias=account_alias,
            account_role=account_role,
            checked_at_utc=checked_at_utc,
            lifecycle_state=WQLifecycleState.CHECK_UNVERIFIED,
            check_snapshot=snapshot,
            corr_blocked_ids=(),
            report_summary={
                "reason": "missing_check_response",
                "self_corr": self_corr,
                "prod_corr": prod_corr,
            },
        )

    (
        parsed_checks,
        corr_blocked_ids,
        has_unrecognized_or_error,
        has_submit_only,
        corr_failed_names,
        check_details,
    ) = _extract_checks(check_response)

    required_raw = check_response.get("required_checks")
    required_checks = (
        [r for r in required_raw if isinstance(r, str) and r.strip()]
        if isinstance(required_raw, list)
        else []
    )
    response_ids_raw = check_response.get("response_ids")
    response_ids = (
        [str(r) for r in response_ids_raw if isinstance(r, str) and r.strip()]
        if isinstance(response_ids_raw, list)
        else []
    )

    source: Literal["OFFICIAL", "FALLBACK", "UNVERIFIED"]
    lifecycle_state: _SnapshotStatus
    if is_summary_fallback:
        source = "FALLBACK"
        lifecycle_state = WQLifecycleState.CHECK_UNVERIFIED
    elif not parsed_checks or has_unrecognized_or_error:
        source = "UNVERIFIED"
        lifecycle_state = WQLifecycleState.CHECK_UNVERIFIED
    elif any(res == "PENDING" for res in parsed_checks.values()):
        source = "OFFICIAL"
        lifecycle_state = WQLifecycleState.CHECKS_PENDING
    elif has_submit_only:
        source = "OFFICIAL"
        lifecycle_state = WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT
    elif corr_failed_names:
        source = "OFFICIAL"
        lifecycle_state = WQLifecycleState.CORR_BLOCKED
    elif any(res == "FAIL" for res in parsed_checks.values()):
        source = "OFFICIAL"
        lifecycle_state = WQLifecycleState.CHECKS_FAIL
    elif (
        required_checks
        and set(required_checks).issubset(parsed_checks)
        and all(res == "PASS" for res in parsed_checks.values())
    ):
        source = "OFFICIAL"
        lifecycle_state = WQLifecycleState.SUBMITTABLE
    else:
        source = "UNVERIFIED"
        lifecycle_state = WQLifecycleState.CHECK_UNVERIFIED

    delay_raw = check_response.get("delay")
    delay_val = (
        delay_raw
        if isinstance(delay_raw, int) and not isinstance(delay_raw, bool) and delay_raw >= 0
        else None
    )
    settings_raw = check_response.get("settings")
    settings_val = settings_raw if isinstance(settings_raw, dict) else {}

    snapshot = WQCheckSnapshot(
        alpha_id=alpha_id,
        account=account_alias,
        account_role=account_role,
        region=check_response.get("region")
        if isinstance(check_response.get("region"), str)
        else None,
        universe=check_response.get("universe")
        if isinstance(check_response.get("universe"), str)
        else None,
        delay=delay_val,
        alpha_type=check_response.get("alpha_type")
        if isinstance(check_response.get("alpha_type"), str)
        else None,
        settings=settings_val,
        sharpe=_finite_float_or_none(check_response.get("sharpe")),
        returns=_finite_float_or_none(check_response.get("returns")),
        fitness=_finite_float_or_none(check_response.get("fitness")),
        drawdown=_finite_float_or_none(check_response.get("drawdown")),
        turnover=_finite_float_or_none(check_response.get("turnover")),
        checks=parsed_checks,
        required_checks=required_checks,
        source=source,
        status=lifecycle_state,
        checked_at=checked_at_utc,
        check_version=check_response.get("check_version")
        if isinstance(check_response.get("check_version"), str)
        else None,
        policy_version=policy_version,
        response_ids=response_ids,
    )

    report_summary: dict[str, Any] = {
        "alpha_id": alpha_id,
        "account_alias": account_alias,
        "lifecycle_state": lifecycle_state.value,
        "source": source,
        "is_summary_fallback": is_summary_fallback,
        "self_corr": _finite_float_or_none(self_corr),
        "prod_corr": _finite_float_or_none(prod_corr),
        "corr_failed_names": corr_failed_names,
        "corr_blocked_ids": corr_blocked_ids,
        "check_details": check_details,
    }
    return WQEvaluationResult(
        alpha_id=alpha_id,
        account_alias=account_alias,
        account_role=account_role,
        checked_at_utc=checked_at_utc,
        lifecycle_state=lifecycle_state,
        check_snapshot=snapshot,
        corr_blocked_ids=tuple(corr_blocked_ids),
        report_summary=report_summary,
    )
