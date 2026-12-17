"""Tier A sandbox: isolated Docker execution and dynamic lookahead checks (T1B_05)."""

from evaluation.sandbox.docker_runner import (
    DockerTierARunner,
    SandboxBuildError,
    SandboxConfig,
    SandboxExecutionResult,
)
from evaluation.sandbox.leakage_checks import (
    LeakageAuditResult,
    audit_strategy_leakage,
    run_future_perturbation_test,
    run_prefix_truncation_test,
)

__all__ = [
    "DockerTierARunner",
    "LeakageAuditResult",
    "SandboxBuildError",
    "SandboxConfig",
    "SandboxExecutionResult",
    "audit_strategy_leakage",
    "run_future_perturbation_test",
    "run_prefix_truncation_test",
]
