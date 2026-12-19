"""Research Export records, the peer ACL, and collaboration policy errors (07 §3, §6; UD-02)."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

from core.contracts import EvidenceClass, EvidenceStatus, ExecutionStatus, VerdictDecision
from core.exceptions import PolicyViolationError, SchemaValidationError

__all__ = [
    "EVALUATION_ACCOUNTING_FIELDS",
    "EVIDENCE_WARNING_CODES",
    "NAMESPACE_CLASSIFICATION",
    "ArtifactVerificationError",
    "CollaborationPolicyError",
    "CommitRevealError",
    "EvaluationAccounting",
    "EvidencePeriod",
    "EvidenceScope",
    "EvidenceWarning",
    "ExchangePathError",
    "ExchangeRepos",
    "ExportArtifact",
    "ExportBlockedError",
    "ExportConflictError",
    "ExportEvaluation",
    "ExportHypothesis",
    "ExportProvenance",
    "ExportSharing",
    "ExposureLineageError",
    "LedgerMismatchError",
    "Namespace",
    "NamespaceMismatchError",
    "PeerAcl",
    "PeerNotAllowedError",
    "ResearchExport",
    "RestrictedContentError",
    "load_peer_acl",
    "path_key",
    "period_bound",
    "record_key_for",
]

Namespace = Literal["OWN_DEV", "WQ_COMMERCIAL"]
NAMESPACES: Final[tuple[Namespace, ...]] = ("OWN_DEV", "WQ_COMMERCIAL")
EvidenceWarning = Literal[
    "SHARED_EVALUATION_EXPOSURE",
    "OVERLAPPING_MARKET_SAMPLE",
    "CROSS_RESEARCH_MULTIPLE_TESTING",
    "UNKNOWN_NETWORK_TRIAL_COUNT",
    "POST_SELECTION_COMPARISON",
]
EVIDENCE_WARNING_CODES: Final[tuple[str, ...]] = (
    "SHARED_EVALUATION_EXPOSURE",
    "OVERLAPPING_MARKET_SAMPLE",
    "CROSS_RESEARCH_MULTIPLE_TESTING",
    "UNKNOWN_NETWORK_TRIAL_COUNT",
    "POST_SELECTION_COMPARISON",
)
# Declared warnings that contradict an INDEPENDENT_OOS claim (04 §3: tags never restore it).
_EXPOSED_WARNINGS: Final = frozenset(
    {"SHARED_EVALUATION_EXPOSURE", "OVERLAPPING_MARKET_SAMPLE", "POST_SELECTION_COMPARISON"}
)
NAMESPACE_CLASSIFICATION: Final[dict[str, str]] = {
    "OWN_DEV": "OWN_DEVELOPMENT",
    "WQ_COMMERCIAL": "WQ_COMMERCIAL",
}
# 07 §3 / UD-02: the evaluation accounting fields every shared Research Export carries.
EVALUATION_ACCOUNTING_FIELDS: Final[tuple[str, ...]] = (
    "hypothesis_root_id",
    "strategy_lineage",
    "dataset_manifest_id",
    "periods_used",
    "windows",
    "window_exposed_before_evaluation",
    "search_trials_total",
    "evaluation_count",
    "evaluation_policy_version",
    "cohort_id",
    "evidence_scope",
    "evidence_class",
    "parent_ids",
    "peer_records_referenced",
    "peer_evaluation_info_used",
    "selection_bias_adjustment",
    "statistical_limitations",
    "evidence_warnings",
)

# Researcher, run, challenge and artifact object IDs become path components.
_PATH_ID: Final = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
_RECORD_KEY: Final = re.compile(
    r"^(OWN_DEV|WQ_COMMERCIAL):([A-Za-z0-9][A-Za-z0-9_.-]{0,127}):"
    r"([A-Za-z0-9][A-Za-z0-9_.-]{0,127}):v([1-9][0-9]*)$"
)
_DATE: Final = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z)?$"
)


class CollaborationPolicyError(PolicyViolationError):
    """A collaboration export, import or challenge step violated policy."""


class ExportBlockedError(CollaborationPolicyError):
    """A record may not leave the local ledger (secret, sealed data, or unregistered repo)."""


class RestrictedContentError(ExportBlockedError):
    """Evaluation content outside a shareable scope, stage or reference (04 §4)."""


class ExchangePathError(ExportBlockedError):
    """A write path leaves its registered exchange, or passes a symlink or junction."""


class NamespaceMismatchError(CollaborationPolicyError):
    """An OWN_DEV record met the WQ_COMMERCIAL exchange, or the reverse."""


class PeerNotAllowedError(CollaborationPolicyError):
    """The researcher is not permitted by policies/peer_acl.yaml."""


class ExportConflictError(CollaborationPolicyError):
    """An export would overwrite an existing versioned file or skip its predecessor."""


class CommitRevealError(CollaborationPolicyError):
    """A challenge commitment would be overwritten or does not verify."""


class LedgerMismatchError(CollaborationPolicyError):
    """The exposure graph does not read the importer's local ledger."""


class ExposureLineageError(CollaborationPolicyError):
    """The local exposure graph did not resolve the imported record's exposure."""


class ArtifactVerificationError(CollaborationPolicyError):
    """A referenced artifact is unavailable or differs from its declared size or hash."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _path_id(value: str) -> str:
    if value in {".", ".."} or value.endswith("."):
        raise ValueError(f"{value!r} is not a safe path identifier")
    return value


_PathId = Annotated[str, Field(strict=True, pattern=_PATH_ID), AfterValidator(_path_id)]
_NonBlank = Annotated[str, Field(strict=True, pattern=r"\S")]
_Sha256 = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]
_NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
_StrictBool = Annotated[bool, Field(strict=True)]


def _date(value: str) -> str:
    if not _DATE.fullmatch(value):
        raise ValueError(f"{value!r} must be YYYY-MM-DD or a UTC timestamp ending in Z")
    datetime.fromisoformat(value)
    return value


_Date = Annotated[str, Field(strict=True), AfterValidator(_date)]


def period_bound(value: str, *, end: bool) -> datetime:
    """UTC instant of a period bound; a date-only end covers its whole day (inclusive)."""
    point = datetime.fromisoformat(value)
    if point.tzinfo is not None:
        return point.astimezone(UTC)
    return datetime.combine(point.date(), time.max if end else time.min, UTC)


def _relative_ref(value: str) -> str:
    """A metrics/trials reference is a relative POSIX path inside the export bundle."""
    if "\\" in value:
        raise ValueError(f"{value!r} must use '/' separators")
    if ":" in value:
        raise ValueError(f"{value!r} must not name a drive or scheme")
    if any(segment in {"", ".", ".."} for segment in value.split("/")):
        raise ValueError(f"{value!r} must be a relative path without empty, '.' or '..' parts")
    return value


_RelativeRef = Annotated[str, Field(strict=True), AfterValidator(_relative_ref)]


def record_key_for(namespace: str, researcher_id: str, run_id: str, version: int) -> str:
    """Import idempotency key: namespace + researcher + run + version (07 §3)."""
    return f"{namespace}:{researcher_id}:{run_id}:v{version}"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class EvidencePeriod(_Strict):
    start: _Date
    end: _Date

    @model_validator(mode="after")
    def ordered(self) -> Self:
        # Complete UTC bounds: a date-only end includes its whole day.
        if period_bound(self.start, end=False) > period_bound(self.end, end=True):
            raise ValueError("period start must not be after its end")
        return self


class EvidenceScope(_Strict):
    markets: list[_NonBlank] = Field(min_length=1)
    instruments: list[_NonBlank] = Field(min_length=1)
    period: EvidencePeriod


class ExportHypothesis(_Strict):
    id: _NonBlank
    family: _NonBlank
    mechanism: _NonBlank
    inputs: list[_NonBlank]
    expected_direction: _NonBlank
    horizon: _NonBlank
    falsification: _NonBlank
    spec_hash: _Sha256 | None = None


class ExportProvenance(_Strict):
    parents: list[_NonBlank]
    code_hash: _Sha256
    data_manifest_id: _NonBlank
    policy_version: _NonBlank
    model_manifest_id: _NonBlank
    skill_version: _NonBlank
    context_snapshot_id: _NonBlank
    exposure_ids: list[_NonBlank]


class ExportEvaluation(_Strict):
    scope: _NonBlank
    stage: _NonNegativeInt
    execution_status: ExecutionStatus
    evidence_status: EvidenceStatus | None
    decision: VerdictDecision | None
    failure_tags: list[_NonBlank]
    metrics_ref: _RelativeRef | None = None
    trials_ref: _RelativeRef | None = None

    @model_validator(mode="after")
    def inconclusive_reject_needs_tag(self) -> Self:
        # UD-01: an inconclusive rejection names why it is rejected.
        if (
            self.decision is VerdictDecision.REJECT
            and self.evidence_status is EvidenceStatus.INCONCLUSIVE
            and {"ECONOMIC_THRESHOLD_NOT_MET", "INSUFFICIENT_EVIDENCE"}.isdisjoint(
                self.failure_tags
            )
        ):
            raise ValueError(
                "INCONCLUSIVE + REJECT requires ECONOMIC_THRESHOLD_NOT_MET or INSUFFICIENT_EVIDENCE"
            )
        return self


class EvaluationAccounting(_Strict):
    hypothesis_root_id: _NonBlank
    strategy_lineage: list[_NonBlank]
    dataset_manifest_id: _NonBlank
    periods_used: EvidencePeriod
    windows: dict[Literal["development", "is", "oos", "evaluation"], EvidencePeriod] = Field(
        min_length=1
    )
    window_exposed_before_evaluation: _StrictBool | Literal["UNKNOWN"]
    search_trials_total: _NonNegativeInt | Literal["UNKNOWN"]
    evaluation_count: _NonNegativeInt
    evaluation_policy_version: _NonBlank
    cohort_id: Annotated[str, Field(strict=True)] | None
    evidence_scope: EvidenceScope
    evidence_class: EvidenceClass
    parent_ids: list[_NonBlank]
    peer_records_referenced: list[_NonBlank]
    peer_evaluation_info_used: list[_NonBlank]
    selection_bias_adjustment: Literal["DSR", "PBO", "multiple_testing", "NONE_WITH_LIMITATION"]
    statistical_limitations: list[_NonBlank]
    evidence_warnings: list[EvidenceWarning]

    @model_validator(mode="after")
    def independence_claim(self) -> Self:
        # 04 §3: an exposed or possibly exposed window cannot carry an independent claim, and
        # warnings attached to it never restore independence.
        if self.evidence_class is not EvidenceClass.INDEPENDENT_OOS:
            return self
        if self.window_exposed_before_evaluation is not False:
            raise ValueError(
                "INDEPENDENT_OOS requires window_exposed_before_evaluation false, got "
                f"{self.window_exposed_before_evaluation!r}"
            )
        if self.peer_evaluation_info_used:
            raise ValueError("INDEPENDENT_OOS cannot use peer evaluation information")
        declared = _EXPOSED_WARNINGS.intersection(self.evidence_warnings)
        if declared:
            raise ValueError(f"INDEPENDENT_OOS contradicts declared warnings {sorted(declared)}")
        return self


class ExportArtifact(_Strict):
    kind: _NonBlank
    object_id: _PathId
    sha256: _Sha256
    bytes: _NonNegativeInt


class ExportSharing(_Strict):
    classification: Literal["OWN_DEVELOPMENT", "WQ_COMMERCIAL"]
    eligible_for_peer_import: _StrictBool


class ResearchExport(_Strict):
    """07 §3 Research Export with the UD-02 ``evaluation_accounting`` block."""

    schema_version: Literal["1.0"]
    researcher_id: _PathId
    run_id: _PathId
    version: Annotated[int, Field(strict=True, ge=1)] = 1
    supersedes: Annotated[str, Field(strict=True)] | None = None
    namespace: Namespace
    campaign_id: _NonBlank
    hypothesis: ExportHypothesis
    provenance: ExportProvenance
    evaluation: ExportEvaluation | None
    evaluation_accounting: EvaluationAccounting
    artifacts: list[ExportArtifact]
    sharing: ExportSharing

    @property
    def record_key(self) -> str:
        return record_key_for(self.namespace, self.researcher_id, self.run_id, self.version)

    @property
    def file_name(self) -> str:
        return f"{self.run_id}_v{self.version}.json"

    @model_validator(mode="after")
    def check_consistency(self) -> Self:
        if self.sharing.classification != NAMESPACE_CLASSIFICATION[self.namespace]:
            raise ValueError(
                f"sharing.classification {self.sharing.classification} does not match "
                f"namespace {self.namespace}"
            )
        accounting = self.evaluation_accounting
        if self.provenance.data_manifest_id != accounting.dataset_manifest_id:
            raise ValueError(
                f"provenance.data_manifest_id {self.provenance.data_manifest_id!r} differs from "
                f"evaluation_accounting.dataset_manifest_id {accounting.dataset_manifest_id!r}"
            )
        if self.evaluation is None:
            if accounting.evaluation_count != 0:
                raise ValueError("a record without evaluation must report evaluation_count 0")
            if accounting.evidence_class is not EvidenceClass.NOT_EVALUATED:
                raise ValueError("a record without evaluation must be NOT_EVALUATED")
        else:
            if accounting.evaluation_count < 1:
                raise ValueError("an evaluated record must report evaluation_count >= 1")
            if accounting.evidence_class is EvidenceClass.NOT_EVALUATED:
                raise ValueError("an evaluated record cannot claim NOT_EVALUATED")
        trials = accounting.search_trials_total
        if isinstance(trials, int) and accounting.evaluation_count > trials:
            raise ValueError(
                f"evaluation_count {accounting.evaluation_count} exceeds "
                f"search_trials_total {trials}"
            )
        if self.version == 1:
            if self.supersedes is not None:
                raise ValueError("version 1 cannot supersede another version")
        else:
            previous = record_key_for(
                self.namespace, self.researcher_id, self.run_id, self.version - 1
            )
            if self.supersedes != previous:
                raise ValueError(f"version {self.version} must supersede {previous!r}")
        for reference in accounting.peer_records_referenced:
            match = _RECORD_KEY.fullmatch(reference)
            if match is None:
                raise ValueError(f"peer record reference {reference!r} is not a record key")
            if match.group(1) != self.namespace:
                raise ValueError(
                    f"peer record reference {reference!r} crosses out of namespace {self.namespace}"
                )
        return self


def path_key(path: Path) -> str:
    """Case- and separator-normalized key of a path, for containment comparisons."""
    return os.path.normcase(os.path.normpath(str(path)))


def _nested(first: str, second: str) -> bool:
    return first == second or first.startswith(second + os.sep) or second.startswith(first + os.sep)


class ExchangeRepos(_Strict):
    own_exchange_dir: _NonBlank
    wq_exchange_dir: _NonBlank
    # Optional trusted artifact stores (07 §5 ``<namespace>/artifacts``); without one, records
    # that reference artifacts cannot be verified and are refused.
    own_artifact_dir: _NonBlank | None = None
    wq_artifact_dir: _NonBlank | None = None

    @model_validator(mode="after")
    def separate_repos(self) -> Self:
        own, wq = Path(self.own_exchange_dir), Path(self.wq_exchange_dir)
        if not own.is_absolute():
            raise ValueError("exchange repository paths must be absolute (own_exchange_dir)")
        if not wq.is_absolute():
            raise ValueError("exchange repository paths must be absolute (wq_exchange_dir)")
        if _nested(path_key(own), path_key(wq)):
            raise ValueError("OWN and WQ exchange repositories must be separate directories")
        # Junctions and symlinks: the resolved repositories must be disjoint as well.
        if _nested(path_key(own.resolve(strict=False)), path_key(wq.resolve(strict=False))):
            raise ValueError(
                "OWN and WQ exchange repositories must be separate directories once resolved"
            )
        stores = (
            ("own_artifact_dir", self.own_artifact_dir),
            ("wq_artifact_dir", self.wq_artifact_dir),
        )
        for label, raw in stores:
            if raw is not None and not Path(raw).is_absolute():
                raise ValueError(f"artifact store paths must be absolute ({label})")
        return self


class PeerAcl(_Strict):
    """policies/peer_acl.yaml: solo pilot first, external peers only after a signed charter."""

    schema_version: Literal["1.0"]
    mode: Literal["SOLO_INDEPENDENT_SESSIONS", "MULTI_RESEARCHER"]
    external_peers_charter_signed: _StrictBool
    allowed_solo_nodes: list[_PathId] = Field(min_length=1)
    external_peers: list[_PathId]
    repos: ExchangeRepos

    def is_allowed(self, researcher_id: str) -> bool:
        """Solo nodes always; external peers only in MULTI_RESEARCHER mode with a charter."""
        if researcher_id in self.allowed_solo_nodes:
            return True
        return (
            self.external_peers_charter_signed
            and self.mode == "MULTI_RESEARCHER"
            and researcher_id in self.external_peers
        )

    def exchange_dir(self, namespace: Namespace) -> Path:
        raw = self.repos.own_exchange_dir if namespace == "OWN_DEV" else self.repos.wq_exchange_dir
        return Path(raw).resolve(strict=False)

    def artifact_dir(self, namespace: Namespace) -> Path | None:
        raw = self.repos.own_artifact_dir if namespace == "OWN_DEV" else self.repos.wq_artifact_dir
        return None if raw is None else Path(raw).resolve(strict=False)

    def namespace_of(self, exchange_root: Path) -> Namespace | None:
        """Return the namespace whose registered repository is exactly ``exchange_root``."""
        key = path_key(exchange_root.resolve(strict=False))
        for namespace in NAMESPACES:
            if path_key(self.exchange_dir(namespace)) == key:
                return namespace
        return None


def load_peer_acl(acl_path: Path) -> PeerAcl:
    """Read and validate the peer ACL; any defect raises instead of defaulting."""
    raw: Any = yaml.safe_load(acl_path.read_text(encoding="utf-8"))
    try:
        return PeerAcl.model_validate(raw)
    except ValidationError as exc:
        raise SchemaValidationError(f"invalid peer ACL {acl_path}: {exc}") from exc
