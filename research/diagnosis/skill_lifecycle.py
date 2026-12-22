"""Fixture-bound skill changes, campaign snapshots and recoverable ledger projections."""

from __future__ import annotations

import json
import math
import os
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal

import yaml

from core.contracts import SiloId, ZoneId, canonical_json_hash
from core.exceptions import AppendOnlyViolationError, ZoneAccessDeniedError
from core.file_lock import exclusive_file_lock
from core.prompt_compiler import (
    CampaignSkillPins,
    InvalidSkillProposalError,
    PinnedSkillContent,
    SkillApprovalError,
    normalized_sha256,
)
from core.schemas import LedgerEvent
from evaluation.freeze_trust import (
    IDENTIFIER,
    SHA256,
    Clock,
    TrustAnchors,
    matches,
    object_keys,
    stamp,
    system_clock,
    utc_time,
)
from registry.ledger import AppendOnlyLedger
from research.diagnosis.procedural_handoff import ProceduralHandoffError, _campaign
from research.diagnosis.skill_authorization import (
    SKILL_AUTH_SCHEMA,
    HumanSkillAuthorization,
    _as_authorization,
    _load_skill_anchors,
    _verify,
)
from research.diagnosis.skill_patch import (
    TrustedPathError,
    _checked_bytes,
    apply_skill_patch,
    check_trusted_path,
    parse_single_target_diff,
    read_trusted_text,
    validate_skill_target,
)

__all__ = [
    "FIXTURE_METRICS",
    "GUARD_CODES",
    "POLICY_VERSION",
    "PROPOSAL_FIELDS",
    "FixtureCase",
    "FixtureCategory",
    "FixtureEvidenceError",
    "FixtureManifest",
    "FixtureResult",
    "InvalidSkillProposalError",
    "SkillApprovalError",
    "SkillFixtureRun",
    "SkillHistoryError",
    "SkillLifecycleManager",
    "SkillManifestTamperError",
    "SkillProjectionError",
    "canonical_campaign_id",
    "validate_proposal_rows",
    "validate_skill_target",
]

POLICY_VERSION: Final = "V4.3.1-E1"
FIXTURE_METRICS: Final = ("schema_first_pass_rate", "known_defect_recall", "false_alert_rate")
GUARD_CODES: Final[frozenset[str]] = frozenset(
    {
        "F_MANIFEST",
        "F_CANDIDATE_MISMATCH",
        "F_IDENTICAL",
        "F_FIXTURE_SUBSTITUTED",
        "F_COVERAGE",
        "F_EVIDENCE_MISMATCH",
        "S_ALREADY_FINAL",
        "S_STALE_PREDECESSOR",
        "S_FIXTURE_REGRESSION",
        "S_CAMPAIGN_ID",
        "S_CAMPAIGN_ALREADY_PINNED",
        "S_CAMPAIGN_UNBOUND_STARTED",
        "S_CAMPAIGN_STARTED",
        "S_SOURCE_CAMPAIGN",
        "S_ROLLBACK_NO_ACTIVE_PIN",
        "S_ROLLBACK_UNKNOWN_TARGET",
        "S_ROLLBACK_SAME_VERSION",
        "S_HISTORY_TAMPER",
        "S_PROJECTION_CONFLICT",
        "S_PROJECTION_INCOMPLETE",
        "S_MANIFEST_TAMPER",
    }
)
PROPOSAL_FIELDS: Final = frozenset(
    {
        "proposal_id",
        "campaign_id",
        "affected_skill",
        "evidence_refs",
        "minimal_diff",
        "test_fixtures",
        "regression_risks",
        "rollback_version",
        "proposed_version",
        "baseline_sha256",
        "candidate_sha256",
        "inputs_sha256",
        "policy_version",
        "status",
        "proposer",
    }
)
_LIST_FIELDS = frozenset({"evidence_refs", "test_fixtures", "regression_risks"})
_STATE_TRANSITIONS = {
    None: {"PROPOSED"},
    "PROPOSED": {"EVALUATED"},
    "EVALUATED": {"EVALUATED", "APPROVED"},
    "APPROVED": {"ROLLED_BACK"},
    "ROLLED_BACK": set(),
}
_TRANSITION_FIELDS = frozenset(
    {
        "action",
        "authorization",
        "authorization_digest",
        "approver_id",
        "fixture_manifest_digest",
        "fixture_evidence_digest",
        "fixture_scores",
        "effective_from_campaign",
        "version",
        "sha256",
    }
)
_APPROVAL_TRANSITION = _TRANSITION_FIELDS | {
    "evaluated_seq_id",
    "predecessor_seq_id",
    "predecessor_version",
    "predecessor_sha256",
}
_ROLLBACK_TRANSITION = _TRANSITION_FIELDS | {
    "rolled_back_seq_id",
    "reason",
    "from_version",
    "from_sha256",
    "target_source_seq_id",
}
_EVALUATION_FIELDS = frozenset(
    {
        "baseline",
        "candidate",
        "fixture_manifest",
        "fixture_manifest_digest",
        "fixture_results",
        "fixture_scores",
        "regressions",
        "fixture_regression_passed",
        "head_seq_id",
        "evidence_digest",
    }
)
_START_EXCLUDED = frozenset({"SKILL_SNAPSHOT_BOUND", "SKILL_PROPOSAL_APPROVED", "SKILL_ROLLBACK"})
_STARTED_TABLES = ("events", "cards", "runs", "cycle_plans")
_FINAL_STATUSES = frozenset({"APPROVED", "ROLLED_BACK"})
_RESULT_FIELDS = {"schema_first_pass", "flagged_defect"}
_ARMS = {"baseline", "candidate"}
_REPO_ROOT = Path(__file__).resolve().parents[2]
_QUERY_LIMIT = 100_000

FixtureCategory = Literal["SCHEMA", "KNOWN_DEFECT", "CLEAN"]
FixtureResult = Mapping[str, Mapping[str, bool]]


class FixtureEvidenceError(InvalidSkillProposalError):
    def __init__(self, *, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


class SkillHistoryError(SkillApprovalError):
    def __init__(self, *, code: str, detail: str = "") -> None:
        super().__init__(code=code, detail=detail)


class SkillProjectionError(SkillApprovalError):
    def __init__(self, *, code: str, detail: str = "") -> None:
        super().__init__(code=code, detail=detail)


class SkillManifestTamperError(SkillApprovalError):
    def __init__(self, *, code: str, detail: str = "") -> None:
        super().__init__(code=code, detail=detail)


def canonical_campaign_id(value: object) -> str:
    try:
        return _campaign(value)
    except ProceduralHandoffError as exc:
        raise SkillApprovalError(code="S_CAMPAIGN_ID", detail=repr(value)) from exc


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_seq(value: object) -> bool:
    return value is None or (type(value) is int and value > 0)


@dataclass(frozen=True)
class FixtureCase:
    fixture_id: str
    category: FixtureCategory
    content_sha256: str

    def __post_init__(self) -> None:
        if (
            not matches(IDENTIFIER, self.fixture_id)
            or self.category not in ("SCHEMA", "KNOWN_DEFECT", "CLEAN")
            or not matches(SHA256, self.content_sha256)
        ):
            raise FixtureEvidenceError(code="F_MANIFEST", detail="invalid fixture case")

    def plain(self) -> dict[str, str]:
        return {
            "fixture_id": self.fixture_id,
            "category": self.category,
            "content_sha256": self.content_sha256,
        }


@dataclass(frozen=True)
class FixtureManifest:
    fixture_set_id: str
    version: str
    cases: tuple[FixtureCase, ...]

    def __post_init__(self) -> None:
        if (
            not matches(IDENTIFIER, self.fixture_set_id)
            or not _nonblank(self.version)
            or self.version.splitlines() != [self.version]
            or not isinstance(self.cases, tuple)
            or not all(isinstance(case, FixtureCase) for case in self.cases)
            or len({case.fixture_id for case in self.cases}) != len(self.cases)
            or not {"KNOWN_DEFECT", "CLEAN"} <= {case.category for case in self.cases}
        ):
            raise FixtureEvidenceError(code="F_MANIFEST", detail="invalid fixture manifest")

    @property
    def digest(self) -> str:
        return canonical_json_hash(self.plain())

    def plain(self) -> dict[str, Any]:
        return {
            "fixture_set_id": self.fixture_set_id,
            "version": self.version,
            "cases": [
                case.plain() for case in sorted(self.cases, key=lambda case: case.fixture_id)
            ],
        }

    @classmethod
    def from_plain(cls, data: Mapping[str, Any]) -> FixtureManifest:
        if not object_keys(data, {"fixture_set_id", "version", "cases"}) or not isinstance(
            data["cases"], list
        ):
            raise FixtureEvidenceError(code="F_MANIFEST")
        cases = []
        for item in data["cases"]:
            if not object_keys(item, {"fixture_id", "category", "content_sha256"}):
                raise FixtureEvidenceError(code="F_MANIFEST")
            cases.append(FixtureCase(item["fixture_id"], item["category"], item["content_sha256"]))
        return cls(data["fixture_set_id"], data["version"], tuple(cases))


@dataclass(frozen=True)
class SkillFixtureRun:
    arm: Literal["BASELINE", "CANDIDATE"]
    affected_skill: str
    version: str
    sha256: str
    markdown: str
    fixture_manifest: FixtureManifest


def _fixture_results(value: object, manifest: FixtureManifest) -> dict[str, dict[str, bool]]:
    keys = {case.fixture_id for case in manifest.cases}
    if not isinstance(value, Mapping) or set(value) != keys:
        raise FixtureEvidenceError(code="F_COVERAGE", detail="fixture ids differ")
    result: dict[str, dict[str, bool]] = {}
    for fixture_id in sorted(keys):
        row = value[fixture_id]
        if not object_keys(row, _RESULT_FIELDS) or any(
            type(item) is not bool for item in row.values()
        ):
            raise FixtureEvidenceError(code="F_COVERAGE", detail=fixture_id)
        result[fixture_id] = dict(row)
    return result


def _scores(raw: object, label: str) -> dict[str, float]:
    if not isinstance(raw, Mapping) or set(raw) != set(FIXTURE_METRICS):
        raise InvalidSkillProposalError(f"{label} fixture metrics have the wrong shape")
    scores: dict[str, float] = {}
    for metric in FIXTURE_METRICS:
        value = raw[metric]
        if type(value) not in (int, float) or not 0 <= value <= 1 or not math.isfinite(value):
            raise InvalidSkillProposalError(f"{label} {metric} must be finite and in [0, 1]")
        scores[metric] = float(value)
    return scores


def _measure(results: FixtureResult, manifest: FixtureManifest) -> dict[str, float]:
    defects = [
        results[case.fixture_id] for case in manifest.cases if case.category == "KNOWN_DEFECT"
    ]
    clean = [results[case.fixture_id] for case in manifest.cases if case.category == "CLEAN"]
    return _scores(
        {
            "schema_first_pass_rate": sum(row["schema_first_pass"] for row in results.values())
            / len(results),
            "known_defect_recall": sum(row["flagged_defect"] for row in defects) / len(defects),
            "false_alert_rate": sum(row["flagged_defect"] for row in clean) / len(clean),
        },
        "measured",
    )


def _regressions(baseline: Mapping[str, float], candidate: Mapping[str, float]) -> list[str]:
    return [
        metric
        for metric in FIXTURE_METRICS
        if (
            candidate[metric] > baseline[metric]
            if metric == "false_alert_rate"
            else candidate[metric] < baseline[metric]
        )
    ]


def _row_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload_json"])
    except (KeyError, TypeError, ValueError) as exc:
        raise InvalidSkillProposalError("proposal payload is not JSON") from exc
    if not isinstance(payload, dict):
        raise InvalidSkillProposalError("proposal payload must be an object")
    return payload


def _check_evaluation(payload: Mapping[str, Any]) -> dict[str, Any]:
    evaluation = payload["evaluation"]
    error = FixtureEvidenceError(code="F_EVIDENCE_MISMATCH", detail=payload["proposal_id"])
    if not isinstance(evaluation, dict) or not object_keys(evaluation, _EVALUATION_FIELDS):
        raise error
    baseline, candidate = evaluation["baseline"], evaluation["candidate"]
    results = evaluation["fixture_results"]
    scores = evaluation["fixture_scores"]
    if (
        baseline != {"version": payload["rollback_version"], "sha256": payload["baseline_sha256"]}
        or not object_keys(candidate, {"version", "sha256", "markdown"})
        or candidate["version"] != payload["proposed_version"]
        or candidate["sha256"] != payload["candidate_sha256"]
        or not isinstance(candidate["markdown"], str)
        or not object_keys(results, _ARMS)
        or not object_keys(scores, _ARMS)
        or not _valid_seq(evaluation["head_seq_id"])
    ):
        raise error
    try:
        if (
            normalized_sha256(candidate["markdown"]) != candidate["sha256"]
            or "\r" in candidate["markdown"]
        ):
            raise error
        manifest = FixtureManifest.from_plain(evaluation["fixture_manifest"])
        measured = {
            arm: _measure(_fixture_results(results[arm], manifest), manifest)
            for arm in sorted(_ARMS)
        }
        recorded = {arm: _scores(scores[arm], arm) for arm in sorted(_ARMS)}
        regressions = _regressions(measured["baseline"], measured["candidate"])
        digest = canonical_json_hash(
            {k: v for k, v in evaluation.items() if k != "evidence_digest"}
        )
    except (InvalidSkillProposalError, ValueError, TypeError) as exc:
        if exc is error:
            raise
        raise error from exc
    if (
        evaluation["fixture_manifest_digest"] != manifest.digest
        or recorded != measured
        or evaluation["regressions"] != regressions
        or evaluation["fixture_regression_passed"] is not (not regressions)
        or evaluation["evidence_digest"] != digest
    ):
        raise error
    return evaluation


def validate_proposal_rows(proposal_id: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate closed proposal history schemas and return the immutable proposal fields."""
    if not rows:
        raise InvalidSkillProposalError(f"proposal {proposal_id!r} has no rows")
    first = _row_payload(rows[0])
    if first.keys() != PROPOSAL_FIELDS:
        raise InvalidSkillProposalError(
            f"proposal {proposal_id!r} has unexpected or missing fields"
        )
    for field in PROPOSAL_FIELDS - _LIST_FIELDS:
        if not _nonblank(first[field]):
            raise InvalidSkillProposalError(f"proposal field {field} must be non-blank text")
    for field in _LIST_FIELDS:
        values = first[field]
        if not isinstance(values, list) or not values or not all(map(_nonblank, values)):
            raise InvalidSkillProposalError(
                f"proposal field {field} must be a non-empty string list"
            )
    if (
        first["proposal_id"] != proposal_id
        or first["policy_version"] != POLICY_VERSION
        or not all(
            matches(SHA256, first[key])
            for key in ("baseline_sha256", "candidate_sha256", "inputs_sha256")
        )
        or not first["proposed_version"].endswith(f"+{proposal_id}")
    ):
        raise InvalidSkillProposalError(f"proposal {proposal_id!r} identity or digest is malformed")
    if first["candidate_sha256"] == first["baseline_sha256"]:
        raise FixtureEvidenceError(code="F_IDENTICAL")
    validate_skill_target(first["affected_skill"])
    canonical_campaign_id(first["campaign_id"])
    previous: str | None = None
    for row in rows:
        payload = _row_payload(row)
        status = row["status"]
        if status not in _STATE_TRANSITIONS[previous]:
            raise InvalidSkillProposalError(
                f"illegal proposal transition {previous!r} to {status!r}"
            )
        if (
            row["proposal_id"] != proposal_id
            or row["skill_name"] != first["affected_skill"]
            or row["skill_version"] != first["proposed_version"]
            or row["proposer"] != first["proposer"]
            or payload.get("status") != status
            or any(payload.get(key) != first[key] for key in PROPOSAL_FIELDS - {"status"})
        ):
            raise InvalidSkillProposalError(f"proposal {proposal_id!r} row identity disagrees")
        expected = PROPOSAL_FIELDS
        if status == "EVALUATED":
            expected |= {"evaluation"}
            if set(payload) != expected:
                raise FixtureEvidenceError(code="F_EVIDENCE_MISMATCH")
            _check_evaluation(payload)
        elif status in _FINAL_STATUSES:
            expected |= {"transition"}
            transition = payload.get("transition")
            transition_fields = (
                _APPROVAL_TRANSITION if status == "APPROVED" else _ROLLBACK_TRANSITION
            )
            if not isinstance(transition, dict) or not object_keys(transition, transition_fields):
                raise InvalidSkillProposalError(f"{status} payload lacks a valid transition")
            canonical_campaign_id(transition["effective_from_campaign"])
        if set(payload) != expected:
            raise InvalidSkillProposalError(f"{status} payload has unexpected or missing fields")
        previous = status
    return first


@dataclass(frozen=True)
class _Skill:
    skill_id: str
    relative: str
    version: str
    sha256: str


@dataclass(frozen=True)
class _Pin:
    seq_id: int | None
    action: str
    version: str
    sha256: str
    text: str
    effective_from: str | None = None
    proposal_id: str | None = None

    def plain(self) -> dict[str, Any]:
        return {"version": self.version, "sha256": self.sha256, "source_seq_id": self.seq_id}


@dataclass(frozen=True)
class _Transition:
    row: dict[str, Any]
    payload: dict[str, Any]

    @property
    def data(self) -> dict[str, Any]:
        data: dict[str, Any] = self.payload["transition"]
        return data

    @property
    def key(self) -> str:
        return f"{self.row['proposal_id']}:{self.row['status']}"


@dataclass
class _History:
    chains: dict[str, list[_Pin]]
    transitions: list[_Transition]
    nonces: frozenset[str]
    max_seq: int

    def existing(self, key: str) -> _Transition | None:
        return next((item for item in self.transitions if item.key == key), None)


class SkillLifecycleManager:
    """Keep the authoritative history in SQLite and rebuild local projections on demand."""

    def __init__(
        self,
        manifest_path: Path,
        ledger: AppendOnlyLedger,
        *,
        skills_root: Path | None = None,
        skill_manifest_path: Path | None = None,
        trust_anchors_path: Path | None = None,
        clock: Clock = system_clock,
    ) -> None:
        if not isinstance(manifest_path, Path) or not isinstance(ledger, AppendOnlyLedger):
            raise TypeError("manifest_path and ledger must be a Path and AppendOnlyLedger")
        if ledger.zone is not ZoneId.ZONE_A:
            raise ZoneAccessDeniedError("skill lifecycle requires a Zone A ledger")
        self._path = manifest_path.absolute()
        self._lock_path = self._path.with_name(self._path.name + ".lock")
        self._ledger = ledger
        self._skills_root = skills_root if skills_root is not None else _REPO_ROOT / "skills"
        self._skill_manifest = (
            skill_manifest_path
            if skill_manifest_path is not None
            else _REPO_ROOT / "policies/skill_manifest.yaml"
        )
        self._anchors_path = (
            trust_anchors_path
            if trust_anchors_path is not None
            else _REPO_ROOT / "policies/trust_anchors.yaml"
        )
        self._clock = clock

    def _query(self, table: str, **filters: Any) -> list[dict[str, Any]]:
        rows = self._ledger.query_events(table=table, filters=filters or None, limit=_QUERY_LIMIT)
        if len(rows) == _QUERY_LIMIT:
            raise RuntimeError(f"{table} result reached the query limit")
        return rows

    def _check_projection_paths(self) -> None:
        check_trusted_path(self._path.parent, self._path, suffix=".jsonl", must_exist=False)
        check_trusted_path(
            self._path.parent, self._lock_path, suffix=".jsonl.lock", must_exist=False
        )

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._check_projection_paths()
        with exclusive_file_lock(self._lock_path):
            self._check_projection_paths()
            yield

    def _skills(self) -> dict[str, _Skill]:
        data = yaml.safe_load(self._skill_manifest.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
            raise SkillApprovalError("skill manifest has no skills list")
        skills: dict[str, _Skill] = {}
        ids: set[str] = set()
        for entry in data["skills"]:
            if not isinstance(entry, dict) or not all(
                _nonblank(entry.get(key)) for key in ("skill_id", "file", "version", "sha256")
            ):
                raise SkillApprovalError("skill manifest has an invalid skill entry")
            target = validate_skill_target(f"skills/{entry['file']}")
            if target in skills or entry["skill_id"] in ids or not matches(SHA256, entry["sha256"]):
                raise SkillApprovalError(
                    "skill manifest repeats a skill or contains an invalid digest"
                )
            ids.add(entry["skill_id"])
            skills[target] = _Skill(
                entry["skill_id"], entry["file"], entry["version"], entry["sha256"]
            )
        return skills

    def _genesis(self, skill: _Skill) -> _Pin:
        _, text = read_trusted_text(self._skills_root, skill.relative, suffix=".md")
        if normalized_sha256(text) != skill.sha256:
            raise TrustedPathError(code="FS_HASH", detail=skill.relative)
        return _Pin(None, "GENESIS", skill.version, skill.sha256, text)

    def _proposal(
        self,
        proposal_id: str,
        skills: Mapping[str, _Skill],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if not _nonblank(proposal_id):
            raise ValueError("proposal_id must be non-blank")
        rows = self._query("skill_proposals", proposal_id=proposal_id)
        if not rows:
            raise SkillApprovalError(f"unknown proposal {proposal_id!r}")
        proposal = validate_proposal_rows(proposal_id, rows)
        self._check_version(proposal, skills)
        return proposal, rows

    @staticmethod
    def _check_version(proposal: Mapping[str, Any], skills: Mapping[str, _Skill]) -> None:
        skill = skills.get(proposal["affected_skill"])
        if skill is None:
            raise SkillApprovalError(
                f"skill is not pinned in the shipped manifest: {proposal['affected_skill']}"
            )
        if proposal["proposed_version"] != f"{skill.version}+{proposal['proposal_id']}":
            raise InvalidSkillProposalError(
                "proposed version does not match the shipped version and proposal id"
            )

    @staticmethod
    def _record(
        proposal: dict[str, Any],
        status: str,
        extra: dict[str, Any],
        created_at: str,
    ) -> dict[str, Any]:
        return {
            "proposal_id": proposal["proposal_id"],
            "skill_name": proposal["affected_skill"],
            "skill_version": proposal["proposed_version"],
            "proposer": proposal["proposer"],
            "status": status,
            "payload_json": {**proposal, "status": status, **extra},
            "created_at_utc": created_at,
        }

    @staticmethod
    def _candidate(proposal: Mapping[str, Any], head: _Pin) -> str:
        if (proposal["rollback_version"], proposal["baseline_sha256"]) != (
            head.version,
            head.sha256,
        ):
            raise SkillApprovalError(code="S_STALE_PREDECESSOR")
        patch = parse_single_target_diff(proposal["minimal_diff"], proposal["affected_skill"])
        text = apply_skill_patch(head.text, patch)
        digest = normalized_sha256(text)
        if digest != proposal["candidate_sha256"]:
            raise FixtureEvidenceError(code="F_CANDIDATE_MISMATCH")
        if proposal["proposed_version"] == head.version or digest == head.sha256:
            raise FixtureEvidenceError(code="F_IDENTICAL")
        return text

    def _check_fixture_lock(self, skill: str, digest: str) -> None:
        for row in self._query("skill_proposals", skill_name=skill, status="EVALUATED"):
            stored = _check_evaluation(_row_payload(row))
            if stored["fixture_manifest_digest"] != digest:
                raise FixtureEvidenceError(code="F_FIXTURE_SUBSTITUTED")

    def evaluate_proposal_on_fixed_fixtures(
        self,
        proposal_id: str,
        fixture_runner: Callable[[SkillFixtureRun], FixtureResult],
        *,
        fixture_manifest: FixtureManifest,
    ) -> dict[str, Any]:
        if not isinstance(fixture_manifest, FixtureManifest):
            raise FixtureEvidenceError(code="F_MANIFEST")
        with self._locked():
            skills = self._skills()
            proposal, rows = self._proposal(proposal_id, skills)
            if rows[-1]["status"] in _FINAL_STATUSES:
                raise SkillApprovalError(code="S_ALREADY_FINAL")
            skill = proposal["affected_skill"]
            history = self._history(skills, {skill})
            head = history.chains[skill][-1]
            markdown = self._candidate(proposal, head)
            self._check_fixture_lock(skill, fixture_manifest.digest)
            candidate_version = proposal["proposed_version"]
            candidate_sha = proposal["candidate_sha256"]
            baseline = fixture_runner(
                SkillFixtureRun(
                    "BASELINE",
                    skill,
                    head.version,
                    head.sha256,
                    head.text,
                    fixture_manifest,
                )
            )
            baseline_result = _fixture_results(baseline, fixture_manifest)
            candidate = fixture_runner(
                SkillFixtureRun(
                    "CANDIDATE",
                    skill,
                    candidate_version,
                    candidate_sha,
                    markdown,
                    fixture_manifest,
                )
            )
            candidate_result = _fixture_results(candidate, fixture_manifest)
            scores = {
                "baseline": _measure(baseline_result, fixture_manifest),
                "candidate": _measure(candidate_result, fixture_manifest),
            }
            regressions = _regressions(scores["baseline"], scores["candidate"])
            evidence: dict[str, Any] = {
                "baseline": {"version": head.version, "sha256": head.sha256},
                "candidate": {
                    "version": candidate_version,
                    "sha256": candidate_sha,
                    "markdown": markdown,
                },
                "fixture_manifest": fixture_manifest.plain(),
                "fixture_manifest_digest": fixture_manifest.digest,
                "fixture_results": {"baseline": baseline_result, "candidate": candidate_result},
                "fixture_scores": scores,
                "regressions": regressions,
                "fixture_regression_passed": not regressions,
                "head_seq_id": head.seq_id,
            }
            evidence["evidence_digest"] = canonical_json_hash(evidence)
            self._ledger.insert_record(
                "skill_proposals",
                self._record(proposal, "EVALUATED", {"evaluation": evidence}, stamp(self._clock())),
                idempotency_key=f"{proposal_id}:EVALUATED:{len(rows)}",
            )
        return {
            "proposal_id": proposal_id,
            "fixture_regression_passed": not regressions,
            "regressions": regressions,
            "baseline": {**evidence["baseline"], "scores": scores["baseline"]},
            "candidate": {
                "version": candidate_version,
                "sha256": candidate_sha,
                "scores": scores["candidate"],
            },
            "fixture_manifest_digest": evidence["fixture_manifest_digest"],
            "evidence_digest": evidence["evidence_digest"],
        }

    @staticmethod
    def _approve_binding(
        proposal: Mapping[str, Any],
        evidence: Mapping[str, Any],
        campaign: str,
    ) -> dict[str, Any]:
        return {
            "schema": SKILL_AUTH_SCHEMA,
            "action": "APPROVE_PIN",
            "proposal_id": proposal["proposal_id"],
            "affected_skill": proposal["affected_skill"],
            "baseline_version": proposal["rollback_version"],
            "baseline_sha256": proposal["baseline_sha256"],
            "candidate_version": proposal["proposed_version"],
            "candidate_sha256": proposal["candidate_sha256"],
            "fixture_manifest_digest": evidence["fixture_manifest_digest"],
            "fixture_evidence_digest": evidence["evidence_digest"],
            "next_campaign_id": campaign,
        }

    @staticmethod
    def _rollback_binding(
        approval: _Transition,
        head: _Pin,
        target: _Pin,
        campaign: str,
        reason: str,
    ) -> dict[str, Any]:
        return {
            "schema": SKILL_AUTH_SCHEMA,
            "action": "ROLLBACK",
            "affected_skill": approval.payload["affected_skill"],
            "rolled_back_proposal_id": approval.payload["proposal_id"],
            "from_version": head.version,
            "from_sha256": head.sha256,
            "target_version": target.version,
            "target_sha256": target.sha256,
            "fixture_evidence_digest": approval.data["fixture_evidence_digest"],
            "effective_from_campaign": campaign,
            "reason": reason,
        }

    @staticmethod
    def _approval_data(
        auth: HumanSkillAuthorization,
        actor: str,
        evaluated_seq: int,
        evidence: Mapping[str, Any],
        head: _Pin,
        campaign: str,
    ) -> dict[str, Any]:
        return {
            "action": "APPROVE_PIN",
            "authorization": auth.envelope(),
            "authorization_digest": auth.digest,
            "approver_id": actor,
            "evaluated_seq_id": evaluated_seq,
            "fixture_manifest_digest": evidence["fixture_manifest_digest"],
            "fixture_evidence_digest": evidence["evidence_digest"],
            "fixture_scores": evidence["fixture_scores"],
            "effective_from_campaign": campaign,
            "predecessor_seq_id": head.seq_id,
            "predecessor_version": head.version,
            "predecessor_sha256": head.sha256,
            "version": evidence["candidate"]["version"],
            "sha256": evidence["candidate"]["sha256"],
        }

    @staticmethod
    def _rollback_data(
        auth: HumanSkillAuthorization,
        actor: str,
        approval: _Transition,
        head: _Pin,
        target: _Pin,
        campaign: str,
        reason: str,
    ) -> dict[str, Any]:
        return {
            "action": "ROLLBACK",
            "authorization": auth.envelope(),
            "authorization_digest": auth.digest,
            "approver_id": actor,
            "rolled_back_seq_id": approval.row["seq_id"],
            "fixture_manifest_digest": approval.data["fixture_manifest_digest"],
            "fixture_evidence_digest": approval.data["fixture_evidence_digest"],
            "fixture_scores": approval.data["fixture_scores"],
            "effective_from_campaign": campaign,
            "reason": reason,
            "from_version": head.version,
            "from_sha256": head.sha256,
            "version": target.version,
            "sha256": target.sha256,
            "target_source_seq_id": target.seq_id,
        }

    @staticmethod
    def _target(chain: list[_Pin], version: str) -> _Pin:
        if chain[-1].version == version:
            raise SkillApprovalError(code="S_ROLLBACK_SAME_VERSION")
        for entry in reversed(chain[:-1]):
            if entry.version == version:
                return entry
        raise SkillApprovalError(code="S_ROLLBACK_UNKNOWN_TARGET", detail=version)

    def _history(self, skills: Mapping[str, _Skill], required: set[str]) -> _History:
        rows = self._query("skill_proposals")
        groups: dict[str, list[dict[str, Any]]] = {}
        final_rows = [row for row in rows if row["status"] in _FINAL_STATUSES]
        final_ids = {row["proposal_id"] for row in final_rows}
        for row in rows:
            if row["proposal_id"] in final_ids:
                groups.setdefault(row["proposal_id"], []).append(row)
        chains = {}
        for skill in required | {row["skill_name"] for row in final_rows}:
            if skill not in skills:
                if skill in required:
                    raise SkillApprovalError(f"unknown skill {skill!r}")
                raise SkillHistoryError(
                    code="S_HISTORY_TAMPER", detail=f"unknown historical skill {skill!r}"
                )
            chains[skill] = [self._genesis(skills[skill])]
        if not final_rows:
            return _History(chains, [], frozenset(), rows[-1]["seq_id"] if rows else 0)

        anchors = _load_skill_anchors(self._anchors_path)
        nonces: set[str] = set()
        projections: list[_Transition] = []
        approvals: dict[str, _Transition] = {}
        try:
            for proposal_id, proposal_rows in groups.items():
                self._check_version(validate_proposal_rows(proposal_id, proposal_rows), skills)
            for row in final_rows:
                projection = _Transition(row, _row_payload(row))
                proposal_id = row["proposal_id"]
                chain = chains[row["skill_name"]]
                if row["status"] == "APPROVED":
                    evaluated = next(
                        r for r in reversed(groups[proposal_id]) if r["status"] == "EVALUATED"
                    )
                    pin = self._verify_approval(
                        projection, chain[-1], evaluated, anchors, frozenset(nonces)
                    )
                    approvals[proposal_id] = projection
                else:
                    pin = self._verify_rollback(
                        projection, chain, approvals[proposal_id], anchors, frozenset(nonces)
                    )
                nonces.add(projection.data["authorization"]["payload"]["nonce"])
                chain.append(pin)
                projections.append(projection)
        except (
            ValueError,
            TypeError,
            KeyError,
            StopIteration,
            SkillApprovalError,
            InvalidSkillProposalError,
        ) as exc:
            raise SkillHistoryError(code="S_HISTORY_TAMPER") from exc
        return _History(chains, projections, frozenset(nonces), rows[-1]["seq_id"])

    def _verify_approval(
        self,
        item: _Transition,
        head: _Pin,
        evaluated: dict[str, Any],
        anchors: TrustAnchors,
        used: frozenset[str],
    ) -> _Pin:
        change = item.data
        evidence = _check_evaluation(_row_payload(evaluated))
        markdown = self._candidate(item.payload, head)
        campaign = change["effective_from_campaign"]
        if (
            evaluated["seq_id"] >= item.row["seq_id"]
            or evidence["head_seq_id"] != head.seq_id
            or markdown != evidence["candidate"]["markdown"]
            or evidence["fixture_regression_passed"] is not True
            or campaign == item.payload["campaign_id"]
            or (head.action == "APPROVE_PIN" and head.effective_from == campaign)
        ):
            raise SkillHistoryError(code="S_HISTORY_TAMPER")
        auth = _as_authorization(change["authorization"])
        actor = _verify(
            auth,
            anchors=anchors,
            expected=self._approve_binding(item.payload, evidence, campaign),
            used_nonces=used,
            now=utc_time(item.row["created_at_utc"]),
            earliest=utc_time(evaluated["created_at_utc"]),
        )
        expected = self._approval_data(auth, actor, evaluated["seq_id"], evidence, head, campaign)
        if canonical_json_hash(change) != canonical_json_hash(expected):
            raise SkillHistoryError(code="S_HISTORY_TAMPER")
        return _Pin(
            item.row["seq_id"],
            change["action"],
            change["version"],
            change["sha256"],
            markdown,
            campaign,
            item.row["proposal_id"],
        )

    def _verify_rollback(
        self,
        item: _Transition,
        chain: list[_Pin],
        approval: _Transition,
        anchors: TrustAnchors,
        used: frozenset[str],
    ) -> _Pin:
        change = item.data
        head = chain[-1]
        if head.action != "APPROVE_PIN" or head.seq_id != approval.row["seq_id"]:
            raise SkillHistoryError(code="S_HISTORY_TAMPER")
        target = self._target(chain, change["version"])
        campaign, reason = change["effective_from_campaign"], change["reason"]
        auth = _as_authorization(change["authorization"])
        actor = _verify(
            auth,
            anchors=anchors,
            expected=self._rollback_binding(approval, head, target, campaign, reason),
            used_nonces=used,
            now=utc_time(item.row["created_at_utc"]),
            earliest=utc_time(approval.row["created_at_utc"]),
        )
        expected = self._rollback_data(auth, actor, approval, head, target, campaign, reason)
        if canonical_json_hash(change) != canonical_json_hash(expected):
            raise SkillHistoryError(code="S_HISTORY_TAMPER")
        return _Pin(
            item.row["seq_id"],
            "ROLLBACK",
            target.version,
            target.sha256,
            target.text,
            campaign,
            item.row["proposal_id"],
        )

    @staticmethod
    def _json_bytes(data: dict[str, Any]) -> bytes:
        return json.dumps(
            data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")

    def _event(
        self,
        event_type: str,
        key: str,
        actor: str,
        campaign: str,
        spec_hash: str,
        payload: dict[str, Any],
        timestamp: str,
    ) -> LedgerEvent:
        return LedgerEvent(
            event_id=key,
            idempotency_key=key,
            event_type=event_type,
            timestamp=timestamp,
            actor=actor,
            node_id="local",
            campaign_id=campaign,
            silo=SiloId.CR,
            spec_hash=spec_hash,
            policy_version=POLICY_VERSION,
            visibility="LOCAL",
            payload=payload,
        )

    def _projection_event(self, item: _Transition) -> LedgerEvent:
        transition = item.data
        record = {
            col: item.row[col]
            for col in (
                "proposal_id",
                "skill_name",
                "skill_version",
                "proposer",
                "status",
                "created_at_utc",
            )
        }
        record["payload_json"] = item.payload
        digest = canonical_json_hash(record)
        action = transition["action"]
        key = f"skill_{action.lower()}:{item.row['proposal_id']}:{digest[:16]}"
        approved = action == "APPROVE_PIN"
        before = "predecessor_version" if approved else "from_version"
        payload = {
            **{
                name: transition[name]
                for name in (
                    "action",
                    "version",
                    "sha256",
                    "effective_from_campaign",
                    "approver_id",
                    "authorization_digest",
                    "fixture_evidence_digest",
                    "fixture_scores",
                    before,
                )
            },
            "proposal_id": item.row["proposal_id"],
            "skill": item.row["skill_name"],
            "status_seq_id": item.row["seq_id"],
            "status_row_digest": digest,
        }
        return self._event(
            "SKILL_PROPOSAL_APPROVED" if approved else "SKILL_ROLLBACK",
            key,
            transition["approver_id"],
            item.payload["campaign_id"],
            digest,
            payload,
            item.row["created_at_utc"],
        )

    def _has_event(self, event: LedgerEvent) -> bool:
        found = self._query("events", idempotency_key=event.idempotency_key)
        if not found:
            if self._query("events", event_id=event.event_id):
                raise SkillProjectionError(code="S_PROJECTION_CONFLICT", detail=event.event_id)
            return False
        row = found[0]
        expected = (
            event.event_type,
            event.campaign_id,
            event.silo.value,
            event.spec_hash,
            self._json_bytes(event.payload).decode("utf-8"),
        )
        if (
            tuple(
                row[field]
                for field in ("event_type", "campaign_id", "silo", "spec_hash", "payload_json")
            )
            != expected
            or row["actor"] != event.actor
            or row["event_id"] != event.event_id
            or row["visibility"] != event.visibility
        ):
            raise SkillProjectionError(code="S_PROJECTION_CONFLICT", detail=event.event_id)
        return True

    def _manifest_entry(self, item: _Transition) -> dict[str, Any]:
        transition = item.data
        pin = transition["action"] == "APPROVE_PIN"
        return {
            **{
                name: transition[name]
                for name in (
                    "version",
                    "sha256",
                    "effective_from_campaign",
                    "approver_id",
                    "authorization_digest",
                    "fixture_evidence_digest",
                    "fixture_scores",
                )
            },
            "action": "PIN" if pin else "ROLLBACK",
            "skill": item.row["skill_name"],
            "predecessor_version": transition["predecessor_version" if pin else "from_version"],
            "proposal_id": item.row["proposal_id"],
            "ledger_seq_id": item.row["seq_id"],
            "recorded_at_utc": item.row["created_at_utc"],
        }

    def _read_manifest(self, entries: list[_Transition]) -> tuple[int, bytes]:
        path = check_trusted_path(self._path.parent, self._path, suffix=".jsonl", must_exist=False)
        if not path.exists():
            return 0, b""
        content = _checked_bytes(path)
        *lines, tail = content.split(b"\n")
        if len(lines) > len(entries) or (tail and len(lines) == len(entries)):
            raise SkillManifestTamperError(code="S_MANIFEST_TAMPER", detail="unexpected line")
        for number, line in enumerate(lines):
            expected = self._manifest_entry(entries[number])
            if not self._line_matches(line, expected):
                raise SkillManifestTamperError(
                    code="S_MANIFEST_TAMPER", detail=f"line {number + 1}"
                )
        if not tail:
            return len(lines), b""
        expected = self._manifest_entry(entries[len(lines)])
        if self._line_matches(tail, expected):
            return len(lines), b"\n"
        serialized = self._json_bytes(expected)
        if len(tail) < len(serialized) and serialized.startswith(tail):
            return len(lines), serialized[len(tail) :] + b"\n"
        raise SkillManifestTamperError(code="S_MANIFEST_TAMPER", detail="invalid final record")

    def _line_matches(self, line: bytes, expected: dict[str, Any]) -> bool:
        try:
            parsed = json.loads(line.decode("utf-8", errors="strict"))
            return isinstance(parsed, dict) and self._json_bytes(parsed) == self._json_bytes(
                expected
            )
        except (ValueError, TypeError, RecursionError):
            return False

    def _append_manifest_line(self, content: bytes) -> None:
        path = check_trusted_path(self._path.parent, self._path, suffix=".jsonl", must_exist=False)
        if path.exists() and not path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
            raise PermissionError(f"pin manifest is read-only: {path}")
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_APPEND
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        with open(path, "ab", opener=lambda filename, _: os.open(filename, flags, 0o644)) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())

    def _project(
        self, entries: list[_Transition], *, through: int | None = None
    ) -> tuple[int, int]:
        try:
            line_count, suffix = self._read_manifest(entries)
        except OSError as exc:
            raise SkillProjectionError(
                code="S_PROJECTION_INCOMPLETE", detail=str(self._path)
            ) from exc
        added_events = added_lines = 0
        for index, item in enumerate(entries):
            if through is not None and item.row["seq_id"] > through:
                break
            event = self._projection_event(item)
            present = self._has_event(event)
            try:
                if not present:
                    self._ledger.append_event(event)
                    added_events += 1
                if index >= line_count:
                    # Check the entire prefix immediately before each append, including after recovery.
                    line_count, suffix = self._read_manifest(entries)
                    if index >= line_count:
                        self._append_manifest_line(
                            suffix or self._json_bytes(self._manifest_entry(item)) + b"\n"
                        )
                        added_lines += 1
            except (OSError, AppendOnlyViolationError) as exc:
                raise SkillProjectionError(
                    code="S_PROJECTION_INCOMPLETE", detail=event.event_id
                ) from exc
        return added_events, added_lines

    def _commit(
        self,
        history: _History,
        proposal: dict[str, Any],
        status: str,
        transition: dict[str, Any],
        now: datetime,
    ) -> None:
        record = self._record(proposal, status, {"transition": transition}, stamp(now))
        # The event key excludes the generated seq_id. A candidate seq_id lets precheck
        # compare the full expected payload before inserting the authoritative record.
        projected = _Transition({**record, "seq_id": history.max_seq + 1}, record["payload_json"])
        self._has_event(self._projection_event(projected))
        seq_id = self._ledger.insert_record(
            "skill_proposals", record, idempotency_key=projected.key
        )
        actual = _Transition({**record, "seq_id": seq_id}, record["payload_json"])
        self._project([*history.transitions, actual])

    def reconcile_projections(self) -> tuple[int, int]:
        with self._locked():
            history = self._history(self._skills(), set())
            return self._project(history.transitions)

    def _campaign_started(self, campaign: str) -> bool:
        if any(
            row["event_type"] not in _START_EXCLUDED
            for row in self._query("events", campaign_id=campaign)
        ):
            return True
        return any(
            self._ledger.query_events(table=table, filters={"campaign_id": campaign}, limit=1)
            for table in _STARTED_TABLES[1:]
        )

    def _ensure_unstarted(self, campaign: str) -> None:
        if self._query(
            "events", event_type="SKILL_SNAPSHOT_BOUND", campaign_id=campaign
        ) or self._campaign_started(campaign):
            raise SkillApprovalError(code="S_CAMPAIGN_STARTED", detail=campaign)

    def approve_and_pin_for_next_campaign(
        self, proposal_id: str, *, authorization: HumanSkillAuthorization, next_campaign_id: str
    ) -> str:
        campaign = canonical_campaign_id(next_campaign_id)
        with self._locked():
            skills = self._skills()
            proposal, rows = self._proposal(proposal_id, skills)
            version: str = proposal["proposed_version"]
            skill = proposal["affected_skill"]
            history = self._history(skills, {skill})
            self._read_manifest(history.transitions)
            existing = history.existing(f"{proposal_id}:APPROVED")
            if existing is not None:
                if (
                    _as_authorization(authorization).digest != existing.data["authorization_digest"]
                    or campaign != existing.data["effective_from_campaign"]
                ):
                    raise SkillApprovalError(code="S_ALREADY_FINAL")
                self._project(history.transitions, through=existing.row["seq_id"])
                return version

            if campaign == proposal["campaign_id"]:
                raise SkillApprovalError(code="S_SOURCE_CAMPAIGN")
            self._ensure_unstarted(campaign)
            head = history.chains[skill][-1]
            if head.action == "APPROVE_PIN" and head.effective_from == campaign:
                raise SkillApprovalError(code="S_CAMPAIGN_ALREADY_PINNED")
            row = rows[-1]
            if row["status"] != "EVALUATED":
                raise SkillApprovalError("proposal must be evaluated on fixed fixtures")
            evidence = _check_evaluation(_row_payload(row))
            if evidence["fixture_regression_passed"] is not True:
                raise SkillApprovalError(code="S_FIXTURE_REGRESSION")
            if evidence["head_seq_id"] != head.seq_id:
                raise SkillApprovalError(code="S_STALE_PREDECESSOR")
            if self._candidate(proposal, head) != evidence["candidate"]["markdown"]:
                raise FixtureEvidenceError(code="F_EVIDENCE_MISMATCH")
            self._check_fixture_lock(skill, evidence["fixture_manifest_digest"])
            auth = _as_authorization(authorization)
            now = self._clock()
            actor = _verify(
                auth,
                anchors=_load_skill_anchors(self._anchors_path),
                expected=self._approve_binding(proposal, evidence, campaign),
                used_nonces=history.nonces,
                now=now,
                earliest=utc_time(row["created_at_utc"]),
            )
            transition = self._approval_data(auth, actor, row["seq_id"], evidence, head, campaign)
            self._commit(history, proposal, "APPROVED", transition, now)
        return version

    def rollback_skill(
        self,
        skill_id: str,
        target_version: str,
        *,
        reason: str,
        authorization: HumanSkillAuthorization,
        effective_from_campaign: str,
    ) -> None:
        campaign = canonical_campaign_id(effective_from_campaign)
        skill = validate_skill_target(skill_id)
        if not _nonblank(reason) or not _nonblank(target_version):
            raise ValueError("reason and target_version must be non-blank")
        with self._locked():
            history = self._history(self._skills(), {skill})
            self._read_manifest(history.transitions)
            auth = _as_authorization(authorization)
            prior_id = (
                auth.payload.get("rolled_back_proposal_id")
                if isinstance(auth.payload, Mapping)
                else None
            )
            existing = (
                history.existing(f"{prior_id}:ROLLED_BACK") if isinstance(prior_id, str) else None
            )
            if (
                existing is not None
                and existing.row["skill_name"] == skill
                and (target_version, campaign, reason)
                == (
                    existing.data["version"],
                    existing.data["effective_from_campaign"],
                    existing.data["reason"],
                )
            ):
                if auth.digest != existing.data["authorization_digest"]:
                    raise SkillApprovalError(code="S_ALREADY_FINAL")
                self._project(history.transitions, through=existing.row["seq_id"])
                return
            chain = history.chains[skill]
            head = chain[-1]
            if head.action != "APPROVE_PIN":
                raise SkillApprovalError(code="S_ROLLBACK_NO_ACTIVE_PIN")
            target = self._target(chain, target_version)
            self._ensure_unstarted(campaign)
            approval = history.existing(f"{head.proposal_id}:APPROVED")
            if approval is None:
                raise SkillHistoryError(code="S_HISTORY_TAMPER")
            now = self._clock()
            actor = _verify(
                auth,
                anchors=_load_skill_anchors(self._anchors_path),
                expected=self._rollback_binding(approval, head, target, campaign, reason),
                used_nonces=history.nonces,
                now=now,
                earliest=utc_time(approval.row["created_at_utc"]),
            )
            transition = self._rollback_data(auth, actor, approval, head, target, campaign, reason)
            self._commit(history, approval.payload, "ROLLED_BACK", transition, now)

    def chain_head(self, affected_skill: str) -> tuple[int | None, str, str]:
        skill = validate_skill_target(affected_skill)
        head = self._history(self._skills(), {skill}).chains[skill][-1]
        return head.seq_id, head.version, head.sha256

    @staticmethod
    def _effective(
        history: _History,
        campaign: str,
        bound: set[str],
        cutoff: int,
    ) -> dict[str, _Pin]:
        visible = bound | {campaign}
        return {
            name: next(
                pin
                for pin in reversed(chain)
                if pin.seq_id is None or (pin.seq_id <= cutoff and pin.effective_from in visible)
            )
            for name, chain in history.chains.items()
        }

    @staticmethod
    def _snapshot(
        skills: Mapping[str, _Skill], campaign: str, effective: Mapping[str, _Pin], cutoff: int
    ) -> tuple[CampaignSkillPins, dict[str, Any]]:
        pins: dict[str, PinnedSkillContent] = {}
        manifest_skills: dict[str, Any] = {}
        for target, pin in effective.items():
            skill = skills[target]
            manifest_skills[skill.skill_id] = pin.plain()
            if pin.version != skill.version:
                if normalized_sha256(pin.text) != pin.sha256:
                    raise SkillHistoryError(code="S_HISTORY_TAMPER", detail=target)
                pins[skill.skill_id] = PinnedSkillContent(
                    skill.skill_id, pin.version, pin.sha256, pin.text
                )
        digest = canonical_json_hash(
            {
                "campaign_id": campaign,
                "skills": {
                    name: {"version": pin.version, "sha256": pin.sha256}
                    for name, pin in pins.items()
                },
            }
        )
        return CampaignSkillPins(campaign, MappingProxyType(pins), digest), {
            "campaign_id": campaign,
            "skills": manifest_skills,
            "bound_after_seq_id": cutoff,
            "snapshot_digest": digest,
        }

    def _campaign_snapshot(
        self,
        campaign: str,
    ) -> tuple[CampaignSkillPins, dict[str, Any], bool]:
        skills = self._skills()
        snapshots = self._query("events", event_type="SKILL_SNAPSHOT_BOUND")
        history = self._history(skills, set(skills))
        bound: set[str] = set()
        found: tuple[CampaignSkillPins, dict[str, Any], bool] | None = None
        previous_cutoff = 0
        for row in snapshots:
            try:
                name = canonical_campaign_id(row["campaign_id"])
                payload = json.loads(row["payload_json"])
                cutoff = payload["bound_after_seq_id"]
                if (
                    row["idempotency_key"] != f"skill_snapshot:{name}"
                    or row["event_id"] != f"skill_snapshot:{name}"
                    or type(cutoff) is not int
                    or not previous_cutoff <= cutoff <= history.max_seq
                    or name in bound
                ):
                    raise SkillHistoryError(code="S_HISTORY_TAMPER")
                pins, expected = self._snapshot(
                    skills, name, self._effective(history, name, bound, cutoff), cutoff
                )
                if canonical_json_hash(expected) != canonical_json_hash(payload) or row[
                    "spec_hash"
                ] != canonical_json_hash(expected):
                    raise SkillHistoryError(code="S_HISTORY_TAMPER")
            except (ValueError, TypeError, KeyError, SkillApprovalError) as exc:
                raise SkillHistoryError(
                    code="S_HISTORY_TAMPER", detail="campaign snapshot"
                ) from exc
            if name == campaign:
                found = (pins, expected, True)
            bound.add(name)
            previous_cutoff = cutoff
        if found is not None:
            return found
        pins, payload = self._snapshot(
            skills,
            campaign,
            self._effective(history, campaign, bound, history.max_seq),
            history.max_seq,
        )
        return pins, payload, False

    def bind_campaign_snapshot(self, campaign_id: str) -> CampaignSkillPins:
        campaign = canonical_campaign_id(campaign_id)
        with self._locked():
            pins, payload, bound = self._campaign_snapshot(campaign)
            if bound:
                return pins
            if self._campaign_started(campaign):
                raise SkillApprovalError(code="S_CAMPAIGN_UNBOUND_STARTED", detail=campaign)
            self._ledger.append_event(
                self._event(
                    "SKILL_SNAPSHOT_BOUND",
                    f"skill_snapshot:{campaign}",
                    "skill_lifecycle",
                    campaign,
                    canonical_json_hash(payload),
                    payload,
                    stamp(self._clock()),
                )
            )
            return pins

    def resolve_campaign_pins(self, campaign_id: str) -> CampaignSkillPins:
        pins, _, _ = self._campaign_snapshot(canonical_campaign_id(campaign_id))
        return pins
