"""OOS-isolated Procedural Retrospective (09 §4.5 [H05], 11 §5.11, §13, P18, R-21).

A retrospective looks at *how the research process failed* (implementation defects, schema
errors, tool misuse, latency and token use), never at *what worked in the market*. Its inputs
are collected from the zone-local Zone A ledger only, and any trace of Stage 4/5, OOS, Zone B,
sealed data, ``LIVE_PILOT_READY``, PASS/FAIL outcomes, Sharpe or rankings raises
``RetrospectiveContaminationError`` instead of being silently dropped. The model's proposal is
screened the same way and may only target a pinned Skill markdown, never policy or evaluation
files. Nothing here touches BRAIN.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Final

from core.context_compiler import ContextCompiler, ContextItem
from core.contracts import JobStatus, ZoneId, canonical_json_hash
from core.exceptions import QuantOSException, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from core.prompt_compiler import PromptCompiler
from core.schemas import BudgetDelta, BudgetRequest, PromptJob
from registry.ledger import AppendOnlyLedger
from research.diagnosis.skill_lifecycle import (
    POLICY_VERSION,
    InvalidSkillProposalError,
    SkillApprovalError,
    validate_skill_target,
)

__all__ = [
    "NoProceduralRecordsError",
    "ProceduralRetrospectiveEngine",
    "RetrospectiveContaminationError",
    "RetrospectiveGenerationError",
]

SKILL_ID: Final = "procedural_retrospective"
_ROLE: Final = "RESEARCHER"
_CONTEXT_MODE: Final = "RETROSPECTIVE"
_JOB_TIMEOUT_SEC: Final = 180
_MAX_OUTPUT_TOKENS: Final = 4096
_QUERY_LIMIT: Final = 100_000
_SCHEMA_ERROR_EVENT: Final = "SCHEMA_VALIDATION_ERROR"
_TOOL_MISUSE_EVENT: Final = "TOOL_MISUSE"
_INVOCATION_EVENT: Final = "MODEL_CLI_INVOCATION"
_INVOCATION_FIELDS: Final[tuple[str, ...]] = (
    "job_id",
    "card_id",
    "model_manifest_id",
    "cli_provider",
    "model_name",
    "prompt_sha256",
    "output_sha256",
    "exit_code",
    "wall_time_sec",
    "quota_exhausted",
    "tokens",
)
_BARRED_STAGES: Final = frozenset({4, 5})

_TOKEN_SPLIT: Final = re.compile(r"[^0-9a-z]+")
_CAMEL_BOUNDARY: Final = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_Tokens = tuple[str, ...]


def _tokens(text: str) -> _Tokens:
    split = _CAMEL_BOUNDARY.sub("_", text).lower()
    return tuple(token for token in _TOKEN_SPLIT.split(split) if token)


def _patterns(*names: str) -> frozenset[_Tokens]:
    return frozenset(_tokens(name) for name in names)


# Evaluation-side material a procedural retrospective must never see (P18, H05, 11 §13).
_BARRED: Final = _patterns(
    "oos", "out_of_sample", "zone_b", "zoneb", "sealed", "holdout", "hold_out", "held_out",
    "heldout", "live_pilot", "stage_4", "stage_5", "stage4", "stage5", "sharpe", "ranking",
    "rankings", "leaderboard", "verdict", "verdicts", "pass_fail", "passfail", "pass_bit",
    "passbit", "pass_rate", "fail_rate",
)  # fmt: skip
# A *process* metric, not a PASS/FAIL outcome: schema_first_pass_rate is allowed.
_PROCESS_ALLOWED: Final = _tokens("first_pass_rate")


class RetrospectiveContaminationError(PermissionError):
    """Stage 4/5, OOS, PASS/FAIL or ranking material reached a procedural retrospective."""


class RetrospectiveGenerationError(QuantOSException):
    """The retrospective could not produce a valid Skill proposal."""


class NoProceduralRecordsError(RetrospectiveGenerationError):
    """The campaign has no procedural defect records to learn from."""


def _contains(haystack: _Tokens, needle: _Tokens) -> bool:
    size = len(needle)
    return any(haystack[i : i + size] == needle for i in range(len(haystack) - size + 1))


def _strip_allowed(tokens: _Tokens) -> _Tokens:
    size = len(_PROCESS_ALLOWED)
    out: list[str] = []
    index = 0
    while index < len(tokens):
        if tokens[index : index + size] == _PROCESS_ALLOWED:
            index += size
            continue
        out.append(tokens[index])
        index += 1
    return tuple(out)


def _barred_hit(text: str) -> str | None:
    tokens = _strip_allowed(_tokens(text))
    for pattern in sorted(_BARRED):
        if _contains(tokens, pattern):
            return "_".join(pattern)
    return None


def _walk(value: Any, path: str) -> Iterator[tuple[str, str | None, Any]]:
    """Yield ``(path, key, leaf)`` for every string key and scalar leaf."""
    if isinstance(value, Mapping):
        for key, child in value.items():
            yield f"{path}.{key}", str(key), None
            yield from _walk(child, f"{path}.{key}")
            if str(key).lower() == "stage" and not isinstance(child, (Mapping, list)):
                yield f"{path}.{key}", "stage", child
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            yield from _walk(child, f"{path}[{index}]")
    else:
        yield path, None, value


def _scan(value: Any, where: str) -> None:
    """Raise when ``value`` carries any evaluation-side marker (keys, text or stage 4/5)."""
    for path, key, leaf in _walk(value, where):
        if key is not None and leaf is None:
            hit = _barred_hit(key)
            if hit is not None:
                raise RetrospectiveContaminationError(f"{path}: barred field name ({hit})")
        elif key == "stage":
            stage = leaf
            numeric = (
                isinstance(stage, (int, float))
                and not isinstance(stage, bool)
                and stage in _BARRED_STAGES
            )
            text = isinstance(stage, str) and {"4", "5"} & set(_tokens(stage))
            if numeric or text:
                raise RetrospectiveContaminationError(f"{path}: stage {stage!r} is barred")
        elif isinstance(leaf, str):
            hit = _barred_hit(leaf)
            if hit is not None:
                raise RetrospectiveContaminationError(f"{path}: barred text ({hit})")


def _json(raw: str, what: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{what} is not valid JSON") from exc


def _measurement(value: object, name: str, event_id: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} of {event_id} must be a finite non-negative number: {value!r}")
    return float(value)


def _nonblank(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string, got {value!r}")
    return value


def _artifact_schema() -> dict[str, Any]:
    text = {"type": "string", "minLength": 1}
    texts = {"type": "array", "minItems": 1, "items": text}
    return {
        "type": "object",
        "required": [
            "affected_skill",
            "evidence_refs",
            "minimal_diff",
            "test_fixtures",
            "regression_risks",
            "rollback_version",
        ],
        "additionalProperties": False,
        "properties": {
            "affected_skill": text,
            "evidence_refs": texts,
            "minimal_diff": text,
            "test_fixtures": texts,
            "regression_risks": texts,
            "rollback_version": text,
        },
    }


class ProceduralRetrospectiveEngine:
    """Collect procedural-only inputs, trigger and generate a validated Skill proposal."""

    def __init__(
        self,
        prompt_compiler: PromptCompiler,
        context_compiler: ContextCompiler,
        gateway: ModelGateway,
        ledger: AppendOnlyLedger,
        *,
        impl_defect_trigger_count: int = 3,
    ) -> None:
        if ledger.zone is not ZoneId.ZONE_A:
            raise ZoneAccessDeniedError("procedural retrospective requires a Zone A ledger")
        if (
            isinstance(impl_defect_trigger_count, bool)
            or not isinstance(impl_defect_trigger_count, int)
            or impl_defect_trigger_count < 1
        ):
            raise ValueError(
                f"impl_defect_trigger_count must be a positive int, got {impl_defect_trigger_count!r}"
            )
        self._prompts = prompt_compiler
        self._contexts = context_compiler
        self._gateway = gateway
        self._ledger = ledger
        self._trigger_count = impl_defect_trigger_count

    # ---------------------------------------------------------------- ledger reads
    def _table(self, table: str, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        rows = self._ledger.query_events(table=table, filters=filters, limit=_QUERY_LIMIT)
        if len(rows) >= _QUERY_LIMIT:
            raise RuntimeError(f"{table} result reached the query limit; refusing a partial read")
        return rows

    def _defect_lessons(
        self, campaign_id: str
    ) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
        """Active, unsuperseded PROCEDURAL/IMPL_DEFECT lessons whose source runs are in-campaign."""
        lessons = self._table("lessons")
        superseded = {row["supersedes_seq_id"] for row in lessons if row["supersedes_seq_id"]}
        runs: dict[str, list[dict[str, Any]]] = {}
        for run in self._table("runs"):
            runs.setdefault(run["run_id"], []).append(run)
        selected: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        for lesson in lessons:
            if (
                lesson["learning_kind"] != "PROCEDURAL"
                or lesson["lesson_type"] != "IMPL_DEFECT"
                or lesson["status"] != "ACTIVE"
                or lesson["seq_id"] in superseded
            ):
                continue
            source_ids = _json(lesson["source_runs_json"], "lesson source_runs_json")
            source_runs = [run for run_id in source_ids for run in runs.get(str(run_id), [])]
            if any(run["campaign_id"] == campaign_id for run in source_runs):
                selected.append((lesson, source_runs))
        return selected

    def _events(self, campaign_id: str, event_type: str) -> list[dict[str, Any]]:
        return self._table("events", {"event_type": event_type, "campaign_id": campaign_id})

    # ------------------------------------------------------------------- collect
    def collect_procedural_inputs(self, campaign_id: str) -> dict[str, Any]:
        """Gather only IMPL_DEFECT lessons, schema errors, tool misuse and latency/token usage.

        Raises ``RetrospectiveContaminationError`` if any collected record (or its source run)
        carries Stage 4/5, OOS/Zone B/sealed, ``LIVE_PILOT_READY``, PASS/FAIL or ranking data.
        """
        _nonblank(campaign_id, "campaign_id")
        lessons: list[dict[str, Any]] = []
        for lesson, source_runs in self._defect_lessons(campaign_id):
            lesson_id = lesson["lesson_id"]
            for run in source_runs:
                if run["stage"] in _BARRED_STAGES:
                    raise RetrospectiveContaminationError(
                        f"lesson {lesson_id} derives from stage {run['stage']} run {run['run_id']}"
                    )
            item = {
                "lesson_id": lesson_id,
                "seq_id": lesson["seq_id"],
                "hypothesis_version": lesson["hypothesis_version"],
                "scope": _json(lesson["scope_json"], "lesson scope_json"),
                "source_runs": _json(lesson["source_runs_json"], "lesson source_runs_json"),
                "failure_tags": _json(lesson["failure_tags_json"], "lesson failure_tags_json"),
                "payload": _json(lesson["payload_json"], "lesson payload_json"),
            }
            _scan(item, f"lesson {lesson_id}")
            lessons.append(item)

        def event_items(event_type: str, fields: Iterable[str] | None) -> list[dict[str, Any]]:
            items: list[dict[str, Any]] = []
            for row in self._events(campaign_id, event_type):
                payload = _json(row["payload_json"], f"event {row['event_id']} payload")
                if not isinstance(payload, dict):
                    raise ValueError(  # noqa: TRY004 - malformed ledger row, not a caller type error
                        f"event {row['event_id']} payload must be an object"
                    )
                if fields is not None:
                    payload = {key: payload[key] for key in fields if key in payload}
                item = {"event_id": row["event_id"], "event_type": event_type, "payload": payload}
                _scan(item, f"event {row['event_id']}")
                items.append(item)
            return items

        schema_errors = event_items(_SCHEMA_ERROR_EVENT, None)
        tool_misuse = event_items(_TOOL_MISUSE_EVENT, None)
        invocations = event_items(_INVOCATION_EVENT, _INVOCATION_FIELDS)
        usage = self._usage(invocations)
        record_refs = [item["lesson_id"] for item in lessons] + [
            item["event_id"] for item in (*schema_errors, *tool_misuse, *invocations)
        ]
        inputs: dict[str, Any] = {
            "campaign_id": campaign_id,
            "impl_defect_lessons": lessons,
            "schema_errors": schema_errors,
            "tool_misuse": tool_misuse,
            "invocations": invocations,
            "usage": usage,
            "record_refs": list(dict.fromkeys(record_refs)),
        }
        inputs["inputs_sha256"] = canonical_json_hash(inputs)
        return inputs

    @staticmethod
    def _usage(invocations: list[dict[str, Any]]) -> dict[str, Any]:
        wall = 0.0
        tokens = 0.0
        tokens_known = True
        for item in invocations:
            payload, event_id = item["payload"], item["event_id"]
            if "wall_time_sec" not in payload:
                raise ValueError(f"wall_time_sec of {event_id} is missing")
            wall += _measurement(payload["wall_time_sec"], "wall_time_sec", event_id)
            if "tokens" in payload:
                tokens += _measurement(payload["tokens"], "tokens", event_id)
            else:
                tokens_known = False
        return {
            "invocation_count": len(invocations),
            "total_wall_time_sec": wall,
            # Never invent token counts: unknown if any invocation did not record them.
            "total_tokens": tokens if tokens_known and invocations else None,
        }

    # ------------------------------------------------------------------- trigger
    def should_trigger(self, campaign_id: str, *, campaign_ended: bool = False) -> bool:
        """True on campaign end or once enough unsuperseded IMPL_DEFECT lessons accumulated."""
        _nonblank(campaign_id, "campaign_id")
        if campaign_ended:
            return True
        return len(self._defect_lessons(campaign_id)) >= self._trigger_count

    # ------------------------------------------------------------------ generate
    def generate_skill_proposal(self, campaign_id: str) -> dict[str, Any]:
        """Ask a subscription CLI for one minimal Skill diff and persist it as PROPOSED."""
        inputs = self.collect_procedural_inputs(campaign_id)
        if not (inputs["impl_defect_lessons"] or inputs["schema_errors"] or inputs["tool_misuse"]):
            raise NoProceduralRecordsError(
                f"campaign {campaign_id!r} has no procedural defect records to retrospect"
            )
        proposal_id = (
            "skp_"
            + canonical_json_hash(
                {"campaign_id": campaign_id, "inputs_sha256": inputs["inputs_sha256"]}
            )[:16]
        )
        existing = self._ledger.query_events(
            table="skill_proposals", filters={"proposal_id": proposal_id}, limit=1
        )
        if existing:
            stored = _json(existing[0]["payload_json"], "stored proposal")
            if not isinstance(stored, dict):
                raise ValueError(f"stored proposal {proposal_id} is not an object")
            return stored
        artifact, proposer = self._ask_model(campaign_id, inputs)
        proposal = self._validated(artifact, campaign_id, proposal_id, inputs)
        self._ledger.insert_record(
            "skill_proposals",
            {
                "proposal_id": proposal_id,
                "skill_name": proposal["affected_skill"],
                "skill_version": proposal["proposed_version"],
                "proposer": proposer,
                "status": "PROPOSED",
                "payload_json": {**proposal, "proposer": proposer},
            },
            idempotency_key=f"{proposal_id}:PROPOSED",
        )
        return proposal

    def _context_items(self, inputs: dict[str, Any]) -> list[ContextItem]:
        items: list[ContextItem] = []
        for lesson in inputs["impl_defect_lessons"]:
            items.append(self._item(lesson["lesson_id"], "IMPL_DEFECT_LESSON", lesson))
        for key in ("schema_errors", "tool_misuse", "invocations"):
            for event in inputs[key]:
                items.append(self._item(event["event_id"], key.upper(), event))
        return items

    @staticmethod
    def _item(item_id: str, kind: str, content: dict[str, Any]) -> ContextItem:
        return ContextItem(
            item_id=item_id,
            source_kind=kind,
            zone=ZoneId.ZONE_A,
            provenance_tags=("procedural_record",),
            content={"record": content},
        )

    def _ask_model(self, campaign_id: str, inputs: dict[str, Any]) -> tuple[dict[str, Any], str]:
        pack = self._contexts.compile(
            role=_ROLE,
            task_id=SKILL_ID,
            context_mode=_CONTEXT_MODE,
            candidates=self._context_items(inputs),
            token_budget=64_000,
            strict=True,
        )
        provider, model, _ = self._gateway.select_route(_ROLE)
        # The gateway's budget manager is the only quota authority; reserve through it.
        budget = self._gateway._budget
        job_id = f"{SKILL_ID}_{inputs['inputs_sha256'][:16]}_{datetime.now(UTC):%H%M%S%f}"
        reservation = budget.reserve(
            BudgetRequest(
                request_id=job_id,
                cli_provider=provider,
                calls=1,
                session_wall_sec=_JOB_TIMEOUT_SEC,
            ),
            campaign_id=campaign_id,
        )
        artifact_schema = _artifact_schema()
        schema: dict[str, Any] = {
            "type": "object",
            "required": ["status"],
            "additionalProperties": False,
            "properties": {
                "status": {"enum": [status.value for status in JobStatus]},
                "artifact": artifact_schema,
                "artifact_type": {"type": "string"},
                "evidence_refs": {"type": "array", "items": {"type": "string"}},
                "assumptions": {"type": "array", "items": {"type": "string"}},
                "limitations": {"type": "array", "items": {"type": "string"}},
                "proposed_next_action": {"type": ["string", "null"]},
            },
            "if": {"properties": {"status": {"const": "OK"}}},
            "then": {"required": ["artifact"]},
        }
        try:
            job = PromptJob(
                job_id=job_id,
                zone=ZoneId.ZONE_A,
                role=_ROLE,
                task_id=SKILL_ID,
                # Gateway events are keyed by mandate_id; keep them out of the campaign's own
                # process records so a retrospective never feeds on its own invocations.
                mandate_id=f"{SKILL_ID}:{campaign_id}",
                cycle_id=None,
                card_id=None,
                policy_hash=canonical_json_hash(
                    {"policy_version": POLICY_VERSION, "task": SKILL_ID, "campaign": campaign_id}
                ),
                role_version=self._prompts._roles[_ROLE].version,
                skill_version=self._prompts.skill_entry(SKILL_ID).version,
                adapter_version=self._prompts._adapters[provider].version,
                model_manifest_id=f"{provider.value}:{model}",
                context_snapshot_id=pack.snapshot_id,
                context_mode=_CONTEXT_MODE,
                allowed_tools=[],
                allowed_dataset_ids=[],
                allowed_windows=[],
                budget_reservation_id=reservation.reservation_id,
                max_tool_calls=0,
                max_output_tokens=_MAX_OUTPUT_TOKENS,
                deadline=(datetime.now(UTC) + timedelta(seconds=_JOB_TIMEOUT_SEC)).strftime(
                    "%Y-%m-%dT%H:%M:%S.%fZ"
                ),
                output_schema_version="1.0",
            )
            compiled = self._prompts.compile_job(
                job=job,
                context_pack=pack,
                policy_digest_vars={
                    "mandate_summary": "Procedural retrospective: improve research process only",
                    "policy_version": POLICY_VERSION,
                },
                task_inputs={
                    "campaign_ref": campaign_id,
                    "process_record_refs": inputs["record_refs"],
                },
                output_schema=schema,
                cli_provider=provider.value,
            )
            with TemporaryDirectory(prefix="retro-prompt-") as directory:
                result = self._gateway.execute_job(
                    job, compiled.text(), schema, work_dir=Path(directory)
                )
        finally:
            # The gateway settles its own lease; cancel only a reservation it never touched.
            try:
                budget.settle(reservation.reservation_id, BudgetDelta(), "CANCELLED")
            except ValueError as exc:
                if (
                    str(exc)
                    != f"reservation {reservation.reservation_id!r} is unknown or already settled"
                ):
                    raise
        if result.status is not JobStatus.OK or not isinstance(result.artifact, dict):
            raise RetrospectiveGenerationError(
                f"{SKILL_ID} returned {result.status.value}: {result.limitations}"
            )
        proposer = f"{provider.value}:{model}"
        events = self._ledger.query_events(
            filters={"event_type": _INVOCATION_EVENT, "correlation_id": job_id}
        )
        if events:
            used = _json(events[-1]["payload_json"], "invocation payload")
            proposer = f"{used['cli_provider']}:{used['model_name']}"
        return dict(result.artifact), proposer

    def _validated(
        self,
        artifact: dict[str, Any],
        campaign_id: str,
        proposal_id: str,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        _scan(artifact, "proposal")
        skill = validate_skill_target(artifact["affected_skill"])
        pinned = {
            f"skills/{self._prompts.skill_entry(skill_id).file}": skill_id
            for skill_id in sorted(self._prompts.skill_ids)
        }
        if skill not in pinned:
            raise SkillApprovalError(
                f"{skill!r} is not a manifest-pinned Skill markdown under skills/"
            )
        known = set(inputs["record_refs"])
        refs = artifact["evidence_refs"]
        unknown = [ref for ref in refs if ref not in known]
        if unknown:
            raise InvalidSkillProposalError(
                f"evidence_refs not among the collected procedural records: {unknown}"
            )
        current = self._prompts.skill_entry(pinned[skill]).version
        rollback = artifact["rollback_version"]
        if rollback != current:
            raise InvalidSkillProposalError(
                f"rollback_version {rollback!r} must equal the pinned version {current!r} of {skill}"
            )
        return {
            "proposal_id": proposal_id,
            "campaign_id": campaign_id,
            "affected_skill": skill,
            "evidence_refs": list(refs),
            "minimal_diff": artifact["minimal_diff"],
            "test_fixtures": list(artifact["test_fixtures"]),
            "regression_risks": list(artifact["regression_risks"]),
            "rollback_version": rollback,
            "proposed_version": f"{rollback}+{proposal_id}",
            "inputs_sha256": inputs["inputs_sha256"],
            "policy_version": POLICY_VERSION,
            "status": "PROPOSED",
        }
