"""Sign and verify locally issued human authorizations for skill transitions."""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.contracts import canonical_json_hash
from core.prompt_compiler import SkillApprovalError
from evaluation.freeze_trust import (
    APPROVER_ID,
    RESERVED_ACTOR_TOKENS,
    SHA256,
    TrustAnchorError,
    TrustAnchors,
    canonical_bytes,
    immutable,
    load_trust_anchors,
    matches,
    object_keys,
    plain,
    utc_time,
    valid_signature,
)

SKILL_AUTH_SCHEMA: Final = "t3_02.skill_authorization/1"
AUTHORIZATION_MAX_AGE: Final = timedelta(hours=24)
APPROVE_FIELDS: Final = frozenset(
    {
        "schema",
        "action",
        "approver_id",
        "signed_at_utc",
        "nonce",
        "proposal_id",
        "affected_skill",
        "baseline_version",
        "baseline_sha256",
        "candidate_version",
        "candidate_sha256",
        "fixture_manifest_digest",
        "fixture_evidence_digest",
        "next_campaign_id",
    }
)
ROLLBACK_FIELDS: Final = frozenset(
    {
        "schema",
        "action",
        "approver_id",
        "signed_at_utc",
        "nonce",
        "affected_skill",
        "rolled_back_proposal_id",
        "from_version",
        "from_sha256",
        "target_version",
        "target_sha256",
        "fixture_evidence_digest",
        "effective_from_campaign",
        "reason",
    }
)
AUTH_GUARD_CODES: Final = frozenset(
    {
        "S_AUTH_SCHEMA",
        "S_AUTH_APPROVER",
        "S_AUTH_SIGNATURE",
        "S_AUTH_BINDING",
        "S_AUTH_REPLAY",
        "S_AUTH_CHRONO",
    }
)
GUARD_CODES: Final[frozenset[str]] = AUTH_GUARD_CODES
_NONCE = re.compile(r"[0-9a-f]{32}")
_ENVELOPE = {"payload", "approver_id", "signature_b64"}
_COMPOUND_ACTOR = re.compile(r"(?:" + "|".join(sorted(RESERVED_ACTOR_TOKENS)) + r")+")


class SkillAuthorizationError(SkillApprovalError):
    def __init__(self, *, code: str, detail: str = "") -> None:
        super().__init__(code=code, detail=detail)


def _load_skill_anchors(path: Path) -> TrustAnchors:
    anchors = load_trust_anchors(path)
    # The shared loader rejects delimited reserved tokens. Also reject an id made
    # entirely of joined reserved tokens, such as schedulerbot.
    if any(
        _COMPOUND_ACTOR.fullmatch(actor.removeprefix("human:")) for actor in anchors.human_approvers
    ):
        raise TrustAnchorError(code="T_ANCHOR_RESERVED_NAME")
    return anchors


@dataclass(frozen=True)
class HumanSkillAuthorization:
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

    @property
    def digest(self) -> str:
        return canonical_json_hash(self.envelope())


def sign_skill_authorization(
    payload: Mapping[str, Any], private_key: Ed25519PrivateKey, approver_id: str
) -> HumanSkillAuthorization:
    signature = base64.b64encode(private_key.sign(canonical_bytes(payload))).decode("ascii")
    return HumanSkillAuthorization(payload, approver_id, signature)


def _as_authorization(value: object) -> HumanSkillAuthorization:
    if isinstance(value, HumanSkillAuthorization):
        return value
    if isinstance(value, dict) and object_keys(value, _ENVELOPE):
        try:
            return HumanSkillAuthorization(
                value["payload"], value["approver_id"], value["signature_b64"]
            )
        except (TypeError, RecursionError) as exc:
            raise SkillAuthorizationError(code="S_AUTH_SCHEMA") from exc
    raise SkillAuthorizationError(code="S_AUTH_SCHEMA")


def verify_skill_authorization(
    auth: object,
    *,
    anchors: TrustAnchors,
    expected: Mapping[str, Any],
    used_nonces: frozenset[str],
    now: datetime,
) -> str:
    return _verify(auth, anchors=anchors, expected=expected, used_nonces=used_nonces, now=now)


def _verify(
    value: object,
    *,
    anchors: TrustAnchors,
    expected: Mapping[str, Any],
    used_nonces: frozenset[str],
    now: datetime,
    earliest: datetime | None = None,
) -> str:
    auth = _as_authorization(value)
    payload = auth.payload
    action = payload.get("action") if isinstance(payload, Mapping) else None
    if action == "APPROVE_PIN":
        fields = APPROVE_FIELDS
    elif action == "ROLLBACK":
        fields = ROLLBACK_FIELDS
    else:
        raise SkillAuthorizationError(code="S_AUTH_SCHEMA")
    if not object_keys(payload, fields) or payload["schema"] != SKILL_AUTH_SCHEMA:
        raise SkillAuthorizationError(code="S_AUTH_SCHEMA")
    for name, item in payload.items():
        if name == "nonce":
            valid = matches(_NONCE, item)
        elif name.endswith(("_sha256", "_digest")):
            valid = matches(SHA256, item)
        else:
            valid = isinstance(item, str) and bool(item.strip())
        if not valid:
            raise SkillAuthorizationError(code="S_AUTH_SCHEMA", detail=name)
    approver = auth.approver_id
    if payload["approver_id"] != approver:
        raise SkillAuthorizationError(code="S_AUTH_SCHEMA", detail="approver_id")
    if (
        not matches(APPROVER_ID, approver)
        or approver not in anchors.human_approvers
        or _COMPOUND_ACTOR.fullmatch(approver.removeprefix("human:"))
    ):
        raise SkillAuthorizationError(code="S_AUTH_APPROVER", detail=approver)
    if not valid_signature(anchors.human_approvers[approver], payload, auth.signature_b64):
        raise SkillAuthorizationError(code="S_AUTH_SIGNATURE")
    binding = {
        name: item
        for name, item in payload.items()
        if name not in {"signed_at_utc", "nonce", "approver_id"}
    }
    if canonical_json_hash(binding) != canonical_json_hash(dict(expected)):
        raise SkillAuthorizationError(code="S_AUTH_BINDING")
    try:
        signed = utc_time(payload["signed_at_utc"])
        if (
            signed > now
            or now - signed > AUTHORIZATION_MAX_AGE
            or (earliest is not None and signed < earliest)
        ):
            raise ValueError("signature timestamp is outside the permitted interval")
    except (TypeError, ValueError) as exc:
        raise SkillAuthorizationError(code="S_AUTH_CHRONO") from exc
    if payload["nonce"] in used_nonces:
        raise SkillAuthorizationError(code="S_AUTH_REPLAY")
    return approver
