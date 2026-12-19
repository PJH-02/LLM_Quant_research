"""T3_04: WQ W2 sequential incremental benchmark runner and ROI/correlation report."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path
from typing import Any

import pytest

from adapters.genomic_wqb.headless_runner import WQCandidateSpec, WQSimOutcome
from core.contracts import WQLifecycleState, ZoneId
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.zones import load_zone_config
from registry.ledger import AppendOnlyLedger
from silos.worldquant.judge import evaluate_tier2_submission_checks
from silos.worldquant.w2_benchmark import W2ArmConfig, W2ArmMetrics, W2BenchmarkRunner
from silos.worldquant.w2_report import render_w2_comparison_report

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ZONES_YAML = _REPO_ROOT / "policies" / "zones.yaml"
_GOOD = {"Sharpe": 1.8, "Turnover": 0.3, "Return": 0.1, "Fitness": 1.2, "Drawdown": 0.05}
_RC = "wq_rc_main"
_LABEL = "WQ_COMMERCIAL_ONLY_NOT_OWN_OOS"
_NOTES = [
    "time_block_id=TB1 (control) / TB1 (treatment): same block",
    "수동 제출 전 구간 (BEFORE_MANUAL_SUBMIT): 제출 풀 변경 없음",
]


def _ledger(tmp_path: Path, zone: ZoneId = ZoneId.ZONE_C) -> AppendOnlyLedger:
    root = tmp_path / "zones"
    root.mkdir(parents=True, exist_ok=True)
    zone_cfg = load_zone_config(_ZONES_YAML, override_root=root)[zone]
    zone_cfg.root.mkdir(parents=True, exist_ok=True)
    ledger = AppendOnlyLedger(zone_cfg.ledger_db, zone)
    ledger.initialize()
    return ledger


def _runner(tmp_path: Path) -> W2BenchmarkRunner:
    return W2BenchmarkRunner(_ledger(tmp_path))


def _cfg(arm: str = "CONTROL_W05", **over: Any) -> W2ArmConfig:
    base: dict[str, Any] = {
        "arm_name": arm,
        "account_alias": _RC,
        "region": "USA",
        "universe": "TOP3000",
        "delay": 1,
        "sim_quota_budget": 10,
        "cli_call_budget": 20,
        "time_block_id": "TB1",
    }
    base.update(over)
    return W2ArmConfig(**base)


def _tier2(checks: list[dict[str, Any]], alpha: str) -> Any:
    return evaluate_tier2_submission_checks(
        alpha,
        _RC,
        "research_consultant",
        {"checks": checks, "required_checks": [c["name"] for c in checks]},
    )


def _outcome(
    n: int,
    kind: str,
    family: str = "fam_a",
    *,
    settings: dict[str, Any] | None = None,
    cache_hit: bool = False,
    slots: int = 1,
    tier1_metrics: dict[str, Any] | None = None,
) -> WQSimOutcome:
    spec = WQCandidateSpec(
        expression=f"rank(ts_delta(close, {n}))",
        settings=settings or {"region": "USA", "delay": 1, "universe": "TOP3000"},
        genome=None,
        family=family,
        source_tag="w05_ga",
    )
    ok = [{"name": "IS_SHARPE", "result": "PASS"}, {"name": "SELF_CORRELATION", "result": "PASS"}]
    tier2: Any = None
    state = WQLifecycleState.METRIC_CHECKED
    if kind == "submittable":
        tier2 = _tier2(ok, f"a{n}")
    elif kind == "corr":
        tier2 = _tier2(
            [
                {"name": "IS_SHARPE", "result": "PASS"},
                {"name": "SELF_CORRELATION", "result": "CORR_TOO_HIGH", "blocked_ids": ["p1"]},
            ],
            f"a{n}",
        )
    elif kind == "fail":
        tier2 = _tier2([{"name": "IS_SHARPE", "result": "FAIL"}], f"a{n}")
    elif kind == "pending":
        tier2 = _tier2([{"name": "IS_SHARPE", "result": "PENDING"}], f"a{n}")
    elif kind == "unverified":
        tier2 = evaluate_tier2_submission_checks(
            f"a{n}",
            _RC,
            "research_consultant",
            {"checks": ok, "required_checks": ["IS_SHARPE", "SELF_CORRELATION"]},
            is_summary_fallback=True,
        )
    elif kind == "tier1_fail":
        state = WQLifecycleState.CHECKS_FAIL
    return WQSimOutcome(
        candidate=spec,
        tier1_account=_RC,
        tier1_alpha_id=f"a{n}",
        tier1_state=state,
        tier1_metrics=tier1_metrics if tier1_metrics is not None else dict(_GOOD),
        tier2_result=tier2,
        cache_hit=cache_hit,
        sim_slots_consumed=slots,
    )


def _mixed() -> list[WQSimOutcome]:
    return [
        _outcome(1, "submittable", "fam_a"),
        _outcome(2, "submittable", "fam_a"),
        _outcome(3, "submittable", "fam_b"),
        _outcome(4, "corr", "fam_c"),
        _outcome(5, "fail", "fam_d"),
        _outcome(6, "tier1_fail", "fam_e"),
        _outcome(7, "pending", "fam_f"),
        _outcome(8, "unverified", "fam_g"),
    ]


def _metrics(arm: str = "CONTROL_W05", **over: Any) -> W2ArmMetrics:
    base: dict[str, Any] = {
        "arm_name": arm,
        "sims_executed": 8,
        "submittable_count": 3,
        "eligible_per_sim": 0.375,
        "distinct_families": 2,
        "corr_blocked_ratio": 0.25,
        "cli_calls_used": 12,
        "eligible_per_cli_call": 0.25,
        "realized_reward_usd": None,
        "roi_reported": None,
    }
    base.update(over)
    return W2ArmMetrics(**base)


# ------------------------------------------------------------------ required spec tests
def test_roi_is_none_when_realized_reward_missing(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    m = runner.compute_arm_metrics(_cfg(), _mixed(), realized_reward_usd=None, cli_calls_used=12)
    assert m.roi_reported is None
    assert m.realized_reward_usd is None
    assert m.submittable_count == 3  # expected reward is never converted into ROI


@pytest.mark.parametrize("reward", [0.0, -5.0])
def test_roi_is_none_when_reward_not_positive(tmp_path: Path, reward: float) -> None:
    m = _runner(tmp_path).compute_arm_metrics(
        _cfg(), _mixed(), realized_reward_usd=reward, cli_calls_used=12
    )
    assert m.roi_reported is None


def test_roi_reported_only_for_positive_realized_reward(tmp_path: Path) -> None:
    m = _runner(tmp_path).compute_arm_metrics(
        _cfg(), _mixed(), realized_reward_usd=24.0, cli_calls_used=12
    )
    assert m.realized_reward_usd == 24.0
    assert m.roi_reported == pytest.approx(2.0)  # USD per CLI call


def test_roi_none_when_positive_reward_but_no_cli_calls(tmp_path: Path) -> None:
    m = _runner(tmp_path).compute_arm_metrics(
        _cfg(), _mixed(), realized_reward_usd=24.0, cli_calls_used=0
    )
    assert m.roi_reported is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True])
def test_reward_must_be_finite_number(tmp_path: Path, bad: Any) -> None:
    with pytest.raises(ValueError, match="realized_reward_usd"):
        _runner(tmp_path).compute_arm_metrics(_cfg(), _mixed(), realized_reward_usd=bad)


@pytest.mark.parametrize(
    "over",
    [
        {"region": "EUR"},
        {"universe": "TOP1000"},
        {"delay": 0},
        {"sim_quota_budget": 11},
    ],
)
def test_fair_block_rejects_mismatched_region_or_quota(
    tmp_path: Path, over: dict[str, Any]
) -> None:
    runner = _runner(tmp_path)
    with pytest.raises(PolicyViolationError, match=next(iter(over))):
        runner.validate_fair_block(_cfg(), _cfg("TREATMENT_1_SEEDING", **over))


def test_fair_block_accepts_identical_block(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    runner.validate_fair_block(_cfg(), _cfg("TREATMENT_1_SEEDING"))
    runner.validate_fair_block(_cfg("TREATMENT_1_SEEDING"), _cfg("TREATMENT_2_LEARNING"))


def test_fair_block_rejects_different_account_and_cli_budget(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    with pytest.raises(PolicyViolationError, match="account_alias"):
        runner.validate_fair_block(_cfg(), _cfg("TREATMENT_1_SEEDING", account_alias="other"))
    with pytest.raises(PolicyViolationError, match="cli_call_budget"):
        runner.validate_fair_block(_cfg(), _cfg("TREATMENT_1_SEEDING", cli_call_budget=21))


def test_fair_block_rejects_diag_arm_and_same_arm(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    with pytest.raises(PolicyViolationError, match="RANDOM_GRAMMAR_DIAG"):
        runner.validate_fair_block(_cfg(), _cfg("RANDOM_GRAMMAR_DIAG"))
    with pytest.raises(PolicyViolationError, match="RANDOM_GRAMMAR_DIAG"):
        runner.validate_fair_block(_cfg("RANDOM_GRAMMAR_DIAG"), _cfg("TREATMENT_1_SEEDING"))
    with pytest.raises(PolicyViolationError, match="distinct"):
        runner.validate_fair_block(_cfg(), _cfg())


def test_w2_metrics_compute_eligible_per_sim_and_corr_blocked_ratio(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    m = runner.compute_arm_metrics(_cfg(), _mixed(), cli_calls_used=12)
    assert m.arm_name == "CONTROL_W05"
    assert m.sims_executed == 8
    assert m.submittable_count == 3
    assert m.eligible_per_sim == pytest.approx(3 / 8)
    assert m.distinct_families == 2  # fam_a, fam_b (eligible only)
    # Official tier-2 results: 3 submittable + corr + fail + pending = 6 (FALLBACK excluded)
    assert m.corr_blocked_ratio == pytest.approx(1 / 6)
    assert m.cli_calls_used == 12
    assert m.eligible_per_cli_call == pytest.approx(3 / 12)
    assert m.realized_reward_usd is None and m.roi_reported is None


def test_cache_hits_error_outcomes_and_fallback_never_count_as_eligible(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    outcomes = [
        _outcome(1, "submittable", "fam_a", cache_hit=True, slots=0),
        _outcome(2, "submittable", "fam_b", tier1_metrics={"error": "boom"}),
        _outcome(3, "unverified", "fam_c"),
        _outcome(4, "pending", "fam_d"),
    ]
    m = runner.compute_arm_metrics(_cfg(), outcomes, cli_calls_used=4)
    assert m.submittable_count == 0
    assert m.distinct_families == 0
    assert m.sims_executed == 3  # cache hit consumed no slot
    assert m.eligible_per_sim == 0.0


def test_corr_blocked_not_counted_for_cache_hit(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    outcomes = [_outcome(1, "corr", cache_hit=True, slots=0), _outcome(2, "submittable")]
    m = runner.compute_arm_metrics(_cfg(), outcomes)
    assert m.corr_blocked_ratio == 0.0
    assert m.submittable_count == 1


def test_empty_outcomes_yield_zero_rates_without_division_error(tmp_path: Path) -> None:
    m = _runner(tmp_path).compute_arm_metrics(_cfg(), [])
    assert (m.sims_executed, m.submittable_count, m.distinct_families) == (0, 0, 0)
    assert m.eligible_per_sim == 0.0
    assert m.corr_blocked_ratio == 0.0
    assert m.eligible_per_cli_call == 0.0


def test_metrics_reject_outcome_settings_outside_arm_block(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    bad = _outcome(1, "submittable", settings={"region": "EUR", "delay": 1, "universe": "TOP3000"})
    with pytest.raises(PolicyViolationError, match="region"):
        runner.compute_arm_metrics(_cfg(), [bad])
    missing = _outcome(2, "submittable", settings={"region": "USA", "delay": 1})
    with pytest.raises(PolicyViolationError, match="universe"):
        runner.compute_arm_metrics(_cfg(), [missing])
    bad_delay = _outcome(
        3, "submittable", settings={"region": "USA", "delay": 0, "universe": "TOP3000"}
    )
    with pytest.raises(PolicyViolationError, match="delay"):
        runner.compute_arm_metrics(_cfg(), [bad_delay])


def test_metrics_reject_sim_quota_and_cli_budget_overrun(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    many = [_outcome(i, "fail") for i in range(11)]
    with pytest.raises(PolicyViolationError, match="sim_quota_budget"):
        runner.compute_arm_metrics(_cfg(), many)
    with pytest.raises(PolicyViolationError, match="cli_call_budget"):
        runner.compute_arm_metrics(_cfg(), [], cli_calls_used=21)


@pytest.mark.parametrize("bad", [-1, True, 1.5])
def test_metrics_reject_invalid_cli_calls_used(tmp_path: Path, bad: Any) -> None:
    with pytest.raises(ValueError, match="cli_calls_used"):
        _runner(tmp_path).compute_arm_metrics(_cfg(), [], cli_calls_used=bad)


def test_arm_config_validation() -> None:
    with pytest.raises(ValueError, match="arm_name"):
        _cfg("NOPE")
    with pytest.raises(ValueError, match="region"):
        _cfg(region=" ")
    with pytest.raises(ValueError, match="sim_quota_budget"):
        _cfg(sim_quota_budget=0)
    with pytest.raises(ValueError, match="delay"):
        _cfg(delay=True)
    with pytest.raises(ValueError, match="cli_call_budget"):
        _cfg(cli_call_budget=-1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        _cfg().region = "EUR"  # type: ignore[misc]


def test_runner_requires_zone_c_ledger(tmp_path: Path) -> None:
    with pytest.raises(ZoneAccessDeniedError):
        W2BenchmarkRunner(_ledger(tmp_path, ZoneId.ZONE_A))
    with pytest.raises(TypeError):
        W2BenchmarkRunner(object())  # type: ignore[arg-type]


def test_record_arm_metrics_appends_zone_c_event_idempotently(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg()
    m = runner.compute_arm_metrics(cfg, _mixed(), cli_calls_used=12)
    before = len(ledger.query_events(table="events"))
    first = runner.record_arm_metrics(cfg, m)
    second = runner.record_arm_metrics(cfg, m)
    rows = ledger.query_events(table="events", filters={"event_type": "W2_ARM_METRICS"})
    assert first == second
    assert len(rows) == 1 and len(ledger.query_events(table="events")) == before + 1
    assert _LABEL in str(rows[0]["payload_json"])


def test_record_arm_metrics_rejects_mismatched_arm(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    with pytest.raises(PolicyViolationError, match="arm_name"):
        runner.record_arm_metrics(_cfg("TREATMENT_1_SEEDING"), _metrics("CONTROL_W05"))
    assert ledger.query_events(table="events", filters={"event_type": "W2_ARM_METRICS"}) == []


def test_confounding_notes_builder_records_block_and_manual_submit_phase(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    notes = runner.build_confounding_notes(
        [_cfg(), _cfg("TREATMENT_1_SEEDING", time_block_id="TB2")],
        manual_submit_phase="BEFORE_MANUAL_SUBMIT",
    )
    joined = "\n".join(notes)
    assert "TB1" in joined and "TB2" in joined and "수동 제출" in joined
    with pytest.raises(PolicyViolationError, match="manual_submit_phase"):
        runner.build_confounding_notes([_cfg()], manual_submit_phase="MAYBE")  # type: ignore[arg-type]
    with pytest.raises(PolicyViolationError, match="arms"):
        runner.build_confounding_notes([], manual_submit_phase="BEFORE_MANUAL_SUBMIT")


# ------------------------------------------------------------------ report
def test_report_renders_table_label_and_na_reward(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    m = runner.compute_arm_metrics(_cfg(), _mixed(), cli_calls_used=12)
    t1 = dataclasses.replace(m, arm_name="TREATMENT_1_SEEDING", submittable_count=4)
    out = tmp_path / "out" / "w2.md"
    text = render_w2_comparison_report([m, t1], confounding_notes=_NOTES, out_path=out)
    assert out.read_text(encoding="utf-8") == text
    assert _LABEL in text
    assert "CONTROL_W05" in text and "TREATMENT_1_SEEDING" in text
    assert "0.3750" in text  # eligible/sim
    assert "0.1667" in text  # corr blocked ratio 1/6
    assert "N/A" in text
    assert "time_block_id" in text and "수동 제출" in text


def test_report_shows_reward_and_roi_when_realized(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    m = runner.compute_arm_metrics(_cfg(), _mixed(), realized_reward_usd=24.0, cli_calls_used=12)
    text = render_w2_comparison_report(
        [m, _metrics("TREATMENT_1_SEEDING")], confounding_notes=_NOTES, out_path=tmp_path / "r.md"
    )
    assert "24.00" in text
    assert "2.0000" in text


def test_report_separates_random_grammar_diag_section(tmp_path: Path) -> None:
    text = render_w2_comparison_report(
        [_metrics("CONTROL_W05"), _metrics("RANDOM_GRAMMAR_DIAG", sims_executed=2)],
        confounding_notes=_NOTES,
        out_path=tmp_path / "r.md",
    )
    main_part, _, diag_part = text.partition("RANDOM_GRAMMAR_DIAG 진단")
    assert "RANDOM_GRAMMAR_DIAG" not in main_part.split("## ")[1]  # not in the comparison table
    assert "RANDOM_GRAMMAR_DIAG" in diag_part


def test_report_rejects_diag_only_and_duplicates_without_writing(tmp_path: Path) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="RANDOM_GRAMMAR_DIAG"):
        render_w2_comparison_report(
            [_metrics("RANDOM_GRAMMAR_DIAG")], confounding_notes=_NOTES, out_path=out
        )
    with pytest.raises(PolicyViolationError, match="duplicate"):
        render_w2_comparison_report(
            [_metrics(), _metrics()], confounding_notes=_NOTES, out_path=out
        )
    with pytest.raises(PolicyViolationError, match="arms"):
        render_w2_comparison_report([], confounding_notes=_NOTES, out_path=out)
    assert not out.exists()


@pytest.mark.parametrize(
    "notes",
    [
        [],
        ["   "],
        ["수동 제출 전 구간"],  # missing time_block_id
        ["time_block_id=TB1"],  # missing manual-submit before/after
    ],
)
def test_report_requires_confounding_notes(tmp_path: Path, notes: list[str]) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="confounding_notes"):
        render_w2_comparison_report([_metrics()], confounding_notes=notes, out_path=out)
    assert not out.exists()


@pytest.mark.parametrize(
    "over",
    [
        {"realized_reward_usd": None, "roi_reported": 1.0},
        {"realized_reward_usd": 0.0, "roi_reported": 1.0},
        {"realized_reward_usd": -1.0, "roi_reported": 1.0},
    ],
)
def test_report_rejects_roi_without_realized_reward(tmp_path: Path, over: dict[str, Any]) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="roi_reported"):
        render_w2_comparison_report([_metrics(**over)], confounding_notes=_NOTES, out_path=out)
    assert not out.exists()


@pytest.mark.parametrize(
    "over", [{"corr_blocked_ratio": 1.5}, {"eligible_per_sim": math.nan}, {"sims_executed": -1}]
)
def test_report_rejects_malformed_metrics(tmp_path: Path, over: dict[str, Any]) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="metrics"):
        render_w2_comparison_report([_metrics(**over)], confounding_notes=_NOTES, out_path=out)
    assert not out.exists()
