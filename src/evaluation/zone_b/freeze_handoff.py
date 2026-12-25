"""Issue the signed release inside the trusted Zone B controller."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import yaml
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError
from core.file_lock import exclusive_file_lock
from core.schemas import CohortContract, VerdictRecord
from core.zones import ZonePaths, assert_zone_boundary
from evaluation.freeze_trust import (
    HANDOFF_EVENT_TYPE,
    HANDOFF_PURPOSE,
    HANDOFF_RECIPIENT,
    HANDOFF_SCHEMA,
    PROJECTION_METRICS,
    REASON_CODES,
    Clock,
    HandoffInvalidError,
    HumanFreezeAuthorization,
    TrustAnchors,
    authorization_is_bound,
    canonical_bytes,
    effective_disposition,
    handoff_key_id,
    load_trust_anchors,
    plain,
    public_key_b64,
    sign_handoff,
    stamp,
    system_clock,
    utc_time,
    valid_signature,
    verify_freeze_handoff,
)
from evaluation.zone_b.release_filter import RELEASE_EVENT_TYPE, ReleaseFilter
from evaluation.zone_b.trusted_judge import (
    OOS_STAGE,
    completion_event,
    find_evaluation_claim,
    recorded_verdict,
)
from evaluation.zone_b.trusted_runner import (
    load_registration,
    require_zone_b_ledger,
    zone_b_event,
)
from registry.ledger import AppendOnlyLedger

__all__ = [
    "GUARD_CODES",
    "HANDOFF_EVENT_TYPE",
    "HANDOFF_PURPOSE",
    "HANDOFF_RECIPIENT",
    "HANDOFF_SCHEMA",
    "HandoffRefusedError",
    "issue_freeze_handoff",
    "provision_handoff_key",
    "require_approved_terms",
]

GUARD_CODES: Final[frozenset[str]] = frozenset(
    {
        "H_AUTH",
        "H_REG",
        "H_CHRONO",
        "H_VERDICT",
        "H_RELEASE",
        "H_CONFLICT",
        "H_KEY",
    }
)
_KEY_FILE: Final = "freeze_handoff_ed25519.pem"
_LOCK_FILE: Final = "freeze_handoff.lock"
_ACTOR: Final = "zone_b.freeze_handoff"


class HandoffRefusedError(PolicyViolationError):
    def __init__(self, *, code: str) -> None:
        super().__init__(code)
        self.code = code


def _key_path(paths: ZonePaths, layout: dict[ZoneId, ZonePaths]) -> Path:
    if paths.zone is not ZoneId.ZONE_B or paths.secrets_dir is None:
        raise ValueError("A Zone B secrets directory is required")
    path = paths.secrets_dir / _KEY_FILE
    assert_zone_boundary(ZoneId.ZONE_B, path, layout)
    if path.resolve().parent != paths.secrets_dir.resolve() or not path.is_relative_to(paths.root):
        raise ValueError("Signing key must stay in the Zone B secrets directory")
    return path


def provision_handoff_key(zone_b_paths: ZonePaths) -> str:
    """Provision a new, non-overwriting key in the Zone B secrets directory."""
    try:
        path = _key_path(zone_b_paths, {ZoneId.ZONE_B: zone_b_paths})
        path.parent.mkdir(parents=True, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        data = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            with exclusive_file_lock(path.with_name(_LOCK_FILE)):
                pass
        except BaseException:
            path.unlink()
            raise
    except (OSError, ValueError):
        raise HandoffRefusedError(code="H_KEY") from None
    return public_key_b64(key.public_key())


def _load_key(path: Path, anchors: TrustAnchors) -> Ed25519PrivateKey:
    with path.open("rb") as stream:
        raw = stream.read(1024)
    key = serialization.load_pem_private_key(raw, password=None)
    if (
        not isinstance(key, Ed25519PrivateKey)
        or handoff_key_id(key.public_key()) not in anchors.zone_b_handoff_keys
    ):
        raise ValueError("A pinned Ed25519 key is required")
    return key


def _approved(
    frozen_record: Mapping[str, Any], anchors: TrustAnchors, candidate_id: str
) -> tuple[HumanFreezeAuthorization, dict[str, Any]]:
    try:
        bundle: dict[str, Any] = plain(frozen_record["bundle"])
        auth = HumanFreezeAuthorization(**frozen_record["authorization"])
        pubkey = anchors.human_approvers[auth.approver_id]
        data = auth.payload
        if not (
            authorization_is_bound(auth)
            and valid_signature(pubkey, data, auth.signature_b64)
            and data["bundle_digest"] == canonical_json_hash(bundle)
            and data["code_hash"] == bundle.get("code_hash")
            and data["spec_hash"] == bundle.get("spec_hash")
            and data["card"]["card_id"] == candidate_id
            and auth.approver_id == bundle.get("approved_by_human")
        ):
            raise ValueError("Invalid human authorization")
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HandoffRefusedError(code="H_AUTH") from None
    return auth, bundle


def _require_terms(
    auth: HumanFreezeAuthorization,
    bundle: Mapping[str, Any],
    cohort: CohortContract,
    *,
    contract_sha256: str,
    code_sha256: str | None,
    approved_by: str,
    release_policy_sha256: str,
) -> None:
    approved = auth.payload
    if (
        approved["cohort_id"] != cohort.cohort_id
        or contract_sha256 != canonical_json_hash(cohort)
        or contract_sha256 != approved["cohort_policy_sha256"]
        or code_sha256 != bundle["code_hash"]
        or approved_by != auth.approver_id
        or release_policy_sha256 != approved["release_policy_sha256"]
    ):
        raise HandoffRefusedError(code="H_REG")


def require_approved_terms(
    *,
    frozen_record: Mapping[str, Any],
    trust_anchors_path: Path,
    cohort: CohortContract,
    candidate_id: str,
    contract_sha256: str,
    code_sha256: str | None,
    approved_by: str,
    release_policy_sha256: str,
) -> None:
    """Refuse registration terms for which ``issue_freeze_handoff`` could never sign."""
    auth, bundle = _approved(frozen_record, load_trust_anchors(trust_anchors_path), candidate_id)
    _require_terms(
        auth,
        bundle,
        cohort,
        contract_sha256=contract_sha256,
        code_sha256=code_sha256,
        approved_by=approved_by,
        release_policy_sha256=release_policy_sha256,
    )


def _prior_release(
    ledger: AppendOnlyLedger, cohort_id: str, candidate_id: str, verdict_id: str
) -> list[tuple[dict[str, Any], str]]:
    found: list[tuple[dict[str, Any], str]] = []
    for row in ledger.query_events(
        filters={"event_type": RELEASE_EVENT_TYPE, "node_id": cohort_id}, limit=100_000
    ):
        payload = json.loads(row["payload_json"])
        if (
            payload.get("recipient") == HANDOFF_RECIPIENT
            and payload.get("purpose") == HANDOFF_PURPOSE
            and payload.get("candidate_id") == candidate_id
            and payload.get("verdict_id") == verdict_id
        ):
            found.append((payload, row["event_id"]))
    return found


def _replay_projection(
    release_row: dict[str, Any],
    verdict: VerdictRecord,
    cohort: CohortContract,
    policy: Mapping[str, Any],
    candidate_id: str,
) -> dict[str, Any]:
    permitted = [key for key in policy["allowed_release_fields"] if key in cohort.release_fields]
    if release_row["fields"] != permitted:
        raise ValueError("Release field list does not match the registered policy")
    verdict_json = verdict.model_dump(mode="json")
    permitted_metrics = set(policy.get("metrics_summary_keys", PROJECTION_METRICS)) & set(
        cohort.statistics
    )
    available = {
        "cohort_id": cohort.cohort_id,
        "candidate_id": candidate_id,
        "decision": verdict_json["decision"],
        "evidence_class": verdict_json["evidence_class"],
        "released_at_utc": release_row["timestamp"],
        "metrics_summary": {
            key: value for key, value in verdict.metrics.items() if key in permitted_metrics
        },
    }
    return {key: available[key] for key in permitted}


def _projection(
    ledger: AppendOnlyLedger,
    paths: ZonePaths,
    layout: dict[ZoneId, ZonePaths],
    cohort: CohortContract,
    candidate_id: str,
    verdict: VerdictRecord,
    *,
    policy_path: Path,
    policy_digest: str,
    now: datetime,
) -> tuple[dict[str, Any], str]:
    """Recover a filter release that committed before its handoff was recorded."""
    try:
        verdict_id = str(verdict.verdict_id)
        raw_policy = policy_path.read_bytes()
        if hashlib.sha256(raw_policy).hexdigest() != policy_digest:
            raise ValueError("Release policy changed")
        policy = yaml.safe_load(raw_policy.decode("utf-8"))
        filter_ = ReleaseFilter(
            policy_path, ledger, zone_b_paths=paths, zone_map=layout, clock=lambda: now
        )
        prior = _prior_release(ledger, cohort.cohort_id, candidate_id, verdict_id)
        if prior:
            projected = _replay_projection(prior[0][0], verdict, cohort, policy, candidate_id)
        else:
            projected = filter_.filter_and_record_release(
                verdict_id=verdict_id,
                recipient=HANDOFF_RECIPIENT,
                purpose=HANDOFF_PURPOSE,
            )
        stored = prior or _prior_release(ledger, cohort.cohort_id, candidate_id, verdict_id)
        if len(stored) != 1:
            raise ValueError("Nonunique release")
        payload, release_id = stored[0]
        if (
            payload["released_sha256"] != canonical_json_hash(projected)
            or canonical_bytes(payload["released"]) != canonical_bytes(projected)
            or payload["release_policy_sha256"] != policy_digest
            or payload["cohort_id"] != cohort.cohort_id
        ):
            raise ValueError("Inconsistent release")
    except (PolicyViolationError, OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
        raise HandoffRefusedError(code="H_RELEASE") from None
    return projected, release_id


def _commitment(key: Ed25519PrivateKey, *, verdict_id: str, release_id: str, claim_id: str) -> str:
    secret = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=HANDOFF_SCHEMA.encode("ascii"),
    ).derive(key.private_bytes_raw())
    return hmac.digest(
        secret,
        canonical_bytes(
            {
                "verdict_id": verdict_id,
                "release_event_id": release_id,
                "claim_id": claim_id,
            }
        ),
        "sha256",
    ).hex()


def issue_freeze_handoff(
    *,
    zone_b_ledger: AppendOnlyLedger,
    zone_b_paths: ZonePaths,
    zone_map: Mapping[ZoneId, ZonePaths],
    release_policy_path: Path,
    trust_anchors_path: Path,
    frozen_record: Mapping[str, Any],
    cohort: CohortContract,
    candidate_id: str,
    clock: Clock = system_clock,
) -> dict[str, Any]:
    layout = dict(zone_map)
    try:
        ledger = require_zone_b_ledger(zone_b_ledger, zone_b_paths)
        assert_zone_boundary(ZoneId.ZONE_B, ledger.db_path, layout)
        path = _key_path(zone_b_paths, layout)
        lock_path = path.with_name(_LOCK_FILE)
        assert_zone_boundary(ZoneId.ZONE_B, lock_path, layout)
        anchors = load_trust_anchors(trust_anchors_path)
        key = _load_key(path, anchors)
        if not lock_path.is_file():
            raise ValueError("Provision the signing key and lock before issuing")
    except (OSError, PolicyViolationError, ValueError, TypeError, UnsupportedAlgorithm):
        raise HandoffRefusedError(code="H_KEY") from None

    with exclusive_file_lock(lock_path):
        existing = ledger.query_events(
            filters={
                "event_type": HANDOFF_EVENT_TYPE,
                "node_id": candidate_id,
                "correlation_id": cohort.cohort_id,
            },
            limit=2,
        )
        if existing:
            try:
                envelope = json.loads(existing[0]["payload_json"])
                verified = verify_freeze_handoff(envelope, anchors=anchors)
                if (
                    len(existing) != 1
                    or canonical_json_hash(plain(frozen_record["bundle"]))
                    != verified.payload["bundle_digest"]
                ):
                    raise ValueError("Conflicting handoff")
            except (HandoffInvalidError, KeyError, TypeError, ValueError):
                raise HandoffRefusedError(code="H_CONFLICT") from None
            return verified.envelope()
        return _issue(
            ledger,
            zone_b_paths,
            layout,
            release_policy_path,
            frozen_record,
            cohort,
            candidate_id,
            anchors,
            key,
            clock,
        )


def _issue(
    ledger: AppendOnlyLedger,
    paths: ZonePaths,
    layout: dict[ZoneId, ZonePaths],
    policy: Path,
    frozen_record: Mapping[str, Any],
    cohort: CohortContract,
    candidate_id: str,
    anchors: TrustAnchors,
    key: Ed25519PrivateKey,
    clock: Clock,
) -> dict[str, Any]:
    auth, bundle = _approved(frozen_record, anchors, candidate_id)
    approved = auth.payload
    try:
        registration = load_registration(ledger, cohort.cohort_id)
        if registration is None:
            raise ValueError("Missing registration")
        _require_terms(
            auth,
            bundle,
            cohort,
            contract_sha256=registration.terms.contract_sha256,
            code_sha256=registration.code_sha256.get(candidate_id),
            approved_by=registration.approved_by,
            release_policy_sha256=registration.release_policy_sha256,
        )
    except (PolicyViolationError, KeyError, TypeError, ValueError):
        raise HandoffRefusedError(code="H_REG") from None
    terms = registration.terms

    try:
        claim = find_evaluation_claim(ledger, cohort.cohort_id)
        if (
            claim is None
            or claim.get("cohort_contract_sha256") != terms.contract_sha256
            or not isinstance(claim.get("claim_id"), str)
        ):
            raise ValueError("Missing or inconsistent claim")
        evaluated = utc_time(claim["decided_at"])
        now = clock()
        if not (
            utc_time(approved["signed_at_utc"])
            <= terms.frozen_at
            == utc_time(bundle["frozen_at_utc"])
            <= registration.registered_at
            < evaluated
            <= now
            and evaluated >= terms.evaluation_at
        ):
            raise ValueError("Invalid evaluation chronology")
    except (PolicyViolationError, KeyError, TypeError, ValueError):
        raise HandoffRefusedError(code="H_CHRONO") from None

    try:
        completed = completion_event(ledger, cohort.cohort_id)
        if (
            completed is None
            or completed["claim_id"] != claim["claim_id"]
            or completed["cohort_contract_sha256"] != terms.contract_sha256
        ):
            raise ValueError("Missing or inconsistent completion")
        verdict_id = completed["verdict_ids"][candidate_id]
        verdict = recorded_verdict(ledger, verdict_id)
        scope = verdict.evidence_scope if verdict is not None else None
        if (
            verdict is None
            or not scope
            or verdict.verdict_id != verdict_id
            or verdict.cohort_id != cohort.cohort_id
            or scope.get("stage") != OOS_STAGE
            or scope.get("candidate_id") != candidate_id
            or type(scope.get("card_version")) is not int
            or scope["card_version"] != approved["card"]["version"]
            or scope["card_version"] != terms.cohort.evidence_scope.get("card_version")
        ):
            raise ValueError("Verdict does not establish the approved card version")
    except (PolicyViolationError, KeyError, TypeError, ValueError):
        raise HandoffRefusedError(code="H_VERDICT") from None

    projection, release_id = _projection(
        ledger,
        paths,
        layout,
        cohort,
        candidate_id,
        verdict,
        policy_path=policy,
        policy_digest=registration.release_policy_sha256,
        now=now,
    )

    reason_codes = sorted(REASON_CODES.intersection(verdict.failure_tags))
    decision = verdict.decision.value if verdict.decision is not None else None
    evidence_status = verdict.evidence_status.value if verdict.evidence_status is not None else None
    state, _ = effective_disposition(
        execution_status=verdict.execution_status.value,
        evidence_class=verdict.evidence_class.value,
        decision=decision,
        evidence_status=evidence_status,
        reason_codes=reason_codes,
    )
    payload = {
        "schema": HANDOFF_SCHEMA,
        "recipient": HANDOFF_RECIPIENT,
        "purpose": HANDOFF_PURPOSE,
        "issued_at_utc": stamp(now),
        "bundle_digest": approved["bundle_digest"],
        "authorization_digest": canonical_json_hash(auth.envelope()),
        "card_id": candidate_id,
        "card_version": approved["card"]["version"],
        "card_identity_digest": approved["card_identity_digest"],
        "cohort_id": cohort.cohort_id,
        "cohort_policy_sha256": terms.contract_sha256,
        "release_policy_sha256": registration.release_policy_sha256,
        "chronology": {
            "frozen_at_utc": bundle["frozen_at_utc"],
            "registered_at_utc": stamp(registration.registered_at),
            "evaluated_at_utc": stamp(evaluated),
            "window_start_utc": stamp(terms.window_start),
            "window_end_utc": stamp(terms.window_end),
        },
        "stage": OOS_STAGE,
        "execution_status": verdict.execution_status.value,
        "evidence_status": evidence_status,
        "decision": decision,
        "reason_codes": reason_codes,
        "evidence_class": verdict.evidence_class.value,
        "effective_disposition": state.value,
        "released_projection": projection,
        "released_sha256": canonical_json_hash(projection),
        "zone_b_commitment": _commitment(
            key, verdict_id=verdict_id, release_id=release_id, claim_id=claim["claim_id"]
        ),
    }
    envelope = sign_handoff(payload, key)
    verify_freeze_handoff(envelope, anchors=anchors)
    ledger.append_event(
        zone_b_event(
            HANDOFF_EVENT_TYPE,
            node_id=candidate_id,
            campaign_id=terms.campaign_id,
            silo=terms.silo,
            spec_hash=approved["spec_hash"],
            actor=_ACTOR,
            timestamp=payload["issued_at_utc"],
            payload=envelope,
            correlation_id=cohort.cohort_id,
            idempotency_key=f"freeze_handoff:{cohort.cohort_id}:{candidate_id}",
        )
    )
    return envelope
