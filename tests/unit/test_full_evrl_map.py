from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from core.contracts import (
    EvidenceStatus,
    ExecutionStatus,
    LessonType,
    OwnLifecycleState,
    SiloId,
    VerdictDecision,
    ZoneId,
)
from core.exceptions import AppendOnlyViolationError, ZoneAccessDeniedError
from core.schemas import HypothesisCard, LedgerEvent, LessonRecord, VerdictRecord
from registry.ledger import AppendOnlyLedger
from research.cycle.adaptive_slots import AdaptiveSlotAllocator, AdaptiveSlotInputError
from research.cycle.controller import _CycleLedger
from research.cycle.process_stats import ProcessStatsAggregator
from research.cycle.reopen_audit import ReopenAuditor
from research.cycle.slot_allocator import EVRL_LITE_DEFAULT_SLOTS
from research.hypothesis.registration import load_mandate_policy, register_and_lock_spec
from research.hypothesis.triage import DeterministicTriageEngine
from research.map import DeterministicResearchMap

CELL = {
    "silo": "CR",
    "mechanism_family": "MOMENTUM",
    "data_category": "BARS",
    "horizon_bucket": "INTRADAY",
    "representation": "TargetPositionPolicy",
}


def _ledger(tmp_path: Path, zone: ZoneId = ZoneId.ZONE_A) -> AppendOnlyLedger:
    ledger = AppendOnlyLedger(tmp_path / f"{zone.value}.sqlite3", zone)
    ledger.initialize()
    return ledger


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    value: dict[str, Any] = json.loads(row["payload_json"])
    return value


def _card(
    ledger: AppendOnlyLedger,
    card: str,
    *,
    parents: tuple[str, ...] = (),
    similar: bool = False,
    state: str = "REGISTERED",
    cycle: int = 1,
    campaign: str = "dev",
    silo: str = "CR",
    payload: dict[str, Any] | None = None,
) -> None:
    ledger.insert_record(
        "cards",
        {
            "card_id": card,
            "version": 1,
            "root_id": card,
            "spec_hash": card,
            "campaign_id": campaign,
            "cycle_id": f"{campaign}:{cycle}",
            "silo": silo,
            "representation": CELL["representation"],
            "parents_json": list(parents),
            "lifecycle_state": state,
            "route": "R01",
            "operator": "filter",
            "model_manifest": "model",
            "skill_version": "v1",
            "context_mode": "FRESH",
            "payload_json": {
                "card": {"map_cell": CELL},
                "similar_link": similar,
                **(payload or {}),
            },
        },
    )


def _verdict(
    card: str,
    *,
    suffix: str = "",
    execution: ExecutionStatus = ExecutionStatus.VALID,
    evidence: EvidenceStatus | None = EvidenceStatus.REFUTED_IN_SCOPE,
    decision: VerdictDecision | None = VerdictDecision.REJECT,
    **scope: Any,
) -> VerdictRecord:
    return VerdictRecord(
        verdict_id=f"verdict-{card}{suffix}",
        run_id=f"run-{card}{suffix}",
        execution_status=execution,
        evidence_status=evidence,
        decision=decision,
        failure_tags=["ECONOMIC_THRESHOLD_NOT_MET"],
        refutation_ci_upper=-0.01 if evidence is EvidenceStatus.REFUTED_IN_SCOPE else None,
        evidence_scope={
            "zone": "ZONE_A",
            "stage": 2,
            "card_id": card,
            "card_version": 1,
            "root_id": card,
            "campaign_id": "dev",
            "instruments_or_universe": ["BTC"],
            "cost_basis": "robust_1",
            **scope,
        },
    )


def _lesson(ledger: AppendOnlyLedger, verdict: VerdictRecord) -> LessonRecord:
    assert verdict.run_id and verdict.evidence_scope
    lesson = LessonRecord(
        lesson_id="lesson-1",
        hypothesis_version="base:v1",
        learning_kind="MARKET",
        source_runs=[verdict.run_id],
        type=LessonType.CLOSED_SCOPE,
        scope=verdict.evidence_scope,
        failed_prediction="primary",
        claim_type="DEV_EVIDENCE",
        status="ACTIVE",
    )
    ledger.insert_record(
        "lessons",
        {
            "lesson_id": lesson.lesson_id,
            "hypothesis_version": lesson.hypothesis_version,
            "learning_kind": lesson.learning_kind,
            "source_runs_json": lesson.source_runs,
            "lesson_type": lesson.type,
            "scope_json": lesson.scope,
            "status": lesson.status,
            "payload_json": lesson.model_dump(mode="json"),
        },
    )
    return lesson


def test_suspect_propagation_marks_downstream_verdicts_lessons_atoms_cards(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    _card(ledger, "base", payload={"card": {"map_cell": CELL, "source_runs": ["run-base"]}})
    _card(
        ledger,
        "derived",
        parents=("base:v1",),
        payload={"lock": {"policy_version": "dev-v2"}, "node_id": "node-a"},
    )
    _card(ledger, "grandchild", parents=("derived:v1",))
    _card(ledger, "unrelated")
    base = _verdict("base")
    lesson = _lesson(ledger, base)
    ledger.insert_record(
        "knowledge_atoms_meta",
        {
            "atom_id": "atom-1",
            "transfer_status": "ACTIVE",
            "payload_json": {"lesson_refs": ["lesson-1"]},
        },
    )
    ledger.insert_record(
        "knowledge_atoms_meta", {"atom_id": "unrelated", "transfer_status": "ACTIVE"}
    )
    updater.update_from_verdicts([base, _verdict("derived")], [lesson], ledger)
    assert updater.is_refuted_scope_reopenable(
        "verdict-base",
        new_data_months=6,
        cost_changed=False,
        structural_event=False,
        replication_conflict=False,
    )
    impacted = updater.propagate_suspect("run-base", "leakage confirmed")
    assert impacted["scope_verdicts"] == ["verdict-base", "verdict-derived"]
    assert impacted["lessons"] == ["lesson-1"]
    assert impacted["atoms"] == ["atom-1"]
    assert impacted["cards"] == ["derived:v1", "grandchild:v1"]
    derived_event = next(
        row
        for row in ledger.query_events(filters={"event_type": "CARD_SUSPECT"})
        if _payload(row)["card_id"] == "derived"
    )
    assert (derived_event["policy_version"], derived_event["node_id"]) == ("dev-v2", "node-a")
    assert len(impacted["map_cells"]) == 1
    scopes = ledger.query_events(table="scope_verdicts", filters={"verdict_id": "verdict-base"})
    assert [r["outcome"] for r in scopes] == ["REFUTED", "REFUTED"]
    assert _payload(scopes[0]).get("status") != "SUSPECT"
    assert _payload(scopes[1])["status"] == "SUSPECT"
    assert [r["status"] for r in ledger.query_events(table="lessons")] == ["ACTIVE", "SUSPECT"]
    assert [r["transfer_status"] for r in ledger.query_events(table="knowledge_atoms_meta")] == [
        "ACTIVE",
        "ACTIVE",
        "SUSPECT",
    ]
    current = ledger.query_events(table="map_cells")[0]
    assert current["label"] == "OPEN"
    assert json.loads(current["scope_verdict_refs_json"]) == []
    assert _payload(current)["status"] == "SUSPECT"
    slots = AdaptiveSlotAllocator(ledger=ledger).allocate(
        campaign_id="next",
        cycle_idx=1,
        seed=5,
        available_map_cells=[
            {"atom_id": "atom-1", "pool": "A"},
            {"atom_id": "unrelated", "pool": "A"},
        ],
        open_contradictions=[],
        lessons=[lesson.model_dump(mode="json")],
    )
    context = [entry for slot in slots for entry in slot["context"]]
    assert {entry.get("atom_id") for entry in context} == {"unrelated"}
    assert all(entry.get("lesson_id") != "lesson-1" for entry in context)
    assert not updater.is_refuted_scope_reopenable(
        "verdict-base",
        new_data_months=6,
        cost_changed=False,
        structural_event=False,
        replication_conflict=False,
    )
    before = {
        table: ledger.query_events(table=table)
        for table in ("map_cells_history", "lessons", "scope_verdicts", "events")
    }
    updater.propagate_suspect("run-base", "leakage confirmed")
    assert {table: ledger.query_events(table=table) for table in before} == before


def test_map_rejects_wrong_zone_before_writing_any_valid_scopes(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    _card(ledger, "correct")
    with pytest.raises(ZoneAccessDeniedError, match="Zone A evidence"):
        updater.update_from_verdicts(
            [_verdict("correct"), _verdict("wrong", zone="ZONE_B")], [], ledger
        )
    assert not ledger.query_events(table="scope_verdicts")
    assert not ledger.query_events(table="map_cells_history")


def test_map_rejects_non_development_ledger(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, ZoneId.ZONE_B)
    with pytest.raises(ZoneAccessDeniedError, match="Zone A ledger"):
        DeterministicResearchMap(ledger)
    assert not ledger.query_events(table="map_cells")


def test_update_rejects_foreign_zone_alias_of_same_ledger(tmp_path: Path) -> None:
    path = tmp_path / "research.sqlite3"
    ledger = AppendOnlyLedger(path, ZoneId.ZONE_A)
    ledger.initialize()
    alias = AppendOnlyLedger(path, ZoneId.ZONE_B)
    with pytest.raises(ZoneAccessDeniedError, match="research map requires a Zone A ledger"):
        DeterministicResearchMap(ledger).update_from_verdicts([_verdict("base")], [], alias)
    assert ledger.query_events(table="scope_verdicts") == []


def test_invalid_cell_silo_rolls_back_scope_and_projection(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base", silo="UNKNOWN")
    with pytest.raises(ValidationError, match=r"(?s)MapCellRecord.*silo"):
        DeterministicResearchMap(ledger).update_from_verdicts([_verdict("base")], [], ledger)
    for table in ("scope_verdicts", "map_cells", "map_cells_history"):
        assert ledger.query_events(table=table) == []


def test_stale_map_projection_aborts_publish_and_rolls_back_history(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base")
    updater = DeterministicResearchMap(ledger)
    updater.update_from_verdicts([], [], ledger)
    tables = ("scope_verdicts", "map_cells", "map_cells_history")
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
        connection.row_factory = sqlite3.Row
        with ledger._reader() as original:
            original.backup(connection)
        staged = _CycleLedger(ledger, connection)
        updater.update_from_verdicts([_verdict("base")], [], staged)
        assert staged.query_events(table="map_cells")[0]["label"] == "HAS_REJECTED_SCOPES"
        _card(ledger, "live", cycle=2, similar=True)
        updater.update_from_verdicts([], [], ledger)
        assert ledger.query_events(table="map_cells")[0]["label"] == "CROWDED"
        before = {table: ledger.query_events(table=table) for table in tables}
        with pytest.raises(
            AppendOnlyViolationError, match="map cell projection changed during publication"
        ):
            staged.publish(ledger)
    assert {table: ledger.query_events(table=table) for table in tables} == before


def test_crowding_uses_latest_campaign_even_if_id_sorts_before_old_one(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    _card(ledger, "old", campaign="CR_C9", cycle=5, similar=True)
    updater.update_from_verdicts([], [], ledger)
    assert ledger.query_events(table="map_cells")[0]["label"] == "CROWDED"
    _card(ledger, "new", campaign="CR_C10", cycle=1)
    updater.update_from_verdicts([], [], ledger)
    assert ledger.query_events(table="map_cells")[0]["label"] == "OPEN"


def test_local_event_supersession_does_not_invalidate_a_run(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    _card(ledger, "base")
    updater.update_from_verdicts([_verdict("base")], [], ledger)
    for event_id, payload in (
        ("local-run", {"run_id": "run-base"}),
        ("local-correction", {"supersedes_event_id": "local-run"}),
    ):
        ledger.append_event(
            LedgerEvent(
                event_id=event_id,
                event_type="LOCAL_ANNOTATION",
                timestamp="2024-01-01T00:00:00Z",
                actor="local_researcher",
                node_id="node-a",
                campaign_id="dev",
                silo=SiloId.CR,
                spec_hash=event_id,
                policy_version="dev",
                visibility="LOCAL",
                idempotency_key=event_id,
                payload=dict(payload),
            )
        )
    before = ledger.query_events(table="scope_verdicts")
    updater.update_from_verdicts([], [], ledger)
    assert ledger.query_events(table="scope_verdicts") == before
    assert ledger.query_events(table="map_cells")[0]["label"] == "HAS_REJECTED_SCOPES"


def test_scope_conflict_rolls_back_the_whole_update(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    base = _verdict("base", map_cell=CELL)
    updater.update_from_verdicts([base], [], ledger)
    tables = ("scope_verdicts", "map_cells", "map_cells_history")
    before = {table: ledger.query_events(table=table) for table in tables}
    with pytest.raises(AppendOnlyViolationError, match="different scope or outcome"):
        updater.update_from_verdicts(
            [
                _verdict("new", map_cell=CELL),
                _verdict("base", map_cell=CELL, cost_basis="different"),
            ],
            [],
            ledger,
        )
    assert {table: ledger.query_events(table=table) for table in tables} == before


@pytest.mark.parametrize(
    ("run", "reason", "error"), [(" ", "error", "invalid_run_id"), ("run-base", " ", "reason")]
)
def test_suspect_rejects_blank_inputs_without_writes(
    tmp_path: Path, run: str, reason: str, error: str
) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    updater.update_from_verdicts([_verdict("base", map_cell=CELL)], [], ledger)
    tables = ("scope_verdicts", "map_cells", "map_cells_history")
    before = {table: ledger.query_events(table=table) for table in tables}
    with pytest.raises(ValueError, match=error):
        updater.propagate_suspect(run, reason)
    assert {table: ledger.query_events(table=table) for table in tables} == before


@pytest.mark.parametrize("trigger", ["invalid-verdict", "peer-supersedes"])
def test_update_propagates_invalidations_on_controller_snapshot(
    tmp_path: Path, trigger: str
) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    _card(ledger, "base")
    updater.update_from_verdicts([_verdict("base")], [], ledger)
    assert ledger.query_events(table="map_cells")[0]["label"] == "HAS_REJECTED_SCOPES"
    verdicts = []
    if trigger == "invalid-verdict":
        verdicts = [
            _verdict("base", execution=ExecutionStatus.INVALID, evidence=None, decision=None)
        ]
    else:
        for event_id, payload in (
            ("peer-run", {"run_id": "run-base"}),
            ("peer-correction", {"supersedes_event_id": "peer-run"}),
        ):
            ledger.append_event(
                LedgerEvent(
                    event_id=event_id,
                    event_type="PEER_IMPORT",
                    timestamp="2024-01-01T00:00:00Z",
                    actor="peer",
                    node_id="local",
                    campaign_id="dev",
                    silo=SiloId.CR,
                    spec_hash=event_id,
                    policy_version="test",
                    visibility="LOCAL",
                    idempotency_key=event_id,
                    payload=dict(payload),
                )
            )
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as connection:
        connection.row_factory = sqlite3.Row
        with ledger._reader() as original:
            original.backup(connection)
        staged = _CycleLedger(ledger, connection)
        updater.update_from_verdicts(verdicts, [], staged)
        assert _payload(staged.query_events(table="scope_verdicts")[-1])["status"] == "SUSPECT"
        assert ledger.query_events(table="map_cells")[0]["label"] == "HAS_REJECTED_SCOPES"
        staged.publish(ledger)
    assert ledger.query_events(table="map_cells")[0]["label"] == "OPEN"
    assert len(ledger.query_events(table="map_cells_history")) == 2


@pytest.mark.parametrize(
    ("state", "label"),
    [("PROPOSED", "UNEXPLORED"), ("REGISTERED", "OPEN"), ("BLOCKED_DATA", "BLOCKED")],
)
def test_cell_label_is_derived_from_registered_state(
    tmp_path: Path, state: str, label: str
) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base", state=state)
    DeterministicResearchMap(ledger).update_from_verdicts([], [], ledger)
    assert ledger.query_events(table="map_cells")[0]["label"] == label


def test_crowding_uses_strict_threshold_and_recent_cycle(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    _card(ledger, "linked", similar=True, cycle=9)
    _card(ledger, "independent", cycle=9)
    updater.update_from_verdicts([], [], ledger)
    assert ledger.query_events(table="map_cells")[0]["label"] == "OPEN"
    _card(ledger, "linked-new", similar=True, cycle=10)
    updater.update_from_verdicts([], [], ledger)
    assert ledger.query_events(table="map_cells")[0]["label"] == "CROWDED"
    _card(ledger, "candidate", cycle=10)
    updater.update_from_verdicts(
        [
            _verdict(
                "candidate",
                evidence=EvidenceStatus.SUPPORTED_IN_SCOPE,
                decision=VerdictDecision.ADVANCE,
                stage=3,
            ),
        ],
        [],
        ledger,
    )
    assert ledger.query_events(table="map_cells")[0]["label"] == "ACTIVE_CANDIDATE"


@pytest.mark.parametrize(
    ("execution", "evidence", "decision", "identifier"),
    [
        (
            ExecutionStatus.BLOCKED,
            EvidenceStatus.REFUTED_IN_SCOPE,
            VerdictDecision.REJECT,
            "verdict-base",
        ),
        (ExecutionStatus.VALID, None, VerdictDecision.REJECT, "verdict-base"),
        (ExecutionStatus.VALID, EvidenceStatus.INCONCLUSIVE, VerdictDecision.DEFER, "verdict-base"),
        (ExecutionStatus.VALID, EvidenceStatus.REFUTED_IN_SCOPE, VerdictDecision.REJECT, None),
    ],
)
def test_map_skips_verdicts_without_eligible_scope_evidence(
    tmp_path: Path,
    execution: ExecutionStatus,
    evidence: EvidenceStatus | None,
    decision: VerdictDecision,
    identifier: str | None,
) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    verdict = _verdict(
        "base", execution=execution, evidence=evidence, decision=decision, map_cell=CELL
    )
    updater.update_from_verdicts(
        [verdict.model_copy(update={"verdict_id": identifier})], [], ledger
    )
    assert not ledger.query_events(table="scope_verdicts")
    assert not ledger.query_events(table="map_cells_history")


def test_map_rejects_a_different_ledger_without_writes(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    other = AppendOnlyLedger(tmp_path / "other.sqlite3", ZoneId.ZONE_A)
    other.initialize()
    with pytest.raises(ValueError, match="same local ledger"):
        DeterministicResearchMap(ledger).update_from_verdicts([_verdict("base")], [], other)
    assert not ledger.query_events(table="scope_verdicts")
    assert not other.query_events(table="scope_verdicts")


@pytest.mark.parametrize("threshold", [-0.1, 1.1, float("nan"), True])
def test_map_rejects_invalid_similarity_threshold(tmp_path: Path, threshold: float) -> None:
    ledger = _ledger(tmp_path)
    with pytest.raises(ValueError, match="crowded_similarity_threshold"):
        DeterministicResearchMap(ledger, crowded_similarity_threshold=threshold)
    assert not ledger.query_events(table="map_cells_history")


def test_scope_verdict_does_not_block_new_measurement_in_same_cell(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    _card(ledger, "original")
    first = _verdict("original")
    second = _verdict("new-measurement", instruments_or_universe=["ETH"], cost_basis="new-cost")
    updater.update_from_verdicts([first], [], ledger)
    assert ledger.query_events(table="map_cells")[0]["label"] == "HAS_REJECTED_SCOPES"
    root = Path(__file__).resolve().parents[2]
    policy = load_mandate_policy(root / "policies/mandates/crypto_evrl_lite_c1.yaml")
    facts = yaml.safe_load((root / policy.cost.factsheet).read_text(encoding="utf-8"))
    card = HypothesisCard.model_validate(
        {
            "card_id": "new-measurement",
            "root_id": "new-measurement",
            "silo": "CR",
            "lane": "L1",
            "map_cell": CELL,
            "entry_mode": "DATA_DRIVEN",
            "representation": CELL["representation"],
            "mechanism_claim": "UNRESOLVED",
            "activation_regime": "ALWAYS_ON",
            "complexity": "low",
            "primary_estimand": {
                "target": "return",
                "horizon": "2h",
                "direction": "positive",
                "null": "zero",
                "metric": "mean",
            },
            "minimal_trade_representation": "Measure a two-hour return with a fixed ETH proxy",
            "falsification": "The estimated return does not exceed zero",
            "auxiliary_predictions": [
                {
                    "observable": "lagged volume",
                    "expected": "flat",
                    "distinguishes_from": "noise",
                    "status": "TESTABLE",
                    "basis": "fixed windows",
                }
            ],
            "competing_explanations": [
                {"id": "noise", "text": "Sampling noise", "kind": "NON_MECHANISM"}
            ],
            "cost_feasibility": {
                "method": "UNCONDITIONAL",
                "basis": {"period": "IS", "capital_base": "NAV", "order_type": "TAKER"},
                "provenance": "UNKNOWN",
            },
            "data_requirements": [{"dataset": "bars_1m", "availability_status": "PIT_VERIFIED"}],
            "budget_estimate": {"compute": 1, "tokens": 100, "search_cells": 1},
        }
    )
    decision = DeterministicTriageEngine(facts, ledger).triage_batch(
        [card], mandate=policy.mandate
    )[0]
    assert decision.next_lifecycle_state is OwnLifecycleState.TRIAGED
    assert not decision.is_exact_duplicate
    register_and_lock_spec(card, mandate=policy.mandate, ledger=ledger)
    updater.update_from_verdicts([second], [], ledger)
    rows = ledger.query_events(table="scope_verdicts")
    assert [(r["hypothesis_version"], json.loads(r["scope_json"])) for r in rows] == [
        ("original:v1", first.evidence_scope),
        ("new-measurement:v1", second.evidence_scope),
    ]
    assert ledger.query_events(table="map_cells")[0]["label"] == "HAS_REJECTED_SCOPES"
    assert len(ledger.query_events(table="map_cells_history")) == 2
    updater.update_from_verdicts([second], [], ledger)
    assert len(ledger.query_events(table="map_cells_history")) == 2


def _stats(route: str, cards: int, survivors: int, concentrated: int = 0) -> dict[str, Any]:
    return {
        "route": route,
        "cards_generated": cards,
        "stage2_survivors": survivors,
        "compute_cost": 100,
        "valid_card_ratio": 0.9,
        "similar_link_ratio": 0.2,
        "mechanism_family_counts": {"MOMENTUM": concentrated},
    }


def test_adaptive_slots_do_not_adjust_below_30_cards_and_keep_random_fixed() -> None:
    allocator = AdaptiveSlotAllocator()
    current = dict(EVRL_LITE_DEFAULT_SLOTS)
    thin = [_stats("R01", 29, 2, 25), _stats("R04", 30, 20, 4), _stats("RANDOM", 30, 30, 30)]
    assert allocator.compute_next_campaign_slots(current, thin, 0.40) == current
    changed = allocator.compute_next_campaign_slots(current, thin, 0.41)
    assert changed == {**current, "R01": 2, "OPEN_DISCOVERY": 2}
    assert current == EVRL_LITE_DEFAULT_SLOTS
    assert sum(changed.values()) == 12 and changed["RANDOM"] == 1


def test_campaign_plan_is_fixed_and_uses_adapted_counts() -> None:
    current = dict(EVRL_LITE_DEFAULT_SLOTS)
    stats = [_stats("R01", 30, 2), _stats("R04", 30, 20)]
    base = AdaptiveSlotAllocator()
    next_slots = base.compute_next_campaign_slots(current, stats, 0.0)
    assert next_slots == {**current, "R01": 2, "R04": 3}
    adapted = AdaptiveSlotAllocator(next_slots)
    request: dict[str, Any] = {
        "campaign_id": "next",
        "cycle_idx": 1,
        "seed": 20,
        "available_map_cells": [],
        "open_contradictions": [],
        "lessons": [],
    }
    assert Counter(row["route"] for row in base.allocate(**request)) == current
    first = adapted.allocate(**request)
    assert Counter(row["route"] for row in first) == next_slots
    next_slots["R04"] = 99
    assert adapted.allocate(**request) == first
    assert [row["slot_idx"] for row in first] == list(range(1, 13))


def test_concentration_donor_at_floor_uses_next_route() -> None:
    current = dict(EVRL_LITE_DEFAULT_SLOTS)
    stats = [_stats("R06", 29, 2, 25), _stats("R04", 29, 2, 12)]
    changed = AdaptiveSlotAllocator().compute_next_campaign_slots(current, stats, 0.5)
    assert changed == {**current, "R04": 1, "OPEN_DISCOVERY": 2}


@pytest.mark.parametrize(
    ("share", "cap", "error"),
    [
        (-0.1, 0.4, "concentration_share"),
        (0.0, 1.1, "concentration_cap"),
        (0.5, 0.4, "mechanism family counts"),
    ],
)
def test_invalid_concentration_inputs_preserve_plan(share: float, cap: float, error: str) -> None:
    current = dict(EVRL_LITE_DEFAULT_SLOTS)
    with pytest.raises(ValueError, match=error):
        AdaptiveSlotAllocator().compute_next_campaign_slots(
            current, [], share, concentration_cap=cap
        )
    assert current == EVRL_LITE_DEFAULT_SLOTS


def test_slot_lookups_reject_foreign_zone(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, ZoneId.ZONE_B)
    with pytest.raises(ZoneAccessDeniedError, match="Zone A ledger"):
        AdaptiveSlotAllocator(ledger=ledger)
    assert not ledger.query_events(table="cycle_plans")


def test_invalid_slot_constructor_plan_never_changes_random() -> None:
    slots = {**EVRL_LITE_DEFAULT_SLOTS, "RANDOM": 2, "R01": 2}
    before = slots.copy()
    with pytest.raises(ValueError, match="RANDOM must have exactly one slot"):
        AdaptiveSlotAllocator(slots)
    assert slots == before


def test_equal_arm_scores_do_not_transfer_a_slot() -> None:
    plan = EVRL_LITE_DEFAULT_SLOTS.copy()
    arms = [_stats("OPEN_DISCOVERY", 30, 3), _stats("R01", 30, 3)]
    assert AdaptiveSlotAllocator().compute_next_campaign_slots(plan, arms, 0.0) == plan


def test_blocked_cells_are_excluded_from_seeded_context() -> None:
    blocked = {"label": "BLOCKED", "pool": "A", "observation_refs": ["blocked"]}
    ready = {"label": "HAS_REJECTED_SCOPES", "pool": "A", "observation_refs": ["ready"]}
    slots = AdaptiveSlotAllocator().allocate(
        campaign_id="dev",
        cycle_idx=1,
        seed=42,
        available_map_cells=[blocked, ready],
        open_contradictions=[],
        lessons=[],
    )
    contexts = [cell for slot in slots for cell in slot["context"]]
    assert ready in contexts
    assert blocked not in contexts


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("cards_generated", 30.5, "cards_generated"),
        ("cards_generated", -1, "cards_generated"),
        ("stage2_survivors", 31, "stage2_survivors"),
        ("stage2_survivors", "3", "stage2_survivors"),
        ("stage2_survivors", 1.5, "stage2_survivors"),
        ("compute_cost", None, "SKIPPED_MISSING_COST"),
        ("compute_cost", float("inf"), "compute_cost"),
        ("compute_cost", 0, "compute_cost"),
        ("compute_cost", -1, "compute_cost"),
        ("valid_card_ratio", 1.1, "valid_card_ratio"),
        ("similar_link_ratio", -0.1, "similar_link_ratio"),
        ("similar_link_ratio", float("nan"), "similar_link_ratio"),
    ],
)
def test_corrupt_eligible_arm_raises_without_changing_plans(
    field: str, value: object, message: str
) -> None:
    current = EVRL_LITE_DEFAULT_SLOTS.copy()
    stats = [dict(_stats("R01", 30, 2), **{field: value}), _stats("R04", 30, 20)]
    before = [row.copy() for row in stats]
    with pytest.raises(AdaptiveSlotInputError, match=message):
        AdaptiveSlotAllocator().compute_next_campaign_slots(current, stats, 0.0)
    assert current == EVRL_LITE_DEFAULT_SLOTS
    assert stats == before


@pytest.mark.parametrize(
    "counts", [["MOMENTUM"], {"MOMENTUM": -1}, {"MOMENTUM": 1.5}, {"MOMENTUM": True}]
)
def test_corrupt_concentration_counts_raise_without_changing_plan(counts: object) -> None:
    current = EVRL_LITE_DEFAULT_SLOTS.copy()
    arm = {**_stats("R01", 29, 2), "mechanism_family_counts": counts}
    with pytest.raises(AdaptiveSlotInputError, match="mechanism_family_counts"):
        AdaptiveSlotAllocator().compute_next_campaign_slots(current, [arm], 0.0)
    assert current == EVRL_LITE_DEFAULT_SLOTS


def test_unknown_eligible_arm_route_raises_without_changing_plan() -> None:
    current = EVRL_LITE_DEFAULT_SLOTS.copy()
    with pytest.raises(AdaptiveSlotInputError, match="eligible arm route 'UNKNOWN'"):
        AdaptiveSlotAllocator().compute_next_campaign_slots(
            current, [_stats("UNKNOWN", 30, 3)], 0.0
        )
    assert current == EVRL_LITE_DEFAULT_SLOTS


@pytest.mark.parametrize(
    ("modifications", "message"),
    [
        ({"RANDOM": 2, "R01": 2}, "RANDOM"),
        ({"R06": 0, "R01": 4}, "positive integer"),
        ({"R01": 4}, "total 12"),
        ({"unknown": 1}, "route set"),
    ],
)
def test_invalid_campaign_slots_are_rejected_without_mutation(
    modifications: dict[str, int],
    message: str,
) -> None:
    current = {**EVRL_LITE_DEFAULT_SLOTS, **modifications}
    before = current.copy()
    with pytest.raises(ValueError, match=message):
        AdaptiveSlotAllocator().compute_next_campaign_slots(current, [], 0.0)
    assert current == before


def test_reopen_auditor_selects_only_refuted_never_inconclusive() -> None:
    auditor = ReopenAuditor()
    rejected = [
        {
            "outcome": "REJECTED_INCONCLUSIVE",
            "hypothesis_version": f"rejected-{i}",
            "audit_score": 9.0,
        }
        for i in range(10)
    ]
    excluded: list[dict[str, Any]] = [
        *rejected,
        {"outcome": "EVIDENCE_GAP"},
        {"outcome": "REFUTED_IN_SCOPE"},
        {"outcome": "REFUTED", "status": "SUSPECT"},
    ]
    refuted = {"outcome": "REFUTED", "hypothesis_version": "eligible", "audit_score": 0.5}
    for seed in range(20):
        assert auditor.select_audit_target(excluded, seed=seed) is None
        assert auditor.select_audit_target([refuted, *excluded], seed=seed) == refuted


def test_reopen_audit_uses_best_card_in_selected_scope_and_honors_amendments() -> None:
    auditor = ReopenAuditor()
    lower = {
        "outcome": "REFUTED",
        "scope": {"symbol": "BTC"},
        "audit_score": 0.1,
        "verdict_id": "a",
        "seq_id": 1,
    }
    higher = {**lower, "audit_score": 0.2, "verdict_id": "b", "seq_id": 2}
    invalid = {**higher, "payload_json": '{"status":"SUSPECT"}', "seq_id": 3}
    assert auditor.select_audit_target([higher, lower], seed=0) == higher
    assert auditor.select_audit_target([invalid, lower, higher], seed=0) == lower


def test_reopen_rejects_conflicting_outcomes_for_the_same_verdict(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    row = {
        "verdict_id": "conflict",
        "hypothesis_version": "base:v1",
        "scope_json": {"zone": "ZONE_A"},
    }
    ledger.insert_record("scope_verdicts", {**row, "outcome": "REJECTED_INCONCLUSIVE"})
    ledger.insert_record("scope_verdicts", {**row, "outcome": "REFUTED"})
    rows = ledger.query_events(table="scope_verdicts")
    assert ReopenAuditor().select_audit_target(rows, seed=1) is None
    assert not DeterministicResearchMap(ledger).is_refuted_scope_reopenable(
        "conflict",
        new_data_months=6,
        cost_changed=False,
        structural_event=False,
        replication_conflict=False,
    )
    assert ledger.query_events(table="scope_verdicts") == rows


def test_numeric_verdict_id_precedes_legacy_sequence_reference(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    row = {"hypothesis_version": "base:v1", "scope_json": {"zone": "ZONE_A"}}
    ledger.insert_record("scope_verdicts", {**row, "verdict_id": "other", "outcome": "REFUTED"})
    ledger.insert_record(
        "scope_verdicts", {**row, "verdict_id": "1", "outcome": "REJECTED_INCONCLUSIVE"}
    )
    assert not DeterministicResearchMap(ledger).is_refuted_scope_reopenable(
        "1",
        new_data_months=6,
        cost_changed=False,
        structural_event=False,
        replication_conflict=False,
    )


@pytest.mark.parametrize("change", ["months", "cost", "structure", "replication"])
def test_scope_reopen_requires_refutation_and_one_material_change(
    tmp_path: Path, change: str
) -> None:
    ledger = _ledger(tmp_path)
    updater = DeterministicResearchMap(ledger)
    updater.update_from_verdicts(
        [
            _verdict("refuted"),
            _verdict("inconclusive", evidence=EvidenceStatus.INCONCLUSIVE),
        ],
        [],
        ledger,
    )
    assert not updater.is_refuted_scope_reopenable(
        "verdict-refuted",
        new_data_months=5,
        cost_changed=False,
        structural_event=False,
        replication_conflict=False,
    )
    assert updater.is_refuted_scope_reopenable(
        "verdict-refuted",
        new_data_months=6 if change == "months" else 0,
        cost_changed=change == "cost",
        structural_event=change == "structure",
        replication_conflict=change == "replication",
    )
    assert not updater.is_refuted_scope_reopenable(
        "verdict-inconclusive",
        new_data_months=6,
        cost_changed=True,
        structural_event=True,
        replication_conflict=True,
    )


def _record_process_verdict(
    ledger: AppendOnlyLedger,
    card: str,
    stage: int,
    *,
    zone: str,
    window: str = "is",
) -> None:
    ledger.insert_record(
        "verdicts",
        {
            "verdict_id": f"{card}-{stage}-{zone}-{window}",
            "run_id": f"run-{card}-{stage}",
            "card_id": card,
            "card_version": 1,
            "campaign_id": "dev",
            "stage": stage,
            "execution_status": "VALID",
            "decision": "ADVANCE",
            "payload_json": {"evidence_scope": {"zone": zone, "data_window": {"window": window}}},
        },
    )


def test_process_stats_excludes_zone_b_and_oos_results(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    for n in range(30):
        _card(ledger, f"card-{n}")
    _record_process_verdict(ledger, "card-0", 2, zone="ZONE_A")
    baseline = ProcessStatsAggregator().compute_stats(ledger, "dev")
    assert len(baseline) == 1
    assert baseline[0]["cards_generated"] == 30
    assert baseline[0]["status"] == "SUFFICIENT"
    assert baseline[0]["stage2_survivors"] == 1
    _record_process_verdict(ledger, "card-1", 2, zone="ZONE_B")
    _record_process_verdict(ledger, "card-2", 4, zone="ZONE_A")
    _record_process_verdict(ledger, "card-3", 5, zone="ZONE_A")
    _record_process_verdict(ledger, "card-4", 2, zone="ZONE_A", window="OOS")
    _record_process_verdict(ledger, "card-5", 3, zone="ZONE_A", window="prospective")
    assert ProcessStatsAggregator().compute_stats(ledger, "dev") == baseline


def test_process_stats_measures_dev_costs_and_flags_underpowered_arms(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "card-0", similar=True)
    for stage, cost, zone in ((2, 3.0, "ZONE_A"), (3, 99.0, "ZONE_B"), (4, 99.0, "ZONE_A")):
        ledger.insert_record(
            "runs",
            {
                "run_id": f"run-{stage}",
                "attempt": 1,
                "spec_hash": "card-0",
                "campaign_id": "dev",
                "card_id": "card-0",
                "card_version": 1,
                "stage": stage,
                "payload_json": {"compute_cost": cost, "tokens": cost * 100, "zone": zone},
            },
        )
    stats = ProcessStatsAggregator().compute_stats(ledger, "dev")[0]
    assert stats["status"] == "INSUFFICIENT"
    assert stats["compute_cost"] == 3.0
    assert stats["tokens"] == 300.0
    assert stats["usd_cost"] is None
    assert stats["similar_link_ratio"] == 1.0
    assert stats["mechanism_family_counts"] == {"MOMENTUM": 1}


@pytest.mark.parametrize("zone", [ZoneId.ZONE_B, ZoneId.ZONE_C])
def test_process_stats_never_uses_non_development_ledgers(tmp_path: Path, zone: ZoneId) -> None:
    ledger = _ledger(tmp_path, zone)
    _card(ledger, "foreign")
    before = ledger.query_events(table="cards")
    with pytest.raises(ZoneAccessDeniedError, match="process statistics require a Zone A ledger"):
        ProcessStatsAggregator().compute_stats(ledger, "dev")
    assert ledger.query_events(table="cards") == before


def _process_stats(ledger: AppendOnlyLedger) -> dict[str, Any]:
    (row,) = ProcessStatsAggregator().compute_stats(ledger, "dev")
    return row


def _stats_run(ledger: AppendOnlyLedger, run: str, *, stage: int = 2, **fields: Any) -> None:
    ledger.insert_record(
        "runs",
        {
            "run_id": run,
            "attempt": 1,
            "card_id": "base",
            "card_version": 1,
            "campaign_id": "dev",
            "stage": stage,
            "spec_hash": "base",
            **fields,
        },
    )


def _stats_verdict(
    ledger: AppendOnlyLedger, verdict: str, *, stage: int = 2, **fields: Any
) -> None:
    ledger.insert_record(
        "verdicts",
        {
            "verdict_id": verdict,
            "card_id": "base",
            "card_version": 1,
            "campaign_id": "dev",
            "stage": stage,
            "execution_status": "VALID",
            "decision": "ADVANCE",
            **fields,
        },
    )


def test_stats_does_not_count_cards_with_incompatible_payload(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base")
    baseline = _process_stats(ledger)
    _card(ledger, "foreign", payload={"zone": "ZONE_B"}, similar=True)
    stats = _process_stats(ledger)
    assert stats["cards_generated"] == 1
    assert stats["similar_link_cards"] == 0
    assert stats == baseline


def test_stats_masks_post_evaluation_lifecycle_before_counting_valid_cards(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base", state="REJECTED")
    _card(ledger, "oos", state="OOS_EVALUATED")
    _card(ledger, "pilot", state="LIVE_PILOT_READY")
    _card(ledger, "invalid", state="INVALID")
    stats = _process_stats(ledger)
    assert stats["cards_generated"] == 4
    assert stats["valid_cards"] == 3
    assert stats["valid_card_ratio"] == 0.75


def test_stats_does_not_apply_oos_triage_event(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base")
    baseline = _process_stats(ledger)
    ledger.append_event(
        LedgerEvent(
            event_id="triage",
            event_type="TRIAGE_BATCH",
            timestamp="2024-01-01T00:00:00Z",
            actor="triage",
            node_id="local",
            campaign_id="dev",
            silo=SiloId.CR,
            spec_hash="triage",
            policy_version="dev",
            visibility="LOCAL",
            idempotency_key="triage",
            payload={
                "window": "OOS",
                "decisions": [{"card_id": "base", "card_version": 1, "triage_class": "READY"}],
            },
        )
    )
    stats = _process_stats(ledger)
    assert stats["triage_passed_cards"] == 0
    assert stats == baseline


@pytest.mark.parametrize("source", ["payload", "run-stage", "run-payload"])
def test_stats_excludes_trials_with_incompatible_provenance(tmp_path: Path, source: str) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base")
    baseline = _process_stats(ledger)
    if source == "run-stage":
        _stats_run(ledger, "oos", stage=4)
    elif source == "run-payload":
        _stats_run(ledger, "oos", payload_json={"window": "OOS"})
    ledger.insert_record(
        "trials",
        {
            "trial_id": "trial",
            "card_id": "base",
            "card_version": 1,
            "campaign_id": "dev",
            "run_id": "oos",
            "N_raw": 1,
            "N_unique": 1,
            "N_hypothesis": 1,
            "payload_json": {"zone": "ZONE_B"} if source == "payload" else {},
        },
    )
    stats = _process_stats(ledger)
    assert (stats["N_raw"], stats["N_unique"], stats["N_hypothesis"]) == (0, 0, 0)
    assert stats == baseline


@pytest.mark.parametrize(
    ("stage", "extra"),
    [
        (4, {}),
        (5, {}),
        (None, {}),
        (2, {"evidence_class": "INDEPENDENT_OOS"}),
        (2, {"evidence_class": "HISTORICAL_PASS"}),
        (2, {"payload_json": {"evidence_scope": {"stage": 4}}}),
        (2, {"payload_json": {"window": {"prospective": True}}}),
        (2, {"payload_json": {"data_window": {"window": "OOS_2025"}}}),
        (2, {"payload_json": {"data_window": {"window": "PROSPECTIVE_COHORT"}}}),
        (2, {"payload_json": {"evidence_scope": {"zone": "ZONE_B"}}}),
    ],
)
def test_stats_excludes_verdict_before_it_can_add_an_implementation_defect(
    tmp_path: Path,
    stage: int | None,
    extra: dict[str, Any],
) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base")
    baseline = _process_stats(ledger)
    _stats_verdict(
        ledger, "excluded", **{"stage": stage, "failure_tags_json": ["IMPL_DEFECT"], **extra}
    )
    stats = _process_stats(ledger)
    assert stats["implementation_defects"] == 0
    assert stats["stage2_evaluated"] == 0
    assert stats == baseline


def test_stats_invalid_advance_counts_as_evaluation_but_never_survival(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base")
    _stats_verdict(ledger, "invalid", execution_status="INVALID")
    stats = _process_stats(ledger)
    assert stats["stage2_evaluated"] == 1
    assert stats["stage2_survivors"] == 0
    assert stats["stage2_pass_rate"] == 0.0


@pytest.mark.parametrize("source", ["request", "query"])
def test_stats_excludes_foreign_eda_requests_and_cells(tmp_path: Path, source: str) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base")
    ledger.insert_record(
        "eda_requests",
        {
            "eda_request_id": "request",
            "question_id": "question",
            "campaign_id": "dev",
            "card_id": "base",
            "card_version": 1,
            "status": "REJECTED",
            "expected_evaluated_cells": 5,
            "payload_json": {"zone": "ZONE_B"} if source == "request" else {},
        },
    )
    ledger.insert_record(
        "eda_queries",
        {
            "eda_query_id": "query",
            "eda_request_id": "request",
            "evaluated_cells": 4,
            "payload_json": {"zone": "ZONE_B"} if source == "query" else {},
        },
    )
    stats = _process_stats(ledger)
    assert stats["eda_requests"] == (source == "query")
    assert stats["eda_denied"] == (source == "query")
    assert stats["eda_expected_cells"] == (5 if source == "query" else 0)
    assert stats["eda_cells"] == 0


def test_stats_excludes_foreign_budget_settlement_cost(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base")
    _stats_run(ledger, "base-run", budget_reservation_id="reservation")
    for zone, cpu in [("ZONE_A", 2), ("ZONE_B", 90)]:
        ledger.insert_record(
            "budget_reservations",
            {
                "reservation_id": "reservation",
                "request_id": "request",
                "campaign_id": "dev",
                "event_type": "SETTLE",
                "status": "SETTLED",
                "cpu_sec": cpu,
                "payload_json": {"zone": zone},
            },
        )
    assert _process_stats(ledger)["compute_cost"] == 2.0


@pytest.mark.parametrize("field", ["compute_cost", "tokens", "usd_cost"])
def test_stats_rejects_negative_measured_cost(tmp_path: Path, field: str) -> None:
    ledger = _ledger(tmp_path)
    _card(ledger, "base")
    _stats_run(ledger, "bad-run", payload_json={field: -0.5})
    before = ledger.query_events(table="runs")
    with pytest.raises(ValueError, match=field):
        _process_stats(ledger)
    assert ledger.query_events(table="runs") == before


@pytest.mark.parametrize(("count", "status"), [(29, "INSUFFICIENT"), (30, "SUFFICIENT")])
def test_stats_arm_boundary_is_thirty_cards(tmp_path: Path, count: int, status: str) -> None:
    ledger = _ledger(tmp_path)
    for n in range(count):
        _card(ledger, f"card-{n}")
    stats = _process_stats(ledger)
    assert stats["cards_generated"] == count
    assert stats["status"] == status
