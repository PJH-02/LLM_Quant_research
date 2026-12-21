"""Immutable Research Export writer for the private Git exchange (07 §3; 04 §4; UD-02)."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Any, Final

from collaboration.schema.export_models import (
    ArtifactVerificationError,
    ExchangePathError,
    ExportBlockedError,
    ExportConflictError,
    Namespace,
    NamespaceMismatchError,
    PeerNotAllowedError,
    ResearchExport,
    RestrictedContentError,
    check_path_length,
    check_root_path,
    check_root_set_at_use,
    content_rejection,
    load_peer_acl,
    scan_content,
)
from core.contracts import canonical_json_hash

ENVELOPE_VERSION: Final = "1.0"
SHAREABLE_EVALUATION_SCOPES: Final = frozenset(
    {"DISCOVERY", "ADAPTIVE_DEV", "LOCKED_HISTORICAL", "INTERNAL_ROBUSTNESS_GATE"}
)
_MAX_SHAREABLE_STAGE: Final = 3


def find_restricted_content(record: ResearchExport) -> list[str]:
    """Reasons the record's evaluation scope or stage may not be shared (04 §4)."""
    evaluation = record.evaluation
    if evaluation is None:
        return []
    problems: list[str] = []
    if evaluation.scope not in SHAREABLE_EVALUATION_SCOPES:
        problems.append(f"evaluation.scope {evaluation.scope!r} is not a shareable scope")
    if evaluation.stage > _MAX_SHAREABLE_STAGE:
        problems.append(f"evaluation.stage {evaluation.stage} results are restricted")
    return problems


def build_envelope(record: ResearchExport) -> dict[str, Any]:
    payload = record.model_dump(mode="json")
    return {
        "envelope_version": ENVELOPE_VERSION,
        "record": payload,
        "record_sha256": canonical_json_hash(payload),
    }


def reject_export_content(value: Any) -> None:
    markers = scan_content(value)
    if rejection := content_rejection(markers):
        reason, error = rejection
        raise error(f"{reason}: {', '.join(markers)}")


def check_exchange_target(
    acl_path: Path,
    root: Path,
    namespace: Namespace,
    researcher_id: str,
    target: Path,
) -> None:
    """Reload policy and verify a concrete path under the expected exchange."""
    acl = load_peer_acl(acl_path)
    check_root_set_at_use(acl)
    if acl.namespace_of(root) != namespace:
        raise ExchangePathError(f"{root} is no longer the registered {namespace} exchange")
    if not acl.is_allowed(researcher_id):
        raise PeerNotAllowedError(f"researcher {researcher_id!r} is not permitted by the peer ACL")
    check_path_length(target)
    check_root_path(acl.exchange_dir(namespace), target)


def prepare_exchange_dir(root: Path, target: Path) -> None:
    """Create parents after policy and target validation."""
    directory = root
    for part in ("", *target.parent.relative_to(root).parts):
        directory = directory / part
        if directory.exists() and not directory.is_dir():
            raise ExchangePathError(f"{directory} exists and is not a directory")
        directory.mkdir(parents=True, exist_ok=True)


def _artifact_digest(path: Path) -> tuple[int, str]:
    digest = sha256()
    size = 0
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def verify_artifacts(
    record: ResearchExport,
    acl_path: Path,
    *,
    quarantine: Path | None = None,
) -> None:
    """Verify every artifact against its namespace's registered store."""
    for artifact in record.artifacts:
        acl = load_peer_acl(acl_path)
        check_root_set_at_use(acl, quarantine)
        store = acl.artifact_dir(record.namespace)
        if store is None:
            raise ArtifactVerificationError(
                "ARTIFACT_UNVERIFIABLE", f"no artifact store is registered for {record.namespace}"
            )
        path = (
            store / record.researcher_id / record.run_id / f"v{record.version}" / artifact.object_id
        )
        check_root_path(store, path)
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
    """Publish an immutable, validated version under its namespace exchange."""
    if not isinstance(record, ResearchExport):
        raise TypeError(f"record must be a ResearchExport, got {type(record).__name__}")
    payload = record.model_dump(mode="json")
    reject_export_content(payload)
    record = ResearchExport.model_validate(record.model_dump(mode="python"))
    acl = load_peer_acl(acl_path)
    namespace = acl.namespace_of(exchange_root)
    if namespace is None:
        raise ExportBlockedError(f"{exchange_root} is not a registered exchange repository")
    if namespace != record.namespace:
        raise NamespaceMismatchError(
            f"record namespace {record.namespace} cannot be exported to the {namespace} exchange"
        )
    if not acl.is_allowed(record.researcher_id):
        raise PeerNotAllowedError(
            f"researcher {record.researcher_id!r} is not permitted by the ACL"
        )
    if problems := find_restricted_content(record):
        raise RestrictedContentError("; ".join(problems))
    verify_artifacts(record, acl_path)

    root = acl.exchange_dir(namespace)
    target = root / "export" / record.researcher_id / record.file_name
    check_exchange_target(acl_path, root, namespace, record.researcher_id, target)
    if record.version > 1:
        previous = target.with_name(f"{record.run_id}_v{record.version - 1}.json")
        try:
            check_root_path(root, previous)
            exists = previous.is_file()
        except ExchangePathError as exc:
            raise ExportConflictError(
                f"unsafe predecessor {previous.name} has not been exported"
            ) from exc
        if not exists:
            raise ExportConflictError(
                f"{target.name} supersedes {previous.name}, which has not been exported"
            )
    text = json.dumps(build_envelope(record), ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    prepare_exchange_dir(root, target)
    check_exchange_target(acl_path, root, namespace, record.researcher_id, target)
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
