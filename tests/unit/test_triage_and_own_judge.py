"""T1B_07: Card validator, P0-07 triage, root refinement cap and Stage 0-3 Own judge.

Every ledger here is a real Zone A ``AppendOnlyLedger`` built from ``001_init.sql``;
statistics come from the real T1B_06 functions (no mocks).
"""

from __future__ import annotations

import ast
import dataclasses
import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge
from core.budget import BudgetManager
from core.contracts import (
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    TriageClass,
    VerdictDecision,
    ZoneId,
)
from core.exceptions import PolicyViolationError
from core.schemas import EDARequest, HypothesisCard, ResearchMandate
from evaluation.own_judge import OwnStage0To3Judge, lifecycle_after_verdict, record_verdict
from evaluation.statistics.cost_models import (
    CostFeasibilityResult,
    compute_pessimistic_cost_and_c_star,
)
from evaluation.statistics.mvs import run_mvs_bundle
from evaluation.statistics.nav_accounting import NAVMetrics, compute_nav_metrics
from registry.ledger import AppendOnlyLedger
from research.hypothesis import (
    DeterministicTriageEngine,
    MandatePolicy,
    RefinementLimitExceededError,
    TriageDecision,
    compute_spec_hash,
    load_mandate_policy,
    register_and_lock_spec,
    resolve_mandate_policy,
    validate_hypothesis_card,
)
from research.observation import BoundedEDARunner
from research.observation.cross_eda import ALLOWED_STATISTICS

REPO = Path(__file__).resolve().parents[2]
MANDATE_PATH = REPO / "policies" / "mandates" / "crypto_evrl_lite_c1.yaml"
FACTSHEET_PATH = REPO / "src" / "silos" / "crypto" / "factsheet.yaml"
PRIMARY = "perp:stress/robust_1"
DATASET = "crypto_legacy_campaign_1"
IMPLEMENTATION_FILES = (
    REPO / "src" / "research" / "hypothesis" / "__init__.py",
    REPO / "src" / "research" / "hypothesis" / "card_validator.py",
    REPO / "src" / "research" / "hypothesis" / "triage.py",
    REPO / "src" / "research" / "hypothesis" / "registration.py",
    REPO / "src" / "evaluation" / "own_judge.py",
)


# ----------------------------------------------------------------------------- fixtures
@pytest.fixture
def factsheet() -> dict[str, Any]:
    return dict(yaml.safe_load(FACTSHEET_PATH.read_text(encoding="utf-8")))


@pytest.fixture
def policy() -> MandatePolicy:
    return load_mandate_policy(MANDATE_PATH)


@pytest.fixture
def mandate(policy: MandatePolicy) -> ResearchMandate:
    return policy.mandate


@pytest.fixture
def ledger(tmp_path: Path) -> AppendOnlyLedger:
    instance = AppendOnlyLedger(tmp_path / "zone_a_ledger.sqlite", ZoneId.ZONE_A)
    instance.initialize()
    return instance


@pytest.fixture
def engine(factsheet: dict[str, Any], ledger: AppendOnlyLedger) -> DeterministicTriageEngine:
    return DeterministicTriageEngine(factsheet, ledger)


def _items(gross: float | None, cost: float | None, provenance: str = "MEASURED") -> list[Any]:
    return [
        {
            "name": "gross_expected_pnl",
            "value": gross,
            "unit": "ratio_of_nav_per_month",
            "provenance": provenance,
            "source": "discovery_eda",
            "period": "2020-01/2021-12",
        },
        {
            "name": "cost_execution",
            "value": cost,
            "unit": "ratio_of_nav_per_month",
            "provenance": "MEASURED",
            "source": "factsheet perp:stress/robust_1",
            "period": "2020-01/2021-12",
        },
        {
            "name": "taker_fee",
            "value": 5.0,
            "unit": "bp_one_way",
            "provenance": "MEASURED",
            "source": "factsheet",
        },
    ]


def make_card(card_id: str = "c1", **overrides: Any) -> HypothesisCard:
    payload: dict[str, Any] = {
        "card_id": card_id,
        "version": 1,
        "root_id": f"root_{card_id}",
        "campaign_id": "CR_EVRL_LITE_C1",
        "cycle_id": "cycle_001",
        "slot": "R01",
        "silo": "CR",
        "profiles": ["A1"],
        "entry_mode": "DATA_DRIVEN",
        "lane": "L1",
        "representation": "TargetPositionPolicy",
        "mechanism_claim": "UNRESOLVED",
        "mechanism": {},
        "map_cell": {
            "silo": "CR",
            "mechanism_family": f"family_{card_id}",
            "data_category": "price",
            "horizon_bucket": "4h",
            "representation": "TargetPositionPolicy",
        },
        "primary_estimand": {
            "target": f"next 4h return after signal {card_id}",
            "horizon": "4h",
            "direction": "positive",
            "null": "zero mean net return",
            "metric": "net_sharpe_annualized",
        },
        "minimal_trade_representation": f"long BTCUSDT perp for 4h when signal {card_id} fires",
        "auxiliary_predictions": [
            {
                "observable": "open interest change",
                "expected": "no concentration",
                "distinguishes_from": "CE1",
                "status": "DATA_REQUIRED",
                "basis": "OI history not in the approved dataset",
            }
        ],
        "competing_explanations": [
            {"id": "CE1", "text": "small-sample data-snooping artifact", "kind": "NON_MECHANISM"}
        ],
        "falsification": "net Sharpe CI upper bound below 1.0 on the IS window",
        "cost_feasibility": {
            "method": "UNCONDITIONAL",
            "basis": {
                "period": "2020-01-01/2021-12-31",
                "capital_base": "NAV",
                "leverage": 1.0,
                "order_type": "TAKER",
            },
            "items": _items(0.02, 0.004),
        },
        "data_requirements": [
            {"dataset": DATASET, "fields": ["close"], "availability_status": "PIT_VERIFIED"}
        ],
        "activation_regime": "ALWAYS_ON",
        "complexity": "C0",
        "budget_estimate": {"compute": 10.0, "tokens": 1000, "search_cells": 4},
    }
    payload.update(overrides)
    return HypothesisCard.model_validate(payload)


def carry_card(card_id: str, method: str, gross: float, cost: float) -> HypothesisCard:
    return make_card(
        card_id,
        profiles=["A2"],
        lane="L2",
        representation="MultiLegPolicy",
        cost_feasibility={
            "method": method,
            "basis": {
                "period": "2020-01-01/2021-12-31",
                "capital_base": "NAV",
                "leverage": 1.0,
                "order_type": "CARRY",
            },
            "items": _items(gross, cost),
        },
        primary_estimand={
            "target": "funding carry net of hedge",
            "horizon": "8h",
            "direction": "positive",
            "null": "zero net carry",
            "metric": "net_sharpe_annualized",
        },
    )


def event_card(card_id: str, method: str, gross: float, cost: float) -> HypothesisCard:
    return make_card(
        card_id,
        activation_regime="EVENT_WINDOW",
        cost_feasibility={
            "method": method,
            "basis": {
                "period": "2020-01-01/2021-12-31",
                "capital_base": "NAV",
                "leverage": 1.0,
                "order_type": "TAKER",
            },
            "items": _items(gross, cost),
        },
    )


def by_id(decisions: list[TriageDecision]) -> dict[str, TriageDecision]:
    return {decision.card_id: decision for decision in decisions}


def _triage_events(ledger: AppendOnlyLedger) -> list[dict[str, Any]]:
    rows = ledger.query_events(table="events", filters={"event_type": "TRIAGE_BATCH"})
    return [json.loads(row["payload_json"]) for row in rows]


# ----------------------------------------------------------------------------- statistics
def _nav(returns: np.ndarray[Any, Any], start: str, end: str) -> NAVMetrics:
    nav = np.concatenate([[100.0], 100.0 * np.cumprod(1.0 + returns)])
    return compute_nav_metrics(
        nav, np.zeros_like(nav), periods_per_year=365, period_start=start, period_end=end
    )


@pytest.fixture
def strong_nav() -> NAVMetrics:
    returns = np.random.default_rng(7).normal(0.003, 0.01, 730)
    metrics = _nav(returns, "2022-01-01", "2023-12-31")
    assert metrics.sharpe_annualized is not None and metrics.sharpe_annualized >= 1.0
    assert abs(metrics.max_drawdown) <= 0.25
    assert not metrics.short_sample_warning
    return metrics


@pytest.fixture
def weak_nav() -> NAVMetrics:
    returns = np.random.default_rng(11).normal(0.0, 0.01, 730)
    metrics = _nav(returns, "2022-01-01", "2023-12-31")
    assert metrics.sharpe_annualized is not None and metrics.sharpe_annualized < 1.0
    assert metrics.calmar is None or metrics.calmar < 2.0
    assert not metrics.short_sample_warning
    return metrics


def _cost(factsheet: dict[str, Any], gross_per_bar: float, turnover_per_bar: float) -> Any:
    return compute_pessimistic_cost_and_c_star(
        np.full(730, gross_per_bar),
        np.full(730, turnover_per_bar),
        order_type="TAKER",
        factsheet=factsheet,
        tick_bp=1.0,
    )


def _mvs(
    stage: int,
    cost: CostFeasibilityResult,
    nav: NAVMetrics,
    **extra: Any,
) -> dict[str, Any]:
    bundle = run_mvs_bundle(
        stage=3 if stage == 0 else stage,  # type: ignore[arg-type]
        pit_clock_verified=True,
        next_bar_execution_verified=True,
        cost_result=cost,
        nav_metrics=nav,
        folds=[(date(2022, 1, 1), date(2022, 12, 31)), (date(2023, 1, 1), date(2023, 12, 31))],
    )
    bundle["nav_cost_model"] = PRIMARY
    bundle.update(extra)
    return bundle


def _evaluate(
    card: HypothesisCard,
    mandate: ResearchMandate,
    *,
    stage: int = 3,
    cost: CostFeasibilityResult,
    nav: NAVMetrics,
    mvs: dict[str, Any] | None = None,
    leakage_passed: bool = True,
) -> Any:
    return OwnStage0To3Judge().evaluate(
        card=card,
        stage=stage,
        mvs_result=_mvs(stage, cost, nav) if mvs is None else mvs,
        cost_result=cost,
        nav_metrics=nav,
        leakage_passed=leakage_passed,
        mandate=mandate,
    )


# ============================================================================ 1. validator
def test_card_validator_allows_unresolved_mechanism_but_blocks_missing_falsifier() -> None:
    card = make_card()
    assert card.mechanism_claim == "UNRESOLVED" and card.mechanism == {}
    assert validate_hypothesis_card(card) == (True, [])

    for field in ("falsification", "minimal_trade_representation"):
        broken = card.model_copy(update={field: "   "})
        ok, reasons = validate_hypothesis_card(broken)
        assert not ok
        assert reasons and all(reason.startswith("INVALID_CARD") for reason in reasons)
        assert any(field in reason for reason in reasons)

    mechanism_only = card.model_copy(
        update={
            "competing_explanations": [
                card.competing_explanations[0].model_copy(update={"kind": "MECHANISM"})
            ]
        }
    )
    ok, reasons = validate_hypothesis_card(mechanism_only)
    assert not ok and any("NON_MECHANISM" in reason for reason in reasons)

    specific_short = card.model_copy(
        update={"mechanism_claim": "SPECIFIC", "mechanism": {"actor": ["liquidated longs"]}}
    )
    ok, reasons = validate_hypothesis_card(specific_short)
    assert not ok and any("competing" in reason for reason in reasons)

    specific_empty = make_card(
        "c_specific",
        mechanism_claim="SPECIFIC",
        mechanism={"actor": ["liquidated longs"]},
        competing_explanations=[
            {"id": "CE1", "text": "data artifact", "kind": "NON_MECHANISM"},
            {"id": "CE2", "text": "plain mean reversion", "kind": "MECHANISM"},
        ],
    )
    assert validate_hypothesis_card(specific_empty) == (True, [])
    ok, reasons = validate_hypothesis_card(specific_empty.model_copy(update={"mechanism": {}}))
    assert not ok and any("mechanism" in reason for reason in reasons)

    no_basis = card.model_copy(
        update={"cost_feasibility": card.cost_feasibility.model_copy(update={"basis": {}})}
    )
    ok, reasons = validate_hypothesis_card(no_basis)
    assert not ok and any("cost_feasibility.basis" in reason for reason in reasons)

    no_provenance = card.model_copy(
        update={
            "cost_feasibility": card.cost_feasibility.model_copy(
                update={"items": [], "provenance": None}
            )
        }
    )
    ok, reasons = validate_hypothesis_card(no_provenance)
    assert not ok and any("provenance" in reason for reason in reasons)

    bad_aux = card.model_copy(
        update={
            "auxiliary_predictions": [
                card.auxiliary_predictions[0].model_copy(update={"status": "MAYBE"})
            ]
        }
    )
    ok, reasons = validate_hypothesis_card(bad_aux)
    assert not ok and any("auxiliary_predictions" in reason for reason in reasons)

    no_horizon = card.model_copy(
        update={"primary_estimand": {"target": "x", "direction": "up", "null": "0", "metric": "m"}}
    )
    ok, reasons = validate_hypothesis_card(no_horizon)
    assert not ok and any("primary_estimand" in reason for reason in reasons)


# ============================================================================ 2. triage
def test_triage_5_class_without_score_summing_and_latency_blocked(
    engine: DeterministicTriageEngine, mandate: ResearchMandate, ledger: AppendOnlyLedger
) -> None:
    news_latency = make_card(
        "news",
        primary_estimand={
            "target": "BTC reaction to headline",
            "horizon": "100ms",
            "direction": "positive",
            "null": "zero",
            "metric": "net_sharpe_annualized",
        },
        data_requirements=[
            {
                "dataset": DATASET,
                "fields": ["news_headline_ts"],
                "availability_status": "PIT_VERIFIED",
                "latency_ms": 100,
            }
        ],
    )
    zero_fee = make_card(
        "zerofee",
        cost_feasibility={
            "method": "UNCONDITIONAL",
            "basis": {"period": "2021", "capital_base": "NAV", "order_type": "TAKER"},
            "items": [
                *_items(0.02, 0.004)[:2],
                {
                    "name": "taker_fee",
                    "value": 0.0,
                    "unit": "bp_one_way",
                    "provenance": "ASSUMPTION",
                },
            ],
        },
    )
    maker = make_card(
        "maker",
        cost_feasibility={
            "method": "UNCONDITIONAL",
            "basis": {"period": "2021", "capital_base": "NAV", "order_type": "MAKER"},
            "items": _items(0.02, 0.004),
        },
    )
    missing_data = make_card(
        "nodata",
        data_requirements=[
            {"dataset": DATASET, "fields": ["liquidations"], "availability_status": "MISSING"}
        ],
    )
    cards = [
        make_card("ready"),
        news_latency,
        zero_fee,
        maker,
        missing_data,
        make_card(
            "probe",
            data_requirements=[
                {"dataset": DATASET, "fields": ["funding"], "availability_status": "PARTIAL"}
            ],
        ),
        make_card("replica", novelty_claim={"replication": True, "replicates": "peer:run_9"}),
        # A MEASURED unconditional ratio below 1 on an ALWAYS_ON card is a soft DEFERRED.
        make_card(
            "lowedge",
            cost_feasibility={
                "method": "UNCONDITIONAL",
                "basis": {"period": "2021", "capital_base": "NAV", "order_type": "TAKER"},
                "items": _items(0.001, 0.004),
            },
        ),
    ]
    decisions = by_id(engine.triage_batch(cards, mandate=mandate, m_limit=6, seed=42))

    assert decisions["ready"].triage_class is TriageClass.READY
    assert decisions["ready"].next_lifecycle_state is OwnLifecycleState.TRIAGED
    assert decisions["news"].triage_class is TriageClass.HARD_BLOCK
    assert decisions["news"].next_lifecycle_state is OwnLifecycleState.BLOCKED_EXECUTION
    assert "R-19" in decisions["news"].reason
    for blocked in ("zerofee", "maker"):
        assert decisions[blocked].triage_class is TriageClass.HARD_BLOCK
        assert decisions[blocked].next_lifecycle_state is OwnLifecycleState.BLOCKED_EXECUTION
    assert decisions["nodata"].next_lifecycle_state is OwnLifecycleState.BLOCKED_DATA
    assert decisions["probe"].triage_class is TriageClass.PROBE_REQUIRED
    assert decisions["replica"].triage_class is TriageClass.REPLICATION
    assert decisions["lowedge"].triage_class is TriageClass.DEFERRED
    assert decisions["lowedge"].next_lifecycle_state is OwnLifecycleState.DEFERRED
    assert {d.triage_class for d in decisions.values()} == set(TriageClass)

    # Reviewer self-ratings never change the deterministic class (no point totals).
    rated = {
        card.card_id: {"feasible": True, "score": 2, "novelty": 2, "information_value": 2}
        for card in cards
    }
    again = by_id(engine.triage_batch(cards, mandate=mandate, reviewer_comments=rated, seed=42))
    assert {k: v.triage_class for k, v in again.items()} == {
        k: v.triage_class for k, v in decisions.items()
    }
    source = (REPO / "src" / "research" / "hypothesis" / "triage.py").read_text(encoding="utf-8")
    assert "score" not in source.lower()
    tree = ast.parse(source)
    assert not any(
        isinstance(node, ast.Call) and getattr(node.func, "id", "") == "sum"
        for node in ast.walk(tree)
    )
    assert _triage_events(ledger), "triage decisions must be logged in the ledger"


def test_triage_rejects_invalid_card_and_out_of_mandate_cards(
    engine: DeterministicTriageEngine, mandate: ResearchMandate
) -> None:
    broken = make_card("broken").model_copy(update={"falsification": ""})
    fast = make_card(
        "fast",
        primary_estimand={
            "target": "x",
            "horizon": "5m",
            "direction": "up",
            "null": "0",
            "metric": "net_sharpe_annualized",
        },
    )
    l3 = make_card("arb", lane="L3")
    foreign = make_card(
        "foreign",
        data_requirements=[
            {
                "dataset": "kr_equities_daily",
                "fields": ["close"],
                "availability_status": "AVAILABLE",
            }
        ],
    )
    decisions = by_id(engine.triage_batch([broken, fast, l3, foreign], mandate=mandate))
    assert decisions["broken"].triage_class is TriageClass.HARD_BLOCK
    assert decisions["broken"].next_lifecycle_state is OwnLifecycleState.INVALID
    assert "INVALID_CARD" in decisions["broken"].reason
    for card_id in ("fast", "arb", "foreign"):
        assert decisions[card_id].triage_class is TriageClass.HARD_BLOCK
        assert decisions[card_id].next_lifecycle_state is OwnLifecycleState.BLOCKED_POLICY
    with pytest.raises(ValueError):
        engine.triage_batch([make_card()], mandate=mandate, m_limit=-1)
    with pytest.raises(ValueError):
        engine.triage_batch([make_card("dup"), make_card("dup")], mandate=mandate)


def test_triage_carry_and_event_not_blocked_by_unconditional_cost_to_move(
    engine: DeterministicTriageEngine, mandate: ResearchMandate
) -> None:
    gross_tiny, cost_big = 0.0001, 0.004  # unconditional cost-to-move ratio 0.025
    cards = [
        carry_card("carry_net", "NET_CARRY", 0.01, 0.002),
        carry_card("carry_uncond", "UNCONDITIONAL", gross_tiny, cost_big),
        event_card("event_study", "EVENT_STUDY", 0.03, 0.004),
        event_card("event_uncond", "UNCONDITIONAL", gross_tiny, cost_big),
        make_card(
            "stress_uncond",
            activation_regime="CONDITIONAL_STRESS",
            cost_feasibility={
                "method": "UNCONDITIONAL",
                "basis": {"period": "2021", "capital_base": "NAV", "order_type": "TAKER"},
                "items": _items(gross_tiny, cost_big),
            },
        ),
        make_card(
            "always_on_uncond",
            cost_feasibility={
                "method": "UNCONDITIONAL",
                "basis": {"period": "2021", "capital_base": "NAV", "order_type": "TAKER"},
                "items": _items(gross_tiny, cost_big),
            },
        ),
    ]
    decisions = by_id(engine.triage_batch(cards, mandate=mandate, m_limit=12))
    assert decisions["carry_net"].triage_class is TriageClass.READY
    assert decisions["event_study"].triage_class is TriageClass.READY
    for card_id in ("carry_uncond", "event_uncond", "stress_uncond"):
        decision = decisions[card_id]
        assert decision.triage_class is TriageClass.PROBE_REQUIRED, decision.reason
        assert decision.next_lifecycle_state is OwnLifecycleState.TRIAGED
    # The same unconditional ratio does count for an ALWAYS_ON directional card.
    assert decisions["always_on_uncond"].triage_class is TriageClass.DEFERRED


def test_triage_selection_order_crowded_diversity_and_audits(
    engine: DeterministicTriageEngine, mandate: ResearchMandate, ledger: AppendOnlyLedger
) -> None:
    cheap = make_card("cheap", budget_estimate={"compute": 1.0, "tokens": 10, "search_cells": 1})
    crowded = make_card("crowded")
    plain = make_card("plain")
    same_family = make_card(
        "same_family",
        map_cell={**plain.map_cell, "horizon_bucket": "8h"} if plain.map_cell else None,
        budget_estimate={"compute": 10.0, "tokens": 1000, "search_cells": 4},
    )
    expensive = make_card("expensive", budget_estimate={"compute": 99.0})
    probe = make_card(
        "probe",
        data_requirements=[
            {"dataset": DATASET, "fields": ["oi"], "availability_status": "UNKNOWN"}
        ],
    )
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
    cards = [crowded, plain, same_family, expensive, cheap, probe]
    reviewer = {"cheap": {"feasible": False}, "probe": {"feasible": True}}
    decisions = engine.triage_batch(
        cards, mandate=mandate, reviewer_comments=reviewer, m_limit=2, seed=3
    )
    table = by_id(decisions)
    assert [d.card_id for d in decisions] == [c.card_id for c in cards]
    selected = {k for k, d in table.items() if d.triage_class is TriageClass.READY}
    # cheapest first; then the uncrowded tie wins over the CROWDED card.
    assert {"cheap", "plain"} <= selected
    assert table["crowded"].triage_class in {TriageClass.DEFERRED, TriageClass.READY}
    assert table["expensive"].estimated_validation_cost == 99.0
    assert table["cheap"].is_disagreement_audit_selected
    assert sum(d.is_disagreement_audit_selected for d in decisions) == 1
    audited = [d for d in decisions if d.is_random_audit_selected]
    assert len(audited) == 1
    assert audited[0].card_id in {"crowded", "same_family", "expensive", "probe"}
    assert audited[0].next_lifecycle_state is OwnLifecycleState.TRIAGED

    [payload] = _triage_events(ledger)
    audit = payload["random_audit"]
    assert audit["selected_card_id"] == audited[0].card_id
    assert audit["selection_probability"] == pytest.approx(1.0 / len(audit["pool"]))
    assert len(audit["pool"]) == 4
    assert payload["disagreement_audit"]["card_id"] == "cheap"

    repeat = engine.triage_batch(
        cards, mandate=mandate, reviewer_comments=reviewer, m_limit=2, seed=3
    )
    assert repeat == decisions  # deterministic for a fixed seed
    assert len(_triage_events(ledger)) == 1  # idempotent batch log


def test_triage_diversity_breaks_cost_ties(
    engine: DeterministicTriageEngine, mandate: ResearchMandate
) -> None:
    first = make_card("first")
    twin = make_card("twin", map_cell=first.map_cell)
    other = make_card("other")
    table = by_id(engine.triage_batch([first, twin, other], mandate=mandate, m_limit=2))
    assert table["first"].triage_class is TriageClass.READY
    assert table["other"].triage_class is TriageClass.READY
    assert (
        table["twin"].triage_class is TriageClass.DEFERRED or table["twin"].is_random_audit_selected
    )


def test_exact_duplicate_reuses_registered_spec_but_not_replication(
    engine: DeterministicTriageEngine, mandate: ResearchMandate, ledger: AppendOnlyLedger
) -> None:
    original = make_card("orig")
    spec_hash, _ = register_and_lock_spec(original, mandate=mandate, ledger=ledger)
    assert compute_spec_hash(original) == spec_hash
    regenerated = make_card(
        "regen",
        root_id="root_other",
        map_cell=original.map_cell,
        primary_estimand=original.primary_estimand,
        minimal_trade_representation=original.minimal_trade_representation,
    )
    assert compute_spec_hash(regenerated) == spec_hash
    replica = make_card(
        "replica2",
        root_id="root_rep",
        map_cell=original.map_cell,
        primary_estimand=original.primary_estimand,
        minimal_trade_representation=original.minimal_trade_representation,
        novelty_claim={"replication": True},
    )
    table = by_id(engine.triage_batch([regenerated, replica], mandate=mandate))
    assert table["regen"].is_exact_duplicate
    assert table["regen"].next_lifecycle_state is OwnLifecycleState.EXACT_DUPLICATE
    assert table["regen"].triage_class is TriageClass.DEFERRED
    assert not table["replica2"].is_exact_duplicate
    assert table["replica2"].triage_class is TriageClass.REPLICATION


# ============================================================================ 4. refinement
def test_refinement_cap_blocks_third_attempt_even_with_new_card_version(
    mandate: ResearchMandate, ledger: AppendOnlyLedger
) -> None:
    root = "root_liq"
    v1 = make_card("liq", root_id=root)
    spec_hash, lock_id = register_and_lock_spec(v1, mandate=mandate, ledger=ledger)
    assert spec_hash and lock_id
    assert register_and_lock_spec(v1, mandate=mandate, ledger=ledger) == (spec_hash, lock_id)
    assert ledger.get_card_refinement_count(root, mandate.campaign_id) == 0

    # refinement 1: a regenerated version of the same card
    v2 = make_card("liq", version=2, root_id=root, falsification="tightened falsifier v2")
    register_and_lock_spec(v2, mandate=mandate, ledger=ledger)
    # refinement 2: a fresh card_id on the same root, not flagged by the caller
    sibling = make_card("liq_sibling", root_id=root, falsification="sibling falsifier")
    register_and_lock_spec(sibling, mandate=mandate, ledger=ledger)
    assert ledger.get_card_refinement_count(root, mandate.campaign_id) == 2

    v3 = make_card("liq", version=3, root_id=root, falsification="third attempt")
    with pytest.raises(RefinementLimitExceededError):
        register_and_lock_spec(v3, mandate=mandate, ledger=ledger)
    with pytest.raises(RefinementLimitExceededError):
        register_and_lock_spec(
            make_card("liq_new", root_id=root, falsification="x"),
            mandate=mandate,
            ledger=ledger,
            is_refinement=True,
        )
    assert issubclass(RefinementLimitExceededError, PolicyViolationError)
    rows = ledger.query_events(table="cards", filters={"root_id": root})
    assert [(r["card_id"], r["version"], r["is_refinement"]) for r in rows] == [
        ("liq", 1, 0),
        ("liq", 2, 1),
        ("liq_sibling", 1, 1),
    ]
    assert all(r["lifecycle_state"] == "REGISTERED" for r in rows)
    locks = ledger.query_events(table="events", filters={"event_type": "SPEC_LOCKED"})
    assert len(locks) == 3
    lock_payload = json.loads(locks[0]["payload_json"])
    assert lock_payload["lock_id"] == lock_id
    assert lock_payload["thresholds"]["min_net_calmar"] == 2.0
    assert lock_payload["cost_model"] == PRIMARY

    # another root is unaffected
    register_and_lock_spec(make_card("fresh"), mandate=mandate, ledger=ledger)


def test_registration_rejects_invalid_and_foreign_cards(
    mandate: ResearchMandate, ledger: AppendOnlyLedger
) -> None:
    with pytest.raises(PolicyViolationError):
        register_and_lock_spec(
            make_card("bad").model_copy(update={"falsification": ""}),
            mandate=mandate,
            ledger=ledger,
        )
    with pytest.raises(PolicyViolationError):
        register_and_lock_spec(
            make_card("other", campaign_id="OTHER"), mandate=mandate, ledger=ledger
        )
    with pytest.raises(PolicyViolationError):
        register_and_lock_spec(make_card("wq", silo="WQ"), mandate=mandate, ledger=ledger)
    assert ledger.query_events(table="cards") == []


def test_mandate_policy_is_preregistered_and_excludes_oos(
    policy: MandatePolicy, tmp_path: Path
) -> None:
    assert policy.mandate.silo.value == "CR"
    assert policy.lanes == ["L1", "L2"]
    assert policy.cost.stage_3_primary_cost_model == PRIMARY
    assert policy.thresholds.min_net_calmar == 2.0
    assert policy.thresholds.min_net_sharpe == 1.0
    assert policy.thresholds.max_drawdown_abs == 0.25
    assert policy.budgets.max_refinements_per_root == 2
    assert policy.budgets.max_eda_per_question == 3
    assert policy.budgets.batch_k == 12
    assert policy.budgets.ready_execute_m == 6
    windows = {w["window"]: (w["start_utc"], w["end_utc"]) for w in policy.mandate.allowed_windows}
    assert windows == {
        "discovery": ("2020-01-01T00:00:00Z", "2021-12-31T23:59:59.999Z"),
        "is": ("2022-01-01T00:00:00Z", "2024-12-31T23:59:59.999Z"),
    }
    raw = yaml.safe_load(MANDATE_PATH.read_text(encoding="utf-8"))
    raw["mandate"]["allowed_windows"].append(
        {"window": "oos", "start_utc": "2025-01-01T00:00:00Z", "end_utc": "2025-06-30T00:00:00Z"}
    )
    leaked = tmp_path / "leaked.yaml"
    leaked.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(PolicyViolationError):
        load_mandate_policy(leaked)


def test_mandate_authorizes_cross_eda_statistics_and_bridge_datasets(
    policy: MandatePolicy,
) -> None:
    resolved = resolve_mandate_policy(policy.mandate)
    stage_bundles = {
        "mvs_bundle",
        "pessimistic_cost_and_c_star",
        "nav_metrics",
        "same_spec_placebo",
        "hac",
        "feature_ablation",
    }
    bridge_datasets = {
        "crypto_legacy_campaign_1",
        "bars_1m",
        "funding",
        "bars_1m@perp",
        "funding@perp",
        "open_interest",
        "mark_price",
    }
    for candidate in (policy, resolved):
        statistics = set(candidate.mandate.allowed_statistics)
        assert set(ALLOWED_STATISTICS) <= statistics
        assert stage_bundles <= statistics
        assert bridge_datasets <= set(candidate.mandate.allowed_dataset_ids)
        assert candidate.cost.stage_3_primary_cost_model == "perp:stress/robust_1"
        assert candidate.thresholds.min_net_calmar == 2.0
        assert candidate.thresholds.min_net_sharpe == 1.0
        assert candidate.thresholds.max_drawdown_abs == 0.25
        assert candidate.oos.allowed_in_zone_a is False


# --------------------------------------- unmodified mandate through the real EDA runner
_EDA_CLOCK = {
    "event_ms": 1609459200000,
    "available_ms": 1609459260000,
    "decision_ms": 1609459260000,
    "execution_ms": 1609459320000,
}


def _eda_runner(tmp_path: Path, ledger: AppendOnlyLedger) -> BoundedEDARunner:
    budget = BudgetManager(
        tmp_path / "budget.sqlite", REPO / "policies" / "budget_defaults.yaml", ledger
    )
    # validate_request never touches market data; the bridge only needs to exist.
    bridge = CryptoLegacyDataBridge(tmp_path / "legacy", data_root=tmp_path / "market")
    return BoundedEDARunner(bridge, budget, ledger)


def _eda_request(
    statistic: str,
    *,
    tag: str,
    datasets: list[str] | None = None,
    window: dict[str, Any] | None = None,
) -> EDARequest:
    interaction = statistic == "cond_2x2_contrast"
    return EDARequest(
        eda_request_id=f"req-{tag}",
        question_id=f"q-{tag}",
        research_question="Does volume relate to the next close?",
        dataset_ids=datasets if datasets is not None else ["bars_1m"],
        window=window
        or {
            "zone_label": "DISCOVERY",
            "start": "2021-01-01T00:00:00Z",
            "end": "2021-01-02T00:00:00Z",
        },
        time_alignment=dict(_EDA_CLOCK),
        operation="scan_response",
        variables=["volume", "open", "close"] if interaction else ["volume", "close"],
        conditions=["volume > 0", "open > 0"] if interaction else [],
        statistic=statistic,
        expected_direction="positive",
        competing_result="zero",
        expected_evaluated_cells=1,
        information_value="Select a question",
    )


def _resolved_mandate() -> ResearchMandate:
    # No in-memory patching: the pre-registered file is used exactly as written.
    return resolve_mandate_policy(load_mandate_policy(MANDATE_PATH).mandate).mandate


def test_unmodified_mandate_accepts_every_cross_eda_statistic_via_runner(
    tmp_path: Path, ledger: AppendOnlyLedger
) -> None:
    runner = _eda_runner(tmp_path, ledger)
    mandate = _resolved_mandate()
    assert len(ALLOWED_STATISTICS) == 8
    windows = (
        {"zone_label": "DISCOVERY", "start": "2021-01-01T00:00:00Z", "end": "2021-01-02T00:00:00Z"},
        {
            "zone_label": "ADAPTIVE_DEV",
            "start": "2022-01-01T00:00:00Z",
            "end": "2022-01-02T00:00:00Z",
        },
    )
    for statistic in sorted(ALLOWED_STATISTICS):
        for index, window in enumerate(windows):
            req = _eda_request(statistic, tag=f"{statistic}-{index}", window=window)
            assert runner.validate_request(req, mandate=mandate, current_question_attempts=0) == (
                True,
                "",
            ), (statistic, window["zone_label"])
    # Accepted preflights are not logged as rejections.
    assert ledger.query_events(table="eda_requests") == []


def test_unmodified_mandate_runner_fails_closed_on_negative_controls(
    tmp_path: Path, ledger: AppendOnlyLedger
) -> None:
    runner = _eda_runner(tmp_path, ledger)
    mandate = _resolved_mandate()
    oos_window = {
        "zone_label": "ADAPTIVE_DEV",
        "start": "2024-12-31T00:00:00Z",
        "end": "2025-01-01T00:00:00Z",
    }
    cases: list[tuple[EDARequest, int, str]] = [
        (_eda_request("hac", tag="hac"), 0, "outside the allowlist"),
        (_eda_request("mean_return", tag="ds", datasets=["bars_5m"]), 0, "dataset is outside"),
        (_eda_request("mean_return", tag="oos", window=oos_window), 0, "cutoff"),
        (_eda_request("mean_return", tag="cap"), 3, "attempt limit reached"),
    ]
    reasons = set()
    for req, attempts, expected in cases:
        ok, reason = runner.validate_request(
            req, mandate=mandate, current_question_attempts=attempts
        )
        assert ok is False
        assert expected in reason, (req.eda_request_id, reason)
        reasons.add(reason)
    assert len(reasons) == 4
    # Every rejected preflight is audited in the ledger.
    assert len(ledger.query_events(table="eda_requests")) == 4
    # The same request is accepted once the defect is removed: rejections are not spurious.
    assert runner.validate_request(
        _eda_request("mean_return", tag="ok"), mandate=mandate, current_question_attempts=2
    ) == (True, "")


# ============================================================================ 5. own judge
def test_own_judge_distinguishes_inconclusive_reject_from_refuted(
    factsheet: dict[str, Any],
    mandate: ResearchMandate,
    ledger: AppendOnlyLedger,
    strong_nav: NAVMetrics,
    weak_nav: NAVMetrics,
) -> None:
    card = make_card("judge")
    feasible = _cost(factsheet, 0.002, 0.1)
    assert feasible.method == PRIMARY and feasible.feasible_under_pessimistic is True

    passed = _evaluate(card, mandate, cost=feasible, nav=strong_nav)
    assert (passed.execution_status, passed.evidence_status, passed.decision) == (
        ExecutionStatus.VALID,
        EvidenceStatus.SUPPORTED_IN_SCOPE,
        VerdictDecision.ADVANCE,
    )
    assert lifecycle_after_verdict(passed, stage=3) is OwnLifecycleState.IS_EVALUATED

    unmet = _evaluate(card, mandate, cost=feasible, nav=weak_nav)
    assert (unmet.execution_status, unmet.evidence_status, unmet.decision) == (
        ExecutionStatus.VALID,
        EvidenceStatus.INCONCLUSIVE,
        VerdictDecision.REJECT,
    )
    assert "ECONOMIC_THRESHOLD_NOT_MET" in unmet.failure_tags
    assert unmet.refutation_ci_upper is None

    refutation = {
        "metric": "net_sharpe_annualized",
        "ci_upper": 0.4,
        "confidence_level": 0.95,
        "evidence_ref": "bootstrap:judge:is_2022_2023",
    }
    refuted = _evaluate(
        card,
        mandate,
        cost=feasible,
        nav=weak_nav,
        mvs=_mvs(3, feasible, weak_nav, refutation=refutation),
    )
    assert (refuted.execution_status, refuted.evidence_status, refuted.decision) == (
        ExecutionStatus.VALID,
        EvidenceStatus.REFUTED_IN_SCOPE,
        VerdictDecision.REJECT,
    )
    assert refuted.refutation_ci_upper == 0.4
    assert refuted.refutation_evidence_ref == "bootstrap:judge:is_2022_2023"

    # A CI that still reaches the minimum effect is not a refutation.
    wide = _evaluate(
        card,
        mandate,
        cost=feasible,
        nav=weak_nav,
        mvs=_mvs(3, feasible, weak_nav, refutation={**refutation, "ci_upper": 1.6}),
    )
    assert wide.evidence_status is EvidenceStatus.INCONCLUSIVE

    short = _nav(np.random.default_rng(5).normal(0.003, 0.005, 20), "2022-01-01", "2022-01-21")
    assert short.short_sample_warning
    thin = _evaluate(
        card,
        mandate,
        cost=feasible,
        nav=short,
        mvs=_mvs(3, feasible, short, refutation=refutation),
    )
    assert (thin.evidence_status, thin.decision) == (
        EvidenceStatus.INCONCLUSIVE,
        VerdictDecision.REJECT,
    )
    assert "INSUFFICIENT_EVIDENCE" in thin.failure_tags

    # Missing / blocked / non-pessimistic cost can never pass Stage 3.
    maker = compute_pessimistic_cost_and_c_star(
        np.full(730, 0.002), np.full(730, 0.1), order_type="MAKER", factsheet=factsheet, tick_bp=1.0
    )
    assert maker.blocked_reason == "BLOCKED_CAPABILITY"
    for broken_cost in (
        maker,
        dataclasses.replace(feasible, method="perp:base/base"),
        dataclasses.replace(feasible, feasible_under_pessimistic=None),
    ):
        verdict = _evaluate(
            card, mandate, cost=broken_cost, nav=strong_nav, mvs=_mvs(3, broken_cost, strong_nav)
        )
        assert verdict.decision is not VerdictDecision.ADVANCE
        assert verdict.execution_status is ExecutionStatus.INVALID
        assert "COST" in verdict.failure_tags

    # The 0% fee reference column never flips a pessimistic failure into a pass.
    zero_fee_only = _cost(factsheet, 5e-5, 0.5)
    assert zero_fee_only.feasible_under_pessimistic is False
    assert zero_fee_only.zero_fee_info_ratio is not None
    assert zero_fee_only.expected_gross_pnl_ratio is not None
    assert zero_fee_only.zero_fee_info_ratio < zero_fee_only.expected_gross_pnl_ratio
    flipped = _evaluate(card, mandate, cost=zero_fee_only, nav=strong_nav)
    assert (flipped.evidence_status, flipped.decision) == (
        EvidenceStatus.INCONCLUSIVE,
        VerdictDecision.REJECT,
    )
    assert "ECONOMIC_THRESHOLD_NOT_MET" in flipped.failure_tags
    zero_fee_nav = _evaluate(
        card,
        mandate,
        cost=feasible,
        nav=strong_nav,
        mvs=_mvs(3, feasible, strong_nav, nav_cost_model="perp:base/base"),
    )
    assert zero_fee_nav.execution_status is ExecutionStatus.INVALID

    stored = [passed, unmet, refuted, thin, flipped, zero_fee_nav]
    for verdict in stored:
        record_verdict(ledger, verdict, card=card, stage=3)
        record_verdict(ledger, verdict, card=card, stage=3)  # idempotent retry
    rows = ledger.query_events(table="verdicts")
    assert [r["verdict_id"] for r in rows] == [v.verdict_id for v in stored]
    assert rows[1]["evidence_status"] == "INCONCLUSIVE" and rows[1]["decision"] == "REJECT"
    assert rows[2]["evidence_status"] == "REFUTED_IN_SCOPE"
    assert rows[2]["refutation_ci_upper"] == 0.4
    assert rows[0]["card_id"] == "judge" and rows[0]["stage"] == 3


def test_own_judge_invalid_inputs_and_early_stages(
    factsheet: dict[str, Any],
    mandate: ResearchMandate,
    ledger: AppendOnlyLedger,
    strong_nav: NAVMetrics,
) -> None:
    card = make_card("early")
    cost = _cost(factsheet, 0.002, 0.1)

    leaked = _evaluate(card, mandate, cost=cost, nav=strong_nav, leakage_passed=False)
    assert leaked.execution_status is ExecutionStatus.INVALID
    assert leaked.evidence_status is None and leaked.decision is None
    assert "LEAKAGE" in leaked.failure_tags
    assert lifecycle_after_verdict(leaked, stage=3) is OwnLifecycleState.INVALID

    fields = dataclasses.asdict(strong_nav)
    for bad_nav in (
        NAVMetrics(**{**fields, "sharpe_annualized": float("nan")}),
        NAVMetrics(**{**fields, "max_drawdown": float("inf")}),
        NAVMetrics(**{**fields, "calmar": True}),
    ):
        verdict = _evaluate(card, mandate, cost=cost, nav=bad_nav, mvs=_mvs(3, cost, strong_nav))
        assert verdict.execution_status is ExecutionStatus.INVALID
        assert "ACCOUNTING" in verdict.failure_tags
    bad_cost = dataclasses.replace(cost, pessimistic_cost_ratio=float("nan"))
    verdict = _evaluate(card, mandate, cost=bad_cost, nav=strong_nav, mvs=_mvs(3, cost, strong_nav))
    assert verdict.execution_status is ExecutionStatus.INVALID

    unverified_clock = run_mvs_bundle(
        stage=3, pit_clock_verified=None, next_bar_execution_verified=True, cost_result=cost
    )
    verdict = _evaluate(card, mandate, cost=cost, nav=strong_nav, mvs=unverified_clock)
    assert verdict.execution_status is ExecutionStatus.INVALID and "CLOCK" in verdict.failure_tags

    for stage in (0, 1, 2):
        early = _evaluate(card, mandate, stage=stage, cost=cost, nav=strong_nav)
        assert (early.execution_status, early.evidence_status, early.decision) == (
            ExecutionStatus.VALID,
            EvidenceStatus.SUPPORTED_IN_SCOPE,
            VerdictDecision.ADVANCE,
        )
        assert lifecycle_after_verdict(early, stage=stage) is OwnLifecycleState.IMPLEMENTED
        record_verdict(ledger, early, card=card, stage=stage)
    # A weak Stage 1 signal is not judged on Stage 3 economics.
    stage1 = _evaluate(card, mandate, stage=1, cost=_cost(factsheet, 5e-5, 0.5), nav=strong_nav)
    assert stage1.decision is VerdictDecision.ADVANCE

    maker = compute_pessimistic_cost_and_c_star(
        np.full(730, 0.002), np.full(730, 0.1), order_type="MAKER", factsheet=factsheet, tick_bp=1.0
    )
    blocked = _evaluate(card, mandate, stage=0, cost=maker, nav=strong_nav)
    assert blocked.execution_status is ExecutionStatus.BLOCKED
    assert blocked.decision is VerdictDecision.DEFER
    assert lifecycle_after_verdict(blocked, stage=0) is OwnLifecycleState.BLOCKED_CAPABILITY
    record_verdict(ledger, blocked, card=card, stage=0)

    oos_nav = dataclasses.replace(strong_nav, period_end="2025-03-31")
    with pytest.raises(PolicyViolationError):
        _evaluate(card, mandate, cost=cost, nav=oos_nav, mvs=_mvs(3, cost, strong_nav))
    with pytest.raises(ValueError):
        _evaluate(card, mandate, stage=4, cost=cost, nav=strong_nav, mvs=_mvs(3, cost, strong_nav))
    with pytest.raises(PolicyViolationError):
        _evaluate(make_card("wq", silo="WQ"), mandate, cost=cost, nav=strong_nav)


# ============================================================================ 6. UD-01
def test_deferred_and_rejected_create_no_preservation_queue(
    factsheet: dict[str, Any],
    engine: DeterministicTriageEngine,
    mandate: ResearchMandate,
    ledger: AppendOnlyLedger,
    weak_nav: NAVMetrics,
) -> None:
    def snapshot(path: Path) -> dict[str, int]:
        uri = f"{path.as_uri()}?mode=ro"
        with sqlite3.connect(uri, uri=True) as conn:
            names = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%'"
                )
            ]
            return {
                name: int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
                for name in names
            }

    before = snapshot(ledger.db_path)
    cards = [make_card(f"k{i}") for i in range(4)]
    decisions = engine.triage_batch(cards, mandate=mandate, m_limit=1, seed=1)
    deferred = [d for d in decisions if d.triage_class is TriageClass.DEFERRED]
    assert deferred, "overflow READY cards must be DEFERRED"
    assert all(d.next_lifecycle_state is OwnLifecycleState.DEFERRED for d in deferred)

    card = make_card("rejected")
    cost = _cost(factsheet, 0.002, 0.1)
    rejected = _evaluate(card, mandate, cost=cost, nav=weak_nav)
    assert rejected.decision is VerdictDecision.REJECT
    assert lifecycle_after_verdict(rejected, stage=3) is OwnLifecycleState.REJECTED
    record_verdict(ledger, rejected, card=card, stage=3)

    after = snapshot(ledger.db_path)
    assert set(after) == set(before), "no new tables (no preservation queue)"
    changed = {name for name in after if after[name] != before[name]}
    assert changed == {"events", "verdicts", "record_idempotency"}
    assert after["events"] - before["events"] == 1  # one TRIAGE_BATCH record only
    assert after["verdicts"] - before["verdicts"] == 1
    for name in after:
        lowered = name.lower()
        assert not any(token in lowered for token in ("queue", "pool", "dormant", "reactiv"))

    [payload] = _triage_events(ledger)
    logged = {d["card_id"]: d for d in payload["decisions"]}
    for decision in deferred:
        assert logged[decision.card_id]["next_lifecycle_state"] == "DEFERRED"
        assert logged[decision.card_id]["reason"]

    forbidden = ("SIGNAL_POOL", "DORMANT_UNLOVED", "PILOT_ELIGIBLE", "NEAR_MISS", "requeue")
    for path in IMPLEMENTATION_FILES:
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token.lower() not in text.lower(), f"{token} in {path.name}"
    for module in (DeterministicTriageEngine, OwnStage0To3Judge):
        public = {name.lower() for name in dir(module) if not name.startswith("_")}
        assert not any("queue" in name or "reactivat" in name for name in public)


# ============================================================================ 7. attempt 2 regressions
@pytest.mark.parametrize("claim", ["UNRESOLVED", "SPECIFIC"])
def test_card_validator_rejects_empty_auxiliary_predictions(claim: str) -> None:
    """MAJOR-1: every Card must declare at least one auxiliary prediction with a status."""
    overrides: dict[str, Any] = {"auxiliary_predictions": []}
    if claim == "SPECIFIC":
        overrides.update(
            mechanism_claim="SPECIFIC",
            mechanism={"actor": ["liquidated longs"]},
            competing_explanations=[
                {"id": "CE1", "text": "data artifact", "kind": "NON_MECHANISM"},
                {"id": "CE2", "text": "plain mean reversion", "kind": "MECHANISM"},
            ],
        )
    built = make_card(f"aux_{claim.lower()}", **overrides)
    copied = make_card(f"aux_copy_{claim.lower()}").model_copy(
        update={k: v for k, v in overrides.items() if k == "auxiliary_predictions"}
    )
    for card in (built, copied):
        assert card.auxiliary_predictions == []
        ok, reasons = validate_hypothesis_card(card)
        assert not ok
        assert any(reason.startswith("INVALID_CARD:AUXILIARY_STATUS") for reason in reasons)


def _calmar_only_nav(strong_nav: NAVMetrics) -> NAVMetrics:
    return dataclasses.replace(strong_nav, calmar=2.0, sharpe_annualized=0.7, max_drawdown=-0.25)


def test_stage3_calmar_advance_does_not_carry_refutation_fields(
    factsheet: dict[str, Any],
    mandate: ResearchMandate,
    ledger: AppendOnlyLedger,
    strong_nav: NAVMetrics,
) -> None:
    """MAJOR-3: a SUPPORTED_IN_SCOPE + ADVANCE verdict never carries refutation proof fields."""
    card = make_card("calmar")
    cost = _cost(factsheet, 0.002, 0.1)
    nav = _calmar_only_nav(strong_nav)
    refutation = {
        "metric": "net_sharpe_annualized",
        "ci_upper": 0.6,
        "confidence_level": 0.95,
        "evidence_ref": "boot:1",
    }
    verdict = _evaluate(
        card, mandate, cost=cost, nav=nav, mvs=_mvs(3, cost, nav, refutation=refutation)
    )
    assert (verdict.execution_status, verdict.evidence_status, verdict.decision) == (
        ExecutionStatus.VALID,
        EvidenceStatus.SUPPORTED_IN_SCOPE,
        VerdictDecision.ADVANCE,
    )
    assert verdict.refutation_ci_upper is None
    assert verdict.refutation_evidence_ref is None
    assert verdict.uncertainty["refutation"]["ci_upper"] == 0.6
    assert verdict.uncertainty["refutation"]["evidence_ref"] == "boot:1"
    record_verdict(ledger, verdict, card=card, stage=3)
    [row] = ledger.query_events(table="verdicts")
    assert row["refutation_ci_upper"] is None and row["refutation_evidence_ref"] is None


def test_record_verdict_enforces_zone_and_card_lineage(
    tmp_path: Path,
    factsheet: dict[str, Any],
    mandate: ResearchMandate,
    ledger: AppendOnlyLedger,
    strong_nav: NAVMetrics,
) -> None:
    """MAJOR-2: verdicts carry no zone column, so record_verdict enforces zone and lineage."""
    card = make_card("lineage")
    verdict = _evaluate(card, mandate, cost=_cost(factsheet, 0.002, 0.1), nav=strong_nav)
    assert verdict.evidence_scope["zone"] == ZoneId.ZONE_A.value

    zone_b = AppendOnlyLedger(tmp_path / "zone_b_ledger.sqlite", ZoneId.ZONE_B)
    zone_b.initialize()
    with pytest.raises(PolicyViolationError):
        record_verdict(zone_b, verdict, card=card, stage=3)
    assert zone_b.query_events(table="verdicts") == []

    no_zone = verdict.model_copy(
        update={"evidence_scope": {k: v for k, v in verdict.evidence_scope.items() if k != "zone"}}
    )
    with pytest.raises(PolicyViolationError):
        record_verdict(ledger, no_zone, card=card, stage=3)

    with pytest.raises(TypeError):
        record_verdict(object(), verdict, card=card, stage=3)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        record_verdict(ledger, verdict, card=card.model_copy(update={"version": 2}), stage=3)
    with pytest.raises(ValueError):
        record_verdict(
            ledger, verdict, card=card.model_copy(update={"root_id": "root_other"}), stage=3
        )
    assert ledger.query_events(table="verdicts") == []

    record_verdict(ledger, verdict, card=card, stage=3)
    [row] = ledger.query_events(table="verdicts")
    assert (row["card_version"], row["root_id"]) == (card.version, card.root_id)


def test_own_judge_rejects_inverted_nav_period(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics
) -> None:
    """MINOR-1: period_end before period_start is an accounting error."""
    cost = _cost(factsheet, 0.002, 0.1)
    inverted = dataclasses.replace(strong_nav, period_start="2024-06-01", period_end="2022-01-01")
    verdict = _evaluate(make_card("inverted"), mandate, cost=cost, nav=inverted)
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert "ACCOUNTING" in verdict.failure_tags
    assert any("precedes" in detail for detail in verdict.uncertainty["invalid_details"])


@pytest.mark.parametrize("stage", [0, 3])
@pytest.mark.parametrize("blank", ["", "   "])
def test_own_judge_blank_blocked_reason_is_invalid_and_recordable(
    stage: int,
    blank: str,
    factsheet: dict[str, Any],
    mandate: ResearchMandate,
    ledger: AppendOnlyLedger,
    strong_nav: NAVMetrics,
) -> None:
    """MINOR-2: a blank blocked_reason never becomes a blank failure tag."""
    card = make_card("blank_block")
    cost = dataclasses.replace(_cost(factsheet, 0.002, 0.1), blocked_reason=blank)
    verdict = _evaluate(card, mandate, stage=stage, cost=cost, nav=strong_nav)
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert "ACCOUNTING" in verdict.failure_tags
    assert all(isinstance(tag, str) and tag.strip() for tag in verdict.failure_tags)
    record_verdict(ledger, verdict, card=card, stage=stage)
    assert len(ledger.query_events(table="verdicts")) == 1


def test_triage_logs_batch_with_non_finite_floats_in_cards(
    factsheet: dict[str, Any],
    engine: DeterministicTriageEngine,
    mandate: ResearchMandate,
    ledger: AppendOnlyLedger,
) -> None:
    """MINOR-3: NaN/Inf inside a malformed Card never aborts TRIAGE_BATCH logging."""
    nan_invalid = make_card("nan_invalid").model_copy(
        update={"falsification": "", "budget_estimate": {"compute": float("nan")}}
    )
    inf_invalid = make_card("inf_invalid").model_copy(
        update={"falsification": "", "budget_estimate": {"compute": float("-inf")}}
    )
    good = make_card("good")
    decisions = by_id(engine.triage_batch([nan_invalid, inf_invalid, good], mandate=mandate))
    for card_id in ("nan_invalid", "inf_invalid"):
        assert decisions[card_id].triage_class is TriageClass.HARD_BLOCK
        assert decisions[card_id].next_lifecycle_state is OwnLifecycleState.INVALID
    assert decisions["good"].triage_class is TriageClass.READY
    [payload] = _triage_events(ledger)
    assert {d["card_id"] for d in payload["decisions"]} == {"nan_invalid", "inf_invalid", "good"}

    # The batch hash still distinguishes NaN from +/-Inf and is deterministic.
    other = AppendOnlyLedger(ledger.db_path.parent / "other_zone_a.sqlite", ZoneId.ZONE_A)
    other.initialize()
    swapped = make_card("nan_invalid").model_copy(
        update={"falsification": "", "budget_estimate": {"compute": float("inf")}}
    )
    DeterministicTriageEngine(factsheet, other).triage_batch(
        [swapped, inf_invalid, good], mandate=mandate
    )
    [other_payload] = _triage_events(other)
    assert other_payload["batch_hash"] != payload["batch_hash"]


def test_the_checks_against_luck_leave_a_poor_result_an_economic_rejection(
    factsheet: dict[str, Any],
    mandate: ResearchMandate,
    strong_nav: NAVMetrics,
    weak_nav: NAVMetrics,
) -> None:
    cost = _cost(factsheet, 0.002, 0.1)

    def tags(nav: NAVMetrics, **required: str) -> list[str]:
        mvs = _mvs(3, cost, nav, required_checks=required)
        verdict = _evaluate(make_card(), mandate, cost=cost, nav=nav, mvs=mvs)
        assert verdict.decision is VerdictDecision.REJECT
        assert verdict.evidence_status is EvidenceStatus.INCONCLUSIVE
        return list(verdict.failure_tags)

    luck = {"selection_bias": "INCONCLUSIVE", "date_cluster_ic": "FAIL"}
    assert "INSUFFICIENT_EVIDENCE" not in tags(weak_nav, **luck)
    assert "ECONOMIC_THRESHOLD_NOT_MET" in tags(weak_nav, **luck)
    # A good result has to answer them, and an unmeasured ranking always counts as missing.
    for name, status in luck.items():
        assert "INSUFFICIENT_EVIDENCE" in tags(strong_nav, **{name: status})
    assert "INSUFFICIENT_EVIDENCE" in tags(weak_nav, date_cluster_ic="INCONCLUSIVE")
    assert "INSUFFICIENT_EVIDENCE" in tags(weak_nav, hac="FAIL")
