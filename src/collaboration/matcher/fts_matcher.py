"""Cross-research matcher MVP: tags -> canonical spec hash -> SQLite FTS5 (07 §4, D-07).

LLM semantic matching and dev signal behaviour comparison are Deferred. Results are advisory
inputs to Triage de-duplication and never change Research Map cells.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from typing import Any, Final

from collaboration.schema.export_models import ResearchExport
from core.schemas import HypothesisCard
from research.hypothesis.registration import compute_spec_hash

__all__ = ["TAG_DIMENSIONS", "FTSPeerMatcher", "candidate_from_export", "card_tags"]

TAG_DIMENSIONS: Final[tuple[str, ...]] = ("mechanism", "input", "time", "action", "falsification")
_CANDIDATE_KEYS: Final = frozenset({"candidate_id", "tags", "spec_hash", "text"})
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
_OPPOSITE_ACTIONS: Final[frozenset[frozenset[str]]] = frozenset(
    frozenset(pair)
    for pair in (
        ("reversal", "continuation"),
        ("reversal", "momentum"),
        ("mean_reversion", "trend_following"),
        ("positive", "negative"),
        ("long", "short"),
        ("buy", "sell"),
        ("up", "down"),
        ("increase", "decrease"),
    )
)
_STOPWORDS: Final = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "are", "was", "were",
        "has", "have", "its", "not", "but", "then", "than", "when", "which", "while",
    }
)  # fmt: skip


def _tag(value: str) -> str:
    return re.sub(r"[^\w]+", "_", value.casefold()).strip("_")


def _tag_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _tag_set(values: list[str]) -> frozenset[str]:
    return frozenset(tag for tag in (_tag(value) for value in values) if tag)


def card_tags(card: HypothesisCard) -> dict[str, frozenset[str]]:
    """Mechanism, input, time, action and falsification tags of a Card."""
    mechanism = card.mechanism
    estimand = card.primary_estimand
    mechanism_values = _tag_values(mechanism.get("family")) + _tag_values(
        mechanism.get("mechanism")
    )
    if card.map_cell is not None:
        mechanism_values += _tag_values(card.map_cell.get("mechanism_family"))
    inputs = _tag_values(mechanism.get("inputs"))
    for requirement in card.data_requirements:
        inputs += _tag_values(requirement.get("field")) + _tag_values(requirement.get("fields"))
    return {
        "mechanism": _tag_set(mechanism_values),
        "input": _tag_set(inputs),
        "time": _tag_set(_tag_values(estimand.get("horizon"))),
        "action": _tag_set(_tag_values(estimand.get("direction"))),
        "falsification": _tag_set([card.falsification]),
    }


def _flatten_text(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _flatten_text(item)]
    if isinstance(value, list):
        return [text for item in value for text in _flatten_text(item)]
    return []


def _card_text(card: HypothesisCard) -> str:
    parts = _flatten_text(card.mechanism) + _flatten_text(card.return_source)
    parts += [card.falsification, card.minimal_trade_representation]
    return " ".join(parts)


def candidate_from_export(record: ResearchExport) -> dict[str, Any]:
    """Matcher candidate for a peer Research Export, keyed by its record key."""
    hypothesis = record.hypothesis
    tags = {
        "mechanism": [_tag(hypothesis.family), _tag(hypothesis.mechanism)],
        "input": [_tag(value) for value in hypothesis.inputs],
        "time": [_tag(hypothesis.horizon)],
        "action": [_tag(hypothesis.expected_direction)],
        "falsification": [_tag(hypothesis.falsification)],
    }
    text = " ".join(
        [hypothesis.family, hypothesis.mechanism, *hypothesis.inputs, hypothesis.falsification]
    )
    return {
        "candidate_id": record.record_key,
        "tags": tags,
        "spec_hash": hypothesis.spec_hash,
        "text": text,
    }


def _validated(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    checked: list[dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise TypeError("each candidate must be a mapping")
        extra = set(candidate) - _CANDIDATE_KEYS
        if extra:
            raise ValueError(f"candidate has unexpected keys {sorted(extra)}")
        candidate_id = candidate.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise ValueError("candidate_id must be a non-blank string")
        if candidate_id in seen:
            raise ValueError(f"duplicate candidate_id {candidate_id!r}")
        seen.add(candidate_id)
        raw_tags = candidate.get("tags", {})
        if not isinstance(raw_tags, dict):
            raise TypeError(f"{candidate_id}: tags must be a mapping")
        unknown = set(raw_tags) - set(TAG_DIMENSIONS)
        if unknown:
            raise ValueError(f"{candidate_id}: unknown tag dimensions {sorted(unknown)}")
        tags: dict[str, frozenset[str]] = {}
        for dimension in TAG_DIMENSIONS:
            values = raw_tags.get(dimension, [])
            if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
                raise ValueError(f"{candidate_id}: tags.{dimension} must be a list of strings")
            tags[dimension] = _tag_set(values)
        spec_hash = candidate.get("spec_hash")
        if spec_hash is not None and (
            not isinstance(spec_hash, str) or not _SHA256.fullmatch(spec_hash)
        ):
            raise ValueError(f"{candidate_id}: spec_hash must be a lowercase SHA-256 hex digest")
        text = candidate.get("text", "")
        if not isinstance(text, str):
            raise TypeError(f"{candidate_id}: text must be a string")
        body = " ".join([text, *(tag for dim in TAG_DIMENSIONS for tag in sorted(tags[dim]))])
        checked.append({"id": candidate_id, "tags": tags, "spec_hash": spec_hash, "body": body})
    return checked


def _jaccard(left: frozenset[str], right: frozenset[str]) -> float | None:
    if not left or not right:
        return None
    return len(left & right) / len(left | right)


def _opposite(left: frozenset[str], right: frozenset[str]) -> bool:
    return any(frozenset((a, b)) in _OPPOSITE_ACTIONS for a in left for b in right)


def _fts_terms(bodies: list[str]) -> list[frozenset[str]]:
    """Per-document term sets produced by the SQLite FTS5 porter/unicode61 tokenizer."""
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute(
            "CREATE VIRTUAL TABLE docs USING fts5(body, tokenize='porter unicode61')"
        )
        connection.execute("CREATE VIRTUAL TABLE docs_terms USING fts5vocab(docs, 'instance')")
        connection.executemany(
            "INSERT INTO docs (rowid, body) VALUES (?, ?)",
            [(index + 1, body) for index, body in enumerate(bodies)],
        )
        terms: list[set[str]] = [set() for _ in bodies]
        for term, doc in connection.execute("SELECT term, doc FROM docs_terms"):
            if len(term) >= 3 and term not in _STOPWORDS:
                terms[int(doc) - 1].add(str(term))
    return [frozenset(found) for found in terms]


class FTSPeerMatcher:
    """D-07 matcher: tags, then canonical spec hash, then SQLite FTS5 when tags cannot decide."""

    def __init__(self, *, min_fts_term_overlap: float = 0.5) -> None:
        if not 0.0 < min_fts_term_overlap <= 1.0:
            raise ValueError("min_fts_term_overlap must be in (0, 1]")
        self._min_fts_term_overlap = min_fts_term_overlap

    def match(self, card: HypothesisCard, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Label each candidate exact_duplicate | variant | same_mechanism | contradictory |
        unrelated, in candidate order."""
        checked = _validated(candidates)
        own_tags = card_tags(card)
        own_hash = compute_spec_hash(card)
        fts_terms = _fts_terms([_card_text(card)] + [item["body"] for item in checked])
        card_terms = fts_terms[0]
        results: list[dict[str, Any]] = []
        for item, terms in zip(checked, fts_terms[1:], strict=True):
            tags: dict[str, frozenset[str]] = item["tags"]
            overlap = {dim: _jaccard(own_tags[dim], tags[dim]) for dim in TAG_DIMENSIONS}
            spec_match = item["spec_hash"] == own_hash
            fts_overlap: float | None = None
            if spec_match:
                label, stage = "exact_duplicate", "SPEC_HASH"
            elif own_tags["mechanism"] and tags["mechanism"]:
                stage = "TAGS"
                if not own_tags["mechanism"] & tags["mechanism"]:
                    label = "unrelated"
                elif _opposite(own_tags["action"], tags["action"]):
                    label = "contradictory"
                elif overlap["input"] and overlap["time"]:
                    label = "variant"
                else:
                    label = "same_mechanism"
            else:
                stage = "FTS5"
                smaller = min(len(card_terms), len(terms))
                fts_overlap = len(card_terms & terms) / smaller if smaller else 0.0
                hit = fts_overlap >= self._min_fts_term_overlap
                label = "same_mechanism" if hit else "unrelated"
            results.append(
                {
                    "candidate_id": item["id"],
                    "label": label,
                    "stage": stage,
                    "spec_hash_match": spec_match,
                    "tag_overlap": overlap,
                    "fts_term_overlap": fts_overlap,
                    "advisory_only": True,
                }
            )
        return results
