"""T1B_02 tests: 3-pool atoms, FTS5 store, manifest-gated indexing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from core.exceptions import SchemaValidationError
from research.knowledge.atom_loader import KnowledgeAtom, load_atoms_from_yaml
from research.knowledge.fts_store import ArchiveIndexingForbiddenError, FTSKnowledgeStore

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "policies" / "doc_manifest.yaml"
ATOM_DIR = ROOT / "knowledge" / "atoms"
POOL_FILES = {
    "A": ATOM_DIR / "pool_a_initial.yaml",
    "B": ATOM_DIR / "pool_b_practitioner.yaml",
    "C": ATOM_DIR / "pool_c_crypto_clock.yaml",
}


def _all_atoms() -> list[KnowledgeAtom]:
    atoms: list[KnowledgeAtom] = []
    for path in POOL_FILES.values():
        atoms.extend(load_atoms_from_yaml(path))
    return atoms


@pytest.fixture()
def store(tmp_path: Path) -> FTSKnowledgeStore:
    s = FTSKnowledgeStore(tmp_path / "k.db", MANIFEST)
    s.initialize()
    for path in POOL_FILES.values():
        s.index_atoms(load_atoms_from_yaml(path), source_path=path.relative_to(ROOT))
    return s


def _write_atoms(tmp_path: Path, atom: dict[str, Any]) -> Path:
    path = tmp_path / "atoms.yaml"
    path.write_text(yaml.safe_dump({"atoms": [atom]}, allow_unicode=True), encoding="utf-8")
    return path


def _valid_atom() -> dict[str, Any]:
    return {
        "atom_id": "X-1",
        "pool": "A",
        "name": "n",
        "claim_type": "theoretical",
        "source_locator": "Paper (2020)",
        "source_family": "paper_2020",
        "evidence_scope": {"market": "x"},
        "transfer_status": "untested",
        "contradictory_evidence": [],
        "is_public_literature": True,
        "body_text": "forced liquidation text",
    }


def test_load_initial_pool_a_b_c_atoms() -> None:
    a = load_atoms_from_yaml(POOL_FILES["A"])
    b = load_atoms_from_yaml(POOL_FILES["B"])
    c = load_atoms_from_yaml(POOL_FILES["C"])
    assert 5 <= len(a) <= 8
    assert {x.atom_id for x in b} == {f"B{i:02d}" for i in range(1, 15)}
    assert all(x.pool == "B" and x.claim_type == "practitioner_heuristic" for x in b)
    assert all(not x.is_public_literature and x.source_locator.strip() for x in b)
    assert all(x.pool == "A" and x.is_public_literature for x in a)
    assert {
        "M-FORCED-FLOW-001",
        "M-LIQ-PROV-002",
        "M-VOL-MANAGED-003",
        "M-CARRY-004",
        "M-LEV-ETF-005",
    } <= {x.atom_id for x in a}
    assert all(x.pool == "C" and x.claim_type == "documented_fact" for x in c)
    assert any("00:00, 08:00 and 16:00 UTC" in x.body_text for x in c)
    ids = [x.atom_id for x in a + b + c]
    assert len(ids) == len(set(ids))


def test_atoms_use_controlled_mechanism_families() -> None:
    fam = yaml.safe_load(
        (ROOT / "policies" / "mechanism_families.yaml").read_text(encoding="utf-8")
    )
    approved = {f["id"] for f in fam["families"]}
    assert len(approved) == 10
    assert {"forced_flow_reversal", "structural_tick_regime", "missing_response_lag"} <= approved
    assert set(fam["proposed_new"]["required_fields"]) == {
        "status",
        "proposer",
        "evidence_ref",
        "approved_by",
        "created_at_utc",
    }
    for atom in _all_atoms():
        assert atom.raw_payload["mechanism_family"] in approved, atom.atom_id


def test_fts5_search_finds_relevant_atoms_and_sanitizes_query(store: FTSKnowledgeStore) -> None:
    hits = store.search("forced liquidation")
    assert hits
    assert {"M-FORCED-FLOW-001", "C-MAINT-MARGIN-003"} & {h["atom_id"] for h in hits}
    ko = store.search("호가 단위")
    assert {"C-TICK-SIZE-004", "C-KRX-TICK-005"} <= {h["atom_id"] for h in ko}
    mixed = store.search("tick 호가")
    assert mixed
    for nasty in [
        '-foo:bar*"()',
        '"',
        "AND OR NOT",
        "a-b:c*",
        "(((",
        "^x NEAR(",
        "  ",
        "'; DROP TABLE atoms_meta;--",
    ]:
        assert isinstance(store.search(nasty), list)
    assert store.search("   ") == []
    assert store.search("zzzznonexistentterm") == []
    with pytest.raises(ValueError):
        store.search("x", pool="Z")
    with pytest.raises(ValueError):
        store.search("x", limit=0)


def test_search_results_are_untrusted_data_with_source_family(store: FTSKnowledgeStore) -> None:
    hits = store.search("funding")
    assert hits
    assert all(h["data_only_untrusted"] is True for h in hits)
    assert all(h["source_family"] for h in hits)
    b_hits = store.search("Regime", pool="B")
    assert b_hits and all(h["pool"] == "B" for h in b_hits)
    interview = {h["source_family"] for h in store.search("Cost Backtest", pool="B")}
    assert interview == {"imjincheol_session_2026_11_23"}
    assert len(store.search("실무", limit=1)) <= 1


def test_corpus_manifest_groups_interview_notes_into_one_family() -> None:
    data = yaml.safe_load(
        (ROOT / "knowledge" / "corpus" / "corpus_manifest.yaml").read_text(encoding="utf-8")
    )
    prac = data["practitioner_corpora"]
    assert len(prac) == 4
    by_family: dict[str, list[str]] = {}
    for item in prac:
        by_family.setdefault(item["source_family"], []).append(item["corpus_id"])
    assert max(len(v) for v in by_family.values()) == 3
    assert len(by_family) == 2
    assert 5 <= len(data["academic_papers"]) <= 8
    pool_b_families = {a.source_family for a in load_atoms_from_yaml(POOL_FILES["B"])}
    assert pool_b_families <= set(by_family)


@pytest.mark.parametrize(
    "bad",
    [
        "archive_v4_1/foo.md",
        "V4.3.1_Canonical_Research_OS.md",
        "history/x.md",
        "A_appendix_archive_v4_1_reference_v4_3_1.md",
        "10_changelog_v4_3_1.md",
        "V4.3.1_Freeze_Report.md",
        "06_attack_engine_v4_3_1.md",
        "policies/mechanism_families.yaml",
        "skills/x/y.md",
        "README.md",
        "knowledge/corpus/corpus_manifest.yaml",
        "unlisted/other.yaml",
        "knowledge/atoms/../../history/x.md",
        "../outside.yaml",
        "HISTORY/x.md",
    ],
)
def test_archive_path_rejected_by_indexer(store: FTSKnowledgeStore, bad: str) -> None:
    atom = load_atoms_from_yaml(POOL_FILES["A"])[:1]
    before = len(store.search("forced", limit=100))
    with pytest.raises(ArchiveIndexingForbiddenError):
        store.index_atoms(atom, source_path=Path(bad))
    assert len(store.search("forced", limit=100)) == before


def test_absolute_path_outside_root_and_inside_root(
    tmp_path: Path, store: FTSKnowledgeStore
) -> None:
    atom = [KnowledgeAtom.model_validate({**_valid_atom(), "raw_payload": {}})]
    with pytest.raises(ArchiveIndexingForbiddenError):
        store.index_atoms(atom, source_path=tmp_path / "knowledge" / "atoms" / "x.yaml")
    assert store.index_atoms(atom, source_path=ROOT / "knowledge" / "atoms" / "extra.yaml") == 1


def test_index_rejects_empty_and_duplicates(tmp_path: Path) -> None:
    s = FTSKnowledgeStore(tmp_path / "d.db", MANIFEST)
    s.initialize()
    rel = Path("knowledge/atoms/pool_a_initial.yaml")
    with pytest.raises(SchemaValidationError):
        s.index_atoms([], source_path=rel)
    atoms = load_atoms_from_yaml(POOL_FILES["A"])
    with pytest.raises(SchemaValidationError):
        s.index_atoms([atoms[0], atoms[0]], source_path=rel)
    assert s.index_atoms(atoms, source_path=rel) == len(atoms)
    with pytest.raises(SchemaValidationError):
        s.index_atoms(atoms[:1], source_path=rel)


def test_public_only_for_wq_excludes_own_and_practitioner_notes(
    tmp_path: Path, store: FTSKnowledgeStore
) -> None:
    hits = store.search("funding carry", public_only_for_wq=True, limit=50)
    assert hits
    assert all(h["pool"] == "A" and h["is_public_literature"] is True for h in hits)
    assert not store.search("practitioner Regime-as-Sizing", public_only_for_wq=True)
    assert not store.search("Binance funding settlement", public_only_for_wq=True)
    private = {
        **_valid_atom(),
        "atom_id": "X-OWN",
        "body_text": "forced liquidation own ledger",
        "own_crypto_results": {"sharpe": 1.0},
    }
    path = _write_atoms(tmp_path, private)
    # loaded via a temp path: the loader works anywhere, indexing is manifest gated.
    atoms = load_atoms_from_yaml(path)
    store.index_atoms(atoms, source_path=Path("knowledge/atoms/own_probe.yaml"))
    all_ids = {h["atom_id"] for h in store.search("own ledger", limit=50)}
    wq_ids = {h["atom_id"] for h in store.search("own ledger", public_only_for_wq=True, limit=50)}
    assert "X-OWN" in all_ids and "X-OWN" not in wq_ids


def test_suspect_transfer_status_propagation(store: FTSKnowledgeStore) -> None:
    assert all(h["transfer_status"] == "untested" for h in store.search("carry"))
    store.update_transfer_status_suspect(["M-CARRY-004", "B03"], reason="replication failed")
    carry = [h for h in store.search("carry", limit=50) if h["atom_id"] == "M-CARRY-004"]
    assert carry[0]["transfer_status"] == "SUSPECT"
    assert carry[0]["suspect_reason"] == "replication failed"
    b03 = [h for h in store.search("Time-Cut", pool="B") if h["atom_id"] == "B03"]
    assert b03[0]["transfer_status"] == "SUSPECT"
    other = [h for h in store.search("momentum", limit=50) if h["atom_id"] == "M-CSMOM-006"]
    assert other[0]["transfer_status"] == "untested"
    with pytest.raises(SchemaValidationError):
        store.update_transfer_status_suspect(["M-CARRY-004", "NOPE"], reason="x")
    with pytest.raises(SchemaValidationError):
        store.update_transfer_status_suspect(["M-CARRY-004"], reason="  ")
    with pytest.raises(SchemaValidationError):
        store.update_transfer_status_suspect([], reason="x")


def test_loader_rejects_missing_claim_type_and_blank_fields(tmp_path: Path) -> None:
    ok = _valid_atom()
    assert len(load_atoms_from_yaml(_write_atoms(tmp_path, ok))) == 1
    missing = {k: v for k, v in ok.items() if k != "claim_type"}
    with pytest.raises(SchemaValidationError):
        load_atoms_from_yaml(_write_atoms(tmp_path, missing))
    for key in ("source_locator", "atom_id", "source_family", "body_text"):
        with pytest.raises(SchemaValidationError):
            load_atoms_from_yaml(_write_atoms(tmp_path, {**ok, key: "   "}))
    with pytest.raises(SchemaValidationError):
        load_atoms_from_yaml(_write_atoms(tmp_path, {**ok, "claim_type": "rumor"}))
    with pytest.raises(SchemaValidationError):
        load_atoms_from_yaml(_write_atoms(tmp_path, {**ok, "pool": "B"}))  # B must be heuristic
    bad = tmp_path / "bad.yaml"
    bad.write_text("atoms: [unclosed", encoding="utf-8")
    with pytest.raises(SchemaValidationError):
        load_atoms_from_yaml(bad)
    notlist = tmp_path / "nolist.yaml"
    notlist.write_text("foo: 1\n", encoding="utf-8")
    with pytest.raises(SchemaValidationError):
        load_atoms_from_yaml(notlist)
    with pytest.raises(SchemaValidationError):
        load_atoms_from_yaml(tmp_path / "does_not_exist.yaml")


def _own_atom(atom_id: str, scope: dict[str, Any], payload: dict[str, Any]) -> KnowledgeAtom:
    return KnowledgeAtom.model_validate(
        {
            **_valid_atom(),
            "atom_id": atom_id,
            "body_text": "wqprobe text",
            "evidence_scope": scope,
            "raw_payload": payload,
        }
    )


@pytest.mark.parametrize(
    ("atom_id", "scope"),
    [
        ("A-SCOPE-OWN", {"market": "x", "own_run_id": "r1", "own_sharpe": 2.1}),
        ("A-EXACT-OWN", {"own": {"sharpe": 1.9}}),
        ("A-EXACT-PRIVATE", {"private": True}),
        ("A-SUFFIX-OWN", {"nested": [{"run_own": 1}]}),
        ("A-SUFFIX-PRIVATE", {"pnl_private": 1}),
        ("A-MID-OWN", {"x_own_y": 1}),
    ],
)
def test_wq_filter_blocks_own_keys_in_evidence_scope(
    store: FTSKnowledgeStore, atom_id: str, scope: dict[str, Any]
) -> None:
    clean = _own_atom("A-CLEAN-WQ", {"market": "x"}, {})
    leaky = _own_atom(atom_id, scope, {})
    store.index_atoms([clean, leaky], source_path=Path("knowledge/atoms/wq_probe.yaml"))
    wq = {h["atom_id"] for h in store.search("wqprobe", public_only_for_wq=True, limit=50)}
    assert wq == {"A-CLEAN-WQ"}
    assert atom_id in {h["atom_id"] for h in store.search("wqprobe", limit=50)}


def test_wq_filter_blocks_exact_keys_in_raw_payload(store: FTSKnowledgeStore) -> None:
    a = _own_atom("A-P-OWN", {"market": "x"}, {"own": {"sharpe": 1.9}})
    b = _own_atom("A-P-PRIV", {"market": "x"}, {"private": True})
    store.index_atoms([a, b], source_path=Path("knowledge/atoms/wq_probe2.yaml"))
    assert not store.search("wqprobe", public_only_for_wq=True, limit=50)


def test_wq_filter_does_not_flag_public_fields(store: FTSKnowledgeStore) -> None:
    hits = store.search("funding carry", public_only_for_wq=True, limit=50)
    assert hits


def test_custom_manifest_zero_depth_glob_deny(tmp_path: Path) -> None:
    manifest = tmp_path / "policies" / "doc_manifest.yaml"
    manifest.parent.mkdir()
    manifest.write_text(
        yaml.safe_dump(
            {
                "entries": [
                    {
                        "path": "custom_allowed/",
                        "doc_type": "KNOWLEDGE",
                        "researcher_indexable": True,
                    },
                    {
                        "path": "custom_allowed/**/*.md",
                        "doc_type": "PROMPT",
                        "researcher_indexable": False,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    s = FTSKnowledgeStore(tmp_path / "c.db", manifest)
    s.initialize()
    atoms = [_own_atom("C-1", {"market": "x"}, {})]
    for rel in ("custom_allowed/x.md", "custom_allowed/sub/x.md"):
        with pytest.raises(ArchiveIndexingForbiddenError):
            s.index_atoms(atoms, source_path=Path(rel))
    assert s.index_atoms(atoms, source_path=Path("custom_allowed/x.yaml")) == 1


def test_atoms_meta_has_explicit_integer_primary_key(store: FTSKnowledgeStore) -> None:
    import sqlite3

    with sqlite3.connect(str(store._db_path)) as conn:
        cols = {r[1]: (r[2], r[5]) for r in conn.execute("PRAGMA table_info(atoms_meta)")}
    assert cols["id"] == ("INTEGER", 1)


def test_legacy_atoms_meta_migrates_preserving_search(tmp_path: Path) -> None:
    import sqlite3

    s = FTSKnowledgeStore(tmp_path / "legacy.db", MANIFEST)
    s.initialize()
    s.index_atoms(
        [_own_atom("L-1", {"market": "x"}, {})], source_path=Path("knowledge/atoms/l.yaml")
    )
    with sqlite3.connect(str(tmp_path / "legacy.db")) as conn:
        conn.execute("ALTER TABLE atoms_meta RENAME TO atoms_old")
        conn.execute("CREATE TABLE atoms_meta AS SELECT * FROM atoms_old")
        conn.execute("DROP TABLE atoms_old")
        conn.commit()
    s.initialize()
    assert [h["atom_id"] for h in s.search("wqprobe")] == ["L-1"]
