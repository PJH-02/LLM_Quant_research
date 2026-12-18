from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from core.budget import BudgetManager
from core.contracts import EvidenceClass, ZoneId, canonical_json_hash
from core.exceptions import BudgetExceededError
from core.schemas import CohortContract
from evaluation.cohort import CohortMutationError, LocalCohortManager
from evaluation.exposure import ExposureGraph, HumanDirectionRequiredError
from registry.ledger import AppendOnlyLedger

FROZEN = "2025-05-31T12:00:00Z"
DATA_MIN = "2025-06-01T00:00:01Z"
CAPTURED = "2025-06-01T00:00:02Z"
DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "policies" / "budget_defaults.yaml"


@pytest.fixture
def ledger(tmp_path: Path) -> AppendOnlyLedger:
    local = AppendOnlyLedger(tmp_path / "research.sqlite", ZoneId.ZONE_A)
    local.initialize()
    return local


@pytest.fixture
def budget(tmp_path: Path, ledger: AppendOnlyLedger) -> BudgetManager:
    return BudgetManager(tmp_path / "budgets.sqlite", DEFAULTS_PATH, ledger)


@pytest.fixture
def manager(ledger: AppendOnlyLedger, budget: BudgetManager) -> LocalCohortManager:
    return LocalCohortManager(ledger, budget)


def _cohort(cohort_id: str = "cohort-v1", *, exposed: bool | str = False) -> CohortContract:
    return CohortContract(
        cohort_id=cohort_id,
        evidence_scope={
            "markets": ["binance-perp"],
            "instruments": ["BTCUSDT"],
            "start_utc": "2025-06-01T00:00:00Z",
            "end_utc": "2025-06-30T23:59:59Z",
            "window_exposed_before_evaluation": exposed,
            "mechanism_family": "trend",
        },
        candidate_ids=["card-a", "card-b"],
        selection_rule="Evaluate both candidate IDs.",
        evaluation_at="2025-07-01T12:00:00Z",
        evaluation_window={"start_utc": "2025-06-01T00:00:00Z", "end_utc": "2025-06-30T23:59:59Z"},
        purpose="Test the fixed trend signal.",
        cost_basis={"policy": "perp:stress/robust_1"},
        statistics=["net_return"],
        criteria={"net_return_min": 0.01},
        primary_endpoint="net_return",
        test_count=2,
        adjustment="Holm",
        release_fields=["decision"],
        reporting_rule="Report the two primary decisions.",
        frozen_at=FROZEN,
    )


def _classify(
    manager: LocalCohortManager,
    graph: ExposureGraph,
    cohort: CohortContract,
    *,
    captured: str | None = CAPTURED,
    minimum: str = DATA_MIN,
) -> EvidenceClass:
    return manager.classify_evidence_class(
        cohort=cohort,
        exposure_graph=graph,
        frozen_at_utc=FROZEN,
        data_min_event_utc=minimum,
        prospective_captured_utc=captured,
    )


def test_new_cohort_id_on_exposed_scope_returns_historical_pass(
    manager: LocalCohortManager, ledger: AppendOnlyLedger
) -> None:
    graph = ExposureGraph(ledger)
    manager.preregister_cohort(_cohort())
    graph.record_manifest_exposure(
        actor_node="reader",
        zone=ledger.zone,
        dataset_version="prices-v1",
        instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
        month_bucket="2025-06",
        source_kind="RELEASE",
        artifact_refs=[],
        parent_exposure_ids=[],
    )
    fresh = _cohort("cohort-v99")
    manager.preregister_cohort(fresh)
    assert _classify(manager, graph, fresh) is EvidenceClass.HISTORICAL_PASS


def test_post_freeze_prospective_unexposed_returns_independent_oos(
    manager: LocalCohortManager, ledger: AppendOnlyLedger
) -> None:
    cohort = _cohort()
    assert manager.preregister_cohort(cohort) == cohort.cohort_id
    assert _classify(manager, ExposureGraph(ledger), cohort) is EvidenceClass.INDEPENDENT_OOS
    (contract,) = ledger.query_events(table="cohorts", filters={"cohort_id": cohort.cohort_id})
    assert json.loads(contract["evidence_scope_json"]) == cohort.evidence_scope
    assert json.loads(contract["payload_json"])["evidence_budget_is_not_fdr_control"] is True
    (record,) = ledger.query_events(
        table="exposures",
        filters={"source": "EVIDENCE_CLASSIFICATION", "cohort_id": cohort.cohort_id},
    )
    decision = json.loads(record["payload_json"])
    assert decision["evidence_budget_is_not_fdr_control"] is True
    assert decision["evidence_class"] == EvidenceClass.INDEPENDENT_OOS.value
    assert _classify(manager, ExposureGraph(ledger), cohort) is EvidenceClass.INDEPENDENT_OOS


@pytest.mark.parametrize(
    ("exposed", "captured", "minimum"),
    [
        (True, CAPTURED, DATA_MIN),
        ("UNKNOWN", CAPTURED, DATA_MIN),
        (False, None, DATA_MIN),
        (False, CAPTURED, FROZEN),
        (False, FROZEN, DATA_MIN),
    ],
)
def test_ambiguous_or_nonprospective_evidence_is_historical(
    manager: LocalCohortManager,
    ledger: AppendOnlyLedger,
    exposed: bool | str,
    captured: str | None,
    minimum: str,
) -> None:
    assert (
        _classify(
            manager,
            ExposureGraph(ledger),
            _cohort(exposed=exposed),
            captured=captured,
            minimum=minimum,
        )
        is EvidenceClass.HISTORICAL_PASS
    )


def test_cohort_rejects_adding_candidate_or_changing_policy_after_lock(
    manager: LocalCohortManager, ledger: AppendOnlyLedger
) -> None:
    cohort = _cohort()
    policy_hash = canonical_json_hash(cohort)
    changed = cohort.model_copy(update={"selection_rule": "Use only the better candidate."})
    changed_hash = canonical_json_hash(changed)
    assert changed_hash != policy_hash
    assert manager.preregister_cohort(cohort) == manager.preregister_cohort(cohort)
    with pytest.raises(CohortMutationError):
        manager.preregister_cohort(changed)
    with pytest.raises(CohortMutationError):
        manager.assert_candidate_in_locked_cohort(cohort.cohort_id, "new-card", policy_hash)
    with pytest.raises(CohortMutationError):
        manager.assert_candidate_in_locked_cohort(cohort.cohort_id, "card-a", changed_hash)
    manager.assert_candidate_in_locked_cohort(cohort.cohort_id, "card-a", policy_hash)
    with pytest.raises(CohortMutationError):
        manager.assert_candidate_in_locked_cohort(cohort.cohort_id, "card-a", policy_hash)
    with closing(sqlite3.connect(ledger.db_path)) as connection:
        for statement in (
            "UPDATE cohorts SET purpose = 'changed'",
            "DELETE FROM cohorts",
            (
                "INSERT OR REPLACE INTO cohorts (cohort_id, evidence_scope_json, created_at_utc) "
                "SELECT cohort_id, evidence_scope_json, created_at_utc FROM cohorts"
            ),
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="append_only_table_mutation_forbidden"
            ):
                connection.execute(statement)


def test_cohort_candidate_access_consumes_local_budget(
    manager: LocalCohortManager, budget: BudgetManager
) -> None:
    cohort = _cohort()
    manager.preregister_cohort(cohort)
    budget.init_campaign_limits("default", {"cohort_queries": 2})
    policy_hash = canonical_json_hash(cohort)
    manager.assert_candidate_in_locked_cohort(cohort.cohort_id, "card-a", policy_hash)
    with pytest.raises(BudgetExceededError):
        manager.assert_candidate_in_locked_cohort(cohort.cohort_id, "card-b", policy_hash)


def test_candidate_claim_is_shared_by_concurrent_manager_instances(
    manager: LocalCohortManager, ledger: AppendOnlyLedger, budget: BudgetManager
) -> None:
    cohort = _cohort()
    manager.preregister_cohort(cohort)

    def claim(instance: LocalCohortManager) -> bool:
        try:
            instance.assert_candidate_in_locked_cohort(
                cohort.cohort_id, "card-a", canonical_json_hash(cohort)
            )
        except CohortMutationError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, (manager, LocalCohortManager(ledger, budget)))) == [
            False,
            True,
        ]


def test_recent_observation_marks_prospective_month_for_exclusion(
    manager: LocalCohortManager, ledger: AppendOnlyLedger
) -> None:
    ledger.insert_record(
        "exposures",
        {
            "exposure_id": "recent-trend",
            "source": "RECENT_OBS",
            "evidence_scope_json": {
                "month_bucket": "2025-06",
                "mechanism_family": "trend",
                "instruments": ["ETHUSDT"],
            },
        },
    )
    cohort = _cohort()
    assert _classify(manager, ExposureGraph(ledger), cohort) is EvidenceClass.HISTORICAL_PASS
    (record,) = ledger.query_events(
        table="exposures", filters={"source": "EVIDENCE_CLASSIFICATION"}
    )
    assert json.loads(record["payload_json"])["prospective_excluded_months"] == ["2025-06"]


def test_disjoint_exposures_and_denied_reads_preserve_independence(
    manager: LocalCohortManager, ledger: AppendOnlyLedger
) -> None:
    for exposure_id, scope in (
        ("different-month", {"month_bucket": "2025-05"}),
        ("different-instruments", {"month_bucket": "2025-06", "instruments": ["ETHUSDT"]}),
        ("denied-read", {"month_bucket": "2025-06", "data_accessed": False}),
    ):
        ledger.insert_record(
            "exposures",
            {"exposure_id": exposure_id, "evidence_scope_json": scope, "source": "RAW"},
        )
    assert _classify(manager, ExposureGraph(ledger), _cohort()) is EvidenceClass.INDEPENDENT_OOS


def test_system_exposure_propagates_through_skill_and_prompt_artifacts(
    ledger: AppendOnlyLedger,
) -> None:
    graph = ExposureGraph(ledger)
    release = graph.record_manifest_exposure(
        actor_node="researcher-a",
        zone=ledger.zone,
        dataset_version="price-v1",
        instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
        month_bucket="2025-06",
        source_kind="RELEASE",
        artifact_refs=["skill-v2"],
        parent_exposure_ids=[],
    )
    assert graph.propagate_system_exposure(
        "prompt-v2", used_artifact_refs=["skill-v2"], parent_card_ids=[]
    ) == ([release], ["SHARED_EVALUATION_EXPOSURE"])

    reopened = ExposureGraph(ledger)
    assert reopened.propagate_system_exposure(
        "card-b", used_artifact_refs=["prompt-v2"], parent_card_ids=[]
    ) == ([release], ["SHARED_EVALUATION_EXPOSURE"])
    assert reopened.propagate_system_exposure(
        "card-c", used_artifact_refs=["skill-v2"], parent_card_ids=["card-b"]
    ) == ([release], ["SHARED_EVALUATION_EXPOSURE"])
    # A cycle across persisted artifacts still resolves the same distinct exposure union.
    assert graph.propagate_system_exposure(
        "skill-v2", used_artifact_refs=[], parent_card_ids=["card-c"]
    ) == ([release], ["SHARED_EVALUATION_EXPOSURE"])


def test_missing_inherited_exposure_fails_closed(
    manager: LocalCohortManager, ledger: AppendOnlyLedger
) -> None:
    graph = ExposureGraph(ledger)
    known = graph.record_manifest_exposure(
        actor_node="reader",
        zone=ledger.zone,
        dataset_version="prices-v1",
        instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
        month_bucket="2025-05",
        source_kind="PEER_EXPORT",
        artifact_refs=["model-config"],
        parent_exposure_ids=["missing-peer-exposure"],
    )
    assert graph.propagate_system_exposure(
        "card-a", used_artifact_refs=["model-config"], parent_card_ids=[]
    ) == ([known], ["SHARED_EVALUATION_EXPOSURE", "UNKNOWN_EXPOSURE"])
    assert _classify(manager, graph, _cohort()) is EvidenceClass.HISTORICAL_PASS


def test_mandate_change_without_human_direction_event_rejected(
    ledger: AppendOnlyLedger,
) -> None:
    graph = ExposureGraph(ledger)
    with pytest.raises(HumanDirectionRequiredError):
        graph.assert_mandate_change_authorized(
            "mandate-v2", "mandate-v1", has_human_direction_event=False
        )
    with pytest.raises(HumanDirectionRequiredError):
        graph.assert_mandate_change_authorized(
            "mandate-v2", "mandate-v1", has_human_direction_event=True
        )
    graph.assert_mandate_change_authorized(
        "mandate-v1", "mandate-v1", has_human_direction_event=False
    )
    with pytest.raises(HumanDirectionRequiredError, match="does not exist"):
        graph.record_human_direction(
            actor="researcher-a", mandate_id="missing", rationale="Revise", seen_release_ids=[]
        )
    ledger.insert_record(
        "mandates",
        {
            "mandate_id": "mandate-v2",
            "campaign_id": "campaign-own",
            "silo": "CR",
            "policy_version": "2",
        },
    )
    release_id = graph.record_manifest_exposure(
        actor_node="researcher-a",
        zone=ledger.zone,
        dataset_version="prices-v1",
        instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
        month_bucket="2025-06",
        source_kind="RELEASE",
        artifact_refs=[],
        parent_exposure_ids=[],
    )
    direction_id = graph.record_human_direction(
        actor="researcher-a",
        mandate_id="mandate-v2",
        rationale="Change the target universe after reading the release.",
        seen_release_ids=[release_id],
    )
    assert ledger.query_events(filters={"event_id": direction_id, "event_type": "human_direction"})
    graph.assert_mandate_change_authorized(
        "mandate-v2", "mandate-v1", has_human_direction_event=True
    )
    assert graph.propagate_system_exposure(
        "selector-v2", used_artifact_refs=["mandate-v2", direction_id], parent_card_ids=[]
    ) == ([release_id], ["SHARED_EVALUATION_EXPOSURE"])
