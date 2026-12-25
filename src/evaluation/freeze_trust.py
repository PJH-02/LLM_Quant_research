"""Canonical, zone-neutral authorization and handoff verification."""

from __future__ import annotations

import base64
import binascii
import hashlib
import math
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal

import yaml
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from yaml.nodes import MappingNode

from core.contracts import (
    EvidenceClass,
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    canonical_json,
)
from core.exceptions import PolicyViolationError

HANDOFF_SCHEMA: Final = "t2_03.freeze_handoff/1"
HANDOFF_RECIPIENT: Final = "zone_a.own_freeze_workflow"
HANDOFF_PURPOSE: Final = "OWN_T2_03_OOS_FINALIZE"
HANDOFF_EVENT_TYPE: Final = "ZONE_B_FREEZE_HANDOFF_ISSUED"
AUTHORIZATION_SCHEMA: Final = "t2_03.freeze_authorization/1"
APPROVER_ID: Final = re.compile(r"human:[a-z0-9][a-z0-9._-]{1,62}")
IDENTIFIER: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
SHA256: Final = re.compile(r"[0-9a-f]{64}")
RESERVED_ACTOR_TOKENS: Final = frozenset(
    {
        "llm",
        "ai",
        "agent",
        "worker",
        "bot",
        "automation",
        "orchestrator",
        "scheduler",
        "system",
        "claude",
        "codex",
        "agy",
        "antigravity",
        "gemini",
        "gpt",
        "opus",
        "sonnet",
        "haiku",
        "fable",
        "luna",
        "sol",
        "neon",
        "hydrogen",
        "astra",
        "zone",
        "own",
    }
)
REASON_CODES: Final = frozenset(
    {
        "ECONOMIC_THRESHOLD_NOT_MET",
        "INSUFFICIENT_EVIDENCE",
        "NOT_SELECTED_BY_FROZEN_RULE",
        "NON_ISOLATED_EXECUTION",
        "LOOKAHEAD",
        "EXPOSURE_UNVERIFIED",
        "EVIDENCE_NOT_EVALUATED",
        "EXECUTION_NOT_VALID",
        "DECISION_NOT_ADVANCE",
    }
)
CARD_FIELDS: Final = (
    "card_id",
    "version",
    "root_id",
    "parents",
    "campaign_id",
    "cycle_id",
    "slot",
    "sample_id",
    "model_manifest_id",
    "context_snapshot_id",
    "silo",
    "spec_hash",
)
AUTH_FIELDS: Final = frozenset(
    {
        "schema",
        "approver_id",
        "signed_at_utc",
        "nonce",
        "card",
        "card_identity_digest",
        "bundle_digest",
        "snapshot_digest",
        "code_hash",
        "spec_hash",
        "cohort_id",
        "cohort_policy_sha256",
        "release_policy_sha256",
        "is_evidence",
        "pending_event_id",
    }
)
CHRONOLOGY_FIELDS: Final = frozenset(
    {
        "frozen_at_utc",
        "registered_at_utc",
        "evaluated_at_utc",
        "window_start_utc",
        "window_end_utc",
    }
)
_HANDOFF_DIGESTS: Final = frozenset(
    {
        "bundle_digest",
        "authorization_digest",
        "card_identity_digest",
        "cohort_policy_sha256",
        "release_policy_sha256",
        "released_sha256",
        "zone_b_commitment",
    }
)
_HANDOFF_FIELDS: Final = _HANDOFF_DIGESTS | {
    "schema",
    "recipient",
    "purpose",
    "issued_at_utc",
    "card_id",
    "card_version",
    "cohort_id",
    "chronology",
    "stage",
    "execution_status",
    "evidence_status",
    "decision",
    "reason_codes",
    "evidence_class",
    "effective_disposition",
    "released_projection",
}
_DECISIONS: Final = frozenset({"ADVANCE", "REJECT", "DEFER"})
_PROJECTION_FIELDS: Final = frozenset(
    {
        "cohort_id",
        "candidate_id",
        "decision",
        "evidence_class",
        "released_at_utc",
        "metrics_summary",
    }
)
PROJECTION_METRICS: Final = frozenset({"trade_count", "max_drawdown", "net_sharpe", "net_calmar"})

GUARD_CODES: Final[frozenset[str]] = frozenset(
    {
        "T_ANCHOR_SCHEMA",
        "T_ANCHOR_DUPLICATE",
        "T_ANCHOR_RESERVED_NAME",
        "T_ANCHOR_KEY_ID",
        "A_HANDOFF_SCHEMA",
        "A_HANDOFF_SIGNATURE",
        "A_HANDOFF_RECIPIENT",
        "A_HANDOFF_PROJECTION",
        "A_HANDOFF_DOMAIN",
        "A_HANDOFF_DISPOSITION",
    }
)

Clock = Callable[[], datetime]


def system_clock() -> datetime:
    return datetime.now(UTC)


def stamp(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("A timezone-aware clock is required")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def utc_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise TypeError("A UTC timestamp is required")
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() != timedelta(0):
        raise ValueError("A UTC timestamp is required")
    return moment.astimezone(UTC)


def immutable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: immutable(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(immutable(item) for item in value)
    if type(value) in (str, int, float, bool, type(None)):
        return value
    raise TypeError("Expected JSON data")


def plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def canonical_bytes(payload: Mapping[str, Any]) -> bytes:
    return canonical_json(plain(payload)).encode("utf-8")


def object_keys(value: object, keys: set[str] | frozenset[str]) -> bool:
    return isinstance(value, Mapping) and set(value) == keys


def finite_number(value: object) -> bool:
    """A non-bool int or float that is finite as a float (oversized ints are not)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


class TrustAnchorError(PolicyViolationError):
    def __init__(self, *, code: str) -> None:
        super().__init__(code)
        self.code = code


class HandoffInvalidError(PolicyViolationError):
    def __init__(self, *, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class TrustAnchors:
    zone_b_handoff_keys: Mapping[str, Ed25519PublicKey]
    human_approvers: Mapping[str, Ed25519PublicKey]
    source: Path | None = None  # the file the keys were read from


class _UniqueKeysLoader(yaml.SafeLoader):
    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Any, Any]:
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        if len(set(keys)) != len(keys):
            raise TrustAnchorError(code="T_ANCHOR_DUPLICATE")
        return super().construct_mapping(node, deep=deep)


def public_key_b64(key: Ed25519PublicKey) -> str:
    return base64.b64encode(key.public_bytes_raw()).decode("ascii")


def handoff_key_id(key: Ed25519PublicKey) -> str:
    return "zbh-" + hashlib.sha256(key.public_bytes_raw()).hexdigest()[:16]


def _decode(value: str) -> bytes:
    raw = base64.b64decode(value, validate=True)
    if base64.b64encode(raw).decode("ascii") != value:
        raise ValueError("Noncanonical base64")
    return raw


def _read_anchor_data(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024:
            raise ValueError("Trust anchor size limit exceeded")
        data = yaml.load(raw.decode("utf-8"), Loader=_UniqueKeysLoader)
        if (
            not object_keys(data, {"schema_version", "zone_b_handoff_keys", "human_approvers"})
            or data["schema_version"] != "1.0"
            or not isinstance(data["zone_b_handoff_keys"], list)
            or not isinstance(data["human_approvers"], list)
        ):
            raise ValueError("Invalid trust anchor schema")
        return data  # type: ignore[no-any-return]
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise TrustAnchorError(code="T_ANCHOR_SCHEMA") from exc


def _anchor_key(row: Any, fields: set[str]) -> Ed25519PublicKey:
    try:
        if not object_keys(row, fields) or not all(isinstance(item, str) for item in row.values()):
            raise ValueError("Invalid anchor fields")
        return Ed25519PublicKey.from_public_bytes(_decode(row["public_key_b64"]))
    except ValueError as exc:
        raise TrustAnchorError(code="T_ANCHOR_SCHEMA") from exc


def _reserved(value: str) -> bool:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return normalized.startswith("zone_b.") or bool(
        RESERVED_ACTOR_TOKENS.intersection(re.split(r"[^0-9a-z]+", normalized))
    )


def load_trust_anchors(path: Path) -> TrustAnchors:
    data = _read_anchor_data(path)
    handoff_keys: dict[str, Ed25519PublicKey] = {}
    human_keys: dict[str, Ed25519PublicKey] = {}
    seen: set[bytes] = set()

    def add(keys: dict[str, Ed25519PublicKey], identifier: str, key: Ed25519PublicKey) -> None:
        raw = key.public_bytes_raw()
        if identifier in keys or raw in seen:
            raise TrustAnchorError(code="T_ANCHOR_DUPLICATE")
        keys[identifier] = key
        seen.add(raw)

    for row in data["zone_b_handoff_keys"]:
        key = _anchor_key(row, {"key_id", "public_key_b64"})
        if row["key_id"] != handoff_key_id(key):
            raise TrustAnchorError(code="T_ANCHOR_KEY_ID")
        add(handoff_keys, row["key_id"], key)
    for row in data["human_approvers"]:
        key = _anchor_key(row, {"approver_id", "display_name", "public_key_b64"})
        identifier, name = row["approver_id"], row["display_name"]
        if not matches(APPROVER_ID, identifier) or not name.strip():
            raise TrustAnchorError(code="T_ANCHOR_SCHEMA")
        if _reserved(identifier.removeprefix("human:")) or _reserved(name):
            raise TrustAnchorError(code="T_ANCHOR_RESERVED_NAME")
        add(human_keys, identifier, key)
    return TrustAnchors(
        MappingProxyType(handoff_keys), MappingProxyType(human_keys), path.resolve()
    )


@dataclass(frozen=True)
class HumanFreezeAuthorization:
    payload: Mapping[str, Any]
    approver_id: str
    signature_b64: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", immutable(self.payload))

    def envelope(self) -> dict[str, Any]:
        return {
            "payload": plain(self.payload),
            "approver_id": self.approver_id,
            "signature_b64": self.signature_b64,
        }


@dataclass(frozen=True)
class VerifiedHandoff:
    payload: Mapping[str, Any]
    key_id: str
    signature_b64: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", immutable(self.payload))

    def envelope(self) -> dict[str, Any]:
        return {
            "payload": plain(self.payload),
            "key_id": self.key_id,
            "signature_b64": self.signature_b64,
        }


def _sign(payload: Mapping[str, Any], key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.sign(canonical_bytes(payload))).decode("ascii")


def valid_signature(public: Ed25519PublicKey, payload: Mapping[str, Any], signature: str) -> bool:
    try:
        public.verify(_decode(signature), canonical_bytes(payload))
    except (InvalidSignature, binascii.Error, TypeError, ValueError, RecursionError):
        return False
    return True


def sign_freeze_authorization(
    payload: Mapping[str, Any], private_key: Ed25519PrivateKey, approver_id: str
) -> HumanFreezeAuthorization:
    return HumanFreezeAuthorization(payload, approver_id, _sign(payload, private_key))


def authorization_is_bound(auth: HumanFreezeAuthorization) -> bool:
    payload = auth.payload
    return (
        object_keys(payload, AUTH_FIELDS)
        and payload["schema"] == AUTHORIZATION_SCHEMA
        and payload["approver_id"] == auth.approver_id
        and matches(re.compile(r"[0-9a-f]{32}"), payload["nonce"])
        and object_keys(payload["card"], set(CARD_FIELDS))
        and isinstance(payload["is_evidence"], Mapping)
        and all(
            matches(SHA256, payload[field])
            for field in (
                "card_identity_digest",
                "bundle_digest",
                "snapshot_digest",
                "code_hash",
                "spec_hash",
                "cohort_policy_sha256",
                "release_policy_sha256",
            )
        )
    )


def sign_handoff(payload: Mapping[str, Any], key: Ed25519PrivateKey) -> dict[str, Any]:
    return {
        "payload": plain(payload),
        "key_id": handoff_key_id(key.public_key()),
        "signature_b64": _sign(payload, key),
    }


def effective_disposition(
    *,
    execution_status: str,
    evidence_class: str,
    decision: str | None,
    evidence_status: str | None,
    reason_codes: list[str] | tuple[str, ...],
) -> tuple[OwnLifecycleState, str | list[str] | None]:
    if execution_status == "INVALID":
        return OwnLifecycleState.INVALID, "EXECUTION_NOT_VALID"
    if execution_status == "BLOCKED":
        return OwnLifecycleState.BLOCKED_EXECUTION, "EXECUTION_NOT_VALID"
    if evidence_class == "NOT_EVALUATED":
        return OwnLifecycleState.REJECTED, "EVIDENCE_NOT_EVALUATED"
    if decision == "ADVANCE" and evidence_status == "SUPPORTED_IN_SCOPE":
        return OwnLifecycleState.LIVE_PILOT_READY, None
    return OwnLifecycleState.REJECTED, list(reason_codes) or "DECISION_NOT_ADVANCE"


EVIDENCE_GRADES: Final[dict[str, Literal["H", "P"]]] = {
    "HISTORICAL_PASS": "H",
    "INDEPENDENT_OOS": "P",
}


def evidence_grade(evidence_class: str) -> Literal["H", "P"]:
    """Report grade of a usable OOS evidence class: ``H`` historical, ``P`` prospective.

    The grade is a label only; ``effective_disposition`` stays the sole lifecycle mapping
    (UD-03). ``NOT_EVALUATED`` and unknown classes carry no grade.
    """
    grade = EVIDENCE_GRADES.get(evidence_class) if isinstance(evidence_class, str) else None
    if grade is None:
        raise ValueError(f"evidence class {evidence_class!r} has no evidence grade")
    return grade


def _same_if_released(projection: Mapping[str, Any], field: str, value: Any) -> bool:
    return field not in projection or projection[field] == value


def _valid_projection(payload: Mapping[str, Any]) -> bool:
    projection = payload["released_projection"]
    if not isinstance(projection, Mapping) or not projection.keys() <= _PROJECTION_FIELDS:
        return False
    if not all(
        _same_if_released(projection, field, payload[key])
        for field, key in (
            ("candidate_id", "card_id"),
            ("cohort_id", "cohort_id"),
            ("decision", "decision"),
            ("evidence_class", "evidence_class"),
        )
    ):
        return False
    if "released_at_utc" in projection:
        utc_time(projection["released_at_utc"])
    metrics = projection.get("metrics_summary", {})
    return (
        isinstance(metrics, Mapping)
        and metrics.keys() <= PROJECTION_METRICS
        and all(
            value is None
            or (
                finite_number(value)
                and (key != "max_drawdown" or value <= 0)
                and (key != "trade_count" or (value >= 0 and float(value).is_integer()))
            )
            for key, value in metrics.items()
        )
    )


def _member(value: object, domain: Any) -> bool:
    return isinstance(value, str) and value in domain


def _valid_domain(payload: Mapping[str, Any]) -> bool:
    try:
        chronology = payload["chronology"]
        if not object_keys(chronology, CHRONOLOGY_FIELDS):
            return False
        for value in chronology.values():
            utc_time(value)
        utc_time(payload["issued_at_utc"])
        reason_codes = payload["reason_codes"]
        return (
            type(payload["stage"]) is int
            and payload["stage"] == 4
            and type(payload["card_version"]) is int
            and payload["card_version"] >= 1
            and matches(IDENTIFIER, payload["card_id"])
            and matches(IDENTIFIER, payload["cohort_id"])
            and all(matches(SHA256, payload[field]) for field in _HANDOFF_DIGESTS)
            and _member(payload["execution_status"], {item.value for item in ExecutionStatus})
            and _member(payload["evidence_class"], {item.value for item in EvidenceClass})
            and (
                payload["evidence_status"] is None
                or _member(payload["evidence_status"], {item.value for item in EvidenceStatus})
            )
            and (payload["decision"] is None or _member(payload["decision"], _DECISIONS))
            and isinstance(reason_codes, (list, tuple))
            and all(_member(code, REASON_CODES) for code in reason_codes)
            and len(set(reason_codes)) == len(reason_codes)
            and _valid_projection(payload)
        )
    except (OverflowError, TypeError, ValueError):
        return False


def verify_freeze_handoff(envelope: object, *, anchors: TrustAnchors) -> VerifiedHandoff:
    if not isinstance(envelope, Mapping) or (
        envelope
        and (
            not object_keys(envelope, {"payload", "key_id", "signature_b64"})
            or not object_keys(envelope.get("payload"), _HANDOFF_FIELDS)
            or envelope["payload"]["schema"] != HANDOFF_SCHEMA
        )
    ):
        raise HandoffInvalidError(code="A_HANDOFF_SCHEMA")
    payload = envelope.get("payload", {})
    key_id, signature = envelope.get("key_id"), envelope.get("signature_b64")
    key = anchors.zone_b_handoff_keys.get(key_id) if isinstance(key_id, str) else None
    if (
        key is None
        or not isinstance(signature, str)
        or not valid_signature(key, payload, signature)
    ):
        raise HandoffInvalidError(code="A_HANDOFF_SIGNATURE")
    if payload["recipient"] != HANDOFF_RECIPIENT or payload["purpose"] != HANDOFF_PURPOSE:
        raise HandoffInvalidError(code="A_HANDOFF_RECIPIENT")
    if not _valid_domain(payload):
        raise HandoffInvalidError(code="A_HANDOFF_DOMAIN")
    if (
        hashlib.sha256(canonical_bytes(payload["released_projection"])).hexdigest()
        != payload["released_sha256"]
    ):
        raise HandoffInvalidError(code="A_HANDOFF_PROJECTION")
    state, _ = effective_disposition(
        execution_status=payload["execution_status"],
        evidence_class=payload["evidence_class"],
        decision=payload["decision"],
        evidence_status=payload["evidence_status"],
        reason_codes=payload["reason_codes"],
    )
    if payload["effective_disposition"] != state.value:
        raise HandoffInvalidError(code="A_HANDOFF_DISPOSITION")
    return VerifiedHandoff(payload, str(key_id), signature)
