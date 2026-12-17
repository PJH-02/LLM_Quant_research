import json
from hashlib import sha256
from typing import Any

import pytest
from pydantic import ValidationError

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
    CostFeasibility,
    ExposureEvent,
    HypothesisCard,
    MarketDataContract,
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
        {"checks": {"weight": "PASS"}},
        {"checks": {"weight": "PASS", "correlation": "PENDING"}},
        {"checks": {"weight": "PASS", "correlation": "ERROR"}},
    ]
    for override in invalid_overrides:
        with pytest.raises(ValidationError, match="official"):
            WQCheckSnapshot.model_validate({**fields, **override})
    with pytest.raises(ValidationError, match="status"):
        WQCheckSnapshot.model_validate({**fields, "status": "SUBMITTED"})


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


def test_timestamps_preserve_microseconds_and_epoch_milliseconds() -> None:
    timestamp = "2026-12-18T00:00:00.123456Z"
    snapshot = WQCheckSnapshot(alpha_id="alpha-1", account="research-1", checked_at=timestamp)
    assert snapshot.checked_at == timestamp
    fields = {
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
    assert MarketDataContract.model_validate(fields).event_ms == 1797552000000
    for invalid_epoch in ("1797552000000", 1797552000000.0, True):
        with pytest.raises(ValidationError, match="event_ms"):
            MarketDataContract.model_validate({**fields, "event_ms": invalid_epoch})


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
