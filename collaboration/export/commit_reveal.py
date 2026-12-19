"""Commit-reveal records for Common Research Challenges (07 §2 [V4.3])."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from collaboration.schema.export_models import CommitRevealError
from core.contracts import canonical_json_hash

__all__ = ["card_commit_hash", "commit_challenge_hashes", "reveal_and_verify_challenge"]

_PATH_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_SHA256: Final = re.compile(r"[0-9a-f]{64}")


class _CommitRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"]
    researcher_id: str
    challenge_id: str
    card_hashes: list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]] = Field(min_length=1)
    commitment: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    committed_at_utc: str


def _path_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _PATH_ID.fullmatch(value) or value.endswith("."):
        raise ValueError(f"{label} {value!r} is not a safe path identifier")
    return value


def _commitment(card_hashes: list[str]) -> str:
    return canonical_json_hash({"card_hashes": sorted(card_hashes)})


def card_commit_hash(card: dict[str, Any]) -> str:
    """Hash of one Card as committed before the reveal (canonical, key-order independent)."""
    return canonical_json_hash(card)


def commit_challenge_hashes(
    researcher_id: str, challenge_id: str, card_hashes: list[str], *, exchange_root: Path
) -> Path:
    """Record the Card hashes before pulling peers' answers; an existing commit is final."""
    _path_id(researcher_id, "researcher_id")
    _path_id(challenge_id, "challenge_id")
    if not card_hashes:
        raise ValueError("a commitment needs at least one card hash")
    for value in card_hashes:
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise ValueError(f"card hash {value!r} is not a lowercase SHA-256 hex digest")
    if len(set(card_hashes)) != len(card_hashes):
        raise ValueError("card hashes contain a duplicate")
    ordered = sorted(card_hashes)
    record = _CommitRecord(
        schema_version="1.0",
        researcher_id=researcher_id,
        challenge_id=challenge_id,
        card_hashes=ordered,
        commitment=_commitment(ordered),
        committed_at_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    )
    target = exchange_root / "export" / researcher_id / "challenges" / f"{challenge_id}.commit.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(record.model_dump(mode="json"), sort_keys=True, indent=2) + "\n"
    try:
        handle = target.open("x", encoding="utf-8", newline="\n")
    except FileExistsError as exc:
        raise CommitRevealError(
            f"{researcher_id} already committed challenge {challenge_id}"
        ) from exc
    try:
        with handle:
            handle.write(text)
    except BaseException:
        target.unlink()
        raise
    return target


def reveal_and_verify_challenge(
    commit_file: Path, revealed_cards: list[dict[str, Any]]
) -> tuple[bool, float]:
    """Return whether the revealed Cards are exactly the committed set, and their overlap.

    The overlap is the Jaccard ratio between the committed and revealed hash sets; a
    duplicated revealed Card makes the reveal fail even when the sets are equal.
    """
    if not revealed_cards or any(not isinstance(card, dict) or not card for card in revealed_cards):
        raise ValueError("revealed_cards must be a non-empty list of non-empty card objects")
    try:
        stored = _CommitRecord.model_validate(json.loads(commit_file.read_text(encoding="utf-8")))
    except (ValueError, ValidationError) as exc:
        raise CommitRevealError(f"invalid commit file {commit_file}: {exc}") from exc
    if _commitment(stored.card_hashes) != stored.commitment:
        raise CommitRevealError(f"{commit_file}: commitment does not match its card hashes")
    committed = Counter(stored.card_hashes)
    revealed = Counter(card_commit_hash(card) for card in revealed_cards)
    union = set(committed) | set(revealed)
    overlap = len(set(committed) & set(revealed)) / len(union)
    return revealed == committed, overlap
