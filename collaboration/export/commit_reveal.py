"""Commit-reveal records for Common Research Challenges (07 §2 [V4.3])."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from collaboration.export.exporter import (
    check_exchange_target,
    prepare_exchange_dir,
    reject_export_content,
)
from collaboration.schema.export_models import (
    NAMESPACES,
    CommitRevealError,
    ExchangePathError,
    ExportBlockedError,
    Namespace,
    PeerNotAllowedError,
    StrictJSONError,
    _PathId,
    check_root_path,
    content_rejection,
    load_peer_acl,
    loads_strict,
    scan_content,
)
from core.clock import UTC_TIMESTAMP_FORMAT as _STAMP_FORMAT
from core.contracts import canonical_json_hash
from core.paths import REPO_ROOT

__all__ = [
    "DEFAULT_ACL_PATH",
    "card_commit_hash",
    "commit_challenge_hashes",
    "reveal_and_verify_challenge",
]

DEFAULT_ACL_PATH: Final = REPO_ROOT / "policies" / "peer_acl.yaml"
_PATH_ID_ADAPTER: Final = TypeAdapter(_PathId)
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
_StrictStr = Annotated[str, Field(strict=True)]
_Hash = Annotated[str, Field(strict=True, pattern=r"^[0-9a-f]{64}$")]


class _CommitRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1.1"]
    namespace: Namespace
    researcher_id: _PathId
    challenge_id: _PathId
    card_hashes: list[_Hash] = Field(min_length=1)
    committed_at_utc: _StrictStr
    commitment: _Hash


def _path_id(value: str, label: str) -> str:
    try:
        return _PATH_ID_ADAPTER.validate_python(value)
    except ValidationError as exc:
        raise ValueError(f"{label} is not a safe path identifier") from exc


def _commitment(
    namespace: str, researcher_id: str, challenge_id: str, card_hashes: list[str], stamp: str
) -> str:
    """Bind the hash set to who committed it, for which challenge, and when."""
    return canonical_json_hash(
        {
            "namespace": namespace,
            "researcher_id": researcher_id,
            "challenge_id": challenge_id,
            "card_hashes": sorted(card_hashes),
            "committed_at_utc": stamp,
        }
    )


def card_commit_hash(card: dict[str, Any]) -> str:
    """Hash of one Card as committed before the reveal (canonical, key-order independent)."""
    return canonical_json_hash(card)


def commit_challenge_hashes(
    researcher_id: str,
    challenge_id: str,
    card_hashes: list[str],
    *,
    exchange_root: Path,
    acl_path: Path = DEFAULT_ACL_PATH,
) -> Path:
    """Record the Card hashes before pulling peers' answers; an existing commit is final.

    The committer must be permitted by the peer ACL and ``exchange_root`` must be a
    registered exchange; the file goes to ``export/<researcher>/challenges/`` through
    real directories only.
    """
    _path_id(researcher_id, "researcher_id")
    _path_id(challenge_id, "challenge_id")
    reject_export_content({"researcher_id": researcher_id, "challenge_id": challenge_id})
    if not card_hashes:
        raise ValueError("a commitment needs at least one card hash")
    for value in card_hashes:
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise ValueError(f"card hash {value!r} is not a lowercase SHA-256 hex digest")
    if len(set(card_hashes)) != len(card_hashes):
        raise ValueError("card hashes contain a duplicate")
    acl = load_peer_acl(acl_path)
    namespace = acl.namespace_of(exchange_root)
    if namespace is None:
        raise ExportBlockedError(f"{exchange_root} is not a registered exchange repository")
    if not acl.is_allowed(researcher_id):
        raise PeerNotAllowedError(f"researcher {researcher_id!r} is not permitted by the peer ACL")
    ordered = sorted(card_hashes)
    stamp = datetime.now(UTC).strftime(_STAMP_FORMAT)
    record = _CommitRecord(
        schema_version="1.1",
        namespace=namespace,
        researcher_id=researcher_id,
        challenge_id=challenge_id,
        card_hashes=ordered,
        committed_at_utc=stamp,
        commitment=_commitment(namespace, researcher_id, challenge_id, ordered, stamp),
    )
    root = acl.exchange_dir(namespace)
    target = root / "export" / researcher_id / "challenges" / f"{challenge_id}.commit.json"
    text = json.dumps(record.model_dump(mode="json"), sort_keys=True, indent=2) + "\n"
    check_exchange_target(acl_path, root, namespace, researcher_id, target)
    prepare_exchange_dir(root, target)
    check_exchange_target(acl_path, root, namespace, researcher_id, target)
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


def _load_commit(commit_file: Path, acl_path: Path) -> _CommitRecord:
    acl = load_peer_acl(acl_path)
    source = commit_file.absolute()
    namespace = next(
        (
            candidate
            for candidate in NAMESPACES
            if source.is_relative_to(acl.exchange_dir(candidate))
        ),
        None,
    )
    if namespace is None:
        raise CommitRevealError(f"{commit_file} is not inside a registered exchange")
    exchange = acl.exchange_dir(namespace)
    try:
        check_root_path(exchange, source)
        raw = loads_strict(source.read_bytes())
    except (ExchangePathError, StrictJSONError) as exc:
        raise CommitRevealError(f"invalid commit file {commit_file}: {exc}") from exc
    markers = scan_content(raw)
    if rejection := content_rejection(markers):
        reason, _ = rejection
        raise CommitRevealError(f"{reason}: {', '.join(markers)}")
    try:
        stored = _CommitRecord.model_validate(raw)
    except ValidationError as exc:
        raise CommitRevealError(f"invalid commit file {commit_file}: {exc}") from exc
    try:
        datetime.strptime(stored.committed_at_utc, _STAMP_FORMAT)
    except ValueError as exc:
        raise CommitRevealError(f"{commit_file}: committed_at_utc is not a UTC timestamp") from exc
    if stored.card_hashes != sorted(set(stored.card_hashes)):
        raise CommitRevealError(f"{commit_file}: card hashes must be sorted and unique")
    expected = _commitment(
        stored.namespace,
        stored.researcher_id,
        stored.challenge_id,
        stored.card_hashes,
        stored.committed_at_utc,
    )
    if expected != stored.commitment:
        raise CommitRevealError(f"{commit_file}: commitment does not match its contents")
    if stored.namespace != namespace:
        raise CommitRevealError(f"{commit_file} is not inside the {stored.namespace} exchange")
    identity = ("export", stored.researcher_id, "challenges", f"{stored.challenge_id}.commit.json")
    if source.relative_to(exchange).parts != identity:
        raise CommitRevealError(
            f"{commit_file}: stored identity does not match its path {'/'.join(identity)}"
        )
    if not acl.is_allowed(stored.researcher_id):
        raise PeerNotAllowedError(f"researcher {stored.researcher_id!r} is not permitted")
    return stored


def reveal_and_verify_challenge(
    commit_file: Path,
    revealed_cards: list[dict[str, Any]],
    *,
    acl_path: Path = DEFAULT_ACL_PATH,
) -> tuple[bool, float]:
    """Return whether the revealed Cards are exactly the committed set, and their overlap.

    The commit must verify against its own identity, timestamp and path in a registered
    exchange. The overlap is the Jaccard ratio between the committed and revealed hash sets;
    a duplicated revealed Card makes the reveal fail even when the sets are equal.
    """
    if not revealed_cards or any(not isinstance(card, dict) or not card for card in revealed_cards):
        raise ValueError("revealed_cards must be a non-empty list of non-empty card objects")
    stored = _load_commit(commit_file, acl_path)
    committed = Counter(stored.card_hashes)
    revealed = Counter(card_commit_hash(card) for card in revealed_cards)
    union = set(committed) | set(revealed)
    overlap = len(set(committed) & set(revealed)) / len(union)
    return revealed == committed, overlap
