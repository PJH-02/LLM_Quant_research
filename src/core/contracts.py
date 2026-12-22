"""Shared domain vocabulary and runtime interfaces."""

from __future__ import annotations

import json
from enum import Enum
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel

from core.exceptions import LookaheadViolationError

if TYPE_CHECKING:
    from core.schemas import BudgetDelta, BudgetReservation, JobResult, LedgerEvent, PromptJob

__all__ = [
    "BudgetDelta",
    "BudgetReservation",
    "CliProvider",
    "EvidenceClass",
    "EvidenceStatus",
    "ExecutionStatus",
    "JobResult",
    "JobStatus",
    "LedgerEvent",
    "LedgerProtocol",
    "LessonType",
    "OwnLifecycleState",
    "PromptJob",
    "SiloId",
    "SiloStatus",
    "TriageClass",
    "VerdictDecision",
    "WQLifecycleState",
    "ZoneId",
    "assert_market_clock",
    "canonical_json",
    "canonical_json_hash",
]


def __getattr__(name: str) -> type[BaseModel]:
    if name in {"BudgetDelta", "BudgetReservation", "JobResult", "LedgerEvent", "PromptJob"}:
        # Schemas depend on the enums in this module, so resolve re-exports on demand.
        from core import schemas

        model: type[BaseModel] = getattr(schemas, name)
        return model
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class ZoneId(str, Enum):
    ZONE_A = "ZONE_A"
    ZONE_B = "ZONE_B"
    ZONE_C = "ZONE_C"


class SiloId(str, Enum):
    CR = "CR"
    WQ = "WQ"
    KR = "KR"
    US = "US"
    FX = "FX"


class SiloStatus(str, Enum):
    ACTIVE = "ACTIVE"
    STAGED = "STAGED"
    BLOCKED_DATA = "BLOCKED_DATA"
    BLOCKED_EXECUTION = "BLOCKED_EXECUTION"
    DORMANT_UNLOVED = "DORMANT_UNLOVED"
    DORMANT = "DORMANT"


class ExecutionStatus(str, Enum):
    VALID = "VALID"
    INVALID = "INVALID"
    BLOCKED = "BLOCKED"


class EvidenceStatus(str, Enum):
    SUPPORTED_IN_SCOPE = "SUPPORTED_IN_SCOPE"
    INCONCLUSIVE = "INCONCLUSIVE"
    REFUTED_IN_SCOPE = "REFUTED_IN_SCOPE"


class VerdictDecision(str, Enum):
    ADVANCE = "ADVANCE"
    REVISE = "REVISE"
    DEFER = "DEFER"
    REJECT = "REJECT"


class EvidenceClass(str, Enum):
    INDEPENDENT_OOS = "INDEPENDENT_OOS"
    HISTORICAL_PASS = "HISTORICAL_PASS"
    NOT_EVALUATED = "NOT_EVALUATED"


class OwnLifecycleState(str, Enum):
    PROPOSED = "PROPOSED"
    TRIAGED = "TRIAGED"
    REGISTERED = "REGISTERED"
    IMPLEMENTED = "IMPLEMENTED"
    IS_EVALUATED = "IS_EVALUATED"
    FREEZE_PENDING = "FREEZE_PENDING"
    FROZEN = "FROZEN"
    OOS_EVALUATED = "OOS_EVALUATED"
    LIVE_PILOT_READY = "LIVE_PILOT_READY"
    REPORTED = "REPORTED"
    NEXT_RESEARCH = "NEXT_RESEARCH"
    REFINED = "REFINED"
    REJECTED = "REJECTED"
    INVALID = "INVALID"
    EXACT_DUPLICATE = "EXACT_DUPLICATE"
    DEFERRED = "DEFERRED"
    BLOCKED_DATA = "BLOCKED_DATA"
    BLOCKED_CAPABILITY = "BLOCKED_CAPABILITY"
    BLOCKED_POLICY = "BLOCKED_POLICY"
    BLOCKED_EXECUTION = "BLOCKED_EXECUTION"


class WQLifecycleState(str, Enum):
    GENERATED = "GENERATED"
    SYNTAX_VALID = "SYNTAX_VALID"
    SIMULATED = "SIMULATED"
    METRIC_CHECKED = "METRIC_CHECKED"
    SUBMISSION_CHECKED = "SUBMISSION_CHECKED"
    SUBMITTABLE = "SUBMITTABLE"
    REPORTED = "REPORTED"
    NEXT_RESEARCH = "NEXT_RESEARCH"
    SUBMITTED = "SUBMITTED"
    CHECKS_PENDING = "CHECKS_PENDING"
    CHECK_UNVERIFIED = "CHECK_UNVERIFIED"
    UNVERIFIABLE_WITHOUT_SUBMIT = "UNVERIFIABLE_WITHOUT_SUBMIT"
    CHECKS_FAIL = "CHECKS_FAIL"
    CORR_BLOCKED = "CORR_BLOCKED"


class TriageClass(str, Enum):
    HARD_BLOCK = "HARD_BLOCK"
    READY = "READY"
    PROBE_REQUIRED = "PROBE_REQUIRED"
    REPLICATION = "REPLICATION"
    DEFERRED = "DEFERRED"


class CliProvider(str, Enum):
    AGY = "agy"
    CLAUDE = "claude"
    CODEX = "codex"


class JobStatus(str, Enum):
    OK = "OK"
    NEED_INPUT = "NEED_INPUT"
    BLOCKED = "BLOCKED"
    INCONCLUSIVE = "INCONCLUSIVE"
    TECHNICAL_FAILURE = "TECHNICAL_FAILURE"


class LessonType(str, Enum):
    CLOSED_SCOPE = "CLOSED_SCOPE"
    ECONOMIC_REJECT = "ECONOMIC_REJECT"
    DEV_POSITIVE_PATTERN = "DEV_POSITIVE_PATTERN"
    BOUNDARY_CONDITION = "BOUNDARY_CONDITION"
    MECHANISM_EVIDENCE = "MECHANISM_EVIDENCE"
    COMPETING_EVIDENCE = "COMPETING_EVIDENCE"
    CONTRADICTION = "CONTRADICTION"
    EVIDENCE_GAP = "EVIDENCE_GAP"
    IMPL_DEFECT = "IMPL_DEFECT"
    DATA_GAP = "DATA_GAP"


class LedgerProtocol(Protocol):
    def append_event(self, event: LedgerEvent) -> str: ...

    def query_events(
        self, *, table: str, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]: ...


def canonical_json(value: Any) -> str:
    """Return sorted, compact JSON that preserves Unicode and rejects NaN and Infinity."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def canonical_json_hash(payload: BaseModel | dict[str, Any]) -> str:
    """Hash the sorted, compact UTF-8 JSON representation of a payload."""
    data = (
        payload.model_dump(mode="json", exclude_none=False)
        if isinstance(payload, BaseModel)
        else payload
    )
    return sha256(canonical_json(data).encode("utf-8")).hexdigest()


def assert_market_clock(
    event_ms: int, available_ms: int, decision_ms: int, execution_ms: int
) -> None:
    """Enforce data availability at decision time and execution after the decision."""
    timestamps = (event_ms, available_ms, decision_ms, execution_ms)
    if any(isinstance(ts, bool) or not isinstance(ts, int) for ts in timestamps):
        raise LookaheadViolationError(
            f"Market clock timestamps must be integer epoch milliseconds, got {timestamps!r}"
        )
    if not event_ms <= available_ms <= decision_ms < execution_ms:
        raise LookaheadViolationError(
            "Expected event_ms <= available_ms <= decision_ms < execution_ms, "
            f"got {event_ms=}, {available_ms=}, {decision_ms=}, {execution_ms=}"
        )
