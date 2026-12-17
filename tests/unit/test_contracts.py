import json
import os
import subprocess
import sys
from hashlib import sha256
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from core.contracts import (
    CliProvider,
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    SiloStatus,
    TriageClass,
    VerdictDecision,
    WQLifecycleState,
    assert_market_clock,
    canonical_json_hash,
)
from core.exceptions import CliQuotaExhaustedError, LookaheadViolationError
from core.schemas import (
    AuxiliaryPrediction,
    BudgetDelta,
    BudgetReservation,
    CohortContract,
    CostFeasibility,
    ExposureEvent,
    HypothesisCard,
    JobResult,
    LedgerEvent,
    MarketDataContract,
    PromptJob,
    RunRecord,
    VerdictRecord,
    WQCheckSnapshot,
    WQManualSubmitRecord,
)


def test_market_clock_enforces_strict_decision_before_execution() -> None:
    assert_market_clock(1, 1, 1, 2)
    with pytest.raises(LookaheadViolationError):
        assert_market_clock(1, 2, 3, 3)


@pytest.mark.parametrize("clock", [(2, 1, 3, 4), (1, 3, 2, 4), (1, 2, 4, 3)])
def test_market_clock_rejects_out_of_order_times(clock: tuple[int, int, int, int]) -> None:
    with pytest.raises(LookaheadViolationError):
        assert_market_clock(*clock)


@pytest.mark.parametrize(
    "clock", [(False, False, False, True), (0, False, 0, True), (1.0, 2.0, 3.0, 4.0)]
)
def test_market_clock_requires_integer_epoch_milliseconds(clock: tuple[Any, Any, Any, Any]) -> None:
    with pytest.raises(LookaheadViolationError, match="integer epoch milliseconds"):
        assert_market_clock(*clock)


def test_null_preserved_vs_zero_in_json() -> None:
    measured = WQCheckSnapshot(
        alpha_id="alpha-1",
        account="research-1",
        checked_at="2026-12-18T00:00:00Z",
        sharpe=0.0,
    )
    unknown = WQCheckSnapshot(
        alpha_id=measured.alpha_id,
        account=measured.account,
        checked_at=measured.checked_at,
        sharpe=None,
    )

    assert json.loads(measured.model_dump_json())["sharpe"] == 0.0
    assert json.loads(unknown.model_dump_json())["sharpe"] is None
    assert unknown.model_dump(exclude_none=False)["sharpe"] is None
    assert WQCheckSnapshot.model_validate_json(measured.model_dump_json()) == measured
    assert canonical_json_hash(measured) != canonical_json_hash(unknown)


@pytest.fixture
def card_data() -> dict[str, Any]:
    return {
        "card_id": "card-1",
        "root_id": "card-1",
        "silo": "CR",
        "entry_mode": "DATA_DRIVEN",
        "lane": "L1",
        "representation": "TargetPositionPolicy",
        "mechanism_claim": "SPECIFIC",
        "mechanism": {"actor": ["liquidity providers"]},
        "return_source": {"type": "liquidity"},
        "primary_estimand": {"target": "net return", "horizon": "1h", "direction": "positive"},
        "minimal_trade_representation": "Enter on threshold crossing.",
        "auxiliary_predictions": [
            {
                "observable": "spread",
                "expected": "widens",
                "distinguishes_from": "CE1",
                "status": "TESTABLE",
                "basis": "quoted spread at the decision time",
            },
        ],
        "competing_explanations": [
            {"id": "CE1", "text": "sampling noise", "kind": "NON_MECHANISM"}
        ],
        "falsification": "Upper confidence bound is below the minimum economic effect.",
        "cost_feasibility": {"method": "EVENT_STUDY", "provenance": "ASSUMPTION"},
        "activation_regime": "EVENT_WINDOW",
        "complexity": "C0",
    }


def test_hypothesis_card_specific_requires_two_competing_explanations(
    card_data: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError, match="at least two competing explanations"):
        HypothesisCard.model_validate(card_data)
    card_data["competing_explanations"].append(
        {"id": "CE2", "text": "inventory rebalancing", "kind": "MECHANISM"}
    )
    assert len(HypothesisCard.model_validate(card_data).competing_explanations) == 2


def test_hypothesis_card_unresolved_requires_a_non_mechanism_explanation(
    card_data: dict[str, Any],
) -> None:
    card_data.update(mechanism_claim="UNRESOLVED", mechanism={})
    assert HypothesisCard.model_validate(card_data).mechanism == {}
    for explanations in ([], [{"id": "CE1", "text": "inventory", "kind": "MECHANISM"}]):
        card_data["competing_explanations"] = explanations
        with pytest.raises(ValidationError, match="non-mechanism competing explanation"):
            HypothesisCard.model_validate(card_data)


def test_hypothesis_card_specific_requires_nonempty_mechanism(card_data: dict[str, Any]) -> None:
    card_data["competing_explanations"].append(
        {"id": "CE2", "text": "inventory rebalancing", "kind": "MECHANISM"}
    )
    assert HypothesisCard.model_validate(card_data).mechanism
    with pytest.raises(ValidationError, match="SPECIFIC requires a non-empty mechanism"):
        HypothesisCard.model_validate({**card_data, "mechanism": {}})
    unresolved = HypothesisCard.model_validate(
        {**card_data, "mechanism": {}, "mechanism_claim": "UNRESOLVED"}
    )
    assert unresolved.mechanism == {}


def test_hypothesis_card_slot_accepts_labels_and_integers_without_coercion(
    card_data: dict[str, Any],
) -> None:
    for slot in (0, "0", "RANDOM"):
        card = HypothesisCard.model_validate(
            {**card_data, "mechanism_claim": "UNRESOLVED", "slot": slot}
        )
        assert type(card.slot) is type(slot)
        assert card.slot == slot
    for invalid_slot in (True, False, 0.0):
        with pytest.raises(ValidationError, match="slot"):
            HypothesisCard.model_validate(
                {**card_data, "mechanism_claim": "UNRESOLVED", "slot": invalid_slot}
            )


def test_prediction_status_and_cost_provenance_are_validated() -> None:
    with pytest.raises(ValidationError, match="status"):
        AuxiliaryPrediction.model_validate(
            {
                "observable": "spread",
                "expected": "widens",
                "distinguishes_from": "CE1",
                "status": "CONFIRMED",
                "basis": "quotes",
            }
        )
    with pytest.raises(ValidationError, match="provenance"):
        CostFeasibility.model_validate({"method": "EVENT_STUDY"})


def test_canonical_hash_deterministic_with_korean_text() -> None:
    payload = {"한글": "전략", "z": {"숫자": 0, "a": None}}
    reordered = {"z": {"a": None, "숫자": 0}, "한글": "전략"}
    expected = sha256('{"z":{"a":null,"숫자":0},"한글":"전략"}'.encode()).hexdigest()
    assert canonical_json_hash(payload) == canonical_json_hash(reordered) == expected
    event = ExposureEvent(exposure_id="노출", evidence_scope={"market": "한국"})
    assert canonical_json_hash(event) == canonical_json_hash(event.model_dump(mode="json"))


@pytest.mark.parametrize("nonfinite", [float("nan"), float("inf"), float("-inf")])
def test_canonical_hash_rejects_nonfinite_numbers(nonfinite: float) -> None:
    with pytest.raises(ValueError):
        canonical_json_hash({"nested": {"value": nonfinite}})


def test_contracts_re_export_phase_zero_schemas() -> None:
    from core import contracts
    from core.contracts import BudgetDelta as ContractBudgetDelta
    from core.contracts import BudgetReservation as ContractBudgetReservation
    from core.contracts import JobResult as ContractJobResult
    from core.contracts import LedgerEvent as ContractLedgerEvent
    from core.contracts import PromptJob as ContractPromptJob

    assert ContractBudgetDelta is BudgetDelta
    assert ContractBudgetReservation is BudgetReservation
    assert ContractJobResult is JobResult
    assert ContractLedgerEvent is LedgerEvent
    assert ContractPromptJob is PromptJob
    assert {"BudgetDelta", "BudgetReservation", "JobResult", "LedgerEvent", "PromptJob"} <= set(
        contracts.__all__
    )


@pytest.mark.parametrize("first", ["contracts", "schemas"])
def test_contracts_re_export_schemas_in_either_import_order(first: str) -> None:
    script = (
        f"import core.{first}\n"
        "from core.contracts import BudgetDelta, BudgetReservation, JobResult, LedgerEvent, PromptJob\n"
        "from core import schemas\n"
        "for model in (BudgetDelta, BudgetReservation, JobResult, LedgerEvent, PromptJob):\n"
        "    assert model is getattr(schemas, model.__name__)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONUTF8": "1"},
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture
def manual_submit_data() -> dict[str, str]:
    return {
        "alpha_id": "alpha-1",
        "submission_method": "MANUAL",
        "recorded_by": "HUMAN",
        "submission_verification": "USER_REPORTED",
    }


def test_wq_manual_submit_rejects_auto_method(manual_submit_data: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="submission_method"):
        WQManualSubmitRecord.model_validate({**manual_submit_data, "submission_method": "AUTO"})


def test_wq_manual_submit_validates_actor_and_verification(
    manual_submit_data: dict[str, str],
) -> None:
    record = WQManualSubmitRecord.model_validate(manual_submit_data)
    assert record.submission_status is WQLifecycleState.SUBMITTED
    record = WQManualSubmitRecord.model_validate(
        {**manual_submit_data, "submission_verification": "PLATFORM_CONFIRMED"}
    )
    assert record.submission_verification == "PLATFORM_CONFIRMED"
    for field, value in (("recorded_by", "LLM"), ("submission_verification", "PENDING")):
        with pytest.raises(ValidationError, match=field):
            WQManualSubmitRecord.model_validate({**manual_submit_data, field: value})


def test_wq_submittable_requires_passing_official_account_checks() -> None:
    fields = {
        "alpha_id": "alpha-1",
        "account": "research-1",
        "account_role": "research_consultant",
        "checked_at": "2026-12-18T00:00:00Z",
        "status": "SUBMITTABLE",
        "source": "OFFICIAL",
        "required_checks": ["weight", "correlation"],
        "checks": {"weight": "PASS", "correlation": "PASS"},
    }
    assert WQCheckSnapshot.model_validate(fields).status is WQLifecycleState.SUBMITTABLE
    invalid_overrides: list[dict[str, Any]] = [
        {"source": "FALLBACK"},
        {"source": "UNVERIFIED"},
        {"account_role": "general"},
        {"required_checks": []},
        {"checks": {}},
        {"checks": {"weight": "PASS"}},
        {"checks": {"weight": "PASS", "correlation": "PENDING"}},
        {"checks": {"weight": "PASS", "correlation": "ERROR"}},
    ]
    for override in invalid_overrides:
        with pytest.raises(ValidationError, match="official"):
            WQCheckSnapshot.model_validate({**fields, **override})
    with pytest.raises(ValidationError, match="status"):
        WQCheckSnapshot.model_validate({**fields, "status": "SUBMITTED"})


@pytest.mark.parametrize("result", ["ERROR", "PENDING", "FAIL", "UNVERIFIED"])
def test_wq_submittable_rejects_nonpassing_checks_outside_required_checks(result: str) -> None:
    fields = {
        "alpha_id": "alpha-1",
        "account": "research-1",
        "account_role": "research_consultant",
        "checked_at": "2026-12-18T00:00:00Z",
        "status": "SUBMITTABLE",
        "source": "OFFICIAL",
        "required_checks": ["weight"],
        "checks": {"weight": "PASS", "correlation": "PASS"},
    }
    assert WQCheckSnapshot.model_validate(fields).status is WQLifecycleState.SUBMITTABLE
    with pytest.raises(ValidationError, match="official"):
        WQCheckSnapshot.model_validate(
            {**fields, "checks": {"weight": "PASS", "correlation": result}}
        )


def test_no_forbidden_signal_pool_states() -> None:
    forbidden = {"SIGNAL_POOL", "PILOT_ELIGIBLE", "NEAR_MISS", "DORMANT_UNLOVED"}
    for enum_class in (OwnLifecycleState, TriageClass):
        assert forbidden.isdisjoint(enum_class.__members__)
        assert forbidden.isdisjoint(member.value for member in enum_class)
    assert SiloStatus.DORMANT_UNLOVED.value == "DORMANT_UNLOVED"


@pytest.mark.parametrize("tag", ["ECONOMIC_THRESHOLD_NOT_MET", "INSUFFICIENT_EVIDENCE"])
def test_inconclusive_rejection_requires_a_qualifying_tag(tag: str) -> None:
    fields = {
        "execution_status": ExecutionStatus.VALID,
        "evidence_status": EvidenceStatus.INCONCLUSIVE,
        "decision": VerdictDecision.REJECT,
    }
    with pytest.raises(ValidationError, match="ECONOMIC_THRESHOLD_NOT_MET"):
        VerdictRecord.model_validate({**fields, "failure_tags": ["COST"]})
    assert VerdictRecord.model_validate({**fields, "failure_tags": [tag]}).failure_tags == [tag]


def test_refutation_requires_evidence_and_accepts_zero_ci_upper() -> None:
    fields = {
        "execution_status": ExecutionStatus.VALID,
        "evidence_status": EvidenceStatus.REFUTED_IN_SCOPE,
        "decision": VerdictDecision.REJECT,
    }
    with pytest.raises(ValidationError, match="refutation"):
        VerdictRecord.model_validate({**fields, "refutation_evidence_ref": "  "})
    assert (
        VerdictRecord.model_validate({**fields, "refutation_ci_upper": 0.0}).refutation_ci_upper
        == 0
    )
    result = VerdictRecord.model_validate({**fields, "refutation_evidence_ref": "artifact-1"})
    assert result.refutation_evidence_ref == "artifact-1"


def test_snapshots_are_frozen_versioned_and_reject_extra_fields() -> None:
    event = ExposureEvent(exposure_id="exposure-1", evidence_scope={"market": "CR"})
    other = ExposureEvent(exposure_id="exposure-2", evidence_scope={"market": "CR"})
    assert event.model_dump()["schema_version"] == "1.0"
    assert event.artifact_refs is not other.artifact_refs
    assert event.evidence_warnings is not other.evidence_warnings
    with pytest.raises(ValidationError, match="frozen"):
        event.exposure_id = "rewritten"
    with pytest.raises(ValidationError, match="extra_forbidden"):
        ExposureEvent.model_validate({**event.model_dump(), "unknown": True})


@pytest.mark.parametrize("version", ["", "   "])
def test_snapshot_requires_nonblank_schema_version(version: str) -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        ExposureEvent(exposure_id="exposure-1", evidence_scope={}, schema_version=version)


@pytest.mark.parametrize(
    "timestamp",
    [
        "2026-12-18",
        "2026-12-18T00:00:00+00:00",
        "2026-12-18T00:00:00.123Z",
        "2026-02-30T00:00:00Z",
        "2026-12-18T24:00:00Z",
        "2026-12-18T00:00:00Z\n",
        1797552000000,
    ],
)
def test_timestamps_require_a_valid_utc_iso_string(timestamp: str | int) -> None:
    with pytest.raises(ValidationError, match="checked_at"):
        WQCheckSnapshot.model_validate(
            {"alpha_id": "alpha-1", "account": "research-1", "checked_at": timestamp}
        )


@pytest.fixture
def market_data() -> dict[str, Any]:
    return {
        "instrument": "BTCUSDT",
        "venue": "example-venue",
        "timezone": "UTC",
        "calendar": "24/7",
        "frequency": "1m",
        "data_version": "v1",
        "entitlement": "dev",
        "currency": "USDT",
        "multiplier": 1.0,
        "lineage": ["source-1"],
        "event_ms": 1797552000000,
        "available_ms": 1797552000001,
    }


def test_timestamps_preserve_microseconds_and_epoch_milliseconds(
    market_data: dict[str, Any],
) -> None:
    timestamp = "2026-12-18T00:00:00.123456Z"
    snapshot = WQCheckSnapshot(alpha_id="alpha-1", account="research-1", checked_at=timestamp)
    assert snapshot.checked_at == timestamp
    assert MarketDataContract.model_validate(market_data).event_ms == 1797552000000
    for invalid_epoch in ("1797552000000", 1797552000000.0, True):
        with pytest.raises(ValidationError, match="event_ms"):
            MarketDataContract.model_validate({**market_data, "event_ms": invalid_epoch})


@pytest.fixture
def refutation_data() -> dict[str, Any]:
    return {
        "execution_status": "VALID",
        "evidence_status": "REFUTED_IN_SCOPE",
        "decision": "REJECT",
        "refutation_ci_upper": 0.0,
    }


@pytest.fixture
def run_data() -> dict[str, Any]:
    return {
        "run_id": "run-1",
        "attempt": 1,
        "spec_hash": "spec",
        "data_manifest_id": "manifest-1",
        "code_hash": "code",
        "environment": {},
        "costs": {},
        "window": {},
        "trials": 0,
        "budget_reservation_id": "res-1",
        "policy_version": "1",
        "started_at": "2026-12-18T00:00:00Z",
    }


@pytest.fixture
def cohort_data() -> dict[str, Any]:
    return {
        "cohort_id": "cohort-1",
        "evidence_scope": {},
        "candidate_ids": ["card-1"],
        "selection_rule": "preselect card-1",
        "evaluation_at": "2026-12-19T00:00:00Z",
        "evaluation_window": {},
        "purpose": "confirm primary endpoint",
        "cost_basis": {},
        "statistics": ["sharpe"],
        "criteria": {},
        "primary_endpoint": "net return",
        "test_count": 1,
        "adjustment": "holm",
        "release_fields": [],
        "reporting_rule": "record result locally",
        "frozen_at": "2026-12-18T00:00:00Z",
    }


@pytest.fixture
def snapshot_data() -> dict[str, str]:
    return {"alpha_id": "alpha-1", "account": "research-1", "checked_at": "2026-12-18T00:00:00Z"}


@pytest.mark.parametrize(
    ("model", "data_fixture", "field", "key"),
    [
        (VerdictRecord, "refutation_data", "refutation_ci_upper", None),
        (VerdictRecord, "refutation_data", "sharpe", None),
        (VerdictRecord, "refutation_data", "metrics", "sharpe"),
        (RunRecord, "run_data", "sharpe", None),
        (RunRecord, "run_data", "metrics", "sharpe"),
        (WQCheckSnapshot, "snapshot_data", "sharpe", None),
        (WQCheckSnapshot, "snapshot_data", "returns", None),
        (WQCheckSnapshot, "snapshot_data", "fitness", None),
        (WQCheckSnapshot, "snapshot_data", "drawdown", None),
        (WQCheckSnapshot, "snapshot_data", "turnover", None),
        (MarketDataContract, "market_data", "multiplier", None),
        (CohortContract, "cohort_data", "alpha_allocation", "primary"),
    ],
)
def test_float_fields_accept_numbers_and_reject_coercion(
    request: pytest.FixtureRequest,
    model: type[BaseModel],
    data_fixture: str,
    field: str,
    key: str | None,
) -> None:
    data: dict[str, Any] = request.getfixturevalue(data_fixture)
    for valid in (0, 1, 0.0, -1.5):
        payload = {**data, field: valid if key is None else {key: valid}}
        expected = float(valid) if key is None else {key: float(valid)}
        assert model.model_validate(payload).model_dump()[field] == expected
        assert model.model_validate_json(json.dumps(payload)).model_dump()[field] == expected
    for invalid in (False, True, "1.0", float("nan"), float("inf"), float("-inf")):
        payload = {**data, field: invalid if key is None else {key: invalid}}
        with pytest.raises(ValidationError, match=field):
            model.model_validate(payload)
        with pytest.raises(ValidationError, match=field):
            model.model_validate_json(json.dumps(payload))


def test_run_seed_requires_an_integer(run_data: dict[str, Any]) -> None:
    for seed in (0, -1):
        payload = {**run_data, "seed": seed}
        assert RunRecord.model_validate(payload).seed == seed
        assert RunRecord.model_validate_json(json.dumps(payload)).seed == seed
    for invalid in (False, True, "1.0", 0.0):
        payload = {**run_data, "seed": invalid}
        with pytest.raises(ValidationError, match="seed"):
            RunRecord.model_validate(payload)
        with pytest.raises(ValidationError, match="seed"):
            RunRecord.model_validate_json(json.dumps(payload))


def test_cost_items_require_a_number_or_null() -> None:
    item = {"name": "fee", "unit": "bp", "provenance": "MEASURED"}
    for value in (None, 0, 0.0, -1.5):
        payload = {"method": "EVENT_STUDY", "items": [{**item, "value": value}]}
        assert CostFeasibility.model_validate(payload).items[0].value == value
        assert CostFeasibility.model_validate_json(json.dumps(payload)).items[0].value == value
    for invalid in (False, True, "1.0"):
        payload = {"method": "EVENT_STUDY", "items": [{**item, "value": invalid}]}
        with pytest.raises(ValidationError, match=r"items\.0\.value"):
            CostFeasibility.model_validate(payload)
        with pytest.raises(ValidationError, match=r"items\.0\.value"):
            CostFeasibility.model_validate_json(json.dumps(payload))


def test_budget_uses_subscription_cli_and_resource_units() -> None:
    delta = BudgetDelta(cli_provider=CliProvider.CODEX, calls=1, session_wall_sec=70.0, eda_cells=2)
    reservation = BudgetReservation.model_validate(
        {**delta.model_dump(), "request_id": "req-1", "reservation_id": "res-1"}
    )
    assert reservation.cli_provider is CliProvider.CODEX
    assert reservation.calls == 1
    assert reservation.session_wall_sec == 70.0
    assert reservation.eda_cells == 2
    for fields in ({"usd": 1}, {"cli_provider": "api"}, {"calls": -1}):
        with pytest.raises(ValidationError):
            BudgetDelta.model_validate(fields)


def test_quota_error_exposes_provider_cooldown_and_detail() -> None:
    error = CliQuotaExhaustedError("codex", "2026-12-18T00:00:00Z", "daily limit")
    assert error.provider == "codex"
    assert error.cooldown_until_utc == "2026-12-18T00:00:00Z"
    assert error.detail == "daily limit"
    assert "daily limit" in str(error)
