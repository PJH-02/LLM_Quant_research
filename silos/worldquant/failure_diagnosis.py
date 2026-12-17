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
from silos.worldquant.w1_seeder import _DRAFT_CONFIG, WQTemplateDraft, _execute_wq_skill
from skills.wq import WQ_FAILURE_DIAGNOSIS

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
    mutation_class: str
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


class W1FailureDiagnoser:
    def __init__(self, gateway: ModelGateway, skill_dir: Path) -> None:
        self._gateway = gateway
        self._skill_dir = skill_dir
        self._runs: dict[
            tuple[str, str, str | None, str | None, int | None, str | None], _FailureRun
        ] = {}
        self._lock = Lock()

    def _observe_failures(
        self,
        evaluation: WQEvaluationResult,
        campaign_id: str,
        failed_checks: list[str],
    ) -> dict[str, int]:
        snapshot = evaluation.check_snapshot
        family = evaluation.report_summary.get("family")
        scope = (
            campaign_id,
            snapshot.account,
            snapshot.region,
            snapshot.universe,
            snapshot.delay,
            family if isinstance(family, str) and family else None,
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
            previous_counts = previous.counts if previous else {}
            counts = {name: previous_counts.get(name, 0) + 1 for name in failed_checks}
            self._runs[scope] = _FailureRun(checked_at, alpha_ids, counts)
            return {name: count for name, count in counts.items() if count >= 2}

    def diagnose(self, eval_result: WQEvaluationResult, *, campaign_id: str) -> dict[str, Any]:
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
        repeated = self._observe_failures(eval_result, campaign_id, failed)
        if any("TURNOVER" in tokens for tokens in parts.values()):
            return {
                "action": "DELEGATE_DIRECTED_MUTATION",
                "mutation_class": "turnover",
                "failed_checks": failed,
            }
        if any(
            tokens & {"WEIGHT", "SUBUNIVERSE"} or {"SUB", "UNIVERSE"} <= tokens
            for tokens in parts.values()
        ):
            return {
                "action": "DELEGATE_DIRECTED_MUTATION",
                "mutation_class": "settings",
                "failed_checks": failed,
            }

        repeated_research = {
            name: count for name, count in repeated.items() if parts[name] & _RESEARCH_CHECKS
        }
        if not repeated_research:
            return {"action": "DEFER", "reason": "No repeated official research failure"}
        context = {
            "official_check_snapshot": snapshot.model_dump(mode="json", include=_SNAPSHOT_FIELDS),
            "failed_checks": failed,
            "consecutive_failures": repeated_research,
        }
        result = _execute_wq_skill(
            self._gateway,
            self._skill_dir,
            WQ_FAILURE_DIAGNOSIS,
            campaign_id,
            context,
            _DIAGNOSIS.json_schema(),
        )
        if result is None:
            return {"action": "DEFER", "reason": "Model gateway unavailable"}
        try:
            return asdict(_DIAGNOSIS.validate_python(result.artifact))
        except ValidationError:
            _LOG.warning("WQ_FAILURE_DIAGNOSIS returned an invalid artifact")
            return {"action": "DEFER", "reason": "Invalid diagnosis artifact"}
