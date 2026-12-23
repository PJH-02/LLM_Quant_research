"""Attack Engine hygiene: knowledge auto-seeding, diverse fixed panels, triage priority."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from core.contracts import ZoneId
from core.exceptions import SchemaValidationError
from core.schemas import ResearchMandate
from registry.ledger import AppendOnlyLedger
from research.hypothesis import DeterministicTriageEngine, load_mandate_policy
from research.knowledge.atom_loader import load_atoms_from_yaml
from research.knowledge.fts_store import ArchiveIndexingForbiddenError, FTSKnowledgeStore
from research.observation.fixed_panels import _Cell, _rank_cells
from tests.unit.test_triage_and_own_judge import make_card

ROOT = Path(__file__).resolve().parents[2]
REAL_MANIFEST = ROOT / "policies" / "doc_manifest.yaml"
REAL_ATOMS = ROOT / "knowledge" / "atoms"
MANDATE_PATH = ROOT / "policies" / "mandates" / "crypto_evrl_lite_c1.yaml"
FACTSHEET_PATH = ROOT / "src" / "silos" / "crypto" / "factsheet.yaml"


# ----------------------------------------------------------------------------- seeding
def _atom(atom_id: str, body: str) -> dict[str, Any]:
    return {
        "atom_id": atom_id,
        "pool": "A",
        "name": f"name {atom_id}",
        "claim_type": "theoretical",
        "source_locator": "Paper (2020)",
        "source_family": "paper_2020",
        "evidence_scope": {"market": "x"},
        "transfer_status": "untested",
        "contradictory_evidence": [],
        "is_public_literature": True,
        "body_text": body,
    }


def _write_atoms(path: Path, atoms: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"atoms": atoms}, allow_unicode=True), encoding="utf-8")


@pytest.fixture
def mini_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "policies").mkdir(parents=True)
    manifest = {
        "entries": [
            {
                "path": "knowledge/atoms/",
                "doc_type": "KNOWLEDGE_ATOM",
                "researcher_indexable": True,
            },
            {
                "path": "knowledge/atoms/archive/",
                "doc_type": "ARCHIVE",
                "researcher_indexable": False,
            },
        ]
    }
    (root / "policies" / "doc_manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return root


def _store(root: Path, tmp_path: Path) -> FTSKnowledgeStore:
    store = FTSKnowledgeStore(tmp_path / "k.db", root / "policies" / "doc_manifest.yaml")
    store.initialize()
    return store


def test_seed_default_atoms_is_idempotent_and_searchable(mini_repo: Path, tmp_path: Path) -> None:
    atoms = mini_repo / "knowledge" / "atoms"
    _write_atoms(atoms / "a.yaml", [_atom("T-1", "gamma squeeze dynamics"), _atom("T-2", "other")])
    _write_atoms(atoms / "sub" / "b.yml", [_atom("T-3", "basis convergence")])
    store = _store(mini_repo, tmp_path)

    assert store.seed_default_atoms() == 3
    assert store.seed_default_atoms() == 0
    assert {h["atom_id"] for h in store.search("gamma squeeze")} == {"T-1"}
    assert {h["atom_id"] for h in store.search("basis")} == {"T-3"}

    # A file that gains an atom only indexes the new one.
    _write_atoms(atoms / "a.yaml", [_atom("T-1", "gamma squeeze dynamics"), _atom("T-4", "new")])
    assert store.seed_default_atoms() == 1
    assert store.seed_default_atoms() == 0


def test_seed_default_atoms_returns_zero_for_missing_or_empty_dir(
    mini_repo: Path, tmp_path: Path
) -> None:
    store = _store(mini_repo, tmp_path)
    assert store.seed_default_atoms() == 0  # knowledge/atoms does not exist
    empty = mini_repo / "knowledge" / "atoms"
    empty.mkdir(parents=True)
    (empty / "README.md").write_text("not an atom file", encoding="utf-8")
    assert store.seed_default_atoms() == 0
    assert store.seed_default_atoms(mini_repo / "nowhere") == 0


def test_seed_default_atoms_enforces_manifest_gate(mini_repo: Path, tmp_path: Path) -> None:
    _write_atoms(mini_repo / "knowledge" / "atoms" / "ok.yaml", [_atom("OK-1", "fine")])
    _write_atoms(mini_repo / "knowledge" / "atoms" / "archive" / "old.yaml", [_atom("OLD-1", "x")])
    store = _store(mini_repo, tmp_path)
    with pytest.raises(ArchiveIndexingForbiddenError):
        store.seed_default_atoms()

    _write_atoms(mini_repo / "elsewhere" / "n.yaml", [_atom("N-1", "unlisted path")])
    with pytest.raises(ArchiveIndexingForbiddenError):
        store.seed_default_atoms(mini_repo / "elsewhere")


def test_seed_default_atoms_does_not_swallow_schema_errors(mini_repo: Path, tmp_path: Path) -> None:
    bad = _atom("BAD-1", "x")
    del bad["claim_type"]
    _write_atoms(mini_repo / "knowledge" / "atoms" / "bad.yaml", [bad])
    store = _store(mini_repo, tmp_path)
    with pytest.raises(SchemaValidationError):
        store.seed_default_atoms()


def test_seed_default_atoms_indexes_real_repo_atoms(tmp_path: Path) -> None:
    expected = sum(len(load_atoms_from_yaml(path)) for path in sorted(REAL_ATOMS.glob("*.y*ml")))
    assert expected > 0
    store = FTSKnowledgeStore(tmp_path / "real.db", REAL_MANIFEST)
    store.initialize()
    assert store.seed_default_atoms() == expected
    assert store.seed_default_atoms() == 0
    assert store.search("forced liquidation")


# ----------------------------------------------------------------------------- panels
def _row_keys(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(row["symbol"], str(row["window"])) for row in rows]


def _cells() -> list[_Cell]:
    # One window of eight symbols: two extremes, two weak-but-frequent cells (DDD has more
    # observations), and noise near zero.
    values = {"AAA": 6.0, "BBB": -6.0, "CCC": 2.0, "DDD": -2.0, "EEE": 1.0, "FFF": -1.0}
    counts = {"CCC": 10, "DDD": 50}
    cells = [
        _Cell(symbol, "w1", value, {"n_obs": counts[symbol]} if symbol in counts else {})
        for symbol, value in values.items()
    ]
    cells += [_Cell("GGG", "w1", 0.0, {}), _Cell("HHH", "w1", 0.0, {})]
    return cells


def test_rank_cells_emits_labelled_diverse_deterministic_rows() -> None:
    cells = _cells()
    rows = _rank_cells(cells, residuals=True)
    assert rows == _rank_cells(list(reversed(cells)), residuals=True)
    assert 1 <= len(rows) <= 3  # fixed monitoring still shows at most 3 cells
    assert len(set(_row_keys(rows))) == len(rows)
    kinds = [row["observation_kind"] for row in rows]
    assert kinds[:2] == ["EXTREME_ANOMALY", "EXTREME_ANOMALY"]
    assert set(kinds) <= {"EXTREME_ANOMALY", "PERSISTENT_WEAK", "REGIME_SHIFT"}
    assert [row["symbol"] for row in rows[:2]] == ["AAA", "BBB"]
    assert abs(rows[0]["z_score"]) >= abs(rows[1]["z_score"])
    for row in rows:
        assert {"symbol", "window", "value", "z_score", "metrics", "observation_kind"} <= set(row)
        assert "cross_sectional_dispersion" in row["metrics"]  # residual panel metrics kept
    third = rows[2]
    assert third["observation_kind"] == "PERSISTENT_WEAK"
    assert third["symbol"] == "DDD"  # the weak cell with the larger sample wins
    assert 0.5 <= abs(third["z_score"]) < 2.0


def test_rank_cells_regime_shift_when_no_weak_effect_and_extreme_fallback() -> None:
    # Only extreme cells and one large prior-residual jump: the spare slot goes to REGIME_SHIFT.
    regime = [
        _Cell("AAA", "w1", 50.0, {"prior_residual": 50.0}),
        _Cell("BBB", "w1", -50.0, {"prior_residual": -50.0}),
        _Cell("CCC", "w1", 0.0, {"prior_residual": 0.0}),
        _Cell("DDD", "w1", 0.0, {"prior_residual": 0.0}),
        _Cell("EEE", "w1", 0.0, {"prior_residual": 0.0}),
        _Cell("FFF", "w1", 0.0, {"prior_residual": 3.0}),
    ]
    rows = _rank_cells(regime, residuals=True)
    assert [row["observation_kind"] for row in rows] == [
        "EXTREME_ANOMALY",
        "EXTREME_ANOMALY",
        "REGIME_SHIFT",
    ]
    assert rows[2]["symbol"] == "FFF"

    # Without residual metrics there is nothing to diversify with: three extremes remain.
    plain = [_Cell("A", "w1", 10.0, {}), _Cell("B", "w1", -10.0, {}), _Cell("C", "w1", 9.5, {})]
    plain += [_Cell(f"Z{i:02d}", "w1", 0.0, {}) for i in range(12)]
    fallback = _rank_cells(plain, residuals=False)
    assert [row["observation_kind"] for row in fallback] == ["EXTREME_ANOMALY"] * 3
    assert _row_keys(fallback) == _row_keys(_rank_cells(plain[::-1], residuals=False))


def test_rank_cells_empty_without_dispersion() -> None:
    assert _rank_cells([], residuals=False) == []
    assert _rank_cells([_Cell("A", "w", 1.0, {}), _Cell("B", "w", 1.0, {})], residuals=False) == []


# ----------------------------------------------------------------------------- triage
@pytest.fixture
def mandate() -> ResearchMandate:
    return load_mandate_policy(MANDATE_PATH).mandate


@pytest.fixture
def ledger(tmp_path: Path) -> AppendOnlyLedger:
    instance = AppendOnlyLedger(tmp_path / "zone_a_ledger.sqlite", ZoneId.ZONE_A)
    instance.initialize()
    return instance


@pytest.fixture
def engine(ledger: AppendOnlyLedger) -> DeterministicTriageEngine:
    factsheet = dict(yaml.safe_load(FACTSHEET_PATH.read_text(encoding="utf-8")))
    return DeterministicTriageEngine(factsheet, ledger)


def _selected(ledger: AppendOnlyLedger) -> set[str]:
    [event] = [
        json.loads(row["payload_json"])
        for row in ledger.query_events(table="events", filters={"event_type": "TRIAGE_BATCH"})
    ]
    return {d["card_id"] for d in event["decisions"] if d["selected_within_m"]}


def _compute(value: float) -> dict[str, Any]:
    return {"compute": value, "tokens": 1000, "search_cells": 4}


def test_triage_prefers_uncrowded_novel_family_over_slightly_cheaper_redundant(
    engine: DeterministicTriageEngine, mandate: ResearchMandate, ledger: AppendOnlyLedger
) -> None:
    anchor = make_card("anchor", budget_estimate=_compute(1.0))
    same_family = make_card(
        "same_family",
        map_cell={**(anchor.map_cell or {}), "horizon_bucket": "8h"},
        budget_estimate=_compute(2.0),
    )
    crowded = make_card("crowded", budget_estimate=_compute(2.0))
    novel = make_card("novel", budget_estimate=_compute(3.0))
    assert crowded.map_cell is not None
    ledger.insert_record(
        "map_cells",
        {
            "silo": "CR",
            "mechanism_family": crowded.map_cell["mechanism_family"],
            "data_category": crowded.map_cell["data_category"],
            "horizon_bucket": crowded.map_cell["horizon_bucket"],
            "representation": crowded.map_cell["representation"],
            "label": "CROWDED",
        },
    )
    engine.triage_batch([same_family, crowded, novel, anchor], mandate=mandate, m_limit=2)
    assert _selected(ledger) == {"anchor", "novel"}


def test_triage_still_breaks_uncrowded_novel_ties_by_cost(
    engine: DeterministicTriageEngine, mandate: ResearchMandate, ledger: AppendOnlyLedger
) -> None:
    pricey = make_card("pricey", budget_estimate=_compute(9.0))
    cheaper = make_card("cheaper", budget_estimate=_compute(4.0))
    cheapest = make_card("cheapest", budget_estimate=_compute(2.0))
    engine.triage_batch([pricey, cheaper, cheapest], mandate=mandate, m_limit=2)
    assert _selected(ledger) == {"cheaper", "cheapest"}
