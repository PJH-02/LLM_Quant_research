"""T3_04: WQ W2 sequential incremental benchmark runner (Control vs +Seeding vs +Learning).

Scores outcomes already produced by the guarded W0.5 / W1 runners; it never simulates, checks or
submits anything itself (UD-04). Evidence is ``WQ_COMMERCIAL_ONLY_NOT_OWN_OOS`` (V06) and ROI is
only reported against a realized, positive reward (06 §8.5).
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal, get_args

from pydantic import JsonValue

from adapters.genomic_wqb.headless_runner import WQSimOutcome
from core.contracts import SiloId, WQLifecycleState, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.schemas import LedgerEvent
from registry.ledger import AppendOnlyLedger

__all__ = [
    "EVIDENCE_LABEL",
    "ArmName",
    "ManualSubmitPhase",
    "W2ArmConfig",
    "W2ArmMetrics",
    "W2BenchmarkRunner",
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


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _nonblank(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")


def _nonneg_int(value: object, name: str) -> None:
    if not _is_int(value) or int(value) < 0:  # type: ignore[call-overload]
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
        _nonneg_int(self.delay, "delay")
        _nonneg_int(self.cli_call_budget, "cli_call_budget")
        _nonneg_int(self.sim_quota_budget, "sim_quota_budget")
        if self.sim_quota_budget == 0:
            raise ValueError("sim_quota_budget must be positive")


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


def _final_result(outcome: WQSimOutcome) -> WQLifecycleState | None:
    """Tier-2 lifecycle state of a countable outcome, else ``None`` (fail closed)."""
    if outcome.cache_hit or "error" in outcome.tier1_metrics:
        return None
    result = outcome.tier2_result
    if result is None:
        return None
    if result.check_snapshot.source != "OFFICIAL":
        return None  # FALLBACK / UNVERIFIED never count as eligible or as correlation evidence
    return result.lifecycle_state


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

    def validate_fair_block(self, control: W2ArmConfig, treatment: W2ArmConfig) -> None:
        """Reject comparisons whose account, region, universe, delay or budgets differ."""
        if _DIAG_ARM in (control.arm_name, treatment.arm_name):
            raise PolicyViolationError(
                f"{_DIAG_ARM} is a small diagnostic control, never a comparison target"
            )
        if control.arm_name == treatment.arm_name:
            raise PolicyViolationError("compared arms must be distinct arms")
        for name in (
            "account_alias",
            "region",
            "universe",
            "delay",
            "sim_quota_budget",
            "cli_call_budget",
        ):
            left, right = getattr(control, name), getattr(treatment, name)
            if left != right:
                raise PolicyViolationError(
                    f"unfair W2 block: {name} differs ({control.arm_name}={left!r}, "
                    f"{treatment.arm_name}={right!r})"
                )

    @staticmethod
    def _check_outcome_block(arm: W2ArmConfig, outcome: WQSimOutcome) -> None:
        settings = outcome.candidate.settings
        for name in ("region", "universe", "delay"):
            if name not in settings or settings[name] != getattr(arm, name):
                raise PolicyViolationError(
                    f"outcome {name} {settings.get(name)!r} is outside the {arm.arm_name} "
                    f"block ({getattr(arm, name)!r})"
                )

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
            isinstance(realized_reward_usd, bool)
            or not isinstance(realized_reward_usd, (int, float))
            or not math.isfinite(realized_reward_usd)
        ):
            raise ValueError(
                f"realized_reward_usd must be a finite number or None, got {realized_reward_usd!r}"
            )
        if cli_calls_used > arm.cli_call_budget:
            raise PolicyViolationError(
                f"cli_calls_used {cli_calls_used} exceeds cli_call_budget {arm.cli_call_budget}"
            )
        sims = 0
        for outcome in outcomes:
            self._check_outcome_block(arm, outcome)
            _nonneg_int(outcome.sim_slots_consumed, "sim_slots_consumed")
            sims += outcome.sim_slots_consumed
        if sims > arm.sim_quota_budget:
            raise PolicyViolationError(
                f"sims_executed {sims} exceeds sim_quota_budget {arm.sim_quota_budget}"
            )

        evaluated = 0
        blocked = 0
        eligible_families: Counter[str] = Counter()
        for outcome in outcomes:
            state = _final_result(outcome)
            if state is None:
                continue
            evaluated += 1
            if state is WQLifecycleState.CORR_BLOCKED:
                blocked += 1
            elif state is WQLifecycleState.SUBMITTABLE:
                eligible_families[outcome.candidate.family] += 1
        eligible = sum(eligible_families.values())

        reward = None if realized_reward_usd is None else float(realized_reward_usd)
        roi: float | None = None
        if reward is not None and reward > 0 and cli_calls_used > 0:
            roi = reward / cli_calls_used
        return W2ArmMetrics(
            arm_name=arm.arm_name,
            sims_executed=sims,
            submittable_count=eligible,
            eligible_per_sim=eligible / sims if sims else 0.0,
            distinct_families=len(eligible_families),
            corr_blocked_ratio=blocked / evaluated if evaluated else 0.0,
            cli_calls_used=cli_calls_used,
            eligible_per_cli_call=eligible / cli_calls_used if cli_calls_used else 0.0,
            realized_reward_usd=reward,
            roi_reported=roi,
        )

    @staticmethod
    def build_confounding_notes(
        arms: list[W2ArmConfig], *, manual_submit_phase: ManualSubmitPhase
    ) -> list[str]:
        """Mandatory confounding record: time block per arm and manual-submit before/after."""
        if not arms:
            raise PolicyViolationError("arms must be non-empty to record confounding notes")
        if manual_submit_phase not in _PHASES:
            raise PolicyViolationError(
                f"manual_submit_phase must be one of {sorted(_PHASES)}, got {manual_submit_phase!r}"
            )
        blocks = "; ".join(f"{a.arm_name}: time_block_id={a.time_block_id}" for a in arms)
        phase = "수동 제출 전" if manual_submit_phase == "BEFORE_MANUAL_SUBMIT" else "수동 제출 후"
        return [
            f"실행 시점 block - {blocks}",
            f"{phase} ({manual_submit_phase}): 수동 제출로 계정 제출 풀이 바뀌면 이후 "
            + "correlation 결과가 달라질 수 있다 (06 §8.5)",
        ]

    def record_arm_metrics(self, arm: W2ArmConfig, metrics: W2ArmMetrics) -> str:
        """Append the arm result to the Zone C ledger (local only, UD-02); idempotent."""
        if metrics.arm_name != arm.arm_name:
            raise PolicyViolationError(
                f"metrics arm_name {metrics.arm_name!r} != config arm_name {arm.arm_name!r}"
            )
        payload: dict[str, JsonValue] = {
            "evidence_label": EVIDENCE_LABEL,
            "arm_name": arm.arm_name,
            "account_alias": arm.account_alias,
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
        }
        digest = canonical_json_hash(payload)
        event = LedgerEvent(
            event_id=f"w2_arm_{digest}",
            event_type=_EVENT_TYPE,
            timestamp=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            actor="w2_benchmark",
            node_id="local",
            campaign_id="wq_commercial",
            silo=SiloId.WQ,
            spec_hash=digest,
            policy_version="wq-w2-v1",
            visibility="ZONE_C",
            correlation_id=arm.time_block_id,
            idempotency_key=f"w2_arm:{arm.arm_name}:{arm.time_block_id}:{digest}",
            payload=payload,
        )
        return self._ledger.append_event(event)
