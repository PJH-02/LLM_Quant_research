"""WorldQuant BRAIN silo: 2-tier account router, fail-closed judge, and Zone C ledger mirror."""

from __future__ import annotations

from typing import Any

__all__ = [
    "AccountRoleError",
    "WQAccountConfig",
    "WQAccountRouter",
    "WQEvaluationResult",
    "WQZoneCLedgerMirror",
    "evaluate_tier1_metrics",
    "evaluate_tier2_submission_checks",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AccountRoleError": ("silos.worldquant.account_router", "AccountRoleError"),
    "WQAccountConfig": ("silos.worldquant.account_router", "WQAccountConfig"),
    "WQAccountRouter": ("silos.worldquant.account_router", "WQAccountRouter"),
    "WQEvaluationResult": ("silos.worldquant.judge", "WQEvaluationResult"),
    "evaluate_tier1_metrics": ("silos.worldquant.judge", "evaluate_tier1_metrics"),
    "evaluate_tier2_submission_checks": (
        "silos.worldquant.judge",
        "evaluate_tier2_submission_checks",
    ),
    "WQZoneCLedgerMirror": ("silos.worldquant.ledger_mirror", "WQZoneCLedgerMirror"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = __import__(module_name, fromlist=[attr_name])
    return getattr(module, attr_name)
