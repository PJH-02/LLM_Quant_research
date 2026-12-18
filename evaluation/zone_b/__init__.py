"""Zone B protected evaluation: the 4-layer trust boundary of 05 §5 [E1 P0-05] (T2_01).

Frozen registration -> Strategy Code (sandboxed, untrusted) -> Trusted Simulation Runner ->
Trusted Judge -> Release Filter. Nothing here talks to Zone A directly: only
``ReleaseFilter`` output is meant to leave Zone B, and every step is recorded in the Zone B
ledger (UD-02).
"""

from evaluation.zone_b.release_filter import (
    BLOCKED_EVENT_TYPE,
    RELEASE_EVENT_TYPE,
    RELEASE_REFUSED,
    ReleaseFilter,
)
from evaluation.zone_b.trusted_judge import (
    CLAIM_EVENT_TYPE,
    COHORT_EVENT_TYPE,
    ZoneBTrustedJudge,
    lifecycle_after_zone_b_verdict,
    release_view,
)
from evaluation.zone_b.trusted_runner import (
    ATTEMPT_EVENT_TYPE,
    LOOKAHEAD_COVERAGE_INSUFFICIENT,
    PRIMARY_COST_MODEL,
    REDACTED_STRATEGY_ERROR,
    REGISTRATION_EVENT_TYPE,
    RUN_EVENT_TYPE,
    CodeHashMismatchError,
    RestrictedSubprocessRunner,
    ZoneBAuditSink,
    ZoneBTrustedRunner,
    register_frozen_cohort,
)

__all__ = [
    "ATTEMPT_EVENT_TYPE",
    "BLOCKED_EVENT_TYPE",
    "CLAIM_EVENT_TYPE",
    "COHORT_EVENT_TYPE",
    "LOOKAHEAD_COVERAGE_INSUFFICIENT",
    "PRIMARY_COST_MODEL",
    "REDACTED_STRATEGY_ERROR",
    "REGISTRATION_EVENT_TYPE",
    "RELEASE_EVENT_TYPE",
    "RELEASE_REFUSED",
    "RUN_EVENT_TYPE",
    "CodeHashMismatchError",
    "ReleaseFilter",
    "RestrictedSubprocessRunner",
    "ZoneBAuditSink",
    "ZoneBTrustedJudge",
    "ZoneBTrustedRunner",
    "lifecycle_after_zone_b_verdict",
    "register_frozen_cohort",
    "release_view",
]
