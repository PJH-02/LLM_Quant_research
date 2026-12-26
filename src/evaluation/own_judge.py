"""Deterministic Own Stage 0-3 judge (03 §2, §6.1-6.2; UD-01).

Thresholds are never passed in: they come from the pre-registered mandate policy
(``policies/mandates/*.yaml``) that equals the given ``ResearchMandate``.

Inputs beyond the T1B_06 MVS bundle (``run_mvs_bundle``) read from ``mvs_result``:

- ``nav_cost_model`` (required at Stage 3): the cost scenario the NAV metrics are net of.
  It must be the mandate's primary pessimistic model; a 0% fee or base-cost NAV is refused.
- ``refutation`` (optional): ``{metric, ci_upper, confidence_level, evidence_ref}`` for the
  pre-registered refutation test. ``REFUTED_IN_SCOPE`` needs ``ci_upper`` below the
  pre-registered minimum economic effect on sufficient evidence.
- ``evidence`` (optional): ``{"sufficient": bool, ...}`` power / event-count record; an
  explicit ``False`` means the run cannot conclude (``INSUFFICIENT_EVIDENCE``).
- ``run_id`` (optional): the run the verdict belongs to.
- ``required_checks`` (optional): ``{check_name: CheckStatus name}``. Any ``ERROR`` makes the
  run ``INVALID`` (``REQUIRED_CHECK_ERROR``). At Stage 3 a check that is ``REQUIRED``,
  ``RUNNING``, ``FAIL`` or ``INCONCLUSIVE`` blocks ``ADVANCE`` as ``INCONCLUSIVE + REJECT``
  (``INSUFFICIENT_EVIDENCE``, ``REQUIRED_CHECK_NOT_PASSED``); only ``PASS`` and
  ``NOT_APPLICABLE`` let it through. ``selection_bias`` and a failed ``date_cluster_ic`` ask
  whether a good result is luck: on a result that misses the economic thresholds they add
  nothing, and it stays the economic rejection that later cycles learn from.

Economic rejection (``INCONCLUSIVE + REJECT``) and statistical refutation
(``REFUTED_IN_SCOPE + REJECT``) are kept apart, and neither creates any holding area for a
later retry: the verdict row is the whole record (UD-01).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict
from datetime import date
from numbers import Real
from typing import Any, Final

from core.contracts import (
    EvidenceClass,
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    VerdictDecision,
    canonical_json_hash,
)
from core.exceptions import PolicyViolationError
from core.schemas import HypothesisCard, ResearchMandate, VerdictRecord
from evaluation.statistics.cost_models import CostFeasibilityResult
from evaluation.statistics.nav_accounting import NAVMetrics
from registry.ledger import AppendOnlyLedger
from research.hypothesis.card_validator import validate_hypothesis_card
from research.hypothesis.registration import MandatePolicy, resolve_mandate_policy

__all__ = ["OwnStage0To3Judge", "lifecycle_after_verdict", "record_verdict"]

ECONOMIC_THRESHOLD_NOT_MET: Final = "ECONOMIC_THRESHOLD_NOT_MET"
INSUFFICIENT_EVIDENCE: Final = "INSUFFICIENT_EVIDENCE"
REQUIRED_CHECK_NOT_PASSED: Final = "REQUIRED_CHECK_NOT_PASSED"
REQUIRED_CHECK_ERROR: Final = "REQUIRED_CHECK_ERROR"
CHECK_STATUSES: Final = frozenset(
    {"NOT_APPLICABLE", "REQUIRED", "RUNNING", "PASS", "FAIL", "INCONCLUSIVE", "ERROR"}
)
# (check, status) pairs that only a result worth advancing has to answer.
_AGAINST_LUCK: Final = frozenset({("selection_bias", "INCONCLUSIVE"), ("date_cluster_ic", "FAIL")})
_CHECK_NOT_PASSED: Final = frozenset({"REQUIRED", "RUNNING", "FAIL", "INCONCLUSIVE"})
_NAV_REQUIRED_FLOATS: Final = ("leverage", "total_return", "max_drawdown", "es_95", "var_95")
_NAV_OPTIONAL_FLOATS: Final = ("cagr", "calmar", "sharpe_annualized", "sortino_annualized")
_COST_OPTIONAL_FLOATS: Final = (
    "expected_gross_pnl_ratio",
    "turnover_notional_ratio",
    "pessimistic_cost_ratio",
    "base_cost_ratio",
    "zero_fee_info_ratio",
    "c_star_one_way_bp",
)
_CAPITAL_BASES: Final = frozenset({"NAV", "INVESTED_CAPITAL"})


def _finite_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _count_or_none(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _is_finite_real(value: object) -> bool:
    return _finite_or_none(value) is not None


def _blank(value: object) -> bool:
    return not isinstance(value, str) or not value.strip()


def _accounting_errors(nav: NAVMetrics, cost: CostFeasibilityResult) -> list[str]:
    errors: list[str] = []
    for name in _NAV_REQUIRED_FLOATS:
        if not _is_finite_real(getattr(nav, name)):
            errors.append(f"nav.{name} is not a finite real number")
    for name in _NAV_OPTIONAL_FLOATS:
        value = getattr(nav, name)
        if value is not None and not _is_finite_real(value):
            errors.append(f"nav.{name} is not a finite real number")
    for name in ("unrecovered_at_end", "short_sample_warning"):
        if not isinstance(getattr(nav, name), bool):
            errors.append(f"nav.{name} must be a bool")
    bars = nav.max_recovery_bars
    if isinstance(bars, bool) or not isinstance(bars, int) or bars < 0:
        errors.append("nav.max_recovery_bars must be a non-negative integer")
    if _is_finite_real(nav.max_drawdown) and not -1.0 <= nav.max_drawdown <= 0.0:
        errors.append("nav.max_drawdown must lie in [-1, 0]")
    if nav.capital_base not in _CAPITAL_BASES:
        errors.append("nav.capital_base is not NAV or INVESTED_CAPITAL")
    for name in _COST_OPTIONAL_FLOATS:
        value = getattr(cost, name)
        if value is not None and not _is_finite_real(value):
            errors.append(f"cost.{name} is not a finite real number")
    if cost.feasible_under_pessimistic is not None and not isinstance(
        cost.feasible_under_pessimistic, bool
    ):
        errors.append("cost.feasible_under_pessimistic must be a bool or None")
    if cost.capital_base != nav.capital_base:
        errors.append("cost and NAV use different capital bases")
    if cost.blocked_reason is not None and _blank(cost.blocked_reason):
        errors.append("cost.blocked_reason must be None or a non-blank string")
    return errors


def _expected_cost_status(cost: CostFeasibilityResult) -> str:
    """The status ``run_mvs_bundle`` records for ``cost`` (kept in step with T1B_06)."""
    if cost.blocked_reason is not None:
        return "BLOCKED"
    if cost.feasible_under_pessimistic is None or cost.pessimistic_cost_ratio is None:
        return "UNAVAILABLE"
    return "PASS" if cost.feasible_under_pessimistic else "FAIL"


def _status(checks: Mapping[str, Any], name: str) -> str | None:
    check = checks.get(name)
    if not isinstance(check, Mapping):
        return None
    status = check.get("status")
    return status if isinstance(status, str) else None


class _Inputs:
    """Validated view of one evaluation; collects INVALID failure tags."""

    def __init__(
        self,
        *,
        stage: int,
        mvs_result: object,
        cost: CostFeasibilityResult,
        nav: NAVMetrics,
        policy: MandatePolicy,
    ) -> None:
        self.tags: list[str] = []
        self.details: list[str] = []
        self.refutation: dict[str, Any] | None = None
        self.evidence_sufficient: bool | None = None
        self.run_id: str | None = None
        self.required_checks: dict[str, str] | None = None
        self._stage = stage
        self._cost = cost
        self._nav = nav
        self._policy = policy
        self._read_mvs(mvs_result)

    def invalid(self, tag: str, detail: str) -> None:
        if tag not in self.tags:
            self.tags.append(tag)
        self.details.append(detail)

    def _read_mvs(self, mvs_result: object) -> None:
        if not isinstance(mvs_result, Mapping) or not isinstance(mvs_result.get("checks"), Mapping):
            self.invalid("MVS_MALFORMED", "mvs_result must be a run_mvs_bundle mapping")
            return
        mvs_stage = mvs_result.get("stage")
        if isinstance(mvs_stage, bool) or not isinstance(mvs_stage, int) or mvs_stage < self._stage:
            self.invalid("MVS_MALFORMED", f"MVS stage {mvs_stage!r} does not cover {self._stage}")
        checks: Mapping[str, Any] = mvs_result["checks"]
        if _status(checks, "pit_clock") != "PASS":
            self.invalid("CLOCK", f"pit_clock is {_status(checks, 'pit_clock')}, not PASS")
        if self._stage >= 1 and _status(checks, "next_bar_execution") != "PASS":
            self.invalid("EXECUTION", "next_bar_execution is not PASS")
        if self._stage >= 2:
            if _status(checks, "chronological_folds") != "PASS":
                self.invalid("LEAKAGE", "chronological folds are not PASS")
            nav_check = checks.get("nav_metrics")
            if _status(checks, "nav_metrics") != "RECORDED" or not isinstance(nav_check, Mapping):
                self.invalid("ACCOUNTING", "MVS has no recorded NAV metrics")
            elif nav_check.get("result") != asdict(self._nav):
                self.invalid("ACCOUNTING", "MVS NAV metrics differ from the judged NAV metrics")
        if self._stage >= 1:
            cost_check = checks.get("pessimistic_cost")
            if _status(checks, "pessimistic_cost") != _expected_cost_status(self._cost) or (
                isinstance(cost_check, Mapping)
                and cost_check.get("result") is not None
                and cost_check.get("result") != asdict(self._cost)
            ):
                self.invalid("ACCOUNTING", "MVS pessimistic cost differs from the judged cost")
        run_id = mvs_result.get("run_id")
        if run_id is not None:
            if not isinstance(run_id, str) or not run_id.strip():
                self.invalid("MVS_MALFORMED", "run_id must be a non-blank string")
            else:
                self.run_id = run_id
        self._read_evidence(mvs_result.get("evidence"))
        self._read_refutation(mvs_result.get("refutation"))
        self._read_required_checks(mvs_result.get("required_checks"))
        if self._stage == 3:
            nav_model = mvs_result.get("nav_cost_model")
            primary = self._policy.cost.stage_3_primary_cost_model
            if nav_model != primary:
                self.invalid("COST", f"NAV is net of {nav_model!r}, not the primary {primary!r}")

    def _read_evidence(self, evidence: object) -> None:
        if evidence is None:
            return
        if not isinstance(evidence, Mapping) or not isinstance(evidence.get("sufficient"), bool):
            self.invalid("MVS_MALFORMED", "evidence must be a mapping with a bool 'sufficient'")
            return
        self.evidence_sufficient = evidence["sufficient"]

    def _read_required_checks(self, required: object) -> None:
        if required is None:
            return
        if not isinstance(required, Mapping) or not all(
            isinstance(name, str)
            and name.strip()
            and isinstance(status, str)
            and status in CHECK_STATUSES
            for name, status in required.items()
        ):
            self.invalid(
                "MVS_MALFORMED",
                "required_checks must map non-blank check names to CheckStatus names",
            )
            return
        self.required_checks = {name: required[name] for name in sorted(required)}
        errored = [name for name, status in self.required_checks.items() if status == "ERROR"]
        if errored:
            self.invalid(REQUIRED_CHECK_ERROR, f"required checks errored: {errored}")

    def not_passed_check_tags(self, *, uneconomic: bool) -> list[str]:
        """Stage 3 tags for required checks that are unrun, running, failed or inconclusive."""
        if self._stage != 3 or not self.required_checks:
            return []
        blocking = [
            f"CHECK_{name.upper()}_{status}"
            for name, status in self.required_checks.items()
            if status in _CHECK_NOT_PASSED and not (uneconomic and (name, status) in _AGAINST_LUCK)
        ]
        return [REQUIRED_CHECK_NOT_PASSED, *blocking] if blocking else []

    def _read_refutation(self, refutation: object) -> None:
        if refutation is None:
            return
        criteria = self._policy.thresholds.refutation
        if not isinstance(refutation, Mapping):
            self.invalid("MVS_MALFORMED", "refutation must be a mapping")
            return
        ci_upper = _finite_or_none(refutation.get("ci_upper"))
        level = _finite_or_none(refutation.get("confidence_level"))
        ref = refutation.get("evidence_ref")
        if (
            refutation.get("metric") != criteria.metric
            or ci_upper is None
            or level is None
            or not math.isclose(level, criteria.confidence_level)
            or not isinstance(ref, str)
            or not ref.strip()
        ):
            self.invalid(
                "MVS_MALFORMED",
                "refutation must state the pre-registered metric and confidence level, a "
                "finite ci_upper and an evidence_ref",
            )
            return
        self.refutation = {
            "metric": criteria.metric,
            "ci_upper": ci_upper,
            "confidence_level": level,
            "evidence_ref": ref,
            "min_economic_effect": criteria.min_economic_effect,
        }


class OwnStage0To3Judge:
    """Map Stage 0-3 evidence to ``VerdictRecord`` fields (03 §6.2 table)."""

    def evaluate(
        self,
        *,
        card: HypothesisCard,
        stage: int,
        mvs_result: dict[str, Any],
        cost_result: CostFeasibilityResult,
        nav_metrics: NAVMetrics,
        leakage_passed: bool,
        mandate: ResearchMandate,
    ) -> VerdictRecord:
        if isinstance(stage, bool) or not isinstance(stage, int) or stage not in (0, 1, 2, 3):
            raise ValueError(f"the Own Stage 0-3 judge covers stages 0..3, got {stage!r}")
        if not isinstance(card, HypothesisCard):
            raise TypeError(f"card must be a HypothesisCard, got {type(card).__name__}")
        if not isinstance(cost_result, CostFeasibilityResult):
            raise TypeError("cost_result must be a CostFeasibilityResult")
        if not isinstance(nav_metrics, NAVMetrics):
            raise TypeError("nav_metrics must be NAVMetrics")
        policy = resolve_mandate_policy(mandate)
        if card.silo is not mandate.silo or (
            card.campaign_id is not None and card.campaign_id != mandate.campaign_id
        ):
            raise PolicyViolationError(
                f"card {card.card_id!r} is outside mandate {mandate.mandate_id!r}"
            )

        inputs = _Inputs(
            stage=stage, mvs_result=mvs_result, cost=cost_result, nav=nav_metrics, policy=policy
        )
        self._check_period(nav_metrics, policy, inputs)
        ok, reasons = validate_hypothesis_card(card)
        if not ok:
            inputs.invalid("INVALID_CARD", "; ".join(reasons))
        if leakage_passed is not True:
            inputs.invalid("LEAKAGE", "prefix/future leakage checks did not pass")
        for error in _accounting_errors(nav_metrics, cost_result):
            inputs.invalid("ACCOUNTING", error)
        if stage == 3:
            self._check_stage3_cost(cost_result, policy, inputs)

        if inputs.tags:
            return self._verdict(
                card,
                stage,
                mandate,
                inputs,
                nav_metrics,
                cost_result,
                ExecutionStatus.INVALID,
                None,
                None,
                inputs.tags,
            )
        if stage < 3 and cost_result.blocked_reason is not None:
            return self._verdict(
                card,
                stage,
                mandate,
                inputs,
                nav_metrics,
                cost_result,
                ExecutionStatus.BLOCKED,
                None,
                VerdictDecision.DEFER,
                ["EXECUTION", cost_result.blocked_reason],
            )

        # A Stage 3 required check that has not passed leaves the evidence unconcluded:
        # INCONCLUSIVE + REJECT, never a hold for a later retry (UD-01).
        economic_tags = (
            self._economic_shortfall(nav_metrics, cost_result, policy) if stage == 3 else []
        )
        check_tags = inputs.not_passed_check_tags(uneconomic=bool(economic_tags))
        insufficient = (
            inputs.evidence_sufficient is False
            or (stage >= 2 and nav_metrics.short_sample_warning)
            or bool(check_tags)
        )
        refuted = (
            not insufficient
            and inputs.refutation is not None
            and inputs.refutation["ci_upper"] < inputs.refutation["min_economic_effect"]
        )

        if insufficient:
            status, decision = EvidenceStatus.INCONCLUSIVE, VerdictDecision.REJECT
            tags = [INSUFFICIENT_EVIDENCE, *check_tags, *economic_tags]
        elif stage == 3 and not economic_tags:
            status, decision, tags = EvidenceStatus.SUPPORTED_IN_SCOPE, VerdictDecision.ADVANCE, []
        elif refuted:
            status, decision = EvidenceStatus.REFUTED_IN_SCOPE, VerdictDecision.REJECT
            tags = ["STAT_NULL", *economic_tags]
        elif economic_tags:
            status, decision, tags = (
                EvidenceStatus.INCONCLUSIVE,
                VerdictDecision.REJECT,
                economic_tags,
            )
        else:
            status, decision, tags = EvidenceStatus.SUPPORTED_IN_SCOPE, VerdictDecision.ADVANCE, []
        return self._verdict(
            card,
            stage,
            mandate,
            inputs,
            nav_metrics,
            cost_result,
            ExecutionStatus.VALID,
            status,
            decision,
            tags,
            # Refutation proof columns only on a REFUTED_IN_SCOPE verdict; the raw CI stays
            # in ``uncertainty["refutation"]`` as a diagnostic either way.
            refuted=status is EvidenceStatus.REFUTED_IN_SCOPE,
        )

    @staticmethod
    def _check_period(nav: NAVMetrics, policy: MandatePolicy, inputs: _Inputs) -> None:
        try:
            start = date.fromisoformat(nav.period_start)
            end = date.fromisoformat(nav.period_end)
        except (TypeError, ValueError):
            inputs.invalid("ACCOUNTING", "NAV period dates are not ISO dates")
            return
        if end < start:
            inputs.invalid("ACCOUNTING", "NAV period_end precedes period_start")
        low, high = policy.window_bounds()
        if start < low.date() or end > high.date():
            raise PolicyViolationError(
                f"NAV period {start}..{end} is outside the mandate windows "
                f"{low.date()}..{high.date()} (Zone A never evaluates OOS)"
            )

    @staticmethod
    def _check_stage3_cost(
        cost: CostFeasibilityResult, policy: MandatePolicy, inputs: _Inputs
    ) -> None:
        primary = policy.cost.stage_3_primary_cost_model
        if cost.blocked_reason is not None:
            inputs.invalid("COST", f"Stage 3 cost is blocked ({cost.blocked_reason!r})")
            if not _blank(cost.blocked_reason):
                inputs.invalid(cost.blocked_reason, "no executable pessimistic cost")
        if cost.method != primary:
            inputs.invalid("COST", f"Stage 3 cost model {cost.method!r} is not {primary!r}")
            inputs.invalid("NON_PESSIMISTIC_COST", "primary pessimistic cost missing")
        if cost.feasible_under_pessimistic is None or cost.pessimistic_cost_ratio is None:
            inputs.invalid("COST", "pessimistic cost feasibility is missing")
            inputs.invalid("COST_MISSING", "pessimistic cost feasibility is missing")

    @staticmethod
    def _economic_shortfall(
        nav: NAVMetrics, cost: CostFeasibilityResult, policy: MandatePolicy
    ) -> list[str]:
        """Pre-registered Stage 3 rule on NAV net of the primary pessimistic cost.

        Reference columns (base cost, 0% fee) are never read here.
        """
        limits = policy.thresholds
        calmar_ok = nav.calmar is not None and nav.calmar >= limits.min_net_calmar
        sharpe_ok = (
            nav.sharpe_annualized is not None and nav.sharpe_annualized >= limits.min_net_sharpe
        )
        drawdown_ok = abs(nav.max_drawdown) <= limits.max_drawdown_abs
        tags: list[str] = []
        if cost.feasible_under_pessimistic is not True:
            tags.append("COST")
        if not drawdown_ok:
            tags.append("MAX_DRAWDOWN")
        if not (calmar_ok or sharpe_ok):
            tags.append("NET_CALMAR_AND_SHARPE_BELOW_THRESHOLD")
        return [ECONOMIC_THRESHOLD_NOT_MET, *tags] if tags else []

    @staticmethod
    def _verdict(
        card: HypothesisCard,
        stage: int,
        mandate: ResearchMandate,
        inputs: _Inputs,
        nav: NAVMetrics,
        cost: CostFeasibilityResult,
        execution: ExecutionStatus,
        evidence: EvidenceStatus | None,
        decision: VerdictDecision | None,
        tags: list[str],
        *,
        refuted: bool = False,
    ) -> VerdictRecord:
        metrics = {
            "net_sharpe": _finite_or_none(nav.sharpe_annualized),
            "net_calmar": _finite_or_none(nav.calmar),
            "net_cagr": _finite_or_none(nav.cagr),
            "max_drawdown": _finite_or_none(nav.max_drawdown),
            "es_95": _finite_or_none(nav.es_95),
            "max_recovery_bars": _count_or_none(nav.max_recovery_bars),
            "total_return": _finite_or_none(nav.total_return),
            "expected_gross_pnl_ratio": _finite_or_none(cost.expected_gross_pnl_ratio),
            "pessimistic_cost_ratio": _finite_or_none(cost.pessimistic_cost_ratio),
            "base_cost_ratio": _finite_or_none(cost.base_cost_ratio),
            "zero_fee_info_ratio": _finite_or_none(cost.zero_fee_info_ratio),
            "c_star_one_way_bp": _finite_or_none(cost.c_star_one_way_bp),
        }
        campaign_id = card.campaign_id or mandate.campaign_id
        scope: dict[str, Any] = {
            "zone": mandate.zone.value,
            "silo": mandate.silo.value,
            "mandate_id": mandate.mandate_id,
            "campaign_id": campaign_id,
            "card_id": card.card_id,
            "card_version": card.version,
            "root_id": card.root_id,
            "stage": stage,
            "period_start": str(nav.period_start),
            "period_end": str(nav.period_end),
            "cost_model": str(cost.method),
        }
        uncertainty: dict[str, Any] = {
            "short_sample_warning": nav.short_sample_warning
            if isinstance(nav.short_sample_warning, bool)
            else None,
            "unrecovered_at_end": nav.unrecovered_at_end
            if isinstance(nav.unrecovered_at_end, bool)
            else None,
            "evidence_sufficient": inputs.evidence_sufficient,
            "refutation": inputs.refutation,
            "invalid_details": inputs.details,
            "reference_columns_informational_only": True,
        }
        if inputs.required_checks is not None:
            uncertainty["required_checks"] = dict(inputs.required_checks)
        refutation = inputs.refutation if refuted else None
        content = {
            "scope": scope,
            "run_id": inputs.run_id,
            "policy_version": mandate.policy_version,
            "execution_status": execution.value,
            "evidence_status": None if evidence is None else evidence.value,
            "decision": None if decision is None else decision.value,
            "failure_tags": tags,
            "metrics": metrics,
            "uncertainty": uncertainty,
        }
        return VerdictRecord(
            verdict_id="verdict_" + canonical_json_hash(content),
            run_id=inputs.run_id,
            execution_status=execution,
            evidence_status=evidence,
            decision=decision,
            evidence_class=EvidenceClass.NOT_EVALUATED,
            evidence_scope=scope,
            policy_version=mandate.policy_version,
            failure_tags=list(tags),
            sharpe=metrics["net_sharpe"],
            metrics=metrics,
            uncertainty=uncertainty,
            refutation_ci_upper=None if refutation is None else refutation["ci_upper"],
            refutation_evidence_ref=None if refutation is None else refutation["evidence_ref"],
        )


def lifecycle_after_verdict(verdict: VerdictRecord, *, stage: int) -> OwnLifecycleState:
    """Next Own lifecycle state for a Stage 0-3 verdict (03 §6.2)."""
    if isinstance(stage, bool) or not isinstance(stage, int) or stage not in (0, 1, 2, 3):
        raise ValueError(f"stage must be 0..3, got {stage!r}")
    if verdict.execution_status is ExecutionStatus.INVALID:
        return OwnLifecycleState.INVALID
    if verdict.execution_status is ExecutionStatus.BLOCKED:
        if "BLOCKED_CAPABILITY" in verdict.failure_tags:
            return OwnLifecycleState.BLOCKED_CAPABILITY
        return OwnLifecycleState.BLOCKED_EXECUTION
    if verdict.decision is VerdictDecision.REJECT:
        return OwnLifecycleState.REJECTED
    if verdict.decision is VerdictDecision.REVISE:
        return OwnLifecycleState.REFINED
    if verdict.decision is VerdictDecision.ADVANCE:
        return OwnLifecycleState.IS_EVALUATED if stage == 3 else OwnLifecycleState.IMPLEMENTED
    raise ValueError(f"verdict {verdict.verdict_id!r} has no Stage 0-3 lifecycle mapping")


def record_verdict(
    ledger: AppendOnlyLedger, verdict: VerdictRecord, *, card: HypothesisCard, stage: int
) -> int:
    """Append ``verdict`` to the ledger's ``verdicts`` table; a retry returns the same row.

    The ``verdicts`` table has no zone column, so the zone named in the verdict scope must
    equal the ledger's zone here (UD-02), and the scope's card lineage must equal ``card``.
    """
    if not isinstance(ledger, AppendOnlyLedger):
        raise TypeError(f"ledger must be an AppendOnlyLedger, got {type(ledger).__name__}")
    if not isinstance(verdict, VerdictRecord) or not verdict.verdict_id:
        raise ValueError("verdict must be a VerdictRecord with a verdict_id")
    if not isinstance(card, HypothesisCard):
        raise TypeError(f"card must be a HypothesisCard, got {type(card).__name__}")
    if isinstance(stage, bool) or not isinstance(stage, int) or stage not in (0, 1, 2, 3):
        raise ValueError(f"stage must be 0..3, got {stage!r}")
    scope = verdict.evidence_scope or {}
    zone = scope.get("zone")
    if zone is None:
        raise PolicyViolationError("verdict scope names no zone; refusing to record it")
    if zone != ledger.zone.value:
        raise PolicyViolationError(
            f"verdict zone {zone!r} differs from the ledger zone {ledger.zone.value!r}"
        )
    if scope.get("card_id") != card.card_id or scope.get("stage") != stage:
        raise ValueError("verdict scope does not match the card and stage being recorded")
    if scope.get("card_version") != card.version or scope.get("root_id") != card.root_id:
        raise ValueError("verdict scope card_version/root_id do not match the card")
    row: dict[str, Any] = {
        "verdict_id": verdict.verdict_id,
        "run_id": verdict.run_id,
        "card_id": card.card_id,
        "card_version": card.version,
        "root_id": card.root_id,
        "campaign_id": scope.get("campaign_id"),
        "stage": stage,
        "execution_status": verdict.execution_status,
        "evidence_status": verdict.evidence_status,
        "decision": verdict.decision,
        "evidence_class": verdict.evidence_class,
        "cohort_id": verdict.cohort_id,
        "policy_version": verdict.policy_version,
        "failure_tags_json": list(verdict.failure_tags),
        "refutation_ci_upper": verdict.refutation_ci_upper,
        "refutation_evidence_ref": verdict.refutation_evidence_ref,
        "decided_at_utc": verdict.decided_at,
        "payload_json": verdict.model_dump(mode="json", exclude_none=False),
    }
    return ledger.insert_record("verdicts", row, idempotency_key=verdict.verdict_id)
