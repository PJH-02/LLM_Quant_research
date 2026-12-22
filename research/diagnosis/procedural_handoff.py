"""Derive procedural lessons from development verdicts without passing through verdict evidence."""

from __future__ import annotations

import json
import re
from typing import Any, Final

from core.contracts import LessonType, ZoneId, canonical_json_hash
from core.exceptions import AppendOnlyViolationError, QuantOSException, ZoneAccessDeniedError
from core.schemas import LessonRecord
from registry.ledger import AppendOnlyLedger

HANDOFF_GUARD_CODES: Final[frozenset[str]] = frozenset(
    {
        "H_CAMPAIGN",
        "H_PROVENANCE",
        "H_VERDICT_SHAPE",
        "H_LESSON_CONFLICT",
    }
)
GUARD_CODES: Final[frozenset[str]] = HANDOFF_GUARD_CODES
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_SEPARATORS = re.compile(r"[^a-z0-9]+")
_BARRED = re.compile(
    r"(?:^|_)(?:oos|out_of_sample|zone_b|zoneb|sealed|holdout|hold_out|held_out|heldout|"
    r"live_pilot|stage_4|stage_5|stage4|stage5|sharpe|ranking|rankings|leaderboard|verdict|"
    r"verdicts|pass_fail|passfail|pass_bit|passbit|pass_rate|fail_rate|outcome|outcomes|"
    r"prospective|evaluation_result|evaluation_results|derived_result|derived_results)(?:_|$)"
)
_OUTCOME = re.compile(r"(?<![A-Za-z0-9])(?:PASS|FAIL)(?:ED)?(?![A-Za-z0-9])")
_PROCESS_METRIC = re.compile(r"first[\W_]*pass[\W_]*rate", re.IGNORECASE)
_LIMIT = 100_000


class ProceduralHandoffError(QuantOSException):
    def __init__(self, *, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def _campaign(value: object) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ProceduralHandoffError(code="H_CAMPAIGN")
    tokens = _SEPARATORS.sub("_", _CAMEL.sub("_", value).lower()).strip("_").split("_")
    # Match the retrospective's process-metric exception on the normalized tokens.
    metric = ("first", "pass", "rate")
    clean: list[str] = []
    index = 0
    while index < len(tokens):
        if tuple(tokens[index : index + len(metric)]) == metric:
            index += len(metric)
        else:
            clean.append(tokens[index])
            index += 1
    if _BARRED.search("_".join(clean)) or _OUTCOME.search(_PROCESS_METRIC.sub(" ", value)):
        raise ProceduralHandoffError(code="H_CAMPAIGN")
    return value


def _query(ledger: AppendOnlyLedger, table: str, **filters: Any) -> list[dict[str, Any]]:
    rows = ledger.query_events(table=table, filters=filters, limit=_LIMIT)
    if len(rows) == _LIMIT:
        raise RuntimeError(f"{table} result reached the query limit")
    return rows


def _tags(row: dict[str, Any]) -> list[str]:
    try:
        value = json.loads(row["failure_tags_json"])
    except (TypeError, ValueError) as exc:
        raise ProceduralHandoffError(code="H_VERDICT_SHAPE") from exc
    if not isinstance(value, list) or not all(isinstance(tag, str) for tag in value):
        raise ProceduralHandoffError(code="H_VERDICT_SHAPE")
    return value


def derive_impl_defect_lessons(ledger: AppendOnlyLedger, campaign_id: str) -> tuple[str, ...]:
    """Persist eligible development lessons with the same identity used by autopsy."""
    if ledger.zone is not ZoneId.ZONE_A:
        raise ZoneAccessDeniedError("procedural handoff requires a Zone A ledger")
    campaign_id = _campaign(campaign_id)
    verdicts = sorted(
        (
            row
            for stage in (0, 1, 2, 3)
            for row in _query(ledger, "verdicts", campaign_id=campaign_id, stage=stage)
        ),
        key=lambda row: row["seq_id"],
    )
    superseded = {row["supersedes_verdict_id"] for row in verdicts}
    cited: set[str] = set()
    for existing in _query(ledger, "lessons", learning_kind="PROCEDURAL"):
        if existing["status"] == "ACTIVE":
            sources = json.loads(existing["source_runs_json"])
            if isinstance(sources, list):
                cited.update(source for source in sources if isinstance(source, str))

    runs_by_id: dict[str, list[dict[str, Any]]] = {}
    pending: list[LessonRecord] = []
    for row in verdicts:
        tags = _tags(row)
        run_id, card_id, version = row["run_id"], row["card_id"], row["card_version"]
        verdict_id = row["verdict_id"]
        if (
            row["execution_status"] not in {"INVALID", "BLOCKED"}
            or "IMPL_DEFECT" not in tags
            or {"DATA_GAP", "BLOCKED_DATA"}.intersection(tags)
            or None in (run_id, card_id, version)
            or verdict_id in superseded
        ):
            continue
        if run_id not in runs_by_id:
            runs_by_id[run_id] = _query(ledger, "runs", run_id=run_id)
        runs = runs_by_id[run_id]
        stage = row["stage"]
        if not runs or any(
            run["campaign_id"] != campaign_id or run["stage"] != stage or run["card_id"] != card_id
            for run in runs
        ):
            raise ProceduralHandoffError(code="H_PROVENANCE", detail=run_id)
        hypothesis = f"{card_id}:v{version}"
        lesson_id = "lesson_" + canonical_json_hash(
            {
                "campaign_id": campaign_id,
                "version": hypothesis,
                "verdict": verdict_id,
            }
        )
        if _query(ledger, "lessons", lesson_id=lesson_id) or run_id in cited:
            continue
        cited.add(run_id)
        pending.append(
            LessonRecord(
                lesson_id=lesson_id,
                learning_kind="PROCEDURAL",
                type=LessonType.IMPL_DEFECT,
                source_runs=[run_id],
                hypothesis_version=hypothesis,
                scope={
                    "zone": "ZONE_A",
                    "stage": stage,
                    "card_id": card_id,
                    "card_version": version,
                    "campaign_id": campaign_id,
                },
                failed_prediction="none",
                failure_tags=tags,
                supported_competing_explanation=None,
                next_test=None,
                claim_type="dev_observation",
                status="ACTIVE",
            )
        )

    for lesson in pending:
        try:
            ledger.insert_record(
                "lessons",
                {
                    "lesson_id": lesson.lesson_id,
                    "learning_kind": lesson.learning_kind,
                    "lesson_type": lesson.type,
                    "hypothesis_version": lesson.hypothesis_version,
                    "scope_json": lesson.scope,
                    "source_runs_json": lesson.source_runs,
                    "failed_prediction": lesson.failed_prediction,
                    "failure_tags_json": lesson.failure_tags,
                    "claim_type": lesson.claim_type,
                    "status": lesson.status,
                    "payload_json": lesson.model_dump(mode="json"),
                },
                idempotency_key=lesson.lesson_id,
            )
        except AppendOnlyViolationError as exc:
            raise ProceduralHandoffError(code="H_LESSON_CONFLICT") from exc
    return tuple(lesson.lesson_id for lesson in pending)
