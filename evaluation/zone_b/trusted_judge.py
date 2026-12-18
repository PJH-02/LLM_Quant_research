"""Zone B Trusted Judge: apply a frozen cohort contract to recorded simulation results (T2_01).

The judge only reads results that the Trusted Runner recorded in the Zone B ledger (the
result hash must match the run event) and only under the exact cohort contract the runs
were made for. It enforces the pre-registered candidate set, selection rule and economic
criteria, refuses a second evaluation of the same cohort (no retries, additions or policy
changes, 04 §5), and writes every verdict to the Zone B ledger (UD-02).

Verdict mapping (03 §6.2, UD-01):

* non-isolated or failed strategy execution -> ``INVALID`` (no evidence, no decision);
* short sample -> ``INCONCLUSIVE + REJECT`` with ``INSUFFICIENT_EVIDENCE``;
* criteria missed -> ``INCONCLUSIVE + REJECT`` with ``ECONOMIC_THRESHOLD_NOT_MET``;
* criteria met -> ``SUPPORTED_IN_SCOPE + ADVANCE`` (``LIVE_PILOT_READY``), unless the frozen
  selection rule picks another candidate (``REJECT`` with ``NOT_SELECTED_BY_FROZEN_RULE``).

``evidence_class`` is ``INDEPENDENT_OOS`` only when the cohort's evidence scope states
``window_exposed_before_evaluation: false``; ``true`` or anything else (``UNKNOWN``,
missing) yields ``HISTORICAL_PASS`` (fail closed, P0-02).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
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
from core.schemas import CohortContract, LedgerEvent, VerdictRecord
from evaluation.zone_b.trusted_runner import (
    EVENT_VISIBILITY,
    ISOLATION_DOCKER,
    PRIMARY_COST_MODEL,
    REDACTED_STRATEGY_ERROR,
    RUN_EVENT_TYPE,
    primary_tick_bp,
    require_zone_b_ledger,
    scope_identity,
    utc_now,
)
from registry.ledger import AppendOnlyLedger

__all__ = [
    "COHORT_EVENT_TYPE",
    "OOS_STAGE",
    "PRIMARY_ENDPOINTS",
    "RELEASE_SUMMARY_KEYS",
    "SELECTION_RULES",
    "ZoneBTrustedJudge",
    "lifecycle_after_zone_b_verdict",
    "release_view",
]

COHORT_EVENT_TYPE: Final = "ZONE_B_COHORT_EVALUATED"
JUDGE_POLICY_VERSION: Final = "zone_b_trusted_judge/1.0"
OOS_STAGE: Final = 4
SELECTION_RULES: Final = ("ALL_MEETING_CRITERIA", "BEST_BY_PRIMARY_ENDPOINT")
PRIMARY_ENDPOINTS: Final = ("net_sharpe", "net_calmar")
ECONOMIC_RULE: Final = "CALMAR_OR_SHARPE"
RELEASE_SUMMARY_KEYS: Final = ("net_calmar", "net_sharpe", "max_drawdown", "trade_count")
ECONOMIC_THRESHOLD_NOT_MET: Final = "ECONOMIC_THRESHOLD_NOT_MET"
INSUFFICIENT_EVIDENCE: Final = "INSUFFICIENT_EVIDENCE"
NON_ISOLATED_EXECUTION: Final = "NON_ISOLATED_EXECUTION"
NOT_SELECTED: Final = "NOT_SELECTED_BY_FROZEN_RULE"
_CRITERIA_LIMITS: Final = ("min_net_calmar", "min_net_sharpe", "max_drawdown_abs")
_CRITERIA_KEYS: Final = frozenset({"economic_rule", *_CRITERIA_LIMITS})


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _real(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyViolationError(f"{label} must be a real number")
    return float(value)


def _optional_metric(metrics: Mapping[str, Any], key: str) -> float | None:
    if key not in metrics:
        raise PolicyViolationError(f"simulation result lacks metric {key!r}")
    value = metrics[key]
    return None if value is None else _real(value, f"metric {key}")


class _Rules:
    """The frozen evaluation terms of one cohort contract."""

    def __init__(self, cohort: CohortContract) -> None:
        if cohort.selection_rule not in SELECTION_RULES:
            raise PolicyViolationError(
                f"cohort selection_rule {cohort.selection_rule!r} is not one of {SELECTION_RULES}"
            )
        if cohort.primary_endpoint not in PRIMARY_ENDPOINTS:
            raise PolicyViolationError(
                f"cohort primary_endpoint {cohort.primary_endpoint!r} is not one of "
                f"{PRIMARY_ENDPOINTS}"
            )
        criteria = cohort.criteria
        if set(criteria) != _CRITERIA_KEYS:
            raise PolicyViolationError(
                f"cohort criteria must pre-register exactly {sorted(_CRITERIA_KEYS)}; "
                f"got {sorted(criteria)}"
            )
        if criteria["economic_rule"] != ECONOMIC_RULE:
            raise PolicyViolationError(f"cohort criteria.economic_rule must be {ECONOMIC_RULE!r}")
        limits = {key: _real(criteria[key], f"criteria.{key}") for key in _CRITERIA_LIMITS}
        if limits["max_drawdown_abs"] < 0:
            raise PolicyViolationError("criteria.max_drawdown_abs must be non-negative")
        if cohort.interim_evaluation:
            raise PolicyViolationError("interim (sequential) cohort evaluation is not supported")
        if cohort.test_count < len(cohort.candidate_ids):
            raise PolicyViolationError("cohort test_count is below its number of candidates")
        if len(set(cohort.candidate_ids)) != len(cohort.candidate_ids) or not cohort.candidate_ids:
            raise PolicyViolationError("cohort candidate_ids must be non-empty and unique")
        primary_tick_bp(cohort)  # the cost basis must be the primary pessimistic cost
        self.selection_rule = cohort.selection_rule
        self.endpoint = cohort.primary_endpoint
        self.min_calmar = limits["min_net_calmar"]
        self.min_sharpe = limits["min_net_sharpe"]
        self.max_drawdown = limits["max_drawdown_abs"]


class _Outcome:
    def __init__(
        self,
        execution: ExecutionStatus,
        evidence: EvidenceStatus | None,
        decision: VerdictDecision | None,
        tags: list[str],
        endpoint: float | None = None,
    ) -> None:
        self.execution = execution
        self.evidence = evidence
        self.decision = decision
        self.tags = tags
        self.endpoint = endpoint


class ZoneBTrustedJudge:
    """Enforce a frozen cohort contract and record the verdicts in the Zone B ledger."""

    def evaluate_cohort(
        self,
        *,
        cohort: CohortContract,
        sim_results: dict[str, dict[str, Any]],
        zone_b_ledger: AppendOnlyLedger,
    ) -> dict[str, VerdictRecord]:
        """동결된 selection_rule 및 사전등록 기준 집행. 중간 추가/변경 거부."""
        ledger = require_zone_b_ledger(zone_b_ledger)
        if not isinstance(cohort, CohortContract):
            raise TypeError("cohort must be a CohortContract")
        cohort = CohortContract.model_validate(cohort.model_dump(mode="python"))
        if not isinstance(sim_results, Mapping):
            raise TypeError("sim_results must map candidate_id -> simulation result")
        rules = _Rules(cohort)
        registered = set(cohort.candidate_ids)
        extra = sorted(str(key) for key in sim_results if key not in registered)
        if extra:
            raise PolicyViolationError(
                f"results for candidates outside the frozen cohort are refused: {extra}"
            )
        missing = sorted(registered - set(sim_results))
        if missing:
            raise PolicyViolationError(
                f"the frozen cohort must be evaluated whole; no results for {missing}"
            )
        self._check_timing(cohort)
        if ledger.query_events(
            table="events", filters={"event_type": COHORT_EVENT_TYPE, "node_id": cohort.cohort_id}
        ) or ledger.query_events(table="verdicts", filters={"cohort_id": cohort.cohort_id}):
            raise PolicyViolationError(
                f"cohort {cohort.cohort_id!r} was already evaluated; a re-run needs a new cohort"
            )

        contract_sha = canonical_json_hash(cohort)
        run_ids: set[str] = set()
        for candidate in cohort.candidate_ids:
            result = sim_results[candidate]
            self._check_recorded(ledger, cohort, contract_sha, candidate, result)
            if result["run_id"] in run_ids:
                raise PolicyViolationError("one simulation run cannot serve two candidates")
            run_ids.add(result["run_id"])

        outcomes = {c: self._assess(sim_results[c], rules) for c in cohort.candidate_ids}
        if rules.selection_rule == "BEST_BY_PRIMARY_ENDPOINT":
            self._select_best(cohort, outcomes)

        policy_version = f"{JUDGE_POLICY_VERSION}+cohort:{contract_sha}"
        verdicts = {
            candidate: self._verdict(
                cohort, sim_results[candidate], outcomes[candidate], policy_version
            )
            for candidate in cohort.candidate_ids
        }
        campaign_id, silo = scope_identity(cohort)
        for candidate, verdict in verdicts.items():
            ledger.insert_record(
                "verdicts",
                {
                    "verdict_id": verdict.verdict_id,
                    "run_id": verdict.run_id,
                    "card_id": candidate,
                    "campaign_id": campaign_id,
                    "stage": OOS_STAGE,
                    "execution_status": verdict.execution_status,
                    "evidence_status": verdict.evidence_status,
                    "decision": verdict.decision,
                    "evidence_class": verdict.evidence_class,
                    "cohort_id": verdict.cohort_id,
                    "policy_version": verdict.policy_version,
                    "failure_tags_json": list(verdict.failure_tags),
                    "decided_at_utc": verdict.decided_at,
                    "payload_json": verdict.model_dump(mode="json", exclude_none=False),
                },
                idempotency_key=str(verdict.verdict_id),
            )
        payload: dict[str, Any] = {
            "cohort_id": cohort.cohort_id,
            "cohort_contract_sha256": contract_sha,
            "selection_rule": cohort.selection_rule,
            "verdict_ids": {c: v.verdict_id for c, v in verdicts.items()},
            "decisions": {
                c: None if v.decision is None else v.decision.value for c, v in verdicts.items()
            },
        }
        ledger.append_event(
            LedgerEvent(
                event_id="zbev_" + canonical_json_hash(payload),
                event_type=COHORT_EVENT_TYPE,
                timestamp=utc_now(),
                actor="zone_b.trusted_judge",
                node_id=cohort.cohort_id,
                campaign_id=campaign_id,
                silo=silo,
                spec_hash=contract_sha,
                policy_version=JUDGE_POLICY_VERSION,
                visibility=EVENT_VISIBILITY,
                correlation_id=cohort.cohort_id,
                idempotency_key=f"{COHORT_EVENT_TYPE}:{cohort.cohort_id}",
                payload=payload,
            )
        )
        return verdicts

    # ------------------------------------------------------------------ checks
    @staticmethod
    def _check_timing(cohort: CohortContract) -> None:
        frozen, evaluation = _utc(cohort.frozen_at), _utc(cohort.evaluation_at)
        if frozen > evaluation:
            raise PolicyViolationError("cohort frozen_at is after its evaluation_at")
        if datetime.now(UTC) < evaluation:
            raise PolicyViolationError(
                f"cohort {cohort.cohort_id!r} may not be evaluated before evaluation_at"
            )

    @staticmethod
    def _check_recorded(
        ledger: AppendOnlyLedger,
        cohort: CohortContract,
        contract_sha: str,
        candidate: str,
        result: object,
    ) -> None:
        if not isinstance(result, Mapping):
            raise TypeError(f"simulation result for {candidate!r} must be a mapping")
        if result.get("cohort_id") != cohort.cohort_id or result.get("candidate_id") != candidate:
            raise PolicyViolationError(
                f"simulation result for {candidate!r} belongs to another cohort or candidate"
            )
        if result.get("cohort_contract_sha256") != contract_sha:
            raise PolicyViolationError(
                f"simulation result for {candidate!r} was produced under a different cohort "
                "contract; a changed contract is a new cohort"
            )
        run_id = result.get("run_id")
        if not isinstance(run_id, str) or not run_id.strip():
            raise PolicyViolationError(f"simulation result for {candidate!r} has no run_id")
        events = ledger.query_events(
            table="events", filters={"event_type": RUN_EVENT_TYPE, "node_id": run_id}
        )
        if len(events) != 1:
            raise PolicyViolationError(
                f"no recorded Zone B run {run_id!r} for candidate {candidate!r}"
            )
        recorded = json.loads(events[0]["payload_json"]).get("result_sha256")
        if recorded != canonical_json_hash(dict(result)):
            raise PolicyViolationError(
                f"simulation result for {candidate!r} does not match the recorded run"
            )

    # ------------------------------------------------------------------ assessment
    @staticmethod
    def _assess(result: Mapping[str, Any], rules: _Rules) -> _Outcome:
        invalid: list[str] = []
        if result.get("isolation") != ISOLATION_DOCKER:
            invalid.append(NON_ISOLATED_EXECUTION)
        if result.get("execution_status") != ExecutionStatus.VALID.value:
            invalid.append(REDACTED_STRATEGY_ERROR)
        if invalid:
            return _Outcome(ExecutionStatus.INVALID, None, None, invalid)
        if result.get("cost_model") != PRIMARY_COST_MODEL:
            raise PolicyViolationError(f"simulation result is not net of {PRIMARY_COST_MODEL!r}")
        metrics = result.get("metrics")
        if not isinstance(metrics, Mapping):
            raise PolicyViolationError("simulation result has no metrics mapping")
        calmar = _optional_metric(metrics, "net_calmar")
        sharpe = _optional_metric(metrics, "net_sharpe")
        drawdown = _optional_metric(metrics, "max_drawdown")
        _optional_metric(metrics, "trade_count")
        short_sample = result.get("short_sample_warning")
        if not isinstance(short_sample, bool):
            raise PolicyViolationError("simulation result short_sample_warning must be a bool")

        shortfall: list[str] = []
        if result.get("account_ruined") is True:
            shortfall.append("ACCOUNT_RUINED")
        if drawdown is None or abs(drawdown) > rules.max_drawdown:
            shortfall.append("MAX_DRAWDOWN")
        calmar_ok = calmar is not None and calmar >= rules.min_calmar
        sharpe_ok = sharpe is not None and sharpe >= rules.min_sharpe
        if not (calmar_ok or sharpe_ok):
            shortfall.append("NET_CALMAR_AND_SHARPE_BELOW_THRESHOLD")
        economic = [ECONOMIC_THRESHOLD_NOT_MET, *shortfall] if shortfall else []
        endpoint = calmar if rules.endpoint == "net_calmar" else sharpe

        if short_sample:
            return _Outcome(
                ExecutionStatus.VALID,
                EvidenceStatus.INCONCLUSIVE,
                VerdictDecision.REJECT,
                [INSUFFICIENT_EVIDENCE, *economic],
            )
        if economic:
            return _Outcome(
                ExecutionStatus.VALID, EvidenceStatus.INCONCLUSIVE, VerdictDecision.REJECT, economic
            )
        return _Outcome(
            ExecutionStatus.VALID,
            EvidenceStatus.SUPPORTED_IN_SCOPE,
            VerdictDecision.ADVANCE,
            [],
            endpoint,
        )

    @staticmethod
    def _select_best(cohort: CohortContract, outcomes: dict[str, _Outcome]) -> None:
        """Keep ADVANCE only for the best primary endpoint (ties: registration order)."""
        best: str | None = None
        for candidate in cohort.candidate_ids:
            outcome = outcomes[candidate]
            if outcome.decision is not VerdictDecision.ADVANCE or outcome.endpoint is None:
                continue
            current = None if best is None else outcomes[best].endpoint
            if current is None or outcome.endpoint > current:
                best = candidate
        for candidate, outcome in outcomes.items():
            if outcome.decision is VerdictDecision.ADVANCE and candidate != best:
                outcome.decision = VerdictDecision.REJECT
                outcome.tags = [NOT_SELECTED]

    @staticmethod
    def _verdict(
        cohort: CohortContract,
        result: Mapping[str, Any],
        outcome: _Outcome,
        policy_version: str,
    ) -> VerdictRecord:
        valid = outcome.execution is ExecutionStatus.VALID
        exposed = cohort.evidence_scope.get("window_exposed_before_evaluation")
        if not valid:
            evidence_class = EvidenceClass.NOT_EVALUATED
        elif exposed is False:
            evidence_class = EvidenceClass.INDEPENDENT_OOS
        else:
            evidence_class = EvidenceClass.HISTORICAL_PASS
        raw_metrics = result.get("metrics") if valid else {}
        metrics = (
            {str(k): None if v is None else _real(v, str(k)) for k, v in raw_metrics.items()}
            if isinstance(raw_metrics, Mapping)
            else {}
        )
        scope: dict[str, Any] = {
            **cohort.evidence_scope,
            "zone": "ZONE_B",
            "cohort_id": cohort.cohort_id,
            "candidate_id": result["candidate_id"],
            "stage": OOS_STAGE,
            "run_id": result["run_id"],
            "period_start": result.get("period_start"),
            "period_end": result.get("period_end"),
            "cost_model": PRIMARY_COST_MODEL,
        }
        uncertainty: dict[str, Any] = {
            "short_sample_warning": result.get("short_sample_warning"),
            "account_ruined": result.get("account_ruined"),
            "selection_rule": cohort.selection_rule,
            "isolation": result.get("isolation"),
            "reference_columns_informational_only": True,
        }
        decided_at = utc_now()
        content = {
            "scope": scope,
            "execution_status": outcome.execution.value,
            "evidence_status": None if outcome.evidence is None else outcome.evidence.value,
            "decision": None if outcome.decision is None else outcome.decision.value,
            "evidence_class": evidence_class.value,
            "failure_tags": outcome.tags,
            "metrics": metrics,
            "decided_at": decided_at,
        }
        return VerdictRecord(
            verdict_id="zbverdict_" + canonical_json_hash(content),
            run_id=str(result["run_id"]),
            execution_status=outcome.execution,
            evidence_status=outcome.evidence,
            decision=outcome.decision,
            evidence_class=evidence_class,
            evidence_scope=scope,
            cohort_id=cohort.cohort_id,
            policy_version=policy_version,
            failure_tags=list(outcome.tags),
            sharpe=metrics.get("net_sharpe"),
            metrics=metrics,
            uncertainty=uncertainty,
            decided_at=decided_at,
        )


def lifecycle_after_zone_b_verdict(verdict: VerdictRecord) -> OwnLifecycleState:
    """``OOS_EVALUATED`` -> ``LIVE_PILOT_READY | REJECTED`` (UD-03), or ``INVALID``."""
    if verdict.execution_status is ExecutionStatus.INVALID:
        return OwnLifecycleState.INVALID
    if verdict.execution_status is ExecutionStatus.BLOCKED:
        return OwnLifecycleState.BLOCKED_EXECUTION
    if verdict.decision is VerdictDecision.ADVANCE:
        return OwnLifecycleState.LIVE_PILOT_READY
    if verdict.decision is VerdictDecision.REJECT:
        return OwnLifecycleState.REJECTED
    raise ValueError(f"verdict {verdict.verdict_id!r} has no Zone B lifecycle mapping")


def release_view(verdict: VerdictRecord) -> dict[str, Any]:
    """Raw Zone B verdict for the Release Filter (still Zone B internal: never send as is)."""
    scope = verdict.evidence_scope or {}
    candidate = scope.get("candidate_id")
    if not isinstance(candidate, str) or not candidate:
        raise PolicyViolationError("verdict evidence_scope names no candidate_id")
    raw = verdict.model_dump(mode="json", exclude_none=False)
    raw["candidate_id"] = candidate
    raw["metrics_summary"] = {
        key: verdict.metrics[key] for key in RELEASE_SUMMARY_KEYS if key in verdict.metrics
    }
    return raw
