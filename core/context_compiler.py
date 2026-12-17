"""Provenance-aware context packs: who may see what (11 §8, H04, P18).

The compiler is a trusted, deterministic filter between candidate evidence and a prompt.
Two firewalls hold in every mode: Zone B, OOS, PASS-bit, Stage 4/5 and Shadow/LIVE status
never reach a pack, and neither do secrets, credentials or raw alpha expressions. Mode and
role rules then strip peer-performance provenance (FRESH), other candidates' performance
and peer-derived material (ENGINEER), self-assessment, rankings and peer-derived material
(BLIND_AUDIT), evaluation outcomes (RETROSPECTIVE) and cross-silo material (Own-private in
WQ, WQ in Own modes, save a vetted WQ_SUMMARY for the DIRECTOR in summary modes).

Rules match lower-cased token runs of the item's kind, every segment of every provenance
tag, and the keys and provenance metadata values (``zone``, ``source_kind``,
``provenance_tags``, ...) found anywhere in structured ``content``; prose values are never
tokenized. With ``strict=True`` any barred candidate is a caller bug and raises; otherwise
it is dropped and its ID recorded.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, get_args

from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import BudgetExceededError

__all__ = [
    "CONTEXT_MODES",
    "ROLES",
    "CompiledContextPack",
    "ContextCompiler",
    "ContextContaminationError",
    "ContextItem",
    "ContextMode",
    "ContextPackIntegrityError",
    "estimate_tokens",
    "exclusion_reasons",
    "pack_content_sha256",
]

ContextMode = Literal[
    "FRESH",
    "KNOWLEDGE",
    "EMPIRICAL",
    "FAILURE",
    "CROSS_RESEARCH",
    "BLIND_AUDIT",
    "RETROSPECTIVE",
    "WQ",
]
CONTEXT_MODES: frozenset[str] = frozenset(get_args(ContextMode))
ROLES: frozenset[str] = frozenset({"DIRECTOR", "RESEARCHER", "ENGINEER", "REVIEWER"})

# Rules match *token sequences*: ``kind``, every tag (all ``:``-separated segments) and the
# structured metadata in ``content`` are lower-cased and split on any non-alphanumeric run,
# so ``"window:oos"``, ``"OOS_RESULT"``, ``"STAGE4_WINNER"`` and ``"oosSharpe"`` all carry
# a barred token while ``"boost"`` or ``"stagecoach"`` do not.
Pattern = tuple[str, ...]
_TOKEN_SPLIT = re.compile(r"[^0-9a-z]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _tokens(text: str) -> Pattern:
    """``"window:OOS"`` -> ``("window", "oos")``; camelCase splits: ``"oosSharpe"``."""
    split = _CAMEL_BOUNDARY.sub("_", text).lower()
    return tuple(token for token in _TOKEN_SPLIT.split(split) if token)


def _patterns(*names: str) -> frozenset[Pattern]:
    return frozenset(_tokens(name) for name in names)


# Firewall: never admissible in any mode (H04, P18, 04 §3).
_SEALED = _patterns(
    "zone_b", "zoneb", "sealed", "oos", "out_of_sample", "pass_fail", "passfail", "pass_bit",
    "passbit", "held_out", "heldout", "holdout", "shadow_live", "shadowlive", "live_status",
    "stage4", "stage5", "stage_4", "stage_5",
)  # fmt: skip
# Firewall: secrets, credentials and raw expressions never reach any prompt (11 §8, UD-04).
_SECRET = _patterns(
    "secret", "secrets", "trading_secret", "account_secret", "credential", "credentials",
    "wq_credentials", "api_key", "apikey", "password", "passwd", "cookie", "cookies",
    "private_key", "access_token", "auth_token", "session_token", "bearer_token",
    "raw_expression", "wq_expression", "alpha_expression",
)  # fmt: skip
# A bare ``token`` key in content is a credential; ``token_count`` is not.
_SECRET_EXACT_KEYS = _patterns("token")

# Performance rankings shared by several isolation rules.
_RANKING = _patterns(
    "leaderboard", "ranking", "perf_ranking", "dev_perf_ranking", "strategy_ranking",
    "peer_score",
)  # fmt: skip
_PEER_PERF = _patterns(
    "peer_result", "peer_perf", "peer_priority", "peer_score", "derived_from_peer_perf",
    "dev_perf_summary", "dev_perf_ranking",
)  # fmt: skip
_FRESH = _RANKING | _PEER_PERF
_ENGINEER = _FRESH | _patterns(
    "other_card_perf", "researcher_narrative", "dev_narrative", "narrative"
)
_BLIND = (
    _RANKING
    | _PEER_PERF
    | _patterns(
        "author_self_assess", "self_assess", "self_assessment", "other_card_perf", "performance"
    )
)
_RETRO = _RANKING | _patterns(
    "pass_fail_derived", "verdict", "verdict_outcome", "verdict_derived", "success_id",
    "eval_perf",
)  # fmt: skip

# Silo isolation (11 §1.4): Own-private markers never enter WQ packs, WQ markers never enter
# Own packs. The one exception is a vetted WQ_SUMMARY for the DIRECTOR in summary modes.
_OWN_PRIVATE = _patterns("own", "own_private", "zone_a", "zonea")
_WQ_MARKERS = _patterns("wq", "worldquant", "zone_c", "zonec")
_WQ_SHARED_FOR_DIRECTOR = "WQ_SUMMARY"
_WQ_SUMMARY_MODES = frozenset({"KNOWLEDGE", "CROSS_RESEARCH"})
_WQ_SUMMARY_BARRED = _patterns("raw", "expression", "expr", "formula", "code")

# Content keys whose (string) values are provenance metadata rather than prose.
_META_VALUE_KEYS = frozenset(
    {
        "source_kind",
        "kind",
        "zone",
        "provenance_tags",
        "provenance",
        "tags",
        "tag",
        "window",
        "stage",
        "origin",
        "source",
    }
)
# Only these flags disclaim provenance when False. An outcome bit still carries information.
_FALSE_DISCLAIMER_KEYS = _patterns("contains_sealed_or_oos", "derived_from_peer_perf")

# Packing priority: policy/spec > direct observation > atom > lesson > anything else.
_PRIORITY: dict[str, int] = {
    **dict.fromkeys(
        ("POLICY", "SPEC", "REGISTERED_SPEC", "SCHEMA", "DATA_SCHEMA", "MANDATE", "TASK"), 0
    ),
    **dict.fromkeys(
        ("OBSERVATION", "MARKET_FACT", "EDA_RESULT", "TOOL_RESULT", "DIAGNOSTIC", "DEV_RESULT"), 1
    ),
    **dict.fromkeys(("ATOM", "KNOWLEDGE_ATOM", "LITERATURE"), 2),
    **dict.fromkeys(("DEV_LESSON", "LESSON"), 3),
}
_UNRANKED_PRIORITY = 4
_EXPOSURE_TAG = "exposure"


class ContextContaminationError(PermissionError):
    """A candidate that must never reach this context pack was submitted in strict mode."""


class ContextPackIntegrityError(ValueError):
    """A context pack is malformed, forged or inconsistent with its own contents."""


def _nonblank(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string, got {value!r}")
    return value


@dataclass(frozen=True)
class ContextItem:
    item_id: str
    source_kind: str  # OBSERVATION | ATOM | DEV_LESSON | PEER_RESULT | ZONE_B_SEALED | ...
    zone: ZoneId
    provenance_tags: tuple[str, ...]
    content: dict[str, Any]
    derived_from_peer_perf: bool = False
    contains_sealed_or_oos: bool = False

    def __post_init__(self) -> None:
        _nonblank(self.item_id, "item_id")
        _nonblank(self.source_kind, "source_kind")
        try:
            zone = ZoneId(self.zone)
        except ValueError as exc:
            raise ValueError(f"item {self.item_id}: unknown zone {self.zone!r}") from exc
        object.__setattr__(self, "zone", zone)
        tags = self.provenance_tags
        if not isinstance(tags, tuple) or not all(isinstance(t, str) and t for t in tags):
            raise ValueError(f"item {self.item_id}: provenance_tags must be a tuple of strings")
        if not isinstance(self.content, dict):
            raise TypeError(f"item {self.item_id}: content must be a dict")
        try:
            _item_json(self.content)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"item {self.item_id}: content is not finite plain JSON") from exc
        for flag in ("derived_from_peer_perf", "contains_sealed_or_oos"):
            if not isinstance(getattr(self, flag), bool):
                raise TypeError(f"item {self.item_id}: {flag} must be a bool")

    def packed(self) -> dict[str, Any]:
        """The JSON-compatible form placed in a pack (and hashed)."""
        entry: dict[str, Any] = {
            "item_id": self.item_id,
            "source_kind": self.source_kind,
            "zone": self.zone.value,
            "provenance_tags": list(self.provenance_tags),
            "content": self.content,
            "derived_from_peer_perf": self.derived_from_peer_perf,
            "contains_sealed_or_oos": self.contains_sealed_or_oos,
        }
        # Round-trip yields an independent, plain-JSON copy of the content.
        decoded: dict[str, Any] = json.loads(_item_json(entry))
        return decoded

    @classmethod
    def from_packed(cls, entry: Any) -> ContextItem:
        """Rebuild an item from its packed form; the form must be exactly what ``packed`` gives."""
        if not isinstance(entry, dict):
            raise TypeError(f"packed item must be a dict, got {type(entry).__name__}")
        keys = set(entry)
        if keys != _PACKED_ITEM_KEYS:
            raise ValueError(
                f"packed item keys mismatch; missing {sorted(_PACKED_ITEM_KEYS - keys)}, "
                f"unexpected {sorted(str(key) for key in keys - _PACKED_ITEM_KEYS)}"
            )
        tags = entry["provenance_tags"]
        if not isinstance(tags, list):
            raise TypeError("packed item provenance_tags must be a list")
        restored = cls(
            item_id=entry["item_id"],
            source_kind=entry["source_kind"],
            zone=entry["zone"],
            provenance_tags=tuple(tags),
            content=entry["content"],
            derived_from_peer_perf=entry["derived_from_peer_perf"],
            contains_sealed_or_oos=entry["contains_sealed_or_oos"],
        )
        if restored.packed() != entry or entry["zone"] != restored.zone.value:
            raise ValueError(f"packed item {restored.item_id!r} is not in canonical form")
        return restored


_PACKED_ITEM_KEYS = frozenset(
    {
        "item_id",
        "source_kind",
        "zone",
        "provenance_tags",
        "content",
        "derived_from_peer_perf",
        "contains_sealed_or_oos",
    }
)


@dataclass(frozen=True)
class CompiledContextPack:
    snapshot_id: str
    content_sha256: str
    role: str
    task_id: str
    context_mode: str
    items: list[dict[str, Any]]
    excluded_item_ids: list[str]
    inherited_exposure_refs: list[str]


def _item_json(entry: dict[str, Any]) -> str:
    return json.dumps(entry, sort_keys=True, ensure_ascii=False, allow_nan=False)


def estimate_tokens(entry: dict[str, Any]) -> int:
    """Conservative tokenizer-free estimate: UTF-8 bytes of the item JSON divided by 3."""
    return max(1, len(_item_json(entry).encode("utf-8")) // 3)


def pack_content_sha256(
    *,
    role: str,
    task_id: str,
    context_mode: str,
    items: list[dict[str, Any]],
    excluded_item_ids: list[str],
    inherited_exposure_refs: list[str],
) -> str:
    return canonical_json_hash(
        {
            "role": role,
            "task_id": task_id,
            "context_mode": context_mode,
            "items": items,
            "excluded_item_ids": excluded_item_ids,
            "inherited_exposure_refs": inherited_exposure_refs,
        }
    )


def _content_labels(content: dict[str, Any]) -> tuple[list[Pattern], list[Pattern]]:
    """Token labels from structured ``content``: (present keys, provenance metadata values).

    Only dict keys and the string values of metadata keys (``zone``, ``source_kind``,
    ``provenance_tags``, ...) are labelled; free-text prose values are never tokenized.
    """
    keys: list[Pattern] = []
    values: list[Pattern] = []
    stack: list[Any] = [content]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for raw_key, value in node.items():
                key = _tokens(str(raw_key))
                if value is not None and (value is not False or key not in _FALSE_DISCLAIMER_KEYS):
                    keys.append(key)
                if "_".join(key) in _META_VALUE_KEYS:
                    texts = value if isinstance(value, (list, tuple)) else [value]
                    values.extend(_tokens(text) for text in texts if isinstance(text, str))
                stack.append(value)
        elif isinstance(node, (list, tuple)):
            stack.extend(node)
    return keys, values


def _matches(labels: Iterable[Pattern], patterns: frozenset[Pattern]) -> bool:
    """Whether any label contains any pattern as a contiguous token run."""
    for label in labels:
        for pattern in patterns:
            width = len(pattern)
            if any(label[i : i + width] == pattern for i in range(len(label) - width + 1)):
                return True
    return False


def exclusion_reasons(item: ContextItem, *, role: str, context_mode: str) -> list[str]:
    """Every rule that bars ``item`` from a pack for this role and mode (empty if admissible)."""
    kind = item.source_kind.strip().upper()
    content_keys, content_values = _content_labels(item.content)
    labels = [
        _tokens(item.source_kind),
        *(_tokens(tag) for tag in item.provenance_tags),
        *content_keys,
        *content_values,
    ]
    peer_derived = item.derived_from_peer_perf or _matches(labels, _PEER_PERF)
    reasons: list[str] = []
    if item.contains_sealed_or_oos or item.zone is ZoneId.ZONE_B or _matches(labels, _SEALED):
        reasons.append("ZONE_B_OOS_PASS_BIT_FIREWALL")
    if _matches(labels, _SECRET) or any(key in _SECRET_EXACT_KEYS for key in content_keys):
        reasons.append("SECRET_CREDENTIAL_EXPRESSION_FIREWALL")
    if context_mode == "WQ":
        if item.zone is not ZoneId.ZONE_C or _matches(labels, _OWN_PRIVATE):
            reasons.append("WQ_EXCLUDES_OWN_PRIVATE")
    elif (
        role == "DIRECTOR"
        and kind == _WQ_SHARED_FOR_DIRECTOR
        and item.zone is ZoneId.ZONE_C
        and context_mode in _WQ_SUMMARY_MODES
    ):
        if _matches(labels, _WQ_SUMMARY_BARRED):
            reasons.append("DIRECTOR_WQ_SUMMARY_NOT_VETTED")
    elif item.zone is ZoneId.ZONE_C or _matches(labels, _WQ_MARKERS):
        reasons.append("OWN_EXCLUDES_WQ_ZONE")
    if context_mode == "FRESH" and (peer_derived or _matches(labels, _FRESH)):
        reasons.append("FRESH_PEER_PERF_PROVENANCE")
    if role == "ENGINEER" and (peer_derived or _matches(labels, _ENGINEER)):
        reasons.append("ENGINEER_EXCLUDES_OTHER_PERF_AND_NARRATIVE")
    if context_mode == "BLIND_AUDIT" and (peer_derived or _matches(labels, _BLIND)):
        reasons.append("BLIND_AUDIT_EXCLUDES_SELF_ASSESS_AND_RANKING")
    if context_mode == "RETROSPECTIVE" and _matches(labels, _RETRO):
        reasons.append("RETROSPECTIVE_EXCLUDES_EVALUATION_OUTCOMES")
    if context_mode == "CROSS_RESEARCH" and _matches(labels, _RANKING):
        reasons.append("CROSS_RESEARCH_EXCLUDES_UNRELATED_RANKING")
    return reasons


def _validate_scope(role: str, task_id: str, context_mode: str) -> None:
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}; expected one of {sorted(ROLES)}")
    _nonblank(task_id, "task_id")
    if context_mode not in CONTEXT_MODES:
        raise ValueError(
            f"unknown context_mode {context_mode!r}; expected one of {sorted(CONTEXT_MODES)}"
        )


def _exposure_refs(items: list[ContextItem]) -> list[str]:
    refs = {
        ref.strip()
        for item in items
        for tag in item.provenance_tags
        for key, sep, ref in [tag.partition(":")]
        if sep and key.strip().lower() == _EXPOSURE_TAG and ref.strip()
    }
    return sorted(refs)


class ContextCompiler:
    def compile(
        self,
        *,
        role: str,
        task_id: str,
        context_mode: ContextMode,
        candidates: list[ContextItem],
        token_budget: int = 8000,
        strict: bool = False,
    ) -> CompiledContextPack:
        _validate_scope(role, task_id, context_mode)
        if isinstance(token_budget, bool) or not isinstance(token_budget, int) or token_budget < 1:
            raise ValueError(f"token_budget must be a positive int, got {token_budget!r}")
        seen: set[str] = set()
        for candidate in candidates:
            if not isinstance(candidate, ContextItem):
                raise TypeError(f"candidates must be ContextItem instances, got {candidate!r}")
            if candidate.item_id in seen:
                raise ValueError(f"duplicate item_id {candidate.item_id!r} in candidates")
            seen.add(candidate.item_id)

        excluded: list[str] = []
        violations: list[str] = []
        admitted: list[ContextItem] = []
        for candidate in candidates:
            reasons = exclusion_reasons(candidate, role=role, context_mode=context_mode)
            if reasons:
                excluded.append(candidate.item_id)
                violations.append(f"{candidate.item_id}: {', '.join(reasons)}")
            else:
                admitted.append(candidate)
        if strict and violations:
            raise ContextContaminationError(
                f"{role}/{context_mode} context for {task_id} received barred items: "
                + "; ".join(violations)
            )

        ranked = sorted(
            enumerate(admitted),
            key=lambda pair: (
                _PRIORITY.get(pair[1].source_kind.strip().upper(), _UNRANKED_PRIORITY),
                pair[0],
            ),
        )
        kept: list[ContextItem] = []
        entries: list[dict[str, Any]] = []
        used = 0
        overflow = False
        for _, candidate in ranked:
            entry = candidate.packed()
            cost = estimate_tokens(entry)
            overflow = overflow or used + cost > token_budget
            if overflow:
                # Strict priority: once an item does not fit, nothing ranked below it enters.
                if _PRIORITY.get(candidate.source_kind.strip().upper()) == 0:
                    raise BudgetExceededError(
                        f"policy/spec item {candidate.item_id} does not fit token_budget "
                        f"{token_budget} (needs {cost}, used {used})"
                    )
                excluded.append(candidate.item_id)
                continue
            used += cost
            kept.append(candidate)
            entries.append(entry)

        excluded_ids = sorted(excluded)
        exposure = _exposure_refs(kept)
        digest = pack_content_sha256(
            role=role,
            task_id=task_id,
            context_mode=context_mode,
            items=entries,
            excluded_item_ids=excluded_ids,
            inherited_exposure_refs=exposure,
        )
        return CompiledContextPack(
            snapshot_id=f"ctx-{digest[:24]}",
            content_sha256=digest,
            role=role,
            task_id=task_id,
            context_mode=context_mode,
            items=entries,
            excluded_item_ids=excluded_ids,
            inherited_exposure_refs=exposure,
        )

    @staticmethod
    def verify_pack(pack: CompiledContextPack) -> None:
        """Re-check a pack before use: structure, hash binding and every isolation rule.

        Fails closed: ``ContextPackIntegrityError`` (a ``ValueError``) for a malformed,
        forged or mismatched pack and ``ContextContaminationError`` for a barred item.
        """
        if not isinstance(pack, CompiledContextPack):
            raise ContextPackIntegrityError(
                f"expected a CompiledContextPack, got {type(pack).__name__}"
            )
        try:
            _validate_scope(pack.role, pack.task_id, pack.context_mode)
        except TypeError as exc:
            raise ContextPackIntegrityError(f"context pack scope is malformed: {exc}") from exc
        for name in ("items", "excluded_item_ids", "inherited_exposure_refs"):
            if not isinstance(getattr(pack, name), list):
                raise ContextPackIntegrityError(f"context pack {name} must be a list")
        for name in ("excluded_item_ids", "inherited_exposure_refs"):
            values = getattr(pack, name)
            if not all(isinstance(value, str) and value.strip() for value in values):
                raise ContextPackIntegrityError(f"context pack {name} must hold non-blank strings")
            if values != sorted(set(values)):
                raise ContextPackIntegrityError(f"context pack {name} must be sorted and unique")
        if not isinstance(pack.snapshot_id, str) or not isinstance(pack.content_sha256, str):
            raise ContextPackIntegrityError(
                "context pack snapshot_id/content_sha256 must be strings"
            )
        try:
            expected = pack_content_sha256(
                role=pack.role,
                task_id=pack.task_id,
                context_mode=pack.context_mode,
                items=pack.items,
                excluded_item_ids=pack.excluded_item_ids,
                inherited_exposure_refs=pack.inherited_exposure_refs,
            )
        except (TypeError, ValueError) as exc:
            raise ContextPackIntegrityError(
                f"context pack {pack.snapshot_id} is not plain JSON"
            ) from exc
        if expected != pack.content_sha256 or pack.snapshot_id != f"ctx-{expected[:24]}":
            raise ContextPackIntegrityError(
                f"context pack {pack.snapshot_id}: content_sha256 does not match its contents"
            )

        restored: list[ContextItem] = []
        for entry in pack.items:
            try:
                restored.append(ContextItem.from_packed(entry))
            except TypeError as exc:
                raise ContextPackIntegrityError(f"context pack {pack.snapshot_id}: {exc}") from exc
        item_ids = [candidate.item_id for candidate in restored]
        if len(set(item_ids)) != len(item_ids):
            raise ContextPackIntegrityError(
                f"context pack {pack.snapshot_id} has duplicate item_ids"
            )
        if not set(item_ids).isdisjoint(pack.excluded_item_ids):
            raise ContextPackIntegrityError(
                f"context pack {pack.snapshot_id} both admits and excludes an item"
            )
        if pack.inherited_exposure_refs != _exposure_refs(restored):
            raise ContextPackIntegrityError(
                f"context pack {pack.snapshot_id}: inherited_exposure_refs do not match "
                "the exposure tags of its items"
            )
        for candidate in restored:
            reasons = exclusion_reasons(candidate, role=pack.role, context_mode=pack.context_mode)
            if reasons:
                raise ContextContaminationError(
                    f"context pack {pack.snapshot_id} carries barred item "
                    f"{candidate.item_id}: {', '.join(reasons)}"
                )
