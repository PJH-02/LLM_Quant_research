"""Attack Engine hygiene: knowledge auto-seeding, diverse fixed panels, triage priority."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest
import yaml

from core.contracts import ZoneId
from core.exceptions import SchemaValidationError
from core.schemas import ResearchMandate
from registry.ledger import AppendOnlyLedger
from research.hypothesis import DeterministicTriageEngine, load_mandate_policy
from research.knowledge import fts_store as fts_module
from research.knowledge.atom_loader import load_atoms_from_yaml
from research.knowledge.fts_store import ArchiveIndexingForbiddenError, FTSKnowledgeStore
from research.observation.fixed_panels import (
    _Cell,
    _cost_to_move,
    _persistence,
    _rank_cells,
    _regime_shift,
    _relationship_metrics,
    _secondary_cells,
    _session,
)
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


def test_seed_default_atoms_raises_on_directory_enumeration_error(
    mini_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    atoms = mini_repo / "knowledge" / "atoms"
    _write_atoms(atoms / "sub" / "deep.yaml", [_atom("D-1", "nested atom")])
    store = _store(mini_repo, tmp_path)
    real_scandir = os.scandir

    def denied(path: Any = ".") -> Any:
        if Path(path).name == "sub":
            raise PermissionError(13, "denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", denied)
    with pytest.raises(PermissionError):
        store.seed_default_atoms()
    monkeypatch.undo()
    assert store.seed_default_atoms() == 1


def test_seed_default_atoms_rejects_a_file_as_atoms_dir(mini_repo: Path, tmp_path: Path) -> None:
    store = _store(mini_repo, tmp_path)
    target = mini_repo / "knowledge" / "atoms" / "one.yaml"
    _write_atoms(target, [_atom("F-1", "x")])
    with pytest.raises(NotADirectoryError):
        store.seed_default_atoms(target)


def test_seed_default_atoms_overlapping_calls_are_atomic(
    mini_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_atoms(
        mini_repo / "knowledge" / "atoms" / "a.yaml", [_atom("R-1", "one"), _atom("R-2", "two")]
    )
    store = _store(mini_repo, tmp_path)
    real_load = fts_module.load_atoms_from_yaml
    gate = threading.Barrier(2, timeout=10)

    def loaded_then_wait(path: Path) -> Any:
        atoms = real_load(path)
        gate.wait()  # both callers hold their atom list before either touches the database
        return atoms

    monkeypatch.setattr(fts_module, "load_atoms_from_yaml", loaded_then_wait)
    results: list[int] = []
    errors: list[Exception] = []

    def seed() -> None:
        try:
            results.append(store.seed_default_atoms())
        except (SchemaValidationError, sqlite3.Error) as exc:
            errors.append(exc)

    threads = [threading.Thread(target=seed) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert sorted(results) == [0, 2]
    assert {h["atom_id"] for h in store.search("one")} == {"R-1"}


def test_index_atoms_still_rejects_duplicates(mini_repo: Path, tmp_path: Path) -> None:
    path = mini_repo / "knowledge" / "atoms" / "a.yaml"
    _write_atoms(path, [_atom("X-1", "one")])
    store = _store(mini_repo, tmp_path)
    atoms = load_atoms_from_yaml(path)
    store.index_atoms(atoms, source_path=path)
    with pytest.raises(SchemaValidationError):
        store.index_atoms(atoms, source_path=path)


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


_PERSISTENT = {"n_obs": 50, "sign_consistency": 0.9}


def _cells(weak: dict[str, Any] | None = None) -> list[_Cell]:
    # Two extremes, two moderate cells (only DDD has verified persistence), a near-extreme
    # third cell, and noise.
    return [
        _Cell("AAA", "w1", 6.0, {}),
        _Cell("BBB", "w1", -6.0, {}),
        _Cell("CCC", "w1", 2.0, {"n_obs": 10, "sign_consistency": 0.9}),
        _Cell("DDD", "w1", -2.0, dict(_PERSISTENT) if weak is None else weak),
        _Cell("EEE", "w1", 1.0, {}),
        _Cell("FFF", "w1", -1.0, {}),
        _Cell("GGG", "w1", 0.0, {}),
        _Cell("HHH", "w1", 0.0, {}),
    ]


def test_rank_cells_is_the_exact_top_three_by_abs_z() -> None:
    cells = _cells()
    rows = _rank_cells(cells, residuals=False)
    assert rows == _rank_cells(list(reversed(cells)), residuals=False)
    assert [row["symbol"] for row in rows] == ["AAA", "BBB", "CCC"]
    assert all(row["observation_kind"] == "EXTREME_ANOMALY" for row in rows)
    assert [abs(row["z_score"]) for row in rows] == sorted(
        (abs(row["z_score"]) for row in rows), reverse=True
    )
    for row in rows:
        assert {"symbol", "window", "value", "z_score", "metrics", "observation_kind"} <= set(row)


def test_persistent_weak_needs_verified_persistence_not_just_a_moderate_z() -> None:
    cells = _cells()
    visible = _rank_cells(cells, residuals=False)
    secondary = _secondary_cells(cells, visible, residuals=False)
    assert [(row["symbol"], row["observation_kind"]) for row in secondary] == [
        ("DDD", "PERSISTENT_WEAK")
    ]
    assert {row["symbol"] for row in secondary}.isdisjoint(row["symbol"] for row in visible)
    # Empty metrics, a small sample, or weak consistency never qualify.
    for metrics in (
        {},
        {"n_obs": 10, "sign_consistency": 0.9},
        {"n_obs": 50, "sign_consistency": 0.5},
        {"n_obs": 50},
        {"n_obs": math.nan, "sign_consistency": 0.9},
    ):
        weak = _cells(metrics)
        shown = _rank_cells(weak, residuals=False)
        assert _secondary_cells(weak, shown, residuals=False) == [], metrics
    sub = _cells({"n_obs": 40, "subperiod_consistent": True})
    found = _secondary_cells(sub, _rank_cells(sub, residuals=False), residuals=False)
    assert [row["symbol"] for row in found] == ["DDD"]


def _residual_cells(priors: dict[str, float]) -> list[_Cell]:
    values = {"AAA": 9.0, "BBB": -8.0, "CCC": 7.0, "DDD": 0.1, "EEE": -0.1, "FFF": 0.2}
    return [_Cell(s, "w1", v, {"prior_residual": priors[s]}) for s, v in values.items()]


def test_unchanged_residuals_are_not_a_regime_shift_and_keep_the_third_anomaly() -> None:
    cells = _residual_cells(
        {"AAA": 9.0, "BBB": -8.0, "CCC": 7.0, "DDD": 0.1, "EEE": -0.1, "FFF": 0.2}
    )
    visible = _rank_cells(cells, residuals=True)
    assert [row["symbol"] for row in visible] == ["BBB", "AAA", "CCC"]
    assert all(row["metrics"]["cross_sectional_dispersion"] > 0 for row in visible)
    assert all(row["metrics"]["rank_change"] == 0 for row in visible)
    assert _secondary_cells(cells, visible, residuals=True) == []


def test_changed_residual_is_reported_as_regime_shift_outside_the_visible_rows() -> None:
    cells = _residual_cells(
        {"AAA": 9.0, "BBB": -8.0, "CCC": 7.0, "DDD": 0.1, "EEE": 4.0, "FFF": 0.2}
    )
    visible = _rank_cells(cells, residuals=True)
    assert [row["symbol"] for row in visible] == ["BBB", "AAA", "CCC"]
    secondary = _secondary_cells(cells, visible, residuals=True)
    assert [(row["symbol"], row["observation_kind"]) for row in secondary] == [
        ("EEE", "REGIME_SHIFT")
    ]


def test_duplicate_symbol_window_cells_are_deduplicated_before_selection() -> None:
    cells = [_Cell("AAA", "w1", 10.0, {}), _Cell("AAA", "w1", -10.0, {})]
    cells += [
        _Cell("BBB", "w1", 5.0, {}),
        _Cell("CCC", "w1", -5.0, {}),
        _Cell("DDD", "w1", 0.0, {}),
    ]
    rows = _rank_cells(cells, residuals=False)
    keys = _row_keys(rows)
    assert len(keys) == len(set(keys))
    assert keys.count(("AAA", "w1")) == 1
    assert rows == _rank_cells(cells[::-1], residuals=False)
    secondary = _secondary_cells(cells, rows, residuals=False)
    assert set(_row_keys(secondary)).isdisjoint(keys)


def test_mixed_int_and_string_window_aliases_normalize_to_one_group() -> None:
    cells = [
        _Cell("AAA", 60, 10.0, {}),
        _Cell("AAA", "60", -10.0, {}),
        _Cell("BBB", "60", 10.0, {}),
        _Cell("CCC", "060", -7.0, {}),
        _Cell("DDD", " 60 ", 4.0, dict(_PERSISTENT)),
        _Cell("EEE", 60, 1.0, {}),
        _Cell("FFF", "+60", 1.0, {}),
        _Cell("GGG", 60, 1.0, {}),
    ]
    rows = _rank_cells(cells, residuals=False)
    assert rows == _rank_cells(list(reversed(cells)), residuals=False)
    assert [row["symbol"] for row in rows] == ["AAA", "BBB", "CCC"]
    assert {row["window"] for row in rows} == {60}
    assert all(type(row["window"]) is int for row in rows)
    secondary = _secondary_cells(cells, rows, residuals=False)
    assert [(row["symbol"], row["window"], row["observation_kind"]) for row in secondary] == [
        ("DDD", 60, "PERSISTENT_WEAK")
    ]
    assert secondary == _secondary_cells(list(reversed(cells)), rows, residuals=False)
    # A singleton string alias (including zero-padded) joins the same z-score pool as int siblings.
    three = [
        _Cell("AAA", 60, 10.0, {}),
        _Cell("BBB", "060", -10.0, {}),
        _Cell("CCC", 60, 0.0, {}),
    ]
    ranked = _rank_cells(three, residuals=False)
    assert [row["symbol"] for row in ranked] == ["AAA", "BBB", "CCC"]
    assert {row["window"] for row in ranked} == {60}
    assert all(type(row["window"]) is int for row in ranked)
    assert ranked == _rank_cells(list(reversed(three)), residuals=False)


def test_nonfinite_cell_values_are_ignored_not_fatal() -> None:
    bad: list[Any] = [math.nan, math.inf, -math.inf, True, None]
    cells = [_Cell(f"BAD{i}", "w1", value, {}) for i, value in enumerate(bad)]
    good = [_Cell("AAA", "w1", 4.0, {}), _Cell("BBB", "w1", -4.0, {}), _Cell("CCC", "w1", 0.0, {})]
    cells += [*good, _Cell("DDD", "w1", 0.5, {"prior_residual": math.nan, "n_obs": math.inf})]
    rows = _rank_cells(cells, residuals=True)
    assert {row["symbol"] for row in rows} <= {"AAA", "BBB", "CCC", "DDD"}
    assert all(math.isfinite(row["z_score"]) for row in rows)
    _secondary_cells(cells, rows, residuals=True)
    assert (
        _rank_cells([_Cell("X", "w", math.nan, {}), _Cell("Y", "w", math.inf, {})], residuals=False)
        == []
    )


def test_sparse_event_effect_counts_zero_outcomes_against_consistency() -> None:
    events = pl.Series([0.0] * 19 + [1.0])
    evidence = _persistence(events)
    assert evidence["n_obs"] == 20
    assert evidence["sign_consistency"] == pytest.approx(0.05)
    cells = _cells(evidence)
    assert _secondary_cells(cells, _rank_cells(cells, residuals=False), residuals=False) == []


def test_duplicates_do_not_distort_ranking_or_depend_on_input_order() -> None:
    base = [
        _Cell("AAA", "w1", 9.0, {"prior_residual": 9.0}),
        _Cell("BBB", "w1", -8.0, {"prior_residual": -8.0}),
        _Cell("CCC", "w1", 7.0, {"prior_residual": 7.0}),
        _Cell("DDD", "w1", 0.1, {"prior_residual": 0.1}),
        _Cell("EEE", "w1", -0.1, {"prior_residual": -0.1}),
    ]
    clean = _rank_cells(base, residuals=True)
    dupes = [*base, _Cell("DDD", "w1", 0.1, {"prior_residual": 0.1})]
    dupes += [_Cell("DDD", "w1", 0.1, {"prior_residual": 5.0})]
    for ordering in (dupes, dupes[::-1]):
        rows = _rank_cells(ordering, residuals=True)
        assert [(r["symbol"], r["z_score"]) for r in rows] == [
            (r["symbol"], r["z_score"]) for r in _rank_cells(dupes, residuals=True)
        ]
        secondary = _secondary_cells(ordering, rows, residuals=True)
        assert secondary == _secondary_cells(
            dupes, _rank_cells(dupes, residuals=True), residuals=True
        )
        assert all(row["observation_kind"] != "REGIME_SHIFT" for row in secondary)
    unchanged = _rank_cells(base, residuals=True)
    assert [r["symbol"] for r in unchanged] == [r["symbol"] for r in clean]


def test_overflowing_float_arithmetic_never_emits_infinite_scores() -> None:
    big = 1.7e308
    cells = [_Cell(name, "w1", -big, {}) for name in ("AAA", "BBB", "CCC")]
    cells.append(_Cell("POS", "w1", big, {}))
    rows = _rank_cells(cells, residuals=False)
    assert all(math.isfinite(row["z_score"]) for row in rows)
    assert "POS" not in {row["symbol"] for row in rows}
    assert all(math.isfinite(r["z_score"]) for r in _secondary_cells(cells, rows, residuals=False))

    huge = 1.3e308
    row = {"symbol": "A", "window": "w1", "value": huge, "metrics": {"prior_residual": -huge}}
    assert _regime_shift([row]) is None
    ok = {"symbol": "B", "window": "w1", "value": 2.0, "metrics": {"prior_residual": 1.0}}
    assert _regime_shift([row, ok]) == ok


def _bars(hours: int, seed: int) -> pl.DataFrame:
    start = datetime(2021, 1, 1, tzinfo=UTC)
    ts = [start + timedelta(hours=i) for i in range(hours)]
    returns = np.random.default_rng(seed).normal(0.0005, 0.01, hours)
    close = 100.0 * np.cumprod(1.0 + returns)
    return pl.DataFrame({"ts": ts, "close": close, "_return": returns})


def test_real_panel_producers_emit_persistence_evidence() -> None:
    bars = _bars(24 * 40, 1)
    sessions = _session(bars, "BTC", "utc_hour")
    assert len(sessions) == 24
    for cell in sessions:
        assert cell.metrics["n_obs"] >= 39
        assert 0.0 <= cell.metrics["sign_consistency"] <= 1.0

    _, cost = _cost_to_move(bars, "4h", 1.0)
    assert cost["n_obs"] > 100
    assert 0.5 <= cost["sign_consistency"] <= 1.0

    reference = _bars(24 * 40, 2).select("ts", "_return")
    _, residual = _relationship_metrics(bars, {"ETH": reference}, "major_beta_residual", 30)
    assert residual["n_obs"] == 30
    assert 0.0 <= residual["sign_consistency"] <= 1.0
    _, correlation = _relationship_metrics(bars, {"ETH": reference}, "past_major_returns", 1)
    assert correlation["n_obs"] > 100
    assert isinstance(correlation["subperiod_consistent"], bool)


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
