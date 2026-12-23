"""Factsheet costs on one-way traded notional and a common capital base."""

from dataclasses import dataclass
from math import fsum, isfinite
from typing import Any, Literal, cast

import numpy as np
from numpy.typing import NDArray

from . import _finite_array, _finite_number

_OrderType = Literal["TAKER", "MAKER", "MULTI_LEG", "CARRY"]


@dataclass(frozen=True)
class CostFeasibilityResult:
    method: str
    order_type: _OrderType
    capital_base: Literal["NAV", "INVESTED_CAPITAL"]
    expected_gross_pnl_ratio: float | None
    turnover_notional_ratio: float | None
    pessimistic_cost_ratio: float | None
    base_cost_ratio: float | None
    zero_fee_info_ratio: float | None
    c_star_one_way_bp: float | None
    feasible_under_pessimistic: bool | None
    blocked_reason: str | None
    realistic_rate_bp: float | None = None
    cost_margin: float | None = None
    stress_1_5x_feasible: bool | None = None
    stress_2_0x_feasible: bool | None = None


def _profile(config: dict[str, Any], key: str) -> dict[str, Any]:
    if key not in config:
        raise ValueError(f"Missing factsheet profile: {key}")
    value = config[key]
    if not isinstance(value, dict):
        raise TypeError(f"Factsheet profile {key} must be a mapping")
    return value


def _rate_bp(profile: dict[str, Any], tick_bp: float, *, maker: bool = False) -> float:
    fee = _finite_number(profile.get("one_way_fee_bp"), "one_way_fee_bp")
    ticks = _finite_number(profile.get("one_way_slippage_ticks"), "one_way_slippage_ticks")
    if ticks < 0 or (fee < 0 and not maker):
        raise ValueError("Slippage and non-maker fees must be non-negative")
    return _finite_number(fee + tick_bp * ticks, "execution cost rate in bp")


def _reference_cost(
    models: dict[str, Any],
    key: str,
    tick_bp: float,
    turnover: float,
    extra_cost: float,
    *,
    maker: bool,
) -> float | None:
    if key not in models:
        return None
    rate = _rate_bp(_profile(models, key), tick_bp, maker=maker)
    return _finite_number(turnover * (rate / 10_000.0) + extra_cost, key)


def compute_pessimistic_cost_and_c_star(
    gross_returns: NDArray[np.generic],
    turnover_one_way: NDArray[np.generic],
    *,
    order_type: str,
    factsheet: dict[str, Any],
    tick_bp: float,
    carry_cost_ratio: float = 0.0,
    maker_capability: bool = False,
    capital_base: Literal["NAV", "INVESTED_CAPITAL"] = "NAV",
) -> CostFeasibilityResult:
    """Compare gross PnL and costs on the supplied period and capital base.

    Turnover is total one-way traded notional divided by capital, summed across
    legs for multi-leg strategies. A taker product follows stage_3_primary.
    A maker profile requires account-specific fees and execution slippage.
    The 1.5x and 2.0x stress scenarios halve and remove any net rebate.
    """
    if order_type not in ("TAKER", "MAKER", "MULTI_LEG", "CARRY"):
        raise ValueError(f"Unsupported order type: {order_type!r}")
    execution = cast(_OrderType, order_type)
    if capital_base not in ("NAV", "INVESTED_CAPITAL"):
        raise ValueError(f"Unsupported capital base: {capital_base!r}")
    gross = _finite_array(gross_returns, "gross_returns", 1)
    traded = _finite_array(turnover_one_way, "turnover_one_way", 1)
    tick_bp = _finite_number(tick_bp, "tick_bp")
    carry = _finite_number(carry_cost_ratio, "carry_cost_ratio")
    if gross.shape != traded.shape or gross.size == 0:
        raise ValueError("Gross returns and turnover must have matching non-empty shapes")
    if tick_bp < 0 or np.any(traded < 0):
        raise ValueError("Tick size and turnover must be non-negative")

    gross_pnl = fsum(gross)
    turnover = fsum(traded)
    c_star = None
    if turnover > 1e-12:
        c_star = _finite_number(gross_pnl / turnover * 10_000.0, "c_star_one_way_bp")

    if execution == "MAKER" and maker_capability is not True:
        return CostFeasibilityResult(
            "maker",
            execution,
            capital_base,
            gross_pnl,
            turnover,
            None,
            None,
            None,
            c_star,
            None,
            "BLOCKED_CAPABILITY",
        )

    models = _profile(factsheet, "cost_models")
    primary_key = factsheet.get("stage_3_primary")
    extra_cost = 0.0
    if execution == "MAKER":
        primary_key = "maker"
        maker = _profile(models, primary_key)
        if maker.get("capability_available") is False:
            blocked_reason = "BLOCKED_CAPABILITY"
        elif "one_way_fee_bp" not in maker or "one_way_slippage_ticks" not in maker:
            blocked_reason = "BLOCKED_COST_MODEL"
        else:
            blocked_reason = None
        if blocked_reason is not None:
            return CostFeasibilityResult(
                "maker",
                execution,
                capital_base,
                gross_pnl,
                turnover,
                None,
                None,
                None,
                c_star,
                None,
                blocked_reason,
            )
    elif execution == "MULTI_LEG":
        multi_leg = _profile(models, "multi_leg")
        primary_key = multi_leg.get("per_leg_cost_model")
        legging_ticks = _finite_number(
            multi_leg.get("legging_slippage_ticks"), "legging_slippage_ticks"
        )
        if legging_ticks < 0:
            raise ValueError("Legging slippage must be non-negative")
        extra_cost = turnover * (legging_ticks * tick_bp / 10_000.0)
    elif execution == "CARRY":
        primary_key = _profile(models, "carry").get("hedge_rebalance_cost_model")
        extra_cost = carry

    if not isinstance(primary_key, str) or not primary_key:
        raise ValueError("The factsheet must designate a primary execution cost profile")
    primary = _profile(models, primary_key)
    if (
        primary_key.endswith(("_base", "_zero_fee_info"))
        or primary.get("informational_only")
        or primary.get("decision_eligible") is False
    ):
        raise ValueError("The primary cost profile must be decision-eligible")
    method = primary.get("scenario", primary_key)
    if not isinstance(method, str) or not method:
        raise ValueError("The primary cost scenario must be a non-empty string")

    is_maker = execution == "MAKER"
    rate = _rate_bp(primary, tick_bp, maker=is_maker)
    pessimistic_cost = _finite_number(
        turnover * (rate / 10_000.0) + extra_cost, "pessimistic_cost_ratio"
    )
    reference_prefix = primary_key.removesuffix("_pessimistic")
    zero_fee_prefix = reference_prefix.removesuffix("_taker")
    base_cost = _reference_cost(
        models, f"{reference_prefix}_base", tick_bp, turnover, extra_cost, maker=is_maker
    )
    zero_fee = _reference_cost(
        models, f"{zero_fee_prefix}_zero_fee_info", tick_bp, turnover, extra_cost, maker=is_maker
    )
    effective_rate = rate + extra_cost / turnover * 10_000.0 if turnover > 1e-12 else rate
    realistic_rate = effective_rate if isfinite(effective_rate) else None
    cost_margin = None
    if c_star is not None and realistic_rate is not None and realistic_rate > 0:
        margin = c_star / realistic_rate
        if isfinite(margin):
            cost_margin = margin
    return CostFeasibilityResult(
        method=method,
        order_type=execution,
        capital_base=capital_base,
        expected_gross_pnl_ratio=gross_pnl,
        turnover_notional_ratio=turnover,
        pessimistic_cost_ratio=pessimistic_cost,
        base_cost_ratio=base_cost,
        zero_fee_info_ratio=zero_fee,
        c_star_one_way_bp=c_star,
        feasible_under_pessimistic=gross_pnl >= pessimistic_cost,
        blocked_reason=None,
        realistic_rate_bp=realistic_rate,
        cost_margin=cost_margin,
        stress_1_5x_feasible=gross_pnl >= pessimistic_cost + 0.5 * abs(pessimistic_cost),
        stress_2_0x_feasible=gross_pnl >= pessimistic_cost + abs(pessimistic_cost),
    )
