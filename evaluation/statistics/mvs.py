"""Assemble Own minimum verification evidence and conditional requirements."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from itertools import pairwise
from math import fsum
from numbers import Integral
from typing import Any, Literal

from . import _finite_number
from .cost_models import CostFeasibilityResult
from .nav_accounting import NAVMetrics
from .same_spec_placebo import PlaceboDiagnosticResult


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
) -> dict[str, Any]:
    """Collect cumulative Stage 1–3 checks without inferring missing evidence.

    Folds are ordered, inclusive evaluation windows. Additive
    breakdowns use supplied bar PnL, trade counts and turnover. The placebo and
    period breakdowns are descriptive evidence. Triggers record required work.
    """
    if isinstance(stage, bool) or not isinstance(stage, Integral) or stage not in (1, 2, 3):
        raise ValueError("stage must be 1, 2, or 3")
    for name, count in (("tuning_iterations", tuning_iterations), ("feature_count", feature_count)):
        if isinstance(count, bool) or not isinstance(count, Integral) or count < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if not all(isinstance(flag, bool) for flag in (a2_regime, a3_panel, overlapping_horizon)):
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

    return {
        "stage": stage,
        "checks": checks,
        "triggers": {
            "parameter_plateau_required": tuning_iterations >= 1,
            "ablation_required": feature_count >= 2,
            "half_life_and_cusum_required": a2_regime,
            "date_cluster_ic_required": a3_panel,
            "hac_required": overlapping_horizon,
        },
    }
