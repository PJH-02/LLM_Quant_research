"""Assemble Own minimum verification evidence and conditional requirements."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from enum import Enum
from itertools import pairwise
from math import fsum
from numbers import Integral
from typing import Any, Literal

from . import _finite_number
from .bootstrap import BootstrapSummary
from .cost_models import CostFeasibilityResult
from .hac_ablation import HACResult
from .nav_accounting import NAVMetrics
from .same_spec_placebo import PlaceboDiagnosticResult
from .sample_sufficiency import SampleSufficiencyResult
from .walk_forward import WalkForwardResult


class CheckStatus(Enum):
    NOT_APPLICABLE = 0
    REQUIRED = 1
    RUNNING = 2
    PASS = 3
    FAIL = 4
    INCONCLUSIVE = 5
    ERROR = 6


_Evidence = (
    WalkForwardResult | SampleSufficiencyResult | HACResult | BootstrapSummary | Mapping[str, Any]
)


@dataclass(frozen=True)
class MVSBar:
    """A bar's UTC date and additive PnL and turnover on a common capital base."""

    date_utc: date
    pnl_ratio: float | None = None
    trade_count: int | None = None
    turnover_one_way: float | None = None


def _summarize(bars: Sequence[MVSBar]) -> dict[str, int | float | None]:
    pnl = [bar.pnl_ratio for bar in bars if bar.pnl_ratio is not None]
    trades = [bar.trade_count for bar in bars if bar.trade_count is not None]
    turnover = [bar.turnover_one_way for bar in bars if bar.turnover_one_way is not None]
    return {
        "bars": len(bars),
        "pnl_ratio": fsum(pnl) if pnl and len(pnl) == len(bars) else None,
        "trade_count": sum(trades) if trades and len(trades) == len(bars) else None,
        "turnover_one_way": fsum(turnover) if turnover and len(turnover) == len(bars) else None,
    }


def _breakdowns(
    bars: Sequence[MVSBar], episodes: Mapping[str, str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    years: dict[str, list[MVSBar]] = defaultdict(list)
    months: dict[str, list[MVSBar]] = defaultdict(list)
    for bar in bars:
        if bar.pnl_ratio is not None:
            _finite_number(bar.pnl_ratio, "bar pnl_ratio")
        if (
            bar.turnover_one_way is not None
            and _finite_number(bar.turnover_one_way, "bar turnover") < 0
        ):
            raise ValueError("Bar turnover must be non-negative")
        trades = bar.trade_count
        if trades is not None and (
            isinstance(trades, bool) or not isinstance(trades, Integral) or trades < 0
        ):
            raise ValueError("Bar trade_count must be a non-negative integer")
        day = bar.date_utc.isoformat()
        years[day[:4]].append(bar)
        month = day[:7]
        if month in episodes:
            months[month].append(bar)
    yearly = {year: _summarize(years[year]) for year in sorted(years)}
    stress = {
        month: {"name": name, **_summarize(months[month])}
        for month, name in sorted(episodes.items())
    }
    return yearly, stress


def _episodes(factsheet: Mapping[str, Any] | None) -> Mapping[str, str]:
    if factsheet is None or "stress_episodes" not in factsheet:
        return {}
    entries = factsheet["stress_episodes"]
    if not isinstance(entries, Mapping):
        raise TypeError("Factsheet stress_episodes must map YYYY-MM to episode names")
    episodes: dict[str, str] = {}
    for month, name in entries.items():
        if not isinstance(month, str) or not isinstance(name, str) or not name.strip():
            raise ValueError("Factsheet stress_episodes must map YYYY-MM to episode names")
        if date.fromisoformat(f"{month}-01").isoformat()[:7] != month:
            raise ValueError("Stress episode months must be in YYYY-MM format")
        episodes[month] = name
    return episodes


def _check(status: str, result: object = None) -> dict[str, Any]:
    return {"status": status, "result": result}


def _flag(value: bool | None) -> dict[str, Any]:
    if value is None:
        return _check("UNAVAILABLE")
    if not isinstance(value, bool):
        raise TypeError("Verification flags must be bool or None")
    return _check("PASS" if value else "FAIL", value)


def _evidence(name: str, result: _Evidence) -> dict[str, Any]:
    payload = dict(result) if isinstance(result, Mapping) else asdict(result)
    if "status" in payload:
        status = payload["status"]
        if isinstance(status, CheckStatus):
            status = status.name
            payload["status"] = status
        if (
            isinstance(status, str)
            and status in CheckStatus.__members__
            and status != CheckStatus.NOT_APPLICABLE.name
        ):
            return _check(status, payload)
        return _check(CheckStatus.ERROR.name, payload)
    if name == "bootstrap":
        return _check("DESCRIPTIVE", payload)
    flag = payload.get("sufficient" if name == "sample_sufficiency" else "passed")
    if isinstance(flag, bool):
        if name == "hac" and "t_stat" in payload and payload["t_stat"] is None:
            return _check(CheckStatus.INCONCLUSIVE.name, payload)
        return _check(CheckStatus.PASS.name if flag else CheckStatus.FAIL.name, payload)
    return _check(CheckStatus.ERROR.name, payload)


def run_mvs_bundle(
    *,
    stage: Literal[1, 2, 3] = 3,
    pit_clock_verified: bool | None = None,
    next_bar_execution_verified: bool | None = None,
    cost_result: CostFeasibilityResult | None = None,
    placebo_result: PlaceboDiagnosticResult | None = None,
    nav_metrics: NAVMetrics | None = None,
    bars: Sequence[MVSBar] = (),
    factsheet: Mapping[str, Any] | None = None,
    folds: Sequence[tuple[date, date]] = (),
    tuning_iterations: int = 0,
    feature_count: int = 0,
    a2_regime: bool = False,
    a3_panel: bool = False,
    overlapping_horizon: bool = False,
    walk_forward_result: WalkForwardResult | Mapping[str, Any] | None = None,
    sample_sufficiency_result: SampleSufficiencyResult | Mapping[str, Any] | None = None,
    hac_result: HACResult | Mapping[str, Any] | None = None,
    ablation_result: Mapping[str, Any] | None = None,
    plateau_result: Mapping[str, Any] | None = None,
    half_life_cusum_result: Mapping[str, Any] | None = None,
    date_cluster_ic_result: Mapping[str, Any] | None = None,
    bootstrap_result: BootstrapSummary | Mapping[str, Any] | None = None,
    require_walk_forward: bool = False,
) -> dict[str, Any]:
    """Collect cumulative Stage 1–3 checks without inferring missing evidence.

    Folds are ordered, inclusive evaluation windows. Additive
    breakdowns use supplied bar PnL, trade counts and turnover. The placebo and
    period breakdowns are descriptive evidence. Triggers record required work.
    Walk-forward enforcement is opt-in for callers without walk-forward evidence.
    """
    if isinstance(stage, bool) or not isinstance(stage, Integral) or stage not in (1, 2, 3):
        raise ValueError("stage must be 1, 2, or 3")
    for name, count in (("tuning_iterations", tuning_iterations), ("feature_count", feature_count)):
        if isinstance(count, bool) or not isinstance(count, Integral) or count < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if not all(
        isinstance(flag, bool)
        for flag in (a2_regime, a3_panel, overlapping_horizon, require_walk_forward)
    ):
        raise ValueError("Conditional trigger flags must be bool")

    cost = _check("UNAVAILABLE")
    breakeven = _check("UNAVAILABLE")
    if cost_result is not None:
        feasible = cost_result.feasible_under_pessimistic
        if cost_result.blocked_reason is not None:
            status = "BLOCKED"
        elif feasible is None or cost_result.pessimistic_cost_ratio is None:
            status = "UNAVAILABLE"
        else:
            status = "PASS" if feasible else "FAIL"
        cost = _check(status, asdict(cost_result))
        c_star = cost_result.c_star_one_way_bp
        breakeven = _check("UNDEFINED" if c_star is None else "RECORDED", c_star)

    placebo = _check("UNAVAILABLE")
    if placebo_result is not None:
        status = "DESCRIPTIVE" if placebo_result.status == "APPLICABLE" else "NOT_APPLICABLE"
        placebo = _check(status, asdict(placebo_result))

    checks = {
        "pit_clock": _flag(pit_clock_verified),
        "next_bar_execution": _flag(next_bar_execution_verified),
        "pessimistic_cost": cost,
        "c_star_one_way_bp": breakeven,
        "same_spec_placebo": placebo,
        "yearly_breakdown": _check("NOT_REQUIRED"),
        "stress_episodes": _check("NOT_REQUIRED"),
        "nav_metrics": _check("NOT_REQUIRED"),
        "chronological_folds": _check("NOT_REQUIRED"),
    }
    if stage >= 2:
        yearly, stress = _breakdowns(bars, _episodes(factsheet))
        checks["yearly_breakdown"] = (
            _check("DESCRIPTIVE", yearly) if yearly else _check("UNAVAILABLE")
        )
        checks["stress_episodes"] = (
            _check("DESCRIPTIVE", stress) if bars and stress else _check("UNAVAILABLE")
        )
        checks["nav_metrics"] = (
            _check("RECORDED", asdict(nav_metrics)) if nav_metrics else _check("UNAVAILABLE")
        )
        chronological = all(start <= end for start, end in folds) and all(
            previous_end < next_start for (_, previous_end), (next_start, _) in pairwise(folds)
        )
        checks["chronological_folds"] = (
            _check(
                "PASS" if chronological else "FAIL",
                [(start.isoformat(), end.isoformat()) for start, end in folds],
            )
            if folds
            else _check("UNAVAILABLE")
        )

    conditional: dict[str, tuple[bool, _Evidence | None]] = {
        "parameter_plateau": (tuning_iterations >= 1, plateau_result),
        "ablation": (feature_count >= 2, ablation_result),
        "half_life_and_cusum": (a2_regime, half_life_cusum_result),
        "date_cluster_ic": (a3_panel, date_cluster_ic_result),
        "hac": (overlapping_horizon, hac_result),
    }
    triggers = {f"{name}_required": triggered for name, (triggered, _) in conditional.items()}
    conditional["walk_forward"] = (
        require_walk_forward or walk_forward_result is not None,
        walk_forward_result,
    )
    required_checks: dict[str, str] = {}
    for name, (triggered, result) in conditional.items():
        if result is not None:
            checks[name] = _evidence(name, result)
        if not triggered:
            required_checks[name] = CheckStatus.NOT_APPLICABLE.name
        elif result is None:
            required_checks[name] = CheckStatus.REQUIRED.name
        else:
            required_checks[name] = checks[name]["status"]
    if sample_sufficiency_result is not None:
        checks["sample_sufficiency"] = _evidence("sample_sufficiency", sample_sufficiency_result)
    if bootstrap_result is not None:
        checks["bootstrap"] = _evidence("bootstrap", bootstrap_result)

    return {
        "stage": stage,
        "checks": checks,
        "triggers": triggers,
        "required_checks": required_checks,
    }
