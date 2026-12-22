"""Zone B Release Filter: the only path from a Zone B verdict to Zone A (T2_01, 04 §4-5).

A release request names a recorded verdict by ``verdict_id``. Nothing the request carries is
released: the filter resolves the stored verdict, its registered frozen cohort and the
cohort's completion event, and builds every released value from those trusted records.

The released fields are the intersection of

* the policy's ``allowed_release_fields`` (``policies/release_policy.yaml``),
* the cohort's frozen ``release_fields``, and
* the caller's ``approved_fields`` (which may only narrow: naming anything outside the
  first two is refused).

``metrics_summary`` holds at most the four pre-registered aggregates (``net_calmar``,
``net_sharpe``, ``max_drawdown``, ``trade_count``); a policy may narrow that set with an
optional ``metrics_summary_keys`` list and the cohort's ``statistics`` narrow it further.
The release policy file must be byte-identical to the one approved at registration, and a
release waits for the cohort's ``release_at``. ``released_at_utc`` is returned only when
authorized; the release event always records the timestamp.

Each release is recorded in the Zone B ledger with actor, recipient, fields, timestamp,
cohort and purpose (04 §4). Every refusal raises ``PolicyViolationError`` with a fixed
message that repeats nothing from the request, with no exception chain, and is audited in
Zone B: in the ledger when the verdict was resolved, otherwise in an internal audit file.
A release is itself information (PASS/FAIL bits included); this filter minimises it, it
does not make it zero-bit.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from core.contracts import EvidenceClass, VerdictDecision, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.zones import ZonePaths
from evaluation.zone_b.trusted_judge import completion_event
from evaluation.zone_b.trusted_runner import (
    IDENTIFIER,
    METRICS_SUMMARY_KEYS,
    RELEASABLE_FIELDS,
    Clock,
    Registration,
    ZoneBAuditSink,
    load_registration,
    require_zone_b_ledger,
    stamp,
    system_clock,
    zone_b_event,
)
from registry.ledger import AppendOnlyLedger

__all__ = [
    "BLOCKED_EVENT_TYPE",
    "RELEASABLE_FIELDS",
    "RELEASE_ACTOR",
    "RELEASE_EVENT_TYPE",
    "RELEASE_REFUSED",
    "ReleaseFilter",
]

RELEASE_EVENT_TYPE: Final = "ZONE_B_RELEASE"
BLOCKED_EVENT_TYPE: Final = "ZONE_B_RELEASE_BLOCKED"
RELEASE_ACTOR: Final = "zone_b.release_filter"
RELEASED_AT: Final = "released_at_utc"
RELEASE_POLICY_VERSION: Final = "zone_b_release_filter/2.0"
_SUPPORTED_SCHEMA: Final = "1.0"
_POLICY_KEYS: Final = frozenset(
    {"schema_version", "allowed_release_fields", "forbidden_patterns", "metrics_summary_keys"}
)
_VERDICT_ID: Final = re.compile(r"zbverdict_[0-9a-f]{64}")
_MAX_LABEL_CHARS: Final = 200
_MAX_POLICY_BYTES: Final = 64 * 1024
_EVIDENCE_CLASSES: Final = frozenset(item.value for item in EvidenceClass)
_DECISIONS: Final = frozenset(item.value for item in VerdictDecision)

RELEASE_REFUSED: Final = "release refused"
_REQUEST_ERRORS = (
    TypeError,
    ValueError,
    KeyError,
    AttributeError,
    RecursionError,
    sqlite3.Error,
    PolicyViolationError,
    OverflowError,
)


class _Rejected(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class _StoredVerdict:
    ledger: AppendOnlyLedger
    verdict_id: str
    cohort_id: str
    candidate_id: str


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


def _is_label(value: object) -> bool:
    return type(value) is str and bool(value.strip()) and len(value) <= _MAX_LABEL_CHARS


def _fold(text: str) -> str:
    return text.replace("\\", "/").casefold()


def _texts(value: object) -> list[str]:
    """Every string (keys included) and scalar rendering inside a value."""
    if isinstance(value, Mapping):
        return [t for k, v in value.items() for t in (*_texts(k), *_texts(v))]
    if isinstance(value, (list, tuple)):
        return [t for item in value for t in _texts(item)]
    return [] if value is None else [str(value)]


def _project(
    stored: _StoredVerdict, fields: list[str], summary_keys: tuple[str, ...]
) -> dict[str, Any]:
    """Extract only authorized values from the append-only verdict's serialized record."""
    released: dict[str, Any] = {}
    if "cohort_id" in fields:
        released["cohort_id"] = stored.cohort_id
    if "candidate_id" in fields:
        released["candidate_id"] = stored.candidate_id
    if any(f in fields for f in ("decision", "evidence_class", "metrics_summary")):
        with stored.ledger._reader() as connection:
            row = connection.execute(
                "SELECT payload_json FROM verdicts WHERE verdict_id = ?", (stored.verdict_id,)
            ).fetchone()
        if row is None:
            raise _Rejected("unrecorded_verdict")
        payload = json.loads(row["payload_json"])
        for field in fields:
            if field in ("evidence_class", "decision"):
                released[field] = payload[field]
            elif field == "metrics_summary":
                metrics = payload["metrics"]
                if type(metrics) is not dict:
                    raise _Rejected("value_out_of_domain")
                released[field] = {key: metrics[key] for key in summary_keys if key in metrics}
    return released


def _in_domain(field: str, value: object) -> bool:
    if field in ("cohort_id", "candidate_id"):
        return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None
    if field == "evidence_class":
        return isinstance(value, str) and value in _EVIDENCE_CLASSES
    if field == "decision":
        return value is None or (isinstance(value, str) and value in _DECISIONS)
    if field == RELEASED_AT:
        return isinstance(value, str)
    if field == "metrics_summary":
        if not isinstance(value, Mapping) or not set(value) <= set(METRICS_SUMMARY_KEYS):
            return False
        for key, number in value.items():
            if number is None:
                continue
            if isinstance(number, bool) or not isinstance(number, float | int):
                return False
            real = float(number)
            if not math.isfinite(real):
                return False
            if key == "trade_count" and (real < 0 or not real.is_integer()):
                return False
            if key == "max_drawdown" and real > 0:
                return False
        return True
    return False


class ReleaseFilter:
    """Release the approved minimum of a recorded Zone B verdict and record the release."""

    def __init__(
        self,
        policy_path: Path,
        zone_b_ledger: AppendOnlyLedger,
        *,
        zone_b_paths: ZonePaths,
        zone_map: Mapping[ZoneId, ZonePaths],
        clock: Clock = system_clock,
    ) -> None:
        self._ledger = require_zone_b_ledger(zone_b_ledger, zone_b_paths)
        self._clock = clock
        raw = Path(policy_path).read_bytes()
        if len(raw) > _MAX_POLICY_BYTES:
            raise PolicyViolationError("release policy file is too large")
        policy = yaml.safe_load(raw.decode("utf-8"))
        if not isinstance(policy, dict) or policy.get("schema_version") != _SUPPORTED_SCHEMA:
            raise PolicyViolationError("release policy must declare schema_version 1.0")
        if not set(policy) <= _POLICY_KEYS:
            raise PolicyViolationError("release policy has keys outside schema 1.0")
        allowed = _str_list(policy.get("allowed_release_fields"), "allowed_release_fields")
        if not set(allowed) <= set(RELEASABLE_FIELDS):
            raise PolicyViolationError("release policy whitelists fields this filter cannot vet")
        summary: tuple[str, ...] = METRICS_SUMMARY_KEYS
        if "metrics_summary_keys" in policy:
            keys = _str_list(policy["metrics_summary_keys"], "metrics_summary_keys")
            if not set(keys) <= set(METRICS_SUMMARY_KEYS):
                raise PolicyViolationError(
                    "release policy metrics_summary_keys may only narrow the four "
                    "pre-registered aggregates"
                )
            summary = tuple(k for k in METRICS_SUMMARY_KEYS if k in keys)
        self._allowed: tuple[str, ...] = tuple(allowed)
        self._summary_keys = summary
        self._patterns: tuple[str, ...] = tuple(
            _str_list(policy.get("forbidden_patterns"), "forbidden_patterns")
        )
        self._policy_sha256 = hashlib.sha256(raw).hexdigest()
        self._rejection_sink = ZoneBAuditSink(
            zone_b_paths=zone_b_paths, zone_map=zone_map, relative=("audit", "release_rejections")
        )

    # ------------------------------------------------------------------ public
    def filter_and_record_release(
        self,
        *,
        verdict_id: str,
        recipient: str,
        purpose: str,
        approved_fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """policies/release_policy.yaml 화이트리스트 외 필드·에러 메시지·시계열·카나리 패턴 완전 스트립.
        Release 이벤트(actor, recipient, fields, timestamp, cohort_id, purpose)를 Zone B 원장에 기록."""
        base: dict[str, Any] = {
            "actor": RELEASE_ACTOR,
            "recipient": recipient if _is_label(recipient) else None,
            "purpose": purpose if _is_label(purpose) else None,
        }
        stored: _StoredVerdict | None = None
        registration: Registration | None = None
        try:
            if (
                None in base.values()
                or type(verdict_id) is not str
                or _VERDICT_ID.fullmatch(verdict_id) is None
                or (approved_fields is not None and type(approved_fields) is not list)
            ):
                raise _Rejected("malformed_request")
            requested = None if approved_fields is None else tuple(approved_fields)
            if requested is not None and any(type(f) is not str for f in requested):
                raise _Rejected("malformed_request")
            stored, registration = self._resolve(verdict_id)
            return self._release(requested, stored, registration, base)
        except _Rejected as rejected:
            reason = rejected.reason
        except _REQUEST_ERRORS:
            reason = "internal_error"
        try:
            self._audit_rejection(base, reason, stored, registration)
        except (*_REQUEST_ERRORS, OSError, ZoneAccessDeniedError):
            # Audit availability cannot alter a public refusal.
            pass
        raise PolicyViolationError(RELEASE_REFUSED) from None

    # ------------------------------------------------------------------ steps
    def _resolve(self, verdict_id: str) -> tuple[_StoredVerdict, Registration]:
        with self._ledger._reader() as connection:
            rows = connection.execute(
                "SELECT verdict_id, cohort_id, card_id FROM verdicts WHERE verdict_id = ? LIMIT 2",
                (verdict_id,),
            ).fetchall()
        if len(rows) != 1 or rows[0]["verdict_id"] != verdict_id:
            raise _Rejected("unrecorded_verdict")
        stored = rows[0]
        cohort_id, candidate = stored["cohort_id"], stored["card_id"]
        if type(cohort_id) is not str or type(candidate) is not str:
            raise _Rejected("unrecorded_verdict")
        registration = load_registration(self._ledger, cohort_id)
        completion = completion_event(self._ledger, cohort_id)
        if (
            registration is None
            or completion is None
            or candidate not in registration.terms.cohort.candidate_ids
            or completion.get("verdict_ids", {}).get(candidate) != verdict_id
            or completion.get("cohort_contract_sha256") != registration.terms.contract_sha256
        ):
            raise _Rejected("unrecorded_verdict")
        return _StoredVerdict(self._ledger, verdict_id, cohort_id, candidate), registration

    def _release(
        self,
        approved_fields: tuple[str, ...] | None,
        stored: _StoredVerdict,
        registration: Registration,
        base: Mapping[str, Any],
    ) -> dict[str, Any]:
        terms = registration.terms
        if self._policy_sha256 != registration.release_policy_sha256:
            raise _Rejected("policy_not_frozen_approval")
        now = self._clock()
        if terms.release_at is not None and now < terms.release_at:
            raise _Rejected("before_release_at")

        permitted = [f for f in self._allowed if f in terms.cohort.release_fields]
        if approved_fields is None:
            fields = permitted
        else:
            if not set(approved_fields) <= set(permitted):
                raise _Rejected("approved_fields_widen_permissions")
            fields = [f for f in permitted if f in approved_fields]

        timestamp = stamp(now)
        summary_keys = tuple(key for key in self._summary_keys if key in terms.cohort.statistics)
        projected = _project(stored, fields, summary_keys)
        released = {
            field: timestamp if field == RELEASED_AT else projected[field] for field in fields
        }
        if self._has_forbidden(released):
            raise _Rejected("forbidden_pattern_in_release")
        if not all(_in_domain(field, value) for field, value in released.items()):
            raise _Rejected("value_out_of_domain")

        payload: dict[str, Any] = {
            **base,
            "fields": list(released),
            "timestamp": timestamp,
            RELEASED_AT: timestamp,
            "cohort_id": terms.cohort.cohort_id,
            "candidate_id": stored.candidate_id,
            "verdict_id": stored.verdict_id,
            "release_policy_sha256": self._policy_sha256,
            "released": released,
            "released_sha256": canonical_json_hash(released),
        }
        self._record(RELEASE_EVENT_TYPE, registration, terms.cohort.cohort_id, payload)
        return dict(released)

    # ------------------------------------------------------------------ helpers
    def _has_forbidden(self, values: Mapping[str, Any]) -> bool:
        texts = [_fold(text) for value in values.values() for text in _texts(value)]
        return any(_fold(pattern) in text for pattern in self._patterns for text in texts)

    def _audit_rejection(
        self,
        base: Mapping[str, Any],
        reason: str,
        stored: _StoredVerdict | None,
        registration: Registration | None,
    ) -> None:
        """Record a refusal inside Zone B: no request values, only who, why and when."""
        timestamp = stamp(system_clock())
        payload: dict[str, Any] = {
            **base,
            "reason": reason,
            "timestamp": timestamp,
            "release_policy_sha256": self._policy_sha256,
        }
        if stored is not None and registration is not None:
            payload["cohort_id"] = registration.terms.cohort.cohort_id
            payload["verdict_id"] = stored.verdict_id
            self._record(BLOCKED_EVENT_TYPE, registration, "release_blocked", payload)
            return
        self._rejection_sink.write_json(payload)

    def _record(
        self,
        event_type: str,
        registration: Registration,
        node_id: str,
        payload: dict[str, Any],
    ) -> None:
        terms = registration.terms
        nonce = uuid.uuid4().hex  # every release or refusal is its own event
        event = zone_b_event(
            event_type,
            node_id=node_id,
            campaign_id=terms.campaign_id,
            silo=terms.silo,
            spec_hash=self._policy_sha256,
            actor=RELEASE_ACTOR,
            timestamp=str(payload["timestamp"]),
            payload={**payload, "event_nonce": nonce},
            idempotency_key=f"{event_type}:{nonce}",
            correlation_id=terms.cohort.cohort_id,
            policy_version=f"{RELEASE_POLICY_VERSION}+release_policy:{self._policy_sha256}",
        )
        self._ledger.append_event(event)
