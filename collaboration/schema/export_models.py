"""Research Export records, the peer ACL, and collaboration policy errors (07 §3, §6; UD-02)."""

from __future__ import annotations

import html
import json
import math
import os
import re
import stat
import sys
import unicodedata
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, time
from itertools import combinations
from pathlib import Path, PurePath
from typing import Annotated, Any, Final, Literal, Self, TypeVar
from urllib.parse import unquote

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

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
    "PersonalDataError",
    "QuarantinePathError",
    "ResearchExport",
    "RestrictedContentError",
    "SecretDetectedError",
    "load_peer_acl",
    "loads_strict",
    "path_key",
    "period_bound",
    "record_key_for",
    "scan_content",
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
_IS_WINDOWS: Final = sys.platform == "win32"
_lstat = os.lstat
_MAX_PATH_CHARS: Final = 259
_MAX_DECODE_ROUNDS: Final = 4
_MAX_JSON_DEPTH: Final = 64

_COMPACT_NEEDLES: Final = {
    "RESTRICTED": ("zoneb", "sealed", "unseal", "unreleased", "vault", "prospective", "restricted"),
    "SECRET": (
        "password",
        "passwd",
        "passphrase",
        "secret",
        "credential",
        "fernet",
        "cookie",
        "apikey",
        "privatekey",
        "accesstoken",
        "refreshtoken",
        "idtoken",
        "authtoken",
        "sessiontoken",
        "apitoken",
        "bearertoken",
    ),
    "PERSONAL": (
        "email",
        "contact",
        "phone",
        "fullname",
        "firstname",
        "lastname",
        "dateofbirth",
        "birthdate",
        "nationalid",
        "passport",
        "socialsecurity",
        "homeaddress",
        "liveaccount",
        "brokeraccount",
        "accountnumber",
        "accountholder",
    ),
}
_LOWERED_PATTERNS: Final = (
    (
        "SECRET:assignment",
        re.compile(r"(^|[^a-z0-9])[a-z0-9_.-]*(token|key|secret|pass|pwd|auth|session)\s*[:=]"),
    ),
    ("SECRET:bearer", re.compile(r"bearer\s+[a-z0-9._~+/=-]{8,}")),
    ("SECRET:aws_access_key", re.compile(r"\bakia[0-9a-z]{16}\b")),
    ("SECRET:api_token", re.compile(r"\bsk-[a-z0-9_-]{20,}")),
    ("PERSONAL:email_address", re.compile(r"[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+")),
    ("PERSONAL:national_id_number", re.compile(r"\b[0-9]{6}-[1-4][0-9]{6}\b")),
)


class CollaborationPolicyError(PolicyViolationError):
    """A collaboration export, import or challenge step violated policy."""


class ExportBlockedError(CollaborationPolicyError):
    """A record may not leave the local ledger (secret, sealed data, or unregistered repo)."""


class RestrictedContentError(ExportBlockedError):
    """Evaluation content outside a shareable scope, stage or reference (04 §4)."""


class SecretDetectedError(ExportBlockedError):
    """The exchange record contains a secret marker."""


class PersonalDataError(ExportBlockedError):
    """The exchange record contains a personal data marker."""


class ExchangePathError(ExportBlockedError):
    """A write path leaves its registered exchange, or passes a symlink or junction."""


class QuarantinePathError(CollaborationPolicyError):
    """The quarantine destination cannot safely receive an exclusive copy."""


class InvalidRootPathError(ValueError):
    """A configured root does not have a plain drive-letter anchor."""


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


_CONTENT_REJECTIONS: Final = (
    ("RESTRICTED", "RESTRICTED_CONTENT", RestrictedContentError),
    ("SECRET", "SECRET_DETECTED", SecretDetectedError),
    ("PERSONAL", "PERSONAL_DATA_DETECTED", PersonalDataError),
)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def scan_content(value: Any) -> list[str]:
    """Return every distinct normalized marker in the wire keys and string values."""
    found: set[str] = set()
    for text in _strings(value):
        current = unicodedata.normalize("NFKC", text)
        for _ in range(_MAX_DECODE_ROUNDS):
            decoded = html.unescape(unquote(current))
            if decoded == current:
                break
            current = decoded
        else:
            found.add("RESTRICTED:encoding_obfuscation")
        visible = "".join(ch for ch in current if unicodedata.category(ch) != "Cf")
        lowered = unicodedata.normalize("NFKC", visible).replace("\\", "/").casefold()
        compact = re.sub(r"[\W_]+", "", lowered)
        for category, needles in _COMPACT_NEEDLES.items():
            found.update(f"{category}:{needle}" for needle in needles if needle in compact)
        found.update(marker for marker, pattern in _LOWERED_PATTERNS if pattern.search(lowered))
    return sorted(found)


def content_rejection(markers: list[str]) -> tuple[str, type[ExportBlockedError]] | None:
    categories = {marker.partition(":")[0] for marker in markers}
    for category, reason, error in _CONTENT_REJECTIONS:
        if category in categories:
            return reason, error
    return None


class StrictJSONError(ValueError):
    """Invalid exchange JSON with a stable quarantine reason."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    members: dict[str, Any] = {}
    for key, value in pairs:
        if key in members:
            raise StrictJSONError("DUPLICATE_KEY", f"object member {key!r} appears more than once")
        members[key] = value
    return members


def _reject_constant(text: str) -> float:
    raise StrictJSONError("NONFINITE_NUMBER", f"{text} is not a finite number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        _reject_constant(text)
    return value


def _check_json_tree(value: Any) -> None:
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        texts: Iterable[str]
        if isinstance(item, (dict, list)) and depth >= _MAX_JSON_DEPTH:
            raise StrictJSONError("NESTING_TOO_DEEP", f"nesting exceeds {_MAX_JSON_DEPTH} levels")
        if isinstance(item, dict):
            pending.extend((child, depth + 1) for child in item.values())
            texts = item.keys()
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
            texts = ()
        elif isinstance(item, str):
            texts = (item,)
        else:
            texts = ()
        for text in texts:
            try:
                text.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise StrictJSONError("INVALID_UNICODE", f"invalid Unicode: {exc}") from exc


def loads_strict(data: bytes) -> Any:
    try:
        result = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_members,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except StrictJSONError:
        raise
    except RecursionError as exc:
        raise StrictJSONError("NESTING_TOO_DEEP", "nesting exceeds the parser limit") from exc
    except ValueError as exc:
        raise StrictJSONError("INVALID_JSON", str(exc)) from exc
    _check_json_tree(result)
    return result


def _path_id(value: str) -> str:
    if value in {".", ".."} or value.endswith("."):
        raise ValueError(f"{value!r} is not a safe path identifier")
    return value


_PathId = Annotated[str, Field(strict=True, pattern=_PATH_ID), AfterValidator(_path_id)]
_NonBlank = Annotated[str, Field(strict=True, pattern=r"\S")]
_Sha256 = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]
_NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
_StrictBool = Annotated[bool, Field(strict=True)]
_Label = Annotated[str, Field(strict=True, pattern=r"^[a-z0-9][a-z0-9_]{0,63}$")]
_Code = Annotated[str, Field(strict=True, pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]
_Market = Annotated[str, Field(strict=True, pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
_Instrument = Annotated[
    str,
    Field(strict=True, pattern=r"^[A-Z0-9][A-Z0-9_.-]{0,31}$"),
    AfterValidator(_path_id),
]
_BundleRef = Annotated[
    str,
    Field(
        strict=True,
        pattern=r"^[a-z0-9][a-z0-9_-]{0,63}(/[a-z0-9][a-z0-9_-]{0,63}){0,3}\.(json|jsonl|csv|parquet)$",
    ),
]


def _record_key(value: str) -> str:
    if _RECORD_KEY.fullmatch(value) is None:
        raise ValueError(f"peer record reference {value!r} is not a record key")
    return value


def is_record_key(value: str) -> bool:
    return _RECORD_KEY.fullmatch(value) is not None


_RecordKey = Annotated[str, Field(strict=True), AfterValidator(_record_key)]
_ParentRef = _RecordKey | _PathId
StatisticalLimitation = Literal[
    "SINGLE_HISTORICAL_WINDOW",
    "SHORT_SAMPLE",
    "SINGLE_MARKET",
    "SINGLE_INSTRUMENT",
    "LOW_LIQUIDITY_PERIOD",
    "OVERLAPPING_PEER_SAMPLE",
    "MULTIPLE_TESTING_UNADJUSTED",
    "REGIME_DEPENDENT",
    "COST_MODEL_UNCERTAIN",
    "SURVIVORSHIP_UNCHECKED",
    "NETWORK_TRIALS_UNKNOWN",
]
_Item = TypeVar("_Item")


def _unique_list[Item](values: list[Item]) -> list[Item]:
    keys = [item.model_dump_json() if isinstance(item, BaseModel) else item for item in values]
    if len(keys) != len(set(keys)):
        raise ValueError("list contains duplicate items")
    return values


_UniqueList = Annotated[list[_Item], AfterValidator(_unique_list)]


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


def record_key_for(namespace: str, researcher_id: str, run_id: str, version: int) -> str:
    """Import idempotency key: namespace + researcher + run + version (07 §3)."""
    return f"{namespace}:{researcher_id}:{run_id}:v{version}"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False, strict=True)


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
    markets: _UniqueList[_Market] = Field(min_length=1)
    instruments: _UniqueList[_Instrument] = Field(min_length=1)
    period: EvidencePeriod


class ExportHypothesis(_Strict):
    id: _PathId
    family: _Label
    mechanism: _Label
    inputs: _UniqueList[_Label]
    expected_direction: _Label
    horizon: _Label
    falsification: _Label
    spec_hash: _Sha256 | None = None


class ExportProvenance(_Strict):
    parents: _UniqueList[_ParentRef]
    code_hash: _Sha256
    data_manifest_id: _PathId
    policy_version: _PathId
    model_manifest_id: _PathId
    skill_version: _PathId
    context_snapshot_id: _PathId
    exposure_ids: _UniqueList[_PathId]


class ExportEvaluation(_Strict):
    scope: _Code
    stage: _NonNegativeInt
    execution_status: Annotated[
        ExecutionStatus, BeforeValidator(lambda value: ExecutionStatus(value))
    ]
    evidence_status: (
        Annotated[EvidenceStatus, BeforeValidator(lambda value: EvidenceStatus(value))] | None
    )
    decision: (
        Annotated[VerdictDecision, BeforeValidator(lambda value: VerdictDecision(value))] | None
    )
    failure_tags: _UniqueList[_Code]
    metrics_ref: _BundleRef | None = None
    trials_ref: _BundleRef | None = None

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
    hypothesis_root_id: _PathId
    strategy_lineage: _UniqueList[_PathId]
    dataset_manifest_id: _PathId
    periods_used: EvidencePeriod
    windows: dict[Literal["development", "is", "oos", "evaluation"], EvidencePeriod] = Field(
        min_length=1
    )
    window_exposed_before_evaluation: _StrictBool | Literal["UNKNOWN"]
    search_trials_total: _NonNegativeInt | Literal["UNKNOWN"]
    evaluation_count: _NonNegativeInt
    evaluation_policy_version: _PathId
    cohort_id: _PathId | None
    evidence_scope: EvidenceScope
    evidence_class: Annotated[EvidenceClass, BeforeValidator(lambda value: EvidenceClass(value))]
    parent_ids: _UniqueList[_ParentRef]
    peer_records_referenced: _UniqueList[_RecordKey]
    peer_evaluation_info_used: _UniqueList[_RecordKey]
    selection_bias_adjustment: Literal["DSR", "PBO", "multiple_testing", "NONE_WITH_LIMITATION"]
    statistical_limitations: _UniqueList[StatisticalLimitation]
    evidence_warnings: _UniqueList[EvidenceWarning]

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
    kind: _Label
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
    supersedes: _RecordKey | None = None
    namespace: Namespace
    campaign_id: _PathId
    hypothesis: ExportHypothesis
    provenance: ExportProvenance
    evaluation: ExportEvaluation | None
    evaluation_accounting: EvaluationAccounting
    artifacts: _UniqueList[ExportArtifact]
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
        references = (
            *self.provenance.parents,
            *accounting.parent_ids,
            *accounting.peer_records_referenced,
            *accounting.peer_evaluation_info_used,
        )
        for reference in references:
            if (match := _RECORD_KEY.fullmatch(reference)) and match.group(1) != self.namespace:
                raise ValueError(
                    f"peer record reference {reference!r} crosses out of namespace {self.namespace}"
                )
        return self


def path_key(path: Path) -> str:
    """Case- and separator-normalized key of a path, for containment comparisons."""
    return os.path.normcase(os.path.normpath(str(path)))


def _parts(path: Path) -> tuple[str, ...]:
    return PurePath(path_key(path)).parts


def _contains(root: tuple[str, ...], path: tuple[str, ...]) -> bool:
    return path[: len(root)] == root


def _root_identities(path: Path) -> dict[tuple[int, int], list[tuple[str, ...]]]:
    """Map each existing ancestor's identity to the remaining components of the root."""
    normalized = Path(os.path.normpath(path))
    parts = _parts(normalized)
    identities: dict[tuple[int, int], list[tuple[str, ...]]] = {}
    for ancestor in (normalized, *normalized.parents):
        try:
            info = os.stat(ancestor)
        except FileNotFoundError:
            # Configured roots need not exist yet. An existing ancestor can still alias.
            continue
        except OSError as exc:
            raise ValueError(f"cannot check filesystem identity of {ancestor}: {exc}") from exc
        suffix = parts[len(ancestor.parts) :]
        identities.setdefault((info.st_dev, info.st_ino), []).append(suffix)
    return identities


def roots_disjoint(roots: Iterable[Path]) -> None:
    configured = tuple(roots)
    if any(re.fullmatch(r"[A-Za-z]:\\", path.anchor) is None for path in configured):
        raise InvalidRootPathError(
            "exchange repository, artifact store and quarantine paths must be absolute "
            "with a plain drive-letter anchor"
        )
    for resolved in (False, True):
        try:
            parts = [
                _parts(path.resolve(strict=False) if resolved else path) for path in configured
            ]
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"cannot resolve collaboration roots: {exc}") from exc
        for first, second in combinations(parts, 2):
            if _contains(first, second) or _contains(second, first):
                qualifier = " once resolved" if resolved else ""
                raise ValueError(
                    "exchange repositories, artifact stores and quarantine must be separate "
                    f"directories{qualifier}: {PurePath(*first)} and {PurePath(*second)}"
                )

    identified = [(path, _root_identities(path)) for path in configured]
    for (first_path, first_ids), (second_path, second_ids) in combinations(identified, 2):
        # Sharing a parent is fine when the paths diverge below it.
        if any(
            _contains(left, right) or _contains(right, left)
            for identity in first_ids.keys() & second_ids.keys()
            for left in first_ids[identity]
            for right in second_ids[identity]
        ):
            raise ValueError(
                "exchange repositories, artifact stores and quarantine must be separate "
                f"directories by filesystem identity: {first_path} and {second_path}"
            )


def redirect_kind(path: Path) -> str | None:
    try:
        info = _lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return "symlink"
    if _IS_WINDOWS and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "reparse_point"
    return None


def assert_no_redirect(root: Path, target: Path) -> None:
    current = root
    for part in ("", *target.relative_to(root).parts):
        current = current / part
        if (kind := redirect_kind(current)) is not None:
            raise ExchangePathError(f"{current} is a symlink or junction ({kind})")


def check_path_length(path: Path) -> None:
    if len(str(path)) > _MAX_PATH_CHARS:
        raise ExchangePathError(f"{path} exceeds the {_MAX_PATH_CHARS}-character path limit")


def check_root_path(root: Path, target: Path) -> None:
    """Verify lexical and resolved containment without discarding redirect components."""
    lexical_root = root.absolute()
    lexical_target = target.absolute()
    if not _contains(_parts(lexical_root), _parts(lexical_target)):
        raise ExchangePathError(f"{target} is not inside the registered root {root}")
    if not lexical_target.is_relative_to(lexical_root):
        raise ExchangePathError(f"{target} is not inside the registered root {root}")
    try:
        assert_no_redirect(lexical_root, lexical_target)
        if not _contains(_parts(root.resolve(strict=False)), _parts(target.resolve(strict=False))):
            raise ExchangePathError(f"{target} resolves outside the registered root {root}")
    except (OSError, RuntimeError) as exc:
        raise ExchangePathError(f"cannot check path {target}: {exc}") from exc


def check_root_set_at_use(acl: PeerAcl, quarantine: Path | None = None) -> None:
    roots = acl.repos.roots()
    if quarantine is not None:
        roots += (quarantine,)
    try:
        roots_disjoint(roots)
    except ValueError as exc:
        raise ExchangePathError(str(exc)) from exc


class ExchangeRepos(_Strict):
    own_exchange_dir: _NonBlank
    wq_exchange_dir: _NonBlank
    # Optional trusted artifact stores (07 §5 ``<namespace>/artifacts``); without one, records
    # that reference artifacts cannot be verified and are refused.
    own_artifact_dir: _NonBlank | None = None
    wq_artifact_dir: _NonBlank | None = None

    def roots(self) -> tuple[Path, ...]:
        return tuple(
            Path(raw)
            for raw in (
                self.own_exchange_dir,
                self.wq_exchange_dir,
                self.own_artifact_dir,
                self.wq_artifact_dir,
            )
            if raw is not None
        )

    @model_validator(mode="after")
    def separate_repos(self) -> Self:
        roots_disjoint(self.roots())
        return self


class PeerAcl(_Strict):
    """policies/peer_acl.yaml: solo pilot first, external peers only after a signed charter."""

    schema_version: Literal["1.0"]
    mode: Literal["SOLO_INDEPENDENT_SESSIONS", "MULTI_RESEARCHER"]
    external_peers_charter_signed: _StrictBool
    allowed_solo_nodes: _UniqueList[_PathId] = Field(min_length=1)
    external_peers: _UniqueList[_PathId]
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
        return Path(raw)

    def artifact_dir(self, namespace: Namespace) -> Path | None:
        raw = self.repos.own_artifact_dir if namespace == "OWN_DEV" else self.repos.wq_artifact_dir
        return None if raw is None else Path(raw)

    def namespace_of(self, exchange_root: Path) -> Namespace | None:
        """Return the namespace whose registered repository is exactly ``exchange_root``."""
        key = path_key(exchange_root)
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
