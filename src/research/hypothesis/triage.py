"""Deterministic P0-07 triage of Hypothesis Cards (09 §3.4; F03, F04, R-19, R-30, UD-01).

Fixed order: (1) Card validation, (2) objective HARD_BLOCK, (3) soft type-aware cost
diagnosis, (4) EXACT_DUPLICATE and NEAR_DUPLICATE, (5) five-class classification by ordered rules, (6) READY /
REPLICATION selection up to M, (7) one Random Audit and one Disagreement Audit.

Classification is a cascade of explicit rules; no points are added up and no LLM
self-rating is read. Reviewer comments are used only to pick the Disagreement Audit.
Cards that are not selected are recorded as DEFERRED in the batch ledger event and are
never held for later reactivation (UD-01): a later attempt needs a new Card.

Cost item naming used by the soft diagnosis (``cost_feasibility.items``):
``gross*`` items are expected gross PnL and ``cost*`` items are expected costs, both per
period on the capital base of ``cost_feasibility.basis`` and in one shared unit. Items whose
name contains ``fee`` with a ``bp`` unit are fee-rate assumptions checked against the
Factsheet fee floor.
"""

from __future__ import annotations

import json
import math
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Final, Literal

from core.clock import utc_now_iso
from core.contracts import OwnLifecycleState, TriageClass, canonical_json_hash
from core.exceptions import PolicyViolationError
from core.schemas import HypothesisCard, LedgerEvent, ResearchMandate
from registry.ledger import AppendOnlyLedger
from research.hypothesis.card_validator import validate_hypothesis_card
from research.hypothesis.registration import (
    MandatePolicy,
    compute_eval_contract_hash,
    compute_spec_hash,
    resolve_mandate_policy,
)
from research.hypothesis.similarity import Idea, idea_of
from research.requirements import listed

__all__ = ["CostDiagnosis", "DeterministicTriageEngine", "TriageDecision", "diagnose_cost"]

TRIAGE_BATCH_EVENT: Final = "TRIAGE_BATCH"
_ACTOR: Final = "research.hypothesis.triage"
_NODE_ID: Final = "local_researcher"
_QUERY_LIMIT: Final = 100_000

_UNIT_SECONDS: Final = {
    "ms": 0.001,
    "s": 1.0,
    "sec": 1.0,
    "secs": 1.0,
    "second": 1.0,
    "seconds": 1.0,
    "m": 60.0,
    "min": 60.0,
    "mins": 60.0,
    "minute": 60.0,
    "minutes": 60.0,
    "h": 3600.0,
    "hr": 3600.0,
    "hrs": 3600.0,
    "hour": 3600.0,
    "hours": 3600.0,
    "d": 86400.0,
    "day": 86400.0,
    "days": 86400.0,
    "w": 604800.0,
    "week": 604800.0,
    "weeks": 604800.0,
}
_DURATION: Final = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-z]+)\s*$", re.IGNORECASE)
# Fee-rate units: the leg they price and their size in bp.
_FEE_UNITS: Final = {
    **dict.fromkeys(("bp", "bps", "bp_one_way", "one_way_bp", "bps_one_way"), ("one_way", 1.0)),
    **dict.fromkeys(("bp_round_trip", "round_trip_bp", "bps_round_trip"), ("round_trip", 1.0)),
    **dict.fromkeys(("pct_one_way", "percent_one_way"), ("one_way", 100.0)),
}
_LATENCY_KEYS: Final = {"latency_ms": 0.001, "latency_seconds": 1.0, "decision_latency_ms": 0.001}

# Data availability: readiness level for selection ordering, else probe or hard block.
_READY_LEVEL: Final = {"PIT_VERIFIED": 2, "AVAILABLE": 1, "READY": 1}
_PROBE_STATUSES: Final = frozenset({"PARTIAL", "UNKNOWN", "UNVERIFIED", "PROXY_ONLY"})
_MISSING_STATUSES: Final = frozenset({"MISSING", "UNAVAILABLE", "NOT_AVAILABLE", "NOT_PIT"})

_CostType = Literal["ALWAYS_ON", "EVENT", "CROSS_SECTIONAL", "CARRY", "ARBITRAGE"]
_EXPECTED_METHOD: Final[dict[str, str]] = {
    "ALWAYS_ON": "UNCONDITIONAL",
    "EVENT": "EVENT_STUDY",
    "CROSS_SECTIONAL": "RANK_SPREAD",
    "CARRY": "NET_CARRY",
    "ARBITRAGE": "EXECUTABLE_GAP",
}
_EXECUTION_CANDIDATES: Final = frozenset({TriageClass.READY, TriageClass.REPLICATION})
_AUDIT_ELIGIBLE: Final = frozenset(
    {TriageClass.READY, TriageClass.REPLICATION, TriageClass.PROBE_REQUIRED}
)
# Hard-block precedence when several apply: an execution impossibility cannot be cured by
# new data, and missing data cannot be cured by a policy change.
_BLOCK_ORDER: Final = (
    OwnLifecycleState.BLOCKED_EXECUTION,
    OwnLifecycleState.BLOCKED_DATA,
    OwnLifecycleState.BLOCKED_POLICY,
)


@dataclass(frozen=True)
class TriageDecision:
    card_id: str
    triage_class: TriageClass
    next_lifecycle_state: OwnLifecycleState
    reason: str
    estimated_validation_cost: float
    is_exact_duplicate: bool
    is_random_audit_selected: bool = False
    is_disagreement_audit_selected: bool = False


@dataclass(frozen=True)
class CostDiagnosis:
    """Soft, type-aware cost plausibility (09 §3.4 step 3); never a hard block by itself."""

    cost_type: str
    expected_method: str
    declared_method: str
    status: Literal["PLAUSIBLE", "IMPLAUSIBLE", "UNKNOWN"]
    gross_to_cost_ratio: float | None
    gross_provenance: str | None
    note: str


@dataclass
class _Assessment:
    card: HypothesisCard
    index: int
    triage_class: TriageClass
    state: OwnLifecycleState
    reasons: list[str]
    compute: float
    cost_key: tuple[float, float, float]
    readiness: int
    route: str
    family: str
    crowded: bool
    duplicate: bool = False
    idea: Idea | None = None
    near_copy: bool = False
    spec_hash: str | None = None
    diagnosis: CostDiagnosis | None = None
    selected: bool = False
    random_audit: bool = False
    disagreement_audit: bool = False
    notes: list[str] = field(default_factory=list)


def duration_seconds(value: object) -> float | None:
    """Seconds of ``4h`` or of a bare number of seconds, else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) and value >= 0 else None
    if not isinstance(value, str):
        return None
    match = _DURATION.match(value)
    if match is None:
        return None
    unit = _UNIT_SECONDS.get(match.group(2).lower())
    return None if unit is None else float(match.group(1)) * unit


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _or_inf(value: float | None) -> float:
    return math.inf if value is None else value


def _fee_rate_bp(unit: str, value: float) -> tuple[str, float] | None:
    """Return ``("one_way"|"round_trip", bp)`` for a fee-rate unit, else None."""
    known = _FEE_UNITS.get(unit.strip().lower().replace("-", "_").replace(" ", "_"))
    return None if known is None else (known[0], value * known[1])


def _cost_type(card: HypothesisCard) -> _CostType:
    order_type = card.cost_feasibility.basis.get("order_type")
    if "A2" in card.profiles or order_type == "CARRY":
        return "CARRY"
    if card.lane == "L3" or card.cost_feasibility.method == "EXECUTABLE_GAP":
        return "ARBITRAGE"
    if card.activation_regime in ("EVENT_WINDOW", "CONDITIONAL_STRESS"):
        return "EVENT"
    if "A3" in card.profiles:
        return "CROSS_SECTIONAL"
    return "ALWAYS_ON"


def diagnose_cost(card: HypothesisCard) -> CostDiagnosis:
    """Compare gross PnL with cost using the method that fits the Card's return structure.

    An event, stress or carry Card is never judged on an unconditional (ALWAYS_ON)
    cost-to-move ratio: a mismatched method yields UNKNOWN (probe), not IMPLAUSIBLE.
    """
    cost_type = _cost_type(card)
    expected = _EXPECTED_METHOD[cost_type]
    declared = card.cost_feasibility.method

    def unknown(note: str, ratio: float | None = None) -> CostDiagnosis:
        return CostDiagnosis(cost_type, expected, declared, "UNKNOWN", ratio, None, note)

    if declared != expected:
        return unknown(f"{declared} figures do not apply to {cost_type}; needs {expected}")
    items = card.cost_feasibility.items
    gross = [item for item in items if item.name.strip().lower().startswith("gross")]
    costs = [item for item in items if item.name.strip().lower().startswith("cost")]
    if not gross or not costs:
        return unknown("gross and cost items are both required")
    if len({item.unit.strip() for item in (*gross, *costs)}) != 1:
        return unknown("gross and cost items use different units")
    if any(item.value is None or item.provenance == "UNKNOWN" for item in (*gross, *costs)):
        return unknown("a gross or cost figure is missing or of UNKNOWN provenance")
    gross_total = math.fsum(item.value for item in gross if item.value is not None)
    cost_total = math.fsum(item.value for item in costs if item.value is not None)
    if not math.isfinite(gross_total) or not math.isfinite(cost_total) or cost_total <= 0:
        return unknown("expected cost must be a positive finite figure")
    ratio = gross_total / cost_total
    if not math.isfinite(ratio):
        return unknown("gross-to-cost ratio is not finite")
    provenance = "MEASURED" if all(i.provenance == "MEASURED" for i in gross) else "ASSUMPTION"
    status: Literal["PLAUSIBLE", "IMPLAUSIBLE"] = "PLAUSIBLE" if ratio >= 1.0 else "IMPLAUSIBLE"
    return CostDiagnosis(
        cost_type,
        expected,
        declared,
        status,
        ratio,
        provenance,
        f"{expected} gross/cost ratio {ratio:.4g} ({provenance})",
    )


class DeterministicTriageEngine:
    """P0-07 five-class triage against a real Zone A ledger and the silo Factsheet."""

    def __init__(self, factsheet: dict[str, Any], ledger: AppendOnlyLedger) -> None:
        if not isinstance(ledger, AppendOnlyLedger):
            raise TypeError(f"ledger must be an AppendOnlyLedger, got {type(ledger).__name__}")
        if not isinstance(factsheet, Mapping):
            raise TypeError("factsheet must be a mapping")
        models = factsheet.get("cost_models")
        primary_key = factsheet.get("stage_3_primary")
        if not isinstance(models, Mapping) or not isinstance(primary_key, str):
            raise TypeError("factsheet needs cost_models and stage_3_primary")
        primary = models.get(primary_key)
        if not isinstance(primary, Mapping) or not isinstance(primary.get("scenario"), str):
            raise TypeError(f"factsheet stage_3_primary {primary_key!r} has no scenario")
        floors = [
            _number(profile.get("one_way_fee_bp"))
            for profile in models.values()
            if isinstance(profile, Mapping)
            and "one_way_fee_bp" in profile
            and not profile.get("informational_only")
            and profile.get("decision_eligible") is not False
        ]
        known = [floor for floor in floors if floor is not None]
        if not known:
            raise ValueError("factsheet has no decision-eligible fee profile for the cost floor")
        maker = models.get("maker")
        self._ledger: Final = ledger
        self._primary_scenario: Final[str] = primary["scenario"]
        self._fee_floor_one_way_bp: Final = min(known)
        self._maker_capability: Final = isinstance(maker, Mapping) and (
            maker.get("capability_available") is True
        )

    def requirements(self, policy: MandatePolicy) -> list[str]:
        """The mandate and Factsheet rules of ``triage_batch`` in words, for the Card prompt."""
        focus, mandate = policy.focus, policy.mandate
        floor = self._fee_floor_one_way_bp
        methods = ", ".join(f"{kind} uses {method}" for kind, method in _EXPECTED_METHOD.items())
        minimum_fees = ", ".join(
            f"{(floor if leg == 'one_way' else 2.0 * floor) / scale:g} {unit}"
            for unit, (leg, scale) in _FEE_UNITS.items()
        )
        maker = [] if self._maker_capability else ["order_type MAKER is blocked: no maker fills."]
        return [
            f"silo is {mandate.silo.value}; lane is one of: {listed(policy.lanes)}.",
            (
                "primary_estimand.horizon is a number and one unit, such as 4h (units: "
                f"{', '.join(_UNIT_SECONDS)}), and is at least {focus.min_horizon_seconds:g} s."
            ),
            (
                "data_requirements lists every dataset used, each entry with dataset (one of: "
                f"{listed(mandate.allowed_dataset_ids)}) and availability_status; "
                f"{listed(_READY_LEVEL)} are ready, {listed(_PROBE_STATUSES)} need a probe, "
                f"{listed(_MISSING_STATUSES)} block the Card."
            ),
            (
                f"A data_requirements latency ({', '.join(_LATENCY_KEYS)}) below "
                f"{focus.latency_competition_max_seconds:g} s is blocked."
            ),
            *maker,
            (
                "A cost item whose name contains fee is blocked below the Factsheet fee, which in "
                f"each unit is {minimum_fees}. So 0.01 pct_one_way is only 1 bp."
            ),
            (
                "The cost check needs cost_feasibility.method to fit the Card type: "
                f"{methods}. The first match decides the type: CARRY for profile A2 or order_type "
                "CARRY; ARBITRAGE for lane L3 or method EXECUTABLE_GAP; EVENT for "
                "activation_regime EVENT_WINDOW or CONDITIONAL_STRESS; CROSS_SECTIONAL for "
                "profile A3; otherwise ALWAYS_ON."
            ),
            (
                "The cost check also needs one item whose name starts with gross and one whose "
                "name starts with cost, both in the same unit. Never invent a value: use null "
                "with provenance UNKNOWN when there is no basis for a number."
            ),
            "budget_estimate.compute is a non-negative number (relative validation cost).",
        ]

    # ------------------------------------------------------------------ ledger lookups
    def _registered_specs(self, campaign_id: str, eval_contract_hash: str) -> set[str]:
        rows = self._ledger.query_events(
            table="cards", filters={"campaign_id": campaign_id}, limit=_QUERY_LIMIT
        )
        specs: set[str] = set()
        for row in rows:
            payload = _json_object(row.get("payload_json"))
            lock = payload.get("lock")
            if isinstance(lock, Mapping) and lock.get("eval_contract_hash") == eval_contract_hash:
                specs.add(str(row["spec_hash"]))
        return specs

    def tested_ideas(self, campaign_id: str) -> list[tuple[str, Idea]]:
        """The root and the idea of every Card this campaign registered."""
        rows = self._ledger.query_events(
            table="cards", filters={"campaign_id": campaign_id}, limit=_QUERY_LIMIT
        )
        ideas = []
        for row in rows:
            card = _json_object(row.get("payload_json")).get("card")
            idea = idea_of(card) if isinstance(card, Mapping) else None
            if idea is not None:
                ideas.append((str(row["root_id"]), idea))
        return ideas

    @staticmethod
    def _defer_near_copy(item: _Assessment, source: str) -> None:
        item.near_copy = True
        item.triage_class, item.state = TriageClass.DEFERRED, OwnLifecycleState.DEFERRED
        item.reasons = [f"NEAR_DUPLICATE of {source}: {item.idea}; recorded only"]

    def _crowded_cells(self, silo: str) -> set[tuple[str, str, str, str]]:
        rows = self._ledger.query_events(
            table="map_cells", filters={"silo": silo, "label": "CROWDED"}, limit=_QUERY_LIMIT
        )
        return {
            (
                str(row["mechanism_family"]),
                str(row["data_category"]),
                str(row["horizon_bucket"]),
                str(row["representation"]),
            )
            for row in rows
        }

    # ------------------------------------------------------------------ steps 1-5
    def _hard_blocks(
        self, card: HypothesisCard, policy: MandatePolicy, horizon: float | None
    ) -> list[tuple[OwnLifecycleState, str]]:
        mandate = policy.mandate
        latency_limit = policy.focus.latency_competition_max_seconds
        blocks: list[tuple[OwnLifecycleState, str]] = []
        execution = OwnLifecycleState.BLOCKED_EXECUTION
        if horizon is not None and horizon < latency_limit:
            blocks.append(
                (execution, f"R-19 latency competition: horizon {horizon:g}s < {latency_limit:g}s")
            )
        for requirement in card.data_requirements:
            for key, scale in _LATENCY_KEYS.items():
                value = _number(requirement.get(key))
                if value is not None and value * scale < latency_limit:
                    blocks.append(
                        (
                            execution,
                            (
                                f"R-19 latency competition: {key}={value:g} on "
                                f"{requirement.get('dataset')!r}"
                            ),
                        )
                    )
        order_type = card.cost_feasibility.basis.get("order_type")
        if order_type == "MAKER" and not self._maker_capability:
            blocks.append(
                (
                    execution,
                    (
                        "maker fills assumed but the Factsheet has no maker "
                        "fill capability (BLOCKED_CAPABILITY)"
                    ),
                )
            )
        floor = self._fee_floor_one_way_bp
        for item in card.cost_feasibility.items:
            if "fee" not in item.name.lower() or item.value is None:
                continue
            rate = _fee_rate_bp(item.unit, item.value)
            if rate is None:
                continue
            leg, bp = rate
            minimum = floor if leg == "one_way" else 2.0 * floor
            if bp < minimum:
                blocks.append(
                    (
                        execution,
                        (
                            f"objective cost floor: {item.name}={bp:g}bp {leg} below the "
                            f"Factsheet minimum {minimum:g}bp"
                        ),
                    )
                )
        for requirement in card.data_requirements:
            status = str(requirement.get("availability_status", "")).strip().upper()
            if status in _MISSING_STATUSES:
                blocks.append(
                    (
                        OwnLifecycleState.BLOCKED_DATA,
                        f"data {requirement.get('dataset')!r} is {status} (PIT/availability)",
                    )
                )
        policy_block = OwnLifecycleState.BLOCKED_POLICY
        if card.silo is not mandate.silo:
            blocks.append((policy_block, f"silo {card.silo.value} outside mandate"))
        if card.campaign_id is not None and card.campaign_id != mandate.campaign_id:
            blocks.append((policy_block, f"campaign {card.campaign_id!r} outside mandate"))
        if card.lane not in policy.lanes:
            blocks.append((policy_block, f"lane {card.lane!r} outside mandate {policy.lanes}"))
        for requirement in card.data_requirements:
            dataset = requirement.get("dataset")
            if dataset not in mandate.allowed_dataset_ids:
                blocks.append((policy_block, f"dataset {dataset!r} not allowed by mandate"))
        minimum = policy.focus.min_horizon_seconds
        if horizon is not None and latency_limit <= horizon < minimum:
            blocks.append(
                (policy_block, f"horizon {horizon:g}s below mandate minimum {minimum:g}s")
            )
        return blocks

    def _assess(
        self,
        card: HypothesisCard,
        index: int,
        policy: MandatePolicy,
        registered: set[str],
        seen_specs: set[str],
        crowded_cells: set[tuple[str, str, str, str]],
        tested: Sequence[tuple[str, Idea]],
    ) -> _Assessment:
        # 1. schema / Card validation (before any field is read for ordering)
        ok, invalid = validate_hypothesis_card(card)
        if not ok:
            return _Assessment(
                card=card,
                index=index,
                triage_class=TriageClass.HARD_BLOCK,
                state=OwnLifecycleState.INVALID,
                reasons=invalid,
                compute=math.inf,
                cost_key=(math.inf, math.inf, math.inf),
                readiness=0,
                route="",
                family="",
                crowded=False,
            )
        budget = card.budget_estimate if isinstance(card.budget_estimate, Mapping) else {}
        compute = _number(budget.get("compute"))
        cells = _number(budget.get("search_cells"))
        tokens = _number(budget.get("tokens"))
        cell = card.map_cell if isinstance(card.map_cell, Mapping) else {}
        cell_key = tuple(
            str(cell.get(k, ""))
            for k in ("mechanism_family", "data_category", "horizon_bucket", "representation")
        )
        statuses = [
            str(requirement.get("availability_status", "")).strip().upper()
            for requirement in card.data_requirements
        ]
        levels = [_READY_LEVEL.get(status, 0) for status in statuses]
        item = _Assessment(
            card=card,
            index=index,
            triage_class=TriageClass.READY,
            state=OwnLifecycleState.TRIAGED,
            reasons=[],
            compute=math.inf if compute is None else compute,
            cost_key=(_or_inf(compute), _or_inf(cells), _or_inf(tokens)),
            readiness=min(levels) if levels else 0,
            route="" if card.slot is None else str(card.slot),
            family=str(cell.get("mechanism_family", "")),
            crowded=cell.get("label") == "CROWDED" or cell_key in crowded_cells,
        )
        if compute is None:
            item.notes.append("budget_estimate.compute missing: validation cost unknown")

        # 2. objective hard blocks
        estimand = card.primary_estimand
        horizon = (
            duration_seconds(estimand.get("horizon")) if isinstance(estimand, Mapping) else None
        )
        blocks = self._hard_blocks(card, policy, horizon)
        if blocks:
            states = {state for state, _ in blocks}
            item.triage_class = TriageClass.HARD_BLOCK
            item.state = next(state for state in _BLOCK_ORDER if state in states)
            item.reasons = [f"HARD_BLOCK {state.value}: {text}" for state, text in blocks]
            return item

        # 3. soft, type-aware cost diagnosis
        item.diagnosis = diagnose_cost(card)

        # 4. exact duplicate (same executable spec and evaluation contract)
        replication = card.novelty_claim.get("replication") is True
        item.spec_hash = compute_spec_hash(card)
        if not replication and (item.spec_hash in registered or item.spec_hash in seen_specs):
            item.duplicate = True
            item.triage_class, item.state = TriageClass.DEFERRED, OwnLifecycleState.EXACT_DUPLICATE
            source = "ledger" if item.spec_hash in registered else "this batch"
            item.reasons = [
                (
                    f"EXACT_DUPLICATE: spec {item.spec_hash[:12]} already in {source}; "
                    "stored result is reused (cache hit)"
                )
            ]
            return item
        seen_specs.add(item.spec_hash)

        # A refinement of its own root and a declared replication are near on purpose.
        item.idea = None if replication else idea_of(card)
        for root, idea in tested:
            if item.idea is not None and root != card.root_id and item.idea.near(idea):
                self._defer_near_copy(item, f"registered root {root}")
                return item

        # 5. five-class rules (ordered; first match decides)
        probes: list[str] = []
        if not card.data_requirements:
            probes.append("data_requirements undeclared")
        for requirement, status in zip(card.data_requirements, statuses, strict=True):
            if status in _PROBE_STATUSES:
                probes.append(f"data {requirement.get('dataset')!r} availability {status}")
            elif status not in _READY_LEVEL:
                probes.append(
                    f"data {requirement.get('dataset')!r} availability {status!r} not recognized"
                )
        if horizon is None:
            probes.append("primary_estimand.horizon not parseable")
        diagnosis = item.diagnosis
        if diagnosis.status == "UNKNOWN":
            probes.append(f"cost {diagnosis.cost_type}: {diagnosis.note}")
        elif diagnosis.status == "IMPLAUSIBLE" and diagnosis.gross_provenance != "MEASURED":
            probes.append(f"cost {diagnosis.cost_type}: assumed edge below cost ({diagnosis.note})")

        if probes:
            item.triage_class = TriageClass.PROBE_REQUIRED
            item.reasons = ["PROBE_REQUIRED: " + "; ".join(probes)]
        elif replication:
            item.triage_class = TriageClass.REPLICATION
            item.reasons = ["REPLICATION: intentional independent re-test"]
        elif diagnosis.status == "IMPLAUSIBLE":
            item.triage_class, item.state = TriageClass.DEFERRED, OwnLifecycleState.DEFERRED
            item.reasons = [
                (
                    f"DEFERRED: measured edge below cost ({diagnosis.note}); recorded "
                    "only, a new Card is needed to retry"
                )
            ]
        else:
            item.reasons = [f"READY: data ready, {diagnosis.note}"]
        return item

    @staticmethod
    def _defer_neighbours(items: Sequence[_Assessment], chosen: _Assessment) -> None:
        """Keep every near copy of a Card that will run from running as well, audits included."""
        for other in items:
            if (
                other is not chosen
                and not (other.selected or other.random_audit or other.duplicate or other.near_copy)
                and other.triage_class is not TriageClass.HARD_BLOCK
                and chosen.idea is not None
                and other.idea is not None
                and other.card.root_id != chosen.card.root_id
                and chosen.idea.near(other.idea)
            ):
                DeterministicTriageEngine._defer_near_copy(
                    other, f"{chosen.card.card_id} in this batch"
                )

    # ------------------------------------------------------------------ steps 6-7
    @staticmethod
    def _select(items: Sequence[_Assessment], m_limit: int) -> None:
        # Readiness, then uncrowded cells and unseen mechanism families, outrank raw cost;
        # cost only breaks ties among equally ready, equally novel Cards (lexicographic).
        remaining = [a for a in items if a.triage_class in _EXECUTION_CANDIDATES]
        routes: set[str] = set()
        families: set[str] = set()
        chosen = 0
        while remaining and chosen < m_limit:
            best = min(
                remaining,
                key=lambda a: (
                    -a.readiness,
                    a.crowded,
                    a.family in families,
                    a.cost_key,
                    a.route in routes,
                    a.index,
                ),
            )
            remaining.remove(best)
            best.selected = True
            routes.add(best.route)
            families.add(best.family)
            chosen += 1
            DeterministicTriageEngine._defer_neighbours(items, best)
            remaining = [a for a in remaining if not a.near_copy]

    @staticmethod
    def _audits(
        items: Sequence[_Assessment],
        reviewer_comments: Mapping[str, Mapping[str, Any]],
        seed: int,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        pool = [
            a
            for a in items
            if a.triage_class in _AUDIT_ELIGIBLE and not (a.selected or a.duplicate or a.near_copy)
        ]
        random_audit: dict[str, Any] | None = None
        if pool:
            pick = pool[random.Random(seed).randrange(len(pool))]
            pick.random_audit = True
            DeterministicTriageEngine._defer_neighbours(items, pick)
            probability = 1.0 / len(pool)
            random_audit = {
                "pool": [a.card.card_id for a in pool],
                "selected_card_id": pick.card.card_id,
                "selection_probability": probability,
                "seed": seed,
            }
            pick.notes.append(
                f"RANDOM_AUDIT: uniform draw, selection probability {probability:.6g}"
            )
        disagreement: dict[str, Any] | None = None
        for a in items:
            if a.triage_class is TriageClass.HARD_BLOCK or a.duplicate or a.near_copy:
                continue
            comment = reviewer_comments.get(a.card.card_id)
            feasible = comment.get("feasible") if isinstance(comment, Mapping) else None
            if (feasible is False and a.triage_class is TriageClass.READY) or (
                feasible is True
                and a.triage_class in (TriageClass.PROBE_REQUIRED, TriageClass.DEFERRED)
            ):
                a.disagreement_audit = True
                disagreement = {
                    "card_id": a.card.card_id,
                    "reviewer_feasible": feasible,
                    "deterministic_class": a.triage_class.value,
                }
                a.notes.append(
                    f"DISAGREEMENT_AUDIT: reviewer feasible={feasible} vs {a.triage_class.value}"
                )
                break
        return random_audit, disagreement

    @staticmethod
    def _finalize(item: _Assessment, m_limit: int) -> TriageDecision:
        triage_class, state = item.triage_class, item.state
        reasons = [*item.reasons, *item.notes]
        audited = item.random_audit or item.disagreement_audit
        if triage_class in _EXECUTION_CANDIDATES and not item.selected and not audited:
            triage_class, state = TriageClass.DEFERRED, OwnLifecycleState.DEFERRED
            reasons.append(
                f"DEFERRED: not selected within M={m_limit}; recorded only, a new "
                "Card is needed to retry"
            )
        elif audited:
            state = OwnLifecycleState.TRIAGED
        return TriageDecision(
            card_id=item.card.card_id,
            triage_class=triage_class,
            next_lifecycle_state=state,
            reason=" | ".join(reasons),
            estimated_validation_cost=item.compute,
            is_exact_duplicate=item.duplicate,
            is_random_audit_selected=item.random_audit,
            is_disagreement_audit_selected=item.disagreement_audit,
        )

    # ------------------------------------------------------------------ entry point
    def triage_batch(
        self,
        cards: list[HypothesisCard],
        *,
        mandate: ResearchMandate,
        reviewer_comments: dict[str, dict[str, Any]] | None = None,
        m_limit: int = 6,
        seed: int = 42,
    ) -> list[TriageDecision]:
        """Triage ``cards`` in input order and log the batch as one ledger event."""
        if isinstance(m_limit, bool) or not isinstance(m_limit, int) or m_limit < 0:
            raise ValueError(f"m_limit must be a non-negative integer, got {m_limit!r}")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError(f"seed must be an integer, got {seed!r}")
        if not isinstance(cards, list) or not all(isinstance(c, HypothesisCard) for c in cards):
            raise TypeError("cards must be a list of HypothesisCard")
        ids = [card.card_id for card in cards]
        if len(set(ids)) != len(ids):
            raise ValueError("card_id values in a triage batch must be unique")
        comments: Mapping[str, Mapping[str, Any]] = reviewer_comments or {}
        if not isinstance(comments, Mapping):
            raise TypeError("reviewer_comments must map card_id to a comment mapping")
        policy = resolve_mandate_policy(mandate)
        if self._ledger.zone is not mandate.zone:
            raise PolicyViolationError("triage ledger zone differs from the mandate zone")
        if policy.cost.stage_3_primary_cost_model != self._primary_scenario:
            raise PolicyViolationError(
                f"Factsheet primary {self._primary_scenario!r} differs from mandate "
                f"{policy.cost.stage_3_primary_cost_model!r}"
            )
        if not cards:
            return []

        eval_contract_hash = compute_eval_contract_hash(policy)
        registered = self._registered_specs(mandate.campaign_id, eval_contract_hash)
        crowded = self._crowded_cells(mandate.silo.value)
        tested = self.tested_ideas(mandate.campaign_id)
        seen: set[str] = set()
        items = [
            self._assess(card, index, policy, registered, seen, crowded, tested)
            for index, card in enumerate(cards)
        ]
        self._select(items, m_limit)
        random_audit, disagreement = self._audits(items, comments, seed)
        decisions = [self._finalize(item, m_limit) for item in items]
        self._log_batch(
            mandate,
            items,
            decisions,
            {
                "m_limit": m_limit,
                "seed": seed,
                "eval_contract_hash": eval_contract_hash,
                "registered_specs": sorted(registered),
                "crowded_cells": sorted("|".join(c) for c in crowded),
                "tested_ideas": sorted(f"{root}|{idea}" for root, idea in tested),
                "reviewer_feasible": {
                    card_id: comments[card_id].get("feasible")
                    if isinstance(comments.get(card_id), Mapping)
                    and isinstance(comments[card_id].get("feasible"), bool)
                    else None
                    for card_id in ids
                    if card_id in comments
                },
            },
            random_audit,
            disagreement,
        )
        return decisions

    def _log_batch(
        self,
        mandate: ResearchMandate,
        items: Sequence[_Assessment],
        decisions: Sequence[TriageDecision],
        context: dict[str, Any],
        random_audit: dict[str, Any] | None,
        disagreement: dict[str, Any] | None,
    ) -> None:
        # A malformed (INVALID) Card may hold NaN/Inf; the canonical hash forbids them, so they
        # are replaced by explicit markers rather than aborting the batch log.
        cards_json = [
            _json_safe(item.card.model_dump(mode="json", exclude_none=False)) for item in items
        ]
        batch_hash = canonical_json_hash({"cards": cards_json, **_json_safe(context)})
        records: list[dict[str, Any]] = []
        for item, decision in zip(items, decisions, strict=True):
            diagnosis = None if item.diagnosis is None else asdict(item.diagnosis)
            records.append(
                {
                    "card_id": decision.card_id,
                    "card_version": item.card.version,
                    "root_id": item.card.root_id,
                    "spec_hash": item.spec_hash,
                    "triage_class": decision.triage_class.value,
                    "next_lifecycle_state": decision.next_lifecycle_state.value,
                    "reason": decision.reason,
                    "estimated_validation_cost": (
                        item.compute if math.isfinite(item.compute) else None
                    ),
                    "is_exact_duplicate": decision.is_exact_duplicate,
                    "is_random_audit_selected": decision.is_random_audit_selected,
                    "is_disagreement_audit_selected": decision.is_disagreement_audit_selected,
                    "selected_within_m": item.selected,
                    "cost_diagnosis": diagnosis,
                }
            )
        payload: dict[str, Any] = {
            "batch_hash": batch_hash,
            "mandate_id": mandate.mandate_id,
            **context,
            "decisions": records,
            "random_audit": random_audit,
            "disagreement_audit": disagreement,
        }
        event_id = f"triage_{batch_hash}"
        self._ledger.append_event(
            LedgerEvent(
                event_id=event_id,
                event_type=TRIAGE_BATCH_EVENT,
                timestamp=utc_now_iso(),
                actor=_ACTOR,
                node_id=_NODE_ID,
                campaign_id=mandate.campaign_id,
                silo=mandate.silo,
                spec_hash=batch_hash,
                policy_version=mandate.policy_version,
                visibility="LOCAL",
                idempotency_key=event_id,
                payload=payload,
            )
        )


def _json_safe(value: Any) -> Any:
    """Copy ``value`` with every non-finite float replaced by a ``{"__non_finite__": ...}``
    marker (``"nan"``, ``"inf"`` or ``"-inf"``) so it can be canonically hashed."""
    if isinstance(value, float) and not math.isfinite(value):
        return {"__non_finite__": "nan" if math.isnan(value) else ("inf" if value > 0 else "-inf")}
    if isinstance(value, Mapping):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    return value


def _json_object(value: object) -> dict[str, Any]:
    loaded = json.loads(value) if isinstance(value, str) else None
    if not isinstance(loaded, dict):
        raise TypeError("ledger cards.payload_json must hold a JSON object")
    return loaded
