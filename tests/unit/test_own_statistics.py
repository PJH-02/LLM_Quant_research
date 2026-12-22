from collections.abc import Sequence
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pytest
import yaml
from numpy.typing import NDArray

from evaluation.parity.batch_stream import check_batch_vs_streaming_parity
from evaluation.statistics.cost_models import compute_pessimistic_cost_and_c_star
from evaluation.statistics.hac_ablation import compute_hac_lag, run_feature_ablation
from evaluation.statistics.mvs import MVSBar, run_mvs_bundle
from evaluation.statistics.nav_accounting import (
    compute_cashflow_adjusted_returns,
    compute_nav_metrics,
    compute_performance_index,
)
from evaluation.statistics.same_spec_placebo import run_same_spec_placebo


@pytest.fixture
def factsheet() -> dict[str, Any]:
    path = Path(__file__).resolve().parents[2] / "src" / "silos" / "crypto" / "factsheet.yaml"
    return dict(yaml.safe_load(path.read_text(encoding="utf-8")))


def test_nav_metrics_invariant_to_external_cashflows() -> None:
    strategy_returns = (0.08, -0.04, -0.02, 0.09, 0.03, -0.01)
    original = [100.0]
    funded = [100.0]
    cashflows = np.array([0.0, 0.0, 1500.0, 0.0, -900.0, 0.0, 250.0])
    for bar_return, cashflow in zip(strategy_returns, cashflows[1:], strict=True):
        original.append(original[-1] * (1.0 + bar_return))
        funded.append(funded[-1] * (1.0 + bar_return) + cashflow)

    original_nav = np.array(original)
    funded_nav = np.array(funded)
    no_flows = np.zeros_like(cashflows)
    expected_index = compute_performance_index(
        compute_cashflow_adjusted_returns(original_nav, no_flows)
    )
    actual_index = compute_performance_index(
        compute_cashflow_adjusted_returns(funded_nav, cashflows)
    )
    np.testing.assert_allclose(actual_index, expected_index, atol=1e-10, rtol=0)
    start, end = "2022-01-01", "2022-02-01"
    expected = compute_nav_metrics(
        original_nav, no_flows, periods_per_year=52, period_start=start, period_end=end
    )
    actual = compute_nav_metrics(
        funded_nav, cashflows, periods_per_year=52, period_start=start, period_end=end
    )
    actual_fields = asdict(actual)
    for name, value in asdict(expected).items():
        if isinstance(value, float):
            assert actual_fields[name] == pytest.approx(value, abs=1e-10, rel=0)
        else:
            assert actual_fields[name] == value
    assert actual.cagr == pytest.approx(expected_index[-1] ** (52 / 6) - 1)
    assert actual.max_drawdown == pytest.approx((1 - 0.04) * (1 - 0.02) - 1)
    assert actual.var_95 == pytest.approx(np.quantile(strategy_returns, 0.05))
    assert actual.es_95 == pytest.approx(-0.04)
    assert actual.max_recovery_bars == 3
    assert actual.unrecovered_at_end
    assert not actual.short_sample_warning


def test_zero_drawdown_returns_none_calmar() -> None:
    result = compute_nav_metrics(
        np.array([64.0, 80.0, 100.0]),
        np.zeros(3),
        periods_per_year=12,
        period_start="2022-01-01",
        period_end="2022-01-30",
    )
    assert result.max_drawdown == 0.0
    assert result.calmar is None
    assert result.sharpe_annualized is None
    assert result.sortino_annualized is None
    assert result.short_sample_warning


def test_nav_metrics_warn_for_sparse_daily_bars() -> None:
    result = compute_nav_metrics(
        np.array([100.0, 104.0, 102.0, 105.0]),
        np.zeros(4),
        periods_per_year=365,
        period_start="2022-01-01",
        period_end="2022-06-01",
    )
    assert result.short_sample_warning


@pytest.mark.parametrize(("terminal_nav", "cashflow"), [(0.0, 0.0), (5.0, 10.0), (-5.0, 0.0)])
def test_ruin_returns_none_calmar(terminal_nav: float, cashflow: float) -> None:
    result = compute_nav_metrics(
        np.array([100.0, terminal_nav]),
        np.array([0.0, cashflow]),
        periods_per_year=12,
        period_start="2022-01-01",
        period_end="2022-01-31",
    )
    assert result.total_return <= -1.0
    assert result.calmar is None
    assert result.cagr in (-1.0, None)
    assert not result.short_sample_warning


def test_nav_rejects_invalid_inputs() -> None:
    nav = np.array([100.0, 101.0])
    for invalid in (np.array([np.nan, 1.0]), np.array([0.0, 1.0]), nav[None, :], nav[:1]):
        with pytest.raises(ValueError):
            compute_cashflow_adjusted_returns(invalid, np.zeros(2))
    with pytest.raises(ValueError):
        compute_performance_index(np.array([np.inf]))
    for frequency, leverage, end in (
        (True, 1.0, "2022-02-01"),
        (12.0, True, "2022-02-01"),
        (12.0, np.nan, "2022-02-01"),
        (12.0, 1.0, "2021-12-31"),
        (12.0, 1.0, "2022-02-30"),
    ):
        with pytest.raises(ValueError):
            compute_nav_metrics(
                nav,
                np.zeros(2),
                periods_per_year=frequency,
                leverage=leverage,
                period_start="2022-01-01",
                period_end=end,
            )


def test_cost_model_uses_pessimistic_primary_and_blocks_maker(factsheet: dict[str, Any]) -> None:
    gross = np.array([0.0012, 0.0])
    turnover = np.array([1.0, 1.0])
    cost = compute_pessimistic_cost_and_c_star(
        gross, turnover, order_type="TAKER", factsheet=factsheet, tick_bp=2
    )
    assert cost.method == "perp:stress/robust_1"
    assert cost.pessimistic_cost_ratio == pytest.approx(0.0014)
    assert cost.base_cost_ratio == pytest.approx(0.0012)
    assert cost.zero_fee_info_ratio == pytest.approx(0.0002)
    assert cost.c_star_one_way_bp == pytest.approx(6.0)
    assert cost.feasible_under_pessimistic is False
    maker = compute_pessimistic_cost_and_c_star(
        gross, turnover, order_type="MAKER", factsheet=factsheet, tick_bp=2
    )
    assert maker.blocked_reason == "BLOCKED_CAPABILITY"
    assert maker.feasible_under_pessimistic is None


def test_cost_models_use_execution_specific_costs(factsheet: dict[str, Any]) -> None:
    gross = np.array([0.002])
    turnover = np.array([2.0])
    multi_leg = compute_pessimistic_cost_and_c_star(
        gross,
        turnover,
        order_type="MULTI_LEG",
        factsheet=factsheet,
        tick_bp=2,
        capital_base="INVESTED_CAPITAL",
    )
    assert multi_leg.capital_base == "INVESTED_CAPITAL"
    assert multi_leg.pessimistic_cost_ratio == pytest.approx(0.0018)
    assert multi_leg.base_cost_ratio == pytest.approx(0.0016)
    carry = compute_pessimistic_cost_and_c_star(
        gross,
        turnover,
        order_type="CARRY",
        factsheet=factsheet,
        tick_bp=2,
        carry_cost_ratio=0.0007,
    )
    assert carry.pessimistic_cost_ratio == pytest.approx(0.0021)
    assert carry.feasible_under_pessimistic is False
    assert carry.c_star_one_way_bp == pytest.approx(10.0)
    factsheet["stage_3_primary"] = "spot_taker_pessimistic"
    spot = compute_pessimistic_cost_and_c_star(
        gross, turnover, order_type="TAKER", factsheet=factsheet, tick_bp=2
    )
    assert spot.method == "spot:stress/robust_1"
    assert spot.pessimistic_cost_ratio == pytest.approx(0.0024)
    assert spot.base_cost_ratio is None
    assert spot.zero_fee_info_ratio is None


def test_maker_requires_pricing_for_pessimistic_feasibility(factsheet: dict[str, Any]) -> None:
    gross = np.array([0.0002])
    turnover = np.array([1.0])
    factsheet["cost_models"]["maker"]["capability_available"] = True
    blocked = compute_pessimistic_cost_and_c_star(
        gross,
        turnover,
        order_type="MAKER",
        factsheet=factsheet,
        tick_bp=2,
        maker_capability=True,
    )
    assert blocked.blocked_reason == "BLOCKED_COST_MODEL"
    factsheet["cost_models"]["maker"] = {
        "scenario": "account-maker-stress",
        "one_way_fee_bp": -1.0,
        "one_way_slippage_ticks": 2.0,
    }
    priced = compute_pessimistic_cost_and_c_star(
        gross,
        turnover,
        order_type="MAKER",
        factsheet=factsheet,
        tick_bp=2,
        maker_capability=True,
    )
    assert priced.blocked_reason is None
    assert priced.pessimistic_cost_ratio == pytest.approx(0.0003)
    assert priced.feasible_under_pessimistic is False


def test_maker_is_blocked_when_factsheet_disables_capability(factsheet: dict[str, Any]) -> None:
    factsheet["cost_models"]["maker"] = {
        "capability_available": False,
        "one_way_fee_bp": -1.0,
        "one_way_slippage_ticks": 2.0,
    }
    result = compute_pessimistic_cost_and_c_star(
        np.array([0.0004]),
        np.array([1.0]),
        order_type="MAKER",
        factsheet=factsheet,
        tick_bp=2,
        maker_capability=True,
    )
    assert result.blocked_reason == "BLOCKED_CAPABILITY"
    assert result.feasible_under_pessimistic is None


def test_cost_model_zero_turnover_and_invalid_inputs(factsheet: dict[str, Any]) -> None:
    no_turnover = np.zeros(2)
    gross = np.array([0.01, -0.02])
    cost = compute_pessimistic_cost_and_c_star(
        gross, no_turnover, order_type="TAKER", factsheet=factsheet, tick_bp=2
    )
    assert cost.c_star_one_way_bp is None
    assert cost.feasible_under_pessimistic is False
    for turnover, tick_bp, order_type in (
        (no_turnover, True, "TAKER"),
        (no_turnover, np.nan, "TAKER"),
        (no_turnover, -1.0, "TAKER"),
        (no_turnover, 2.0, "OTHER"),
        (np.array([np.inf, 0.0]), 2.0, "TAKER"),
        (np.array([0.0, -1.0]), 2.0, "TAKER"),
        (no_turnover[:1], 2.0, "TAKER"),
    ):
        with pytest.raises(ValueError):
            compute_pessimistic_cost_and_c_star(
                gross, turnover, order_type=order_type, factsheet=factsheet, tick_bp=tick_bp
            )


def test_hac_lag_uses_obs_freq_conversion_and_acf() -> None:
    assert compute_hac_lag(240, 60) == 3
    assert compute_hac_lag(1, 60) == 0
    assert compute_hac_lag(240, 60, np.array([0.3, 0.2, 0.01, -0.1, 0.01])) == 4
    for holding, frequency, cutoff in (
        (True, 60, 0.1),
        (240, np.inf, 0.1),
        (240, 60, True),
        (240, 60, 1.1),
    ):
        with pytest.raises(ValueError):
            compute_hac_lag(holding, frequency, acf_cutoff=cutoff)
    with pytest.raises(ValueError):
        compute_hac_lag(240, 60, np.array([np.nan]))


def test_ablation_reestimates_after_variable_removal() -> None:
    calls: list[list[str]] = []

    def fit_and_eval(features: list[str]) -> float:
        calls.append(features.copy())
        return float(len(features))

    results = run_feature_ablation(fit_and_eval, ["a", "b", "c"])
    assert calls == [["a", "b", "c"], ["b", "c"], ["a", "c"], ["a", "b"]]
    assert results == {
        feature: {"baseline_score": 3.0, "ablated_score": 2.0, "delta_metric": 1.0}
        for feature in "abc"
    }
    with pytest.raises(ValueError):
        run_feature_ablation(fit_and_eval, ["a", "a"])


def test_placebo_returns_not_applicable_for_endogenous_stops() -> None:
    positions = np.ones(3)
    returns = np.array([0.01, 0.0, -0.01])
    for endogenous, unsynced in ((True, False), (False, True)):
        result = run_same_spec_placebo(
            positions, returns, endogenous_position=endogenous, unsynced_multileg=unsynced
        )
        assert result.status == "NOT_APPLICABLE"
        assert result.not_applicable_reason
        assert result.draws == 0
        assert result.empirical_p_descriptive is None


@pytest.mark.parametrize(("count", "lookback_bars", "horizon_bars"), [(10, 8, 4), (4, 3, 1)])
def test_time_series_placebo_is_unavailable_when_all_shifts_are_excluded(
    count: int, lookback_bars: int, horizon_bars: int
) -> None:
    result = run_same_spec_placebo(
        np.ones(count),
        np.linspace(-0.01, 0.02, count),
        endogenous_position=False,
        unsynced_multileg=False,
        lookback_bars=lookback_bars,
        horizon_bars=horizon_bars,
    )
    assert result.status == "NOT_APPLICABLE"
    assert result.not_applicable_reason and result.not_applicable_reason.strip()
    assert result.draws == 0
    assert result.real_sharpe is None
    assert result.placebo_mean is None
    assert result.placebo_p95 is None
    assert result.empirical_p_descriptive is None


def test_time_series_placebo_is_reproducible_with_nontrivial_shifts() -> None:
    positions = np.array([1.0, 0.5, -1.0, 1.5])
    returns = np.array([0.02, 0.01, -0.04, 0.015])
    result = run_same_spec_placebo(
        positions,
        returns,
        endogenous_position=False,
        unsynced_multileg=False,
        lookback_bars=2,
        horizon_bars=1,
        draws=4,
        seed=13,
    )
    shifted_pnl = positions * np.roll(returns, 3)
    placebo_sharpe = float(np.mean(shifted_pnl) / np.std(shifted_pnl, ddof=1))
    assert result.placebo_mean == pytest.approx(placebo_sharpe)
    assert result.placebo_p95 == pytest.approx(placebo_sharpe)
    assert result.empirical_p_descriptive == 1 / 5
    for invalid in (0, True):
        with pytest.raises(ValueError):
            run_same_spec_placebo(
                positions,
                returns,
                endogenous_position=False,
                unsynced_multileg=False,
                draws=invalid,
            )
    with pytest.raises(ValueError):
        run_same_spec_placebo(
            positions, np.array([np.nan]), endogenous_position=False, unsynced_multileg=False
        )


def test_cross_section_placebo_keeps_dates_and_uses_the_seed() -> None:
    positions = np.ones((3, 3))
    returns = np.array([[1.0, 0.0, 0.0], [4.0, 0.0, 0.0], [-2.0, 0.0, 0.0]])
    result = run_same_spec_placebo(
        positions,
        returns,
        endogenous_position=False,
        unsynced_multileg=False,
        is_cross_sectional=True,
        lookback_bars=3,
        seed=10,
    )
    assert result.status == "APPLICABLE"
    assert result.placebo_p95 == pytest.approx(result.real_sharpe)
    assert result.empirical_p_descriptive == 1.0


def test_mvs_reports_triggers_periods_and_missing_data(factsheet: dict[str, Any]) -> None:
    missing = run_mvs_bundle(stage=1, pit_clock_verified=False)
    assert missing["checks"]["pit_clock"]["status"] == "FAIL"
    assert missing["checks"]["next_bar_execution"]["status"] == "UNAVAILABLE"
    assert missing["checks"]["nav_metrics"]["status"] == "NOT_REQUIRED"
    assert not any(missing["triggers"].values())

    report = run_mvs_bundle(
        stage=3,
        pit_clock_verified=True,
        next_bar_execution_verified=True,
        tuning_iterations=1,
        feature_count=2,
        a2_regime=True,
        a3_panel=True,
        overlapping_horizon=True,
        factsheet=factsheet,
        bars=[MVSBar(date(2022, 5, 1), -0.10, 3, 0.6), MVSBar(date(2022, 11, 5), 0.15, 1, 0.2)],
        folds=[(date(2022, 1, 1), date(2022, 6, 30)), (date(2022, 7, 1), date(2022, 12, 31))],
    )
    assert report["triggers"] == dict.fromkeys(
        (
            "parameter_plateau_required",
            "ablation_required",
            "half_life_and_cusum_required",
            "date_cluster_ic_required",
            "hac_required",
        ),
        True,
    )
    checks = report["checks"]
    assert checks["pessimistic_cost"]["status"] == "UNAVAILABLE"
    assert checks["chronological_folds"]["status"] == "PASS"
    assert checks["yearly_breakdown"]["result"]["2022"] == pytest.approx(
        {
            "pnl_ratio": 0.05,
            "trade_count": 4,
            "turnover_one_way": 0.8,
            "bars": 2,
        }
    )
    episodes = checks["stress_episodes"]["result"]
    assert len(episodes) == 5
    assert episodes["2022-05"]["pnl_ratio"] == pytest.approx(-0.10)
    assert episodes["2020-03"]["pnl_ratio"] is None


@pytest.mark.parametrize("stage", [2, 3])
def test_mvs_breakdowns_are_unavailable_without_bars(
    stage: Literal[2, 3], factsheet: dict[str, Any]
) -> None:
    checks = run_mvs_bundle(stage=stage, factsheet=factsheet, bars=())["checks"]
    assert checks["yearly_breakdown"] == {"status": "UNAVAILABLE", "result": None}
    assert checks["stress_episodes"] == {"status": "UNAVAILABLE", "result": None}


def _batch_sum(bars: Sequence[float]) -> NDArray[np.float64]:
    result = np.cumsum(np.asarray(bars, dtype=np.float64))
    result[0] = np.nan
    return result


def _step_sum(state: list[float] | None, row: float) -> tuple[list[float], float]:
    if state is None:
        return [row], float("nan")
    state[0] += row
    return state, state[0]


def test_batch_vs_streaming_parity() -> None:
    result = check_batch_vs_streaming_parity(_batch_sum, _step_sum, [1.0, 2.0, 3.0, 4.0], 1)
    assert result["passed"]
    assert result["restart_match"]
    assert result["compared_bars"] == 3


def test_batch_vs_streaming_rejects_single_bar() -> None:
    with pytest.raises(ValueError, match="at least two bars"):
        check_batch_vs_streaming_parity(_batch_sum, _step_sum, [1.0], warmup_bars=0)


def test_batch_vs_streaming_restarts_after_first_of_two_bars() -> None:
    result = check_batch_vs_streaming_parity(_batch_sum, _step_sum, [1.0, 2.0], warmup_bars=0)
    assert result["restart_bar"] == 1
    assert result["restart_match"] is True
    assert result["passed"] is True


def test_batch_vs_streaming_detects_nan_mask_mismatch() -> None:
    def batch_with_wrong_mask(bars: Sequence[float]) -> NDArray[np.float64]:
        output = _batch_sum(bars)
        output[2] = np.nan
        return output

    result = check_batch_vs_streaming_parity(batch_with_wrong_mask, _step_sum, [1.0, 2.0, 3.0], 1)
    assert not result["passed"]
    assert not result["nan_mask_match"]
    assert result["restart_match"]


def test_batch_vs_streaming_detects_lost_checkpoint_state() -> None:
    class Checkpoint:
        def __init__(self, total: float) -> None:
            self.total = total

        def __deepcopy__(self, memo: dict[int, Any]) -> "Checkpoint":
            return Checkpoint(0.0)

    def step(state: Checkpoint | None, row: float) -> tuple[Checkpoint, float]:
        if state is None:
            return Checkpoint(row), float("nan")
        state.total += row
        return state, state.total

    result = check_batch_vs_streaming_parity(_batch_sum, step, [1.0, 2.0, 3.0, 4.0], 1)
    assert result["batch_stream_match"]
    assert not result["restart_match"]
    assert not result["passed"]
