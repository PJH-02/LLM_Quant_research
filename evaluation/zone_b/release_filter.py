"""Zone B Release Filter: the only path from a Zone B verdict to Zone A (T2_01, 04 §4-5).

Only the top-level fields whitelisted in ``policies/release_policy.yaml`` (optionally
narrowed by ``approved_fields``) leave Zone B. Inside ``metrics_summary`` only the
pre-registered aggregate keys survive. Every released value must have its expected shape
(identifiers, enum values, finite numbers): free text, lists and time series are refused,
and a forbidden pattern anywhere in a released value blocks the release outright.

Each release is recorded in the Zone B ledger with actor, recipient, fields, timestamp,
cohort and purpose (04 §4). A blocked attempt is recorded too, by field and pattern only:
neither the ledger record nor the exception repeats the offending value. A release is
itself information (PASS/FAIL bits included); this filter minimises it, it does not make
it zero-bit.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

import yaml

from core.contracts import EvidenceClass, SiloId, VerdictDecision, canonical_json_hash
from core.exceptions import PolicyViolationError
from core.schemas import LedgerEvent
from evaluation.zone_b.trusted_runner import EVENT_VISIBILITY, require_zone_b_ledger, utc_now
from registry.ledger import AppendOnlyLedger

__all__ = [
    "BLOCKED_EVENT_TYPE",
    "RELEASABLE_FIELDS",
    "RELEASE_ACTOR",
    "RELEASE_EVENT_TYPE",
    "ReleaseFilter",
]

RELEASE_EVENT_TYPE: Final = "ZONE_B_RELEASE"
BLOCKED_EVENT_TYPE: Final = "ZONE_B_RELEASE_BLOCKED"
RELEASE_ACTOR: Final = "zone_b.release_filter"
RELEASED_AT: Final = "released_at_utc"
# Fields this filter knows how to validate; a policy may not whitelist anything else.
RELEASABLE_FIELDS: Final = frozenset(
    {"cohort_id", "candidate_id", "evidence_class", "decision", "metrics_summary", RELEASED_AT}
)
_SUPPORTED_SCHEMA: Final = "1.0"
_IDENTIFIER: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_MAX_LABEL_CHARS: Final = 200
_EVIDENCE_CLASSES: Final = frozenset(item.value for item in EvidenceClass)
_DECISIONS: Final = frozenset(item.value for item in VerdictDecision)


def _str_list(value: object, label: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise PolicyViolationError(f"release policy {label} must be a non-empty list")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise PolicyViolationError(f"release policy {label} entries must be non-blank strings")
        items.append(item)
    if len(set(items)) != len(items):
        raise PolicyViolationError(f"release policy {label} has duplicate entries")
    return items


def _label(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_LABEL_CHARS:
        raise PolicyViolationError(f"{name} must be a non-blank string of at most 200 chars")
    return value


def _fold(text: str) -> str:
    return text.replace("\\", "/").casefold()


def _texts(value: object) -> list[str]:
    """Every string (keys included) and scalar rendering inside a released value."""
    if isinstance(value, Mapping):
        return [t for k, v in value.items() for t in (*_texts(k), *_texts(v))]
    if isinstance(value, (list, tuple)):
        return [t for item in value for t in _texts(item)]
    return [] if value is None else [str(value)]


class ReleaseFilter:
    """Strip a Zone B verdict to the approved minimum and record the release."""

    def __init__(self, policy_path: Path, zone_b_ledger: AppendOnlyLedger) -> None:
        self._ledger = require_zone_b_ledger(zone_b_ledger)
        raw = Path(policy_path).read_bytes()
        policy = yaml.safe_load(raw.decode("utf-8"))
        if not isinstance(policy, dict) or policy.get("schema_version") != _SUPPORTED_SCHEMA:
            raise PolicyViolationError(
                f"release policy must declare schema_version 1.0: {policy_path}"
            )
        allowed = _str_list(policy.get("allowed_release_fields"), "allowed_release_fields")
        unknown = sorted(set(allowed) - RELEASABLE_FIELDS)
        if unknown:
            raise PolicyViolationError(f"release policy whitelists unvalidated fields {unknown}")
        self._allowed: tuple[str, ...] = tuple(allowed)
        self._summary_keys: tuple[str, ...] = ()
        if "metrics_summary" in allowed:
            self._summary_keys = tuple(
                _str_list(policy.get("metrics_summary_keys"), "metrics_summary_keys")
            )
        self._patterns: tuple[str, ...] = tuple(
            _str_list(policy.get("forbidden_patterns"), "forbidden_patterns")
        )
        self._policy_sha256 = hashlib.sha256(raw).hexdigest()

    # ------------------------------------------------------------------ public
    def filter_and_record_release(
        self,
        *,
        raw_zone_b_verdict: dict[str, Any],
        recipient: str,
        purpose: str,
        approved_fields: list[str] | None = None,
        actor: str = RELEASE_ACTOR,
    ) -> dict[str, Any]:
        """policies/release_policy.yaml 화이트리스트 외 필드·에러 메시지·시계열·카나리 패턴 완전 스트립.
        Release 이벤트(actor, recipient, fields, timestamp, cohort_id, purpose)를 Zone B 원장에 기록."""
        if not isinstance(raw_zone_b_verdict, Mapping):
            raise TypeError("raw_zone_b_verdict must be a mapping")
        recipient = _label(recipient, "recipient")
        purpose = _label(purpose, "purpose")
        actor = _label(actor, "actor")
        campaign_id, silo = self._scope(raw_zone_b_verdict)
        fields = self._fields(approved_fields)

        released: dict[str, Any] = {}
        for field in fields:
            if field == RELEASED_AT or field not in raw_zone_b_verdict:
                continue
            value = raw_zone_b_verdict[field]
            if field == "metrics_summary" and isinstance(value, Mapping):
                value = {k: value[k] for k in self._summary_keys if k in value}
            released[field] = value

        base = {"actor": actor, "recipient": recipient, "purpose": purpose}
        for field, value in released.items():
            for pattern in self._patterns:
                if any(_fold(pattern) in _fold(text) for text in _texts(value)):
                    self._block(campaign_id, silo, base, field, f"forbidden_pattern:{pattern}")
                    raise PolicyViolationError(
                        f"release blocked: forbidden pattern {pattern!r} in field {field!r}"
                    )
        for field, value in released.items():
            problem = self._shape_problem(field, value)
            if problem is not None:
                self._block(campaign_id, silo, base, field, problem)
                raise PolicyViolationError(f"release blocked: field {field!r} {problem}")

        cohort_id = raw_zone_b_verdict.get("cohort_id")
        if not isinstance(cohort_id, str) or _IDENTIFIER.fullmatch(cohort_id) is None:
            raise PolicyViolationError("a release must name the valid cohort_id it belongs to")
        candidate_id = raw_zone_b_verdict.get("candidate_id")
        if not isinstance(candidate_id, str) or _IDENTIFIER.fullmatch(candidate_id) is None:
            candidate_id = None
        timestamp = utc_now()
        if RELEASED_AT in fields:
            released[RELEASED_AT] = timestamp
        payload: dict[str, Any] = {
            **base,
            "fields": sorted(released),
            "timestamp": timestamp,
            "cohort_id": cohort_id,
            "candidate_id": candidate_id,
            "release_policy_sha256": self._policy_sha256,
            "released": released,
            "released_sha256": canonical_json_hash(released),
        }
        self._record(RELEASE_EVENT_TYPE, campaign_id, silo, cohort_id, payload)
        return dict(released)

    # ------------------------------------------------------------------ helpers
    def _fields(self, approved_fields: list[str] | None) -> tuple[str, ...]:
        if approved_fields is None:
            return self._allowed
        if not isinstance(approved_fields, list) or not all(
            isinstance(f, str) for f in approved_fields
        ):
            raise PolicyViolationError("approved_fields must be a list of field names")
        outside = sorted(set(approved_fields) - set(self._allowed))
        if outside:
            raise PolicyViolationError(f"approved_fields outside the release policy: {outside}")
        # The release timestamp describes the release itself, so it always accompanies one.
        return tuple(f for f in self._allowed if f in approved_fields or f == RELEASED_AT)

    @staticmethod
    def _scope(raw: Mapping[str, Any]) -> tuple[str, SiloId]:
        scope = raw.get("evidence_scope")
        if not isinstance(scope, Mapping):
            raise PolicyViolationError("raw Zone B verdict carries no evidence_scope")
        campaign = scope.get("campaign_id")
        if not isinstance(campaign, str) or not campaign.strip():
            raise PolicyViolationError("raw Zone B verdict evidence_scope lacks campaign_id")
        try:
            return campaign, SiloId(scope.get("silo"))
        except ValueError as exc:
            raise PolicyViolationError("raw Zone B verdict evidence_scope lacks a silo") from exc

    def _shape_problem(self, field: str, value: object) -> str | None:
        if field in ("cohort_id", "candidate_id"):
            ok = isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None
            return None if ok else "is not an identifier"
        if field == "evidence_class":
            return None if value in _EVIDENCE_CLASSES else "is not an EvidenceClass value"
        if field == "decision":
            return None if value is None or value in _DECISIONS else "is not a decision value"
        if field == "metrics_summary":
            if not isinstance(value, Mapping):
                return "must be a mapping of aggregate metrics"
            for number in value.values():
                if number is None:
                    continue
                if isinstance(number, bool) or not isinstance(number, (int, float)):
                    return "must hold only finite aggregate numbers (no series or text)"
                if not math.isfinite(float(number)):
                    return "must hold only finite aggregate numbers (no series or text)"
            return None
        return "has no release validator"

    def _block(
        self, campaign_id: str, silo: SiloId, base: Mapping[str, str], field: str, reason: str
    ) -> None:
        payload: dict[str, Any] = {
            **base,
            "field": field,
            "reason": reason,
            "timestamp": utc_now(),
            "release_policy_sha256": self._policy_sha256,
        }
        self._record(BLOCKED_EVENT_TYPE, campaign_id, silo, "release_blocked", payload)

    def _record(
        self,
        event_type: str,
        campaign_id: str,
        silo: SiloId,
        node_id: str,
        payload: dict[str, Any],
    ) -> None:
        event_id = "zbev_" + canonical_json_hash({"event_type": event_type, **payload})
        self._ledger.append_event(
            LedgerEvent(
                event_id=event_id,
                event_type=event_type,
                timestamp=str(payload["timestamp"]),
                actor=str(payload["actor"]),
                node_id=node_id,
                campaign_id=campaign_id,
                silo=silo,
                spec_hash=self._policy_sha256,
                policy_version=f"release_policy:{self._policy_sha256}",
                visibility=EVENT_VISIBILITY,
                idempotency_key=f"{event_type}:{event_id}",
                payload=payload,
            )
        )
