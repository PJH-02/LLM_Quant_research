"""Complete a short /check payload so that a test can focus on its own entries."""

from __future__ import annotations

from typing import Any

from silos.worldquant.judge import (
    WQEvaluationResult,
    evaluate_tier2_submission_checks,
    load_required_checks,
)


def with_required_checks(payload: dict[str, Any]) -> dict[str, Any]:
    """Add USA/delay 1 and a PASS for every required check that the payload does not name."""
    policy = load_required_checks("USA", 1)
    assert policy is not None
    single = next(iter(policy.exactly_one))

    def complete(checks: Any) -> Any:
        if isinstance(checks, dict):
            wanted = [*policy.required, *([] if policy.exactly_one.keys() & checks else [single])]
            return {name: "PASS" for name in wanted} | checks
        named = [item.get("name") for item in checks if isinstance(item, dict)]
        wanted = [*policy.required, *([] if policy.exactly_one.keys() & {*named} else [single])]
        extra = [{"name": n, "result": "PASS"} for n in wanted if n not in named]
        return type(checks)([*checks, *extra])

    result = {"region": "USA", "delay": 1, **payload}
    if "checks" in result:
        result["checks"] = complete(result["checks"])
    nested = result.get("is")
    if isinstance(nested, dict) and "checks" in nested:
        result["is"] = {**nested, "checks": complete(nested["checks"])}
    return result


def evaluate_completed(
    alpha_id: str, account: str, role: str, payload: dict[str, Any] | None, **kwargs: Any
) -> WQEvaluationResult:
    full = with_required_checks(payload) if isinstance(payload, dict) else payload
    numbers = {"self_corr": 0.1, "prod_corr": 0.1}
    return evaluate_tier2_submission_checks(alpha_id, account, role, full, **numbers | kwargs)


def correlation_body(value: float, *peers: tuple[str, float]) -> dict[str, Any]:
    """A synthetic /correlations body. No raw response of the real endpoint has been kept."""
    rows = [list(peer) for peer in peers or (("PEER1", value),)]
    return {
        "schema": {"properties": [{"name": "id"}, {"name": "correlation"}]},
        "records": rows,
        "max": value,
        "count": len(rows),
    }
