"""Skill proposal lifecycle: fixture A/B, human approval, next-campaign pin, rollback.

09 §4.5 [H05], 11 §5.11/§9/§10, 04 §2, R-21, UD-02. A proposed Skill diff is compared with the
current Skill on the *same* fixed fixtures, a human approves it, and the approval is pinned for
the **next** campaign only. Approval and rollback are recorded twice, both append-only:

* the zone-local ledger (``skill_proposals`` status rows and ``events``), and
* a researcher-local JSONL pin manifest (one JSON object per line, never rewritten).

Only Skill markdown under ``skills/common`` or ``skills/wq`` can be targeted. Policy, cost,
evaluation and role files are never proposal targets. Nothing here calls an LLM or BRAIN.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Final

from core.contracts import SiloId, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.file_lock import exclusive_file_lock
from core.schemas import LedgerEvent
from registry.ledger import AppendOnlyLedger

__all__ = [
    "FIXTURE_METRICS",
    "POLICY_VERSION",
    "InvalidSkillProposalError",
    "SkillApprovalError",
    "SkillLifecycleManager",
    "validate_proposal_rows",
    "validate_skill_target",
]

POLICY_VERSION: Final = "V4.3.1-E1"
# 11 §10 fixed-fixture metrics. Higher is better except for the false alert rate.
FIXTURE_METRICS: Final[tuple[str, ...]] = (
    "schema_first_pass_rate",
    "known_defect_recall",
    "false_alert_rate",
)
_LOWER_IS_BETTER: Final = frozenset({"false_alert_rate"})
_SKILL_DIRS: Final = frozenset({"common", "wq"})
_AUTOMATED_ACTOR_TOKENS: Final = frozenset(
    {
        "claude", "codex", "agy", "antigravity", "gemini", "gpt", "opus", "sonnet", "haiku",
        "openai", "anthropic", "llm", "ai", "agent", "worker", "orchestrator", "scheduler",
        "bot", "system", "cron", "auto", "automation",
    }
)  # fmt: skip
_TOKEN_SPLIT: Final = re.compile(r"[^0-9a-z]+")
_PROPOSAL_FIELDS: Final = (
    "proposal_id",
    "campaign_id",
    "affected_skill",
    "rollback_version",
    "proposed_version",
)
_STARTED_TABLES: Final = ("events", "cards", "runs", "cycle_plans")
_QUERY_LIMIT: Final = 100_000


class SkillApprovalError(PolicyViolationError):
    """A Skill proposal, approval or rollback violates the lifecycle rules."""


class InvalidSkillProposalError(PolicyViolationError):
    """A proposal or its fixture evidence is malformed."""


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _nonblank(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string, got {value!r}")
    return value


def validate_skill_target(target: object) -> str:
    """Return ``target`` when it names a Skill markdown file under ``skills/``.

    Only ``skills/common/<name>.md`` and ``skills/wq/<name>.md`` qualify (04 §2, R-21);
    policies, evaluation code, role contracts and the policy digest never do.
    """
    problem: str | None = None
    if not isinstance(target, str) or not target.strip():
        problem = "it is not a non-blank string"
    else:
        parts = target.split("/")
        if "\\" in target or ":" in target or target.startswith("/"):
            problem = "it must be a relative POSIX path"
        elif any(part in ("", ".", "..") for part in parts):
            problem = "it contains an empty or relative path segment"
        elif len(parts) != 3 or parts[0] != "skills" or parts[1] not in _SKILL_DIRS:
            problem = "it is outside skills/common/ and skills/wq/"
        elif PurePosixPath(parts[2]).suffix != ".md" or not PurePosixPath(parts[2]).stem:
            problem = "it is not a markdown file"
    if problem is not None or not isinstance(target, str):
        raise SkillApprovalError(
            "affected_skill must be a Skill markdown under skills/common/ or skills/wq/; "
            f"policies/, evaluation/ and role files are never self-modifiable (04 §2, R-21): "
            f"{target!r} rejected because {problem}"
        )
    return target


def _require_human(approver: object) -> str:
    """Best-effort guard: approval needs a human identity, never an automated actor."""
    if not isinstance(approver, str) or not approver.strip():
        raise SkillApprovalError("human_approver must be a non-blank string naming a human")
    tokens = {token for token in _TOKEN_SPLIT.split(approver.lower()) if token}
    automated = sorted(tokens & _AUTOMATED_ACTOR_TOKENS)
    if automated:
        raise SkillApprovalError(
            f"human_approver {approver!r} looks like an automated actor ({automated}); "
            "Skill changes need a human approval"
        )
    return approver.strip()


def _scores(raw: object, label: str) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        raise InvalidSkillProposalError(f"{label} fixture scores must be a mapping")
    if set(raw) != set(FIXTURE_METRICS):
        raise InvalidSkillProposalError(
            f"{label} fixture scores must have exactly {list(FIXTURE_METRICS)}, got {sorted(raw)}"
        )
    scores: dict[str, float] = {}
    for metric in FIXTURE_METRICS:
        value = raw[metric]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0.0 <= value <= 1.0
        ):
            raise InvalidSkillProposalError(
                f"{label} {metric} must be a finite number in [0, 1], got {value!r}"
            )
        scores[metric] = float(value)
    return scores


def _regressions(baseline: Mapping[str, float], candidate: Mapping[str, float]) -> list[str]:
    """Metrics that got strictly worse than the baseline (no tolerance)."""
    worse: list[str] = []
    for metric in FIXTURE_METRICS:
        if metric in _LOWER_IS_BETTER:
            regressed = candidate[metric] > baseline[metric]
        else:
            regressed = candidate[metric] < baseline[metric]
        if regressed:
            worse.append(metric)
    return worse


def _row_payload(row: Mapping[str, Any], proposal_id: str) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload_json"])
    except (TypeError, json.JSONDecodeError) as exc:
        raise InvalidSkillProposalError(
            f"proposal {proposal_id!r} row {row.get('seq_id')} payload is not JSON"
        ) from exc
    if not isinstance(payload, dict):
        raise InvalidSkillProposalError(f"proposal {proposal_id!r} payload must be an object")
    return payload


def validate_proposal_rows(proposal_id: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate every stored row of one proposal and return its PROPOSED payload.

    Shared by generation (cache hit) and the lifecycle entry points so that a persisted row
    is held to the same schema, identity and state-transition rules as a new proposal: the
    first row is ``PROPOSED``, every row repeats the proposal identity in its columns and
    payload, ``EVALUATED`` rows carry self-consistent fixture evidence, and nothing but
    ``ROLLED_BACK`` follows ``APPROVED``.
    """
    first = _row_payload(rows[0], proposal_id)
    if any(
        not isinstance(first.get(field), str) or not first[field].strip()
        for field in _PROPOSAL_FIELDS
    ):
        raise InvalidSkillProposalError(
            f"proposal {proposal_id!r} lacks {list(_PROPOSAL_FIELDS)} string fields"
        )
    if first["proposal_id"] != proposal_id:
        raise InvalidSkillProposalError(f"proposal row {proposal_id!r} carries another id")
    validate_skill_target(first["affected_skill"])
    if first["proposed_version"] != f"{first['rollback_version']}+{proposal_id}":
        raise InvalidSkillProposalError(
            f"proposal {proposal_id!r} proposed_version must be rollback_version+proposal_id"
        )
    previous: str | None = None
    approved = False
    for row in rows:
        payload = _row_payload(row, proposal_id)
        status = row["status"]
        if (
            row["proposal_id"] != proposal_id
            or row["skill_name"] != first["affected_skill"]
            or row["skill_version"] != first["proposed_version"]
            or payload.get("status") != status
        ):
            raise InvalidSkillProposalError(
                f"proposal {proposal_id!r} row {row['seq_id']} columns disagree with its payload"
            )
        for field in _PROPOSAL_FIELDS:
            if payload.get(field) != first[field]:
                raise InvalidSkillProposalError(
                    f"proposal {proposal_id!r} row {row['seq_id']} changes {field}"
                )
        _check_transition(proposal_id, previous, status, approved=approved)
        approved = approved or status == "APPROVED"
        if status == "EVALUATED":
            _check_evaluation(proposal_id, payload)
        previous = status
    return first


def _check_transition(
    proposal_id: str, previous: str | None, status: object, *, approved: bool
) -> None:
    if previous is None:
        if status != "PROPOSED":
            raise InvalidSkillProposalError(
                f"proposal {proposal_id!r} must start as PROPOSED, got {status!r}"
            )
        return
    if status == "EVALUATED":
        legal = not approved
    elif status == "APPROVED":
        legal = previous == "EVALUATED"
    elif status == "ROLLED_BACK":
        legal = approved
    else:
        legal = False
    if not legal:
        raise InvalidSkillProposalError(
            f"proposal {proposal_id!r} has an illegal transition {previous!r} -> {status!r}"
        )


def _check_evaluation(proposal_id: str, payload: Mapping[str, Any]) -> None:
    scores = payload.get("fixture_scores")
    if not isinstance(scores, Mapping):
        raise InvalidSkillProposalError(f"proposal {proposal_id!r} evaluation has no scores")
    baseline = _scores(scores.get("baseline"), "baseline")
    candidate = _scores(scores.get("candidate"), "candidate")
    regressed = _regressions(baseline, candidate)
    if payload.get("regressions") != regressed or payload.get("fixture_regression_passed") is not (
        not regressed
    ):
        raise InvalidSkillProposalError(
            f"proposal {proposal_id!r} evaluation flag or regressions disagree with its scores"
        )


class SkillLifecycleManager:
    """Evaluate, approve, pin and roll back Skill proposals (append-only, local)."""

    def __init__(self, manifest_path: Path, ledger: AppendOnlyLedger) -> None:
        if not isinstance(manifest_path, Path):
            raise TypeError(f"manifest_path must be a pathlib.Path, got {manifest_path!r}")
        if not isinstance(ledger, AppendOnlyLedger):
            raise TypeError(f"ledger must be an AppendOnlyLedger, got {type(ledger).__name__}")
        if ledger.zone is not ZoneId.ZONE_A:
            raise ZoneAccessDeniedError("Skill lifecycle records require a Zone A ledger")
        lowered = {part.lower() for part in manifest_path.parts}
        if manifest_path.suffix != ".jsonl" or lowered & {"policies", "evaluation"}:
            raise SkillApprovalError(
                f"manifest_path must be a .jsonl pin file outside policies/ and evaluation/, "
                f"got {manifest_path}"
            )
        if not manifest_path.parent.is_dir():
            raise FileNotFoundError(
                f"pin manifest directory does not exist: {manifest_path.parent}"
            )
        self._path = manifest_path
        self._lock_path = manifest_path.with_name(manifest_path.name + ".lock")
        self._ledger = ledger

    # ------------------------------------------------------------------ pin file
    def _pin_lines(self) -> list[dict[str, Any]]:
        if not self._path.exists():
            return []
        lines: list[dict[str, Any]] = []
        text = self._path.read_text(encoding="utf-8")
        for number, raw in enumerate(text.splitlines(), start=1):
            if not raw.strip():
                continue
            try:
                entry = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"pin manifest {self._path} line {number} is not JSON") from exc
            if (
                not isinstance(entry, dict)
                or entry.get("action") not in ("PIN", "ROLLBACK")
                or not all(isinstance(entry.get(k), str) for k in ("skill", "version"))
            ):
                raise ValueError(f"pin manifest {self._path} line {number} is malformed")
            lines.append(entry)
        return lines

    def _append_pin(self, entry: dict[str, Any]) -> None:
        line = json.dumps(entry, sort_keys=True, ensure_ascii=False, allow_nan=False)
        with self._path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")

    def pinned_versions(self) -> dict[str, str]:
        """Latest pinned (or rolled-back-to) version per skill file."""
        latest: dict[str, str] = {}
        for entry in self._pin_lines():
            latest[str(entry["skill"])] = str(entry["version"])
        return latest

    # ------------------------------------------------------------------- ledger
    def _rows(self, proposal_id: str) -> list[dict[str, Any]]:
        rows = self._ledger.query_events(
            table="skill_proposals", filters={"proposal_id": proposal_id}, limit=_QUERY_LIMIT
        )
        if len(rows) >= _QUERY_LIMIT:
            raise RuntimeError("skill_proposals result hit the query limit")
        return rows

    def _proposal(self, proposal_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        rows = self._rows(proposal_id)
        if not rows:
            raise SkillApprovalError(f"unknown proposal {proposal_id!r}")
        return validate_proposal_rows(proposal_id, rows), rows

    def _status_row(
        self, payload: dict[str, Any], status: str, key: str, extra: dict[str, Any]
    ) -> None:
        body = {**payload, **extra, "status": status}
        self._ledger.insert_record(
            "skill_proposals",
            {
                "proposal_id": payload["proposal_id"],
                "skill_name": payload["affected_skill"],
                "skill_version": payload["proposed_version"],
                "proposer": payload.get("proposer", "procedural_retrospective"),
                "status": status,
                "payload_json": body,
            },
            idempotency_key=key,
        )

    def _event(
        self, event_type: str, key: str, actor: str, campaign_id: str, payload: dict[str, Any]
    ) -> None:
        self._ledger.append_event(
            LedgerEvent(
                event_id=key,
                idempotency_key=key,
                event_type=event_type,
                timestamp=_utc_stamp(),
                actor=actor,
                node_id="local",
                campaign_id=campaign_id,
                silo=SiloId.CR,
                spec_hash=canonical_json_hash(payload),
                policy_version=POLICY_VERSION,
                visibility="LOCAL",
                payload=payload,
            )
        )

    def _campaign_started(self, campaign_id: str) -> str | None:
        for table in _STARTED_TABLES:
            found = self._ledger.query_events(
                table=table, filters={"campaign_id": campaign_id}, limit=1
            )
            if found:
                return table
        return None

    # --------------------------------------------------------------- evaluation
    def evaluate_proposal_on_fixed_fixtures(
        self, proposal_id: str, fixture_runner: Callable[[str], dict[str, Any]]
    ) -> dict[str, Any]:
        """A/B the current Skill version against the proposal on identical fixed fixtures.

        ``fixture_runner(version)`` must return the three fixture metrics for that Skill
        version. The proposal passes only if no metric is strictly worse than the baseline.
        """
        _nonblank(proposal_id, "proposal_id")
        if not callable(fixture_runner):
            raise TypeError("fixture_runner must be callable")
        payload, rows = self._proposal(proposal_id)
        if any(row["status"] in ("APPROVED", "ROLLED_BACK") for row in rows):
            raise SkillApprovalError(f"proposal {proposal_id!r} is already approved")
        baseline_version = payload["rollback_version"]
        candidate_version = payload["proposed_version"]
        baseline = _scores(fixture_runner(baseline_version), "baseline")
        candidate = _scores(fixture_runner(candidate_version), "candidate")
        regressions = _regressions(baseline, candidate)
        passed = not regressions
        fixture_scores = {"baseline": baseline, "candidate": candidate}
        self._status_row(
            payload,
            "EVALUATED",
            f"{proposal_id}:EVALUATED:{len(rows)}",
            {
                "fixture_scores": fixture_scores,
                "regressions": regressions,
                "fixture_regression_passed": passed,
            },
        )
        return {
            "proposal_id": proposal_id,
            "fixture_regression_passed": passed,
            "regressions": regressions,
            "baseline": {"version": baseline_version, "scores": baseline},
            "candidate": {"version": candidate_version, "scores": candidate},
        }

    def _passed_evaluation(self, proposal_id: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
        evaluated = [row for row in rows if row["status"] == "EVALUATED"]
        if not evaluated:
            raise SkillApprovalError(f"proposal {proposal_id!r} is not evaluated on fixed fixtures")
        stored = json.loads(evaluated[-1]["payload_json"])  # shape checked in _proposal
        if stored["fixture_regression_passed"] is not True:
            raise SkillApprovalError(
                f"proposal {proposal_id!r} regressed on fixed fixtures: {stored['regressions']}"
            )
        scores = stored["fixture_scores"]
        return {
            "baseline": _scores(scores["baseline"], "baseline"),
            "candidate": _scores(scores["candidate"], "candidate"),
        }

    # ----------------------------------------------------------------- approval
    def approve_and_pin_for_next_campaign(
        self, proposal_id: str, *, human_approver: str, next_campaign_id: str
    ) -> str:
        """Human-approve a passed proposal and pin it from ``next_campaign_id`` on."""
        approver = _require_human(human_approver)
        _nonblank(proposal_id, "proposal_id")
        _nonblank(next_campaign_id, "next_campaign_id")
        payload, rows = self._proposal(proposal_id)
        if any(row["status"] in ("APPROVED", "ROLLED_BACK") for row in rows):
            raise SkillApprovalError(f"proposal {proposal_id!r} is already approved")
        source_campaign = payload["campaign_id"]
        if next_campaign_id == source_campaign:
            raise SkillApprovalError(
                f"a Skill change applies from the next campaign, not the running campaign "
                f"{source_campaign!r} (09 §4.5)"
            )
        started = self._campaign_started(next_campaign_id)
        if started is not None:
            raise SkillApprovalError(
                f"campaign {next_campaign_id!r} already started ({started} rows exist); "
                "a Skill cannot change inside a running campaign"
            )
        fixture_scores = self._passed_evaluation(proposal_id, rows)
        skill = payload["affected_skill"]
        version = payload["proposed_version"]
        with exclusive_file_lock(self._lock_path):
            lines = self._pin_lines()
            rolled_back = {
                str(line["base_version"]) for line in lines if line["action"] == "ROLLBACK"
            }
            for line in lines:
                if (
                    line["action"] == "PIN"
                    and line["skill"] == skill
                    and line.get("effective_from_campaign") == next_campaign_id
                    and line["version"] not in rolled_back
                ):
                    raise SkillApprovalError(
                        f"skill {skill!r} is already pinned from campaign {next_campaign_id!r}"
                    )
            event_payload = {
                "proposal_id": proposal_id,
                "skill": skill,
                "skill_version": version,
                "rollback_version": payload["rollback_version"],
                "effective_from_campaign": next_campaign_id,
                "source_campaign_id": source_campaign,
                "human_approver": approver,
                "fixture_scores": fixture_scores,
            }
            self._status_row(
                payload,
                "APPROVED",
                f"{proposal_id}:APPROVED",
                {
                    "human_approver": approver,
                    "effective_from_campaign": next_campaign_id,
                    "fixture_scores": fixture_scores,
                },
            )
            self._event(
                "SKILL_PROPOSAL_APPROVED",
                f"skill_approved:{proposal_id}",
                approver,
                source_campaign,
                event_payload,
            )
            self._append_pin(
                {
                    "action": "PIN",
                    "skill": skill,
                    "version": version,
                    "base_version": payload["rollback_version"],
                    "effective_from_campaign": next_campaign_id,
                    "source_campaign_id": source_campaign,
                    "proposal_id": proposal_id,
                    "approver": approver,
                    "fixture_scores": fixture_scores,
                    "recorded_at_utc": _utc_stamp(),
                }
            )
        return str(version)

    # ----------------------------------------------------------------- rollback
    def rollback_skill(
        self, skill_id: str, target_version: str, *, reason: str, human_approver: str
    ) -> None:
        """Roll ``skill_id`` back to an earlier version; history stays append-only."""
        approver = _require_human(human_approver)
        _nonblank(reason, "reason")
        _nonblank(target_version, "target_version")
        skill = validate_skill_target(skill_id)
        with exclusive_file_lock(self._lock_path):
            history = [line for line in self._pin_lines() if line["skill"] == skill]
            if not history:
                raise SkillApprovalError(f"skill {skill!r} has no pinned history to roll back")
            current = history[-1]
            if target_version == current["version"]:
                raise SkillApprovalError(
                    f"version {target_version!r} is already the active version of {skill!r}"
                )
            known = {str(line["version"]) for line in history} | {
                str(line["base_version"]) for line in history if "base_version" in line
            }
            if target_version not in known:
                raise SkillApprovalError(f"unknown version {target_version!r} for skill {skill!r}")
            if current["action"] != "PIN":
                raise SkillApprovalError(f"skill {skill!r} has no active pin to roll back")
            proposal_id = str(current["proposal_id"])
            payload, _ = self._proposal(proposal_id)
            event_payload = {
                "proposal_id": proposal_id,
                "skill": skill,
                "skill_version": current["version"],
                "rollback_version": target_version,
                "reason": reason.strip(),
                "human_approver": approver,
                "fixture_scores": current["fixture_scores"],
            }
            ordinal = len(history)
            self._status_row(
                payload,
                "ROLLED_BACK",
                f"{proposal_id}:ROLLED_BACK:{ordinal}",
                {
                    "rollback_version": target_version,
                    "reason": reason.strip(),
                    "human_approver": approver,
                },
            )
            self._event(
                "SKILL_ROLLBACK",
                f"skill_rollback:{proposal_id}:{ordinal}",
                approver,
                str(current["source_campaign_id"]),
                event_payload,
            )
            self._append_pin(
                {
                    "action": "ROLLBACK",
                    "skill": skill,
                    "version": target_version,
                    "base_version": current["version"],
                    "effective_from_campaign": None,
                    "source_campaign_id": current["source_campaign_id"],
                    "proposal_id": proposal_id,
                    "approver": approver,
                    "reason": reason.strip(),
                    "fixture_scores": current["fixture_scores"],
                    "recorded_at_utc": _utc_stamp(),
                }
            )
