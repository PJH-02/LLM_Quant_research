import json
import math
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
import yaml

from evaluation.statistics import (
    CheckStatus,
    compute_hac_t_stat,
    evaluate_sample_sufficiency,
    run_block_bootstrap,
    run_purged_walk_forward,
)
from evaluation.statistics.cost_models import compute_pessimistic_cost_and_c_star
from evaluation.statistics.mvs import run_mvs_bundle
from research.hypothesis.behavioral_overlap import compute_behavioral_overlap


def _days(count: int) -> list[date]:
    return [date(2024, 1, 1) + timedelta(days=offset) for offset in range(count)]


def test_walk_forward_scores_only_test_bars_with_a_purge_and_embargo() -> None:
    dates = _days(14)
    returns = [0.9] * 4 + [0.01] * 5 + [-0.01] * 5
    result = run_purged_walk_forward(
        dates, returns, np.arange(14), n_folds=2, purge_bars=2, embargo_bars=1, min_fold_bars=4
    )
    assert result.status == "PASS"
    assert result.positive_fold_ratio == 0.5
    assert result.fold_count == 2
    assert result.worst_fold_return == pytest.approx(0.99**5 - 1)
    first, second = result.folds
    assert first.total_return == pytest.approx(1.01**5 - 1)
    assert first.trade_count == sum(range(4, 9))
    assert first.max_drawdown == 0
    assert first.sharpe is None and first.calmar is None
    assert second.bars == 5
    assert second.max_drawdown == pytest.approx(result.worst_fold_return)
    assert second.calmar is not None and second.calmar < 0
    assert first.end_date < second.start_date
    for fold in result.folds:
        assert fold.train_ranges == ((0, fold.test_start_index - 3),)
        assert fold.test_end_index - fold.test_start_index == fold.bars
    assert first.test_end_index == second.test_start_index
    json.dumps(asdict(result), allow_nan=False)


def test_walk_forward_preserves_duplicate_timestamp_groups() -> None:
    first, second, third, fourth = _days(4)
    dates = [first, first, first, second, second, second, third, fourth, fourth]
    result = run_purged_walk_forward(
        dates, [-0.01] * len(dates), [1] * len(dates), n_folds=2, min_fold_bars=3
    )
    assert result.status == "FAIL"
    assert [(fold.start_date, fold.end_date) for fold in result.folds] == [
        (second.isoformat(), second.isoformat()),
        (third.isoformat(), fourth.isoformat()),
    ]


def test_walk_forward_inconclusive_when_timestamps_prevent_splitting() -> None:
    first, second = _days(2)
    result = run_purged_walk_forward(
        [first] * 3 + [second] * 7, [0.01] * 10, [0] * 10, min_fold_bars=2, n_folds=2
    )
    assert result.status == "INCONCLUSIVE"
    assert result.reason and "gap" in result.reason
    assert result.fold_count == 0 and result.folds == ()
    assert result.worst_fold_return is None and result.positive_fold_ratio is None


@pytest.mark.parametrize(
    "dates,returns,trades,kwargs",
    [
        ([], [], [], {}),
        (_days(2), [[0.0, 0.0]], [1, 1], {}),
        (_days(2), [0.0], [1, 1], {}),
        (_days(2)[::-1], [0.0, 0.0], [1, 1], {}),
        (_days(2), [float("nan"), 0.0], [1, 1], {}),
        (_days(2), [0.0, 0.0], [1, -1], {}),
        (_days(2), [0.0, 0.0], [1, 1.0], {}),
        (_days(2), [0.0, 0.0], [1, True], {}),
        (_days(2), [0.0, 0.0], [1, 1], {"purge_bars": -1}),
        (_days(2), [0.0, 0.0], [1, 1], {"embargo_bars": -1}),
        (_days(2), [0.0, 0.0], [1, 1], {"n_folds": 0}),
        (_days(2), [0.0, 0.0], [1, 1], {"min_fold_bars": 1}),
        (_days(2), [0.0, 0.0], [1, 1], {"periods_per_year": 0}),
        (_days(2), [0.0, 0.0], [1, 1], {"min_positive_fold_ratio": 1.01}),
    ],
)
def test_walk_forward_rejects_malformed_inputs(dates, returns, trades, kwargs) -> None:
    with pytest.raises(ValueError):
        run_purged_walk_forward(dates, returns, trades, **kwargs)


def test_walk_forward_rejects_returns_below_a_total_loss() -> None:
    with pytest.raises(ValueError, match="net_returns must be >= -1.0"):
        run_purged_walk_forward(
            _days(5), [0.01, 0.01, 0.01, -1.01, 0.02], [1] * 5, n_folds=1, min_fold_bars=2
        )


def test_sufficiency_clusters_cross_sectional_trades_in_half_open_windows() -> None:
    start = datetime(2024, 1, 1, 9, tzinfo=UTC)
    timestamps = [start] * 50 + [start + timedelta(minutes=59), "2024-01-01T11:00:00+01:00"]
    result = evaluate_sample_sufficiency(
        timestamps[::-1], start.date(), "2024-01-30", symbols=[str(i) for i in range(52)]
    )
    assert (
        result.effective_trades,
        result.raw_trades,
        result.active_days,
        result.calendar_days,
    ) == (2, 52, 1, 30)
    assert not result.sufficient
    assert result.reasons == (
        "effective_trades=2 is below minimum 20",
        "active_days=1 is below minimum 10",
    )
    fifty = evaluate_sample_sufficiency([start] * 50, start.date(), start.date())
    assert fifty.effective_trades == 1


def test_sufficiency_groups_date_only_events_and_reports_every_shortfall() -> None:
    first, second = _days(2)
    result = evaluate_sample_sufficiency(
        [first, first.isoformat(), second],
        first,
        second,
        min_effective_trades=2,
        min_active_days=2,
        min_calendar_days=2,
    )
    assert result.sufficient and result.effective_trades == 2
    assert result.reasons == ()
    empty = evaluate_sample_sufficiency([], first, first)
    assert empty.raw_trades == empty.effective_trades == empty.active_days == 0
    assert len(empty.reasons) == 3


@pytest.mark.parametrize(
    "kwargs",
    [
        {"symbols": []},
        {"cluster_window_minutes": 0},
        {"min_active_days": -1},
        {"min_effective_trades": True},
        {"min_calendar_days": 0},
    ],
)
def test_sufficiency_rejects_invalid_settings(kwargs) -> None:
    first, second = _days(2)
    with pytest.raises(ValueError):
        evaluate_sample_sufficiency([first], first, second, **kwargs)
    with pytest.raises(ValueError):
        evaluate_sample_sufficiency([], second, first)


@pytest.mark.parametrize("lag", [0, 2])
def test_hac_matches_manual_bartlett_estimator(lag: int) -> None:
    returns = [0.01, 0.02, -0.01, 0.03, 0.02, 0.015]
    size = len(returns)
    mean = sum(returns) / size
    centered = [value - mean for value in returns]
    covariance = [
        sum(centered[i] * centered[i - k] for i in range(k, size)) / size for k in range(lag + 1)
    ]
    expected_se = math.sqrt(
        (covariance[0] + 2 * sum((1 - k / (lag + 1)) * covariance[k] for k in range(1, lag + 1)))
        / size
    )
    result = compute_hac_t_stat(returns, lag=lag)
    assert result.lag_used == lag and result.n_obs == size
    assert result.mean_return == pytest.approx(mean)
    assert result.hac_se == pytest.approx(expected_se)
    assert result.t_stat == pytest.approx(mean / expected_se)
    assert result.two_sided_p_approx == pytest.approx(
        math.erfc(abs(mean / expected_se) / math.sqrt(2))
    )
    assert result.passed
    assert result.approximation_note == "asymptotic normal approximation via math.erfc"
    assert result.t_stat is not None
    assert not compute_hac_t_stat(returns, lag=lag, min_t_stat=result.t_stat).passed


def test_hac_automatic_lag_overlap_and_undefined_inference() -> None:
    returns = np.linspace(-0.01, 0.02, 100)
    assert compute_hac_t_stat(returns).lag_used == 4
    assert (
        compute_hac_t_stat(returns, holding_period_minutes=240, obs_freq_minutes=60).lag_used == 3
    )
    flat = compute_hac_t_stat([0.01] * 10)
    assert flat.hac_se is flat.t_stat is flat.two_sided_p_approx is None
    assert not flat.passed
    assert compute_hac_t_stat([0.01]).lag_used == 0
    for returns_, lag in (([], 0), ([0.0, 0.0], -1), ([0.0, 0.0], 2), ([np.inf], 0)):
        with pytest.raises(ValueError):
            compute_hac_t_stat(returns_, lag=lag)


def test_hac_requires_significance_by_default() -> None:
    returns = [-0.02, 0.04]
    weak = compute_hac_t_stat(returns, lag=0)
    assert weak.t_stat == pytest.approx(math.sqrt(2) / 3)
    assert not weak.passed
    assert compute_hac_t_stat(returns, lag=0, min_t_stat=0.0).passed

    strong = compute_hac_t_stat([0.01, 0.02], lag=0)
    assert strong.t_stat == pytest.approx(3 * math.sqrt(2))
    assert strong.passed


@pytest.mark.parametrize(
    "lag,holding,frequency,error",
    [
        (None, 240, None, "must be supplied together"),
        (None, None, 60, "must be supplied together"),
        (0, 240, None, "lag cannot be combined"),
        (0, None, 60, "lag cannot be combined"),
        (0, 240, 60, "lag cannot be combined"),
    ],
)
def test_hac_rejects_incomplete_or_ambiguous_lag_options(
    lag: int | None, holding: float | None, frequency: float | None, error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        compute_hac_t_stat(
            [0.01, 0.02], lag=lag, holding_period_minutes=holding, obs_freq_minutes=frequency
        )


def test_bootstrap_is_seeded_and_resamples_whole_blocks() -> None:
    returns = [-0.2, -0.1, 0.5, -0.05, 0.02, 0.07]
    summary = run_block_bootstrap(returns, n_resamples=40, block_length=2, seed=11)
    assert summary == run_block_bootstrap(returns, n_resamples=40, block_length=2, seed=11)
    assert summary != run_block_bootstrap(returns, n_resamples=40, block_length=2, seed=12)
    json.dumps(asdict(summary), allow_nan=False)

    whole = run_block_bootstrap(
        returns, n_resamples=3, block_length=len(returns), periods_per_year=6
    )
    expected_mdd = 0.8 * 0.9 - 1
    expected_calmar = (math.prod(1 + value for value in returns) - 1) / abs(expected_mdd)
    assert whole.mdd_p95 == pytest.approx(expected_mdd)
    assert whole.p_mdd_exceeds_limit == 1
    assert whole.max_underwater_p95 == 2
    assert whole.p_mean_positive == 1
    assert whole.calmar_median == pytest.approx(expected_calmar)
    assert whole.sharpe_p05 == pytest.approx(
        np.mean(returns) / np.std(returns, ddof=1) * math.sqrt(6)
    )
    assert whole.p_calmar_above_target == 0


def test_bootstrap_flat_and_invalid_inputs() -> None:
    flat = run_block_bootstrap([0.01] * 5, n_resamples=2)
    assert flat.sharpe_p05 is flat.calmar_median is flat.p_calmar_above_target is None
    assert flat.mdd_p95 == flat.p_mdd_exceeds_limit == flat.max_underwater_p95 == 0
    assert flat.calmar_defined_count == flat.sharpe_defined_count == flat.ruined_paths == 0
    for returns, kwargs in [
        ([], {}),
        ([0.0], {"block_length": 0}),
        ([np.inf] * 5, {}),
        ([0.0] * 5, {"n_resamples": False}),
        ([0.0] * 5, {"seed": -1}),
        ([0.0] * 5, {"max_drawdown_limit": 1.1}),
    ]:
        with pytest.raises(ValueError):
            run_block_bootstrap(returns, **kwargs)


def test_bootstrap_counts_liquidated_paths_in_calmar_statistics() -> None:
    draws, seed = 240, 21
    result = run_block_bootstrap(
        [0.5, -1.0, -0.1],
        n_resamples=draws,
        block_length=1,
        periods_per_year=3,
        seed=seed,
        high_calmar_target=1.0,
    )
    picks = np.random.default_rng(seed).integers(0, 3, size=(draws, 3))
    ruined = np.any(picks == 1, axis=1)
    all_gain = np.all(picks == 0, axis=1)
    all_loss = np.all(picks == 2, axis=1)
    # Every non-ruined mix of gains and losses has Calmar > 1.0.
    passes = np.count_nonzero(~(ruined | all_gain | all_loss))
    assert passes > 0 and np.any(all_gain)
    assert result.ruined_paths == np.count_nonzero(ruined) > draws / 2
    assert result.calmar_defined_count == draws - np.count_nonzero(all_gain)
    assert result.sharpe_defined_count == np.count_nonzero(np.any(picks != picks[:, :1], axis=1))
    assert result.calmar_p05 == result.calmar_median == -1.0
    assert result.p_calmar_above_target == passes / draws
    json.dumps(asdict(result), allow_nan=False)


@pytest.mark.parametrize(
    "multiple,stress_15,stress_20", [(1.49, False, False), (1.5, True, False), (2.0, True, True)]
)
def test_cost_margin_and_stress_transitions(
    multiple: float, stress_15: bool, stress_20: bool
) -> None:
    factsheet = yaml.safe_load(Path("src/silos/crypto/factsheet.yaml").read_text(encoding="utf-8"))
    result = compute_pessimistic_cost_and_c_star(
        np.array([multiple * 0.001]),
        np.array([2.0]),
        order_type="TAKER",
        factsheet=factsheet,
        tick_bp=0,
    )
    assert result.realistic_rate_bp == 5
    assert result.c_star_one_way_bp is not None
    assert result.cost_margin == pytest.approx(result.c_star_one_way_bp / result.realistic_rate_bp)
    assert result.cost_margin == pytest.approx(multiple)
    assert result.stress_1_5x_feasible is stress_15
    assert result.stress_2_0x_feasible is stress_20


def test_cost_margin_includes_extra_cost_and_preserves_blocked_defaults() -> None:
    factsheet = yaml.safe_load(Path("src/silos/crypto/factsheet.yaml").read_text(encoding="utf-8"))
    for order_type in ("CARRY", "MULTI_LEG"):
        result = compute_pessimistic_cost_and_c_star(
            np.array([0.003]),
            np.array([2.0]),
            order_type=order_type,
            factsheet=factsheet,
            tick_bp=2,
            carry_cost_ratio=0.0007,
        )
        assert result.realistic_rate_bp and result.realistic_rate_bp > 7
        assert result.pessimistic_cost_ratio is not None
        assert result.cost_margin == pytest.approx(0.003 / result.pessimistic_cost_ratio)
    blocked = compute_pessimistic_cost_and_c_star(
        np.array([0.0]),
        np.array([0.0]),
        order_type="MAKER",
        factsheet=factsheet,
        tick_bp=2,
    )
    assert blocked.blocked_reason
    assert blocked.realistic_rate_bp is blocked.cost_margin is None
    assert blocked.stress_1_5x_feasible is blocked.stress_2_0x_feasible is None


@pytest.mark.parametrize(
    "gross,base,stress_15,stress_20",
    [
        (-0.0005, False, False, False),
        (-0.0004, True, False, False),
        (-0.0002, True, True, False),
        (0.0, True, True, True),
    ],
)
def test_cost_stress_reduces_maker_rebates(
    gross: float, base: bool, stress_15: bool, stress_20: bool
) -> None:
    factsheet = {"cost_models": {"maker": {"one_way_fee_bp": -2.0, "one_way_slippage_ticks": 0}}}
    result = compute_pessimistic_cost_and_c_star(
        np.array([gross]),
        np.array([2.0]),
        order_type="MAKER",
        factsheet=factsheet,
        tick_bp=0,
        maker_capability=True,
    )
    assert result.pessimistic_cost_ratio == pytest.approx(-0.0004)
    assert result.feasible_under_pessimistic is base
    assert result.stress_1_5x_feasible is stress_15
    assert result.stress_2_0x_feasible is stress_20


def test_required_checks_distinguish_missing_and_resolved_evidence() -> None:
    assert {status.name: status.value for status in CheckStatus} == {
        "NOT_APPLICABLE": 0,
        "REQUIRED": 1,
        "RUNNING": 2,
        "PASS": 3,
        "FAIL": 4,
        "INCONCLUSIVE": 5,
        "ERROR": 6,
    }
    legacy = run_mvs_bundle()
    assert set(legacy["required_checks"].values()) == {"NOT_APPLICABLE"}
    trigger = {
        "tuning_iterations": 1,
        "feature_count": 2,
        "a2_regime": True,
        "a3_panel": True,
        "overlapping_horizon": True,
        "require_walk_forward": True,
    }
    assert set(run_mvs_bundle(**trigger)["required_checks"].values()) == {"REQUIRED"}
    dates = _days(12)
    walk = run_purged_walk_forward(dates, [0.01] * 12, [1] * 12, n_folds=2, min_fold_bars=4)
    sample = evaluate_sample_sufficiency(dates, dates[0], dates[-1])
    bootstrap = run_block_bootstrap([0.01] * 5)
    hac = compute_hac_t_stat([0.0, 0.0])
    result = run_mvs_bundle(
        **trigger,
        walk_forward_result=walk,
        plateau_result={"status": "PASS"},
        ablation_result={"status": "FAIL"},
        half_life_cusum_result={"status": "INCONCLUSIVE"},
        date_cluster_ic_result={"status": "ERROR"},
        hac_result=hac,
        sample_sufficiency_result=sample,
        bootstrap_result=bootstrap,
    )
    assert result["required_checks"] == {
        "walk_forward": "PASS",
        "parameter_plateau": "PASS",
        "ablation": "FAIL",
        "half_life_and_cusum": "INCONCLUSIVE",
        "date_cluster_ic": "ERROR",
        "hac": "INCONCLUSIVE",
    }
    assert result["checks"]["walk_forward"]["result"] == asdict(walk)
    assert result["checks"]["sample_sufficiency"] == {"status": "FAIL", "result": asdict(sample)}
    assert result["checks"]["bootstrap"] == {"status": "DESCRIPTIVE", "result": asdict(bootstrap)}
    assert result["checks"]["hac"]["result"] == asdict(hac)
    assert (
        run_mvs_bundle(feature_count=2, ablation_result={"status": "invalid"})["required_checks"][
            "ablation"
        ]
        == "ERROR"
    )
    assert (
        run_mvs_bundle(walk_forward_result={"status": CheckStatus.RUNNING})["required_checks"][
            "walk_forward"
        ]
        == "RUNNING"
    )


def test_overlap_identical_opposite_and_orthogonal_signals() -> None:
    values = [-1.0, 0.0, 1.0, 2.0]
    identical = compute_behavioral_overlap(values, values, values, values)
    assert identical.net_pnl_corr == pytest.approx(1)
    assert identical.position_overlap == identical.event_overlap == 1
    assert identical.signal_rank_corr == pytest.approx(1)
    assert identical.downside_corr is None
    opposite_values = [-value for value in values]
    opposite = compute_behavioral_overlap(values, opposite_values, values, opposite_values)
    assert opposite.net_pnl_corr == pytest.approx(-1)
    assert opposite.downside_corr == pytest.approx(-1)
    assert opposite.signal_rank_corr == pytest.approx(-1)
    assert opposite.position_overlap == 0 and opposite.event_overlap == 1

    orthogonal = compute_behavioral_overlap(
        [-1, -1, 1, 1], [-1, 1, -1, 1], [1, 0, 1, 0], [0, 1, 0, 1]
    )
    assert orthogonal.net_pnl_corr == pytest.approx(0, abs=1e-15)
    assert orthogonal.downside_corr == pytest.approx(-0.5)
    assert orthogonal.position_overlap == orthogonal.event_overlap == 0


def test_overlap_ties_partial_activity_and_empty_cases() -> None:
    tied = compute_behavioral_overlap([1, 1, 2, 3], [1, 2, 2, 3], [1, 1, 0, -1], [1, 0, 2, 1])
    assert tied.position_overlap == 1 / 4 and tied.event_overlap == 2 / 4
    without_positions = compute_behavioral_overlap([1, 1, 2, 3], [1, 2, 2, 3])
    assert without_positions.signal_rank_corr == pytest.approx(5 / 6)
    assert without_positions.position_overlap is None and without_positions.event_overlap == 1
    for values in ([], [0.0] * 4):
        undefined = compute_behavioral_overlap(values, values, values, values)
        assert undefined.n_bars == len(values)
        assert all(value is None for key, value in asdict(undefined).items() if key != "n_bars")
    for args in (([0, 1], [1]), ([0], [1], [0]), ([0], [1], [0], [1, 0]), ([np.nan], [0])):
        with pytest.raises(ValueError):
            compute_behavioral_overlap(*args)
