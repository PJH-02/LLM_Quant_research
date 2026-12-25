"""Validate and publish the local Candidate Report and its JSON sidecar."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Any, Final, Literal, Self

from jinja2 import Environment, StrictUndefined, TemplateError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    JsonValue,
    StringConstraints,
    ValidationError,
    model_validator,
)

from core.contracts import canonical_json_hash
from core.exceptions import SchemaValidationError as _SchemaValidationError
from core.file_lock import exclusive_file_lock
from core.paths import SRC_ROOT
from core.schemas import HypothesisCard
from evaluation.freeze import (
    FREEZE_POLICY_VERSION,
    OUTCOME_EVENT_TYPE,
    FreezeApprovalError,
    FrozenBundle13,
    RecordedFreeze,
    append_card_event,
    card_identity,
    card_lock,
    fixed_columns_match,
    ledger_payload,
    outcome_matches,
    outcome_payload,
    read_factsheet,
    read_frozen,
    require_zone_a,
    validate_cost_policy,
    versioned_events,
)
from evaluation.freeze_trust import (
    Clock,
    HandoffInvalidError,
    TrustAnchors,
    evidence_grade,
    finite_number,
    load_trust_anchors,
    plain,
    stamp,
    system_clock,
    utc_time,
    verify_freeze_handoff,
)
from registry.ledger import AppendOnlyLedger
from research.hypothesis.registration import compute_spec_hash

REQUIRED_REPORT_FIELDS: Final = (
    "card_and_lineage",
    "code_and_spec_hash",
    "parameters",
    "data_dependencies_and_pit",
    "execution_mode_and_cost_assumptions",
    "is_and_oos_results_with_evidence_class",
    "performance_index_metrics",
    "yearly_and_stress_episode_table",
    "exposures_and_factor_betas",
    "hedge_leg_margin_constraints",
    "sizing_overlay",
    "reproduction_and_parity",
    "known_limitations",
)
TEMPLATE_PATH: Final = SRC_ROOT / "evaluation" / "templates" / "candidate_report.md.j2"
TEMPLATE_SHA256: Final = "89dbc58a1201b64038da65258988d834efb024ab7c91652d5c065d246507abd0"
HISTORICAL_BANNER: Final = "HISTORICAL_PASS (NOT INDEPENDENT_OOS)"
GRADE_PREFIX: Final = "Evidence grade: "
PERFORMANCE_ALIASES: Final = (
    ("max_drawdown", ()),
    ("calmar", ("net_calmar",)),
    ("sharpe", ("net_sharpe",)),
    ("expected_shortfall", ("es_95",)),
    ("recovery_period", ("max_recovery_bars",)),
)
SURVIVOR_LIMITATION: Final = (
    "The instruments were chosen among those that survived the whole in-sample window with bars "
    "throughout. Delisted or later listed instruments are left out, which can flatter the results."
)
IS_ATTEMPT_EVENT: Final = "IS_ATTEMPT"
RUNS_SEEN: Final = "runs_seen_seq_id"  # in REPORTED: the last run that the report counted
REPORT_ACTOR: Final = "own.candidate_report"

GUARD_CODES: Final[frozenset[str]] = frozenset(
    {
        "R_OUTCOME",  # the recorded outcome is not what its signed handoff supports
        "R_OUTCOME_COUNT",
        "R_OUTCOME_NOT_READY",
        "R_CLOCK",
        "R_CARD_IDENTITY",
        "R_SCHEMA",
        "R_TEMPLATE",
        "R_RENDER",
        "R_PATH_EXISTS",
        "R_PATH_SUFFIX",
        "R_ATTEMPTS_MOVED",  # another process recorded an attempt or a run meanwhile: retry
        "R_RUN_KEY",  # a campaign run lacks a unique ledger-clock record_idempotency entry
        "R_REPORTED_EVENT",  # the REPORTED event is not one this module wrote
        "R_PUBLISHED_TAMPERED",  # the files differ from the digests in the event
        "R_PUBLISHED_CONTENT",  # the files match the event but not the ledger's evidence
        "R_NEXT_RESEARCH",
    }
)


class SchemaValidationError(_SchemaValidationError):
    def __init__(self, *, code: str, field: str | None = None) -> None:
        super().__init__(f"{code} ({field})" if field else code)
        self.code = code
        self.field = field


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Metric = FiniteFloat | Literal["UNKNOWN"]
NonnegativeMetric = Annotated[FiniteFloat, Field(ge=0)] | Literal["UNKNOWN"]
JSONObject = dict[str, JsonValue]
UsableClass = Literal["HISTORICAL_PASS", "INDEPENDENT_OOS"]


class _Strict(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", allow_inf_nan=False, revalidate_instances="always"
    )


class ConstraintItem(_Strict):
    kind: Literal["hedge", "leg", "margin"]
    description: Text


class CandidateReportInputs(_Strict):
    hedge_leg_margin_constraints: list[ConstraintItem]
    known_limitations: Annotated[list[Text], Field(min_length=1, max_length=50)]
    exposure_notes: Text | Literal["UNKNOWN"]
    factor_betas: dict[str, FiniteFloat] | Literal["UNKNOWN"]


class ParityReport(_Strict):
    method: Text
    result: Text
    warmup: Text | Literal["UNKNOWN"] = "UNKNOWN"


class _Graded(_Strict):
    evidence_class: UsableClass
    evidence_grade: Literal["H", "P"]

    @model_validator(mode="after")
    def _grade_matches_class(self) -> Self:
        if self.evidence_grade != evidence_grade(self.evidence_class):
            raise ValueError("evidence_grade does not match evidence_class")
        return self


class _Header(_Graded):
    title: Literal["Candidate Report"]
    warning: Literal["HISTORICAL_PASS (NOT INDEPENDENT_OOS)"] | None


class _Hashes(_Strict):
    spec_hash: str
    code_hash: str


class _Lineage(_Strict):
    identity: JSONObject
    card: JSONObject


class _Parameters(_Strict):
    snapshot: JSONObject


class _Data(_Strict):
    data_manifest_id: str
    data_requirements: list[JSONObject]
    pit_conditions: list[JsonValue]
    oos_window: JSONObject


class _CostColumn(_Strict):
    scenario: str
    round_trip_fee_bp: FiniteFloat
    round_trip_slippage_ticks: FiniteFloat
    one_way_fee_bp: FiniteFloat | None = None
    one_way_slippage_ticks: FiniteFloat | None = None


class _ReferenceCost(_CostColumn):
    decision_eligible: Literal[False]
    informational_only: Literal[True]
    label: Literal["REFERENCE_ONLY_NOT_DECISION_ELIGIBLE"]


class _Costs(_Strict):
    cost_model: Literal["perp:stress/robust_1"]
    execution_mode: Literal["taker", "maker", "multi_leg", "carry"]
    order_type: Literal["TAKER", "MAKER"]
    fill_policy: Literal["NEXT_BAR_CLOSE"]
    tick_bp: Annotated[FiniteFloat, Field(ge=0)]
    primary: _CostColumn
    base: _CostColumn
    reference: _ReferenceCost
    venue_fee_tier: JsonValue
    funding_source: JsonValue
    tick_size_source: JsonValue
    unavailable_metadata: list[str]


class _Trials(_Strict):
    trial_ids: list[str]
    N_raw: int
    N_unique: int
    N_hypothesis: int
    family_N_raw: int
    family_N_unique: int
    family_N_hypothesis: int


class _Attempts(_Strict):
    """In-sample backtests that were started and left no run, so no trial counts them."""

    family: int
    campaign: int
    complete: bool  # False if the campaign has valid runs from before attempts were logged


class _Selection(_Strict):
    adjustment: str
    test_count: int
    limitation: str | None


class _OOS(_Graded):
    effective_disposition: Literal["LIVE_PILOT_READY"]
    evidence_status: Literal["SUPPORTED_IN_SCOPE"]
    released_projection: JSONObject


class _Results(_Strict):
    is_metrics: JSONObject
    is_uncertainty: JSONObject
    trials: _Trials
    attempts_without_run: _Attempts
    oos: _OOS
    selection: _Selection
    window_exposed_before_evaluation: bool | Literal["UNKNOWN"]


class _Performance(_Strict):
    max_drawdown: Metric
    calmar: Metric
    sharpe: Metric
    expected_shortfall: Metric
    recovery_period: NonnegativeMetric


class _Tables(_Strict):
    yearly_returns: dict[str, Metric] | Literal["UNKNOWN"]
    stress_episodes: dict[str, Metric]


# Sections name the entries that repeat what the operator said. Nothing in the ledger confirms them.
class _Exposure(_Strict):
    unverified_operator_input: list[str] = ["factor_betas", "notes"]
    gross: NonnegativeMetric
    net: Metric
    factor_betas: dict[str, FiniteFloat] | Literal["UNKNOWN"]
    notes: Text | Literal["UNKNOWN"]


class _Constraints(_Strict):
    unverified_operator_input: list[str] = ["items"]
    items: list[ConstraintItem]


class _Overlay(_Strict):
    policy: JSONObject | Literal["NONE"]


class _Manifest(_Hashes):
    run_id: str
    seed: int | Literal["UNKNOWN"]
    oos_seed: Literal["UNKNOWN"]
    data_manifest_id: str
    cost_scenario: str


class _Reproduction(_Strict):
    unverified_operator_input: list[str] = ["parity"]
    manifest: _Manifest
    reproduction_command: str
    reproduction_method: str
    parity: ParityReport | Literal["NONE (parity not run)"]


class _Limitations(_Strict):
    unverified_operator_input: list[str] = ["items, except the last"]
    items: Annotated[list[Text], Field(min_length=1, max_length=51)]  # the annotations and one


class _Sections(_Strict):
    card_and_lineage: _Lineage
    code_and_spec_hash: _Hashes
    parameters: _Parameters
    data_dependencies_and_pit: _Data
    execution_mode_and_cost_assumptions: _Costs
    is_and_oos_results_with_evidence_class: _Results
    performance_index_metrics: _Performance
    yearly_and_stress_episode_table: _Tables
    exposures_and_factor_betas: _Exposure
    hedge_leg_margin_constraints: _Constraints
    sizing_overlay: _Overlay
    reproduction_and_parity: _Reproduction
    known_limitations: _Limitations


class _Report(_Strict):
    header: _Header
    sections: _Sections
    manifest: _Manifest


def _reproduction_command(ledger_path: Path, run_id: str) -> str:
    script = (
        "import json, sys; from pathlib import Path; from core.contracts import ZoneId; "
        "from registry.ledger import AppendOnlyLedger; "
        "ledger = AppendOnlyLedger(Path(sys.argv[1]), ZoneId.ZONE_A); ledger.initialize(); "
        "print(json.dumps(ledger.query_events(table='runs', filters={'run_id': sys.argv[2]}), ensure_ascii=False))"
    )
    quoted = ["'" + value.replace("'", "''") + "'" for value in (script, str(ledger_path), run_id)]
    return "uv run python -c " + " ".join(quoted)


def _performance_metric(
    metrics: Mapping[str, Any], uncertainty: Mapping[str, Any], name: str, aliases: tuple[str, ...]
) -> Any:
    """Resolve one report metric from its report name or its Own Judge alias.

    Each name is read from ``metrics`` first, then ``uncertainty``; a name counts as recorded
    when its key is present, even with ``None``. Nothing recorded, or only ``None``, is
    ``UNKNOWN``. Otherwise every recorded name must hold a finite number and all must agree
    (an explicit ``None`` beside a number is a disagreement), or the report fails closed with
    ``ValueError``. A lone non-numeric value is left to the report schema.
    """
    recorded: list[Any] = []
    for key in (name, *aliases):
        if key in metrics:
            recorded.append(metrics[key])
        elif key in uncertainty:
            recorded.append(uncertainty[key])
    known = [value for value in recorded if value is not None]
    if not known:
        return "UNKNOWN"
    first = known[0]
    numeric = isinstance(first, (int, float)) and not isinstance(first, bool)
    if numeric and not finite_number(first):
        raise ValueError(name)
    if len(recorded) == 1:
        return first
    if len(known) != len(recorded) or not all(finite_number(value) for value in known):
        raise ValueError(name)
    if not all(math.isclose(first, other, rel_tol=1e-12, abs_tol=1e-12) for other in known[1:]):
        raise ValueError(name)
    return first


def _count_attempts(
    conn: sqlite3.Connection, card: HypothesisCard, reported: Mapping[str, Any] | None = None
) -> tuple[dict[str, Any], int]:
    """Attempts without a run, and the last run of the campaign that was taken into account.

    Every run in the campaign must carry a unique ``record_idempotency`` row with a valid
    ledger-clock timestamp; otherwise ``SchemaValidationError(code="R_RUN_KEY")`` is raised before
    any report file or ``REPORTED`` row is written and on every resume.

    With ``reported``, a recorded REPORTED event, the counts are those of that moment. Events have
    one order. Runs have their own, so the event names the last run it saw, and the ledger-clock
    times on the event and each run's ``record_idempotency`` row leave a forger no other choice
    (``ValueError``).
    """
    campaign = str(card.campaign_id)
    runs = conn.execute(
        "SELECT seq_id, run_id, execution_status, payload_json FROM runs "
        "WHERE campaign_id = ? ORDER BY seq_id",
        (campaign,),
    ).fetchall()
    recorded_at: dict[int, datetime] = {}
    for item in conn.execute(
        "SELECT ri.row_seq_id, r.run_id, ri.created_at_utc "
        "FROM record_idempotency ri "
        "JOIN runs r ON r.seq_id = ri.row_seq_id "
        "WHERE ri.table_name = 'runs' AND r.campaign_id = ?",
        (campaign,),
    ):
        seq_id = int(item["row_seq_id"])
        label = f"run_id={item['run_id']} seq_id={seq_id}"
        if seq_id in recorded_at:
            raise SchemaValidationError(code="R_RUN_KEY", field=label)
        try:
            recorded_at[seq_id] = utc_time(item["created_at_utc"])
        except (TypeError, ValueError):
            raise SchemaValidationError(code="R_RUN_KEY", field=label) from None
    for row in runs:
        if row["seq_id"] not in recorded_at:
            raise SchemaValidationError(
                code="R_RUN_KEY", field=f"run_id={row['run_id']} seq_id={row['seq_id']}"
            )
    seen = runs[-1]["seq_id"] if runs else 0
    before = None
    if reported is not None:
        before, seen = reported["seq_id"], ledger_payload(reported)[RUNS_SEEN]
        if type(seen) is not int or seen not in {0, *(row["seq_id"] for row in runs)}:
            raise ValueError(RUNS_SEEN)
        at = utc_time(reported["created_at_utc"])
        for row in runs:
            created = recorded_at[row["seq_id"]]
            if created > at if row["seq_id"] <= seen else created < at:
                raise ValueError(RUNS_SEEN)
        runs = [row for row in runs if row["seq_id"] <= seen]
    named = [(row, json.loads(row["payload_json"]).get("is_attempt_id")) for row in runs]
    kept = {attempt for _, attempt in named}
    events = conn.execute(
        "SELECT payload_json FROM events WHERE campaign_id = ? AND event_type = ? "
        "AND (? IS NULL OR seq_id < ?)",
        (campaign, IS_ATTEMPT_EVENT, before, before),
    )
    lost = [
        attempt
        for attempt in (json.loads(row["payload_json"]) for row in events)
        if attempt["attempt_id"] not in kept
    ]
    return {
        "family": sum(attempt["root_id"] == card.root_id for attempt in lost),
        "campaign": len(lost),
        "complete": all(
            attempt is not None for row, attempt in named if row["execution_status"] == "VALID"
        ),
    }, seen


def _document(
    frozen: RecordedFreeze,
    bundle: FrozenBundle13,
    outcome: Mapping[str, Any],
    inputs: CandidateReportInputs,
    parity: ParityReport | None,
    ledger_path: Path,
    attempts: dict[str, Any],
) -> _Report:
    try:
        annotations = CandidateReportInputs.model_validate(inputs)
        card, cohort, evidence = frozen.card, frozen.cohort, frozen.evidence
        card_data = card.model_dump(mode="json")
        estimand = card.primary_estimand
        benchmark = estimand.get("benchmark")
        factors: set[str] = set()
        for declaration in (estimand.get("factors"), benchmark):
            if isinstance(declaration, str):
                factors.add(declaration)
            elif isinstance(declaration, list):
                factors.update(value for value in declaration if isinstance(value, str))
            elif isinstance(declaration, dict):
                factors.update(value for value in declaration if value != "factors")
                names = declaration.get("factors")
                if isinstance(names, list):
                    factors.update(value for value in names if isinstance(value, str))
        betas = annotations.factor_betas
        if isinstance(betas, dict) and not betas.keys() <= factors:
            raise ValueError("factor_betas")
        costs = plain(bundle.costs_and_fill_policy)
        validate_cost_policy(costs)
        klass = outcome["evidence_class"]
        grade = evidence_grade(klass)
        metrics = evidence.metrics
        uncertainty = evidence.uncertainty

        def recorded(name: str) -> Any:
            value = metrics.get(name, uncertainty.get(name))
            return "UNKNOWN" if value is None else value

        stress = metrics.get("stress_episodes", {})
        if not isinstance(stress, dict):
            raise TypeError("stress_episodes")
        yearly = recorded("yearly_returns")
        if isinstance(yearly, dict) and any(
            re.fullmatch(r"[0-9]{4}", key) is None for key in yearly
        ):
            raise ValueError("yearly_returns")
        gross, net = recorded("gross_exposure"), recorded("net_exposure")
        if isinstance(gross, (float, int)) and isinstance(net, (float, int)) and abs(net) > gross:
            raise ValueError("exposures_and_factor_betas")
        hashes = {"spec_hash": bundle.spec_hash, "code_hash": bundle.code_hash}
        run_id = evidence.identity["run_id"]
        manifest = {
            **hashes,
            "run_id": run_id,
            "seed": evidence.identity["seed"]
            if evidence.identity["seed"] is not None
            else "UNKNOWN",
            "data_manifest_id": evidence.identity["data_manifest_id"] or "UNKNOWN",
            "cost_scenario": costs["primary"]["scenario"],
            "oos_seed": "UNKNOWN",
        }
        document = {
            "header": {
                "title": "Candidate Report",
                "evidence_class": klass,
                "evidence_grade": grade,
                "warning": HISTORICAL_BANNER if klass == "HISTORICAL_PASS" else None,
            },
            "sections": {
                "card_and_lineage": {"identity": card_identity(card), "card": card_data},
                "code_and_spec_hash": hashes,
                "parameters": {"snapshot": plain(bundle.parameters)},
                "data_dependencies_and_pit": {
                    "data_manifest_id": manifest["data_manifest_id"],
                    "data_requirements": card_data["data_requirements"],
                    "pit_conditions": [
                        item.get("availability_status", "UNKNOWN")
                        for item in card.data_requirements
                    ],
                    "oos_window": cohort.evaluation_window,
                },
                "execution_mode_and_cost_assumptions": costs,
                "is_and_oos_results_with_evidence_class": {
                    "is_metrics": metrics,
                    "is_uncertainty": uncertainty,
                    "trials": evidence.identity["trials"],
                    "attempts_without_run": attempts,
                    "oos": {
                        "effective_disposition": outcome["to_state"],
                        "evidence_status": outcome["evidence_status"],
                        "evidence_class": klass,
                        "evidence_grade": grade,
                        "released_projection": outcome["handoff"]["payload"]["released_projection"],
                    },
                    "selection": {
                        "adjustment": cohort.adjustment,
                        "test_count": cohort.test_count,
                        "limitation": "The cohort applied no selection-bias correction."
                        if cohort.adjustment == "NONE"
                        else None,
                    },
                    "window_exposed_before_evaluation": cohort.evidence_scope.get(
                        "window_exposed_before_evaluation", "UNKNOWN"
                    ),
                },
                "performance_index_metrics": {
                    name: _performance_metric(metrics, uncertainty, name, aliases)
                    for name, aliases in PERFORMANCE_ALIASES
                },
                "yearly_and_stress_episode_table": {
                    "yearly_returns": yearly,
                    "stress_episodes": {
                        name: "UNKNOWN" if stress.get(name) is None else stress[name]
                        for name in read_factsheet()["stress_episodes"]
                    },
                },
                "exposures_and_factor_betas": {
                    "gross": gross,
                    "net": net,
                    "factor_betas": betas,
                    "notes": annotations.exposure_notes,
                },
                "hedge_leg_margin_constraints": {"items": annotations.hedge_leg_margin_constraints},
                "sizing_overlay": {
                    "policy": plain(bundle.parameters.get("sizing_overlay", "NONE"))
                },
                "reproduction_and_parity": {
                    "manifest": manifest,
                    "reproduction_command": _reproduction_command(ledger_path, run_id),
                    "reproduction_method": (
                        "Recover the recorded Stage 3 configuration by run_id, verify both hashes, "
                        "and replay its manifest, seed, window and cost scenario."
                    ),
                    "parity": parity if parity is not None else "NONE (parity not run)",
                },
                "known_limitations": {
                    "items": [*annotations.known_limitations, SURVIVOR_LIMITATION]
                },
            },
            "manifest": manifest,
        }
        return _Report.model_validate(document)
    except (ValidationError, TypeError, ValueError, OverflowError, FreezeApprovalError) as exc:
        field = (
            ".".join(map(str, exc.errors()[0]["loc"]))
            if isinstance(exc, ValidationError)
            else str(exc)
        )
        raise SchemaValidationError(code="R_SCHEMA", field=field) from None


def _read_template() -> str:
    try:
        raw = TEMPLATE_PATH.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(raw).hexdigest() != TEMPLATE_SHA256:
            raise ValueError("Template digest mismatch")
        return raw.decode("utf-8")
    except (OSError, ValueError):
        raise SchemaValidationError(code="R_TEMPLATE") from None


def check_rendering(rendered: str, evidence_class: str) -> None:
    lines = rendered.splitlines()
    header = ["# Candidate Report", f"Evidence class: {evidence_class}"]
    historical = evidence_class == "HISTORICAL_PASS"
    if historical:
        header.append(HISTORICAL_BANNER)
    try:
        grade_line = GRADE_PREFIX + evidence_grade(evidence_class)
    except ValueError:
        raise SchemaValidationError(code="R_RENDER") from None
    headings = [line for line in lines if re.match(r"^\s*#{1,2}(?:\s|$)", line)]
    if (
        lines[: len(header)] != header
        # The template's first line, right after the blank line closing the header, and
        # nowhere else in the document (not in a section body or fenced block either).
        or lines[len(header) : len(header) + 2] != ["", grade_line]
        or rendered.count(GRADE_PREFIX.strip()) != 1
        or headings != ["# Candidate Report", *(f"## {name}" for name in REQUIRED_REPORT_FIELDS)]
        or re.search(r"<!--|-->|<(?:details|div|span|style)\b", rendered, re.IGNORECASE)
        or (
            historical
            and (rendered.count(HISTORICAL_BANNER) != 1 or rendered.count("INDEPENDENT_OOS") != 1)
        )
        or (not historical and "HISTORICAL_PASS" in rendered)
    ):
        raise SchemaValidationError(code="R_RENDER")


def _render(document: _Report) -> tuple[str, str]:
    data = document.model_dump(mode="json")
    environment = Environment(
        undefined=StrictUndefined, autoescape=False, keep_trailing_newline=True
    )
    environment.filters["pretty"] = lambda value: json.dumps(
        value, ensure_ascii=False, indent=2, allow_nan=False
    )
    try:
        body = environment.from_string(_read_template()).render(
            fields=REQUIRED_REPORT_FIELDS,
            header=data["header"],
            sections=data["sections"],
        )
    except TemplateError:
        raise SchemaValidationError(code="R_TEMPLATE") from None
    klass = document.header.evidence_class
    header = f"# Candidate Report\nEvidence class: {klass}\n"
    if document.header.warning is not None:
        header += document.header.warning + "\n"
    rendered = header + "\n" + body
    check_rendering(rendered, klass)
    return rendered, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _ready_outcome(
    ledger: AppendOnlyLedger, frozen: RecordedFreeze, anchors: TrustAnchors, at: datetime
) -> tuple[dict[str, Any], str, datetime]:
    rows = versioned_events(ledger, OUTCOME_EVENT_TYPE, frozen.card.card_id, frozen.card.version)
    if len(rows) != 1:
        raise SchemaValidationError(code="R_OUTCOME_COUNT")
    row = rows[0]
    try:
        recorded_at = utc_time(row["event_timestamp_utc"])
        handoff = verify_freeze_handoff(
            ledger_payload(row)["handoff"],
            anchors=anchors,
        )
        expected = outcome_payload(frozen, handoff, recorded_at)
        if not outcome_matches(row, frozen.card, expected):
            raise ValueError("Outcome is not the one its handoff supports")
    except (FreezeApprovalError, HandoffInvalidError, KeyError, ValueError, TypeError):
        raise SchemaValidationError(code="R_OUTCOME") from None
    if expected["to_state"] != "LIVE_PILOT_READY":
        raise SchemaValidationError(code="R_OUTCOME_NOT_READY")
    if at < recorded_at:
        raise SchemaValidationError(code="R_CLOCK")
    return expected, row["event_id"], recorded_at


Renderer = Callable[[CandidateReportInputs, ParityReport | None, dict[str, Any]], tuple[str, str]]


def _event_key(event_type: str, card: HypothesisCard) -> str:
    return f"own_{event_type.lower()}:{card.card_id}:{card.version}"


def _require_own_event(
    row: Mapping[str, Any],
    card: HypothesisCard,
    event_type: str,
    payload: Mapping[str, Any],
    *,
    since: datetime,
    until: datetime,
) -> datetime:
    """Return the event's time, or raise ``ValueError`` unless ``_publication`` writes it so."""
    key = _event_key(event_type, card)
    recorded_at = utc_time(row["event_timestamp_utc"])
    if (
        any(
            row[column] != value
            for column, value in {
                "event_id": key,
                "idempotency_key": key,
                "actor": REPORT_ACTOR,
                "policy_version": FREEZE_POLICY_VERSION,
                "campaign_id": str(card.campaign_id),
                "silo": card.silo.value,
                "spec_hash": compute_spec_hash(card),
            }.items()
        )
        or not fixed_columns_match(row)
        or ledger_payload(row) != payload
        or not since <= recorded_at <= until
    ):
        raise ValueError(f"Unexpected {event_type} event")
    return recorded_at


def _published(
    ledger: AppendOnlyLedger,
    card: HypothesisCard,
    prior: list[dict[str, Any]],
    common: Mapping[str, Any],
    render: Renderer,
    *,
    since: datetime,
    until: datetime,
) -> tuple[Path, datetime]:
    """Accept an earlier publication only if this ledger's evidence yields the same files.

    An event and two files with matching digests prove nothing about who wrote them, so the
    report is rendered again, with the attempts counted as of the event. Only what the ledger
    cannot supply is read from the published sidecar: the operator's annotations and the parity
    note, which the report labels as unverified.
    """
    try:
        if len(prior) != 1:
            raise ValueError("Expected one REPORTED event")
        stored = ledger_payload(prior[0])
        files = {
            name: stored[name]
            for name in ("md_path", "json_path", "md_sha256", "json_sha256", RUNS_SEEN)
        }
        reported_at = _require_own_event(
            prior[0], card, "REPORTED", {**common, **files}, since=since, until=until
        )
        with ledger.snapshot() as conn:
            attempts, _ = _count_attempts(conn, card, prior[0])
        result, sidecar = Path(files["md_path"]), Path(files["json_path"])
        if (
            not result.is_absolute()
            or result.suffix.lower() != ".md"
            or sidecar != result.with_suffix(".json")
        ):
            raise ValueError("Unexpected report paths")
        require_zone_a(ledger, result, sidecar)
    except (KeyError, OSError, TypeError, ValueError):
        raise SchemaValidationError(code="R_REPORTED_EVENT") from None
    try:
        raw = (result.read_bytes(), sidecar.read_bytes())
        if [hashlib.sha256(content).hexdigest() for content in raw] != [
            files["md_sha256"],
            files["json_sha256"],
        ]:
            raise ValueError("Published report changed")
    except (OSError, ValueError):
        raise SchemaValidationError(code="R_PUBLISHED_TAMPERED") from None
    try:
        sections = _Report.model_validate_json(raw[1]).sections
        exposure = sections.exposures_and_factor_betas
        parity = sections.reproduction_and_parity.parity
        rebuilt = render(
            CandidateReportInputs(
                hedge_leg_margin_constraints=sections.hedge_leg_margin_constraints.items,
                known_limitations=sections.known_limitations.items[:-1],  # SURVIVOR_LIMITATION
                exposure_notes=exposure.notes,
                factor_betas=exposure.factor_betas,
            ),
            parity if isinstance(parity, ParityReport) else None,
            attempts,
        )
        if tuple(text.encode("utf-8") for text in rebuilt) != raw:
            raise ValueError("Published report is not what the ledger supports")
    except (SchemaValidationError, ValueError):
        raise SchemaValidationError(code="R_PUBLISHED_CONTENT") from None
    return result, reported_at


def _is_file_with(path: Path, content: bytes) -> bool:
    return (
        not path.is_symlink()
        and path.is_file()
        and path.stat().st_size == len(content)
        and path.read_bytes() == content
    )


def _place(staged: Path, path: Path) -> None:
    """Give a complete file its final name in one step, or fail if that name is taken."""
    try:
        if sys.platform == "win32":
            os.rename(staged, path)  # never replaces on Windows
        else:
            os.link(staged, path)
    except FileExistsError:
        raise SchemaValidationError(code="R_PATH_EXISTS") from None


def _publication(
    ledger: AppendOnlyLedger,
    card: HypothesisCard,
    md_path: Path,
    rendered: tuple[str, str],
    counted: tuple[dict[str, Any], int],
    render: Renderer,
    outcome_id: str,
    outcome_at: datetime,
    now: datetime,
) -> Path:
    at = stamp(now)
    prior = versioned_events(ledger, "REPORTED", card.card_id, card.version)
    common = {"card_id": card.card_id, "card_version": card.version, "outcome_event_id": outcome_id}
    following = versioned_events(ledger, "NEXT_RESEARCH", card.card_id, card.version)
    if prior:
        result, reported_at = _published(
            ledger, card, prior, common, render, since=outcome_at, until=now
        )
        if following:
            try:
                if len(following) != 1:
                    raise ValueError("Expected one NEXT_RESEARCH event")
                _require_own_event(
                    following[0], card, "NEXT_RESEARCH", common, since=reported_at, until=now
                )
            except (TypeError, ValueError):
                raise SchemaValidationError(code="R_NEXT_RESEARCH") from None
    elif following:  # NEXT_RESEARCH is only ever written after REPORTED
        raise SchemaValidationError(code="R_NEXT_RESEARCH")
    else:
        result = md_path.absolute()
        sidecar = result.with_suffix(".json")
        files = (result, sidecar)
        temporary: list[Path] = []
        owned: list[Path] = []
        try:
            if result.suffix.lower() != ".md":
                raise SchemaValidationError(code="R_PATH_SUFFIX")
            contents = [text.encode("utf-8") for text in rendered]
            # A process that died before REPORTED leaves its files. Exactly those are kept.
            absent = []
            for path, content in zip(files, contents, strict=True):
                if not os.path.lexists(path):
                    absent.append((path, content))
                elif not _is_file_with(path, content):
                    raise SchemaValidationError(code="R_PATH_EXISTS")
            for path, content in absent:
                with NamedTemporaryFile(
                    dir=path.parent, prefix=".own-report-", delete=False
                ) as stream:
                    temporary.append(Path(stream.name))
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
            for staged, (path, _) in zip(temporary, absent, strict=True):
                _place(staged, path)
                owned.append(path)

            def unmoved(conn: sqlite3.Connection) -> None:
                if _count_attempts(conn, card) != counted:
                    raise SchemaValidationError(code="R_ATTEMPTS_MOVED")

            append_card_event(
                ledger,
                card,
                event_type="REPORTED",
                actor=REPORT_ACTOR,
                at=at,
                key=_event_key("REPORTED", card),
                payload={
                    **common,
                    "md_path": str(result),
                    "json_path": str(sidecar),
                    "md_sha256": hashlib.sha256(contents[0]).hexdigest(),
                    "json_sha256": hashlib.sha256(contents[1]).hexdigest(),
                    RUNS_SEEN: counted[1],
                },
                guard=unmoved,
            )
        except BaseException:
            for path in owned:
                path.unlink(missing_ok=True)
            raise
        finally:
            for path in temporary:
                path.unlink(missing_ok=True)

    if not following:
        append_card_event(
            ledger,
            card,
            event_type="NEXT_RESEARCH",
            actor=REPORT_ACTOR,
            at=at,
            key=_event_key("NEXT_RESEARCH", card),
            payload=common,
        )
    return result


def build_candidate_report(
    *,
    zone_a_ledger: AppendOnlyLedger,
    card: HypothesisCard,
    frozen_bundle: FrozenBundle13,
    report_inputs: CandidateReportInputs,
    parity_report: ParityReport | None,
    trust_anchors_path: Path,
    out_md_path: Path,
    clock: Clock = system_clock,
) -> Path:
    require_zone_a(zone_a_ledger, trust_anchors_path, out_md_path, out_md_path.with_suffix(".json"))
    with exclusive_file_lock(card_lock(zone_a_ledger, card.card_id, card.version)):
        anchors = load_trust_anchors(trust_anchors_path)
        frozen = read_frozen(zone_a_ledger, frozen_bundle, anchors)
        recorded = card_identity(frozen.card)
        supplied = card_identity(card)
        field = next((key for key, value in recorded.items() if supplied[key] != value), None)
        if field is not None or canonical_json_hash(card) != canonical_json_hash(frozen.card):
            raise SchemaValidationError(code="R_CARD_IDENTITY", field=field or "card")
        at = clock()
        outcome, outcome_id, outcome_at = _ready_outcome(zone_a_ledger, frozen, anchors, at)

        def render(
            inputs: CandidateReportInputs, parity: ParityReport | None, attempts: dict[str, Any]
        ) -> tuple[str, str]:
            return _render(
                _document(
                    frozen, frozen_bundle, outcome, inputs, parity, zone_a_ledger.db_path, attempts
                )
            )

        with zone_a_ledger.snapshot() as conn:
            counted = _count_attempts(conn, frozen.card)
        return _publication(
            zone_a_ledger,
            frozen.card,
            out_md_path,
            render(report_inputs, parity_report, counted[0]),
            counted,
            render,
            outcome_id,
            outcome_at,
            at,
        )
