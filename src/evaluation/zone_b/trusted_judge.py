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

* a process that the host could not start -> ``INVALID`` with ``HOST_START_FAILED`` only (no
  evidence, no decision, nothing about the strategy; the attempt stays used);
* non-isolated, failed or causality-inconsistent execution -> ``INVALID`` (no evidence,
  no decision; tags ``NON_ISOLATED_EXECUTION`` / ``LOOKAHEAD`` / redaction token);
* short sample -> ``INCONCLUSIVE + REJECT`` with ``INSUFFICIENT_EVIDENCE``;
* criteria missed -> ``INCONCLUSIVE + REJECT`` with ``ECONOMIC_THRESHOLD_NOT_MET``;
* criteria met -> ``SUPPORTED_IN_SCOPE + ADVANCE`` (``LIVE_PILOT_READY``), unless the frozen
  selection rule picks another candidate (``REJECT`` with ``NOT_SELECTED_BY_FROZEN_RULE``).

``INDEPENDENT_OOS`` requires a valid Tier A run and a matching local exposure binding.
The judge uses a private immutable snapshot of the recorded results throughout evaluation.
"""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, Final, cast

from core.contracts import (
    EvidenceClass,
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    VerdictDecision,
    ZoneId,
    canonical_json_hash,
)
from core.exceptions import AppendOnlyViolationError, PolicyViolationError
from core.schemas import CohortContract, VerdictRecord
from evaluation.exposure import ExposureGraph, evidence_scopes_overlap, scope_time
from evaluation.zone_b.trusted_runner import (
    HOST_START_FAILED,
    ISOLATION_DOCKER,
    LOOKAHEAD_COVERAGE_INSUFFICIENT,
    LOOKAHEAD_REPLAY_ERROR,
    METRICS_SUMMARY_KEYS,
    PRIMARY_COST_MODEL,
    REDACTED_STRATEGY_ERROR,
    RUN_EVENT_TYPE,
    Clock,
    FrozenTerms,
    Registration,
    _norm,
    claimed_run_id,
    exposure_history_pin,
    exposure_scope_covers_run,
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
    "ExposureBinding",
    "ZoneBTrustedJudge",
    "checked_metrics",
    "completion_event",
    "find_evaluation_claim",
    "lifecycle_after_zone_b_verdict",
    "recorded_verdict",
    "release_view",
    "resolve_exposure_binding",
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
EXPOSURE_UNVERIFIED: Final = "EXPOSURE_UNVERIFIED"
_CANDIDATE_ACCESS: Final = "COHORT_CANDIDATE_ACCESS"
_CLASSIFICATION: Final = "EVIDENCE_CLASSIFICATION"
# Scopes of every other local cohort that already admitted, classified, judged or ran.
_OTHER_USED_SCOPES: Final = """
    SELECT c.evidence_scope_json
    FROM cohorts AS c
    WHERE c.cohort_id <> ?
      AND (
        EXISTS (
            SELECT 1 FROM exposures AS e
            WHERE e.cohort_id = c.cohort_id AND e.source IN (?, ?)
        )
        OR EXISTS (SELECT 1 FROM verdicts AS v WHERE v.cohort_id = c.cohort_id)
        OR EXISTS (
            SELECT 1 FROM runs AS r
            WHERE r.stage = 4 AND json_extract(r.payload_json, '$.cohort_id') = c.cohort_id
        )
      )
"""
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


def _snapshot_results(sim_results: object) -> Mapping[str, Mapping[str, Any]]:
    if type(sim_results) is not dict:
        raise PolicyViolationError("sim_results must be a plain dict")
    remaining = 9_999  # the outer dictionary counts as the first node

    def freeze(value: Any, depth: int) -> Any:
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > 32:
            raise PolicyViolationError("simulation results exceed the snapshot size or depth limit")
        kind = type(value)
        if kind is dict:
            return MappingProxyType(
                {key: freeze(item, depth + 1) for key, item in checked_items(value)}
            )
        if kind in (list, tuple):
            return tuple(freeze(item, depth + 1) for item in value)
        if value is None or kind in (str, int, bool) or (kind is float and math.isfinite(value)):
            return value
        raise PolicyViolationError("simulation results must contain plain finite JSON values")

    def checked_items(value: dict[Any, Any]) -> list[tuple[str, Any]]:
        nonlocal remaining
        if 2 * len(value) > remaining:
            raise PolicyViolationError("simulation results exceed the snapshot size limit")
        items = list(value.items())
        if any(type(key) is not str for key, _ in items):
            raise PolicyViolationError("simulation result keys must be plain strings")
        remaining -= len(items)
        return items

    try:
        items = checked_items(sim_results)
        if any(type(value) is not dict for _, value in items):
            raise PolicyViolationError("each simulation result must be a plain dict")
        snapshots = {candidate: freeze(value, 1) for candidate, value in items}
    except RuntimeError as exc:
        raise PolicyViolationError("simulation results changed during snapshot capture") from exc
    return MappingProxyType(snapshots)


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


@dataclass(frozen=True)
class ExposureBinding:
    cohort_row_policy_hash: str
    classification_ids: tuple[str, ...]
    candidate_access_id: str
    data_min_event_utc: datetime
    binding_sha256: str


def _classification_minimum(
    row: Mapping[str, Any], scope: Mapping[str, Any], terms: FrozenTerms
) -> datetime | None:
    payload = json.loads(row["payload_json"])
    evidence = json.loads(row["evidence_scope_json"])
    minimum = scope_time(payload.get("data_min_event_utc"))
    if (
        payload.get("evidence_class") != EvidenceClass.INDEPENDENT_OOS.value
        or payload.get("policy_hash") != terms.contract_sha256
        or canonical_json_hash(evidence) != canonical_json_hash({**scope, "data_accessed": False})
        or scope_time(payload.get("frozen_at_utc")) != terms.frozen_at
        or minimum is None
        or not terms.window_start <= minimum <= terms.window_end
    ):
        return None
    record = {
        "cohort_id": row["cohort_id"],
        "source": row["source"],
        "evidence_scope_json": evidence,
        "payload_json": payload,
    }
    return (
        minimum if row["exposure_id"] == "evidence_class:" + canonical_json_hash(record) else None
    )


class _SharedSnapshot:
    """Serve ``ExposureGraph`` reads from an already open reader transaction.

    ``ExposureGraph`` only opens ``ledger._reader()``; handing it this view keeps the graph
    walk on the same SQLite snapshot as every other provenance read of the resolver.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def _reader(self) -> Iterator[sqlite3.Connection]:
        yield self._connection


def resolve_exposure_binding(
    exposure_ledger: AppendOnlyLedger | None,
    registration: Registration,
    candidate_id: str,
    snapshot: Mapping[str, Any],
) -> ExposureBinding | None:
    """Resolve the cohort, all classifications and candidate admission in one read snapshot.

    The ledger must be a Zone A ledger and, when the registration pinned one, that very
    file, cohort row and ledger history. The cohort needs exactly one idempotency record.
    The scope must cover the evaluated instrument and window. The classifications are not
    trusted on their own: the cohort's local registration time must precede every
    classified data minimum, and the scope is re-checked against the ledger's exposure
    graph and every other cohort that used it, all inside the same read snapshot.
    """
    try:
        if exposure_ledger is None or exposure_ledger.zone is not ZoneId.ZONE_A:
            return None
        terms = registration.terms
        scope = terms.cohort.evidence_scope
        cohort_id = terms.cohort.cohort_id
        if (
            scope.get("exposure_check_ref") != cohort_id
            or scope.get("window_exposed_before_evaluation") is not False
            or terms.window_start < max(terms.frozen_at, registration.registered_at)
        ):
            return None
        if not exposure_scope_covers_run(terms):
            return None
        anchor = registration.exposure_cohort_anchor
        pinned_path = registration.exposure_ledger_path
        if pinned_path is not None and _norm(exposure_ledger.db_path) != pinned_path:
            return None
        access_id = "cohort_access:" + canonical_json_hash(
            {"cohort_id": cohort_id, "card_id": candidate_id}
        )
        with exposure_ledger._reader() as connection:
            cohorts = connection.execute(
                "SELECT * FROM cohorts WHERE cohort_id = ?", (cohort_id,)
            ).fetchall()
            if len(cohorts) != 1:
                return None
            cohort_row = dict(cohorts[0])
            cohort_payload = json.loads(cohort_row["payload_json"])
            policy_hash = cohort_payload.get("policy_hash")
            candidates = cohort_payload.get("candidate_ids")
            if (
                policy_hash != terms.contract_sha256
                or type(candidates) is not list
                or candidate_id not in candidates
                or canonical_json_hash(json.loads(cohort_row["evidence_scope_json"]))
                != canonical_json_hash(scope)
            ):
                return None
            idempotency = connection.execute(
                "SELECT * FROM record_idempotency WHERE table_name = ? AND idempotency_key = ?",
                ("cohorts", cohort_id),
            ).fetchall()
            classifications = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM exposures WHERE cohort_id = ? AND source = ? ORDER BY exposure_id",
                    (cohort_id, "EVIDENCE_CLASSIFICATION"),
                )
            ]
            admitted = connection.execute(
                "SELECT * FROM exposures WHERE exposure_id = ? AND cohort_id = ? AND source = ?",
                (access_id, cohort_id, "COHORT_CANDIDATE_ACCESS"),
            ).fetchall()
            other_scopes = [
                json.loads(row["evidence_scope_json"])
                for row in connection.execute(
                    _OTHER_USED_SCOPES, (cohort_id, _CANDIDATE_ACCESS, _CLASSIFICATION)
                )
            ]
            exposed, _ = ExposureGraph(
                cast(AppendOnlyLedger, _SharedSnapshot(connection))
            ).scope_exposure(scope, list(terms.cohort.candidate_ids))
            history = (
                None if anchor is None else exposure_history_pin(connection, anchor["history_seq"])
            )
        if len(idempotency) != 1:
            return None
        idem_row = dict(idempotency[0])
        cohort_registered = scope_time(cohort_row["created_at_utc"], allow_date=False)
        idem_created = scope_time(idem_row["created_at_utc"], allow_date=False)
        if (
            cohort_registered is None
            or idem_created is None
            or idem_row["row_seq_id"] != cohort_row["seq_id"]
        ):
            return None
        if anchor is not None and anchor != {
            "cohort_seq_id": cohort_row["seq_id"],
            "cohort_created_at_utc": cohort_row["created_at_utc"],
            "idempotency_created_at_utc": idem_row["created_at_utc"],
            "cohort_row_sha256": canonical_json_hash(cohort_row),
            **(history or {}),
        }:
            return None
        # Every admission must have consumed a local budget reservation.
        reservations = [
            json.loads(row["payload_json"]).get("budget_reservation_id") for row in admitted
        ]
        if any(type(value) is not str or not value.strip() for value in reservations):
            return None
        if len(admitted) != 1:
            return None
        admission = dict(admitted[0])
        admission_payload = json.loads(admission["payload_json"])
        if (
            admission_payload.get("card_id") != candidate_id
            or admission_payload.get("policy_hash") != policy_hash
        ):
            return None
        period_start = scope_time(snapshot.get("period_start"))
        if not classifications or period_start is None:
            return None
        # A backdated cohorts.created_at_utc cannot predate its own idempotency record.
        registered_floor = max(cohort_registered, idem_created)
        minima: list[datetime] = []
        for row in classifications:
            minimum = _classification_minimum(row, scope, terms)
            if minimum is None or period_start < minimum:
                return None
            captured = scope_time(
                json.loads(row["payload_json"]).get("prospective_captured_utc"), allow_date=False
            )
            if (
                captured is None
                or not terms.frozen_at < minimum <= captured
                or registered_floor > minimum
            ):
                return None
            minima.append(minimum)
        if exposed or any(
            not isinstance(previous, dict) or evidence_scopes_overlap(scope, previous)
            for previous in other_scopes
        ):
            return None
        return ExposureBinding(
            cohort_row_policy_hash=terms.contract_sha256,
            classification_ids=tuple(row["exposure_id"] for row in classifications),
            candidate_access_id=access_id,
            data_min_event_utc=max(minima),
            binding_sha256=canonical_json_hash(
                {
                    "cohort": cohort_row,
                    "classifications": classifications,
                    "candidate_access": admission,
                }
            ),
        )
    except Exception:  # noqa: BLE001 - unresolved provenance must always fail closed
        # Any unavailable or malformed provenance is explicitly downgraded by the judge.
        return None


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
        exposure_ledger: AppendOnlyLedger | None = None,
    ) -> dict[str, VerdictRecord]:
        """동결된 selection_rule 및 사전등록 기준 집행. 중간 추가/변경 거부."""
        ledger = require_zone_b_ledger(zone_b_ledger)
        if not isinstance(cohort, CohortContract):
            raise TypeError("cohort must be a CohortContract")
        registration = require_registration(ledger, cohort)
        terms = registration.terms
        snapshot = _snapshot_results(sim_results)
        registered = set(terms.cohort.candidate_ids)
        if any(key not in registered for key in snapshot):
            raise PolicyViolationError(
                "results for candidates outside the frozen cohort are refused"
            )
        missing = sorted(registered - set(snapshot))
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
            candidate: self._check_recorded(ledger, registration, candidate, snapshot[candidate])
            for candidate in terms.cohort.candidate_ids
        }
        bindings = {
            candidate: resolve_exposure_binding(exposure_ledger, registration, candidate, result)
            for candidate, result in snapshot.items()
        }
        binding_hashes = {
            candidate: binding.binding_sha256 if binding is not None else None
            for candidate, binding in bindings.items()
        }
        claim = self._claim(ledger, terms, hashes, stamp(now), binding_hashes)
        claimed_bindings = claim.get("exposure_binding_sha256", {})

        outcomes = {c: self._assess(snapshot[c], terms) for c in terms.cohort.candidate_ids}
        if terms.selection_rule == "BEST_BY_PRIMARY_ENDPOINT":
            self._select_best(terms.cohort, outcomes)
        verdicts = {
            candidate: self._verdict(
                registration,
                snapshot[candidate],
                outcomes[candidate],
                claim,
                bindings[candidate]
                if claimed_bindings.get(candidate) == binding_hashes[candidate]
                else None,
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
        ledger: AppendOnlyLedger,
        terms: FrozenTerms,
        hashes: dict[str, str],
        decided_at: str,
        binding_hashes: dict[str, str | None],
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
                "exposure_binding_sha256": binding_hashes,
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
        return existing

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
        digest = canonical_json_hash(_thaw(result))
        if json.loads(events[0]["payload_json"]).get("result_sha256") != digest:
            raise PolicyViolationError(
                f"simulation result for {candidate!r} does not match the recorded run"
            )
        return digest

    # ------------------------------------------------------------------ assessment
    @staticmethod
    def _assess(result: Mapping[str, Any], terms: FrozenTerms) -> _Outcome:
        if result.get("error") == HOST_START_FAILED:
            return _Outcome(ExecutionStatus.INVALID, None, None, [HOST_START_FAILED])
        coverage = result.get("leakage_coverage")
        missing_coverage = not isinstance(coverage, Mapping) or coverage.get("covered") is not True
        if result.get("error") == LOOKAHEAD_COVERAGE_INSUFFICIENT or (
            result.get("execution_status") == ExecutionStatus.VALID.value and missing_coverage
        ):
            return _Outcome(
                ExecutionStatus.INVALID,
                EvidenceStatus.INCONCLUSIVE,
                VerdictDecision.REJECT,
                [INSUFFICIENT_EVIDENCE, LOOKAHEAD_COVERAGE_INSUFFICIENT],
            )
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
    def _evidence_class(valid: bool, binding: ExposureBinding | None) -> EvidenceClass:
        if not valid:
            return EvidenceClass.NOT_EVALUATED
        return (
            EvidenceClass.INDEPENDENT_OOS if binding is not None else EvidenceClass.HISTORICAL_PASS
        )

    def _verdict(
        self,
        registration: Registration,
        result: Mapping[str, Any],
        outcome: _Outcome,
        claim: Mapping[str, Any],
        binding: ExposureBinding | None,
    ) -> VerdictRecord:
        terms = registration.terms
        valid = outcome.execution is ExecutionStatus.VALID
        evidence_class = self._evidence_class(valid, binding)
        tags = list(outcome.tags)
        if evidence_class is not EvidenceClass.INDEPENDENT_OOS:
            tags.append(EXPOSURE_UNVERIFIED)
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
            "failure_tags": tags,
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
            failure_tags=tags,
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
    """Serialize a Zone B verdict for internal inspection."""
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
