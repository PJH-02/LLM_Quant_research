"""T3_04: WQ W2 sequential incremental benchmark runner (Control vs +Seeding vs +Learning).

Scores outcomes already produced by the guarded W0.5 / W1 runners; it never simulates, checks or
submits anything itself (UD-04). Evidence is ``WQ_COMMERCIAL_ONLY_NOT_OWN_OOS`` (V06) and ROI is
only reported against a realized, positive reward (06 §8.5).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import Final, Literal, TypeGuard, get_args

from pydantic import JsonValue

from adapters.genomic_wqb.headless_runner import WQSimOutcome
from core.clock import utc_now_iso
from core.contracts import SiloId, WQLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.schemas import LedgerEvent
from registry.ledger import AppendOnlyLedger
from silos.worldquant.check_response import is_correlation_check
from silos.worldquant.judge import WQEvaluationResult

__all__ = [
    "EVIDENCE_LABEL",
    "ArmName",
    "ManualSubmitPhase",
    "W2ArmConfig",
    "W2ArmMetrics",
    "W2BenchmarkRunner",
    "expected_roi",
    "parse_confounding_notes",
    "validate_arm_metrics",
    "validate_report_evidence",
]

ArmName = Literal[
    "CONTROL_W05", "TREATMENT_1_SEEDING", "TREATMENT_2_LEARNING", "RANDOM_GRAMMAR_DIAG"
]
ManualSubmitPhase = Literal["BEFORE_MANUAL_SUBMIT", "AFTER_MANUAL_SUBMIT"]

EVIDENCE_LABEL: Final = "WQ_COMMERCIAL_ONLY_NOT_OWN_OOS"
_DIAG_ARM: Final = "RANDOM_GRAMMAR_DIAG"
_ARM_NAMES: Final = frozenset(get_args(ArmName))
_PHASES: Final = frozenset(get_args(ManualSubmitPhase))
_EVENT_TYPE: Final = "W2_ARM_METRICS"
_TIER2_ROLE: Final = "research_consultant"  # AGENTS.md §4.7: SUBMISSION_CHECKED..SUBMITTABLE
_ENDPOINT_CORR_KEYS: Final[dict[str, str]] = {
    "SELF_CORRELATION": "self_corr",
    "PROD_CORRELATION": "prod_corr",
}
_NOTE_RE: Final = re.compile(
    r"^arm=(?P<arm>[A-Z0-9_]+) time_block_id=(?P<block>\S+) "
    r"manual_submit_phase=(?P<phase>[A-Z_]+)(?P<tail> .*)?$"
)
_NOTE_KEY_RE: Final = re.compile(r"\b(?:arm|time_block_id|manual_submit_phase)\s*=")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_real(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _nonblank(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")


def _nonneg_int(value: object, name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer, got {value!r}")


@dataclass(frozen=True)
class W2ArmConfig:
    arm_name: ArmName
    account_alias: str
    region: str
    universe: str
    delay: int
    sim_quota_budget: int
    cli_call_budget: int
    time_block_id: str

    def __post_init__(self) -> None:
        if self.arm_name not in _ARM_NAMES:
            raise ValueError(f"arm_name must be one of {sorted(_ARM_NAMES)}, got {self.arm_name!r}")
        for name in ("account_alias", "region", "universe", "time_block_id"):
            _nonblank(getattr(self, name), name)
        if any(ch.isspace() for ch in self.time_block_id):
            raise ValueError("time_block_id must not contain whitespace")
        _nonneg_int(self.delay, "delay")
        _nonneg_int(self.cli_call_budget, "cli_call_budget")
        if not _is_int(self.sim_quota_budget) or self.sim_quota_budget <= 0:
            raise ValueError(
                f"sim_quota_budget must be a positive integer, got {self.sim_quota_budget!r}"
            )


@dataclass(frozen=True)
class W2ArmMetrics:
    arm_name: str
    sims_executed: int
    submittable_count: int
    eligible_per_sim: float
    distinct_families: int
    corr_blocked_ratio: float
    cli_calls_used: int
    eligible_per_cli_call: float
    realized_reward_usd: float | None  # None until a reward is actually received (no ROI then)
    roi_reported: float | None  # realized USD per CLI call; None without realized reward
    excluded_snapshots: Mapping[str, int] = field(default_factory=dict)


def expected_roi(realized_reward_usd: float | None, cli_calls_used: int) -> float | None:
    """The only ROI rule: realized positive reward over positive CLI calls, else ``None``."""
    if realized_reward_usd is None or realized_reward_usd <= 0 or cli_calls_used <= 0:
        return None
    return realized_reward_usd / cli_calls_used


def _bad_metrics(arm: object, what: str) -> PolicyViolationError:
    return PolicyViolationError(f"malformed metrics for {arm!r}: {what}")


def validate_arm_metrics(m: W2ArmMetrics) -> None:
    """Shared fail-closed validation for every output path (report and ledger)."""
    if not isinstance(m.arm_name, str) or m.arm_name not in _ARM_NAMES:
        raise _bad_metrics(m.arm_name, f"arm_name must be one of {sorted(_ARM_NAMES)}")
    for name in ("sims_executed", "submittable_count", "distinct_families", "cli_calls_used"):
        v = getattr(m, name)
        if not _is_int(v) or v < 0:
            raise _bad_metrics(m.arm_name, f"{name}={v!r}")
    for name in ("eligible_per_sim", "eligible_per_cli_call", "corr_blocked_ratio"):
        v = getattr(m, name)
        if not _is_real(v) or not math.isfinite(v) or v < 0:
            raise _bad_metrics(m.arm_name, f"{name}={v!r}")
    if m.corr_blocked_ratio > 1:
        raise _bad_metrics(m.arm_name, f"corr_blocked_ratio={m.corr_blocked_ratio!r}")
    for name in ("realized_reward_usd", "roi_reported"):
        v = getattr(m, name)
        if v is not None and (not _is_real(v) or not math.isfinite(v)):
            raise _bad_metrics(m.arm_name, f"{name}={v!r}")
    if m.submittable_count > m.sims_executed:
        raise _bad_metrics(m.arm_name, "submittable_count exceeds sims_executed")
    if m.distinct_families > m.submittable_count:
        raise _bad_metrics(m.arm_name, "distinct_families exceeds submittable_count")
    want_per_sim = m.submittable_count / m.sims_executed if m.sims_executed else 0.0
    if m.eligible_per_sim != want_per_sim:
        raise _bad_metrics(m.arm_name, f"eligible_per_sim={m.eligible_per_sim!r} != {want_per_sim}")
    want_per_cli = m.submittable_count / m.cli_calls_used if m.cli_calls_used else 0.0
    if m.eligible_per_cli_call != want_per_cli:
        raise _bad_metrics(
            m.arm_name, f"eligible_per_cli_call={m.eligible_per_cli_call!r} != {want_per_cli}"
        )
    want_roi = expected_roi(m.realized_reward_usd, m.cli_calls_used)
    if m.roi_reported != want_roi:
        raise PolicyViolationError(
            f"roi_reported {m.roi_reported!r} for {m.arm_name} is unsupported: expected "
            f"{want_roi!r} from realized_reward_usd={m.realized_reward_usd!r} and "
            f"cli_calls_used={m.cli_calls_used} (06 §8.5)"
        )
    if not isinstance(m.excluded_snapshots, Mapping):
        raise _bad_metrics(m.arm_name, f"excluded_snapshots={m.excluded_snapshots!r}")
    for reason, count in m.excluded_snapshots.items():
        if not isinstance(reason, str) or not reason.strip() or not _is_int(count) or count < 0:
            raise _bad_metrics(m.arm_name, f"excluded_snapshots[{reason!r}]={count!r}")


def parse_confounding_notes(
    notes: list[str], arm_names: list[str]
) -> dict[str, tuple[str, ManualSubmitPhase]]:
    """Return ``arm -> (time_block_id, phase)``; every reported arm needs exactly one record."""
    found: dict[str, tuple[str, ManualSubmitPhase]] = {}
    for raw in notes:
        if not isinstance(raw, str):
            raise PolicyViolationError(
                "confounding_notes must record time_block_id and manual_submit_phase in strings"
            )
        note = " ".join(raw.split())
        match = _NOTE_RE.fullmatch(note)
        if match is None:
            if _NOTE_KEY_RE.search(note):
                raise PolicyViolationError(
                    "confounding_notes must record time_block_id and manual_submit_phase "
                    f"in a complete arm record, got {raw!r}"
                )
            continue  # free-form commentary is allowed but never counts as the required record
        arm, block, phase = match["arm"], match["block"], match["phase"]
        if _NOTE_KEY_RE.search(match["tail"] or ""):
            raise PolicyViolationError(f"confounding_notes: repeated structured key for arm {arm}")
        if arm not in _ARM_NAMES:
            raise PolicyViolationError(f"confounding_notes name unknown arm {arm!r}")
        if phase not in _PHASES:
            raise PolicyViolationError(f"confounding_notes: invalid manual_submit_phase {phase!r}")
        if arm in found:
            raise PolicyViolationError(f"confounding_notes: duplicate record for arm {arm}")
        found[arm] = (block, phase)  # type: ignore[assignment]
    unknown = sorted(set(found) - set(arm_names))
    if unknown:
        raise PolicyViolationError(f"confounding_notes: records for unreported arms {unknown}")
    missing = sorted(set(arm_names) - set(found))
    if missing:
        raise PolicyViolationError(
            f"confounding_notes must record time_block_id and manual_submit_phase for arms {missing}"
        )
    return found


@dataclass
class _FamilyTally:
    simulations: int = 0
    cache_hits: int = 0
    eligible: int = 0
    corr_blocked: int = 0

    def counts(self) -> dict[str, int]:
        return {
            "simulations": self.simulations,
            "cache_hits": self.cache_hits,
            "eligible": self.eligible,
            "corr_blocked": self.corr_blocked,
        }


@dataclass
class _Tally:
    sims: int = 0
    evaluated: int = 0
    blocked: int = 0
    families: dict[str, _FamilyTally] = field(default_factory=dict)
    excluded: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class _ArmEvidence:
    arm: W2ArmConfig
    family_counts: tuple[tuple[str, tuple[tuple[str, int], ...]], ...]
    excluded_snapshots: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class _ScoredArmMetrics(W2ArmMetrics):
    # Replacing any metric produces an unbound value. Only a fresh tally can bind it.
    _evidence: _ArmEvidence | None = field(default=None, init=False, repr=False, compare=False)


def _require_arm_evidence(metrics: W2ArmMetrics) -> _ArmEvidence:
    if not isinstance(metrics, _ScoredArmMetrics) or metrics._evidence is None:
        raise PolicyViolationError(f"{metrics.arm_name} requires arm-bound outcome evidence")
    if dict(metrics.excluded_snapshots) != dict(metrics._evidence.excluded_snapshots):
        raise PolicyViolationError(f"{metrics.arm_name} requires arm-bound outcome evidence")
    return metrics._evidence


def _validate_family_key(family: object) -> None:
    if not isinstance(family, str) or not family.strip():
        raise PolicyViolationError(f"family_attempts key must be non-blank, got {family!r}")


def _has_failing_correlation(result: WQEvaluationResult) -> bool:
    """True when official checks contain a failing correlation check (by name or CORR_TOO_HIGH)."""
    checks = result.check_snapshot.checks
    if any(value == "FAIL" and is_correlation_check(name) for name, value in checks.items()):
        return True
    details = result.report_summary.get("check_details")
    if not isinstance(details, list):
        return False
    return any(
        isinstance(item, Mapping)
        and isinstance(item.get("name"), str)
        and item.get("result") == "CORR_TOO_HIGH"
        and checks.get(item["name"]) == "FAIL"
        for item in details
    )


def _has_pending_high_correlation(result: WQEvaluationResult) -> bool:
    """True when judge.py blocked via a correlation endpoint number while /check is PENDING."""
    snap = result.check_snapshot
    summary = result.report_summary
    high = summary.get("high_correlations")
    limits = summary.get("correlation_limits")
    if not isinstance(high, list) or not isinstance(limits, Mapping):
        return False
    for name in high:
        if not isinstance(name, str) or snap.checks.get(name) != "PENDING":
            continue
        value_key = _ENDPOINT_CORR_KEYS.get(name)
        if value_key is None:
            continue
        value = summary.get(value_key)
        limit = limits.get(name)
        if (
            _is_real(value)
            and math.isfinite(value)
            and _is_real(limit)
            and math.isfinite(limit)
            and value >= limit
        ):
            return True
    return False


def _classify_outcome(
    arm: W2ArmConfig, outcome: WQSimOutcome
) -> tuple[WQLifecycleState, str | None]:
    """Classify official evidence once; return ``(state, exclusion_reason)`` so nothing drops silently."""
    result = outcome.tier2_result
    if result is None:
        if outcome.cache_hit:
            return WQLifecycleState.CHECK_UNVERIFIED, "CACHE_HIT"
        if "error" in outcome.tier1_metrics:
            return WQLifecycleState.CHECK_UNVERIFIED, "TIER1_ERROR"
        if outcome.tier1_state is not WQLifecycleState.METRIC_CHECKED:
            return WQLifecycleState.CHECK_UNVERIFIED, "TIER1_NOT_METRIC_CHECKED"
        return WQLifecycleState.CHECK_UNVERIFIED, "NO_TIER2_RESULT"
    snap = result.check_snapshot
    if result.account_alias != arm.account_alias or snap.account != arm.account_alias:
        raise PolicyViolationError(
            f"tier-2 evidence for account {result.account_alias!r}/{snap.account!r} is outside "
            f"arm account_alias {arm.account_alias!r}"
        )
    if result.account_role != _TIER2_ROLE or snap.account_role != _TIER2_ROLE:
        raise PolicyViolationError(
            f"tier-2 evidence requires account_role {_TIER2_ROLE!r}, got "
            f"{result.account_role!r}/{snap.account_role!r}"
        )
    if result.alpha_id != snap.alpha_id:
        raise PolicyViolationError(
            f"tier-2 result alpha_id {result.alpha_id!r} != snapshot alpha_id {snap.alpha_id!r}"
        )
    if result.lifecycle_state is not snap.status:
        raise PolicyViolationError(
            f"tier-2 lifecycle_state {result.lifecycle_state!r} != snapshot status {snap.status!r}"
        )
    for name in ("region", "universe", "delay"):
        seen = getattr(snap, name)
        if seen is not None and seen != getattr(arm, name):
            raise PolicyViolationError(
                f"tier-2 snapshot {name} {seen!r} is outside the {arm.arm_name} block"
            )
    if outcome.cache_hit:
        return WQLifecycleState.CHECK_UNVERIFIED, "CACHE_HIT"
    if "error" in outcome.tier1_metrics:
        return WQLifecycleState.CHECK_UNVERIFIED, "TIER1_ERROR"
    if outcome.tier1_state is not WQLifecycleState.METRIC_CHECKED:
        return WQLifecycleState.CHECK_UNVERIFIED, "TIER1_NOT_METRIC_CHECKED"
    if snap.source == "FALLBACK":
        return WQLifecycleState.CHECK_UNVERIFIED, "FALLBACK_SOURCE"
    if snap.source != "OFFICIAL":
        return WQLifecycleState.CHECK_UNVERIFIED, "UNVERIFIED_SOURCE"

    state = result.lifecycle_state
    values = snap.checks.values()
    has_error = "ERROR" in values
    has_fail = "FAIL" in values
    has_failing_corr = _has_failing_correlation(result)
    if state is WQLifecycleState.CORR_BLOCKED:
        if has_error:
            raise PolicyViolationError(
                f"CORR_BLOCKED result {result.alpha_id!r} has an ERROR check in its snapshot"
            )
        if not (has_failing_corr or (not has_fail and _has_pending_high_correlation(result))):
            raise PolicyViolationError(
                f"CORR_BLOCKED result {result.alpha_id!r} has no failing official correlation check"
            )
        return WQLifecycleState.CORR_BLOCKED, None
    if state is WQLifecycleState.SUBMITTABLE:
        required = set(snap.required_checks)
        required_present = bool(required) and required.issubset(snap.checks)
        if not required_present or any(value != "PASS" for value in values):
            raise PolicyViolationError(
                f"SUBMITTABLE result {result.alpha_id!r} lacks complete passing official checks"
            )
        return WQLifecycleState.SUBMITTABLE, None
    if state is WQLifecycleState.CHECKS_FAIL:
        if has_failing_corr:
            raise PolicyViolationError(
                f"CHECKS_FAIL result {result.alpha_id!r} has a failing official correlation check"
            )
        if has_error or not has_fail:
            raise PolicyViolationError(
                f"CHECKS_FAIL result {result.alpha_id!r} has no failing official check"
            )
        return WQLifecycleState.CHECKS_FAIL, "CHECKS_FAIL"
    if state is WQLifecycleState.CHECKS_PENDING:
        return WQLifecycleState.CHECK_UNVERIFIED, "CHECKS_PENDING"
    if state is WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT:
        return WQLifecycleState.CHECK_UNVERIFIED, "UNVERIFIABLE_WITHOUT_SUBMIT"
    return state, state.value


def _validate_fair_block(
    control: W2ArmConfig, treatment: W2ArmConfig, *, allow_cross_block: bool
) -> None:
    if _DIAG_ARM in (control.arm_name, treatment.arm_name):
        raise PolicyViolationError(
            f"{_DIAG_ARM} is a small diagnostic control, never a comparison target"
        )
    if control.arm_name == treatment.arm_name:
        raise PolicyViolationError("compared arms must be distinct arms")
    names = ["account_alias", "region", "universe", "delay", "sim_quota_budget", "cli_call_budget"]
    if not allow_cross_block:
        names.append("time_block_id")
    for name in names:
        left, right = getattr(control, name), getattr(treatment, name)
        if left != right:
            raise PolicyViolationError(
                f"unfair W2 block: {name} differs ({control.arm_name}={left!r}, "
                f"{treatment.arm_name}={right!r})"
            )


class W2BenchmarkRunner:
    """Fair-block validation and metric computation for the W2 sequential comparison."""

    def __init__(self, zone_c_ledger: AppendOnlyLedger) -> None:
        if not isinstance(zone_c_ledger, AppendOnlyLedger):
            raise TypeError(
                f"zone_c_ledger must be an AppendOnlyLedger, got {type(zone_c_ledger).__name__}"
            )
        if zone_c_ledger.zone is not ZoneId.ZONE_C:
            raise ZoneAccessDeniedError(
                f"W2BenchmarkRunner requires a ZONE_C ledger, got {zone_c_ledger.zone.value}"
            )
        self._ledger = zone_c_ledger

    def validate_fair_block(
        self, control: W2ArmConfig, treatment: W2ArmConfig, *, allow_cross_block: bool = False
    ) -> None:
        """Reject comparisons whose account, region, universe, delay, budgets or block differ.

        ``allow_cross_block`` is for sequential runs across time blocks (06 §8.5); their blocks
        and manual-submit phases must then be recorded per arm in the confounding notes.
        """
        _validate_fair_block(control, treatment, allow_cross_block=allow_cross_block)

    @staticmethod
    def _check_outcome_block(arm: W2ArmConfig, outcome: WQSimOutcome) -> None:
        settings = outcome.candidate.settings
        for name in ("region", "universe", "delay"):
            if name not in settings or settings[name] != getattr(arm, name):
                raise PolicyViolationError(
                    f"outcome {name} {settings.get(name)!r} is outside the {arm.arm_name} "
                    f"block ({getattr(arm, name)!r})"
                )

    def _tally(self, arm: W2ArmConfig, outcomes: list[WQSimOutcome]) -> _Tally:
        tally = _Tally()
        for outcome in outcomes:
            self._check_outcome_block(arm, outcome)
            _nonneg_int(outcome.sim_slots_consumed, "sim_slots_consumed")
            family = outcome.candidate.family
            _validate_family_key(family)
            fam = tally.families.setdefault(family, _FamilyTally())
            tally.sims += outcome.sim_slots_consumed
            fam.simulations += outcome.sim_slots_consumed
            if outcome.cache_hit:
                fam.cache_hits += 1
            state, exclusion_reason = _classify_outcome(arm, outcome)
            if state not in (WQLifecycleState.SUBMITTABLE, WQLifecycleState.CORR_BLOCKED):
                assert exclusion_reason is not None
                tally.excluded[exclusion_reason] = tally.excluded.get(exclusion_reason, 0) + 1
                continue
            if outcome.sim_slots_consumed == 0:
                raise PolicyViolationError("evaluated outcome consumed no simulation slot")
            tally.evaluated += 1
            if state is WQLifecycleState.CORR_BLOCKED:
                tally.blocked += 1
                fam.corr_blocked += 1
            else:
                fam.eligible += 1
        if tally.sims > arm.sim_quota_budget:
            raise PolicyViolationError(
                f"sims_executed {tally.sims} exceeds sim_quota_budget {arm.sim_quota_budget}"
            )
        return tally

    def family_attempts(
        self, arm: W2ArmConfig, outcomes: list[WQSimOutcome]
    ) -> dict[str, dict[str, int]]:
        """Per-family attempts for the §8.6 audit: simulations, cache hits, eligible, blocked."""
        tally = self._tally(arm, outcomes)
        return {family: counts.counts() for family, counts in sorted(tally.families.items())}

    def compute_arm_metrics(
        self,
        arm: W2ArmConfig,
        outcomes: list[WQSimOutcome],
        *,
        realized_reward_usd: float | None = None,
        cli_calls_used: int = 0,
    ) -> W2ArmMetrics:
        _nonneg_int(cli_calls_used, "cli_calls_used")
        if realized_reward_usd is not None and (
            not _is_real(realized_reward_usd) or not math.isfinite(realized_reward_usd)
        ):
            raise ValueError(
                f"realized_reward_usd must be a finite number or None, got {realized_reward_usd!r}"
            )
        if cli_calls_used > arm.cli_call_budget:
            raise PolicyViolationError(
                f"cli_calls_used {cli_calls_used} exceeds cli_call_budget {arm.cli_call_budget}"
            )
        tally = self._tally(arm, outcomes)
        eligible = sum(t.eligible for t in tally.families.values())
        reward = None if realized_reward_usd is None else float(realized_reward_usd)
        excluded = dict(sorted(tally.excluded.items()))
        metrics = _ScoredArmMetrics(
            arm_name=arm.arm_name,
            sims_executed=tally.sims,
            submittable_count=eligible,
            eligible_per_sim=eligible / tally.sims if tally.sims else 0.0,
            distinct_families=sum(1 for t in tally.families.values() if t.eligible),
            corr_blocked_ratio=tally.blocked / tally.evaluated if tally.evaluated else 0.0,
            cli_calls_used=cli_calls_used,
            eligible_per_cli_call=eligible / cli_calls_used if cli_calls_used else 0.0,
            realized_reward_usd=reward,
            roi_reported=expected_roi(reward, cli_calls_used),
            excluded_snapshots=excluded,
        )
        family_counts = tuple(
            (name, tuple(counts.counts().items())) for name, counts in tally.families.items()
        )
        object.__setattr__(
            metrics,
            "_evidence",
            _ArmEvidence(arm, family_counts, tuple(excluded.items())),
        )
        return metrics

    @staticmethod
    def build_confounding_notes(
        arms: list[W2ArmConfig], *, manual_submit_phases: Mapping[str, ManualSubmitPhase]
    ) -> list[str]:
        """Mandatory per-arm confounding record: time block and manual-submit before/after."""
        if not arms:
            raise PolicyViolationError("arms must be non-empty to record confounding notes")
        names = [a.arm_name for a in arms]
        if len(set(names)) != len(names):
            raise PolicyViolationError(f"duplicate arm in confounding notes: {sorted(names)}")
        if set(manual_submit_phases) != set(names):
            raise PolicyViolationError(
                f"manual_submit_phases must cover exactly the arms {sorted(names)}"
            )
        notes: list[str] = []
        for a in arms:
            phase = manual_submit_phases[a.arm_name]
            if phase not in _PHASES:
                raise PolicyViolationError(
                    f"manual_submit_phase must be one of {sorted(_PHASES)}, got {phase!r}"
                )
            label = "수동 제출 전" if phase == "BEFORE_MANUAL_SUBMIT" else "수동 제출 후"
            notes.append(
                f"arm={a.arm_name} time_block_id={a.time_block_id} manual_submit_phase={phase} "
                f"({label}: 제출 풀 변경 시 이후 correlation 결과가 달라질 수 있음, 06 §8.5)"
            )
        return notes

    def record_arm_metrics(
        self,
        arm: W2ArmConfig,
        metrics: W2ArmMetrics,
        *,
        family_attempts: Mapping[str, Mapping[str, int]],
    ) -> str:
        """Append the arm result to the Zone C ledger (local only, UD-02); idempotent."""
        validate_arm_metrics(metrics)
        if metrics.arm_name != arm.arm_name:
            raise PolicyViolationError(
                f"metrics arm_name {metrics.arm_name!r} != config arm_name {arm.arm_name!r}"
            )
        evidence = _require_arm_evidence(metrics)
        for config_field in fields(arm):
            name = config_field.name
            if getattr(arm, name) != getattr(evidence.arm, name):
                raise PolicyViolationError(
                    f"arm config {name} differs from scored outcome evidence"
                )
        for fam, counts in family_attempts.items():
            _validate_family_key(fam)
            if set(counts) != {"simulations", "cache_hits", "eligible", "corr_blocked"}:
                raise PolicyViolationError(f"family_attempts[{fam!r}] has unexpected fields")
            if any(not _is_int(v) or v < 0 for v in counts.values()):
                raise PolicyViolationError(f"family_attempts[{fam!r}] must be non-negative ints")
        if sum(int(c["simulations"]) for c in family_attempts.values()) != metrics.sims_executed:
            raise PolicyViolationError("family_attempts simulations do not sum to sims_executed")
        if sum(int(c["eligible"]) for c in family_attempts.values()) != metrics.submittable_count:
            raise PolicyViolationError("family_attempts eligible do not sum to submittable_count")
        scored_counts = {name: dict(counts) for name, counts in evidence.family_counts}
        if family_attempts != scored_counts:
            raise PolicyViolationError("family_attempts do not match scored outcomes")
        fam_payload: dict[str, JsonValue] = {
            name: {key: value for key, value in counts.items()}
            for name, counts in scored_counts.items()
        }
        payload: dict[str, JsonValue] = {
            "evidence_label": EVIDENCE_LABEL,
            "arm_name": arm.arm_name,
            "account_alias": arm.account_alias,
            "account_role": _TIER2_ROLE,
            "region": arm.region,
            "universe": arm.universe,
            "delay": arm.delay,
            "sim_quota_budget": arm.sim_quota_budget,
            "cli_call_budget": arm.cli_call_budget,
            "time_block_id": arm.time_block_id,
            "sims_executed": metrics.sims_executed,
            "submittable_count": metrics.submittable_count,
            "eligible_per_sim": metrics.eligible_per_sim,
            "distinct_families": metrics.distinct_families,
            "corr_blocked_ratio": metrics.corr_blocked_ratio,
            "cli_calls_used": metrics.cli_calls_used,
            "eligible_per_cli_call": metrics.eligible_per_cli_call,
            "realized_reward_usd": metrics.realized_reward_usd,
            "roi_reported": metrics.roi_reported,
            "excluded_snapshots": {
                reason: int(count) for reason, count in sorted(metrics.excluded_snapshots.items())
            },
            "family_attempts": fam_payload,
        }
        digest = canonical_json_hash(payload)
        event = LedgerEvent(
            event_id=f"w2_arm_{digest}",
            event_type=_EVENT_TYPE,
            timestamp=utc_now_iso(),
            actor="w2_benchmark",
            node_id="local",
            campaign_id="wq_commercial",
            silo=SiloId.WQ,
            spec_hash=digest,
            policy_version="wq-w2-v2",
            visibility="ZONE_C",
            correlation_id=arm.time_block_id,
            idempotency_key=f"w2_arm:{arm.arm_name}:{arm.time_block_id}:{digest}",
            payload=payload,
        )
        return self._ledger.append_event(event)


def validate_report_evidence(
    metrics: list[W2ArmMetrics], records: Mapping[str, tuple[str, ManualSubmitPhase]]
) -> None:
    """Bind report labels to scored arms and enforce comparable settings across blocks."""
    compared: list[W2ArmConfig] = []
    for row in metrics:
        arm = _require_arm_evidence(row).arm
        block, _ = records[row.arm_name]
        if block != arm.time_block_id:
            raise PolicyViolationError(
                f"confounding_notes time_block_id differs for {arm.arm_name}"
            )
        if arm.arm_name != _DIAG_ARM:
            compared.append(arm)
    for treatment in compared[1:]:
        _validate_fair_block(compared[0], treatment, allow_cross_block=True)
