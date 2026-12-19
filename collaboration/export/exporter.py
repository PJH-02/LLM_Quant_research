"""Immutable Research Export writer for the private Git exchange (07 §3; 04 §4; UD-02)."""

from __future__ import annotations

import html
import json
import re
import unicodedata
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path
from typing import Any, Final
from urllib.parse import unquote

from collaboration.schema.export_models import (
    ArtifactVerificationError,
    ExchangePathError,
    ExportBlockedError,
    ExportConflictError,
    Namespace,
    NamespaceMismatchError,
    PeerAcl,
    PeerNotAllowedError,
    ResearchExport,
    RestrictedContentError,
    load_peer_acl,
)
from core.contracts import canonical_json_hash

__all__ = [
    "ENVELOPE_VERSION",
    "SHAREABLE_EVALUATION_SCOPES",
    "build_envelope",
    "export_research_record",
    "find_restricted_content",
    "find_sensitive_markers",
    "prepare_exchange_dir",
    "verify_artifacts",
]

ENVELOPE_VERSION: Final = "1.0"
_EXPORT_DIR: Final = "export"
# 04 §3-4: development scopes are shared; AUDIT_PENDING, PROSPECTIVE and every Zone B or
# unlisted scope need an approved release, which this exchange does not carry.
SHAREABLE_EVALUATION_SCOPES: Final = frozenset(
    {"DISCOVERY", "ADAPTIVE_DEV", "LOCKED_HISTORICAL", "INTERNAL_ROBUSTNESS_GATE"}
)
# 04 §4: stage 4/5 metrics never reach the shared development area.
_MAX_SHAREABLE_STAGE: Final = 3
_RESTRICTED_REF_TOKENS: Final = (
    "unreleased",
    "sealed",
    "zoneb",
    "vault",
    "prospective",
    "restricted",
    "private",
)
_DECODE_ROUNDS: Final = 4

# Secrets, credentials, personal data, sealed evaluation data and unseal switches never leave
# the local ledger. Rules run on NFKC-normalized, percent/HTML-decoded, casefolded text; each
# marker name comes from exactly one rule.
_SENSITIVE_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("bearer_token", re.compile(r"bearer\s+[a-z0-9._~+/=-]{8,}")),
    ("token_assignment", re.compile(r"\btoken\s*[:=]")),
    ("aws_access_key", re.compile(r"\bakia[0-9a-z]{16}\b")),
    ("api_token", re.compile(r"\bsk-[a-z0-9_-]{20,}")),
    ("sealed_data_path", re.compile(r"data/sealed|quantresearch_zoneb_vault|sealed_20[0-9]{2}")),
    ("pii_email", re.compile(r"[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+")),
    ("pii_national_id", re.compile(r"\b[0-9]{6}-[1-4][0-9]{6}\b")),
)
# Matched against the same text with every separator removed ("api key" -> "apikey").
_COMPACT_MARKERS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("password", ("password", "passwd", "passphrase")),
    ("fernet", ("fernet",)),
    ("cookie", ("cookie",)),
    ("zone_b_sealed", ("zonebsealed",)),
    ("alpha_unseal", ("alphaunseal",)),
    ("api_key", ("apikey",)),
    ("access_token", ("accesstoken", "refreshtoken", "authtoken", "sessiontoken", "apitoken")),
    ("secret", ("secret",)),
    ("credential", ("credential",)),
    ("private_key", ("privatekey",)),
    ("pii_contact", ("contact", "phone", "email")),
)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        found: list[str] = []
        for key, item in value.items():
            found.extend(_strings(key))
            found.extend(_strings(item))
        return found
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _strings(item)]
    return []


def _decoded(text: str) -> tuple[str, bool]:
    """NFKC, percent- and HTML-decoded text; False when decoding never settles."""
    current = unicodedata.normalize("NFKC", text)
    for _ in range(_DECODE_ROUNDS):
        decoded = unicodedata.normalize("NFKC", html.unescape(unquote(current)))
        if decoded == current:
            return current, True
        current = decoded
    return current, False


def _normalized(text: str) -> tuple[str, str, bool]:
    decoded, settled = _decoded(text)
    visible = "".join(ch for ch in decoded if unicodedata.category(ch) != "Cf")
    lowered = visible.replace("\\", "/").casefold()
    return lowered, re.sub(r"[\W_]+", "", lowered), settled


def find_sensitive_markers(value: Any) -> list[str]:
    """Names of sensitive patterns found in any key or string value, sorted."""
    found: set[str] = set()
    for text in _strings(value):
        lowered, compact, settled = _normalized(text)
        if not settled:
            found.add("encoding_obfuscation")
        found.update(name for name, pattern in _SENSITIVE_PATTERNS if pattern.search(lowered))
        found.update(
            name for name, needles in _COMPACT_MARKERS if any(n in compact for n in needles)
        )
    return sorted(found)


def find_restricted_content(record: ResearchExport) -> list[str]:
    """Reasons the record's evaluation content may not be shared (04 §4), in check order."""
    evaluation = record.evaluation
    if evaluation is None:
        return []
    problems: list[str] = []
    if evaluation.scope not in SHAREABLE_EVALUATION_SCOPES:
        problems.append(f"evaluation.scope {evaluation.scope!r} is not a shareable scope")
    if evaluation.stage > _MAX_SHAREABLE_STAGE:
        problems.append(f"evaluation.stage {evaluation.stage} results are restricted")
    refs = (("metrics_ref", evaluation.metrics_ref), ("trials_ref", evaluation.trials_ref))
    for label, ref in refs:
        if ref is None:
            continue
        compact_ref = _normalized(ref)[1]
        tokens = [token for token in _RESTRICTED_REF_TOKENS if token in compact_ref]
        if tokens:
            problems.append(f"evaluation.{label} {ref!r} names restricted content {tokens}")
    return problems


def build_envelope(record: ResearchExport) -> dict[str, Any]:
    """Wrap the record with the hash an importer verifies before trusting it."""
    payload = record.model_dump(mode="json")
    return {
        "envelope_version": ENVELOPE_VERSION,
        "record": payload,
        "record_sha256": canonical_json_hash(payload),
    }


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def prepare_exchange_dir(acl: PeerAcl, namespace: Namespace, parts: Iterable[str]) -> Path:
    """Create ``<exchange>/<parts...>`` as plain directories of the namespace's exchange.

    The registered roots are resolved and checked disjoint when the ACL loads; below the
    root every existing component must be a real directory, never a symlink or junction, so
    the returned path cannot be redirected into the other namespace or anywhere else.
    """
    current = acl.exchange_dir(namespace)
    for part in parts:
        current = current / part
        if _is_link(current):
            raise ExchangePathError(f"{current} is a symlink or junction")
        if current.exists() and not current.is_dir():
            raise ExchangePathError(f"{current} exists and is not a directory")
        current.mkdir(exist_ok=True)
    return current


def _artifact_digest(path: Path) -> tuple[int, str]:
    digest = sha256()
    size = 0
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def verify_artifacts(record: ResearchExport, acl: PeerAcl) -> None:
    """Check each artifact against the trusted store ``<store>/<researcher>/<run>/v<n>/<id>``.

    Raises ``ArtifactVerificationError`` naming the reason; with no registered store for the
    namespace, artifacts cannot be verified and the record is refused (fail closed).
    """
    if not record.artifacts:
        return
    store = acl.artifact_dir(record.namespace)
    if store is None:
        raise ArtifactVerificationError(
            "ARTIFACT_UNVERIFIABLE", f"no artifact store is registered for {record.namespace}"
        )
    run_dir = store / record.researcher_id / record.run_id / f"v{record.version}"
    for artifact in record.artifacts:
        path = run_dir / artifact.object_id
        steps = (store / record.researcher_id, run_dir.parent, run_dir, path)
        if any(_is_link(step) for step in steps):
            raise ArtifactVerificationError(
                "ARTIFACT_PATH_INVALID", f"{path} passes a symlink or junction"
            )
        if not path.is_file():
            raise ArtifactVerificationError("ARTIFACT_MISSING", f"{path} is not a file")
        try:
            size, digest = _artifact_digest(path)
        except OSError as exc:
            raise ArtifactVerificationError("ARTIFACT_UNREADABLE", f"{path}: {exc}") from exc
        if size != artifact.bytes:
            raise ArtifactVerificationError(
                "ARTIFACT_SIZE_MISMATCH", f"{path} has {size} bytes, declared {artifact.bytes}"
            )
        if digest != artifact.sha256:
            raise ArtifactVerificationError(
                "ARTIFACT_HASH_MISMATCH", f"{path} hashes to {digest}, declared {artifact.sha256}"
            )


def export_research_record(record: ResearchExport, *, exchange_root: Path, acl_path: Path) -> Path:
    """Write ``record`` once to ``<exchange_root>/export/<researcher_id>/<run_id>_v<n>.json``.

    1. Check the peer ACL and that ``exchange_root`` is the registered repository of the
       record's namespace (OWN_DEV and WQ_COMMERCIAL never mix).
    2. Refuse restricted evaluation content, secrets, personal data, sealed Zone B data and
       API keys, and artifacts that do not match the trusted store; nothing is written.
    3. Create the versioned file exclusively under real directories of that exchange: an
       existing file is never overwritten, and a new version requires its predecessor.
    """
    if not isinstance(record, ResearchExport):
        raise TypeError(f"record must be a ResearchExport, got {type(record).__name__}")
    # model_construct() can build an instance that skipped validation.
    record = ResearchExport.model_validate(record.model_dump(mode="python"))
    acl = load_peer_acl(acl_path)
    exchange_namespace = acl.namespace_of(exchange_root)
    if exchange_namespace is None:
        raise ExportBlockedError(f"{exchange_root} is not a registered exchange repository")
    if exchange_namespace != record.namespace:
        raise NamespaceMismatchError(
            f"record namespace {record.namespace} cannot be exported to the "
            f"{exchange_namespace} exchange"
        )
    if not acl.is_allowed(record.researcher_id):
        raise PeerNotAllowedError(
            f"researcher {record.researcher_id!r} is not permitted by the peer ACL"
        )
    restricted = find_restricted_content(record)
    if restricted:
        raise RestrictedContentError("; ".join(restricted))
    envelope = build_envelope(record)
    markers = find_sensitive_markers(envelope["record"])
    if markers:
        raise ExportBlockedError(f"record contains sensitive markers: {', '.join(markers)}")
    verify_artifacts(record, acl)

    researcher_dir = prepare_exchange_dir(
        acl, exchange_namespace, (_EXPORT_DIR, record.researcher_id)
    )
    target = researcher_dir / record.file_name
    if record.version > 1:
        previous = researcher_dir / f"{record.run_id}_v{record.version - 1}.json"
        if _is_link(previous) or not previous.is_file():
            raise ExportConflictError(
                f"{target.name} supersedes {previous.name}, which has not been exported"
            )
    text = json.dumps(envelope, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    try:
        handle = target.open("x", encoding="utf-8", newline="\n")
    except FileExistsError as exc:
        raise ExportConflictError(
            f"{target} already exists; publish a new version that supersedes it"
        ) from exc
    try:
        with handle:
            handle.write(text)
    except BaseException:
        target.unlink()
        raise
    return target
