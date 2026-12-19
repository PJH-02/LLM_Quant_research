from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from collaboration.export.commit_reveal import (
    card_commit_hash,
    commit_challenge_hashes,
    reveal_and_verify_challenge,
)
from collaboration.export.exporter import export_research_record, find_sensitive_markers
from collaboration.ingest.importer import PeerImporter
from collaboration.matcher.fts_matcher import FTSPeerMatcher, candidate_from_export, card_tags
from collaboration.schema.export_models import (
    EVALUATION_ACCOUNTING_FIELDS,
    CommitRevealError,
    ExportBlockedError,
    ExportConflictError,
    NamespaceMismatchError,
    PeerNotAllowedError,
    ResearchExport,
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
ARTIFACT_HASH = canonical_json_hash({"fixture": "trades"})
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
) -> Path:
    own_dir = own if own is not None else root / "exchange" / "own"
    wq_dir = wq if wq is not None else root / "exchange" / "wq"
    for directory in (own_dir, wq_dir):
        if directory.is_absolute():
            directory.mkdir(parents=True, exist_ok=True)
    acl = {
        "schema_version": "1.0",
        "mode": mode,
        "external_peers_charter_signed": charter,
        "allowed_solo_nodes": ["node_a", "node_b"],
        "external_peers": list(external),
        "repos": {
            "own_exchange_dir": own_dir.as_posix(),
            "wq_exchange_dir": wq_dir.as_posix(),
        },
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
            "statistical_limitations": ["single historical window"],
            "evidence_warnings": [],
        },
        "artifacts": [
            {
                "kind": "trades",
                "object_id": "drive_object_1",
                "sha256": ARTIFACT_HASH,
                "bytes": 2048,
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


class Env:
    def __init__(self, root: Path, zone: ZoneId = ZoneId.ZONE_A, **acl: Any) -> None:
        self.root = root
        self.acl = _write_acl(root, **acl)
        self.own = root / "exchange" / "own"
        self.wq = root / "exchange" / "wq"
        local = root / "local"
        local.mkdir(exist_ok=True)
        self.ledger = AppendOnlyLedger(local / "research.sqlite", zone)
        self.ledger.initialize()
        self.graph = ExposureGraph(self.ledger)
        self.quarantine = root / "quarantine"
        self.importer = PeerImporter(self.acl, self.ledger, self.graph, self.quarantine)

    def export(self, record: ResearchExport, exchange: Path | None = None) -> Path:
        return export_research_record(record, exchange_root=exchange or self.own, acl_path=self.acl)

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
        (_set("supersedes", "OWN_DEV:node_b:run_001:v0"), "version 1 cannot supersede"),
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
    leaked["evaluation_accounting"]["statistical_limitations"] = ["db password=hunter2"]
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
        ("passwd hunter2", "password"),
        ("fernet token gAAAA", "fernet"),
        ("session cookie value", "cookie"),
        ("ZONE_B_SEALED result", "zone_b_sealed"),
        ("set ALPHA_UNSEAL=1", "alpha_unseal"),
        ("api_key abc", "api_key"),
        ("X-API-KEY header", "api_key"),
        ("client_secret abc", "secret"),
        ("secret-key abc", "secret"),
        ("Authorization: Bearer abcdefghijklmnop", "bearer_token"),
        ("-----BEGIN RSA PRIVATE KEY-----", "private_key"),
        ("AKIAABCDEFGHIJKLMNOP", "aws_access_key"),
        ("sk-abcdefghijklmnopqrstuvwx", "api_token"),
        ("C:\\data\\crypto_research\\data\\sealed\\btc.parquet", "sealed_data_path"),
        ("G:/QuantResearch_ZoneB_Vault/cohort.json", "sealed_data_path"),
        ("read sealed_2025 bars", "sealed_data_path"),
    ],
)
def test_export_blocks_each_sensitive_pattern(env: Env, text: str, marker: str) -> None:
    data = _record_data()
    data["evaluation_accounting"]["statistical_limitations"] = [text]
    with pytest.raises(ExportBlockedError, match=marker):
        env.export(ResearchExport.model_validate(data))
    assert not (env.own / "export").exists()


def test_sensitive_scan_covers_keys_and_nested_values() -> None:
    assert find_sensitive_markers({"password": "x"}) == ["password"]
    assert find_sensitive_markers({"a": [{"b": "fernet"}]}) == ["fernet"]
    assert find_sensitive_markers(_record_data()) == []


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


def test_commit_reveal_verifies_hashes_and_computes_overlap(tmp_path: Path) -> None:
    cards = _cards("c1", "c2", "c3")
    hashes = [card_commit_hash(card) for card in cards]
    commit = commit_challenge_hashes("node_a", "challenge_01", hashes, exchange_root=tmp_path)
    assert commit == tmp_path / "export" / "node_a" / "challenges" / "challenge_01.commit.json"
    stored = json.loads(commit.read_text(encoding="utf-8"))
    assert stored["card_hashes"] == sorted(hashes)
    assert stored["commitment"] == canonical_json_hash({"card_hashes": sorted(hashes)})

    assert reveal_and_verify_challenge(commit, list(reversed(cards))) == (True, 1.0)
    assert reveal_and_verify_challenge(commit, cards[:2] + _cards("other")) == (False, 0.5)
    matched, overlap = reveal_and_verify_challenge(commit, cards[:2])
    assert matched is False and overlap == pytest.approx(2 / 3)
    assert reveal_and_verify_challenge(commit, cards + cards[:1]) == (False, 1.0)
    assert card_commit_hash({"b": 1, "a": 2}) == card_commit_hash({"a": 2, "b": 1})


def test_commit_never_overwrites_and_validates_inputs(tmp_path: Path) -> None:
    hashes = [card_commit_hash(card) for card in _cards("c1")]
    first = commit_challenge_hashes("node_a", "challenge_01", hashes, exchange_root=tmp_path)
    original = first.read_bytes()
    with pytest.raises(CommitRevealError, match="already committed"):
        commit_challenge_hashes("node_a", "challenge_01", hashes * 1, exchange_root=tmp_path)
    assert first.read_bytes() == original
    for bad, message in (
        ([], "at least one"),
        (["XYZ"], "SHA-256"),
        (hashes + hashes, "duplicate"),
    ):
        with pytest.raises(ValueError, match=message):
            commit_challenge_hashes("node_a", "challenge_02", bad, exchange_root=tmp_path)
    with pytest.raises(ValueError, match="safe path identifier"):
        commit_challenge_hashes("node_a", "../escape", hashes, exchange_root=tmp_path)
    with pytest.raises(ValueError, match="safe path identifier"):
        commit_challenge_hashes("..", "challenge_03", hashes, exchange_root=tmp_path)
    with pytest.raises(ValueError, match="safe path identifier"):
        commit_challenge_hashes("node_a", "challenge.", hashes, exchange_root=tmp_path)
    assert sorted(p.name for p in tmp_path.rglob("*.json")) == ["challenge_01.commit.json"]


def test_reveal_rejects_tampered_commitment_and_non_card_payloads(tmp_path: Path) -> None:
    cards = _cards("c1", "c2")
    commit = commit_challenge_hashes(
        "node_a", "challenge_01", [card_commit_hash(c) for c in cards], exchange_root=tmp_path
    )
    stored = json.loads(commit.read_text(encoding="utf-8"))
    stored["card_hashes"] = stored["card_hashes"][:1]
    commit.write_text(json.dumps(stored), encoding="utf-8")
    with pytest.raises(CommitRevealError, match="commitment does not match"):
        reveal_and_verify_challenge(commit, cards[:1])

    fresh = commit_challenge_hashes(
        "node_b", "challenge_01", [card_commit_hash(c) for c in cards], exchange_root=tmp_path
    )
    with pytest.raises(ValueError, match="non-empty card objects"):
        reveal_and_verify_challenge(fresh, [{}])
    with pytest.raises(ValueError, match="non-empty card objects"):
        reveal_and_verify_challenge(fresh, [])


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
    _assert_quarantined(env, path, raw, result, "SECRET_DETECTED")
    assert "zone_b_sealed" in result["detail"]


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
        with pytest.raises(PolicyViolationError, match="quarantine"):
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
        data["evaluation_accounting"]["peer_evaluation_info_used"] = ["node_a_cohort_release"]
    result = _import(env, data)
    assert result["evidence_warnings"] == ["SHARED_EVALUATION_EXPOSURE"]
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
