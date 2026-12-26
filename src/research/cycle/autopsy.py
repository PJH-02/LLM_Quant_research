"""Quota-accounted prompt execution and Zone A lesson extraction."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from core.budget import BudgetManager
from core.cli_adapters import CLI_TIMEOUT
from core.clock import utc_iso
from core.context_compiler import ContextCompiler, ContextItem, ContextMode
from core.contracts import (
    CliProvider,
    EvidenceStatus,
    ExecutionStatus,
    JobStatus,
    LessonType,
    VerdictDecision,
    ZoneId,
    canonical_json_hash,
)
from core.exceptions import (
    BudgetExceededError,
    CliQuotaExhaustedError,
    PolicyViolationError,
    SchemaValidationError,
)
from core.model_gateway import DEADLINE_EXPIRED, SCHEMA_REJECTED, ModelGateway
from core.prompt_compiler import PromptCompiler
from core.schemas import (
    BudgetRequest,
    HypothesisCard,
    LedgerEvent,
    LessonRecord,
    PromptJob,
    ResearchMandate,
    VerdictRecord,
)
from core.work_dir import process_work_dir
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import load_mandate_policy
from research.requirements import listed, with_requirements

Role = Literal["DIRECTOR", "RESEARCHER", "ENGINEER", "REVIEWER"]
_FAMILY = {CliProvider.CODEX: "openai", CliProvider.CLAUDE: "anthropic", CliProvider.AGY: "google"}


# The host reports a failed CLI call as TECHNICAL_FAILURE; a model may not claim one.
# One job with its schema repairs has this long. Writing a strategy takes the longest: a real one
# took 123 s, and the next was cut off at 180 s.
_CALL_TIMEOUT_SEC = 300
_ENGINEER_TIMEOUT_SEC = 600
_MODEL_STATUSES = tuple(s for s in JobStatus if s is not JobStatus.TECHNICAL_FAILURE)
_STATUS_RULE = (
    f"{JobStatus.OK.value} means that the artifact is complete. With any other status the host "
    "discards the artifact and records your limitations as the reason. The status is about the "
    "job, not the finding: a complete artifact that reports a weak, negative or inconclusive "
    f"finding is {JobStatus.OK.value}."
)
ARTIFACT_REJECTED = "ARTIFACT_REJECTED"  # ledger event type
AUTOPSY_QUOTA_EXHAUSTED = "AUTOPSY_QUOTA_EXHAUSTED"  # ledger event type
AUDIT_REJECTED = "AUDIT_REJECTED"  # failure tag of a run whose audit gave no usable answer


class ArtifactRejectedError(SchemaValidationError):
    """The model declined the job, never met its output contract or ran out of time.

    Any other CLI failure (exit code) is a plain ``SchemaValidationError`` instead.
    """


@contextmanager
def _call_limit_as_quota(provider: CliProvider) -> Iterator[None]:
    """Report a reached call limit as an exhausted quota: either way the cycle has to wait.

    The gateway may have moved on from ``provider`` to the CLI whose limit it was.
    Not for a prompt over its token budget, which waiting does not cure.
    """
    try:
        yield
    except BudgetExceededError as exc:
        raise CliQuotaExhaustedError(exc.provider or provider.value, detail=str(exc)) from exc


def stage_reached(verdict: VerdictRecord) -> int:
    stage = (verdict.evidence_scope or {}).get("stage", 0)
    if type(stage) is not int or stage not in (0, 1, 2, 3):
        raise ValueError(f"Invalid Stage 0–3 verdict stage: {stage!r}")
    return stage


def card_version(card: HypothesisCard) -> str:
    return f"{card.card_id}:v{card.version}"


@dataclass(frozen=True)
class SkillResult:
    artifact: dict[str, Any]
    snapshot_id: str
    model_id: str
    family: str


@dataclass(frozen=True)
class SkillRunner:
    mandate: ResearchMandate
    budget: BudgetManager
    prompts: PromptCompiler
    contexts: ContextCompiler
    gateway: ModelGateway
    ledger: AppendOnlyLedger | None = None

    def record(
        self, event_type: str, skill: str, cycle_id: str, card_id: str | None, reason: str
    ) -> None:
        """Record why a skill gave no artifact."""
        if self.ledger is None:
            return
        event_id = f"evrl:{self.mandate.campaign_id}:{event_type}:{uuid4().hex}"
        payload: dict[str, Any] = {
            "skill": skill,
            "cycle_id": cycle_id,
            "card_id": card_id,
            "reason": reason,
        }
        self.ledger.append_event(
            LedgerEvent(
                event_id=event_id,
                event_type=event_type,
                timestamp=utc_iso(datetime.now(UTC)),
                actor="cycle_controller",
                node_id="local",
                campaign_id=self.mandate.campaign_id,
                silo=self.mandate.silo,
                spec_hash=canonical_json_hash(payload),
                policy_version=self.mandate.policy_version,
                visibility="LOCAL",
                correlation_id=cycle_id,
                payload=payload,
                idempotency_key=event_id,
            )
        )

    def rejection(
        self, skill: str, cycle_id: str, card_id: str | None, reason: str
    ) -> ArtifactRejectedError:
        """Record a model answer the host cannot use; the caller gives up only its own slot."""
        self.record(ARTIFACT_REJECTED, skill, cycle_id, card_id, reason)
        return ArtifactRejectedError(reason)

    def require_reviewer(self) -> None:
        """Raise as an exhausted quota if another family could not review an implementation now.

        This reserves nothing: the reservation of the review itself decides.
        """
        provider = self.gateway.reviewer_provider()
        call = BudgetRequest(
            request_id="reviewer_check",
            cli_provider=provider,
            calls=1,
            session_wall_sec=_CALL_TIMEOUT_SEC,
        )
        with _call_limit_as_quota(provider):
            self.budget.require_capacity(call, campaign_id=self.mandate.campaign_id)

    def run(
        self,
        *,
        skill: str,
        role: Role,
        mode: ContextMode,
        cycle_id: str,
        inputs: dict[str, Any],
        items: list[ContextItem],
        artifact_schema: dict[str, Any],
        card_id: str | None = None,
        exclude_family: str | None = None,
    ) -> SkillResult:
        pack = self.contexts.compile(
            role=role,
            task_id=skill,
            context_mode=mode,
            candidates=items,
            strict=True,
        )
        # The exclusion holds when the other families are out of quota: the caller stops instead.
        provider, model, _ = self.gateway.select_route(role, exclude_family=exclude_family)
        job_id = f"{skill}_{uuid4().hex}"
        timeout = _ENGINEER_TIMEOUT_SEC if role == "ENGINEER" else _CALL_TIMEOUT_SEC
        with _call_limit_as_quota(provider):
            reservation = self.budget.reserve(
                BudgetRequest(
                    request_id=job_id, cli_provider=provider, calls=1, session_wall_sec=timeout
                ),
                campaign_id=self.mandate.campaign_id,
            )
        schema = {
            "type": "object",
            "required": ["status"],
            "additionalProperties": False,
            "properties": {
                "status": {
                    "enum": [status.value for status in _MODEL_STATUSES],
                    "description": _STATUS_RULE,
                },
                "artifact": artifact_schema,
                "artifact_type": {"type": "string"},
                "evidence_refs": {"type": "array", "items": {"type": "string"}},
                "assumptions": {"type": "array", "items": {"type": "string"}},
                "limitations": {"type": "array", "items": {"type": "string"}},
                "proposed_next_action": {"type": ["string", "null"]},
            },
            "if": {"properties": {"status": {"const": "OK"}}},
            "then": {"required": ["artifact"]},
            "$defs": artifact_schema.get("$defs", {}),
        }
        try:
            job = PromptJob(
                job_id=job_id,
                zone=ZoneId.ZONE_A,
                role=role,
                task_id=skill,
                mandate_id=self.mandate.mandate_id,
                cycle_id=cycle_id,
                card_id=card_id,
                policy_hash=canonical_json_hash(self.mandate),
                role_version=self.prompts._roles[role].version,
                skill_version=self.prompts.skill_entry(skill).version,
                adapter_version=self.prompts._adapters[provider].version,
                model_manifest_id=f"{provider.value}:{model}",
                context_snapshot_id=pack.snapshot_id,
                context_mode=mode,
                allowed_tools=[],
                allowed_dataset_ids=self.mandate.allowed_dataset_ids,
                allowed_windows=self.mandate.allowed_windows,
                budget_reservation_id=reservation.reservation_id,
                max_tool_calls=0,
                max_output_tokens=4096,
                deadline=utc_iso(datetime.now(UTC) + timedelta(seconds=timeout)),
                output_schema_version="1.0",
            )
            compiled = self.prompts.compile_job(
                job=job,
                context_pack=pack,
                policy_digest_vars={
                    "mandate_summary": self.mandate.objective,
                    "policy_version": self.mandate.policy_version,
                },
                task_inputs=inputs,
                output_schema=schema,
                cli_provider=provider.value,
            )
            # The gateway reserves each repair and each other CLI it falls back to.
            with process_work_dir("evrl-prompt-") as directory, _call_limit_as_quota(provider):
                result = self.gateway.execute_job(
                    job,
                    compiled.text(),
                    schema,
                    work_dir=directory,
                    exclude_family=exclude_family,
                )
        finally:
            # Gateway normally settles its lease, including retries. A failure before
            # handoff (or an injected gateway) can leave the initial reservation open.
            self.budget.cancel_if_open(reservation.reservation_id)
        if result.status is not JobStatus.OK or not isinstance(result.artifact, dict):
            # A job that ran out of time costs its own Card, not the work of the whole cycle.
            answered = result.status is not JobStatus.TECHNICAL_FAILURE or any(
                text.startswith((SCHEMA_REJECTED, DEADLINE_EXPIRED)) or CLI_TIMEOUT in text
                for text in result.limitations
            )
            reason = f"{skill} returned {result.status.value}: {result.limitations}"
            if answered:
                raise self.rejection(skill, cycle_id, card_id, reason)
            raise SchemaValidationError(reason)
        if self.ledger is not None:
            events = self.ledger.query_events(
                filters={
                    "event_type": "MODEL_CLI_INVOCATION",
                    "correlation_id": job_id,
                }
            )
            if events:
                route = json.loads(events[-1]["payload_json"])
                provider, model = CliProvider(route["cli_provider"]), str(route["model_name"])
        return SkillResult(
            result.artifact, pack.snapshot_id, f"{provider.value}:{model}", _FAMILY[provider]
        )


def _lesson_type(verdict: VerdictRecord) -> LessonType:
    tags = set(verdict.failure_tags)
    if tags & {"DATA_GAP", "BLOCKED_DATA"}:
        return LessonType.DATA_GAP
    if AUDIT_REJECTED in tags:
        return LessonType.EVIDENCE_GAP  # the missing audit says nothing about the code
    if verdict.execution_status is not ExecutionStatus.VALID:
        return LessonType.IMPL_DEFECT
    if verdict.evidence_status is EvidenceStatus.REFUTED_IN_SCOPE:
        return LessonType.CLOSED_SCOPE
    if "INSUFFICIENT_EVIDENCE" in tags:
        return LessonType.EVIDENCE_GAP
    if "ECONOMIC_THRESHOLD_NOT_MET" in tags:
        return LessonType.ECONOMIC_REJECT
    if verdict.decision is VerdictDecision.ADVANCE and stage_reached(verdict) >= 2:
        return LessonType.DEV_POSITIVE_PATTERN
    return LessonType.EVIDENCE_GAP


def _accepted_types(verdict: VerdictRecord, category: LessonType) -> frozenset[LessonType]:
    """The lesson types a model may propose for ``verdict``; any other keeps ``category``."""
    if verdict.execution_status is not ExecutionStatus.VALID:
        return frozenset({category})
    if category in {LessonType.DEV_POSITIVE_PATTERN, LessonType.ECONOMIC_REJECT}:
        return frozenset(
            {
                category,
                LessonType.BOUNDARY_CONDITION,
                LessonType.MECHANISM_EVIDENCE,
                LessonType.COMPETING_EVIDENCE,
                LessonType.CONTRADICTION,
            }
        )
    if category is LessonType.CLOSED_SCOPE:
        return frozenset({category, LessonType.CONTRADICTION})
    return frozenset({category})


def _lesson_requirements(
    card: HypothesisCard, accepted: frozenset[LessonType], category: LessonType
) -> list[str]:
    requirements = [
        (
            f"type is one of: {listed(kind.value for kind in accepted)}; the host keeps "
            f"{category.value} for any other value."
        ),
        (
            "supported_competing_explanation is null or exactly one of these ids: "
            f"{listed(item.id for item in card.competing_explanations)}."
        ),
    ]
    if category is LessonType.EVIDENCE_GAP:
        requirements.append("next_test is not recorded for an EVIDENCE_GAP: leave it null.")
    return requirements


class AutopsyAndLessonExtractor:
    def __init__(
        self,
        prompt_compiler: PromptCompiler,
        context_compiler: ContextCompiler,
        gateway: ModelGateway,
        skill_dir: Path,
        *,
        skill_runner: SkillRunner | None = None,
    ) -> None:
        self._prompts = prompt_compiler
        self._contexts = context_compiler
        self._gateway = gateway
        self._skill_dir = skill_dir
        self._runner = skill_runner

    def run_autopsy(
        self,
        *,
        card: HypothesisCard,
        verdict: VerdictRecord,
        trade_summary: dict[str, Any],
        bt_summary: dict[str, Any],
        campaign_id: str,
        impl_family: str | None = None,
    ) -> LessonRecord:
        scope = verdict.evidence_scope or {}
        if scope.get("zone", ZoneId.ZONE_A.value) != ZoneId.ZONE_A.value:
            raise PolicyViolationError("autopsy requires Zone A evidence")
        version = card_version(card)
        source_runs = [verdict.run_id] if verdict.run_id else []
        category = _lesson_type(verdict)
        accepted = _accepted_types(verdict, category)
        learned: dict[str, Any] = {}
        if stage_reached(verdict) >= 2:
            runner = self._runner
            if runner is None:
                mandate = load_mandate_policy(
                    self._skill_dir.parent / "policies/mandates/crypto_evrl_lite_c1.yaml"
                ).mandate
                runner = SkillRunner(
                    mandate,
                    self._gateway.budget,
                    self._prompts,
                    self._contexts,
                    self._gateway,
                    cast(AppendOnlyLedger | None, self._gateway._ledger),
                )
            cycle_id = card.cycle_id or campaign_id
            try:
                lesson = runner.run(
                    skill="symmetric_autopsy",
                    role="REVIEWER",
                    mode="EMPIRICAL",
                    cycle_id=cycle_id,
                    card_id=card.card_id,
                    exclude_family=impl_family,
                    inputs={"hypothesis_version": version, "run_refs": source_runs},
                    items=[
                        ContextItem(
                            version,
                            "DEV_RESULT",
                            ZoneId.ZONE_A,
                            ("DEV",),
                            {
                                "card": card.model_dump(mode="json"),
                                "verdict": verdict.model_dump(mode="json", exclude={"uncertainty"}),
                                "trades": trade_summary,
                                "backtest": bt_summary,
                            },
                        )
                    ],
                    artifact_schema=with_requirements(
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "type": {"enum": [kind.value for kind in LessonType]},
                                "failed_prediction": {
                                    "enum": ["primary", "auxiliary", "both", "none"]
                                },
                                "supported_competing_explanation": {"type": ["string", "null"]},
                                "next_test": {"type": ["string", "null"]},
                            },
                        },
                        _lesson_requirements(card, accepted, category),
                    ),
                )
                learned = lesson.artifact
            except ArtifactRejectedError:
                learned = {}  # recorded by the runner; the verdict alone still gives a lesson
            except CliQuotaExhaustedError as exc:
                # A pause here would discard the backtests and verdicts this cycle already has.
                runner.record(
                    AUTOPSY_QUOTA_EXHAUSTED, "symmetric_autopsy", cycle_id, card.card_id, str(exc)
                )
            proposed = LessonType(learned.get("type", category.value))
            if proposed in accepted:
                category = proposed
        explanation = learned.get("supported_competing_explanation")
        if explanation not in {item.id for item in card.competing_explanations}:
            explanation = None
        return LessonRecord(
            lesson_id="lesson_"
            + canonical_json_hash(
                {
                    "campaign_id": campaign_id,
                    "version": version,
                    "verdict": verdict.verdict_id,
                }
            ),
            learning_kind="PROCEDURAL" if category is LessonType.IMPL_DEFECT else "MARKET",
            source_runs=source_runs,
            type=category,
            hypothesis_version=version,
            scope=scope,
            failed_prediction=learned.get("failed_prediction", "none"),
            failure_tags=verdict.failure_tags,
            supported_competing_explanation=explanation,
            next_test=learned.get("next_test") if category is not LessonType.EVIDENCE_GAP else None,
            claim_type="dev_observation",
            status="ACTIVE",
        )
