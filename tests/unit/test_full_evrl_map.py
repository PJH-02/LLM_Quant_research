from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml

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
from research.cycle.adaptive_slots import AdaptiveSlotAllocator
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
) -> None:
    ledger.insert_record(
        "cards",
        {
            "card_id": card,
            "version": 1,
            "root_id": card,
            "spec_hash": card,
            "campaign_id": "dev",
            "cycle_id": f"dev:{cycle}",
            "silo": "CR",
            "representation": CELL["representation"],
            "parents_json": list(parents),
            "lifecycle_state": state,
            "route": "R01",
            "operator": "filter",
            "model_manifest": "model",
            "skill_version": "v1",
            "context_mode": "FRESH",
            "payload_json": {"card": {"map_cell": CELL}, "similar_link": similar},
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
    _card(ledger, "base")
    _card(ledger, "derived", parents=("base:v1",))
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
    assert ProcessStatsAggregator().compute_stats(ledger, "dev") == []
