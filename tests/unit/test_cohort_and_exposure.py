from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.budget import BudgetManager
from core.contracts import EvidenceClass, ZoneId, canonical_json_hash
from core.exceptions import BudgetExceededError, PolicyViolationError
from core.schemas import CohortContract
from evaluation.cohort import CohortMutationError, LocalCohortManager, cohort_registered_at
from evaluation.exposure import ExposureGraph, HumanDirectionRequiredError
from registry.ledger import AppendOnlyLedger

FROZEN = "2025-05-31T12:00:00Z"
DATA_MIN = "2025-06-01T00:00:01Z"
CAPTURED = "2025-06-01T00:00:02Z"
CAMPAIGN = "campaign-own"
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
            "campaign_id": CAMPAIGN,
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


@pytest.fixture
def prospective() -> tuple[CohortContract, str, str]:
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
    end = start + timedelta(days=1)
    window = {"start_utc": _utc(start), "end_utc": _utc(end)}
    cohort = _cohort()
    cohort = cohort.model_copy(
        update={
            "evidence_scope": {**cohort.evidence_scope, **window},
            "evaluation_window": window,
            "evaluation_at": _utc(end + timedelta(hours=1)),
            "frozen_at": _utc(start),
        }
    )
    return cohort, _utc(start + timedelta(seconds=1)), _utc(start + timedelta(seconds=2))


def _utc(point: datetime) -> str:
    return point.isoformat().replace("+00:00", "Z")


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
        frozen_at_utc=cohort.frozen_at,
        data_min_event_utc=minimum,
        prospective_captured_utc=captured,
    )


def test_new_cohort_id_on_exposed_scope_returns_historical_pass(
    manager: LocalCohortManager,
    ledger: AppendOnlyLedger,
    prospective: tuple[CohortContract, str, str],
) -> None:
    cohort, minimum, captured = prospective
    graph = ExposureGraph(ledger)
    manager.preregister_cohort(cohort)
    graph.record_manifest_exposure(
        actor_node="reader",
        zone=ledger.zone,
        dataset_version="prices-v1",
        instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
        month_bucket=minimum[:7],
        source_kind="RELEASE",
        artifact_refs=[],
        parent_exposure_ids=[],
    )
    fresh = cohort.model_copy(update={"cohort_id": "cohort-v99"})
    manager.preregister_cohort(fresh)
    assert (
        _classify(manager, graph, fresh, minimum=minimum, captured=captured)
        is EvidenceClass.HISTORICAL_PASS
    )


def test_post_freeze_prospective_unexposed_returns_independent_oos(
    manager: LocalCohortManager,
    ledger: AppendOnlyLedger,
    prospective: tuple[CohortContract, str, str],
) -> None:
    cohort, minimum, captured = prospective
    assert manager.preregister_cohort(cohort) == cohort.cohort_id
    graph = ExposureGraph(ledger)
    assert (
        _classify(manager, graph, cohort, minimum=minimum, captured=captured)
        is EvidenceClass.INDEPENDENT_OOS
    )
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
    assert (
        _classify(manager, graph, cohort, minimum=minimum, captured=captured)
        is EvidenceClass.INDEPENDENT_OOS
    )


def test_unregistered_cohort_cannot_claim_independent_oos(
    manager: LocalCohortManager, ledger: AppendOnlyLedger
) -> None:
    assert ledger.query_events(table="cohorts") == []
    with pytest.raises(CohortMutationError, match="Unknown frozen cohort"):
        _classify(manager, ExposureGraph(ledger), _cohort())


def test_backdated_freeze_cannot_make_preexisting_data_independent(
    manager: LocalCohortManager, ledger: AppendOnlyLedger
) -> None:
    cohort = _cohort()
    manager.preregister_cohort(cohort)
    (record,) = ledger.query_events(table="cohorts")
    assert datetime.fromisoformat(record["created_at_utc"]) > datetime.fromisoformat(DATA_MIN)
    assert _classify(manager, ExposureGraph(ledger), cohort) is EvidenceClass.HISTORICAL_PASS


@pytest.mark.parametrize("keyed", [True, False], ids=["backdated", "no-ledger-proof"])
def test_registration_time_comes_from_the_ledger_not_from_the_cohort_row(
    ledger: AppendOnlyLedger, manager: LocalCohortManager, keyed: bool
) -> None:
    cohort = _cohort()
    ledger.insert_record(
        "cohorts",
        {
            "cohort_id": cohort.cohort_id,
            "evidence_scope_json": cohort.evidence_scope,
            "frozen_at_utc": cohort.frozen_at,
            "payload_json": {"policy_hash": canonical_json_hash(cohort)},
            "created_at_utc": "2025-05-01T00:00:00Z",  # a claim made after the data existed
        },
        idempotency_key=cohort.cohort_id if keyed else None,
    )
    (row,) = ledger.query_events(table="cohorts")
    assert row["created_at_utc"] < DATA_MIN
    proof = cohort_registered_at(ledger, row)
    assert (proof is not None and proof > CAPTURED) if keyed else proof is None
    assert _classify(manager, ExposureGraph(ledger), cohort) is EvidenceClass.HISTORICAL_PASS
    (record,) = ledger.query_events(table="exposures")
    assert json.loads(record["payload_json"])["registered_at_utc"] == proof


def test_new_cohort_reusing_admitted_and_classified_scope_is_historical(
    manager: LocalCohortManager,
    ledger: AppendOnlyLedger,
    prospective: tuple[CohortContract, str, str],
) -> None:
    cohort, minimum, captured = prospective
    graph = ExposureGraph(ledger)
    manager.preregister_cohort(cohort)
    manager.assert_candidate_in_locked_cohort(
        cohort.cohort_id, "card-a", canonical_json_hash(cohort)
    )
    assert (
        _classify(manager, graph, cohort, minimum=minimum, captured=captured)
        is EvidenceClass.INDEPENDENT_OOS
    )
    fresh = cohort.model_copy(update={"cohort_id": "cohort-v99"})
    manager.preregister_cohort(fresh)
    records = ledger.query_events(table="exposures")
    assert {row["source"] for row in records} == {
        "COHORT_CANDIDATE_ACCESS",
        "EVIDENCE_CLASSIFICATION",
    }
    assert all(json.loads(row["evidence_scope_json"])["data_accessed"] is False for row in records)
    assert (
        _classify(manager, graph, fresh, minimum=minimum, captured=captured)
        is EvidenceClass.HISTORICAL_PASS
    )


@pytest.mark.parametrize(
    ("prior_activity", "expected"),
    [
        ("locked-only", EvidenceClass.INDEPENDENT_OOS),
        ("disjoint-admission", EvidenceClass.INDEPENDENT_OOS),
        ("admission", EvidenceClass.HISTORICAL_PASS),
        ("classification", EvidenceClass.HISTORICAL_PASS),
        ("verdict", EvidenceClass.HISTORICAL_PASS),
        ("run", EvidenceClass.HISTORICAL_PASS),
    ],
)
def test_other_cohort_requires_overlapping_scope_and_recorded_activity(
    manager: LocalCohortManager,
    ledger: AppendOnlyLedger,
    prospective: tuple[CohortContract, str, str],
    prior_activity: str,
    expected: EvidenceClass,
) -> None:
    cohort, minimum, captured = prospective
    graph = ExposureGraph(ledger)
    scope = {**cohort.evidence_scope, "instruments": ["ETHUSDT"]}
    if prior_activity != "disjoint-admission":
        scope["instruments"] = ["ETHUSDT", "BTCUSDT"]
    prior = cohort.model_copy(update={"cohort_id": "prior", "evidence_scope": scope})
    manager.preregister_cohort(prior)
    if prior_activity in {"admission", "disjoint-admission"}:
        manager.assert_candidate_in_locked_cohort(
            prior.cohort_id, "card-a", canonical_json_hash(prior)
        )
    elif prior_activity == "classification":
        _classify(manager, graph, prior, minimum=minimum, captured=captured)
    elif prior_activity == "verdict":
        ledger.insert_record(
            "verdicts",
            {
                "verdict_id": "prior-verdict",
                "cohort_id": prior.cohort_id,
                "execution_status": "VALID",
                "evidence_status": "SUPPORTED_IN_SCOPE",
                "decision": "ADVANCE",
            },
        )
    elif prior_activity == "run":
        ledger.insert_record(
            "runs",
            {
                "run_id": "prior-run",
                "attempt": 1,
                "stage": 4,
                "spec_hash": canonical_json_hash(prior),
                "payload_json": {"cohort_id": prior.cohort_id},
            },
        )
    manager.preregister_cohort(cohort)
    assert _classify(manager, graph, cohort, minimum=minimum, captured=captured) is expected


@pytest.mark.parametrize(
    ("exposed", "proof"),
    [
        (True, "complete"),
        ("UNKNOWN", "complete"),
        (False, "missing_capture"),
        (False, "at_freeze"),
        (False, "early_capture"),
    ],
)
def test_ambiguous_or_nonprospective_evidence_is_historical(
    manager: LocalCohortManager,
    ledger: AppendOnlyLedger,
    exposed: bool | str,
    proof: str,
    prospective: tuple[CohortContract, str, str],
) -> None:
    cohort, minimum, captured = prospective
    scope = {**cohort.evidence_scope, "window_exposed_before_evaluation": exposed}
    cohort = cohort.model_copy(update={"evidence_scope": scope})
    manager.preregister_cohort(cohort)
    capture = {"missing_capture": None, "early_capture": cohort.frozen_at}.get(proof, captured)
    assert (
        _classify(
            manager,
            ExposureGraph(ledger),
            cohort,
            captured=capture,
            minimum=cohort.frozen_at if proof == "at_freeze" else minimum,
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
    with pytest.raises(CohortMutationError, match="already locked"):
        _classify(manager, ExposureGraph(ledger), changed)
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
    budget.init_campaign_limits(CAMPAIGN, {"cohort_queries": 2})
    policy_hash = canonical_json_hash(cohort)
    manager.assert_candidate_in_locked_cohort(cohort.cohort_id, "card-a", policy_hash)
    with pytest.raises(BudgetExceededError):
        manager.assert_candidate_in_locked_cohort(cohort.cohort_id, "card-b", policy_hash)


@pytest.mark.parametrize("campaign_id", [None, " "], ids=["missing", "blank"])
def test_preregistration_requires_explicit_campaign(
    manager: LocalCohortManager, campaign_id: str | None
) -> None:
    cohort = _cohort()
    scope = {key: value for key, value in cohort.evidence_scope.items() if key != "campaign_id"}
    if campaign_id is not None:
        scope["campaign_id"] = campaign_id
    with pytest.raises(CohortMutationError, match="campaign_id"):
        manager.preregister_cohort(cohort.model_copy(update={"evidence_scope": scope}))


def test_locked_legacy_cohort_without_campaign_cannot_consume_budget(
    manager: LocalCohortManager, ledger: AppendOnlyLedger
) -> None:
    cohort = _cohort()
    policy_hash = canonical_json_hash(cohort)
    scope = {key: value for key, value in cohort.evidence_scope.items() if key != "campaign_id"}
    ledger.insert_record(
        "cohorts",
        {
            "cohort_id": cohort.cohort_id,
            "evidence_scope_json": scope,
            "payload_json": {"policy_hash": policy_hash, "candidate_ids": cohort.candidate_ids},
        },
    )
    with pytest.raises(CohortMutationError, match="campaign_id"):
        manager.assert_candidate_in_locked_cohort(cohort.cohort_id, "card-a", policy_hash)
    assert ledger.query_events(filters={"event_type": "RESERVE"}) == []


def test_ledger_protects_cohorts_without_a_manager(ledger: AppendOnlyLedger) -> None:
    ledger.insert_record("cohorts", {"cohort_id": "foreign", "evidence_scope_json": {}})
    with closing(sqlite3.connect(ledger.db_path)) as connection:
        for statement in (
            "UPDATE cohorts SET purpose = 'changed' WHERE cohort_id = 'foreign'",
            "DELETE FROM cohorts WHERE cohort_id = 'foreign'",
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="append_only_table_mutation_forbidden"
            ):
                connection.execute(statement)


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
    manager: LocalCohortManager,
    ledger: AppendOnlyLedger,
    prospective: tuple[CohortContract, str, str],
) -> None:
    cohort, minimum, captured = prospective
    ledger.insert_record(
        "exposures",
        {
            "exposure_id": "recent-trend",
            "source": "RECENT_OBS",
            "evidence_scope_json": {
                "month_bucket": minimum[:7],
                "mechanism_family": "trend",
                "instruments": ["ETHUSDT"],
            },
        },
    )
    manager.preregister_cohort(cohort)
    assert (
        _classify(manager, ExposureGraph(ledger), cohort, minimum=minimum, captured=captured)
        is EvidenceClass.HISTORICAL_PASS
    )
    (record,) = ledger.query_events(
        table="exposures", filters={"source": "EVIDENCE_CLASSIFICATION"}
    )
    assert json.loads(record["payload_json"])["prospective_excluded_months"] == [minimum[:7]]


def test_disjoint_exposures_and_denied_reads_preserve_independence(
    manager: LocalCohortManager,
    ledger: AppendOnlyLedger,
    prospective: tuple[CohortContract, str, str],
) -> None:
    cohort, minimum, captured = prospective
    manager.preregister_cohort(cohort)
    for exposure_id, scope in (
        ("different-month", {"month_bucket": "2025-05"}),
        ("different-instruments", {"month_bucket": minimum[:7], "instruments": ["ETHUSDT"]}),
        ("denied-read", {"month_bucket": minimum[:7], "data_accessed": False}),
    ):
        ledger.insert_record(
            "exposures",
            {"exposure_id": exposure_id, "evidence_scope_json": scope, "source": "RAW"},
        )
    assert (
        _classify(manager, ExposureGraph(ledger), cohort, minimum=minimum, captured=captured)
        is EvidenceClass.INDEPENDENT_OOS
    )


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
    manager: LocalCohortManager,
    ledger: AppendOnlyLedger,
    prospective: tuple[CohortContract, str, str],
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
    cohort, minimum, captured = prospective
    manager.preregister_cohort(cohort)
    assert (
        _classify(manager, graph, cohort, minimum=minimum, captured=captured)
        is EvidenceClass.HISTORICAL_PASS
    )


def test_manifest_exposure_rejects_a_foreign_zone(ledger: AppendOnlyLedger) -> None:
    with pytest.raises(PolicyViolationError, match="local zone"):
        ExposureGraph(ledger).record_manifest_exposure(
            actor_node="reader",
            zone=ZoneId.ZONE_B,
            dataset_version="prices-v1",
            instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
            month_bucket="2025-06",
            source_kind="RELEASE",
            artifact_refs=[],
            parent_exposure_ids=[],
        )


def test_manifest_exposure_keeps_first_observation_time_on_retry(ledger: AppendOnlyLedger) -> None:
    graph = ExposureGraph(ledger)

    def record() -> str:
        return graph.record_manifest_exposure(
            actor_node="reader",
            zone=ledger.zone,
            dataset_version="prices-v1",
            instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
            month_bucket="2025-06",
            source_kind="RAW",
            artifact_refs=[],
            parent_exposure_ids=[],
        )

    exposure_id = record()
    (original,) = ledger.query_events(table="exposures")
    assert datetime.fromisoformat(original["exposed_at_utc"]).tzinfo is not None
    assert record() == exposure_id
    assert ledger.query_events(table="exposures") == [original]


def _mandate(ledger: AppendOnlyLedger, mandate_id: str) -> None:
    ledger.insert_record(
        "mandates",
        {
            "mandate_id": mandate_id,
            "campaign_id": CAMPAIGN,
            "silo": "CR",
            "policy_version": "2",
        },
    )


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
    _mandate(ledger, "mandate-v1")
    _mandate(ledger, "mandate-v2")
    release_id = graph.record_manifest_exposure(
        actor_node="researcher-a",
        zone=ledger.zone,
        dataset_version="prices-v1",
        instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
        month_bucket="2025-06",
        source_kind="RELEASE",
        artifact_refs=["mandate-v1"],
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
        "selector-v2", used_artifact_refs=["mandate-v2"], parent_card_ids=[]
    ) == ([release_id], ["SHARED_EVALUATION_EXPOSURE"])


@pytest.mark.parametrize("latest", ["release", "verdict"])
def test_human_direction_must_postdate_previous_mandate_evaluation(
    ledger: AppendOnlyLedger, latest: str
) -> None:
    graph = ExposureGraph(ledger)
    _mandate(ledger, "mandate-v1")
    _mandate(ledger, "mandate-v2")
    graph.record_human_direction(
        actor="researcher-a",
        mandate_id="mandate-v2",
        rationale="Initial direction",
        seen_release_ids=[],
    )
    if latest == "release":
        release = graph.record_manifest_exposure(
            actor_node="reader",
            zone=ledger.zone,
            dataset_version="prices-v1",
            instrument_set_hash=canonical_json_hash({"instruments": ["BTCUSDT"]}),
            month_bucket="2025-06",
            source_kind="RELEASE",
            artifact_refs=["mandate-v1"],
            parent_exposure_ids=[],
        )
        seen_release_ids = [release]
    else:
        ledger.insert_record(
            "verdicts",
            {
                "verdict_id": "stage-4-verdict",
                "campaign_id": CAMPAIGN,
                "stage": 4,
                "execution_status": "VALID",
                "evidence_status": "SUPPORTED_IN_SCOPE",
                "decision": "ADVANCE",
                "payload_json": {"mandate_id": "mandate-v1"},
            },
        )
        seen_release_ids = []
    with pytest.raises(HumanDirectionRequiredError):
        graph.assert_mandate_change_authorized(
            "mandate-v2", "mandate-v1", has_human_direction_event=True
        )
    graph.record_human_direction(
        actor="researcher-a",
        mandate_id="mandate-v2",
        rationale="Update after the latest evaluation",
        seen_release_ids=seen_release_ids,
    )
    graph.assert_mandate_change_authorized(
        "mandate-v2", "mandate-v1", has_human_direction_event=True
    )


def test_mandate_direction_requires_valid_local_campaign_context(ledger: AppendOnlyLedger) -> None:
    graph = ExposureGraph(ledger)
    _mandate(ledger, "mandate-v2")
    graph.record_human_direction(
        actor="researcher-a", mandate_id="mandate-v2", rationale="Revise", seen_release_ids=[]
    )
    with pytest.raises(HumanDirectionRequiredError, match="does not exist"):
        graph.assert_mandate_change_authorized(
            "mandate-v2", "missing", has_human_direction_event=True
        )
    ledger.insert_record(
        "mandates",
        {"mandate_id": "no-campaign", "campaign_id": " ", "silo": "CR", "policy_version": "2"},
    )
    with pytest.raises(HumanDirectionRequiredError, match="has no campaign"):
        graph.record_human_direction(
            actor="researcher-a", mandate_id="no-campaign", rationale="Revise", seen_release_ids=[]
        )
