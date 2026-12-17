"""Provenance-aware context packs: who may see what (11 §8, H04, P18).

The compiler is a trusted, deterministic filter between candidate evidence and a prompt.
Zone B, OOS, PASS-bit and Shadow/LIVE status never reach a pack, in any mode. Mode and
role rules then strip peer-performance provenance (FRESH), other candidates' performance
(ENGINEER), self-assessment and rankings (BLIND_AUDIT), evaluation outcomes
(RETROSPECTIVE) and Own-private material (WQ). With ``strict=True`` any such candidate is
a caller bug and raises; otherwise it is dropped and its ID recorded.
"""

from __future__ import annotations

import json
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

# Firewall: never admissible in any mode (H04, P18, 04 §3).
_SEALED_KINDS = frozenset(
    {"ZONE_B_SEALED", "OOS_PASS_FAIL", "SHADOW_LIVE_STATUS", "STAGE4_RESULT", "STAGE5_RESULT"}
)
_SEALED_TAGS = frozenset(
    {
        "zone_b",
        "zone_b_sealed",
        "sealed",
        "oos",
        "oos_pass_fail",
        "pass_fail",
        "pass_bit",
        "held_out",
        "shadow_live",
        "shadow_live_status",
        "live_status",
        "stage4",
        "stage5",
    }
)

# Performance rankings shared by several isolation rules.
_RANKING_KINDS = frozenset({"LEADERBOARD", "DEV_PERF_RANKING", "STRATEGY_RANKING", "PEER_SCORE"})
_RANKING_TAGS = frozenset({"leaderboard", "perf_ranking", "ranking"})

_FRESH_KINDS = _RANKING_KINDS | {"PEER_RESULT", "DEV_PERF_SUMMARY"}
_FRESH_TAGS = _RANKING_TAGS | {"derived_from_peer_perf", "peer_perf", "peer_priority"}

_ENGINEER_KINDS = _FRESH_KINDS | {"OTHER_CARD_PERF", "RESEARCHER_NARRATIVE", "DEV_NARRATIVE"}
_ENGINEER_TAGS = _RANKING_TAGS | {"other_card_perf", "narrative", "peer_perf"}

_BLIND_KINDS = _RANKING_KINDS | {
    "AUTHOR_SELF_ASSESS",
    "PEER_RESULT",
    "OTHER_CARD_PERF",
    "DEV_PERF_SUMMARY",
}
_BLIND_TAGS = _RANKING_TAGS | {"author_self_assess", "self_assessment", "performance"}

_RETRO_KINDS = _RANKING_KINDS | {"PASS_FAIL_DERIVED", "VERDICT_OUTCOME", "EVAL_PERF"}
_RETRO_TAGS = _RANKING_TAGS | {"pass_fail_derived", "verdict_derived", "success_id", "eval_perf"}

_OWN_PRIVATE_TAGS = frozenset({"own", "own_private"})
_WQ_SHARED_FOR_DIRECTOR = "WQ_SUMMARY"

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
    def from_packed(cls, entry: dict[str, Any]) -> ContextItem:
        tags = entry.get("provenance_tags")
        return cls(
            item_id=entry.get("item_id"),  # type: ignore[arg-type]
            source_kind=entry.get("source_kind"),  # type: ignore[arg-type]
            zone=entry.get("zone"),  # type: ignore[arg-type]
            provenance_tags=tuple(tags) if isinstance(tags, list) else tags,  # type: ignore[arg-type]
            content=entry.get("content"),  # type: ignore[arg-type]
            derived_from_peer_perf=entry.get("derived_from_peer_perf"),  # type: ignore[arg-type]
            contains_sealed_or_oos=entry.get("contains_sealed_or_oos"),  # type: ignore[arg-type]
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


def _tag_keys(tags: Iterable[str]) -> set[str]:
    """Normalized tag keys: ``"Exposure:EXP-1"`` -> ``"exposure"``."""
    return {tag.split(":", 1)[0].strip().lower() for tag in tags}


def _flagged(kind: str, keys: set[str], kinds: frozenset[str], tags: frozenset[str]) -> bool:
    return kind in kinds or not keys.isdisjoint(tags)


def exclusion_reasons(item: ContextItem, *, role: str, context_mode: str) -> list[str]:
    """Every rule that bars ``item`` from a pack for this role and mode (empty if admissible)."""
    kind = item.source_kind.strip().upper()
    keys = _tag_keys(item.provenance_tags)
    reasons: list[str] = []
    if (
        item.contains_sealed_or_oos
        or item.zone is ZoneId.ZONE_B
        or _flagged(kind, keys, _SEALED_KINDS, _SEALED_TAGS)
    ):
        reasons.append("ZONE_B_OOS_PASS_BIT_FIREWALL")
    if context_mode == "WQ":
        if (
            item.zone is not ZoneId.ZONE_C
            or kind.startswith("OWN_")
            or any(key == "own" or key.startswith("own_") for key in keys)
        ):
            reasons.append("WQ_EXCLUDES_OWN_PRIVATE")
    elif item.zone is ZoneId.ZONE_C and not (
        role == "DIRECTOR" and kind == _WQ_SHARED_FOR_DIRECTOR
    ):
        reasons.append("OWN_EXCLUDES_WQ_ZONE")
    if context_mode == "FRESH" and (
        item.derived_from_peer_perf or _flagged(kind, keys, _FRESH_KINDS, _FRESH_TAGS)
    ):
        reasons.append("FRESH_PEER_PERF_PROVENANCE")
    if role == "ENGINEER" and _flagged(kind, keys, _ENGINEER_KINDS, _ENGINEER_TAGS):
        reasons.append("ENGINEER_EXCLUDES_OTHER_PERF_AND_NARRATIVE")
    if context_mode == "BLIND_AUDIT" and _flagged(kind, keys, _BLIND_KINDS, _BLIND_TAGS):
        reasons.append("BLIND_AUDIT_EXCLUDES_SELF_ASSESS_AND_RANKING")
    if context_mode == "RETROSPECTIVE" and _flagged(kind, keys, _RETRO_KINDS, _RETRO_TAGS):
        reasons.append("RETROSPECTIVE_EXCLUDES_EVALUATION_OUTCOMES")
    if context_mode == "CROSS_RESEARCH" and _flagged(kind, keys, _RANKING_KINDS, _RANKING_TAGS):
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
        """Re-check a pack before use: hash binding and every isolation rule, fail closed.

        Raises ``ValueError`` for a malformed or mismatched pack and
        ``ContextContaminationError`` for a barred item.
        """
        _validate_scope(pack.role, pack.task_id, pack.context_mode)
        expected = pack_content_sha256(
            role=pack.role,
            task_id=pack.task_id,
            context_mode=pack.context_mode,
            items=pack.items,
            excluded_item_ids=pack.excluded_item_ids,
            inherited_exposure_refs=pack.inherited_exposure_refs,
        )
        if expected != pack.content_sha256 or pack.snapshot_id != f"ctx-{expected[:24]}":
            raise ValueError(
                f"context pack {pack.snapshot_id}: content_sha256 does not match its contents"
            )
        for entry in pack.items:
            restored = ContextItem.from_packed(entry)
            reasons = exclusion_reasons(restored, role=pack.role, context_mode=pack.context_mode)
            if reasons:
                raise ContextContaminationError(
                    f"context pack {pack.snapshot_id} carries barred item "
                    f"{restored.item_id}: {', '.join(reasons)}"
                )
