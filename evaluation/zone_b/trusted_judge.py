"""Zone B Trusted Judge: apply a frozen cohort contract to recorded simulation results (T2_01).

The judge evaluates a cohort only under its registered frozen contract (see
``trusted_runner.register_frozen_cohort``), only from results the Trusted Runner recorded
for the single authorized attempt of each candidate (run id claimed in the ledger, result
hash matching the run event, strategy digest equal to the registered one), and only after
``evaluation_at``. It enforces the pre-registered candidate set, statistics, selection rule
and economic criteria, and refuses a second evaluation of the same cohort (no retries,
additions or policy changes, 04 §5).

Publication is atomic per cohort. The judge first appends one evaluation claim (unique
idempotency key, random claim id); a concurrent judge loses that append and is refused.
Verdict ids and the completion event are deterministic functions of the claim, so a judge
interrupted after its claim can be resumed with the same results and writes exactly the
same records (one verdict per candidate, one completion event).

Verdict mapping (03 §6.2, UD-01):

* non-isolated, failed or causality-inconsistent execution -> ``INVALID`` (no evidence,
  no decision; tags ``NON_ISOLATED_EXECUTION`` / ``LOOKAHEAD`` / redaction token);
* short sample -> ``INCONCLUSIVE + REJECT`` with ``INSUFFICIENT_EVIDENCE``;
* criteria missed -> ``INCONCLUSIVE + REJECT`` with ``ECONOMIC_THRESHOLD_NOT_MET``;
* criteria met -> ``SUPPORTED_IN_SCOPE + ADVANCE`` (``LIVE_PILOT_READY``), unless the frozen
  selection rule picks another candidate (``REJECT`` with ``NOT_SELECTED_BY_FROZEN_RULE``).

``evidence_class`` is ``INDEPENDENT_OOS`` only for a valid Tier A run whose whole window
starts at or after both ``frozen_at`` and the registration, and whose evidence scope states
``window_exposed_before_evaluation: false`` with a non-blank ``exposure_check_ref`` naming
the exposure check. Anything else yields ``HISTORICAL_PASS`` (fail closed, P0-02).
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Mapping
from typing import Any, Final

from core.contracts import (
    EvidenceClass,
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    VerdictDecision,
    canonical_json_hash,
)
from core.exceptions import AppendOnlyViolationError, PolicyViolationError
from core.schemas import CohortContract, VerdictRecord
from evaluation.zone_b.trusted_runner import (
    ISOLATION_DOCKER,
    LOOKAHEAD_REPLAY_ERROR,
    METRICS_SUMMARY_KEYS,
    PRIMARY_COST_MODEL,
    REDACTED_STRATEGY_ERROR,
    RUN_EVENT_TYPE,
    Clock,
    FrozenTerms,
    Registration,
    claimed_run_id,
    require_registration,
    require_zone_b_ledger,
    stamp,
    system_clock,
    zone_b_event,
)
from registry.ledger import AppendOnlyLedger

__all__ = [
    "CLAIM_EVENT_TYPE",
    "COHORT_EVENT_TYPE",
    "OOS_STAGE",
    "ZoneBTrustedJudge",
    "checked_metrics",
    "completion_event",
    "find_evaluation_claim",
    "lifecycle_after_zone_b_verdict",
    "recorded_verdict",
    "release_view",
]

COHORT_EVENT_TYPE: Final = "ZONE_B_COHORT_EVALUATED"
CLAIM_EVENT_TYPE: Final = "ZONE_B_COHORT_EVALUATION_CLAIM"
JUDGE_POLICY_VERSION: Final = "zone_b_trusted_judge/2.0"
OOS_STAGE: Final = 4
ECONOMIC_THRESHOLD_NOT_MET: Final = "ECONOMIC_THRESHOLD_NOT_MET"
INSUFFICIENT_EVIDENCE: Final = "INSUFFICIENT_EVIDENCE"
NON_ISOLATED_EXECUTION: Final = "NON_ISOLATED_EXECUTION"
LOOKAHEAD: Final = "LOOKAHEAD"
NOT_SELECTED: Final = "NOT_SELECTED_BY_FROZEN_RULE"
_RESULT_METRICS: Final = (
    "net_calmar",
    "net_sharpe",
    "max_drawdown",
    "trade_count",
    "net_cagr",
    "total_return",
    "pessimistic_cost_ratio",
    "zero_fee_info_ratio",
    "c_star_one_way_bp",
)


def _metric(metrics: Mapping[str, Any], key: str) -> float | None:
    if key not in metrics:
        raise PolicyViolationError(f"simulation result lacks metric {key!r}")
    value = metrics[key]
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyViolationError(f"metric {key} must be a real number or null")
    number = float(value)
    if not math.isfinite(number):
        raise PolicyViolationError(f"metric {key} must be finite")
    return number


def checked_metrics(metrics: object) -> dict[str, float | None]:
    """The runner's metric set, with every value inside its domain (or refused)."""
    if not isinstance(metrics, Mapping) or set(metrics) != set(_RESULT_METRICS):
        raise PolicyViolationError("simulation result metrics are not the runner's metric set")
    values = {key: _metric(metrics, key) for key in _RESULT_METRICS}
    trades = values["trade_count"]
    if trades is None or trades < 0 or not trades.is_integer():
        raise PolicyViolationError("metric trade_count must be a non-negative integer")
    drawdown = values["max_drawdown"]
    if drawdown is not None and drawdown > 0:
        raise PolicyViolationError("metric max_drawdown must be non-positive")
    return values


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


def find_evaluation_claim(ledger: AppendOnlyLedger, cohort_id: str) -> dict[str, Any] | None:
    """The cohort's evaluation claim payload, if one was appended."""
    rows = ledger.query_events(
        table="events", filters={"event_type": CLAIM_EVENT_TYPE, "node_id": cohort_id}
    )
    if not rows:
        return None
    if len(rows) != 1:
        raise PolicyViolationError(f"cohort {cohort_id!r} has conflicting evaluation claims")
    claim = json.loads(rows[0]["payload_json"])
    if not isinstance(claim, dict):
        raise PolicyViolationError(f"cohort {cohort_id!r} evaluation claim is malformed")
    return claim


def completion_event(ledger: AppendOnlyLedger, cohort_id: str) -> dict[str, Any] | None:
    rows = ledger.query_events(
        table="events", filters={"event_type": COHORT_EVENT_TYPE, "node_id": cohort_id}
    )
    if not rows:
        return None
    if len(rows) != 1:
        raise PolicyViolationError(f"cohort {cohort_id!r} has conflicting completion events")
    payload = json.loads(rows[0]["payload_json"])
    if not isinstance(payload, dict):
        raise PolicyViolationError(f"cohort {cohort_id!r} completion event is malformed")
    return payload


class ZoneBTrustedJudge:
    """Enforce a frozen cohort contract and record the verdicts in the Zone B ledger."""

    def __init__(self, *, clock: Clock = system_clock) -> None:
        self._clock = clock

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
        registration = require_registration(ledger, cohort)
        terms = registration.terms
        if not isinstance(sim_results, Mapping):
            raise TypeError("sim_results must map candidate_id -> simulation result")
        registered = set(terms.cohort.candidate_ids)
        if any(key not in registered for key in sim_results):
            raise PolicyViolationError(
                "results for candidates outside the frozen cohort are refused"
            )
        missing = sorted(registered - set(sim_results))
        if missing:
            raise PolicyViolationError(
                f"the frozen cohort must be evaluated whole; no results for {missing}"
            )
        now = self._clock()
        if now < terms.evaluation_at:
            raise PolicyViolationError(
                f"cohort {terms.cohort.cohort_id!r} may not be evaluated before evaluation_at"
            )
        hashes = {
            candidate: self._check_recorded(ledger, registration, candidate, sim_results[candidate])
            for candidate in terms.cohort.candidate_ids
        }
        claim = self._claim(ledger, terms, hashes, stamp(now))

        outcomes = {c: self._assess(sim_results[c], terms) for c in terms.cohort.candidate_ids}
        if terms.selection_rule == "BEST_BY_PRIMARY_ENDPOINT":
            self._select_best(terms.cohort, outcomes)
        verdicts = {
            candidate: self._verdict(
                registration, sim_results[candidate], outcomes[candidate], claim
            )
            for candidate in terms.cohort.candidate_ids
        }
        for candidate, verdict in verdicts.items():
            ledger.insert_record(
                "verdicts",
                {
                    "verdict_id": verdict.verdict_id,
                    "run_id": verdict.run_id,
                    "card_id": candidate,
                    "campaign_id": terms.campaign_id,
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
            "cohort_id": terms.cohort.cohort_id,
            "cohort_contract_sha256": terms.contract_sha256,
            "claim_id": claim["claim_id"],
            "selection_rule": terms.selection_rule,
            "verdict_ids": {c: v.verdict_id for c, v in verdicts.items()},
            "decisions": {
                c: None if v.decision is None else v.decision.value for c, v in verdicts.items()
            },
        }
        ledger.append_event(
            zone_b_event(
                COHORT_EVENT_TYPE,
                node_id=terms.cohort.cohort_id,
                campaign_id=terms.campaign_id,
                silo=terms.silo,
                spec_hash=terms.contract_sha256,
                actor="zone_b.trusted_judge",
                timestamp=str(claim["decided_at"]),
                payload=payload,
                idempotency_key=f"{COHORT_EVENT_TYPE}:{terms.cohort.cohort_id}",
                correlation_id=terms.cohort.cohort_id,
                policy_version=JUDGE_POLICY_VERSION,
            )
        )
        return verdicts

    # ------------------------------------------------------------------ claim
    @staticmethod
    def _claim(
        ledger: AppendOnlyLedger, terms: FrozenTerms, hashes: dict[str, str], decided_at: str
    ) -> dict[str, Any]:
        """Claim the cohort's single evaluation, or resume an interrupted one exactly."""
        cohort_id = terms.cohort.cohort_id
        existing = find_evaluation_claim(ledger, cohort_id)
        if existing is None:
            claim: dict[str, Any] = {
                "cohort_id": cohort_id,
                "claim_id": uuid.uuid4().hex,
                "cohort_contract_sha256": terms.contract_sha256,
                "result_sha256": dict(sorted(hashes.items())),
                "decided_at": decided_at,
            }
            try:
                ledger.append_event(
                    zone_b_event(
                        CLAIM_EVENT_TYPE,
                        node_id=cohort_id,
                        campaign_id=terms.campaign_id,
                        silo=terms.silo,
                        spec_hash=terms.contract_sha256,
                        actor="zone_b.trusted_judge",
                        timestamp=decided_at,
                        payload=claim,
                        idempotency_key=f"{CLAIM_EVENT_TYPE}:{cohort_id}",
                        correlation_id=cohort_id,
                        policy_version=JUDGE_POLICY_VERSION,
                    )
                )
            except AppendOnlyViolationError:
                raise PolicyViolationError(
                    f"cohort {cohort_id!r} is already being evaluated; a re-run needs a new cohort"
                ) from None
            return claim
        if completion_event(ledger, cohort_id) is not None:
            raise PolicyViolationError(
                f"cohort {cohort_id!r} was already evaluated; a re-run needs a new cohort"
            )
        if (
            existing.get("cohort_contract_sha256") != terms.contract_sha256
            or existing.get("result_sha256") != dict(sorted(hashes.items()))
            or not isinstance(existing.get("claim_id"), str)
            or not isinstance(existing.get("decided_at"), str)
        ):
            raise PolicyViolationError(
                f"cohort {cohort_id!r} has an unfinished evaluation over other results"
            )
        return existing  # resume: same claim, so the same verdict ids and completion event

    # ------------------------------------------------------------------ checks
    @staticmethod
    def _check_recorded(
        ledger: AppendOnlyLedger,
        registration: Registration,
        candidate: str,
        result: object,
    ) -> str:
        terms = registration.terms
        if not isinstance(result, Mapping):
            raise TypeError(f"simulation result for {candidate!r} must be a mapping")
        if (
            result.get("cohort_id") != terms.cohort.cohort_id
            or result.get("candidate_id") != candidate
        ):
            raise PolicyViolationError(
                f"simulation result for {candidate!r} belongs to another cohort or candidate"
            )
        if result.get("cohort_contract_sha256") != terms.contract_sha256:
            raise PolicyViolationError(
                f"simulation result for {candidate!r} was produced under a different cohort "
                "contract; a changed contract is a new cohort"
            )
        if result.get("strategy_sha256") != registration.code_sha256[candidate]:
            raise PolicyViolationError(
                f"simulation result for {candidate!r} did not run the registered frozen code"
            )
        run_id = result.get("run_id")
        if not isinstance(run_id, str) or run_id != claimed_run_id(
            ledger, terms.cohort.cohort_id, candidate
        ):
            raise PolicyViolationError(
                f"simulation result for {candidate!r} is not the candidate's authorized attempt"
            )
        events = ledger.query_events(
            table="events", filters={"event_type": RUN_EVENT_TYPE, "node_id": run_id}
        )
        if len(events) != 1:
            raise PolicyViolationError(f"no recorded Zone B run for candidate {candidate!r}")
        digest = canonical_json_hash(dict(result))
        if json.loads(events[0]["payload_json"]).get("result_sha256") != digest:
            raise PolicyViolationError(
                f"simulation result for {candidate!r} does not match the recorded run"
            )
        return digest

    # ------------------------------------------------------------------ assessment
    @staticmethod
    def _assess(result: Mapping[str, Any], terms: FrozenTerms) -> _Outcome:
        invalid: list[str] = []
        if result.get("isolation") != ISOLATION_DOCKER:
            invalid.append(NON_ISOLATED_EXECUTION)
        if result.get("error") == LOOKAHEAD_REPLAY_ERROR:
            invalid.append(LOOKAHEAD)
        if (
            result.get("execution_status") != ExecutionStatus.VALID.value
            or result.get("leakage_audit_passed") is not True
        ):
            invalid.append(REDACTED_STRATEGY_ERROR)
        if invalid:
            return _Outcome(ExecutionStatus.INVALID, None, None, invalid)
        if result.get("cost_model") != PRIMARY_COST_MODEL:
            raise PolicyViolationError(f"simulation result is not net of {PRIMARY_COST_MODEL!r}")
        metrics = checked_metrics(result.get("metrics"))
        calmar, sharpe = metrics["net_calmar"], metrics["net_sharpe"]
        drawdown = metrics["max_drawdown"]
        short_sample = result.get("short_sample_warning")
        ruined = result.get("account_ruined")
        if not isinstance(short_sample, bool) or not isinstance(ruined, bool):
            raise PolicyViolationError("simulation result warnings must be booleans")

        shortfall: list[str] = []
        if ruined:
            shortfall.append("ACCOUNT_RUINED")
        if drawdown is None or abs(drawdown) > terms.max_drawdown:
            shortfall.append("MAX_DRAWDOWN")
        calmar_ok = calmar is not None and calmar >= terms.min_calmar
        sharpe_ok = sharpe is not None and sharpe >= terms.min_sharpe
        if not (calmar_ok or sharpe_ok):
            shortfall.append("NET_CALMAR_AND_SHARPE_BELOW_THRESHOLD")
        economic = [ECONOMIC_THRESHOLD_NOT_MET, *shortfall] if shortfall else []
        endpoint = calmar if terms.endpoint == "net_calmar" else sharpe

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
    def _evidence_class(registration: Registration, valid: bool) -> EvidenceClass:
        terms = registration.terms
        if not valid:
            return EvidenceClass.NOT_EVALUATED
        scope = terms.cohort.evidence_scope
        reference = scope.get("exposure_check_ref")
        unexposed = scope.get("window_exposed_before_evaluation") is False and (
            isinstance(reference, str) and bool(reference.strip())
        )
        post_freeze = terms.window_start >= max(terms.frozen_at, registration.registered_at)
        return (
            EvidenceClass.INDEPENDENT_OOS
            if unexposed and post_freeze
            else (EvidenceClass.HISTORICAL_PASS)
        )

    def _verdict(
        self,
        registration: Registration,
        result: Mapping[str, Any],
        outcome: _Outcome,
        claim: Mapping[str, Any],
    ) -> VerdictRecord:
        terms = registration.terms
        valid = outcome.execution is ExecutionStatus.VALID
        evidence_class = self._evidence_class(registration, valid)
        metrics: dict[str, float | None] = checked_metrics(result["metrics"]) if valid else {}
        scope: dict[str, Any] = {
            **terms.cohort.evidence_scope,
            "zone": "ZONE_B",
            "cohort_id": terms.cohort.cohort_id,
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
            "selection_rule": terms.selection_rule,
            "isolation": result.get("isolation"),
            "leakage_audit_passed": result.get("leakage_audit_passed"),
            "reference_columns_informational_only": True,
        }
        decided_at = str(claim["decided_at"])
        policy_version = f"{JUDGE_POLICY_VERSION}+cohort:{terms.contract_sha256}"
        content = {
            "claim_id": claim["claim_id"],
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
            cohort_id=terms.cohort.cohort_id,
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
    """Raw Zone B verdict for the Release Filter (still Zone B internal: never send as is).

    The filter re-derives every released value from the recorded verdict named by
    ``verdict_id``; this view is the request, not the source of truth.
    """
    scope = verdict.evidence_scope or {}
    candidate = scope.get("candidate_id")
    if not isinstance(candidate, str) or not candidate:
        raise PolicyViolationError("verdict evidence_scope names no candidate_id")
    raw = verdict.model_dump(mode="json", exclude_none=False)
    raw["candidate_id"] = candidate
    raw["metrics_summary"] = {
        key: verdict.metrics[key] for key in METRICS_SUMMARY_KEYS if key in verdict.metrics
    }
    return raw


def recorded_verdict(ledger: AppendOnlyLedger, verdict_id: str) -> VerdictRecord | None:
    rows = ledger.query_events(table="verdicts", filters={"verdict_id": verdict_id})
    if len(rows) != 1:
        return None
    return VerdictRecord.model_validate(json.loads(rows[0]["payload_json"]))
