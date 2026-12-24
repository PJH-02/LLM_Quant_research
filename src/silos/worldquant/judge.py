"""Fail-closed WorldQuant Commercial Judge (UD-04 / 03 §7 / 06 §8.2)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

from core.clock import utc_now_iso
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


def _finite_float_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _parse_optional_bool_flag(value: Any) -> tuple[bool, bool]:
    """Return (is_true, is_malformed) for optional boolean flags."""
    if value is None or value is False:
        return False, False
    if value is True:
        return True, False
    return False, True


def _iter_payload_dicts(root: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect root and every nested dict reached through dict values, list or tuple items.

    Iterative (no recursion limit) with visited-container tracking so cyclic and shared
    references terminate; individual check dicts inside ``checks``/``is.checks`` are included.
    """
    collected: list[dict[str, Any]] = []
    seen: set[int] = set()
    stack: list[Any] = [root]
    while stack:
        current = stack.pop()
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        if isinstance(current, dict):
            collected.append(current)
            children: Any = current.values()
        else:
            children = current
        for val in children:
            if isinstance(val, (dict, list, tuple)) and id(val) not in seen:
                stack.append(val)
    return collected


def _dict_has_fallback_marker(payload: dict[str, Any]) -> bool:
    """Return True if a single payload dict carries any fallback marker."""
    source_raw = payload.get("source")
    if isinstance(source_raw, str) and source_raw.strip().upper() == "FALLBACK":
        return True

    for flag_key in ("is_summary_fallback", "summary_fallback", "fallback"):
        if flag_key in payload:
            val_true, val_malformed = _parse_optional_bool_flag(payload[flag_key])
            if val_true or val_malformed:
                return True

    for reason_key in ("fallback_reason", "summary_fallback_reason"):
        if reason_key in payload:
            reason_val = payload[reason_key]
            if reason_val is None or reason_val is False:
                continue
            if isinstance(reason_val, str) and not reason_val.strip():
                continue
            return True

    return False


def _is_summary_fallback_response(
    check_response: dict[str, Any] | None, is_summary_fallback: Any
) -> bool:
    """Fail-closed detection of summary/capping fallback from kwarg or payload markers."""
    kw_true, kw_malformed = _parse_optional_bool_flag(is_summary_fallback)
    if kw_true or kw_malformed:
        return True
    if not isinstance(check_response, dict):
        return False

    return any(_dict_has_fallback_marker(ctx) for ctx in _iter_payload_dicts(check_response))


def _has_non_official_source(check_response: dict[str, Any]) -> bool:
    """Return True if any payload dict specifies an explicit non-OFFICIAL source."""
    for ctx in _iter_payload_dicts(check_response):
        if "source" not in ctx:
            continue
        source_raw = ctx["source"]
        if source_raw is None:
            continue
        if isinstance(source_raw, str):
            # Only an explicit OFFICIAL qualifies; blank/whitespace/unknown strings do not.
            if source_raw.strip().upper() == "OFFICIAL":
                continue
            return True
        return True
    return False


def _sanitize_check_numeric(value: Any) -> tuple[Any, bool]:
    """Return (sanitized_value, is_nonfinite) so NaN/Inf never reaches JSON."""
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and not math.isfinite(float(value))
    ):
        return None, True
    return value, False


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

    top_req_submit, top_req_malformed = _parse_optional_bool_flag(
        check_response.get("requires_submit_only_check")
    )
    if top_req_submit:
        has_submit_only = True
    if top_req_malformed:
        has_unrecognized_or_error = True

    if isinstance(raw_checks, list):
        for item in raw_checks:
            if not isinstance(item, dict):
                has_unrecognized_or_error = True
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                has_unrecognized_or_error = True
                continue
            if name in parsed_checks:
                has_unrecognized_or_error = True

            raw_res = str(item.get("result", "")).strip().upper()
            so_true, so_bad = _parse_optional_bool_flag(item.get("submit_only"))
            req_so_true, req_so_bad = _parse_optional_bool_flag(
                item.get("requires_submit_only_check")
            )
            if so_bad or req_so_bad:
                has_unrecognized_or_error = True
            submit_only = so_true or req_so_true

            if (
                submit_only
                or raw_res == "UNVERIFIABLE_WITHOUT_SUBMIT"
                or name == "UNVERIFIABLE_WITHOUT_SUBMIT"
            ):
                has_submit_only = True
                norm_res: _CheckResultLiteral = (
                    raw_res if raw_res in _VALID_CHECK_RESULTS else "UNVERIFIED"  # type: ignore[assignment]
                )
            elif raw_res == "CORR_TOO_HIGH":
                norm_res = "FAIL"
            elif raw_res in _VALID_CHECK_RESULTS:
                norm_res = raw_res  # type: ignore[assignment]
            else:
                has_unrecognized_or_error = True
                norm_res = "ERROR"

            if norm_res == "ERROR":
                has_unrecognized_or_error = True

            if name not in parsed_checks:
                parsed_checks[name] = norm_res
            detail: dict[str, Any] = {"name": name, "result": raw_res or "UNVERIFIED"}
            for num_key in ("value", "limit"):
                if num_key in item:
                    sanitized, is_nonfinite = _sanitize_check_numeric(item[num_key])
                    if is_nonfinite:
                        has_unrecognized_or_error = True
                    detail[num_key] = sanitized
            if submit_only:
                detail["submit_only"] = True
            check_details.append(detail)

            upper_name = name.upper()
            if raw_res == "CORR_TOO_HIGH" or (
                norm_res == "FAIL"
                and (
                    upper_name in _CORR_CHECK_NAMES
                    or "CORR" in upper_name
                    or "CORRELATION" in upper_name
                )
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
            elif raw_res == "CORR_TOO_HIGH":
                norm_res = "FAIL"
            elif raw_res in _VALID_CHECK_RESULTS:
                norm_res = raw_res  # type: ignore[assignment]
            else:
                has_unrecognized_or_error = True
                norm_res = "ERROR"
            if norm_res == "ERROR":
                has_unrecognized_or_error = True
            parsed_checks[name] = norm_res
            check_details.append({"name": name, "result": raw_res or "UNVERIFIED"})
            upper_name = name.upper()
            if raw_res == "CORR_TOO_HIGH" or (
                norm_res == "FAIL"
                and (
                    upper_name in _CORR_CHECK_NAMES
                    or "CORR" in upper_name
                    or "CORRELATION" in upper_name
                )
            ):
                corr_failed = True
    else:
        has_unrecognized_or_error = True

    top_blocked = check_response.get("corr_blocked_ids")
    if isinstance(top_blocked, list):
        extracted_top_blocked = [
            alpha_ref
            for alpha_ref in top_blocked
            if isinstance(alpha_ref, str) and alpha_ref.strip()
        ]
        if extracted_top_blocked and not corr_failed:
            has_unrecognized_or_error = True
        elif corr_failed:
            for alpha_ref in extracted_top_blocked:
                if alpha_ref not in corr_blocked_ids:
                    corr_blocked_ids.append(alpha_ref)

    return (
        parsed_checks,
        corr_blocked_ids,
        has_unrecognized_or_error,
        has_submit_only,
        [str(c["name"]) for c in check_details if c["result"] in ("FAIL", "CORR_TOO_HIGH")]
        if corr_failed
        else [],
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
    verification_errors: tuple[str, ...] = (),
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

    checked_at_utc = utc_now_iso()
    effective_is_summary_fallback = _is_summary_fallback_response(
        check_response, is_summary_fallback
    )

    missing_response = not isinstance(check_response, dict)
    if not isinstance(check_response, dict):
        check_response = {}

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

    has_non_official_source = _has_non_official_source(check_response)
    nested = check_response.get("is")
    if isinstance(nested, dict) and "checks" in nested and "checks" in check_response:
        has_unrecognized_or_error |= nested["checks"] != check_response["checks"]
    if isinstance(required_raw, list) and len(required_checks) != len(required_raw):
        has_unrecognized_or_error = True
    if (
        check_response.get("id", alpha_id) != alpha_id
        or check_response.get("alpha_id", alpha_id) != alpha_id
    ):
        has_unrecognized_or_error = True
    if any(
        str(ctx.get("status", "")).strip().upper() in {"ERROR", "PENDING", "FAIL", "UNVERIFIED"}
        for ctx in _iter_payload_dicts(check_response)
    ):
        has_unrecognized_or_error = True

    source: Literal["OFFICIAL", "FALLBACK", "UNVERIFIED"]
    lifecycle_state: _SnapshotStatus
    if effective_is_summary_fallback:
        source = "FALLBACK"
        lifecycle_state = WQLifecycleState.CHECK_UNVERIFIED
    elif has_non_official_source or not parsed_checks or has_unrecognized_or_error:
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
        and not verification_errors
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
        "is_summary_fallback": effective_is_summary_fallback,
        "self_corr": _finite_float_or_none(self_corr),
        "prod_corr": _finite_float_or_none(prod_corr),
        "corr_failed_names": corr_failed_names,
        "corr_blocked_ids": corr_blocked_ids,
        "check_details": check_details,
    }
    if missing_response:
        report_summary["reason"] = "missing_check_response"
    elif not required_checks:
        report_summary["reason"] = "missing_required_checks"
    if verification_errors:
        report_summary["verification_errors"] = list(verification_errors)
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
