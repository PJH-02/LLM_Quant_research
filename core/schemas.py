"""Versioned snapshots exchanged between research components."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    JsonValue,
    model_validator,
)

from core.contracts import (
    CliProvider,
    EvidenceClass,
    EvidenceStatus,
    ExecutionStatus,
    JobStatus,
    LessonType,
    SiloId,
    VerdictDecision,
    WQLifecycleState,
    ZoneId,
)

_JsonObject = dict[str, JsonValue]
_NonBlank = Annotated[str, Field(pattern=r"\S")]
_StrictInt = Annotated[int, Field(strict=True)]
_StrictFiniteFloat = Annotated[FiniteFloat, Field(strict=True)]
_EpochMilliseconds = _StrictInt
_NonNegativeInt = Annotated[_StrictInt, Field(ge=0)]
_PositiveInt = Annotated[_StrictInt, Field(ge=1)]
_NonNegativeFloat = Annotated[_StrictFiniteFloat, Field(ge=0)]
_Provenance = Literal["MEASURED", "ASSUMPTION", "UNKNOWN"]
_Representation = Literal["TargetPositionPolicy", "OrderEventPolicy", "MultiLegPolicy"]
_CheckResult = Literal["PASS", "FAIL", "PENDING", "ERROR", "UNVERIFIED"]


def _validate_utc_timestamp(value: str) -> str:
    datetime.fromisoformat(value)
    return value


_UtcTimestamp = Annotated[
    str,
    Field(
        strict=True,
        pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{6})?Z$",
    ),
    AfterValidator(_validate_utc_timestamp),
]


class _Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: _NonBlank = "1.0"


class _BudgetAmounts(_Snapshot):
    cpu_sec: _NonNegativeFloat = 0.0
    wall_sec: _NonNegativeFloat = 0.0
    rss_mb: _NonNegativeFloat = 0.0
    cli_provider: CliProvider | None = None
    calls: _NonNegativeInt = 0
    session_wall_sec: _NonNegativeFloat = 0.0
    eda_cells: _NonNegativeInt = 0
    cohort_queries: _NonNegativeInt = 0
    wq_sim_slots: _NonNegativeInt = 0

    @model_validator(mode="after")
    def require_provider_for_cli_usage(self) -> Self:
        if self.cli_provider is None and (self.calls > 0 or self.session_wall_sec > 0):
            raise ValueError("cli_provider is required for CLI calls or session wall time")
        return self


class MarketDataContract(_Snapshot):
    instrument: _NonBlank
    venue: _NonBlank
    event_ms: _EpochMilliseconds
    available_ms: _EpochMilliseconds
    timezone: _NonBlank
    calendar: _NonBlank
    frequency: _NonBlank
    data_version: _NonBlank
    entitlement: _NonBlank
    currency: _NonBlank
    multiplier: _StrictFiniteFloat
    lineage: list[str]

    @model_validator(mode="after")
    def validate_availability(self) -> Self:
        if self.available_ms < self.event_ms:
            raise ValueError("available_ms must be at or after event_ms")
        return self


class SimulatorCapabilities(_Snapshot):
    backend: _NonBlank
    instruments: list[str] = Field(default_factory=list)
    resolutions: list[str] = Field(default_factory=list)
    order_types: list[str] = Field(default_factory=list)
    fill_models: list[str] = Field(default_factory=list)
    queue: bool = False
    funding: bool = False
    dividend: bool = False
    borrow: bool = False
    roll: bool = False
    margin: bool = False
    multileg: bool = False


class DataManifest(_Snapshot):
    manifest_id: _NonBlank
    dataset_id: _NonBlank
    data_version: _NonBlank
    content_hash: _NonBlank
    zone: ZoneId
    created_at: _UtcTimestamp
    artifact_refs: list[str] = Field(default_factory=list)
    lineage: list[str] = Field(default_factory=list)
    market_data_contracts: list[MarketDataContract] = Field(default_factory=list)


class ResearchMandate(_Snapshot):
    mandate_id: _NonBlank
    campaign_id: _NonBlank
    silo: SiloId
    zone: ZoneId
    objective: _NonBlank
    policy_version: _NonBlank
    allowed_dataset_ids: list[str]
    allowed_windows: list[_JsonObject]
    allowed_tools: list[str] = Field(default_factory=list)
    allowed_statistics: list[str] = Field(default_factory=list)
    budget_limits: _BudgetAmounts | None = None


class EDARequest(_Snapshot):
    eda_request_id: _NonBlank
    question_id: _NonBlank
    observation_refs: list[str] = Field(default_factory=list)
    research_question: _NonBlank
    dataset_ids: list[str]
    window: _JsonObject
    time_alignment: _JsonObject
    operation: Literal["extract_state", "scan_response", "compare_relationship"]
    variables: list[str]
    conditions: list[JsonValue] = Field(default_factory=list)
    control_or_baseline: JsonValue = None
    statistic: _NonBlank
    expected_direction: _NonBlank
    competing_result: _NonBlank
    expected_evaluated_cells: _NonNegativeInt
    information_value: _NonBlank
    adaptive_flag: Literal[True] = True


class AuxiliaryPrediction(_Snapshot):
    observable: _NonBlank
    expected: _NonBlank
    distinguishes_from: _NonBlank
    status: Literal["TESTABLE", "PROXY_ONLY", "DATA_REQUIRED", "MECHANISM_UNRESOLVED"]
    basis: _NonBlank


class _CostItem(_Snapshot):
    name: _NonBlank
    value: _StrictFiniteFloat | None
    unit: _NonBlank
    provenance: _Provenance
    source: str | None = None
    period: str | None = None


class CostFeasibility(_Snapshot):
    method: Literal["UNCONDITIONAL", "EVENT_STUDY", "RANK_SPREAD", "NET_CARRY", "EXECUTABLE_GAP"]
    basis: _JsonObject = Field(default_factory=dict)
    items: list[_CostItem] = Field(default_factory=list)
    provenance: _Provenance | None = None

    @model_validator(mode="after")
    def require_provenance(self) -> Self:
        if self.provenance is None and not self.items:
            raise ValueError("cost feasibility requires provenance or cost items with provenance")
        return self


class _CompetingExplanation(_Snapshot):
    id: _NonBlank
    text: _NonBlank
    kind: Literal["MECHANISM", "NON_MECHANISM", "UNSPECIFIED"] = "UNSPECIFIED"


class HypothesisCard(_Snapshot):
    card_id: _NonBlank
    version: _PositiveInt = 1
    root_id: _NonBlank
    parents: list[str] = Field(default_factory=list)
    campaign_id: str | None = None
    cycle_id: str | None = None
    slot: str | _StrictInt | None = None
    sample_id: str | None = None
    model_manifest_id: str | None = None
    context_snapshot_id: str | None = None
    operators: list[str] = Field(default_factory=list)
    map_cell: _JsonObject | None = None
    silo: SiloId
    profiles: list[str] = Field(default_factory=list)
    entry_mode: Literal["DATA_DRIVEN", "KNOWLEDGE_DRIVEN", "CONSTRAINT_DRIVEN"]
    lane: _NonBlank
    representation: _Representation
    mechanism_claim: Literal["SPECIFIC", "UNRESOLVED"]
    mechanism: _JsonObject = Field(default_factory=dict)
    return_source: _JsonObject = Field(default_factory=dict)
    proxy_binding: list[_JsonObject] = Field(default_factory=list)
    primary_estimand: _JsonObject
    minimal_trade_representation: _NonBlank
    auxiliary_predictions: list[AuxiliaryPrediction]
    competing_explanations: list[_CompetingExplanation]
    falsification: _NonBlank
    cost_feasibility: CostFeasibility
    data_requirements: list[_JsonObject] = Field(default_factory=list)
    activation_regime: Literal["ALWAYS_ON", "CONDITIONAL_STRESS", "EVENT_WINDOW"]
    complexity: _NonBlank
    novelty_claim: _JsonObject = Field(default_factory=dict)
    budget_estimate: _JsonObject = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_mechanism_claim(self) -> Self:
        if self.mechanism_claim == "SPECIFIC":
            if not self.mechanism:
                raise ValueError("SPECIFIC requires a non-empty mechanism")
            if len({item.id for item in self.competing_explanations}) < 2:
                raise ValueError(
                    "SPECIFIC requires at least two competing explanations with distinct IDs"
                )
        if not any(item.kind == "NON_MECHANISM" for item in self.competing_explanations):
            raise ValueError(
                f"{self.mechanism_claim} requires a non-mechanism competing explanation"
            )
        return self


class RunRecord(_Snapshot):
    run_id: _NonBlank
    attempt: _PositiveInt
    spec_hash: _NonBlank
    data_manifest_id: _NonBlank
    code_hash: _NonBlank
    environment: _JsonObject
    seed: _StrictInt | None = None
    costs: _JsonObject
    window: _JsonObject
    trials: _NonNegativeInt
    budget_reservation_id: _NonBlank
    policy_version: _NonBlank
    peer_exposure_refs: list[str] = Field(default_factory=list)
    artifact_refs: list[str] = Field(default_factory=list)
    started_at: _UtcTimestamp
    finished_at: _UtcTimestamp | None = None
    execution_status: ExecutionStatus | None = None
    sharpe: _StrictFiniteFloat | None = None
    metrics: dict[str, _StrictFiniteFloat | None] = Field(default_factory=dict)


class VerdictRecord(_Snapshot):
    verdict_id: str | None = None
    run_id: str | None = None
    execution_status: ExecutionStatus
    evidence_status: EvidenceStatus | None
    decision: VerdictDecision | None
    evidence_class: EvidenceClass = EvidenceClass.NOT_EVALUATED
    evidence_scope: _JsonObject | None = None
    cohort_id: str | None = None
    policy_version: str | None = None
    failure_tags: list[str] = Field(default_factory=list)
    sharpe: _StrictFiniteFloat | None = None
    metrics: dict[str, _StrictFiniteFloat | None] = Field(default_factory=dict)
    uncertainty: _JsonObject = Field(default_factory=dict)
    refutation_ci_upper: _StrictFiniteFloat | None = None
    refutation_evidence_ref: str | None = None
    decided_at: _UtcTimestamp | None = None

    @model_validator(mode="after")
    def validate_evidence(self) -> Self:
        if (
            self.decision is VerdictDecision.REJECT
            and self.evidence_status is EvidenceStatus.INCONCLUSIVE
            and {"ECONOMIC_THRESHOLD_NOT_MET", "INSUFFICIENT_EVIDENCE"}.isdisjoint(
                self.failure_tags
            )
        ):
            raise ValueError(
                "INCONCLUSIVE + REJECT requires ECONOMIC_THRESHOLD_NOT_MET or INSUFFICIENT_EVIDENCE"
            )
        if (
            self.evidence_status is EvidenceStatus.REFUTED_IN_SCOPE
            and self.refutation_ci_upper is None
            and not (self.refutation_evidence_ref or "").strip()
        ):
            raise ValueError(
                "REFUTED_IN_SCOPE requires a refutation CI upper bound or evidence reference"
            )
        return self


class ScopeVerdictRecord(_Snapshot):
    hypothesis_version: _NonBlank
    scope: _JsonObject
    outcome: Literal["REFUTED", "REJECTED_INCONCLUSIVE", "SUPPORTED"]
    verdict_id: _NonBlank
    recorded_at: _UtcTimestamp | None = None


class ExposureEvent(_Snapshot):
    exposure_id: _NonBlank
    evidence_scope: _JsonObject
    cohort_id: str | None = None
    actor: str | None = None
    source: str | None = None
    exposed_at: _UtcTimestamp | None = None
    artifact_refs: list[str] = Field(default_factory=list)
    evidence_warnings: list[str] = Field(default_factory=list)


class CohortContract(_Snapshot):
    cohort_id: _NonBlank
    evidence_scope: _JsonObject
    candidate_ids: list[str]
    selection_rule: _NonBlank
    evaluation_at: _UtcTimestamp
    evaluation_window: _JsonObject
    purpose: _NonBlank
    cost_basis: _JsonObject
    statistics: list[str]
    criteria: _JsonObject
    primary_endpoint: _NonBlank
    test_count: _NonNegativeInt
    adjustment: _NonBlank
    alpha_allocation: dict[str, _StrictFiniteFloat] = Field(default_factory=dict)
    release_at: _UtcTimestamp | None = None
    release_fields: list[str]
    reporting_rule: _NonBlank
    interim_evaluation: bool = False
    sequential_procedure: str | None = None
    frozen_at: _UtcTimestamp


class LessonRecord(_Snapshot):
    lesson_id: _NonBlank
    learning_kind: Literal["MARKET", "PROCEDURAL"]
    source_runs: list[str]
    type: LessonType
    hypothesis_version: _NonBlank
    scope: _JsonObject
    failed_prediction: Literal["primary", "auxiliary", "both", "none"]
    failure_tags: list[str] = Field(default_factory=list)
    supported_competing_explanation: str | None = None
    next_test: str | None = None
    claim_type: _NonBlank
    status: Literal["ACTIVE", "SUSPECT", "SUPERSEDED", "EXPIRED"]
    expiry: _JsonObject = Field(default_factory=dict)


class MapCellRecord(_Snapshot):
    silo: SiloId
    mechanism_family: _NonBlank
    data_category: _NonBlank
    horizon_bucket: _NonBlank
    representation: _Representation
    label: Literal[
        "UNEXPLORED", "OPEN", "HAS_REJECTED_SCOPES", "ACTIVE_CANDIDATE", "CROWDED", "BLOCKED"
    ]
    scope_verdict_refs: list[str] = Field(default_factory=list)


class BudgetRequest(_BudgetAmounts):
    request_id: _NonBlank


class BudgetDelta(_BudgetAmounts):
    """Resource amounts measured when accounting for a reservation."""


class BudgetReservation(_BudgetAmounts):
    reservation_id: _NonBlank
    request_id: _NonBlank
    reserved_at: _UtcTimestamp | None = None
    expires_at: _UtcTimestamp | None = None


class PromptJob(_Snapshot):
    job_id: _NonBlank
    zone: Literal[ZoneId.ZONE_A, ZoneId.ZONE_C]
    role: Literal["DIRECTOR", "RESEARCHER", "ENGINEER", "REVIEWER"]
    task_id: _NonBlank
    mandate_id: _NonBlank
    cycle_id: str | None = None
    card_id: str | None = None
    policy_hash: _NonBlank
    role_version: _NonBlank
    skill_version: _NonBlank
    adapter_version: _NonBlank
    model_manifest_id: _NonBlank
    context_snapshot_id: _NonBlank
    context_mode: _NonBlank
    allowed_tools: list[str]
    allowed_dataset_ids: list[str]
    allowed_windows: list[_JsonObject]
    budget_reservation_id: _NonBlank
    max_tool_calls: _NonNegativeInt
    max_output_tokens: _NonNegativeInt
    deadline: _UtcTimestamp
    output_schema_version: _NonBlank


class JobResult(_Snapshot):
    status: JobStatus
    artifact_type: str | None = None
    artifact: JsonValue = None
    evidence_refs: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    proposed_next_action: str | None = None


class LedgerEvent(_Snapshot):
    event_id: _NonBlank
    event_type: _NonBlank
    timestamp: _UtcTimestamp
    actor: _NonBlank
    node_id: _NonBlank
    campaign_id: _NonBlank
    silo: SiloId
    spec_hash: _NonBlank
    policy_version: _NonBlank
    visibility: _NonBlank
    causation_id: str | None = None
    correlation_id: str | None = None
    attempt: _PositiveInt = 1
    idempotency_key: _NonBlank
    payload: _JsonObject


class WQCheckSnapshot(_Snapshot):
    alpha_id: _NonBlank
    account: _NonBlank
    account_role: str | None = None
    region: str | None = None
    universe: str | None = None
    delay: _NonNegativeInt | None = None
    alpha_type: str | None = None
    settings: _JsonObject = Field(default_factory=dict)
    sharpe: _StrictFiniteFloat | None = None
    returns: _StrictFiniteFloat | None = None
    fitness: _StrictFiniteFloat | None = None
    drawdown: _StrictFiniteFloat | None = None
    turnover: _StrictFiniteFloat | None = None
    checks: dict[_NonBlank, _CheckResult] = Field(default_factory=dict)
    required_checks: list[_NonBlank] = Field(default_factory=list)
    source: Literal["OFFICIAL", "FALLBACK", "UNVERIFIED"] = "UNVERIFIED"
    status: Literal[
        WQLifecycleState.METRIC_CHECKED,
        WQLifecycleState.SUBMISSION_CHECKED,
        WQLifecycleState.SUBMITTABLE,
        WQLifecycleState.CHECKS_PENDING,
        WQLifecycleState.CHECK_UNVERIFIED,
        WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT,
        WQLifecycleState.CHECKS_FAIL,
        WQLifecycleState.CORR_BLOCKED,
    ] = WQLifecycleState.CHECK_UNVERIFIED
    checked_at: _UtcTimestamp
    check_version: str | None = None
    policy_version: str | None = None
    response_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_official_checks(self) -> Self:
        if self.status in {WQLifecycleState.SUBMISSION_CHECKED, WQLifecycleState.SUBMITTABLE} and (
            self.account_role != "research_consultant" or self.source != "OFFICIAL"
        ):
            raise ValueError("official submission checks require a research_consultant account")
        if self.status is WQLifecycleState.SUBMITTABLE and (
            not self.required_checks
            or not self.checks
            or not set(self.required_checks).issubset(self.checks)
            or any(result != "PASS" for result in self.checks.values())
        ):
            raise ValueError(
                "SUBMITTABLE requires all required and recorded official checks to pass"
            )
        return self


class WQManualSubmitRecord(_Snapshot):
    alpha_id: _NonBlank
    account: str | None = None
    submission_status: Literal[WQLifecycleState.SUBMITTED] = WQLifecycleState.SUBMITTED
    submission_method: Literal["MANUAL"]
    recorded_by: Literal["HUMAN"]
    submission_verification: Literal["USER_REPORTED", "PLATFORM_CONFIRMED"]
    recorded_at: _UtcTimestamp | None = None
