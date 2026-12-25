from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
from collections.abc import Callable
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from collaboration.export import commit_reveal as commit_module
from collaboration.export import exporter as exporter_module
from collaboration.export.commit_reveal import (
    card_commit_hash,
    commit_challenge_hashes,
    reveal_and_verify_challenge,
)
from collaboration.export.exporter import (
    export_research_record,
    find_restricted_content,
)
from collaboration.ingest import importer as importer_module
from collaboration.ingest.importer import PeerImporter
from collaboration.matcher.fts_matcher import FTSPeerMatcher, candidate_from_export, card_tags
from collaboration.schema import export_models as wire
from collaboration.schema.export_models import (
    EVALUATION_ACCOUNTING_FIELDS,
    ArtifactVerificationError,
    CommitRevealError,
    ExchangePathError,
    ExportBlockedError,
    ExportConflictError,
    ExposureLineageError,
    LedgerMismatchError,
    NamespaceMismatchError,
    PeerNotAllowedError,
    ResearchExport,
    RestrictedContentError,
    load_peer_acl,
)
from core.contracts import ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, SchemaValidationError
from core.schemas import HypothesisCard
from evaluation.exposure import ExposureGraph
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import compute_spec_hash

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY_ACL = REPO_ROOT / "policies" / "peer_acl.yaml"
CODE_HASH = canonical_json_hash({"fixture": "code"})
ARTIFACT_BYTES = b"ts,side,qty\n2022-01-03T00:00:00Z,buy,1\n"
ARTIFACT_HASH = hashlib.sha256(ARTIFACT_BYTES).hexdigest()
ALL_WARNINGS = {
    "SHARED_EVALUATION_EXPOSURE",
    "OVERLAPPING_MARKET_SAMPLE",
    "CROSS_RESEARCH_MULTIPLE_TESTING",
    "UNKNOWN_NETWORK_TRIAL_COUNT",
    "POST_SELECTION_COMPARISON",
}


# ----------------------------------------------------------------------------- fixtures
def _write_acl(
    root: Path,
    *,
    charter: bool = False,
    mode: str = "SOLO_INDEPENDENT_SESSIONS",
    external: tuple[str, ...] = (),
    own: Path | None = None,
    wq: Path | None = None,
    stores: bool = True,
) -> Path:
    own_dir = own if own is not None else root / "exchange" / "own"
    wq_dir = wq if wq is not None else root / "exchange" / "wq"
    for directory in (own_dir, wq_dir):
        if directory.is_absolute() and not directory.exists():
            directory.mkdir(parents=True, exist_ok=True)
    repos: dict[str, str] = {
        "own_exchange_dir": own_dir.as_posix(),
        "wq_exchange_dir": wq_dir.as_posix(),
    }
    if stores:
        repos["own_artifact_dir"] = (root / "artifacts" / "own").as_posix()
        repos["wq_artifact_dir"] = (root / "artifacts" / "wq").as_posix()
    acl = {
        "schema_version": "1.0",
        "mode": mode,
        "external_peers_charter_signed": charter,
        "allowed_solo_nodes": ["node_a", "node_b"],
        "external_peers": list(external),
        "repos": repos,
    }
    path = root / "peer_acl.yaml"
    path.write_text(yaml.safe_dump(acl, sort_keys=False), encoding="utf-8")
    return path


def _record_data(
    *,
    researcher: str = "node_b",
    run: str = "run_001",
    version: int = 1,
    namespace: str = "OWN_DEV",
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "researcher_id": researcher,
        "run_id": run,
        "version": version,
        "supersedes": None if version == 1 else f"{namespace}:{researcher}:{run}:v{version - 1}",
        "namespace": namespace,
        "campaign_id": "challenge_01",
        "hypothesis": {
            "id": f"{researcher}_h001",
            "family": "forced_flow_reversal",
            "mechanism": "constrained_selling",
            "inputs": ["negative_return_shock", "relative_volume"],
            "expected_direction": "reversal",
            "horizon": "4h",
            "falsification": "no_increment_over_market_and_costs",
            "spec_hash": None,
        },
        "provenance": {
            "parents": [],
            "code_hash": CODE_HASH,
            "data_manifest_id": "manifest_btc_2022_2024",
            "policy_version": "v4.3.1-e1",
            "model_manifest_id": "model_manifest_1",
            "skill_version": "skill_1",
            "context_snapshot_id": "context_1",
            "exposure_ids": [],
        },
        "evaluation": {
            "scope": "ADAPTIVE_DEV",
            "stage": 3,
            "execution_status": "VALID",
            "evidence_status": "INCONCLUSIVE",
            "decision": "REJECT",
            "failure_tags": ["ECONOMIC_THRESHOLD_NOT_MET", "INSUFFICIENT_EVIDENCE"],
            "metrics_ref": "metrics.json",
            "trials_ref": "trial_ledger.jsonl",
        },
        "evaluation_accounting": {
            "hypothesis_root_id": f"{researcher}_root",
            "strategy_lineage": [f"{researcher}_h001"],
            "dataset_manifest_id": "manifest_btc_2022_2024",
            "periods_used": {"start": "2022-01-01", "end": "2024-12-31"},
            "windows": {"is": {"start": "2022-01-01", "end": "2024-12-31"}},
            "window_exposed_before_evaluation": False,
            "search_trials_total": 30,
            "evaluation_count": 1,
            "evaluation_policy_version": "v4.3.1-e1",
            "cohort_id": "cohort_1",
            "evidence_scope": {
                "markets": ["binance-perp"],
                "instruments": ["BTCUSDT"],
                "period": {"start": "2022-01-01", "end": "2024-12-31"},
            },
            "evidence_class": "HISTORICAL_PASS",
            "parent_ids": [],
            "peer_records_referenced": [],
            "peer_evaluation_info_used": [],
            "selection_bias_adjustment": "NONE_WITH_LIMITATION",
            "statistical_limitations": ["SINGLE_HISTORICAL_WINDOW"],
            "evidence_warnings": [],
        },
        "artifacts": [
            {
                "kind": "trades",
                "object_id": "drive_object_1",
                "sha256": ARTIFACT_HASH,
                "bytes": len(ARTIFACT_BYTES),
            }
        ],
        "sharing": {
            "classification": "OWN_DEVELOPMENT" if namespace == "OWN_DEV" else "WQ_COMMERCIAL",
            "eligible_for_peer_import": True,
        },
    }


def _not_evaluated(data: dict[str, Any]) -> dict[str, Any]:
    data["evaluation"] = None
    data["evaluation_accounting"]["evaluation_count"] = 0
    data["evaluation_accounting"]["evidence_class"] = "NOT_EVALUATED"
    return data


def _record(**kwargs: Any) -> ResearchExport:
    return ResearchExport.model_validate(_record_data(**kwargs))


def _envelope_bytes(record: dict[str, Any], *, digest: str | None = None) -> bytes:
    envelope = {
        "envelope_version": "1.0",
        "record": record,
        "record_sha256": digest if digest is not None else canonical_json_hash(record),
    }
    return (json.dumps(envelope, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _place(exchange: Path, researcher: str, name: str, payload: bytes) -> Path:
    path = exchange / "export" / researcher / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _link_dir(link: Path, target: Path) -> None:
    """Directory junction on Windows (no privilege needed), symlink elsewhere."""
    target.mkdir(parents=True, exist_ok=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


class Env:
    def __init__(self, root: Path, zone: ZoneId = ZoneId.ZONE_A, **acl: Any) -> None:
        self.root = root
        self.acl = _write_acl(root, **acl)
        self.own = root / "exchange" / "own"
        self.wq = root / "exchange" / "wq"
        self.stores = {
            "OWN_DEV": root / "artifacts" / "own",
            "WQ_COMMERCIAL": root / "artifacts" / "wq",
        }
        local = root / "local"
        local.mkdir(exist_ok=True)
        self.ledger = AppendOnlyLedger(local / "research.sqlite", zone)
        self.ledger.initialize()
        self.graph = ExposureGraph(self.ledger)
        self.quarantine = root / "quarantine"
        self.importer = PeerImporter(self.acl, self.ledger, self.graph, self.quarantine)

    def artifact_path(self, record: ResearchExport, object_id: str = "drive_object_1") -> Path:
        store = self.stores[record.namespace]
        return store / record.researcher_id / record.run_id / f"v{record.version}" / object_id

    def stage(self, record: ResearchExport) -> None:
        """Put the fixture artifact bytes in the trusted store for ``record``."""
        for artifact in record.artifacts:
            path = self.artifact_path(record, artifact.object_id)
            if artifact.sha256 == ARTIFACT_HASH and not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(ARTIFACT_BYTES)

    def export(self, record: ResearchExport, exchange: Path | None = None) -> Path:
        if isinstance(record, ResearchExport):
            self.stage(record)
        return export_research_record(record, exchange_root=exchange or self.own, acl_path=self.acl)

    def place(self, data: dict[str, Any], name: str | None = None) -> tuple[Path, bytes]:
        """Stage artifacts and write ``data`` as an envelope at its own exchange path."""
        record = ResearchExport.model_validate(data)
        self.stage(record)
        raw = _envelope_bytes(data)
        exchange = self.own if record.namespace == "OWN_DEV" else self.wq
        return _place(exchange, record.researcher_id, name or record.file_name, raw), raw

    def import_(self, path: Path) -> tuple[bool, dict[str, Any]]:
        return self.importer.import_peer_file(path, active_namespace="OWN_DEV")

    def exposures(self) -> list[dict[str, Any]]:
        return self.ledger.query_events(table="exposures", limit=1000)

    def quarantined(self) -> list[Path]:
        if not self.quarantine.exists():
            return []
        return sorted(p for p in self.quarantine.rglob("*") if p.is_file())


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def _assert_quarantined(
    env: Env, path: Path, raw: bytes, result: dict[str, Any], reason: str
) -> None:
    assert result["status"] == "QUARANTINED"
    assert result["reason"] == reason
    assert result["independence_restored_by_warnings"] is False
    assert not path.exists()
    moved = Path(result["quarantine_path"])
    assert moved.read_bytes() == raw
    assert moved.is_relative_to(env.quarantine)
    sidecar = json.loads(Path(result["reason_path"]).read_text(encoding="utf-8"))
    assert sidecar["reason"] == reason
    assert sidecar["source_path"] == str(path)
    assert sidecar["sha256"] == hashlib.sha256(raw).hexdigest()
    assert env.exposures() == []


# ----------------------------------------------------------------------------- ACL + schema
def test_peer_acl_policy_file_defaults_to_solo_pilot() -> None:
    acl = load_peer_acl(POLICY_ACL)
    assert acl.mode == "SOLO_INDEPENDENT_SESSIONS"
    assert acl.external_peers_charter_signed is False
    assert acl.allowed_solo_nodes == ["node_a", "node_b"]
    assert acl.external_peers == []
    assert acl.is_allowed("node_a") and acl.is_allowed("node_b")
    assert not acl.is_allowed("peer_ext")


@pytest.mark.parametrize(
    ("charter", "mode", "listed", "allowed"),
    [
        (False, "MULTI_RESEARCHER", True, False),
        (True, "SOLO_INDEPENDENT_SESSIONS", True, False),
        (True, "MULTI_RESEARCHER", False, False),
        (True, "MULTI_RESEARCHER", True, True),
    ],
)
def test_external_peer_needs_signed_charter_and_multi_researcher_mode(
    tmp_path: Path, charter: bool, mode: str, listed: bool, allowed: bool
) -> None:
    external = ("peer_ext",) if listed else ()
    acl = load_peer_acl(_write_acl(tmp_path, charter=charter, mode=mode, external=external))
    assert acl.is_allowed("peer_ext") is allowed
    assert acl.is_allowed("node_a") is True


@pytest.mark.parametrize(
    ("own", "wq"),
    [
        ("same", "same"),
        ("outer/own", "outer"),
        ("outer", "outer/wq"),
    ],
)
def test_acl_requires_separate_exchange_repos(tmp_path: Path, own: str, wq: str) -> None:
    with pytest.raises(SchemaValidationError, match="must be separate"):
        load_peer_acl(_write_acl(tmp_path, own=tmp_path / own, wq=tmp_path / wq))


def test_acl_requires_absolute_exchange_repos(tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError, match="must be absolute"):
        load_peer_acl(_write_acl(tmp_path, own=Path("relative/own")))


def test_research_export_carries_full_evaluation_accounting() -> None:
    record = _record()
    assert tuple(type(record.evaluation_accounting).model_fields) == EVALUATION_ACCOUNTING_FIELDS
    assert record.record_key == "OWN_DEV:node_b:run_001:v1"
    assert record.file_name == "run_001_v1.json"
    assert ResearchExport.model_validate(_not_evaluated(_record_data())).evaluation is None


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def mutate(data: dict[str, Any]) -> None:
        *parents, leaf = path.split(".")
        target = data
        for key in parents:
            target = target[key]
        target[leaf] = value

    return mutate


def _no_evaluation(count: int, evidence_class: str) -> Callable[[dict[str, Any]], None]:
    def mutate(data: dict[str, Any]) -> None:
        data["evaluation"] = None
        data["evaluation_accounting"]["evaluation_count"] = count
        data["evaluation_accounting"]["evidence_class"] = evidence_class

    return mutate


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_set("sharing.classification", "WQ_COMMERCIAL"), "does not match namespace"),
        (_no_evaluation(1, "NOT_EVALUATED"), "evaluation_count 0"),
        (_no_evaluation(0, "HISTORICAL_PASS"), "must be NOT_EVALUATED"),
        (_set("evaluation_accounting.evaluation_count", 0), "evaluation_count >= 1"),
        (_set("supersedes", "OWN_DEV:node_a:run_001:v1"), "version 1 cannot supersede"),
        (_set("version", 2), "must supersede 'OWN_DEV:node_b:run_001:v1'"),
        (
            _set("evaluation_accounting.peer_records_referenced", ["node_a/run_9"]),
            "is not a record key",
        ),
        (
            _set(
                "evaluation_accounting.peer_records_referenced",
                ["WQ_COMMERCIAL:node_a:run_9:v1"],
            ),
            "crosses out of namespace",
        ),
        (_set("researcher_id", "../node_a"), "researcher_id"),
        (_set("run_id", "run.."), "safe path identifier"),
        (_set("evaluation.failure_tags", []), "INCONCLUSIVE \\+ REJECT"),
        (
            _set("artifacts", [{"kind": "t", "object_id": "o", "sha256": "xyz", "bytes": 1}]),
            "sha256",
        ),
        (_set("evaluation_accounting.window_exposed_before_evaluation", "maybe"), "window_exposed"),
        (_set("evaluation_accounting.search_trials_total", -1), "search_trials_total"),
        (
            _set(
                "evaluation_accounting.periods_used", {"start": "2024-01-02", "end": "2024-01-01"}
            ),
            "start must not be after",
        ),
        (_set("evaluation_accounting.periods_used.start", "01/02/2024"), "YYYY-MM-DD"),
        (
            _set("evaluation_accounting.evidence_warnings", ["LOOKS_INDEPENDENT"]),
            "evidence_warnings",
        ),
        (_set("evaluation_accounting.evidence_scope.markets", []), "markets"),
        (_set("unexpected", True), "unexpected"),
    ],
)
def test_research_export_schema_enforces_canonical_invariants(
    mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = _record_data()
    mutate(data)
    with pytest.raises(ValidationError, match=message):
        ResearchExport.model_validate(data)


# ----------------------------------------------------------------------------- export
def test_export_writes_immutable_versioned_record_under_researcher_dir(env: Env) -> None:
    record = _record()
    path = env.export(record)
    assert path == env.own.resolve() / "export" / "node_b" / "run_001_v1.json"
    envelope = json.loads(path.read_text(encoding="utf-8"))
    assert set(envelope) == {"envelope_version", "record", "record_sha256"}
    assert envelope["record"] == record.model_dump(mode="json")
    assert envelope["record_sha256"] == canonical_json_hash(envelope["record"])


def test_export_rejects_secrets_and_never_overwrites_existing_file(env: Env) -> None:
    leaked = _record_data()
    leaked["hypothesis"]["mechanism"] = "db_password_redacted"
    with pytest.raises(ExportBlockedError, match="password"):
        env.export(ResearchExport.model_validate(leaked))
    assert not (env.own / "export").exists()

    first = env.export(_record())
    original = first.read_bytes()
    changed = _record_data()
    changed["evaluation_accounting"]["search_trials_total"] = 31
    with pytest.raises(ExportConflictError, match="already exists"):
        env.export(ResearchExport.model_validate(changed))
    assert first.read_bytes() == original

    second = env.export(_record(version=2))
    assert second.name == "run_001_v2.json"
    assert first.read_bytes() == original
    assert json.loads(second.read_text(encoding="utf-8"))["record"]["supersedes"] == (
        "OWN_DEV:node_b:run_001:v1"
    )


def test_export_new_version_requires_its_superseded_file(env: Env) -> None:
    with pytest.raises(ExportConflictError, match="run_001_v1.json"):
        env.export(_record(version=2))
    assert not (env.own / "export" / "node_b" / "run_001_v2.json").exists()


@pytest.mark.parametrize(
    ("text", "marker"),
    [
        ("Password: hunter2", "password"),
        ("passwd <redacted>", "passwd"),
        ("fernet token gAAAA", "fernet"),
        ("session cookie value", "cookie"),
        ("ZONE_B_SEALED result", "zoneb"),
        ("set ALPHA_UNSEAL=1", "unseal"),
        ("api_key abc", "apikey"),
        ("X-API-KEY header", "apikey"),
        ("client_secret abc", "secret"),
        ("secret-key abc", "secret"),
        ("Authorization: Bearer abcdefghijklmnop", "bearer"),
        ("-----BEGIN RSA PRIVATE KEY-----", "privatekey"),
        ("AKIAABCDEFGHIJKLMNOP", "aws_access_key"),
        ("sk-abcdefghijklmnopqrstuvwx", "api_token"),
        ("C:\\data\\sealed\\btc.parquet", "sealed"),
        ("C:/private/vault/cohort.json", "vault"),
        ("read sealed_2025 bars", "sealed"),
    ],
)
def test_export_blocks_each_sensitive_pattern(env: Env, text: str, marker: str) -> None:
    record = _record()
    record.evaluation_accounting.statistical_limitations.extend([text])  # type: ignore[list-item]
    with pytest.raises(ExportBlockedError, match=marker):
        env.export(record)
    assert not (env.own / "export").exists()


def test_sensitive_scan_covers_keys_and_nested_values() -> None:
    assert wire.scan_content({"password": "x"}) == ["SECRET:password"]
    assert wire.scan_content({"a": [{"b": "fernet"}]}) == ["SECRET:fernet"]
    assert wire.scan_content(_record_data()) == []


def test_export_requires_registered_exchange_and_matching_namespace(env: Env) -> None:
    other = env.root / "elsewhere"
    other.mkdir()
    with pytest.raises(ExportBlockedError, match="not a registered exchange"):
        env.export(_record(), other)
    with pytest.raises(NamespaceMismatchError, match="WQ_COMMERCIAL"):
        env.export(_record(namespace="WQ_COMMERCIAL"), env.own)
    with pytest.raises(NamespaceMismatchError, match="OWN_DEV"):
        env.export(_record(), env.wq)
    assert not (env.own / "export").exists()
    assert not (env.wq / "export").exists()
    assert not (other / "export").exists()
    assert env.export(_record(namespace="WQ_COMMERCIAL"), env.wq).is_relative_to(env.wq.resolve())


def test_export_blocks_researchers_outside_acl(env: Env) -> None:
    with pytest.raises(PeerNotAllowedError, match="peer_ext"):
        env.export(_record(researcher="peer_ext"))
    assert not (env.own / "export").exists()


def test_export_revalidates_records_built_without_validation(env: Env) -> None:
    valid = _record()
    forged = ResearchExport.model_construct(
        **{
            **dict(valid),
            "sharing": valid.sharing.model_copy(update={"classification": "WQ_COMMERCIAL"}),
        }
    )
    with pytest.raises(ValidationError, match="does not match namespace"):
        env.export(forged)
    with pytest.raises(TypeError, match="ResearchExport"):
        env.export(_record_data())  # type: ignore[arg-type]
    assert not (env.own / "export").exists()


# ----------------------------------------------------------------------------- commit-reveal
def _cards(*names: str) -> list[dict[str, Any]]:
    return [{"card_id": name, "mechanism": {"family": "forced_flow_reversal"}} for name in names]


def _commit(env: Env, researcher: str, challenge: str, hashes: list[str]) -> Path:
    return commit_challenge_hashes(
        researcher, challenge, hashes, exchange_root=env.own, acl_path=env.acl
    )


def _reveal(env: Env, commit: Path, cards: list[dict[str, Any]]) -> tuple[bool, float]:
    return reveal_and_verify_challenge(commit, cards, acl_path=env.acl)


def test_commit_reveal_verifies_hashes_and_computes_overlap(env: Env) -> None:
    cards = _cards("c1", "c2", "c3")
    hashes = [card_commit_hash(card) for card in cards]
    commit = _commit(env, "node_a", "challenge_01", hashes)
    assert (
        commit
        == env.own.resolve() / "export" / "node_a" / "challenges" / "challenge_01.commit.json"
    )
    stored = json.loads(commit.read_text(encoding="utf-8"))
    assert stored["card_hashes"] == sorted(hashes)
    assert (stored["namespace"], stored["researcher_id"], stored["challenge_id"]) == (
        "OWN_DEV",
        "node_a",
        "challenge_01",
    )
    # The commitment binds the hash set to its namespace, committer, challenge and time.
    assert stored["commitment"] == canonical_json_hash(
        {
            "namespace": "OWN_DEV",
            "researcher_id": "node_a",
            "challenge_id": "challenge_01",
            "card_hashes": sorted(hashes),
            "committed_at_utc": stored["committed_at_utc"],
        }
    )

    assert _reveal(env, commit, list(reversed(cards))) == (True, 1.0)
    assert _reveal(env, commit, cards[:2] + _cards("other")) == (False, 0.5)
    matched, overlap = _reveal(env, commit, cards[:2])
    assert matched is False and overlap == pytest.approx(2 / 3)
    assert _reveal(env, commit, cards + cards[:1]) == (False, 1.0)
    assert card_commit_hash({"b": 1, "a": 2}) == card_commit_hash({"a": 2, "b": 1})


def test_commit_never_overwrites_and_validates_inputs(env: Env) -> None:
    hashes = [card_commit_hash(card) for card in _cards("c1")]
    first = _commit(env, "node_a", "challenge_01", hashes)
    original = first.read_bytes()
    with pytest.raises(CommitRevealError, match="already committed"):
        _commit(env, "node_a", "challenge_01", hashes * 1)
    assert first.read_bytes() == original
    for bad, message in (
        ([], "at least one"),
        (["XYZ"], "SHA-256"),
        (hashes + hashes, "duplicate"),
    ):
        with pytest.raises(ValueError, match=message):
            _commit(env, "node_a", "challenge_02", bad)
    with pytest.raises(ValueError, match="safe path identifier"):
        _commit(env, "node_a", "../escape", hashes)
    with pytest.raises(ValueError, match="safe path identifier"):
        _commit(env, "..", "challenge_03", hashes)
    with pytest.raises(ValueError, match="safe path identifier"):
        _commit(env, "node_a", "challenge.", hashes)
    assert [p.name for p in _files(env.root / "exchange")] == ["challenge_01.commit.json"]


def test_reveal_rejects_tampered_commitment_and_non_card_payloads(env: Env) -> None:
    cards = _cards("c1", "c2")
    commit = _commit(env, "node_a", "challenge_01", [card_commit_hash(c) for c in cards])
    stored = json.loads(commit.read_text(encoding="utf-8"))
    stored["card_hashes"] = stored["card_hashes"][:1]
    commit.write_text(json.dumps(stored), encoding="utf-8")
    with pytest.raises(CommitRevealError, match="commitment does not match"):
        _reveal(env, commit, cards[:1])

    fresh = _commit(env, "node_b", "challenge_01", [card_commit_hash(c) for c in cards])
    with pytest.raises(ValueError, match="non-empty card objects"):
        _reveal(env, fresh, [{}])
    with pytest.raises(ValueError, match="non-empty card objects"):
        _reveal(env, fresh, [])


# ----------------------------------------------------------------------------- import: ACL + quarantine
def test_solo_pilot_allows_node_a_node_b_but_blocks_unapproved_external_peer(env: Env) -> None:
    for researcher in ("node_a", "node_b"):
        imported, result = env.importer.import_peer_file(
            env.export(_record(researcher=researcher)), active_namespace="OWN_DEV"
        )
        assert imported is True
        assert result["status"] == "IMPORTED"
        assert result["record_key"] == f"OWN_DEV:{researcher}:run_001:v1"
    assert len(env.exposures()) == 2

    data = _record_data(researcher="peer_ext")
    raw = _envelope_bytes(data)
    path = _place(env.own, "peer_ext", "run_001_v1.json", raw)
    before = env.exposures()
    imported, result = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert imported is False
    assert result["status"] == "QUARANTINED" and result["reason"] == "ACL_REJECTED"
    assert not path.exists()
    assert Path(result["quarantine_path"]).read_bytes() == raw
    assert env.exposures() == before


def test_charter_signed_multi_researcher_mode_admits_listed_external_peer(tmp_path: Path) -> None:
    env = Env(tmp_path, charter=True, mode="MULTI_RESEARCHER", external=("peer_ext",))
    imported, result = env.importer.import_peer_file(
        env.export(_record(researcher="peer_ext")), active_namespace="OWN_DEV"
    )
    assert imported is True and result["status"] == "IMPORTED"


def _invalid_json(data: dict[str, Any]) -> bytes:
    return b'{"envelope_version": "1.0", "record": '


def _missing_hash(data: dict[str, Any]) -> bytes:
    return json.dumps({"envelope_version": "1.0", "record": data}).encode("utf-8")


def _tampered(data: dict[str, Any]) -> bytes:
    digest = canonical_json_hash(data)
    tampered = copy.deepcopy(data)
    tampered["evaluation_accounting"]["search_trials_total"] = 3
    return _envelope_bytes(tampered, digest=digest)


def _bad_schema(data: dict[str, Any]) -> bytes:
    broken = copy.deepcopy(data)
    del broken["evaluation_accounting"]["search_trials_total"]
    return _envelope_bytes(broken)


def _not_utf8(data: dict[str, Any]) -> bytes:
    return b"\xff\xfe" + _envelope_bytes(data)


@pytest.mark.parametrize(
    ("build", "reason"),
    [
        (_invalid_json, "INVALID_JSON"),
        (_not_utf8, "INVALID_JSON"),
        (_missing_hash, "ENVELOPE_INVALID"),
        (_tampered, "HASH_MISMATCH"),
        (_bad_schema, "SCHEMA_INVALID"),
    ],
)
def test_corrupted_import_moved_to_quarantine(
    env: Env, build: Callable[[dict[str, Any]], bytes], reason: str
) -> None:
    raw = build(_record_data())
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert imported is False
    _assert_quarantined(env, path, raw, result, reason)


def test_import_quarantines_secret_and_sealed_markers(env: Env) -> None:
    data = _record_data()
    data["provenance"]["context_snapshot_id"] = "ZONE_B_SEALED_cohort"
    raw = _envelope_bytes(data)
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert imported is False
    _assert_quarantined(env, path, raw, result, "RESTRICTED_CONTENT")
    assert result["detail"] == "RESTRICTED:sealed, RESTRICTED:zoneb"


def test_import_rejects_cross_namespace_record(env: Env) -> None:
    raw = _envelope_bytes(_record_data(namespace="WQ_COMMERCIAL"))
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert imported is False
    _assert_quarantined(env, path, raw, result, "NAMESPACE_MISMATCH")


@pytest.mark.parametrize(
    ("researcher_dir", "name"),
    [("node_a", "run_001_v1.json"), ("node_b", "run_001_v2.json"), ("node_b", "run_002_v1.json")],
)
def test_import_quarantines_record_whose_path_names_another_identity(
    env: Env, researcher_dir: str, name: str
) -> None:
    raw = _envelope_bytes(_record_data())
    path = _place(env.own, researcher_dir, name, raw)
    imported, result = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert imported is False
    _assert_quarantined(env, path, raw, result, "PATH_IDENTITY_MISMATCH")


def test_import_quarantines_files_nested_below_researcher_dir(env: Env) -> None:
    raw = _envelope_bytes(_record_data())
    path = _place(env.own, "node_b/extra", "run_001_v1.json", raw)
    imported, result = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert imported is False
    _assert_quarantined(env, path, raw, result, "PATH_IDENTITY_MISMATCH")


def test_import_requires_ledger_zone_of_active_namespace(tmp_path: Path) -> None:
    env = Env(tmp_path, zone=ZoneId.ZONE_C)
    path = env.export(_record())
    raw = path.read_bytes()
    with pytest.raises(PolicyViolationError, match="ZONE_A"):
        env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert path.read_bytes() == raw and env.quarantined() == [] and env.exposures() == []
    wq_path = env.export(_record(namespace="WQ_COMMERCIAL"), env.wq)
    imported, result = env.importer.import_peer_file(wq_path, active_namespace="WQ_COMMERCIAL")
    assert imported is True and result["status"] == "IMPORTED"


def test_import_refuses_paths_outside_the_active_exchange(env: Env) -> None:
    outside = env.root / "elsewhere" / "run_001_v1.json"
    outside.parent.mkdir()
    outside.write_bytes(_envelope_bytes(_record_data()))
    wq_file = env.export(_record(namespace="WQ_COMMERCIAL"), env.wq)
    for path in (outside, wq_file):
        raw = path.read_bytes()
        with pytest.raises(PolicyViolationError, match="not inside"):
            env.importer.import_peer_file(path, active_namespace="OWN_DEV")
        assert path.read_bytes() == raw
    assert env.quarantined() == [] and env.exposures() == []


def test_import_is_idempotent_and_quarantines_rewritten_version(env: Env) -> None:
    path = env.export(_record())
    imported, first = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert imported is True and first["status"] == "IMPORTED"
    again, second = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert again is True and second["status"] == "DUPLICATE_IGNORED"
    assert second["evidence_warnings"] == first["evidence_warnings"]
    assert second["independence_restored_by_warnings"] is False
    assert path.exists() and len(env.exposures()) == 1

    rewritten = _record_data()
    rewritten["evaluation_accounting"]["search_trials_total"] = 300
    raw = _envelope_bytes(rewritten)
    path.write_bytes(raw)
    imported, result = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert imported is False and result["reason"] == "VERSION_CONFLICT"
    assert not path.exists() and Path(result["quarantine_path"]).read_bytes() == raw
    assert len(env.exposures()) == 1


def test_import_skips_records_not_eligible_for_peer_import(env: Env) -> None:
    data = _record_data()
    data["sharing"]["eligible_for_peer_import"] = False
    path = env.export(ResearchExport.model_validate(data))
    imported, result = env.importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert imported is False and result["status"] == "NOT_ELIGIBLE"
    assert result["independence_restored_by_warnings"] is False
    assert path.exists() and env.quarantined() == [] and env.exposures() == []


def test_importer_refuses_quarantine_inside_an_exchange_repo(env: Env) -> None:
    for inside in (env.own / "quarantine", env.wq):
        with pytest.raises(SchemaValidationError, match="quarantine"):
            PeerImporter(env.acl, env.ledger, env.graph, inside)
    assert not (env.own / "quarantine").exists()


# ----------------------------------------------------------------------------- import: UD-02 warnings
def _import(env: Env, data: dict[str, Any]) -> dict[str, Any]:
    imported, result = env.importer.import_peer_file(
        env.export(ResearchExport.model_validate(data)), active_namespace="OWN_DEV"
    )
    assert imported is True, result
    assert result["independence_restored_by_warnings"] is False
    return result


def _local_exposure(env: Env, month: str) -> str:
    return env.graph.record_manifest_exposure(
        actor_node="node_a",
        zone=ZoneId.ZONE_A,
        dataset_version="binance_perp_v1",
        instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
        month_bucket=month,
        source_kind="RUN_MANIFEST",
        artifact_refs=["local_run_1"],
        parent_exposure_ids=[],
    )


def test_import_attaches_ud02_evidence_warnings_and_inherits_exposure(env: Env) -> None:
    local_exposure = _local_exposure(env, "2023-06")
    data = _record_data()
    data["evaluation_accounting"]["search_trials_total"] = "UNKNOWN"
    data["evaluation_accounting"]["window_exposed_before_evaluation"] = True
    data["provenance"]["exposure_ids"] = ["peer_local_exp_7"]
    result = _import(env, data)

    assert set(result["evidence_warnings"]) == ALL_WARNINGS
    assert result["has_unknown_peers"] is True
    assert result["network_trial_count"] == "UNKNOWN"
    assert result["network_trials_sum"] == 0
    exposure_id = result["exposure_id"]
    assert exposure_id in result["inherited_exposure_ids"]
    assert "UNKNOWN_EXPOSURE" in result["exposure_warnings"]

    row = env.ledger.query_events(table="exposures", filters={"exposure_id": exposure_id})[0]
    payload = json.loads(row["payload_json"])
    assert row["source"] == "PEER_IMPORT"
    assert payload["independence_restored_by_warnings"] is False
    assert set(payload["evidence_warnings"]) == ALL_WARNINGS
    assert payload["parent_exposure_ids"] == ["peer:node_b:peer_local_exp_7"]

    # A local artifact built from the peer record inherits its exposure and warnings (04 §3).
    evidence, warnings = env.graph.propagate_system_exposure(
        "local_card_1", used_artifact_refs=[result["record_key"]], parent_card_ids=[]
    )
    assert exposure_id in evidence and local_exposure not in evidence
    assert ALL_WARNINGS <= set(warnings)


def test_import_without_evaluation_information_carries_no_shared_warning(env: Env) -> None:
    result = _import(env, _not_evaluated(_record_data()))
    assert result["evidence_warnings"] == []
    row = env.ledger.query_events(table="exposures", filters={"exposure_id": result["exposure_id"]})
    assert row[0]["source"] == "PEER_CONTEXT"
    assert result["network_trial_count"] == 30 and result["has_unknown_peers"] is False


@pytest.mark.parametrize("via", ["evaluation", "peer_evaluation_info_used"])
def test_shared_evaluation_warning_follows_peer_evaluation_information(env: Env, via: str) -> None:
    data = _record_data()
    if via == "peer_evaluation_info_used":
        data = _not_evaluated(data)
        data["evaluation_accounting"]["peer_evaluation_info_used"] = ["OWN_DEV:node_a:cohort:v1"]
    result = _import(env, data)
    expected = ["SHARED_EVALUATION_EXPOSURE"]
    if via == "peer_evaluation_info_used":
        expected.append("UNKNOWN_NETWORK_TRIAL_COUNT")
    assert result["evidence_warnings"] == expected
    row = env.ledger.query_events(table="exposures", filters={"exposure_id": result["exposure_id"]})
    assert row[0]["source"] == "PEER_IMPORT"


def test_overlap_warning_needs_a_shared_market_sample(env: Env) -> None:
    _local_exposure(env, "2019-03")
    disjoint = _record_data(researcher="node_a")
    disjoint["evaluation_accounting"]["evidence_scope"]["markets"] = ["krx"]
    disjoint["evaluation_accounting"]["evidence_scope"]["instruments"] = ["KOSPI200"]
    assert "OVERLAPPING_MARKET_SAMPLE" not in _import(env, disjoint)["evidence_warnings"]

    other = _record_data(researcher="node_b")
    assert "OVERLAPPING_MARKET_SAMPLE" not in _import(env, other)["evidence_warnings"]

    same_sample = _record_data(researcher="node_b", run="run_002")
    warnings = _import(env, same_sample)["evidence_warnings"]
    assert {"OVERLAPPING_MARKET_SAMPLE", "CROSS_RESEARCH_MULTIPLE_TESTING"} <= set(warnings)


def test_overlap_warning_ignores_lineage_rows_and_earlier_versions_of_same_run(env: Env) -> None:
    env.graph.propagate_system_exposure(
        "local_card_1", used_artifact_refs=["local_note"], parent_card_ids=[]
    )
    assert "OVERLAPPING_MARKET_SAMPLE" not in _import(env, _record_data())["evidence_warnings"]
    warnings = _import(env, _record_data(version=2))["evidence_warnings"]
    assert "OVERLAPPING_MARKET_SAMPLE" not in warnings


def test_cross_research_warning_requires_an_evaluated_overlapping_record(env: Env) -> None:
    _local_exposure(env, "2023-06")
    warnings = _import(env, _not_evaluated(_record_data()))["evidence_warnings"]
    assert warnings == ["OVERLAPPING_MARKET_SAMPLE"]


@pytest.mark.parametrize(("exposed", "flagged"), [(True, True), ("UNKNOWN", True), (False, False)])
def test_post_selection_warning_follows_window_exposure(
    env: Env, exposed: bool | str, flagged: bool
) -> None:
    data = _not_evaluated(_record_data())
    data["evaluation_accounting"]["window_exposed_before_evaluation"] = exposed
    warnings = _import(env, data)["evidence_warnings"]
    assert ("POST_SELECTION_COMPARISON" in warnings) is flagged


def test_network_trial_count_sums_latest_known_versions(env: Env) -> None:
    first = _not_evaluated(_record_data(researcher="node_a"))
    first["evaluation_accounting"]["search_trials_total"] = 12
    assert _import(env, first)["network_trial_count"] == 12

    revised = _not_evaluated(_record_data(researcher="node_a", version=2))
    revised["evaluation_accounting"]["search_trials_total"] = 15
    assert _import(env, revised)["network_trial_count"] == 15

    peer = _not_evaluated(_record_data(researcher="node_b"))
    peer["evaluation_accounting"]["peer_records_referenced"] = ["OWN_DEV:node_a:run_001:v2"]
    result = _import(env, peer)
    assert result["network_trials_sum"] == 45
    assert result["network_trial_count"] == 45
    assert result["has_unknown_peers"] is False
    assert "UNKNOWN_NETWORK_TRIAL_COUNT" not in result["evidence_warnings"]


def test_network_trial_count_uses_highest_version_whatever_the_import_order(env: Env) -> None:
    first = _not_evaluated(_record_data(researcher="node_a"))
    first["evaluation_accounting"]["search_trials_total"] = 12
    revised = _not_evaluated(_record_data(researcher="node_a", version=2))
    revised["evaluation_accounting"]["search_trials_total"] = 15
    v1_path = env.export(ResearchExport.model_validate(first))
    v2_path = env.export(ResearchExport.model_validate(revised))
    assert env.importer.import_peer_file(v2_path, active_namespace="OWN_DEV")[0] is True
    imported, result = env.importer.import_peer_file(v1_path, active_namespace="OWN_DEV")
    assert imported is True
    assert result["network_trials_sum"] == 15 and result["network_trial_count"] == 15


def test_network_trial_count_ignores_rows_of_the_other_namespace(env: Env) -> None:
    # A foreign-namespace row can only appear through a defect; it must not be summed.
    env.ledger.insert_record(
        "exposures",
        {
            "exposure_id": "peer_import:WQ_COMMERCIAL:node_a:run_wq:v1",
            "evidence_scope_json": {"data_accessed": False},
            "source": "PEER_IMPORT",
            "payload_json": {
                "peer_import": {
                    "namespace": "WQ_COMMERCIAL",
                    "researcher_id": "node_a",
                    "run_id": "run_wq",
                    "version": 1,
                    "record_key": "WQ_COMMERCIAL:node_a:run_wq:v1",
                    "search_trials_total": "UNKNOWN",
                    "peer_records_referenced": [],
                }
            },
        },
    )
    result = _import(env, _not_evaluated(_record_data()))
    assert result["network_trial_count"] == 30 and result["has_unknown_peers"] is False


@pytest.mark.parametrize("cause", ["unknown_trials", "unimported_reference"])
def test_network_trial_count_is_unknown_when_any_peer_count_is_unverifiable(
    env: Env, cause: str
) -> None:
    known = _not_evaluated(_record_data(researcher="node_a"))
    known["evaluation_accounting"]["search_trials_total"] = 12
    _import(env, known)
    data = _not_evaluated(_record_data(researcher="node_b"))
    if cause == "unknown_trials":
        data["evaluation_accounting"]["search_trials_total"] = "UNKNOWN"
    else:
        data["evaluation_accounting"]["peer_records_referenced"] = ["OWN_DEV:node_a:run_404:v1"]
    result = _import(env, data)
    assert result["has_unknown_peers"] is True
    assert result["network_trial_count"] == "UNKNOWN"
    assert result["network_trials_sum"] == (12 if cause == "unknown_trials" else 42)
    assert "UNKNOWN_NETWORK_TRIAL_COUNT" in result["evidence_warnings"]
    # A later, fully known import still sees the unverifiable record in the network.
    later = _not_evaluated(_record_data(researcher="node_a", run="run_003"))
    assert _import(env, later)["has_unknown_peers"] is True


def test_import_keeps_warnings_the_peer_already_declared(env: Env) -> None:
    data = _not_evaluated(_record_data())
    data["evaluation_accounting"]["evidence_warnings"] = ["CROSS_RESEARCH_MULTIPLE_TESTING"]
    assert _import(env, data)["evidence_warnings"] == ["CROSS_RESEARCH_MULTIPLE_TESTING"]


def test_reference_to_imported_peer_record_inherits_its_exposure(env: Env) -> None:
    upstream = _import(env, _record_data(researcher="node_a"))
    downstream = _not_evaluated(_record_data(researcher="node_b"))
    downstream["evaluation_accounting"]["peer_records_referenced"] = [upstream["record_key"]]
    result = _import(env, downstream)
    assert upstream["exposure_id"] in result["inherited_exposure_ids"]
    assert "SHARED_EVALUATION_EXPOSURE" in result["exposure_warnings"]


# ----------------------------------------------------------------------------- matcher
def _card(**overrides: Any) -> HypothesisCard:
    data: dict[str, Any] = {
        "card_id": "card_1",
        "root_id": "card_1",
        "silo": "CR",
        "entry_mode": "DATA_DRIVEN",
        "lane": "L1",
        "representation": "TargetPositionPolicy",
        "mechanism_claim": "SPECIFIC",
        "mechanism": {
            "family": "forced_flow_reversal",
            "mechanism": "constrained selling",
            "inputs": ["negative_return_shock", "relative_volume"],
            "description": "Liquidation cascades force constrained selling that later reverses.",
        },
        "primary_estimand": {"target": "net return", "horizon": "4h", "direction": "reversal"},
        "minimal_trade_representation": "Buy after a liquidation cascade and hold four hours.",
        "auxiliary_predictions": [
            {
                "observable": "spread",
                "expected": "widens",
                "distinguishes_from": "CE1",
                "status": "TESTABLE",
                "basis": "quoted spread at the decision time",
            }
        ],
        "competing_explanations": [
            {"id": "CE1", "text": "sampling noise", "kind": "NON_MECHANISM"},
            {"id": "CE2", "text": "inventory rebalancing", "kind": "MECHANISM"},
        ],
        "falsification": "No increment over market and costs",
        "cost_feasibility": {"method": "EVENT_STUDY", "provenance": "ASSUMPTION"},
        "activation_regime": "EVENT_WINDOW",
        "complexity": "C0",
    }
    data.update(overrides)
    return HypothesisCard.model_validate(data)


def test_card_tags_follow_mechanism_input_time_action_falsification() -> None:
    tags = card_tags(_card())
    assert tags == {
        "mechanism": frozenset({"forced_flow_reversal", "constrained_selling"}),
        "input": frozenset({"negative_return_shock", "relative_volume"}),
        "time": frozenset({"4h"}),
        "action": frozenset({"reversal"}),
        "falsification": frozenset({"no_increment_over_market_and_costs"}),
    }


def test_fts_matcher_mvp_classifies_exact_duplicate_and_same_mechanism() -> None:
    card = _card()
    tags = {
        "mechanism": ["forced_flow_reversal"],
        "input": ["negative_return_shock", "relative_volume"],
        "time": ["4h"],
        "action": ["reversal"],
        "falsification": ["no_increment_over_market_and_costs"],
    }
    candidates = [
        {
            "candidate_id": "exact",
            "tags": {"mechanism": ["other_family"]},
            "spec_hash": compute_spec_hash(card),
        },
        {"candidate_id": "variant", "tags": {**tags, "input": ["negative_return_shock"]}},
        {"candidate_id": "same_mech", "tags": {**tags, "input": ["funding_rate"], "time": ["1d"]}},
        {"candidate_id": "other_horizon", "tags": {**tags, "time": ["1d"]}},
        {"candidate_id": "contra", "tags": {**tags, "action": ["continuation"]}},
        {"candidate_id": "unrelated", "tags": {**tags, "mechanism": ["session_clock_transition"]}},
        {
            "candidate_id": "fts_hit",
            "tags": {},
            "text": "Liquidation cascades and constrained selling reverse after four hours.",
        },
        {"candidate_id": "fts_miss", "tags": {}, "text": "Weekend funding settles quietly."},
        {"candidate_id": "stopwords_only", "tags": {}, "text": "and a"},
    ]
    results = FTSPeerMatcher().match(card, candidates)
    labels = {r["candidate_id"]: (r["label"], r["stage"]) for r in results}
    assert labels == {
        "exact": ("exact_duplicate", "SPEC_HASH"),
        "variant": ("variant", "TAGS"),
        "same_mech": ("same_mechanism", "TAGS"),
        "other_horizon": ("same_mechanism", "TAGS"),
        "contra": ("contradictory", "TAGS"),
        "unrelated": ("unrelated", "TAGS"),
        "fts_hit": ("same_mechanism", "FTS5"),
        "fts_miss": ("unrelated", "FTS5"),
        "stopwords_only": ("unrelated", "FTS5"),
    }
    assert [r["candidate_id"] for r in results] == [c["candidate_id"] for c in candidates]
    by_id = {r["candidate_id"]: r for r in results}
    assert all(r["advisory_only"] is True for r in results)
    assert by_id["exact"]["spec_hash_match"] is True
    assert by_id["variant"]["tag_overlap"]["input"] == pytest.approx(0.5)
    assert by_id["fts_hit"]["fts_term_overlap"] >= 0.5
    assert by_id["fts_miss"]["fts_term_overlap"] < 0.5
    assert by_id["variant"]["fts_term_overlap"] is None


def test_fts_stage_applies_when_the_card_has_no_mechanism_tags() -> None:
    card = _card(mechanism_claim="UNRESOLVED", mechanism={"description": "liquidation cascades"})
    candidates = [
        {"candidate_id": "hit", "tags": {"mechanism": ["x"]}, "text": "after liquidation cascades"},
        {"candidate_id": "miss", "tags": {"mechanism": ["x"]}, "text": "quiet weekend"},
    ]
    labels = [r["label"] for r in FTSPeerMatcher().match(card, candidates)]
    assert labels == ["same_mechanism", "unrelated"]


def test_candidate_from_export_maps_hypothesis_fields() -> None:
    data = _record_data()
    data["hypothesis"]["spec_hash"] = compute_spec_hash(_card())
    candidate = candidate_from_export(ResearchExport.model_validate(data))
    assert candidate["candidate_id"] == "OWN_DEV:node_b:run_001:v1"
    assert candidate["tags"] == {
        "mechanism": ["forced_flow_reversal", "constrained_selling"],
        "input": ["negative_return_shock", "relative_volume"],
        "time": ["4h"],
        "action": ["reversal"],
        "falsification": ["no_increment_over_market_and_costs"],
    }
    [result] = FTSPeerMatcher().match(_card(), [candidate])
    assert result["label"] == "exact_duplicate"


@pytest.mark.parametrize(
    ("candidates", "message"),
    [
        ([{"tags": {}}], "candidate_id"),
        ([{"candidate_id": "a", "tags": {}}, {"candidate_id": "a", "tags": {}}], "duplicate"),
        ([{"candidate_id": "a", "tags": {"color": ["red"]}}], "unknown tag"),
        ([{"candidate_id": "a", "tags": {"time": "4h"}}], "list of strings"),
        ([{"candidate_id": "a", "tags": {"time": [4]}}], "list of strings"),
        ([{"candidate_id": "  ", "tags": {}}], "candidate_id"),
        ([{"candidate_id": "a", "tags": {}, "spec_hash": "nothex"}], "spec_hash"),
        ([{"candidate_id": "a", "tags": {}, "extra": 1}], "unexpected"),
    ],
)
def test_matcher_rejects_malformed_candidates(
    candidates: list[dict[str, Any]], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        FTSPeerMatcher().match(_card(), candidates)


@pytest.mark.parametrize(
    ("candidates", "message"),
    [
        (["not a mapping"], "must be a mapping"),
        ([{"candidate_id": "a", "tags": ["mechanism"]}], "tags must be a mapping"),
        ([{"candidate_id": "a", "tags": {}, "text": 3}], "text must be a string"),
    ],
)
def test_matcher_rejects_candidates_of_the_wrong_type(candidates: list[Any], message: str) -> None:
    with pytest.raises(TypeError, match=message):
        FTSPeerMatcher().match(_card(), candidates)


def test_matcher_threshold_must_be_a_fraction() -> None:
    for bad in (0.0, 1.5):
        with pytest.raises(ValueError, match="min_fts_term_overlap"):
            FTSPeerMatcher(min_fts_term_overlap=bad)


# ============================================================================= attempt 2 regressions
def _no_side_effects(env: Env) -> None:
    """Nothing reached either exchange, the quarantine or the ledger."""
    assert [p for p in _files(env.root / "exchange") if p.suffix == ".json"] == []
    assert env.quarantined() == []
    assert env.exposures() == []


# ----------------------------------------------------------------------------- B1 restricted content
_RESTRICTED_CASES = [
    pytest.param(
        _set("evaluation.scope", "AUDIT_PENDING"), "not a shareable scope", id="unlisted_scope"
    ),
    pytest.param(
        _set("evaluation.scope", "PROSPECTIVE"), "RESTRICTED:prospective", id="prospective"
    ),
    pytest.param(_set("evaluation.stage", 4), "stage 4 results are restricted", id="stage_4"),
    pytest.param(
        _set("evaluation.metrics_ref", "unreleased/result.json"),
        "RESTRICTED:unreleased",
        id="unreleased_metrics",
    ),
    pytest.param(
        _set("evaluation.trials_ref", "zone_b/trials.jsonl"),
        "RESTRICTED:zoneb",
        id="zone_b_trials",
    ),
]


@pytest.mark.parametrize(("mutate", "message"), _RESTRICTED_CASES)
def test_export_refuses_restricted_evaluation_content(
    env: Env, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = _record_data()
    mutate(data)
    with pytest.raises(RestrictedContentError, match=message):
        env.export(ResearchExport.model_validate(data))
    _no_side_effects(env)


@pytest.mark.parametrize(("mutate", "message"), _RESTRICTED_CASES)
def test_import_quarantines_restricted_evaluation_content(
    env: Env, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = _record_data()
    mutate(data)
    path, raw = env.place(data)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, "RESTRICTED_CONTENT")


def test_shareable_scopes_and_unevaluated_records_are_not_restricted() -> None:
    for scope in ("DISCOVERY", "ADAPTIVE_DEV", "LOCKED_HISTORICAL", "INTERNAL_ROBUSTNESS_GATE"):
        data = _record_data()
        data["evaluation"]["scope"] = scope
        assert find_restricted_content(ResearchExport.model_validate(data)) == []
    data = _record_data()
    data["evaluation"]["metrics_ref"] = None
    assert find_restricted_content(ResearchExport.model_validate(data)) == []
    unevaluated = ResearchExport.model_validate(_not_evaluated(_record_data()))
    assert find_restricted_content(unevaluated) == []


@pytest.mark.parametrize(
    ("text", "marker"),
    [
        ("access_token=<redacted>", "accesstoken"),
        ("refresh-token value", "refreshtoken"),
        ("token: abc", "assignment"),
        ("api key: <redacted>", "apikey"),
        ("pass word hunter2", "password"),
        ("passphrase <redacted>", "passphrase"),
        ("\uff30assword=<redacted>", "password"),
        ("pass\u200bword=<redacted>", "password"),
        ("pass&#119;ord=<redacted>", "password"),
        ("data%2Fsealed%2Fresult.json", "sealed"),
        ("x%25252525252541", "encoding_obfuscation"),
        ("person@example.invalid", "email_address"),
        ("contact=<redacted>", "contact"),
        ("phone <redacted>", "phone"),
        ("id 900101-1234567", "national_id_number"),
        ("my secret", "secret"),
        ("credentials file", "credential"),
        ("private key material", "privatekey"),
    ],
)
def test_export_blocks_obfuscated_credentials_and_personal_data(
    env: Env, text: str, marker: str
) -> None:
    record = _record()
    record.evaluation_accounting.statistical_limitations.extend([text])  # type: ignore[list-item]
    with pytest.raises(ExportBlockedError, match=marker):
        env.export(record)
    _no_side_effects(env)
    data = record.model_dump(mode="json")
    raw = _envelope_bytes(data)
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.import_(path)
    assert imported is False
    category = next(
        hit.split(":")[0] for hit in wire.scan_content(text) if hit.endswith(":" + marker)
    )
    reason = {
        "SECRET": "SECRET_DETECTED",
        "RESTRICTED": "RESTRICTED_CONTENT",
        "PERSONAL": "PERSONAL_DATA_DETECTED",
    }[category]
    _assert_quarantined(env, path, raw, result, reason)
    assert marker in result["detail"]


def test_ineligible_record_is_still_scanned_before_export(env: Env) -> None:
    # 07 §3 shares failures and successes alike; ineligibility never bypasses the scans.
    data = _record_data()
    data["sharing"]["eligible_for_peer_import"] = False
    data["evaluation"]["stage"] = 4
    with pytest.raises(RestrictedContentError, match="stage 4"):
        env.export(ResearchExport.model_validate(data))
    _no_side_effects(env)


# ----------------------------------------------------------------------------- B2 namespace isolation
def test_export_refuses_junction_redirect_into_the_other_namespace(env: Env) -> None:
    (env.own / "export").mkdir(parents=True)
    _link_dir(env.own / "export" / "node_b", env.wq / "export" / "node_b")
    with pytest.raises(ExchangePathError, match="symlink or junction"):
        env.export(_record())
    assert _files(env.wq / "export" / "node_b") == []
    assert [p for p in _files(env.own) if p.suffix == ".json"] == []


def test_export_refuses_a_junction_inside_its_own_exchange(env: Env) -> None:
    _link_dir(env.own / "export", env.own / "elsewhere")
    with pytest.raises(ExchangePathError, match="symlink or junction"):
        env.export(_record())
    assert _files(env.own) == []


def test_export_refuses_a_file_in_place_of_a_directory(env: Env) -> None:
    (env.own / "export").write_text("not a directory", encoding="utf-8")
    with pytest.raises(ExchangePathError, match="not a directory"):
        env.export(_record())
    assert [p.name for p in _files(env.own)] == ["export"]


def test_export_refuses_a_linked_predecessor(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    previous = env.export(_record())
    _simulate_link(monkeypatch, previous)
    with pytest.raises(ExportConflictError, match="has not been exported"):
        env.export(_record(version=2))
    assert not (env.own / "export" / "node_b" / "run_001_v2.json").exists()


def test_acl_rejects_exchange_roots_that_resolve_to_one_directory(tmp_path: Path) -> None:
    wq = tmp_path / "exchange" / "wq"
    link = tmp_path / "exchange" / "own_link"
    _link_dir(link, wq)
    with pytest.raises(SchemaValidationError, match="separate directories once resolved"):
        load_peer_acl(_write_acl(tmp_path, own=link, wq=wq))


def test_commit_refuses_junction_redirect_into_the_other_namespace(env: Env) -> None:
    (env.own / "export" / "node_a").mkdir(parents=True)
    _link_dir(env.own / "export" / "node_a" / "challenges", env.wq / "export" / "node_a")
    hashes = [card_commit_hash(card) for card in _cards("c1")]
    with pytest.raises(ExchangePathError, match="symlink or junction"):
        _commit(env, "node_a", "challenge_01", hashes)
    assert _files(env.root / "exchange") == []


# ----------------------------------------------------------------------------- M1 challenge identity
def test_commit_refuses_researchers_outside_the_acl(env: Env) -> None:
    hashes = [card_commit_hash(card) for card in _cards("c1")]
    with pytest.raises(PeerNotAllowedError, match="peer_ext"):
        _commit(env, "peer_ext", "challenge_01", hashes)
    assert _files(env.root / "exchange") == []


def test_commit_refuses_unregistered_exchange_roots(env: Env) -> None:
    hashes = [card_commit_hash(card) for card in _cards("c1")]
    elsewhere = env.root / "elsewhere"
    with pytest.raises(ExportBlockedError, match="not a registered exchange"):
        commit_challenge_hashes(
            "node_a", "challenge_01", hashes, exchange_root=elsewhere, acl_path=env.acl
        )
    assert _files(elsewhere) == [] and _files(env.root / "exchange") == []


def test_commit_defaults_to_the_repository_peer_acl(tmp_path: Path) -> None:
    hashes = [card_commit_hash(card) for card in _cards("c1")]
    with pytest.raises(ExportBlockedError, match="not a registered exchange"):
        commit_challenge_hashes("node_a", "challenge_01", hashes, exchange_root=tmp_path)
    assert _files(tmp_path) == []


def _rewrite_commit(commit: Path, **changes: Any) -> dict[str, Any]:
    stored: dict[str, Any] = json.loads(commit.read_text(encoding="utf-8"))
    stored.update(changes)
    bound = ("namespace", "researcher_id", "challenge_id", "card_hashes", "committed_at_utc")
    stored["commitment"] = canonical_json_hash({key: stored[key] for key in bound})
    commit.write_text(json.dumps(stored), encoding="utf-8")
    return stored


@pytest.fixture
def committed(env: Env) -> tuple[Path, list[dict[str, Any]]]:
    cards = _cards("c1", "c2")
    return _commit(env, "node_a", "challenge_01", [card_commit_hash(c) for c in cards]), cards


def test_reveal_rejects_identity_changed_without_the_commitment(
    env: Env, committed: tuple[Path, list[dict[str, Any]]]
) -> None:
    commit, cards = committed
    original = commit.read_text(encoding="utf-8")
    stored = json.loads(original)
    # The reviewer's case: identity, challenge and time all changed.
    stored.update(researcher_id="node_b", challenge_id="elsewhere", committed_at_utc="invalid")
    commit.write_text(json.dumps(stored), encoding="utf-8")
    with pytest.raises(CommitRevealError):
        _reveal(env, commit, cards)
    # Identity alone changed: the bound commitment no longer matches.
    stored = json.loads(original)
    stored["researcher_id"] = "node_b"
    commit.write_text(json.dumps(stored), encoding="utf-8")
    with pytest.raises(CommitRevealError, match="commitment does not match"):
        _reveal(env, commit, cards)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"researcher_id": "node_b"}, "does not match its path"),
        ({"challenge_id": "elsewhere"}, "does not match its path"),
        ({"namespace": "WQ_COMMERCIAL"}, "is not inside the WQ_COMMERCIAL exchange"),
    ],
)
def test_reveal_rejects_identity_that_does_not_match_the_commit_path(
    env: Env, committed: tuple[Path, list[dict[str, Any]]], changes: dict[str, Any], message: str
) -> None:
    commit, cards = committed
    _rewrite_commit(commit, **changes)
    with pytest.raises(CommitRevealError, match=message):
        _reveal(env, commit, cards)


def test_reveal_requires_a_valid_utc_commit_time(
    env: Env, committed: tuple[Path, list[dict[str, Any]]]
) -> None:
    commit, cards = committed
    _rewrite_commit(commit, committed_at_utc="2026-13-45T00:00:00.000000Z")
    with pytest.raises(CommitRevealError, match="not a UTC timestamp"):
        _reveal(env, commit, cards)


def test_reveal_requires_a_sorted_unique_hash_set(
    env: Env, committed: tuple[Path, list[dict[str, Any]]]
) -> None:
    commit, cards = committed
    stored = json.loads(commit.read_text(encoding="utf-8"))
    _rewrite_commit(commit, card_hashes=[stored["card_hashes"][0]] * 2)
    with pytest.raises(CommitRevealError, match="sorted and unique"):
        _reveal(env, commit, cards)


def test_reveal_rejects_malformed_commit_records(
    env: Env, committed: tuple[Path, list[dict[str, Any]]]
) -> None:
    commit, cards = committed
    stored = json.loads(commit.read_text(encoding="utf-8"))
    stored["extra"] = 1
    commit.write_text(json.dumps(stored), encoding="utf-8")
    with pytest.raises(CommitRevealError, match="invalid commit file"):
        _reveal(env, commit, cards)


def test_reveal_rejects_a_commit_copied_outside_the_exchange(
    env: Env, committed: tuple[Path, list[dict[str, Any]]]
) -> None:
    commit, cards = committed
    copy_path = env.root / "copy" / commit.name
    copy_path.parent.mkdir()
    copy_path.write_bytes(commit.read_bytes())
    with pytest.raises(CommitRevealError, match="is not inside a registered exchange"):
        _reveal(env, copy_path, cards)


def test_reveal_rejects_a_commit_by_a_researcher_outside_the_acl(
    env: Env, committed: tuple[Path, list[dict[str, Any]]]
) -> None:
    commit, cards = committed
    target = env.own / "export" / "peer_ext" / "challenges" / commit.name
    target.parent.mkdir(parents=True)
    target.write_bytes(commit.read_bytes())
    _rewrite_commit(target, researcher_id="peer_ext")
    with pytest.raises(PeerNotAllowedError, match="peer_ext"):
        _reveal(env, target, cards)


# ----------------------------------------------------------------------------- M2 malformed envelopes
def _raw_envelope(record_text: str, digest: str = "0" * 64) -> bytes:
    text = '{"envelope_version": "1.0", "record": ' + record_text
    return (text + f', "record_sha256": "{digest}"}}').encode("utf-8")


def _with_member(data: dict[str, Any], path: str, raw_value: str) -> str:
    """Record JSON where ``path`` holds literal JSON text (e.g. NaN)."""
    marker = "__RAW_MARKER__"
    _set(path, marker)(data)
    return json.dumps(data).replace(f'"{marker}"', raw_value)


def _lone_surrogate_value(data: dict[str, Any]) -> bytes:
    path = "evaluation_accounting.statistical_limitations"
    return _raw_envelope(_with_member(data, path, '["\\ud800"]'))


def _lone_surrogate_key(data: dict[str, Any]) -> bytes:
    return _raw_envelope(json.dumps(data)[:-1] + ', "\\udfff": 1}')


def _nan(data: dict[str, Any]) -> bytes:
    return _raw_envelope(_with_member(data, "evaluation.stage", "NaN"))


def _overflowing_float(data: dict[str, Any]) -> bytes:
    return _raw_envelope(_with_member(data, "evaluation.stage", "1e999"))


def _duplicate_member(data: dict[str, Any]) -> bytes:
    return _raw_envelope(json.dumps(data)[:-1] + ', "schema_version": "1.0"}')


def _deep_nesting(data: dict[str, Any]) -> bytes:
    return _raw_envelope("[" * 70 + "]" * 70)


def _parser_recursion(data: dict[str, Any]) -> bytes:
    return _raw_envelope("[" * 200_000 + "]" * 200_000)


@pytest.mark.parametrize(
    ("build", "reason"),
    [
        (_lone_surrogate_value, "INVALID_UNICODE"),
        (_lone_surrogate_key, "INVALID_UNICODE"),
        (_nan, "NONFINITE_NUMBER"),
        (_overflowing_float, "NONFINITE_NUMBER"),
        (_duplicate_member, "DUPLICATE_KEY"),
        (_deep_nesting, "NESTING_TOO_DEEP"),
        (_parser_recursion, "NESTING_TOO_DEEP"),
    ],
)
def test_malformed_envelopes_are_quarantined_with_a_specific_reason(
    env: Env, build: Callable[[dict[str, Any]], bytes], reason: str
) -> None:
    raw = build(_record_data())
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, reason)


def test_duplicate_eligibility_member_is_never_applied(env: Env) -> None:
    data = _record_data()
    data["sharing"]["eligible_for_peer_import"] = "__ELIGIBLE__"
    text = json.dumps(data).replace('"__ELIGIBLE__"', 'false, "eligible_for_peer_import": true')
    final = json.loads(text)  # a permissive parser keeps the last member
    raw = _raw_envelope(text, canonical_json_hash(final))
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, "DUPLICATE_KEY")


def test_oversized_peer_file_is_quarantined(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importer_module, "_MAX_FILE_BYTES", 64)
    raw = _envelope_bytes(_record_data())
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, "FILE_TOO_LARGE")


@pytest.mark.parametrize(
    "envelope",
    [
        pytest.param(["envelope_version", "record", "record_sha256"], id="list_of_envelope_keys"),
        pytest.param({"envelope_version": "2.0", "record": {}, "record_sha256": ""}, id="version"),
        pytest.param({"envelope_version": "1.0", "record": [], "record_sha256": ""}, id="record"),
        pytest.param({"envelope_version": "1.0", "record": {}, "record_sha256": 0}, id="hash"),
        pytest.param({"envelope_version": "1.0", "record": {}}, id="missing_key"),
    ],
)
def test_each_envelope_shape_check_quarantines(env: Env, envelope: Any) -> None:
    raw = json.dumps(envelope).encode("utf-8")
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, "ENVELOPE_INVALID")


def test_import_refuses_a_missing_file_inside_the_exchange(env: Env) -> None:
    with pytest.raises(FileNotFoundError, match="is not a file"):
        env.import_(env.own / "export" / "node_b" / "run_001_v1.json")
    _no_side_effects(env)


# ----------------------------------------------------------------------------- M3 contradictory records
def _drop(key: str) -> Callable[[dict[str, Any]], None]:
    def mutate(data: dict[str, Any]) -> None:
        del data[key]

    return mutate


def _independent(**changes: Any) -> Callable[[dict[str, Any]], None]:
    def mutate(data: dict[str, Any]) -> None:
        accounting = data["evaluation_accounting"]
        accounting["evidence_class"] = "INDEPENDENT_OOS"
        accounting.update(changes)

    return mutate


def _version_zero(data: dict[str, Any]) -> None:
    # The separate predecessor check cannot mask a missing lower bound here.
    data["version"] = 0
    data["supersedes"] = "OWN_DEV:node_b:run_001:v-1"


_UNSAFE_OBJECT = [{"kind": "t", "object_id": "../o", "sha256": ARTIFACT_HASH, "bytes": 1}]
_REVERSED_TIMES = {"start": "2023-03-01T16:00:00Z", "end": "2023-03-01T09:00:00Z"}
_CONTRADICTIONS = [
    pytest.param(
        _set("evaluation_accounting.periods_used", _REVERSED_TIMES),
        "start must not be after",
        id="reversed_same_day_times",
    ),
    pytest.param(_drop("schema_version"), "schema_version", id="missing_schema_version"),
    pytest.param(
        _set("sharing.eligible_for_peer_import", "yes"),
        "eligible_for_peer_import",
        id="string_eligibility",
    ),
    pytest.param(
        _set("evaluation_accounting.window_exposed_before_evaluation", "true"),
        "window_exposed_before_evaluation",
        id="string_window_exposure",
    ),
    pytest.param(
        _set("evaluation_accounting.evidence_class", "NOT_EVALUATED"),
        "cannot claim NOT_EVALUATED",
        id="evaluated_but_not_evaluated",
    ),
    pytest.param(
        _set("evaluation_accounting.evaluation_count", 31),
        "exceeds search_trials_total 30",
        id="more_evaluations_than_trials",
    ),
    pytest.param(
        _independent(window_exposed_before_evaluation=True),
        "INDEPENDENT_OOS requires window_exposed_before_evaluation false",
        id="independent_after_exposure",
    ),
    pytest.param(
        _independent(window_exposed_before_evaluation="UNKNOWN"),
        "INDEPENDENT_OOS requires window_exposed_before_evaluation false",
        id="independent_with_unknown_exposure",
    ),
    pytest.param(
        _independent(peer_evaluation_info_used=["OWN_DEV:node_a:release:v1"]),
        "cannot use peer evaluation information",
        id="independent_with_peer_evaluation",
    ),
    pytest.param(
        _independent(evidence_warnings=["POST_SELECTION_COMPARISON"]),
        "contradicts declared warnings",
        id="independent_with_exposure_warning",
    ),
    pytest.param(_set("provenance.code_hash", "invalid"), "code_hash", id="code_hash"),
    pytest.param(
        _set("provenance.data_manifest_id", "other"),
        "differs from evaluation_accounting.dataset_manifest_id",
        id="manifest_mismatch",
    ),
    pytest.param(_set("evaluation.metrics_ref", "a\\b.json"), "metrics_ref", id="backslash_ref"),
    pytest.param(_set("evaluation.metrics_ref", "C:x.json"), "metrics_ref", id="drive_ref"),
    pytest.param(_set("evaluation.trials_ref", "../x.jsonl"), "trials_ref", id="parent_ref"),
    pytest.param(_set("evaluation.trials_ref", "/abs.jsonl"), "trials_ref", id="absolute_ref"),
    pytest.param(_set("artifacts", _UNSAFE_OBJECT), "object_id", id="artifact_object_path"),
    pytest.param(_version_zero, "version", id="version_zero"),
]


@pytest.mark.parametrize(("mutate", "message"), _CONTRADICTIONS)
def test_schema_rejects_contradictory_records(
    mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = _record_data()
    mutate(data)
    with pytest.raises(ValidationError, match=message):
        ResearchExport.model_validate(data)


@pytest.mark.parametrize(("mutate", "message"), _CONTRADICTIONS)
def test_import_quarantines_contradictory_records(
    env: Env, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    data = _record_data()
    mutate(data)
    raw = _envelope_bytes(data)
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, "SCHEMA_INVALID")


def test_period_compares_complete_utc_bounds_with_inclusive_date_end() -> None:
    data = _record_data()
    data["evaluation_accounting"]["periods_used"] = {
        "start": "2023-03-01T16:00:00Z",
        "end": "2023-03-01",
    }
    record = ResearchExport.model_validate(data)
    assert record.evaluation_accounting.periods_used.end == "2023-03-01"


def _edit_acl(path: Path, edit: Callable[[dict[str, Any]], None]) -> Path:
    acl = yaml.safe_load(path.read_text(encoding="utf-8"))
    edit(acl)
    path.write_text(yaml.safe_dump(acl), encoding="utf-8")
    return path


def test_acl_requires_a_strict_charter_boolean(tmp_path: Path) -> None:
    path = _edit_acl(_write_acl(tmp_path), _set("external_peers_charter_signed", "yes"))
    with pytest.raises(SchemaValidationError, match="external_peers_charter_signed"):
        load_peer_acl(path)


def test_acl_requires_absolute_artifact_stores(tmp_path: Path) -> None:
    path = _edit_acl(_write_acl(tmp_path), _set("repos.wq_artifact_dir", "relative/store"))
    with pytest.raises(SchemaValidationError, match="paths must be absolute"):
        load_peer_acl(path)


# ----------------------------------------------------------------------------- M4 rewritten ineligible
def test_ineligible_rewrite_of_an_imported_version_is_a_conflict(env: Env) -> None:
    path = env.export(_record())
    assert env.import_(path)[1]["status"] == "IMPORTED"
    rewritten = _record_data()
    rewritten["sharing"]["eligible_for_peer_import"] = False
    raw = _envelope_bytes(rewritten)
    path.write_bytes(raw)
    imported, result = env.import_(path)
    assert imported is False and result["reason"] == "VERSION_CONFLICT"
    assert not path.exists() and Path(result["quarantine_path"]).read_bytes() == raw
    assert len(env.exposures()) == 1


# ----------------------------------------------------------------------------- M5 ledger consistency
def test_importer_requires_the_graph_of_its_own_ledger(tmp_path: Path) -> None:
    first, second = Env(tmp_path / "a"), Env(tmp_path / "b")
    with pytest.raises(LedgerMismatchError, match="not the importer ledger"):
        PeerImporter(first.acl, first.ledger, second.graph, first.quarantine)


def test_importer_requires_the_graph_zone_of_its_ledger(env: Env) -> None:
    other = ExposureGraph(AppendOnlyLedger(env.ledger.db_path, ZoneId.ZONE_C))
    with pytest.raises(LedgerMismatchError, match="zone"):
        PeerImporter(env.acl, env.ledger, other, env.quarantine)


def test_importer_requires_ledger_and_graph_types(env: Env) -> None:
    with pytest.raises(TypeError, match="AppendOnlyLedger"):
        PeerImporter(env.acl, object(), env.graph, env.quarantine)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="ExposureGraph"):
        PeerImporter(env.acl, env.ledger, object(), env.quarantine)  # type: ignore[arg-type]


def test_graph_failure_leaves_the_ledger_and_file_unchanged(env: Env) -> None:
    env.ledger.insert_record(
        "exposures",
        {
            "exposure_id": "local_bad",
            "evidence_scope_json": {"data_accessed": True},
            "source": "RUN_MANIFEST",
            "payload_json": {"artifact_refs": 123},
        },
    )
    path = env.export(_record())
    raw = path.read_bytes()
    with pytest.raises(PolicyViolationError, match="string arrays"):
        env.import_(path)
    assert len(env.exposures()) == 1
    assert path.read_bytes() == raw and env.quarantined() == []


class _DroppingGraph(ExposureGraph):
    """A graph whose walk loses peer exposures, to reach the post-insert lineage check."""

    def propagate_system_exposure(
        self, target_artifact_id: str, *, used_artifact_refs: list[str], parent_card_ids: list[str]
    ) -> tuple[list[str], list[str]]:
        evidence, warnings = super().propagate_system_exposure(
            target_artifact_id,
            used_artifact_refs=used_artifact_refs,
            parent_card_ids=parent_card_ids,
        )
        return [ref for ref in evidence if not ref.startswith("peer_import:")], warnings


def test_result_missing_the_new_exposure_is_rejected(env: Env) -> None:
    importer = PeerImporter(env.acl, env.ledger, _DroppingGraph(env.ledger), env.quarantine)
    path = env.export(_record())
    raw = path.read_bytes()
    with pytest.raises(ExposureLineageError, match="did not resolve"):
        importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert path.read_bytes() == raw and env.quarantined() == []
    assert env.exposures() == []
    assert env.import_(path)[1]["status"] == "IMPORTED"
    assert env.import_(path)[1]["status"] == "DUPLICATE_IGNORED"
    assert len(env.exposures()) == 1


# ----------------------------------------------------------------------------- M6 supersede lineage
def _run_versions() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    v1 = _record_data(researcher="node_a", run="v")
    v2 = _not_evaluated(_record_data(researcher="node_a", run="v", version=2))
    child = _not_evaluated(_record_data(researcher="node_b", run="child"))
    child["evaluation_accounting"]["peer_records_referenced"] = ["OWN_DEV:node_a:v:v2"]
    return v1, v2, child


def test_superseding_version_keeps_the_superseded_exposure(env: Env) -> None:
    v1, v2, child = _run_versions()
    first = _import(env, v1)
    second = _import(env, v2)
    assert first["exposure_id"] in second["inherited_exposure_ids"]
    assert "SHARED_EVALUATION_EXPOSURE" in second["evidence_warnings"]
    descendant = _import(env, child)
    inherited = set(descendant["inherited_exposure_ids"])
    assert {first["exposure_id"], second["exposure_id"]} <= inherited
    assert "SHARED_EVALUATION_EXPOSURE" in descendant["evidence_warnings"]
    rows = env.ledger.query_events(
        table="exposures", filters={"exposure_id": descendant["exposure_id"]}
    )
    assert rows[0]["source"] == "PEER_IMPORT"


def test_out_of_order_supersede_lineage_stays_conservative_then_resolves(env: Env) -> None:
    v1, v2, child = _run_versions()
    paths = [env.export(ResearchExport.model_validate(d)) for d in (v1, v2, child)]
    imported, early = env.import_(paths[2])
    assert imported is True
    assert "UNKNOWN_EXPOSURE" in early["exposure_warnings"]
    assert early["network_trial_count"] == "UNKNOWN"
    imported, middle = env.import_(paths[1])
    assert imported is True and "UNKNOWN_EXPOSURE" in middle["exposure_warnings"]
    imported, last = env.import_(paths[0])
    assert imported is True
    evidence, warnings = env.graph.propagate_system_exposure(
        early["record_key"], used_artifact_refs=[], parent_card_ids=[]
    )
    assert last["exposure_id"] in evidence and middle["exposure_id"] in evidence
    assert "SHARED_EVALUATION_EXPOSURE" in warnings and "UNKNOWN_EXPOSURE" not in warnings


# ----------------------------------------------------------------------------- M7 network uncertainty
def test_declared_unknown_network_count_is_kept_and_propagated(env: Env) -> None:
    declared = _not_evaluated(_record_data(researcher="node_a"))
    declared["evaluation_accounting"]["evidence_warnings"] = ["UNKNOWN_NETWORK_TRIAL_COUNT"]
    first = _import(env, declared)
    assert first["network_trial_count"] == "UNKNOWN" and first["has_unknown_peers"] is True
    assert first["network_trials_sum"] == 30
    second = _import(env, _not_evaluated(_record_data(researcher="node_b")))
    assert second["network_trials_sum"] == 60
    assert second["network_trial_count"] == "UNKNOWN" and second["has_unknown_peers"] is True
    assert "UNKNOWN_NETWORK_TRIAL_COUNT" in second["evidence_warnings"]


def test_reference_to_an_unknown_older_version_keeps_the_count_unknown(env: Env) -> None:
    v1 = _not_evaluated(_record_data(researcher="node_a"))
    v1["evaluation_accounting"]["search_trials_total"] = "UNKNOWN"
    _import(env, v1)
    _import(env, _not_evaluated(_record_data(researcher="node_a", version=2)))
    child = _not_evaluated(_record_data(researcher="node_b"))
    child["evaluation_accounting"]["peer_records_referenced"] = ["OWN_DEV:node_a:run_001:v1"]
    result = _import(env, child)
    assert result["network_trials_sum"] == 60
    assert result["network_trial_count"] == "UNKNOWN" and result["has_unknown_peers"] is True
    assert "UNKNOWN_NETWORK_TRIAL_COUNT" in result["evidence_warnings"]


def test_superseding_version_inherits_the_unknown_count_of_its_predecessor(env: Env) -> None:
    v1 = _not_evaluated(_record_data(researcher="node_a"))
    v1["evaluation_accounting"]["search_trials_total"] = "UNKNOWN"
    _import(env, v1)
    result = _import(env, _not_evaluated(_record_data(researcher="node_a", version=2)))
    # The superseded version stays in the lineage, so its uncertainty is inherited.
    assert result["network_trials_sum"] == 30
    assert result["network_trial_count"] == "UNKNOWN" and result["has_unknown_peers"] is True


def test_duplicate_result_reflects_uncertainty_inherited_later(env: Env) -> None:
    v1 = _not_evaluated(_record_data(researcher="node_a"))
    v1["evaluation_accounting"]["evidence_warnings"] = ["UNKNOWN_NETWORK_TRIAL_COUNT"]
    v2 = _not_evaluated(_record_data(researcher="node_a", version=2))
    env.stage(ResearchExport.model_validate(v1))
    export_research_record(
        ResearchExport.model_validate(v1), exchange_root=env.own, acl_path=env.acl
    )
    v2_path = env.export(ResearchExport.model_validate(v2))
    imported, first = env.import_(v2_path)
    assert imported is True and first["has_unknown_peers"] is True
    imported, _ = env.import_(env.own / "export" / "node_a" / "run_001_v1.json")
    assert imported is True
    imported, again = env.import_(v2_path)
    assert again["status"] == "DUPLICATE_IGNORED"
    assert again["has_unknown_peers"] is True and again["network_trial_count"] == "UNKNOWN"
    assert "UNKNOWN_NETWORK_TRIAL_COUNT" in again["evidence_warnings"]


# ----------------------------------------------------------------------------- M8 paging
def test_accounting_and_duplicates_cover_every_ledger_page(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(importer_module, "_PAGE_SIZE", 1)
    paths = [env.export(_record(run=f"run_{n}")) for n in (1, 2, 3)]
    counts = [env.import_(path)[1]["network_trial_count"] for path in paths]
    assert counts == [30, 60, 90]
    imported, retry = env.import_(paths[2])
    assert imported is True and retry["status"] == "DUPLICATE_IGNORED"
    changed = _record_data(run="run_1")
    changed["evaluation_accounting"]["search_trials_total"] = 31
    paths[0].write_bytes(_envelope_bytes(changed))
    imported, conflict = env.import_(paths[0])
    assert imported is False and conflict["reason"] == "VERSION_CONFLICT"
    assert len(env.exposures()) == 3


# ----------------------------------------------------------------------------- M9 artifact validity
def _corrupt_artifact(env: Env, how: str) -> None:
    path = env.artifact_path(_record())
    if how == "missing":
        path.unlink()
    elif how == "size":
        path.write_bytes(ARTIFACT_BYTES + b"x")
    elif how == "hash":
        path.write_bytes(bytes(reversed(ARTIFACT_BYTES)))
    else:
        real = env.root / "real_run"
        path.parent.rename(real)
        _link_dir(path.parent, real)


_ARTIFACT_CASES = [
    ("missing", "ARTIFACT_MISSING"),
    ("size", "ARTIFACT_SIZE_MISMATCH"),
    ("hash", "ARTIFACT_HASH_MISMATCH"),
    ("junction", "ARTIFACT_PATH_INVALID"),
]


@pytest.mark.parametrize(("how", "reason"), _ARTIFACT_CASES)
def test_export_verifies_artifacts_against_the_trusted_store(
    env: Env, how: str, reason: str
) -> None:
    env.stage(_record())
    _corrupt_artifact(env, how)
    error, detail = (
        (ExchangePathError, "symlink or junction")
        if how == "junction"
        else (ArtifactVerificationError, reason)
    )
    with pytest.raises(error, match=detail):
        export_research_record(_record(), exchange_root=env.own, acl_path=env.acl)
    _no_side_effects(env)


@pytest.mark.parametrize(("how", "reason"), _ARTIFACT_CASES)
def test_import_quarantines_artifacts_that_do_not_verify(env: Env, how: str, reason: str) -> None:
    path, raw = env.place(_record_data())
    _corrupt_artifact(env, how)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, reason)


def test_unreadable_artifact_is_refused(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(path: Path) -> tuple[int, str]:
        raise PermissionError(f"access denied: {path}")

    monkeypatch.setattr(exporter_module, "_artifact_digest", denied)
    with pytest.raises(ArtifactVerificationError, match="ARTIFACT_UNREADABLE"):
        env.export(_record())
    _no_side_effects(env)


def test_artifacts_without_a_registered_store_are_unverifiable(tmp_path: Path) -> None:
    env = Env(tmp_path, stores=False)
    with pytest.raises(ArtifactVerificationError, match="ARTIFACT_UNVERIFIABLE"):
        env.export(_record())
    _no_side_effects(env)
    data = _record_data()
    data["artifacts"] = []
    assert env.export(ResearchExport.model_validate(data)).is_file()


# ----------------------------------------------------------------------------- M10 comparability
def test_peers_with_other_data_or_versions_are_not_comparable(env: Env) -> None:
    first = _import(env, _record_data(researcher="node_a"))
    assert first["comparable"] is False and first["comparison"]["counterparts"] == []
    other = _record_data(researcher="node_b")
    other["hypothesis"]["id"] = "node_a_h001"
    other["provenance"]["data_manifest_id"] = "another"
    other["evaluation_accounting"]["dataset_manifest_id"] = "another"
    other["evaluation_accounting"]["evaluation_policy_version"] = "v2"
    second = _import(env, other)
    assert second["comparable"] is False
    assert second["comparison"]["mismatches"] == {
        first["record_key"]: [
            "data_manifest_id",
            "dataset_manifest_id",
            "evaluation_policy_version",
        ]
    }
    # Exposure accounting does not depend on comparability.
    assert second["network_trial_count"] == 60


def test_peers_with_the_same_data_and_versions_are_comparable(env: Env) -> None:
    first = _import(env, _record_data(researcher="node_a"))
    same = _record_data(researcher="node_b")
    same["evaluation_accounting"]["hypothesis_root_id"] = "node_a_root"
    result = _import(env, same)
    assert result["comparable"] is True
    assert result["comparison"]["counterparts"] == [first["record_key"]]
    _, again = env.import_(env.own / "export" / "node_b" / "run_001_v1.json")
    assert again["status"] == "DUPLICATE_IGNORED" and again["comparable"] is True


def test_comparison_matches_hypotheses_by_spec_hash(env: Env) -> None:
    spec = canonical_json_hash({"spec": 1})
    first = _record_data(researcher="node_a")
    first["hypothesis"]["spec_hash"] = spec
    _import(env, first)
    other = _record_data(researcher="node_b")
    other["hypothesis"]["spec_hash"] = spec
    other["provenance"]["policy_version"] = "v9"
    result = _import(env, other)
    assert result["comparison"]["mismatches"] == {"OWN_DEV:node_a:run_001:v1": ["policy_version"]}
    unrelated = _record_data(researcher="node_b", run="run_002")
    unrelated["hypothesis"]["id"] = "different"
    unrelated["evaluation_accounting"]["hypothesis_root_id"] = "different_root"
    assert _import(env, unrelated)["comparison"]["counterparts"] == []


def test_comparison_uses_latest_versions_of_other_runs_only(env: Env) -> None:
    _import(env, _record_data(researcher="node_a"))
    revised = _record_data(researcher="node_a", version=2)
    revised["evaluation_accounting"]["evaluation_policy_version"] = "v2"
    _import(env, revised)
    result = _import(env, _record_data(researcher="node_a", version=3))
    assert result["comparison"]["counterparts"] == []
    peer = _record_data(researcher="node_b")
    peer["evaluation_accounting"]["hypothesis_root_id"] = "node_a_root"
    peer["evaluation_accounting"]["evaluation_policy_version"] = "v2"
    outcome = _import(env, peer)
    assert outcome["comparison"]["counterparts"] == ["OWN_DEV:node_a:run_001:v3"]
    assert outcome["comparison"]["mismatches"] == {
        "OWN_DEV:node_a:run_001:v3": ["evaluation_policy_version"]
    }


# ----------------------------------------------------------------------------- M11 named removals
def test_acl_requires_absolute_wq_exchange_with_absolute_own(tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError, match="paths must be absolute"):
        load_peer_acl(_write_acl(tmp_path, wq=Path("relative/wq")))


def test_importer_refuses_quarantine_that_contains_an_exchange(env: Env) -> None:
    with pytest.raises(SchemaValidationError, match="must be separate directories"):
        PeerImporter(env.acl, env.ledger, env.graph, env.root / "exchange")
    with pytest.raises(SchemaValidationError, match="must be separate directories"):
        PeerImporter(env.acl, env.ledger, env.graph, env.own / "quarantine")


@pytest.mark.parametrize(
    "token", ["unreleased", "sealed", "zone_b", "vault", "prospective", "restricted", "unseal"]
)
def test_every_restricted_reference_token_is_refused(env: Env, token: str) -> None:
    data = _record_data()
    data["evaluation"]["metrics_ref"] = f"bundle/{token}/metrics.json"
    with pytest.raises(RestrictedContentError, match="RESTRICTED:" + token.replace("_", "")):
        env.export(ResearchExport.model_validate(data))
    _no_side_effects(env)


@pytest.mark.parametrize(
    "warning",
    ["SHARED_EVALUATION_EXPOSURE", "OVERLAPPING_MARKET_SAMPLE", "POST_SELECTION_COMPARISON"],
)
def test_independent_claim_contradicts_each_exposure_warning(warning: str) -> None:
    data = _record_data()
    _independent(evidence_warnings=[warning])(data)
    with pytest.raises(ValidationError, match="contradicts declared warnings"):
        ResearchExport.model_validate(data)


def test_acl_rejects_lexically_nested_roots_even_when_they_resolve_apart(tmp_path: Path) -> None:
    wq = tmp_path / "exchange" / "wq"
    _link_dir(wq / "own_link", tmp_path / "elsewhere" / "own")
    with pytest.raises(SchemaValidationError, match="must be separate directories"):
        load_peer_acl(_write_acl(tmp_path, own=wq / "own_link", wq=wq))


def test_mutually_referencing_peer_records_resolve_without_looping(env: Env) -> None:
    first = _not_evaluated(_record_data(researcher="node_a"))
    first["evaluation_accounting"]["peer_records_referenced"] = ["OWN_DEV:node_b:run_001:v1"]
    second = _not_evaluated(_record_data(researcher="node_b"))
    second["evaluation_accounting"]["peer_records_referenced"] = ["OWN_DEV:node_a:run_001:v1"]
    assert _import(env, first)["network_trial_count"] == "UNKNOWN"
    result = _import(env, second)
    assert result["network_trials_sum"] == 60
    # The first record's stored UNKNOWN stays in its lineage (append-only, conservative) ...
    assert result["network_trial_count"] == "UNKNOWN"
    # ... while a record outside that lineage sees the now fully resolved network.
    later = _import(env, _not_evaluated(_record_data(researcher="node_a", run="run_009")))
    assert later["network_trial_count"] == 90 and later["has_unknown_peers"] is False


def test_card_tags_include_map_cell_family_list_values_and_data_fields() -> None:
    card = _card(
        mechanism={
            "family": ["forced_flow_reversal", 7],
            "mechanism": "constrained selling",
            "inputs": "negative_return_shock",
        },
        map_cell={"mechanism_family": "liquidity_provision"},
        data_requirements=[{"field": "funding_rate", "fields": ["open_interest"]}],
    )
    tags = card_tags(card)
    assert tags["mechanism"] == frozenset(
        {"forced_flow_reversal", "constrained_selling", "liquidity_provision"}
    )
    assert tags["input"] == frozenset({"negative_return_shock", "funding_rate", "open_interest"})


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        # strict=True: no lax coercion of bytes to str or of numeric strings to int.
        ("researcher_id", b"node_b", "researcher_id"),
        ("campaign_id", b"challenge_01", "campaign_id"),
        ("provenance.code_hash", CODE_HASH.encode("ascii"), "code_hash"),
        ("evaluation_accounting.periods_used.start", b"2022-01-01", "start"),
        ("evaluation.metrics_ref", b"metrics.json", "metrics_ref"),
        ("evaluation_accounting.evaluation_count", "1", "evaluation_count"),
        ("evaluation_accounting.cohort_id", b"cohort_1", "cohort_id"),
        ("version", True, "version"),
        ("supersedes", b"OWN_DEV:node_b:run_000:v1", "supersedes"),
        # bounds and patterns of the shared field types
        ("evaluation.stage", -1, "greater than or equal to 0"),
        ("evaluation_accounting.search_trials_total", -1, "greater than or equal to 0"),
        ("campaign_id", "   ", "String should match pattern"),
        ("evaluation_accounting.evidence_scope.instruments", [], "instruments"),
        ("evaluation_accounting.windows", {}, "windows"),
    ],
)
def test_shared_field_types_are_strict(path: str, value: Any, message: str) -> None:
    data = _record_data()
    _set(path, value)(data)
    with pytest.raises(ValidationError, match=message):
        ResearchExport.model_validate(data)


def test_acl_requires_at_least_one_solo_node(tmp_path: Path) -> None:
    path = _edit_acl(_write_acl(tmp_path), _set("allowed_solo_nodes", []))
    with pytest.raises(SchemaValidationError, match="allowed_solo_nodes"):
        load_peer_acl(path)


def test_commit_rejects_non_string_identifiers(env: Env) -> None:
    hashes = [card_commit_hash(card) for card in _cards("c1")]
    with pytest.raises(ValueError, match="researcher_id is not a safe path identifier"):
        _commit(env, 7, "challenge_01", hashes)  # type: ignore[arg-type]
    assert _files(env.root / "exchange") == []


@pytest.mark.parametrize("card_hashes", [[], ["XYZ"]], ids=["empty", "not_hex"])
def test_reveal_rejects_commit_records_with_invalid_hash_sets(
    env: Env, committed: tuple[Path, list[dict[str, Any]]], card_hashes: list[str]
) -> None:
    commit, cards = committed
    _rewrite_commit(commit, card_hashes=card_hashes)
    with pytest.raises(CommitRevealError, match="invalid commit file"):
        _reveal(env, commit, cards)


def test_commit_rejects_non_string_card_hashes(env: Env) -> None:
    with pytest.raises(ValueError, match="is not a lowercase SHA-256 hex digest"):
        _commit(env, "node_a", "challenge_01", [7])  # type: ignore[list-item]
    assert _files(env.root / "exchange") == []


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> _FrozenDatetime:
        return cls(2026, 1, 2, 3, 4, 5, 6, tzinfo=tz)


@pytest.mark.parametrize("existing", ["entry", "sidecar"])
def test_quarantine_never_overwrites_an_existing_entry(
    env: Env, monkeypatch: pytest.MonkeyPatch, existing: str
) -> None:
    monkeypatch.setattr(importer_module, "datetime", _FrozenDatetime)
    raw = _envelope_bytes(_record_data(researcher="peer_ext"))
    path = _place(env.own, "peer_ext", "run_001_v1.json", raw)
    stem = f"20260102T030405000006Z_{hashlib.sha256(raw).hexdigest()[:30]}"
    occupied = env.quarantine / (stem + (".quarantine" if existing == "entry" else ".reason.json"))
    occupied.parent.mkdir(parents=True)
    occupied.write_text("earlier", encoding="utf-8")
    with pytest.raises(wire.QuarantinePathError, match="already exists"):
        env.import_(path)
    assert path.read_bytes() == raw
    assert occupied.read_text(encoding="utf-8") == "earlier"
    assert [p.name for p in _files(env.quarantine)] == [occupied.name]


def test_fts_card_text_includes_nested_mechanism_and_return_source_text() -> None:
    card = _card(
        mechanism_claim="UNRESOLVED",
        mechanism={"description": "orderbook imbalance"},
        return_source={"drivers": ["queue depletion"]},
    )
    candidates = [
        {"candidate_id": "from_mechanism", "tags": {}, "text": "orderbook imbalance"},
        {"candidate_id": "from_return_source", "tags": {}, "text": "queue depletion"},
    ]
    labels = [r["label"] for r in FTSPeerMatcher().match(card, candidates)]
    assert labels == ["same_mechanism", "same_mechanism"]


def test_tag_overlap_is_undefined_when_either_side_has_no_tags() -> None:
    card = _card(mechanism={"family": "forced_flow_reversal", "mechanism": "constrained selling"})
    candidates = [
        {
            "candidate_id": "peer_inputs",
            "tags": {"mechanism": ["forced_flow_reversal"], "input": ["x"]},
        },
        {"candidate_id": "no_inputs", "tags": {"mechanism": ["forced_flow_reversal"]}},
    ]
    results = FTSPeerMatcher().match(_card(), candidates[1:]) + FTSPeerMatcher().match(
        card, candidates[:1]
    )
    assert [r["tag_overlap"]["input"] for r in results] == [None, None]


def _root_bytes(env: Env) -> dict[Path, bytes]:
    roots = (env.own, env.wq, *env.stores.values(), env.quarantine)
    return {path: path.read_bytes() for root in roots for path in _files(root)}


def _raw_rejection(env: Env, data: dict[str, Any], reason: str) -> dict[str, Any]:
    before = _root_bytes(env)
    raw = _envelope_bytes(data)
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, reason)
    assert {
        path: contents
        for path, contents in _root_bytes(env).items()
        if not path.is_relative_to(env.quarantine)
    } == before
    return result


@pytest.mark.parametrize(
    ("sample", "reason"),
    [
        ("access_token=<redacted>", "SECRET_DETECTED"),
        ("api key: <redacted>", "SECRET_DETECTED"),
        ("contact=person@example.invalid", "PERSONAL_DATA_DETECTED"),
        ("data%2Fsealed%2Fresult.json", "RESTRICTED_CONTENT"),
        ("Ｐassword=<redacted>", "SECRET_DETECTED"),
        ("ZONE_B/result.json", "RESTRICTED_CONTENT"),
        ("%7Aone%5Fb%2Fresult.json", "RESTRICTED_CONTENT"),
        ("unreleased%2Fresult.json", "RESTRICTED_CONTENT"),
        ("restricted/metrics.json", "RESTRICTED_CONTENT"),
        ("sealed/result.json", "RESTRICTED_CONTENT"),
        ("Zone B unreleased evaluation result", "RESTRICTED_CONTENT"),
        ("id_token=<redacted>", "SECRET_DETECTED"),
        ("full_name=<redacted>", "PERSONAL_DATA_DETECTED"),
        ("date_of_birth=<redacted>", "PERSONAL_DATA_DETECTED"),
        ("live_account_id=<redacted>", "PERSONAL_DATA_DETECTED"),
    ],
)
@pytest.mark.parametrize(
    "location",
    [
        "evaluation_accounting.statistical_limitations",
        "hypothesis.mechanism",
    ],
)
def test_review_content_reproductions(env: Env, sample: str, reason: str, location: str) -> None:
    data = _record_data()
    _set(location, [sample] if location.endswith("limitations") else sample)(data)
    with pytest.raises(ValidationError, match=location):
        ResearchExport.model_validate(data)
    _no_side_effects(env)
    _raw_rejection(env, data, reason)


@pytest.mark.parametrize(
    ("sample", "error_name"),
    [
        ("ZONE_B_RESULT", "RestrictedContentError"),
        ("UNRELEASED_RESULT", "RestrictedContentError"),
        ("ACCESS_TOKEN_REDACTED", "SecretDetectedError"),
        ("LIVE_ACCOUNT_ID", "PersonalDataError"),
    ],
)
@pytest.mark.parametrize("location", ["hypothesis.mechanism", "evaluation.failure_tags"])
def test_export_scans_pattern_valid_content(
    env: Env,
    sample: str,
    error_name: str,
    location: str,
) -> None:
    data = _record_data()
    _set(
        location,
        sample.lower()
        if location.endswith("mechanism")
        else [
            "INSUFFICIENT_EVIDENCE",
            sample,
        ],
    )(data)
    before = _root_bytes(env)
    with pytest.raises(getattr(wire, error_name)):
        export_research_record(
            ResearchExport.model_validate(data),
            exchange_root=env.own,
            acl_path=env.acl,
        )
    assert _root_bytes(env) == before
    _no_side_effects(env)


def test_scan_valid_fixture_is_clean() -> None:
    assert wire.scan_content(_record_data()) == []
    schema = ResearchExport.model_json_schema()
    field_names = [
        *schema["properties"],
        *(key for model in schema["$defs"].values() for key in model.get("properties", {})),
    ]
    assert wire.scan_content(field_names) == []


@pytest.mark.parametrize(
    ("sample", "markers"),
    [
        pytest.param("％73ealed/result.json", ["RESTRICTED:sealed"], id="fullwidth_percent"),
        pytest.param("%EF%BC%B0assword=<redacted>", ["SECRET:password"], id="encoded_fullwidth"),
        pytest.param("to\u200bken=<redacted>", ["SECRET:assignment"], id="zero_width"),
        pytest.param("x％252541", [], id="settled"),
        pytest.param("x%25252525252541", ["RESTRICTED:encoding_obfuscation"], id="decode_limit"),
        pytest.param("pass&#119;ord=<redacted>", ["SECRET:password"], id="html"),
        pytest.param(r"bearer \abcdefg", ["SECRET:bearer"], id="slash"),
    ],
)
def test_scan_normalization_controls(sample: str, markers: list[str]) -> None:
    assert wire.scan_content({"nested": [{sample: 1}]}) == markers


@pytest.mark.parametrize(
    "needle",
    [
        "zoneb",
        "sealed",
        "unseal",
        "unreleased",
        "vault",
        "prospective",
        "restricted",
    ],
)
def test_scan_flags_each_restricted_needle_alone(needle: str) -> None:
    assert wire.scan_content(needle) == [f"RESTRICTED:{needle}"]


@pytest.mark.parametrize(
    ("sample", "marker"),
    [
        *[
            (word, word)
            for word in (
                "password",
                "passwd",
                "passphrase",
                "secret",
                "credential",
                "fernet",
                "cookie",
                "apikey",
                "privatekey",
                "accesstoken",
                "refreshtoken",
                "idtoken",
                "bearertoken",
            )
        ],
        ("auth_token=<redacted>", "authtoken"),
        ("session_token=<redacted>", "sessiontoken"),
        ("api_token=<redacted>", "apitoken"),
        ("token=<redacted>", "assignment"),
        ("bearer abcdefgh", "bearer"),
        ("AKIAABCDEFGHIJKLMNOP", "aws_access_key"),
        ("sk-abcdefghijklmnopqrst", "api_token"),
    ],
)
def test_scan_flags_each_secret_needle_alone(env: Env, sample: str, marker: str) -> None:
    hits = wire.scan_content(sample)
    expected = [f"SECRET:{marker}"]
    if marker in {"authtoken", "sessiontoken", "apitoken"}:
        expected.append("SECRET:assignment")
        expected.sort()
    assert hits == expected
    _assert_blocked_raw_content(env, sample, "SECRET_DETECTED", hits, "SecretDetectedError")


@pytest.mark.parametrize(
    ("sample", "marker"),
    [
        *[
            (word, word)
            for word in (
                "contact",
                "phone",
                "fullname",
                "firstname",
                "lastname",
                "dateofbirth",
                "birthdate",
                "nationalid",
                "passport",
                "socialsecurity",
                "homeaddress",
                "liveaccount",
                "brokeraccount",
                "accountnumber",
                "accountholder",
            )
        ],
        ("email=<redacted>", "email"),
        ("person@example.invalid", "email_address"),
        ("900101-1234567", "national_id_number"),
    ],
)
def test_scan_flags_each_personal_needle_alone(env: Env, sample: str, marker: str) -> None:
    hits = [f"PERSONAL:{marker}"]
    assert wire.scan_content(sample) == hits
    _assert_blocked_raw_content(env, sample, "PERSONAL_DATA_DETECTED", hits, "PersonalDataError")


def _assert_blocked_raw_content(
    env: Env,
    sample: str,
    reason: str,
    hits: list[str],
    error_name: str,
) -> None:
    record = _record()
    record.evaluation_accounting.statistical_limitations.extend([sample])  # type: ignore[list-item]
    before = _root_bytes(env)
    with pytest.raises(getattr(wire, error_name)) as error:
        export_research_record(record, exchange_root=env.own, acl_path=env.acl)
    assert all(hit in str(error.value) for hit in hits)
    assert _root_bytes(env) == before
    assert env.exposures() == []
    result = _raw_rejection(env, record.model_dump(mode="json"), reason)
    assert result["detail"] == ", ".join(hits)


def test_scan_reason_precedence_reports_all_markers(env: Env) -> None:
    _assert_blocked_raw_content(
        env,
        "vault password firstname",
        "RESTRICTED_CONTENT",
        ["PERSONAL:firstname", "RESTRICTED:vault", "SECRET:password"],
        "RestrictedContentError",
    )


@pytest.mark.parametrize(
    ("challenge", "reason", "error_name"),
    [
        ("ZONE_B_SEALED", "RESTRICTED_CONTENT", "RestrictedContentError"),
        ("access_token_redacted", "SECRET_DETECTED", "SecretDetectedError"),
    ],
)
def test_challenge_content_validated_on_commit_and_reveal(
    env: Env,
    challenge: str,
    reason: str,
    error_name: str,
) -> None:
    cards = _cards("first")
    hashes = [card_commit_hash(cards[0])]
    with pytest.raises(getattr(wire, error_name)):
        _commit(env, "node_b", challenge, hashes)
    _no_side_effects(env)
    original = _commit(env, "node_b", "challenge", hashes)
    crafted = original.rename(original.with_name(f"{challenge}.commit.json"))
    _rewrite_commit(crafted, challenge_id=challenge)
    before = _root_bytes(env)
    with pytest.raises(CommitRevealError, match=reason):
        _reveal(env, crafted, cards)
    assert _root_bytes(env) == before
    assert env.exposures() == []


def test_bundle_ref_rejects_dot_segment() -> None:
    data = _record_data()
    _set("evaluation.metrics_ref", "bundle/./metrics.json")(data)
    with pytest.raises(ValidationError, match="metrics_ref"):
        ResearchExport.model_validate(data)


def test_sharing_classification_rejects_unknown_value() -> None:
    with pytest.raises(ValidationError, match="classification"):
        wire.ExportSharing(classification="OTHER", eligible_for_peer_import=True)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "field",
    [
        "schema_version",
        "namespace",
        "researcher_id",
        "challenge_id",
        "card_hashes",
        "committed_at_utc",
        "commitment",
    ],
)
def test_reveal_rejects_duplicate_commit_member_even_if_equal(
    env: Env,
    committed: tuple[Path, list[dict[str, Any]]],
    field: str,
) -> None:
    path, cards = committed
    original = path.read_text(encoding="utf-8")
    repeated = json.dumps({field: json.loads(original)[field]})[1:-1]
    path.write_text(original.rstrip()[:-1] + "," + repeated + "}", encoding="utf-8")
    before = _root_bytes(env)
    with pytest.raises(CommitRevealError, match="DUPLICATE_KEY"):
        _reveal(env, path, cards)
    assert _root_bytes(env) == before
    assert env.exposures() == []


def test_reveal_rejects_recomputed_schema_version_1_0(
    env: Env,
    committed: tuple[Path, list[dict[str, Any]]],
) -> None:
    path, cards = committed
    _rewrite_commit(path, schema_version="1.0")
    with pytest.raises(CommitRevealError, match="schema_version"):
        _reveal(env, path, cards)


def test_reveal_rejects_recomputed_invalid_namespace(
    env: Env,
    committed: tuple[Path, list[dict[str, Any]]],
) -> None:
    path, cards = committed
    _rewrite_commit(path, namespace="WRONG")
    with pytest.raises(CommitRevealError, match="namespace"):
        _reveal(env, path, cards)


def test_reveal_rejects_reversed_unique_hashes(
    env: Env,
    committed: tuple[Path, list[dict[str, Any]]],
) -> None:
    path, cards = committed
    reversed_hashes = sorted({card_commit_hash(card) for card in cards}, reverse=True)
    assert len(reversed_hashes) > 1
    _rewrite_commit(path, card_hashes=reversed_hashes)
    with pytest.raises(CommitRevealError, match="sorted and unique"):
        _reveal(env, path, cards)


def test_reveal_rejects_non_dict_card(
    env: Env,
    committed: tuple[Path, list[dict[str, Any]]],
) -> None:
    path, _ = committed
    with pytest.raises(ValueError, match="non-empty card objects"):
        _reveal(env, path, ["x"])  # type: ignore[list-item]


def _simulate_link(
    monkeypatch: pytest.MonkeyPatch,
    target: Path,
    *,
    reparse: bool = False,
) -> None:
    real = os.lstat

    def fake(path: Path) -> os.stat_result:
        if path != target:
            return real(path)
        mode = stat.S_IFDIR if reparse else stat.S_IFLNK
        attributes = {"st_file_attributes": stat.FILE_ATTRIBUTE_REPARSE_POINT} if reparse else {}
        return os.stat_result((mode, 0, 0, 0, 0, 0, 0, 0, 0, 0), attributes)

    if reparse:
        monkeypatch.setattr(wire, "_IS_WINDOWS", True)
    monkeypatch.setattr(wire, "_lstat", fake)


def test_redirect_seam_symlink_mode_blocks_write(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = env.own / "export" / "node_b"
    _simulate_link(monkeypatch, directory)
    with pytest.raises(ExchangePathError, match="symlink"):
        export_research_record(
            _record().model_copy(update={"artifacts": []}),
            exchange_root=env.own,
            acl_path=env.acl,
        )
    _no_side_effects(env)
    assert not directory.parent.exists()


def test_redirect_seam_reparse_attribute_blocks_write(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = env.own / "export" / "node_b" / "run_001_v1.json"
    _simulate_link(monkeypatch, target, reparse=True)
    with pytest.raises(ExchangePathError, match="reparse_point"):
        export_research_record(
            _record().model_copy(update={"artifacts": []}),
            exchange_root=env.own,
            acl_path=env.acl,
        )
    _no_side_effects(env)
    assert not target.parent.parent.exists()


def test_linked_final_artifact_component_rejected(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _record()
    env.stage(record)
    target = env.artifact_path(record)
    before = _root_bytes(env)
    _simulate_link(monkeypatch, target)
    with pytest.raises(ExchangePathError, match="symlink"):
        export_research_record(record, exchange_root=env.own, acl_path=env.acl)
    assert _root_bytes(env) == before
    assert env.exposures() == []


def test_import_unsafe_artifact_target_quarantines(env: Env) -> None:
    path, raw = env.place(_record_data())
    _corrupt_artifact(env, "junction")
    before_wq = _files(env.wq)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, "ARTIFACT_PATH_INVALID")
    assert _files(env.wq) == before_wq


def test_import_revalidates_quarantine_after_constructor(env: Env) -> None:
    raw = b"invalid JSON\n"
    source = _place(env.own, "node_b", "run_001_v1.json", raw)
    redirect = env.wq / "export" / "node_b"
    _link_dir(env.quarantine, redirect)
    before = _root_bytes(env)
    with pytest.raises(wire.QuarantinePathError, match="separate directories"):
        env.import_(source)
    assert source.read_bytes() == raw
    assert _root_bytes(env) == before
    assert env.exposures() == []


@pytest.mark.parametrize("location", ["exchange", "store"])
@pytest.mark.parametrize("prefix", ["\\\\?\\", "\\\\.\\", "//?/", "//./", "unc"])
def test_acl_refuses_non_plain_roots(
    env: Env, monkeypatch: pytest.MonkeyPatch, location: str, prefix: str
) -> None:
    source, raw = env.place(_record_data())
    wq_exchange = env.wq
    if location == "exchange":
        wq_exchange = env.own / "nested_wq"
        overrides = {
            "own_exchange_dir": _non_plain_path(env.own, prefix),
            "wq_exchange_dir": str(wq_exchange),
        }
    else:
        overrides = {
            "wq_artifact_dir": _non_plain_path(env.stores["OWN_DEV"], prefix),
        }
    forbidden = Path(overrides["own_exchange_dir" if location == "exchange" else "wq_artifact_dir"])
    _assert_no_alias_resolution(monkeypatch, forbidden)
    _edit_acl(env.acl, lambda acl: acl["repos"].update(overrides))
    _assert_invalid_root_config(env, source, raw, wq_exchange, "plain drive-letter")


def _non_plain_path(path: Path, prefix: str) -> str:
    if prefix == "unc":
        return "\\\\localhost\\" + path.drive[0] + "$\\" + str(path.relative_to(path.anchor))
    return prefix + (path.as_posix() if prefix.startswith("//") else str(path))


def _assert_no_alias_resolution(monkeypatch: pytest.MonkeyPatch, forbidden: Path) -> None:
    resolve = Path.resolve

    def resolve_path(path: Path, strict: bool = False) -> Path:
        assert path != forbidden, "invalid root reached filesystem resolution"
        return resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve_path)


def _assert_invalid_root_config(
    env: Env, source: Path, raw: bytes, wq_exchange: Path, message: str
) -> None:
    before = _root_bytes(env)
    with pytest.raises(SchemaValidationError, match=message):
        export_research_record(
            _record(namespace="WQ_COMMERCIAL"), exchange_root=wq_exchange, acl_path=env.acl
        )
    with pytest.raises(SchemaValidationError, match=message):
        env.import_(source)
    with pytest.raises(SchemaValidationError, match=message):
        PeerImporter(env.acl, env.ledger, env.graph, env.quarantine)
    assert source.read_bytes() == raw
    assert _root_bytes(env) == before
    assert env.exposures() == []


@pytest.mark.parametrize("prefix", ["\\\\?\\", "unc", "relative"])
def test_importer_refuses_non_plain_quarantine(
    env: Env, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    raw = b"invalid JSON\n"
    source = _place(env.own, "node_b", "run_001_v1.json", raw)
    redirect = env.wq / "export" / "node_b"
    redirect.mkdir(parents=True)
    alias = "relative/quarantine" if prefix == "relative" else _non_plain_path(redirect, prefix)
    _assert_no_alias_resolution(monkeypatch, Path(alias))
    before = _root_bytes(env)
    with pytest.raises(wire.QuarantinePathError, match="plain drive-letter"):
        PeerImporter(env.acl, env.ledger, env.graph, Path(alias))
    assert source.read_bytes() == raw
    assert _root_bytes(env) == before
    assert env.exposures() == []

    # Export only sees configured ACL roots. The very same spelling is invalid there too.
    _edit_acl(env.acl, lambda acl: acl["repos"].update(wq_artifact_dir=alias))
    _assert_invalid_root_config(env, source, raw, env.wq, "plain drive-letter")


def _leave_alias_unresolved(monkeypatch: pytest.MonkeyPatch, unresolved: Path) -> None:
    resolve = Path.resolve

    def resolve_path(path: Path, strict: bool = False) -> Path:
        # Model a local alias whose spelling survives path resolution. I/O uses the real junction.
        return path if path == unresolved else resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve_path)


@pytest.mark.parametrize("aliased_root", ["own", "wq"])
@pytest.mark.parametrize("exists", [True, False])
def test_acl_checks_ancestor_identity_in_both_directions(
    env: Env, monkeypatch: pytest.MonkeyPatch, aliased_root: str, exists: bool
) -> None:
    source, raw = env.place(_record_data())
    outer = env.wq if aliased_root == "own" else env.own
    alias = env.root / "alias"
    _link_dir(alias, outer.parent)
    inner = alias / outer.name / "inner"
    if exists:
        inner.mkdir()
    _leave_alias_unresolved(monkeypatch, inner)
    assert not inner.is_relative_to(outer)
    assert not inner.resolve().is_relative_to(outer.resolve())
    _edit_acl(
        env.acl, lambda acl: acl["repos"].update({f"{aliased_root}_exchange_dir": str(inner)})
    )
    _assert_invalid_root_config(
        env, source, raw, inner if aliased_root == "wq" else env.wq, "filesystem identity"
    )


def test_acl_fails_closed_when_ancestor_identity_is_inaccessible(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, raw = env.place(_record_data())
    stat_path = os.stat
    blocked = env.wq.parent

    def inaccessible(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if path == blocked:
            raise PermissionError(f"cannot stat {blocked}")
        return stat_path(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", inaccessible)
    _assert_invalid_root_config(env, source, raw, env.wq, "cannot check filesystem identity")


def test_import_rechecks_quarantine_ancestor_identity_at_use(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, raw = env.place(_record_data())
    alias = env.root / "alias"
    quarantine = alias / env.wq.name / "export" / "node_b"
    importer = PeerImporter(env.acl, env.ledger, env.graph, quarantine)
    _link_dir(alias, env.wq.parent)
    _leave_alias_unresolved(monkeypatch, quarantine)
    before = _root_bytes(env)
    with pytest.raises(wire.QuarantinePathError, match="filesystem identity"):
        importer.import_peer_file(source, active_namespace="OWN_DEV")
    assert source.read_bytes() == raw
    assert _root_bytes(env) == before
    assert env.exposures() == []


@pytest.mark.parametrize("root_kind", ["exchange", "quarantine"])
@pytest.mark.parametrize("redirect_kind", ["junction", "symlink seam", "reparse seam"])
def test_root_component_redirect_blocks_writes(
    env: Env, monkeypatch: pytest.MonkeyPatch, root_kind: str, redirect_kind: str
) -> None:
    raw = b"invalid JSON\n"
    if root_kind == "exchange":
        source = _place(env.wq, "node_b", "run_001_v1.json", raw)
        root = env.own
        root.rmdir()
    else:
        source = _place(env.own, "node_b", "run_001_v1.json", raw)
        root = env.quarantine
    if redirect_kind == "junction":
        redirect = env.root / "unrelated"
        _link_dir(root, redirect)
    else:
        redirect = root
        _simulate_link(monkeypatch, root, reparse=redirect_kind == "reparse seam")
    before = _root_bytes(env)
    if root_kind == "exchange":
        with pytest.raises(ExchangePathError, match="symlink or junction"):
            export_research_record(
                _record().model_copy(update={"artifacts": []}), exchange_root=root, acl_path=env.acl
            )
    else:
        with pytest.raises(wire.QuarantinePathError, match="symlink or junction"):
            env.import_(source)
    assert source.read_bytes() == raw
    assert _files(redirect) == []
    assert _root_bytes(env) == before
    assert env.exposures() == []


def test_artifact_import_rechecks_quarantine_overlap_before_recording(env: Env) -> None:
    source, raw = env.place(_record_data())
    _link_dir(env.quarantine, env.wq / "export" / "node_b")
    before = _root_bytes(env)
    with pytest.raises(wire.QuarantinePathError, match="separate directories once resolved"):
        env.import_(source)
    assert source.read_bytes() == raw
    assert _root_bytes(env) == before
    assert env.exposures() == []


@pytest.mark.parametrize("overlap", ["drive", "trailing", "nested", "equal", "alias"])
def test_invalid_root_config_blocks_export_and_import_at_acl_load(
    env: Env,
    overlap: str,
) -> None:
    def edit(acl: dict[str, Any]) -> None:
        repos = acl["repos"]
        if overlap == "drive":
            repos["own_exchange_dir"] = env.own.anchor
        elif overlap == "trailing":
            repos["wq_exchange_dir"] = env.own.as_posix() + "/"
        elif overlap == "nested":
            repos["own_artifact_dir"] = (env.wq / "store").as_posix()
        elif overlap == "equal":
            repos["own_artifact_dir"] = repos["wq_artifact_dir"]

    path, raw = env.place(_record_data())
    if overlap == "alias":
        # Use a distinct alias outside the now-staged OWN store.
        _link_dir(env.root / "alias", env.stores["WQ_COMMERCIAL"])
        _edit_acl(
            env.acl, lambda acl: acl["repos"].update(own_artifact_dir=str(env.root / "alias"))
        )
    else:
        _edit_acl(env.acl, edit)
    before = _root_bytes(env)
    with pytest.raises(SchemaValidationError, match="separate directories"):
        export_research_record(_record(), exchange_root=env.own, acl_path=env.acl)
    with pytest.raises(SchemaValidationError, match="separate directories"):
        PeerImporter(env.acl, env.ledger, env.graph, env.quarantine)
    with pytest.raises(SchemaValidationError, match="separate directories"):
        env.import_(path)
    assert path.read_bytes() == raw
    assert _root_bytes(env) == before
    assert env.exposures() == []


@pytest.mark.parametrize("length", [259, 260])
def test_quarantine_sidecar_path_boundary(env: Env, length: int) -> None:
    root = env.root / ("q" * (length - len(str(env.root)) - 1 - 65 - 1))
    assert len(str(root / ("x" * 65))) == length
    raw = b"invalid JSON\n"
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    importer = PeerImporter(env.acl, env.ledger, env.graph, root)
    if length == 259:
        imported, result = importer.import_peer_file(path, active_namespace="OWN_DEV")
        assert imported is False
        assert result["reason"] == "INVALID_JSON"
        assert len(result["reason_path"]) == length
        assert Path(result["quarantine_path"]).read_bytes() == raw
        assert not path.exists()
    else:
        with pytest.raises(wire.QuarantinePathError, match="259"):
            importer.import_peer_file(path, active_namespace="OWN_DEV")
        assert path.read_bytes() == raw and not root.exists()
    assert env.exposures() == []


@pytest.mark.parametrize("length", [259, 260])
def test_export_target_path_boundary(env: Env, length: int) -> None:
    # Stretch the configured root if the fixture paths leave a run id longer than 128.
    exchange = env.own / ("d" * 32)
    _edit_acl(env.acl, lambda acl: acl["repos"].update(own_exchange_dir=str(exchange)))
    base = exchange / "export" / "node_b"
    run = "r" * (length - len(str(base / "_v1.json")))
    data = _record_data(run=run)
    data["artifacts"] = []
    record = ResearchExport.model_validate(data)
    assert len(str(base / record.file_name)) == length
    if length == 259:
        dest = export_research_record(record, exchange_root=exchange, acl_path=env.acl)
        assert dest.is_file() and dest == base / record.file_name
    else:
        with pytest.raises(ExchangePathError, match="259"):
            export_research_record(record, exchange_root=exchange, acl_path=env.acl)
        assert not exchange.exists()
        _no_side_effects(env)


@pytest.mark.parametrize("basename_length", [135, 155])
def test_quarantine_file_names_are_bounded(env: Env, basename_length: int) -> None:
    raw = b"bad JSON with enough bytes to distinguish complete and truncated hashes"
    exchange = env.root / "o"
    exchange.mkdir()
    _edit_acl(env.acl, lambda acl: acl["repos"].update(own_exchange_dir=str(exchange)))
    path = exchange / ("x" * basename_length)
    path.write_bytes(raw)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, "INVALID_JSON")
    name = Path(result["quarantine_path"]).name
    assert len(name) == 64
    digest = hashlib.sha256(raw).hexdigest()
    assert re.fullmatch(rf"\d{{8}}T\d{{12}}Z_{digest[:30]}\.quarantine", name)
    sidecar = json.loads(Path(result["reason_path"]).read_bytes())
    assert sidecar["data_file"] == name
    assert sidecar["source_name"] == path.name


@pytest.mark.parametrize(
    ("seam", "state"),
    [
        ("_write_exclusive", "S0"),
        ("_copy_exclusive", "S1"),
    ],
)
def test_quarantine_failure_preserves_source(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    seam: str,
    state: str,
) -> None:
    raw = b"invalid JSON"
    path = _place(env.own, "node_b", "run_001_v1.json", raw)

    def fail(*args: Any) -> None:
        if state == "S1":
            args[1].write_bytes(b"partial")
        raise OSError(state)

    monkeypatch.setattr(importer_module, seam, fail)
    with pytest.raises(OSError, match=state):
        env.import_(path)
    assert path.read_bytes() == raw
    assert [p.suffixes for p in env.quarantined()] == (
        [] if state == "S0" else [[".reason", ".json"]]
    )
    assert env.exposures() == []


class _ConfiguredGraph(ExposureGraph):
    def __init__(self, ledger: AppendOnlyLedger, configuration: str) -> None:
        super().__init__(ledger)
        self.configuration = configuration


def test_shadow_graph_constructor_failure_leaves_zero_rows(env: Env) -> None:
    importer = PeerImporter(
        env.acl,
        env.ledger,
        _ConfiguredGraph(env.ledger, "configured"),
        env.quarantine,
    )
    path = env.export(_record())
    before = _root_bytes(env)
    with pytest.raises(LedgerMismatchError, match="shadow"):
        importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert env.exposures() == []
    assert _root_bytes(env) == before
    assert not list(env.ledger.db_path.parent.glob("peer_import_verify_*"))


@pytest.mark.parametrize(
    "via",
    [
        ("provenance.parents",),
        ("evaluation_accounting.parent_ids",),
        ("evaluation_accounting.peer_records_referenced",),
        ("evaluation_accounting.peer_evaluation_info_used",),
        (
            "provenance.parents",
            "evaluation_accounting.parent_ids",
            "evaluation_accounting.peer_records_referenced",
        ),
    ],
)
def test_parent_union_preserves_exposure_and_unknown(env: Env, via: tuple[str, ...]) -> None:
    v1, v2, _ = _run_versions()
    _set("evaluation_accounting.search_trials_total", "UNKNOWN")(v1)
    first = _import(env, v1)
    second = _import(env, v2)
    child = _not_evaluated(_record_data())
    for field in via:
        _set(field, [second["record_key"]])(child)
    result = _import(env, child)
    assert result["network_trial_count"] == "UNKNOWN"
    assert result["has_unknown_peers"] is True
    assert {"UNKNOWN_NETWORK_TRIAL_COUNT", "SHARED_EVALUATION_EXPOSURE"}.issubset(
        result["evidence_warnings"],
    )
    assert set(result["inherited_exposure_ids"]) == {
        first["exposure_id"],
        second["exposure_id"],
        result["exposure_id"],
    }
    rows = env.ledger.query_events(
        table="exposures",
        filters={"exposure_id": result["exposure_id"]},
        limit=1,
    )
    payload = json.loads(rows[0]["payload_json"])
    assert payload["peer_import"]["parent_record_keys"] == [second["record_key"]]
    assert payload["parent_exposure_ids"] == [second["exposure_id"]]


def test_parent_union_resolves_late_records_without_rewriting_child(env: Env) -> None:
    v1, v2, _ = _run_versions()
    _set("evaluation_accounting.search_trials_total", "UNKNOWN")(v1)
    child = _not_evaluated(_record_data())
    key = ResearchExport.model_validate(v2).record_key
    _set("provenance.parents", [key])(child)
    early = _import(env, child)
    assert early["network_trial_count"] == "UNKNOWN"
    assert "UNKNOWN_EXPOSURE" in early["exposure_warnings"]
    second_path, _ = env.place(v2)
    first_path, _ = env.place(v1)
    assert env.import_(second_path)[0]
    assert env.import_(first_path)[0]
    second = env.import_(second_path)[1]
    first = env.import_(first_path)[1]
    ids, warnings = env.graph.propagate_system_exposure(
        early["record_key"],
        used_artifact_refs=[],
        parent_card_ids=[],
    )
    assert set(ids) == {early["exposure_id"], second["exposure_id"], first["exposure_id"]}
    assert "UNKNOWN_EXPOSURE" not in warnings
    assert "SHARED_EVALUATION_EXPOSURE" in warnings
    assert len(env.exposures()) == 3


@pytest.mark.parametrize(
    "field",
    [
        "provenance.parents",
        "evaluation_accounting.parent_ids",
        "evaluation_accounting.peer_records_referenced",
        "evaluation_accounting.peer_evaluation_info_used",
    ],
)
def test_cross_namespace_parent_ref_fails_schema(env: Env, field: str) -> None:
    data = _record_data()
    _set(field, ["WQ_COMMERCIAL:node_a:other:v1"])(data)
    with pytest.raises(ValidationError, match="crosses out of namespace"):
        ResearchExport.model_validate(data)
    _raw_rejection(env, data, "SCHEMA_INVALID")


def test_peer_local_parent_ids_are_unresolved_without_affecting_network_trials(env: Env) -> None:
    data = _record_data()
    _set("provenance.parents", ["local_parent"])(data)
    _set("evaluation_accounting.parent_ids", ["local_card"])(data)
    _set("provenance.exposure_ids", ["local_exposure"])(data)
    result = _import(env, data)
    assert result["network_trial_count"] == 30 and result["has_unknown_peers"] is False
    assert "UNKNOWN_EXPOSURE" in result["exposure_warnings"]
    payload = json.loads(env.exposures()[0]["payload_json"])
    assert payload["parent_exposure_ids"] == [
        "peer:node_b:local_card",
        "peer:node_b:local_exposure",
        "peer:node_b:local_parent",
    ]


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        ("hypothesis.inputs", ["x", "x"]),
        ("evaluation.failure_tags", ["INSUFFICIENT_EVIDENCE", "INSUFFICIENT_EVIDENCE"]),
        ("evaluation_accounting.evidence_scope.markets", ["perp", "perp"]),
        ("evaluation_accounting.evidence_warnings", ["POST_SELECTION_COMPARISON"] * 2),
        ("provenance.parents", ["local", "local"]),
    ],
)
def test_record_schema_rejects_duplicate_list_items(
    env: Env,
    path: str,
    replacement: list[str],
) -> None:
    data = _record_data()
    _set(path, replacement)(data)
    with pytest.raises(ValidationError, match="duplicate"):
        ResearchExport.model_validate(data)
    _raw_rejection(env, data, "SCHEMA_INVALID")


@pytest.mark.parametrize(
    ("path", "repeated"),
    [
        ("evaluation_accounting", '"search_trials_total": 30'),
        ("evaluation_accounting.windows.is", '"start": "2022-01-01"'),
    ],
)
def test_duplicate_entries_inside_record_quarantine(env: Env, path: str, repeated: str) -> None:
    data = _record_data()
    parent = data
    for key in path.split(".")[:-1]:
        parent = parent[key]
    key = path.split(".")[-1]
    original = json.dumps(parent[key])
    raw = _raw_envelope(_with_member(data, path, original[:-1] + "," + repeated + "}"))
    source = _place(env.own, "node_b", "run_001_v1.json", raw)
    ok, result = env.import_(source)
    assert not ok
    _assert_quarantined(env, source, raw, result, "DUPLICATE_KEY")


def _counterpart() -> dict[str, Any]:
    record = _record_data(researcher="node_a")
    _set("evaluation_accounting.evidence_scope.markets", ["binance-perp", "binance-spot"])(record)
    return record


def _comparison_pair(
    env: Env, first: dict[str, Any], second: dict[str, Any]
) -> tuple[
    dict[str, Any],
    dict[str, Any],
]:
    _set("hypothesis.id", first["hypothesis"]["id"])(second)
    initial = _import(env, first)
    assert initial["comparison"]["reason"] == "NO_COUNTERPART"
    return initial, _import(env, second)


@pytest.mark.parametrize(
    ("field", "path", "value"),
    [
        ("code_version", "provenance.code_hash", "f" * 64),
        ("markets", "evaluation_accounting.evidence_scope.markets", ["binance-perp"]),
        ("instruments", "evaluation_accounting.evidence_scope.instruments", ["BTCUSDT", "ETHUSDT"]),
        ("periods_used", "evaluation_accounting.periods_used.start", "2022-02-02"),
        ("evidence_period", "evaluation_accounting.evidence_scope.period.start", "2022-02-02"),
        ("windows", "evaluation_accounting.windows.is.start", "2022-02-02"),
        (
            "windows",
            "evaluation_accounting.windows",
            {
                "development": {
                    "start": "2022-01-01",
                    "end": "2024-12-31",
                }
            },
        ),
        ("data_manifest_id", "provenance.data_manifest_id", "other_manifest"),
        ("dataset_manifest_id", "evaluation_accounting.dataset_manifest_id", "other_manifest"),
        ("policy_version", "provenance.policy_version", "v5"),
        ("evaluation_policy_version", "evaluation_accounting.evaluation_policy_version", "v5"),
    ],
)
def test_comparison_checks_each_required_field(
    env: Env,
    field: str,
    path: str,
    value: Any,
) -> None:
    peer = _counterpart()
    peer["researcher_id"] = "node_b"
    _set(path, value)(peer)
    expected = [field]
    if field in {"data_manifest_id", "dataset_manifest_id"}:
        # Both declared manifest IDs must match within every valid export.
        _set("provenance.data_manifest_id", value)(peer)
        _set("evaluation_accounting.dataset_manifest_id", value)(peer)
        expected = ["data_manifest_id", "dataset_manifest_id"]
    control = Env(env.root / "control")
    matching = _counterpart()
    matching["researcher_id"] = "node_b"
    _, baseline = _comparison_pair(control, _counterpart(), matching)
    initial, compared = _comparison_pair(env, _counterpart(), peer)
    assert baseline["comparable"] is True
    assert compared["comparable"] is False
    assert compared["comparison"]["mismatches"] == {initial["record_key"]: expected}
    assert compared["evidence_warnings"] == baseline["evidence_warnings"]
    assert compared["inherited_exposure_ids"] == baseline["inherited_exposure_ids"]
    assert len(env.exposures()) == len(control.exposures()) == 2


def test_comparison_normalizes_equivalent_forms(env: Env) -> None:
    peer = _counterpart()
    peer["researcher_id"] = "node_b"
    for field in (
        "evaluation_accounting.periods_used.end",
        "evaluation_accounting.evidence_scope.period.end",
        "evaluation_accounting.windows.is.end",
    ):
        _set(field, "2024-12-31T23:59:59.999999Z")(peer)
    _set("evaluation_accounting.evidence_scope.markets", ["binance-spot", "binance-perp"])(peer)
    _set("provenance.policy_version", "V4.3.1-E1")(peer)
    _set("evaluation_accounting.evaluation_policy_version", "V4.3.1-E1")(peer)
    _, result = _comparison_pair(env, _counterpart(), peer)
    assert result["comparable"] is True


@pytest.mark.parametrize("missing", [None, "windows", "data_manifest_id", "dataset_manifest_id"])
def test_comparison_reports_missing_basis_fields(env: Env, missing: str | None) -> None:
    source = Env(env.root / "historical")
    earlier = _import(source, _counterpart())
    row = source.exposures()[0]
    payload = json.loads(row["payload_json"])
    meta = payload["peer_import"]
    if missing is None:
        del meta["comparison_basis"]
    else:
        del meta["comparison_basis"][missing]
    env.ledger.insert_record(
        "exposures",
        {
            "exposure_id": row["exposure_id"],
            "source": row["source"],
            "evidence_scope_json": json.loads(row["evidence_scope_json"]),
            "payload_json": payload,
        },
    )
    peer = _counterpart()
    peer["researcher_id"] = "node_b"
    peer["run_id"] = "other"
    result = _import(env, peer)
    expected = [f"MISSING:{name}" for name in (wire_fields() if missing is None else [missing])]
    assert result["comparable"] is False
    assert result["comparison"]["mismatches"] == {earlier["record_key"]: expected}
    assert len(env.exposures()) == 2


def wire_fields() -> tuple[str, ...]:
    return (
        "code_version",
        "markets",
        "instruments",
        "periods_used",
        "evidence_period",
        "windows",
        "data_manifest_id",
        "dataset_manifest_id",
        "policy_version",
        "evaluation_policy_version",
    )


def test_final_artifact_junction_is_rejected_before_file_type_check(env: Env) -> None:
    path, raw = env.place(_record_data())
    artifact = env.artifact_path(_record())
    artifact.unlink()
    _link_dir(artifact, env.root / "separate")
    ok, result = env.import_(path)
    assert not ok
    _assert_quarantined(env, path, raw, result, "ARTIFACT_PATH_INVALID")


def test_failed_quarantine_verification_removes_the_copy(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _place(env.own, "node_b", "file.json", b"invalid JSON")

    def copy_wrong(source: Path, destination: Path) -> None:
        destination.write_bytes(source.read_bytes() + b"changed")

    with monkeypatch.context() as fault:
        fault.setattr(importer_module, "_copy_exclusive", copy_wrong)
        with pytest.raises(wire.QuarantinePathError, match="did not verify"):
            env.import_(path)
    assert path.read_bytes() == b"invalid JSON"
    assert [file.suffixes for file in env.quarantined()] == [[".reason", ".json"]]
    assert env.exposures() == []
    ok, result = env.import_(path)
    assert not ok
    _assert_quarantined(env, path, b"invalid JSON", result, "INVALID_JSON")
    assert len(env.quarantined()) == 3


def test_quarantine_unlink_failure_leaves_a_verified_copy(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _place(env.own, "node_b", "file.json", b"invalid JSON")
    unlink = Path.unlink

    def deny(path: Path, *, missing_ok: bool = False) -> None:
        if path == source:
            raise PermissionError("keep the verified copy")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", deny)
    with pytest.raises(PermissionError, match="keep the verified copy"):
        env.import_(source)
    files = _files(env.quarantine)
    assert len(files) == 2
    sidecar = json.loads(next(path for path in files if path.suffix == ".json").read_bytes())
    assert sidecar["reason"] == "INVALID_JSON"
    assert (env.quarantine / sidecar["data_file"]).read_bytes() == source.read_bytes()
    assert env.exposures() == []


class _OmitResolvedParentGraph(ExposureGraph):
    def propagate_system_exposure(
        self,
        target_artifact_id: str,
        *,
        used_artifact_refs: list[str],
        parent_card_ids: list[str],
    ) -> tuple[list[str], list[str]]:
        inherited, warnings = super().propagate_system_exposure(
            target_artifact_id,
            used_artifact_refs=used_artifact_refs,
            parent_card_ids=parent_card_ids,
        )
        if target_artifact_id.startswith("OWN_DEV:node_b:"):
            inherited = [identifier for identifier in inherited if ":node_a:" not in identifier]
        return inherited, warnings


def test_shadow_omitted_resolved_parent_leaves_no_child_row(env: Env) -> None:
    parent = _import(env, _record_data(researcher="node_a"))
    child = _record_data()
    _set("provenance.parents", [parent["record_key"]])(child)
    path, raw = env.place(child)
    importer = PeerImporter(
        env.acl, env.ledger, _OmitResolvedParentGraph(env.ledger), env.quarantine
    )
    with pytest.raises(ExposureLineageError, match=parent["exposure_id"]):
        importer.import_peer_file(path, active_namespace="OWN_DEV")
    assert path.read_bytes() == raw
    assert [row["exposure_id"] for row in env.exposures()] == [parent["exposure_id"]]
    assert env.quarantined() == []


def test_shadow_backup_failure_does_not_append(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    path = env.export(_record())
    before = _root_bytes(env)
    connect = sqlite3.connect

    def deny_shadow(database: str | Path, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if isinstance(database, Path) and database.name == "snapshot.sqlite":
            raise sqlite3.OperationalError("backup target unavailable")
        connection: sqlite3.Connection = connect(database, *args, **kwargs)
        return connection

    monkeypatch.setattr(sqlite3, "connect", deny_shadow)
    with pytest.raises(LedgerMismatchError, match="backup target unavailable"):
        env.import_(path)
    assert env.exposures() == []
    assert _root_bytes(env) == before
    assert not list(env.ledger.db_path.parent.glob("peer_import_verify_*"))


def test_import_checks_source_path_limit_before_opening(env: Env) -> None:
    path = _place(env.own, "node_b", "run_001_v1.json", b"original")
    subdir = env.own / "subdir"
    subdir.mkdir()
    long_path = env.own.joinpath(*(["subdir", ".."] * 25), path.relative_to(env.own))
    assert len(str(long_path)) > 259
    before = _root_bytes(env)
    with pytest.raises(ExchangePathError, match="259-character path limit"):
        env.import_(long_path)
    assert path.read_bytes() == b"original"
    assert _root_bytes(env) == before
    assert env.exposures() == []


def test_import_lexical_components_reject_parent_escape(env: Env) -> None:
    source = _place(env.wq, "node_b", "run_001_v1.json", b"original")
    via_parent = env.own / ".." / "wq" / source.relative_to(env.wq)
    before = _root_bytes(env)
    with pytest.raises(ExchangePathError, match="is not inside the registered root"):
        env.import_(via_parent)
    assert source.read_bytes() == b"original"
    assert _root_bytes(env) == before
    assert env.exposures() == []


def test_export_checks_resolved_containment_even_after_lstat(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = env.own / "export" / "node_b" / "run_001_v1.json"
    resolve = Path.resolve

    def redirected(path: Path, strict: bool = False) -> Path:
        if path == target:
            return env.wq / "redirected.json"
        return resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", redirected)
    with pytest.raises(ExchangePathError, match="resolves outside"):
        env.export(_record().model_copy(update={"artifacts": []}))
    _no_side_effects(env)


@pytest.mark.parametrize("length", [259, 260])
def test_challenge_commit_path_boundary(env: Env, length: int) -> None:
    exchange = env.own / ("d" * 57)
    _edit_acl(env.acl, lambda acl: acl["repos"].update(own_exchange_dir=str(exchange)))
    directory = exchange / "export" / "node_b" / "challenges"
    challenge = "c" * (length - len(str(directory / ".commit.json")))
    target = directory / f"{challenge}.commit.json"
    assert len(str(target)) == length
    hashes = [card_commit_hash(_cards("one")[0])]
    if length == 259:
        assert (
            commit_challenge_hashes(
                "node_b",
                challenge,
                hashes,
                exchange_root=exchange,
                acl_path=env.acl,
            )
            == target
        )
        assert target.is_file()
    else:
        with pytest.raises(ExchangePathError, match="259-character"):
            commit_challenge_hashes(
                "node_b",
                challenge,
                hashes,
                exchange_root=exchange,
                acl_path=env.acl,
            )
        assert not exchange.exists()
        _no_side_effects(env)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("hypothesis.id", "invalid/id"),
        ("hypothesis.family", "Upper"),
        ("hypothesis.mechanism", "two words"),
        ("hypothesis.inputs", ["invalid/input"]),
        ("hypothesis.expected_direction", "unknown!"),
        ("hypothesis.horizon", "1" * 65),
        ("hypothesis.falsification", ""),
        ("campaign_id", "$local"),
        ("provenance.exposure_ids", ["not/an/id"]),
        ("provenance.policy_version", "v4."),
        ("provenance.model_manifest_id", "some model"),
        ("provenance.skill_version", "v.3!"),
        ("provenance.context_snapshot_id", ""),
        ("provenance.parents", ["local/parent"]),
        ("evaluation.scope", "lower"),
        ("evaluation.failure_tags", ["INSUFFICIENT_EVIDENCE", "lowercase"]),
        ("evaluation.metrics_ref", "a/b/c/d/e.csv"),
        ("evaluation.trials_ref", "report.txt"),
        ("evaluation_accounting.hypothesis_root_id", "@bad"),
        ("evaluation_accounting.strategy_lineage", ["foo bar"]),
        ("evaluation_accounting.evaluation_policy_version", "unknown?"),
        ("evaluation_accounting.cohort_id", ""),
        ("evaluation_accounting.evidence_scope.markets", ["UPPER-market"]),
        ("evaluation_accounting.evidence_scope.instruments", ["BTC."]),
    ],
)
def test_closed_wire_field_rejects_invalid_identifier(
    env: Env,
    path: str,
    value: Any,
) -> None:
    data = _record_data()
    _set(path, value)(data)
    with pytest.raises(ValidationError, match=re.escape(path)):
        ResearchExport.model_validate(data)
    _raw_rejection(env, data, "SCHEMA_INVALID")


def test_supersedes_from_another_namespace_is_invalid(env: Env) -> None:
    data = _record_data(version=2)
    _set("supersedes", "WQ_COMMERCIAL:node_b:run_001:v1")(data)
    with pytest.raises(ValidationError, match="must supersede 'OWN_DEV:node_b:run_001:v1'"):
        ResearchExport.model_validate(data)
    _raw_rejection(env, data, "SCHEMA_INVALID")


def test_export_reloads_policy_between_preparation_and_exclusive_create(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepare = exporter_module.prepare_exchange_dir

    def reconfigure(root: Path, target: Path) -> None:
        prepare(root, target)
        _edit_acl(
            env.acl,
            lambda acl: acl["repos"].update(
                own_exchange_dir=str(env.root / "new_exchange"),
            ),
        )

    monkeypatch.setattr(exporter_module, "prepare_exchange_dir", reconfigure)
    with pytest.raises(ExchangePathError, match="no longer the registered"):
        env.export(_record())
    _no_side_effects(env)


def test_export_rechecks_researcher_permission_between_policy_loads(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepare = exporter_module.prepare_exchange_dir

    def revoke(root: Path, target: Path) -> None:
        prepare(root, target)
        _edit_acl(env.acl, lambda acl: acl.update(allowed_solo_nodes=["node_a"]))

    monkeypatch.setattr(exporter_module, "prepare_exchange_dir", revoke)
    with pytest.raises(PeerNotAllowedError, match="node_b"):
        env.export(_record())
    _no_side_effects(env)


def test_disjoint_instruments_do_not_overlap_even_for_counterparts(env: Env) -> None:
    peer = _counterpart()
    peer["researcher_id"] = "node_b"
    _set("evaluation_accounting.evidence_scope.instruments", ["ETHUSDT"])(peer)
    earlier, result = _comparison_pair(env, _counterpart(), peer)
    assert result["comparison"]["mismatches"] == {earlier["record_key"]: ["instruments"]}
    assert result["evidence_warnings"] == ["SHARED_EVALUATION_EXPOSURE"]
    assert len(env.exposures()) == 2


def test_import_checks_components_from_the_selected_root(env: Env) -> None:
    path = _place(env.own, "node_b", "run_001_v1.json", b"original")
    via_sibling = env.wq / ".." / "own" / path.relative_to(env.own)
    before = _root_bytes(env)
    with pytest.raises(ExchangePathError, match="is not inside the registered root"):
        env.import_(via_sibling)
    assert path.read_bytes() == b"original"
    assert _root_bytes(env) == before
    assert env.exposures() == []


def test_export_rejects_non_record_arguments(env: Env) -> None:
    with pytest.raises(TypeError, match="record must be a ResearchExport"):
        export_research_record(None, exchange_root=env.own, acl_path=env.acl)  # type: ignore[arg-type]
    _no_side_effects(env)


def test_export_checks_acl_before_opening_artifact_store(env: Env) -> None:
    _edit_acl(env.acl, lambda acl: acl["repos"].pop("own_artifact_dir"))
    with pytest.raises(PeerNotAllowedError, match="peer_ext"):
        export_research_record(
            _record(researcher="peer_ext"),
            exchange_root=env.own,
            acl_path=env.acl,
        )
    _no_side_effects(env)


def test_commit_checks_original_authorization_before_path_preparation(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def load_and_change_policy(path: Path) -> wire.PeerAcl:
        original = load_peer_acl(path)
        _edit_acl(path, lambda acl: acl["allowed_solo_nodes"].append("peer_ext"))
        return original

    monkeypatch.setattr(commit_module, "load_peer_acl", load_and_change_policy)
    before = _root_bytes(env)
    hashes = [card_commit_hash(_cards("one")[0])]
    with pytest.raises(PeerNotAllowedError, match="peer_ext"):
        _commit(env, "peer_ext", "challenge", hashes)
    assert _root_bytes(env) == before
    _no_side_effects(env)


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        pytest.param("x%252541", [], id="url_3_rounds_under_limit"),
        pytest.param(
            "x%25252541",
            ["RESTRICTED:encoding_obfuscation"],
            id="url_4_rounds_hits_limit",
        ),
        pytest.param("x&amp;amp;#65;", [], id="html_3_rounds_under_limit"),
        pytest.param(
            "x&amp;amp;amp;#65;",
            ["RESTRICTED:encoding_obfuscation"],
            id="html_4_rounds_hits_limit",
        ),
    ],
)
def test_scan_content_decode_round_exact_boundary(sample: str, expected: list[str]) -> None:
    assert wire._MAX_DECODE_ROUNDS == 4
    assert wire.scan_content(sample) == expected


def test_import_quarantines_at_exact_decode_round_limit(env: Env) -> None:
    data = _record_data()
    data["hypothesis"]["mechanism"] = "x%25252541"
    raw = _envelope_bytes(data)
    path = _place(env.own, "node_b", "run_001_v1.json", raw)
    imported, result = env.import_(path)
    assert imported is False
    _assert_quarantined(env, path, raw, result, "RESTRICTED_CONTENT")
    assert "RESTRICTED:encoding_obfuscation" in result["detail"]


@pytest.mark.parametrize(
    ("payload", "should_pass"),
    [
        pytest.param(b"[" * 64 + b"]" * 64, True, id="list_depth_64_allowed"),
        pytest.param(b"[" * 65 + b"]" * 65, False, id="list_depth_65_rejected"),
        pytest.param(b'{"a":' * 63 + b"{}" + b"}" * 63, True, id="dict_depth_64_allowed"),
        pytest.param(b'{"a":' * 64 + b"{}" + b"}" * 64, False, id="dict_depth_65_rejected"),
        pytest.param(b"[" * 200_000 + b"]" * 200_000, False, id="parser_recursion_rejected"),
    ],
)
def test_loads_strict_json_depth_exact_boundary(payload: bytes, should_pass: bool) -> None:
    assert wire._MAX_JSON_DEPTH == 64
    if should_pass:
        assert wire.loads_strict(payload) is not None
    else:
        with pytest.raises(wire.StrictJSONError) as exc_info:
            wire.loads_strict(payload)
        assert exc_info.value.reason == "NESTING_TOO_DEEP"


def _legacy_entry(
    *,
    researcher: str,
    run: str,
    version: int,
    trials: int | str = 10,
    unknown_declared: bool = False,
    referenced: list[str] | None = None,
    supersedes: str | None = None,
) -> dict[str, Any]:
    return {
        "namespace": "OWN_DEV",
        "researcher_id": researcher,
        "run_id": run,
        "version": version,
        "supersedes": supersedes,
        "record_key": f"OWN_DEV:{researcher}:{run}:v{version}",
        "search_trials_total": trials,
        "network_unknown_declared": unknown_declared,
        "peer_records_referenced": list(referenced or ()),
    }


def test_network_trials_legacy_row_branch_follows_references_and_supersedes() -> None:
    v1_known = _legacy_entry(researcher="node_a", run="r1", version=1, trials=5)
    v2_known = _legacy_entry(
        researcher="node_a",
        run="r1",
        version=2,
        trials=12,
        supersedes=v1_known["record_key"],
    )
    child = _legacy_entry(
        researcher="node_b",
        run="r2",
        version=1,
        trials=8,
        referenced=[v2_known["record_key"]],
    )
    assert "parent_record_keys" not in child
    assert PeerImporter._network_trials([v1_known, v2_known, child]) == (20, False)

    # Missing peer_records_referenced marks network trials unknown.
    missing_ref = _legacy_entry(
        researcher="node_b",
        run="r3",
        version=1,
        trials=7,
        referenced=["OWN_DEV:node_a:missing:v1"],
    )
    assert PeerImporter._network_trials([missing_ref]) == (7, True)

    # Legacy supersedes chain propagates unknown from an older version.
    v1_unknown = _legacy_entry(
        researcher="node_a", run="r4", version=1, trials="UNKNOWN", unknown_declared=True
    )
    v2_clean = _legacy_entry(
        researcher="node_a",
        run="r4",
        version=2,
        trials=15,
        supersedes=v1_unknown["record_key"],
    )
    assert PeerImporter._network_trials([v1_unknown, v2_clean]) == (15, True)

    # Missing superseded predecessor also marks network trials unknown.
    assert PeerImporter._network_trials([v2_clean]) == (15, True)


def test_import_with_preexisting_legacy_exposure_row_uses_legacy_references(env: Env) -> None:
    legacy_meta = _legacy_entry(
        researcher="node_a",
        run="legacy_run",
        version=1,
        trials=11,
        referenced=["OWN_DEV:node_a:unimported:v1"],
    )
    env.ledger.insert_record(
        "exposures",
        {
            "exposure_id": f"peer_import:{legacy_meta['record_key']}",
            "evidence_scope_json": {
                "markets": ["binance-perp"],
                "instruments": ["ETHUSDT"],
                "start_utc": "2021-01-01",
                "end_utc": "2021-12-31",
                "namespace": "OWN_DEV",
                "data_accessed": True,
            },
            "actor": "node_a",
            "source": "PEER_CONTEXT",
            "exposed_at_utc": "2026-01-01T00:00:00Z",
            "payload_json": {
                "artifact_refs": [legacy_meta["record_key"]],
                "parent_exposure_ids": [],
                "evidence_warnings": [],
                "peer_import": legacy_meta,
            },
        },
        idempotency_key=legacy_meta["record_key"],
    )
    imported, result = env.import_(env.export(_record(researcher="node_b", run="run_new")))
    assert imported is True
    assert result["network_trials_sum"] == 41
    assert result["has_unknown_peers"] is True
    assert result["network_trial_count"] == "UNKNOWN"
    assert "UNKNOWN_NETWORK_TRIAL_COUNT" in result["evidence_warnings"]
