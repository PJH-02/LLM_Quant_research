"""Immutable Research Export writer for the private Git exchange (07 §3; UD-02)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Final

from collaboration.schema.export_models import (
    ExportBlockedError,
    ExportConflictError,
    NamespaceMismatchError,
    PeerNotAllowedError,
    ResearchExport,
    load_peer_acl,
)
from core.contracts import canonical_json_hash

__all__ = [
    "ENVELOPE_VERSION",
    "build_envelope",
    "export_research_record",
    "find_sensitive_markers",
]

ENVELOPE_VERSION: Final = "1.0"
_EXPORT_DIR: Final = "export"

# Secrets, credentials, sealed evaluation data and unseal switches never leave the local ledger.
_SENSITIVE_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("password", re.compile(r"passw(?:or)?d", re.IGNORECASE)),
    ("fernet", re.compile(r"fernet", re.IGNORECASE)),
    ("cookie", re.compile(r"cookie", re.IGNORECASE)),
    ("zone_b_sealed", re.compile(r"zone_b_sealed", re.IGNORECASE)),
    ("alpha_unseal", re.compile(r"alpha_unseal", re.IGNORECASE)),
    ("api_key", re.compile(r"api[_-]?key", re.IGNORECASE)),
    ("secret", re.compile(r"client[_-]?secret|secret[_-]?key|access[_-]?secret", re.IGNORECASE)),
    ("bearer_token", re.compile(r"bearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("api_token", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    (
        "sealed_data_path",
        re.compile(r"data/sealed|quantresearch_zoneb_vault|sealed_20[0-9]{2}", re.IGNORECASE),
    ),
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


def find_sensitive_markers(value: Any) -> list[str]:
    """Names of sensitive patterns found in any key or string value, sorted."""
    texts = [text.replace("\\", "/") for text in _strings(value)]
    return sorted(
        {name for name, pattern in _SENSITIVE_PATTERNS for text in texts if pattern.search(text)}
    )


def build_envelope(record: ResearchExport) -> dict[str, Any]:
    """Wrap the record with the hash an importer verifies before trusting it."""
    payload = record.model_dump(mode="json")
    return {
        "envelope_version": ENVELOPE_VERSION,
        "record": payload,
        "record_sha256": canonical_json_hash(payload),
    }


def export_research_record(record: ResearchExport, *, exchange_root: Path, acl_path: Path) -> Path:
    """Write ``record`` once to ``<exchange_root>/export/<researcher_id>/<run_id>_v<n>.json``.

    1. Check the peer ACL and that ``exchange_root`` is the registered repository of the
       record's namespace (OWN_DEV and WQ_COMMERCIAL never mix).
    2. Refuse secrets, sealed Zone B data and API keys with ``ExportBlockedError``.
    3. Create the versioned file exclusively: an existing file is never overwritten, and a
       new version requires the file of the version it supersedes.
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
    envelope = build_envelope(record)
    markers = find_sensitive_markers(envelope["record"])
    if markers:
        raise ExportBlockedError(f"record contains sensitive markers: {', '.join(markers)}")

    researcher_dir = acl.exchange_dir(exchange_namespace) / _EXPORT_DIR / record.researcher_id
    target = researcher_dir / record.file_name
    if record.version > 1:
        previous = researcher_dir / f"{record.run_id}_v{record.version - 1}.json"
        if not previous.is_file():
            raise ExportConflictError(
                f"{target.name} supersedes {previous.name}, which has not been exported"
            )
    text = json.dumps(envelope, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    researcher_dir.mkdir(parents=True, exist_ok=True)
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
