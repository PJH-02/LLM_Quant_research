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
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from core.clock import utc_iso
from core.context_compiler import ContextCompiler, ContextItem
from core.contracts import JobStatus, ZoneId, canonical_json_hash
from core.exceptions import QuantOSException, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from core.prompt_compiler import PromptCompiler, normalized_sha256
from core.schemas import BudgetRequest, PromptJob
from core.work_dir import process_work_dir
from registry.ledger import AppendOnlyLedger
from research.diagnosis.procedural_handoff import derive_impl_defect_lessons
from research.diagnosis.skill_lifecycle import (
    POLICY_VERSION,
    InvalidSkillProposalError,
    SkillApprovalError,
    canonical_campaign_id,
    validate_proposal_rows,
    validate_skill_target,
)
from research.diagnosis.skill_patch import (
    POLICY_LEVER_TOKENS,
    POLICY_PATH_MARKERS,
    TrustedPathError,
    _tokens,
    apply_skill_patch,
    parse_single_target_diff,
    read_trusted_text,
)
from research.requirements import listed, with_requirements

__all__ = [
    "InvalidProvenanceError",
    "NoProceduralRecordsError",
    "ProceduralRetrospectiveEngine",
    "RetrospectiveContaminationError",
    "RetrospectiveGenerationError",
]

SKILL_ID: Final = "procedural_retrospective"
GUARD_CODES: Final[frozenset[str]] = frozenset()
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

_Tokens = tuple[str, ...]
_WINDOW_KEYS = {"window", "windows", "split", "segment", "period", "sample", "phase"}
_BARRED_WINDOWS = {
    "oos",
    "holdout",
    "heldout",
    "test",
    "prospective",
    "forward",
    "live",
    "sealed",
    "validation",
}


def _patterns(*names: str) -> frozenset[_Tokens]:
    return frozenset(_tokens(name) for name in names)


# Evaluation-side material a procedural retrospective must never see (P18, H05, 11 §13).
_BARRED: Final = _patterns(
    "oos", "out_of_sample", "zone_b", "zoneb", "sealed", "holdout", "hold_out", "held_out",
    "heldout", "live_pilot", "stage_4", "stage_5", "stage4", "stage5", "sharpe", "ranking",
    "rankings", "leaderboard", "verdict", "verdicts", "pass_fail", "passfail", "pass_bit",
    "passbit", "pass_rate", "fail_rate", "outcome", "outcomes", "prospective",
    "evaluation_result", "evaluation_results", "derived_result", "derived_results",
)  # fmt: skip
# A *process* metric, not a PASS/FAIL outcome: schema_first_pass_rate is allowed.
_PROCESS_ALLOWED: Final = _tokens("first_pass_rate")
_ALLOWED_TEXT: Final = re.compile(r"first[\W_]*pass[\W_]*rate", re.IGNORECASE)
# Stand-alone upper-case PASS/FAIL outcome words (``HISTORICAL_PASS``, ``FAILED``).
_OUTCOME_WORD: Final = re.compile(r"(?<![A-Za-z0-9])(?:PASS|FAIL)(?:ED)?(?![A-Za-z0-9])")


class RetrospectiveContaminationError(PermissionError):
    """Stage 4/5, OOS, PASS/FAIL or ranking material reached a procedural retrospective."""


class RetrospectiveGenerationError(QuantOSException):
    """The retrospective could not produce a valid Skill proposal."""


class NoProceduralRecordsError(RetrospectiveGenerationError):
    """The campaign has no procedural defect records to learn from."""


class InvalidProvenanceError(RetrospectiveGenerationError):
    """A defect lesson's source runs are unresolved, mixed-campaign or conflicting."""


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
    if _OUTCOME_WORD.search(_ALLOWED_TEXT.sub(" ", text)):
        return "pass_fail_outcome"
    return None


def _stage_hit(leaf: object) -> bool:
    if isinstance(leaf, bool):
        return False
    if isinstance(leaf, (int, float)):
        return leaf in _BARRED_STAGES
    return isinstance(leaf, str) and bool({"4", "5"} & set(_tokens(leaf)))


def _scan(
    value: Any,
    where: str,
    *,
    stage_context: bool = False,
    zone_context: bool = False,
    window_context: bool = False,
) -> None:
    """Raise when ``value`` carries any evaluation-side marker, at any nesting depth.

    Keys and text are screened for barred tokens. Anything below a ``stage``/``stages`` key
    (scalar, list or nested object) may not name Stage 4 or 5.
    """
    if isinstance(value, Mapping):
        for key, child in value.items():
            path = f"{where}.{key}"
            hit = _barred_hit(str(key))
            if hit is not None:
                raise RetrospectiveContaminationError(f"{path}: barred field name ({hit})")
            tokens = set(_tokens(str(key)))
            _scan(
                child,
                path,
                stage_context=stage_context or bool({"stage", "stages"} & tokens),
                zone_context=zone_context or "zone" in tokens,
                window_context=window_context or bool(_WINDOW_KEYS & tokens),
            )
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _scan(
                child,
                f"{where}[{index}]",
                stage_context=stage_context,
                zone_context=zone_context,
                window_context=window_context,
            )
    else:
        if zone_context and (not isinstance(value, str) or value != "ZONE_A"):
            raise RetrospectiveContaminationError(f"{where}: zone {value!r} is barred")
        if stage_context and _stage_hit(value):
            raise RetrospectiveContaminationError(f"{where}: stage {value!r} is barred")
        if isinstance(value, str):
            hit = _barred_hit(value)
            if hit is not None:
                raise RetrospectiveContaminationError(f"{where}: barred text ({hit})")
            if window_context and _BARRED_WINDOWS.intersection(_tokens(value)):
                raise RetrospectiveContaminationError(f"{where}: window {value!r} is barred")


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


def _campaign(campaign_id: object) -> str:
    """A campaign identity must be exact (no padding) and free of evaluation-side markers."""
    if isinstance(campaign_id, str):
        _scan(campaign_id, "campaign_id")
    try:
        return canonical_campaign_id(campaign_id)
    except SkillApprovalError as exc:
        raise ValueError(f"invalid campaign_id {campaign_id!r}") from exc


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
        """Find active implementation defects with complete, development-only provenance."""
        lessons = self._table("lessons", {"learning_kind": "PROCEDURAL"})
        superseded = {row["supersedes_seq_id"] for row in lessons if row["supersedes_seq_id"]}
        selected: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        runs_by_id: dict[str, list[dict[str, Any]]] = {}
        for lesson in lessons:
            if (
                lesson["lesson_type"] != "IMPL_DEFECT"
                or lesson["status"] != "ACTIVE"
                or lesson["seq_id"] in superseded
            ):
                continue
            tags = _json(lesson["failure_tags_json"], "lesson failure_tags_json")
            if (
                not isinstance(tags, list)
                or "IMPL_DEFECT" not in tags
                or "DATA_GAP" in tags
                or "BLOCKED_DATA" in tags
            ):
                continue
            source_ids = _json(lesson["source_runs_json"], "lesson source_runs_json")
            valid_ids = (
                [item for item in source_ids if isinstance(item, str) and item.strip()]
                if isinstance(source_ids, list)
                else []
            )
            source_runs: list[dict[str, Any]] = []
            unresolved: list[str] = []
            for run_id in dict.fromkeys(valid_ids):
                if run_id not in runs_by_id:
                    runs_by_id[run_id] = self._table("runs", {"run_id": run_id})
                found = runs_by_id[run_id]
                source_runs.extend(found)
                if not found:
                    unresolved.append(run_id)
            campaigns = {run["campaign_id"] for run in source_runs}
            if campaign_id not in campaigns:
                continue
            for run in source_runs:
                if _stage_hit(run["stage"]):
                    raise RetrospectiveContaminationError(
                        f"lesson {lesson['lesson_id']} derives from stage {run['stage']} run {run['run_id']}"
                    )
            if (
                unresolved
                or campaigns != {campaign_id}
                or len(valid_ids) != len(source_ids)
                or len(set(valid_ids)) != len(valid_ids)
                or any(
                    type(run["stage"]) is not int or run["stage"] not in (0, 1, 2, 3)
                    for run in source_runs
                )
            ):
                raise InvalidProvenanceError(
                    f"lesson {lesson['lesson_id']} has invalid development source runs"
                )
            selected.append((lesson, source_runs))
        return selected

    def sync_procedural_lessons(self, campaign_id: str) -> tuple[str, ...]:
        return derive_impl_defect_lessons(self._ledger, campaign_id)

    def _events(self, campaign_id: str, event_type: str) -> list[dict[str, Any]]:
        return self._table("events", {"event_type": event_type, "campaign_id": campaign_id})

    # ------------------------------------------------------------------- collect
    def collect_procedural_inputs(self, campaign_id: str) -> dict[str, Any]:
        """Gather only IMPL_DEFECT lessons, schema errors, tool misuse and latency/token usage.

        Raises ``RetrospectiveContaminationError`` if any collected record (or its source run)
        carries Stage 4/5, OOS/Zone B/sealed, ``LIVE_PILOT_READY``, PASS/FAIL or ranking data.
        """
        _campaign(campaign_id)
        lessons: list[dict[str, Any]] = []
        seen: set[str] = set()
        for lesson, source_runs in self._defect_lessons(campaign_id):
            lesson_id = lesson["lesson_id"]
            for run in source_runs:
                _scan(
                    {**run, "payload_json": _json(run["payload_json"], "run payload_json")},
                    f"lesson {lesson_id} source run {run['run_id']}",
                )
            _scan(
                {
                    key: _json(value, f"lesson {key}") if key.endswith("_json") else value
                    for key, value in lesson.items()
                },
                f"lesson {lesson_id}",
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
            occurrence = normalized_sha256(
                json.dumps(
                    sorted(set(item["source_runs"])),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
            if occurrence not in seen:
                seen.add(occurrence)
                lessons.append(item)

        def event_items(event_type: str, fields: Iterable[str] | None) -> list[dict[str, Any]]:
            items: list[dict[str, Any]] = []
            for row in self._events(campaign_id, event_type):
                payload = _json(row["payload_json"], f"event {row['event_id']} payload")
                if not isinstance(payload, dict):
                    raise ValueError(  # noqa: TRY004 - malformed ledger row, not a caller type error
                        f"event {row['event_id']} payload must be an object"
                    )
                _scan(  # the complete raw record, before any metric projection
                    {"event_id": row["event_id"], "event_type": row["event_type"], "raw": payload},
                    f"event {row['event_id']}",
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
        _campaign(campaign_id)
        if campaign_ended:
            return True
        sources = {run["run_id"] for _, runs in self._defect_lessons(campaign_id) for run in runs}
        return len(sources) >= self._trigger_count

    # ------------------------------------------------------------------ generate
    def generate_skill_proposal(self, campaign_id: str) -> dict[str, Any]:
        """Ask a subscription CLI for one minimal Skill diff and persist it as PROPOSED."""
        campaign_id = _campaign(campaign_id)
        if self._prompts.evrl_mode != "FULL" or SKILL_ID not in self._prompts.full_evrl_skills:
            raise RetrospectiveGenerationError(
                "procedural_retrospective requires a Full EVRL PromptCompiler"
            )
        if self._prompts.campaign_id not in (None, campaign_id):
            raise InvalidSkillProposalError("compiler snapshot belongs to a different campaign")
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
        existing = self._table("skill_proposals", {"proposal_id": proposal_id})
        if existing:
            return self._cached_proposal(existing, campaign_id, proposal_id, inputs)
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

    def _skill_pins(self) -> dict[str, str]:
        """The Skill files a proposal may target, by path under the repository."""
        return {
            f"skills/{self._prompts.manifest_entry(skill_id).file}": skill_id
            for skill_id in self._prompts.skill_ids
        }

    def _requirements(self) -> list[str]:
        """The rules of ``_validated`` and the diff parser in words, from their constants."""
        targets = listed(
            f"{path} (version {self._prompts.skill_entry(skill_id).version})"
            for path, skill_id in self._skill_pins().items()
        )
        return [
            f"affected_skill is exactly one of these paths: {targets}.",
            "rollback_version is the version given above for affected_skill.",
            "evidence_refs holds only IDs from process_record_refs.",
            (
                "minimal_diff is one unified diff of affected_skill alone: a line --- a/PATH, a "
                "line +++ b/PATH, then hunks whose @@ counts match their lines. The Skill text "
                "is not shown to you, so insert new lines at the top with the hunk header "
                "@@ -0,0 +1,N @@, where N is the number of added lines."
            ),
            "Added lines contain no double braces, control characters or template placeholders.",
            (
                "Added lines contain none of these words: "
                f"{listed(POLICY_LEVER_TOKENS)}; and none of these paths: "
                f"{listed(POLICY_PATH_MARKERS)}."
            ),
            (
                "No field mentions evaluation results. These terms are refused anywhere: "
                f"{listed('_'.join(pattern) for pattern in _BARRED)}, and the upper-case words "
                "PASS, PASSED, FAIL and FAILED."
            ),
        ]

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
        budget = self._gateway.budget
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
        artifact_schema = with_requirements(_artifact_schema(), self._requirements())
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
                deadline=utc_iso(datetime.now(UTC) + timedelta(seconds=_JOB_TIMEOUT_SEC)),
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
            with process_work_dir("retro-prompt-") as directory:
                result = self._gateway.execute_job(job, compiled.text(), schema, work_dir=directory)
        finally:
            # The gateway settles its own lease; cancel only a reservation it never touched.
            budget.cancel_if_open(reservation.reservation_id)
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

    def _cached_proposal(
        self,
        rows: list[dict[str, Any]],
        campaign_id: str,
        proposal_id: str,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        """Check cached content against the same baseline and input records as fresh output."""
        stored = validate_proposal_rows(proposal_id, rows)
        proposal = {key: value for key, value in stored.items() if key != "proposer"}
        artifact = {key: stored[key] for key in _artifact_schema()["required"]}
        rebuilt = self._validated(artifact, campaign_id, proposal_id, inputs)
        if proposal != rebuilt:
            raise InvalidSkillProposalError(
                f"cached proposal {proposal_id!r} differs from current inputs"
            )
        return proposal

    def _validated(
        self,
        artifact: dict[str, Any],
        campaign_id: str,
        proposal_id: str,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        _scan(artifact, "proposal")
        skill = validate_skill_target(artifact["affected_skill"])
        pins = self._skill_pins()
        if skill not in pins:
            raise SkillApprovalError(
                f"{skill!r} is not a manifest-pinned Skill markdown under skills/"
            )
        skill_id = pins[skill]
        manifest = self._prompts.manifest_entry(skill_id)
        baseline = self._prompts.skill_entry(skill_id)
        rollback = artifact["rollback_version"]
        if rollback != baseline.version:
            raise InvalidSkillProposalError(
                f"rollback_version {rollback!r} must equal the pinned version {baseline.version!r} of {skill}"
            )
        known = set(inputs["record_refs"])
        refs = artifact["evidence_refs"]
        unknown = [ref for ref in refs if ref not in known]
        if unknown:
            raise InvalidSkillProposalError(
                f"evidence_refs not among the collected procedural records: {unknown}"
            )
        if baseline == manifest:
            _, text = read_trusted_text(self._prompts._source_root, manifest.file, suffix=".md")
            if normalized_sha256(text) != manifest.sha256:
                raise TrustedPathError(code="FS_HASH", detail=skill)
        else:
            text = self._prompts.skill_text(skill_id)
        patch = parse_single_target_diff(artifact["minimal_diff"], skill)
        candidate = apply_skill_patch(text, patch)
        proposal = {
            **artifact,
            "proposal_id": proposal_id,
            "campaign_id": campaign_id,
            "proposed_version": f"{manifest.version}+{proposal_id}",
            "baseline_sha256": baseline.sha256,
            "candidate_sha256": normalized_sha256(candidate),
            "inputs_sha256": inputs["inputs_sha256"],
            "policy_version": POLICY_VERSION,
            "status": "PROPOSED",
        }
        _scan(proposal, "proposal")
        return proposal
