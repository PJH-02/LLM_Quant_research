"""Route official WorldQuant check failures to technical retry, GA or W1 research."""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from pydantic import TypeAdapter, ValidationError
from pydantic.dataclasses import dataclass as validated_dataclass

from core.model_gateway import ModelGateway
from silos.worldquant.judge import WQEvaluationResult
from silos.worldquant.w1_seeder import (
    _DEFAULT_SKILL_DIR,
    _DRAFT_CONFIG,
    WQTemplateDraft,
    ZoneIsolationFilterError,
    _check_atom,
    _execute_wq_skill,
    _has_submission_text,
    _nonblank_text,
)

_LOG = logging.getLogger(__name__)
_TECHNICAL = {
    "CHECK_UNVERIFIED",
    "ERROR",
    "CHECK_PENDING",
    "CHECKS_PENDING",
    "PENDING",
    "UNVERIFIED",
    "UNVERIFIABLE_WITHOUT_SUBMIT",
}
_RESEARCH_CHECKS = {"SHARPE", "FITNESS", "CORR", "CORRELATION"}
_MutationClass = Literal[
    "turnover",
    "decay",
    "settings",
    "neutralization",
    "universe",
    "field_swap",
    "operator_swap",
]
_SNAPSHOT_FIELDS = {
    "alpha_id",
    "account",
    "account_role",
    "region",
    "universe",
    "delay",
    "sharpe",
    "fitness",
    "turnover",
    "returns",
    "drawdown",
    "checks",
    "required_checks",
    "status",
    "source",
    "check_version",
    "checked_at",
    "policy_version",
}


@validated_dataclass(frozen=True, config=_DRAFT_CONFIG)
class _MutationClassProposal:
    action: Literal["MutationClassProposal"]
    mutation_class: _MutationClass
    reason: str


@validated_dataclass(frozen=True, config=_DRAFT_CONFIG)
class _NewTemplateDraft:
    action: Literal["NewTemplateDraft"]
    draft: WQTemplateDraft
    reason: str


@validated_dataclass(frozen=True, config=_DRAFT_CONFIG)
class _Defer:
    action: Literal["DEFER"]
    reason: str


_DIAGNOSIS: TypeAdapter[_MutationClassProposal | _NewTemplateDraft | _Defer] = TypeAdapter(
    _MutationClassProposal | _NewTemplateDraft | _Defer,
)


@dataclass
class _FailureRun:
    checked_at: datetime
    alpha_ids: set[str]
    counts: dict[str, int]
    attempted: set[str]


def _defer(reason: str) -> dict[str, Any]:
    return {"action": "DEFER", "reason": reason, "include_in_learning": False}


def _safe_context_text(value: Any) -> str | None:
    if not _nonblank_text(value) or len(value) > 4096 or _has_submission_text(value):
        return None
    try:
        _check_atom(value, set(), origin_metadata=True)
    except ZoneIsolationFilterError:
        _LOG.debug("Omitted restricted WorldQuant diagnosis metadata")
        return None
    return value.strip()


class W1FailureDiagnoser:
    def __init__(self, gateway: ModelGateway, skill_dir: Path = _DEFAULT_SKILL_DIR) -> None:
        self._gateway = gateway
        self._skill_dir = skill_dir
        self._runs: dict[tuple[str, str, str | None, str | None, int | None, str], _FailureRun] = {}
        self._lock = Lock()

    def _observe_failures(
        self,
        evaluation: WQEvaluationResult,
        campaign_id: str,
        family: str,
        eligible_checks: set[str],
    ) -> dict[str, int]:
        snapshot = evaluation.check_snapshot
        scope = (
            campaign_id,
            snapshot.account,
            snapshot.region,
            snapshot.universe,
            snapshot.delay,
            family,
        )
        checked_at = datetime.fromisoformat(snapshot.checked_at)
        with self._lock:
            previous = self._runs.get(scope)
            alpha_ids = {snapshot.alpha_id}
            if previous is not None:
                if checked_at < previous.checked_at:
                    return {}
                if checked_at == previous.checked_at:
                    if snapshot.alpha_id in previous.alpha_ids:
                        return {}
                    alpha_ids.update(previous.alpha_ids)
            counts = previous.counts.copy() if previous else {}
            attempted = previous.attempted.copy() if previous else set()
            for name, outcome in snapshot.checks.items():
                if outcome == "FAIL":
                    counts[name] = counts.get(name, 0) + 1
                else:
                    counts.pop(name, None)
                    attempted.discard(name)
            repeated = {
                name: counts[name]
                for name in sorted(eligible_checks - attempted)
                if counts.get(name, 0) >= 2
            }
            attempted.update(repeated)
            self._runs[scope] = _FailureRun(checked_at, alpha_ids, counts, attempted)
            return repeated

    def diagnose(
        self,
        eval_result: WQEvaluationResult,
        *,
        campaign_id: str,
        family: str | None = None,
        expression: str | None = None,
    ) -> dict[str, Any]:
        snapshot = eval_result.check_snapshot
        state = eval_result.lifecycle_state.upper()
        failed = sorted(name for name, result in snapshot.checks.items() if result == "FAIL")
        if (
            state in _TECHNICAL
            or snapshot.status.upper() in _TECHNICAL
            or snapshot.source != "OFFICIAL"
            or state != snapshot.status.upper()
            or snapshot.account_role != "research_consultant"
            or snapshot.account != eval_result.account_alias
            or snapshot.alpha_id != eval_result.alpha_id
            or snapshot.checked_at != eval_result.checked_at_utc
            or any(result in _TECHNICAL for result in snapshot.checks.values())
            or any(name.upper() in _TECHNICAL for name in failed)
        ):
            return {"action": "RETRY_TECHNICAL_CHECK", "include_in_learning": False}

        parts = {name: set(re.findall(r"[A-Z0-9]+", name.upper())) for name in failed}
        mutation: _MutationClass | None = None
        if any("TURNOVER" in tokens for tokens in parts.values()):
            mutation = "turnover"
        elif any(
            tokens & {"WEIGHT", "SUBUNIVERSE"} or {"SUB", "UNIVERSE"} <= tokens
            for tokens in parts.values()
        ):
            mutation = "settings"
        family = _safe_context_text(
            family if family is not None else eval_result.report_summary.get("family")
        )
        repeated: dict[str, int] = {}
        if family is not None:
            eligible = {name for name, tokens in parts.items() if tokens & _RESEARCH_CHECKS}
            repeated = self._observe_failures(
                eval_result,
                campaign_id,
                family,
                eligible if mutation is None else set(),
            )
        if mutation is not None:
            return {
                "action": "DELEGATE_DIRECTED_MUTATION",
                "mutation_class": mutation,
                "failed_checks": failed,
            }
        if not repeated:
            return _defer("No new repeated official research failure identified for a WQ family")
        context = {
            "official_check_snapshot": snapshot.model_dump(mode="json", include=_SNAPSHOT_FIELDS),
            "failed_checks": failed,
            "consecutive_failures": repeated,
            "family": family,
        }
        expression = _safe_context_text(
            expression if expression is not None else eval_result.report_summary.get("expression")
        )
        if expression is not None:
            context["expression"] = expression
        call = _execute_wq_skill(
            self._gateway,
            self._skill_dir,
            "WQ_FAILURE_DIAGNOSIS",
            campaign_id,
            context,
            _DIAGNOSIS.json_schema(),
        )
        if call.result is None:
            diagnosis = _defer("Model gateway unavailable")
        else:
            diagnosis = _validate_diagnosis(call.result.artifact)
        call.record(
            self._gateway._ledger,
            campaign_id,
            {
                "outcome": diagnosis["action"],
                "family": family,
                "alpha_id": snapshot.alpha_id,
                "failed_checks": list(repeated),
            },
        )
        return diagnosis


def _validate_diagnosis(artifact: Any) -> dict[str, Any]:
    if not _has_submission_text(artifact):
        try:
            diagnosis = _DIAGNOSIS.validate_python(artifact)
        except ValidationError:
            pass
        else:
            if isinstance(diagnosis, _Defer):
                return _defer(diagnosis.reason)
            return asdict(diagnosis)
    _LOG.warning("WQ_FAILURE_DIAGNOSIS returned an invalid or restricted artifact")
    return _defer("Invalid or restricted diagnosis artifact")
