"""Research Export records, the peer ACL, and collaboration policy errors (07 §3, §6; UD-02)."""

from __future__ import annotations

import os
import re
from datetime import datetime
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
    "CollaborationPolicyError",
    "CommitRevealError",
    "EvaluationAccounting",
    "EvidencePeriod",
    "EvidenceScope",
    "EvidenceWarning",
    "ExchangeRepos",
    "ExportArtifact",
    "ExportBlockedError",
    "ExportConflictError",
    "ExportEvaluation",
    "ExportHypothesis",
    "ExportProvenance",
    "ExportSharing",
    "Namespace",
    "NamespaceMismatchError",
    "PeerAcl",
    "PeerNotAllowedError",
    "ResearchExport",
    "load_peer_acl",
    "record_key_for",
]

Namespace = Literal["OWN_DEV", "WQ_COMMERCIAL"]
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

# Researcher, run and challenge IDs become path components of the exchange repository.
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


class NamespaceMismatchError(CollaborationPolicyError):
    """An OWN_DEV record met the WQ_COMMERCIAL exchange, or the reverse."""


class PeerNotAllowedError(CollaborationPolicyError):
    """The researcher is not permitted by policies/peer_acl.yaml."""


class ExportConflictError(CollaborationPolicyError):
    """An export would overwrite an existing versioned file or skip its predecessor."""


class CommitRevealError(CollaborationPolicyError):
    """A challenge commitment would be overwritten or does not verify."""


def _path_id(value: str) -> str:
    if value in {".", ".."} or value.endswith("."):
        raise ValueError(f"{value!r} is not a safe path identifier")
    return value


_PathId = Annotated[str, Field(strict=True, pattern=_PATH_ID), AfterValidator(_path_id)]
_NonBlank = Annotated[str, Field(strict=True, pattern=r"\S")]
_Sha256 = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]
_NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]


def _date(value: str) -> str:
    if not _DATE.fullmatch(value):
        raise ValueError(f"{value!r} must be YYYY-MM-DD or a UTC timestamp ending in Z")
    datetime.fromisoformat(value)
    return value


_Date = Annotated[str, Field(strict=True), AfterValidator(_date)]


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
        if datetime.fromisoformat(self.start).date() > datetime.fromisoformat(self.end).date():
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
    code_hash: _NonBlank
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
    metrics_ref: str | None = None
    trials_ref: str | None = None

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
    window_exposed_before_evaluation: bool | Literal["UNKNOWN"]
    search_trials_total: _NonNegativeInt | Literal["UNKNOWN"]
    evaluation_count: _NonNegativeInt
    evaluation_policy_version: _NonBlank
    cohort_id: str | None
    evidence_scope: EvidenceScope
    evidence_class: EvidenceClass
    parent_ids: list[_NonBlank]
    peer_records_referenced: list[_NonBlank]
    peer_evaluation_info_used: list[_NonBlank]
    selection_bias_adjustment: Literal["DSR", "PBO", "multiple_testing", "NONE_WITH_LIMITATION"]
    statistical_limitations: list[_NonBlank]
    evidence_warnings: list[EvidenceWarning]


class ExportArtifact(_Strict):
    kind: _NonBlank
    object_id: _NonBlank
    sha256: _Sha256
    bytes: _NonNegativeInt


class ExportSharing(_Strict):
    classification: Literal["OWN_DEVELOPMENT", "WQ_COMMERCIAL"]
    eligible_for_peer_import: bool


class ResearchExport(_Strict):
    """07 §3 Research Export with the UD-02 ``evaluation_accounting`` block."""

    schema_version: Literal["1.0"] = "1.0"
    researcher_id: _PathId
    run_id: _PathId
    version: Annotated[int, Field(strict=True, ge=1)] = 1
    supersedes: str | None = None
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
        if self.evaluation is None:
            if accounting.evaluation_count != 0:
                raise ValueError("a record without evaluation must report evaluation_count 0")
            if accounting.evidence_class is not EvidenceClass.NOT_EVALUATED:
                raise ValueError("a record without evaluation must be NOT_EVALUATED")
        elif accounting.evaluation_count < 1:
            raise ValueError("an evaluated record must report evaluation_count >= 1")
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


class ExchangeRepos(_Strict):
    own_exchange_dir: _NonBlank
    wq_exchange_dir: _NonBlank

    @model_validator(mode="after")
    def separate_repos(self) -> Self:
        own, wq = Path(self.own_exchange_dir), Path(self.wq_exchange_dir)
        if not (own.is_absolute() and wq.is_absolute()):
            raise ValueError("exchange repository paths must be absolute")
        own_key, wq_key = _path_key(own), _path_key(wq)
        if (
            own_key == wq_key
            or own_key.startswith(wq_key + os.sep)
            or wq_key.startswith(own_key + os.sep)
        ):
            raise ValueError("OWN and WQ exchange repositories must be separate directories")
        return self


def _path_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


class PeerAcl(_Strict):
    """policies/peer_acl.yaml: solo pilot first, external peers only after a signed charter."""

    schema_version: Literal["1.0"]
    mode: Literal["SOLO_INDEPENDENT_SESSIONS", "MULTI_RESEARCHER"]
    external_peers_charter_signed: bool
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

    def namespace_of(self, exchange_root: Path) -> Namespace | None:
        """Return the namespace whose registered repository is exactly ``exchange_root``."""
        key = _path_key(exchange_root.resolve(strict=False))
        namespaces: tuple[Namespace, ...] = ("OWN_DEV", "WQ_COMMERCIAL")
        for namespace in namespaces:
            if _path_key(self.exchange_dir(namespace)) == key:
                return namespace
        return None


def load_peer_acl(acl_path: Path) -> PeerAcl:
    """Read and validate the peer ACL; any defect raises instead of defaulting."""
    raw: Any = yaml.safe_load(acl_path.read_text(encoding="utf-8"))
    try:
        return PeerAcl.model_validate(raw)
    except ValidationError as exc:
        raise SchemaValidationError(f"invalid peer ACL {acl_path}: {exc}") from exc
