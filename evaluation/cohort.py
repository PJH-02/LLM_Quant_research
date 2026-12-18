"""Local pre-registration, single-use cohort access and OOS classification."""

from __future__ import annotations

import json
from datetime import datetime

from pydantic import JsonValue

from core.budget import BudgetManager
from core.contracts import EvidenceClass, canonical_json_hash
from core.exceptions import AppendOnlyViolationError, PolicyViolationError
from core.file_lock import exclusive_file_lock
from core.schemas import BudgetDelta, BudgetRequest, CohortContract
from evaluation.exposure import (
    ExposureGraph,
    evidence_scopes_overlap,
    known_scope_terms,
    scope_time,
)
from registry.ledger import APPEND_ONLY_MESSAGE, AppendOnlyLedger

_BUDGET_METADATA = "evidence_budget_is_not_fdr_control"
_CANDIDATE_ACCESS = "COHORT_CANDIDATE_ACCESS"
_CLASSIFICATION = "EVIDENCE_CLASSIFICATION"


class CohortMutationError(PolicyViolationError):
    """A candidate or policy conflicts with the locked cohort."""


def _campaign_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CohortMutationError("Evidence scope needs an explicit campaign_id")
    return value


class LocalCohortManager:
    def __init__(self, ledger: AppendOnlyLedger, budget_mgr: BudgetManager) -> None:
        self._ledger = ledger
        self._budget = budget_mgr
        self._access_lock = ledger.db_path.with_suffix(".cohort.lock")
        self._install_cohort_guards()

    def preregister_cohort(self, contract: CohortContract) -> str:
        """Lock the candidate list, policy and evidence scope in one local record."""
        contract = CohortContract.model_validate(contract.model_dump())
        scope = contract.evidence_scope
        _campaign_id(scope.get("campaign_id"))
        start = scope_time(scope.get("start_utc"))
        end = scope_time(scope.get("end_utc"), end=True)
        if (
            start is None
            or end is None
            or start > end
            or not known_scope_terms(scope.get("markets"))
            or not known_scope_terms(scope.get("instruments"))
        ):
            raise CohortMutationError(
                "Evidence scope needs a valid UTC interval, markets and instruments"
            )
        if (
            not contract.candidate_ids
            or not all(card_id.strip() for card_id in contract.candidate_ids)
            or len(set(contract.candidate_ids)) != len(contract.candidate_ids)
        ):
            raise CohortMutationError("Locked candidates must be nonblank and unique")
        if datetime.fromisoformat(contract.frozen_at) >= datetime.fromisoformat(
            contract.evaluation_at
        ):
            raise CohortMutationError("The cohort must be frozen before evaluation")
        payload = contract.model_dump(mode="json", exclude={"evidence_scope"})
        payload.update({"policy_hash": canonical_json_hash(contract), _BUDGET_METADATA: True})
        try:
            self._ledger.insert_record(
                "cohorts",
                {
                    "cohort_id": contract.cohort_id,
                    "evidence_scope_json": scope,
                    "purpose": contract.purpose,
                    "primary_endpoint": contract.primary_endpoint,
                    "test_count": contract.test_count,
                    "evaluation_at_utc": contract.evaluation_at,
                    "release_at_utc": contract.release_at,
                    "frozen_at_utc": contract.frozen_at,
                    "payload_json": payload,
                },
                idempotency_key=contract.cohort_id,
            )
        except AppendOnlyViolationError as exc:
            raise CohortMutationError(f"Cohort {contract.cohort_id!r} is already locked") from exc
        return contract.cohort_id

    def _install_cohort_guards(self) -> None:
        # The shared migration is also used by ledgers outside this task.
        with self._ledger._writer() as connection:
            connection.execute(
                "CREATE TRIGGER IF NOT EXISTS trg_cohorts_no_update BEFORE UPDATE ON cohorts "
                f"BEGIN SELECT RAISE(ABORT, '{APPEND_ONLY_MESSAGE}'); END"
            )
            connection.execute(
                "CREATE TRIGGER IF NOT EXISTS trg_cohorts_no_delete BEFORE DELETE ON cohorts "
                f"BEGIN SELECT RAISE(ABORT, '{APPEND_ONLY_MESSAGE}'); END"
            )
            connection.execute(
                "CREATE TRIGGER IF NOT EXISTS trg_cohorts_no_replace BEFORE INSERT ON cohorts "
                "WHEN EXISTS (SELECT 1 FROM cohorts WHERE seq_id = NEW.seq_id "
                "OR cohort_id = NEW.cohort_id) "
                f"BEGIN SELECT RAISE(ABORT, '{APPEND_ONLY_MESSAGE}'); END"
            )

    def assert_candidate_in_locked_cohort(
        self, cohort_id: str, card_id: str, policy_hash: str
    ) -> None:
        """Consume one local budget unit and admit the locked candidate once."""
        rows = self._ledger.query_events(table="cohorts", filters={"cohort_id": cohort_id}, limit=1)
        if not rows:
            raise CohortMutationError(f"Unknown frozen cohort {cohort_id!r}")
        cohort = rows[0]
        contract = json.loads(cohort["payload_json"])
        if policy_hash != contract.get("policy_hash") or card_id not in contract.get(
            "candidate_ids", []
        ):
            raise CohortMutationError(f"Candidate or policy is outside locked cohort {cohort_id!r}")
        scope = json.loads(cohort["evidence_scope_json"])
        campaign_id = _campaign_id(scope.get("campaign_id"))
        access_id = "cohort_access:" + canonical_json_hash(
            {"cohort_id": cohort_id, "card_id": card_id}
        )
        # A separate file lock lets BudgetManager deliver its events to this ledger.
        with exclusive_file_lock(self._access_lock):
            if self._was_admitted(cohort_id, card_id, access_id):
                raise CohortMutationError(
                    f"Candidate {card_id!r} already attempted cohort {cohort_id!r}"
                )
            reservation = self._budget.reserve(
                BudgetRequest(request_id=access_id, cohort_queries=1), campaign_id=campaign_id
            )
            self._ledger.insert_record(
                "exposures",
                {
                    "exposure_id": access_id,
                    "cohort_id": cohort_id,
                    "source": _CANDIDATE_ACCESS,
                    "evidence_scope_json": {**scope, "data_accessed": False},
                    "payload_json": {
                        "card_id": card_id,
                        "policy_hash": policy_hash,
                        "budget_reservation_id": reservation.reservation_id,
                    },
                },
            )
            # Once recorded, the claim remains consumed even if settlement fails.
            self._budget.settle(reservation.reservation_id, BudgetDelta(cohort_queries=1))

    def _was_admitted(self, cohort_id: str, card_id: str, access_id: str) -> bool:
        with self._ledger._reader() as connection:
            return (
                int(
                    connection.execute(
                        "SELECT EXISTS (SELECT 1 FROM exposures WHERE exposure_id = ?) OR "
                        "EXISTS (SELECT 1 FROM verdicts WHERE cohort_id = ? AND card_id = ?) OR "
                        "EXISTS (SELECT 1 FROM runs WHERE stage = 4 AND card_id = ? "
                        "AND json_extract(payload_json, '$.cohort_id') = ?)",
                        (access_id, cohort_id, card_id, card_id, cohort_id),
                    ).fetchone()[0]
                )
                == 1
            )

    def classify_evidence_class(
        self,
        *,
        cohort: CohortContract,
        exposure_graph: ExposureGraph,
        frozen_at_utc: str,
        data_min_event_utc: str,
        prospective_captured_utc: str | None,
    ) -> EvidenceClass:
        """Return and record the evidence class supported by the local exposure history."""
        policy_hash = canonical_json_hash(cohort)
        rows = self._ledger.query_events(
            table="cohorts", filters={"cohort_id": cohort.cohort_id}, limit=1
        )
        if not rows:
            raise CohortMutationError(f"Unknown frozen cohort {cohort.cohort_id!r}")
        locked = rows[0]
        if json.loads(locked["payload_json"]).get("policy_hash") != policy_hash:
            raise CohortMutationError(f"Cohort {cohort.cohort_id!r} is already locked")

        scope = cohort.evidence_scope
        start = scope_time(scope.get("start_utc"))
        end = scope_time(scope.get("end_utc"), end=True)
        frozen = scope_time(frozen_at_utc, allow_date=False)
        minimum = scope_time(data_min_event_utc, allow_date=False)
        captured = scope_time(prospective_captured_utc, allow_date=False)
        registered = scope_time(locked["created_at_utc"], allow_date=False)
        prospective = (
            scope.get("window_exposed_before_evaluation") is False
            and bool(known_scope_terms(scope.get("markets")))
            and bool(known_scope_terms(scope.get("instruments")))
            and frozen is not None
            and frozen == scope_time(locked["frozen_at_utc"], allow_date=False)
            and registered is not None
            and minimum is not None
            and captured is not None
            and registered <= minimum
            and frozen < minimum <= captured
            and start is not None
            and end is not None
            and start <= minimum <= end
        )
        # Serialize admission and classification across local managers to close the
        # gap between checking prior use of a scope and recording a new decision.
        with exclusive_file_lock(self._access_lock):
            exposed, excluded_months = exposure_graph.scope_exposure(scope, cohort.candidate_ids)
            prior_use = self._scope_used_by_other_cohort(cohort.cohort_id, scope)
            evidence_class = EvidenceClass.HISTORICAL_PASS
            if prospective and not exposed and not prior_use:
                evidence_class = EvidenceClass.INDEPENDENT_OOS
            record = {
                "cohort_id": cohort.cohort_id,
                "source": _CLASSIFICATION,
                "evidence_scope_json": {**scope, "data_accessed": False},
                "payload_json": {
                    "evidence_class": evidence_class.value,
                    _BUDGET_METADATA: True,
                    "policy_hash": policy_hash,
                    "frozen_at_utc": frozen_at_utc,
                    "registered_at_utc": locked["created_at_utc"],
                    "data_min_event_utc": data_min_event_utc,
                    "prospective_captured_utc": prospective_captured_utc,
                    "prospective_excluded_months": excluded_months,
                    "prior_cohort_scope_used": prior_use,
                },
            }
            classification_id = "evidence_class:" + canonical_json_hash(record)
            self._ledger.insert_record(
                "exposures",
                {"exposure_id": classification_id, **record},
                idempotency_key=classification_id,
            )
        return evidence_class

    def _scope_used_by_other_cohort(self, cohort_id: str, scope: dict[str, JsonValue]) -> bool:
        with self._ledger._reader() as connection:
            rows = connection.execute(
                """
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
                """,
                (cohort_id, _CANDIDATE_ACCESS, _CLASSIFICATION),
            )
            for row in rows:
                previous = json.loads(row["evidence_scope_json"])
                if not isinstance(previous, dict) or evidence_scopes_overlap(scope, previous):
                    return True
        return False
