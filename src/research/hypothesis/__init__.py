"""Hypothesis Card validation, P0-07 triage and root-level spec registration (T1B_07)."""

from research.hypothesis.card_validator import INVALID_CARD, validate_hypothesis_card
from research.hypothesis.registration import (
    InvalidCardError,
    MandatePolicy,
    RefinementLimitExceededError,
    compute_eval_contract_hash,
    compute_spec_hash,
    load_mandate_policy,
    register_and_lock_spec,
    resolve_mandate_policy,
)
from research.hypothesis.triage import (
    CostDiagnosis,
    DeterministicTriageEngine,
    TriageDecision,
    diagnose_cost,
)

__all__ = [
    "INVALID_CARD",
    "CostDiagnosis",
    "DeterministicTriageEngine",
    "InvalidCardError",
    "MandatePolicy",
    "RefinementLimitExceededError",
    "TriageDecision",
    "compute_eval_contract_hash",
    "compute_spec_hash",
    "diagnose_cost",
    "load_mandate_policy",
    "register_and_lock_spec",
    "resolve_mandate_policy",
    "validate_hypothesis_card",
]
