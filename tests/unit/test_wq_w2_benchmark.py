"""T3_04: WQ W2 sequential incremental benchmark runner and ROI/correlation report."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from adapters.genomic_wqb.headless_runner import WQCandidateSpec, WQSimOutcome
from core.contracts import WQLifecycleState, ZoneId
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.zones import load_zone_config
from registry.ledger import AppendOnlyLedger
from silos.worldquant.judge import evaluate_tier2_submission_checks as evaluate_real_tier2
from silos.worldquant.w2_benchmark import (
    ManualSubmitPhase,
    W2ArmConfig,
    W2ArmMetrics,
    W2BenchmarkRunner,
    parse_confounding_notes,
)
from silos.worldquant.w2_report import render_w2_comparison_report
from tests.wq_official import evaluate_completed as evaluate_tier2_submission_checks

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ZONES_YAML = _REPO_ROOT / "policies" / "zones.yaml"
_GOOD = {"Sharpe": 1.8, "Turnover": 0.3, "Return": 0.1, "Fitness": 1.2, "Drawdown": 0.05}
_RC = "wq_rc_main"
_LABEL = "WQ_COMMERCIAL_ONLY_NOT_OWN_OOS"


def _notes(*arms: str, block: str = "TB1", phase: str = "BEFORE_MANUAL_SUBMIT") -> list[str]:
    return [f"arm={a} time_block_id={block} manual_submit_phase={phase}" for a in arms]


_NOTES = _notes("CONTROL_W05", "TREATMENT_1_SEEDING", "RANDOM_GRAMMAR_DIAG")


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
    elif kind == "error":  # genuine Tier-2 ERROR -> UNVERIFIED source
        tier2 = _tier2([{"name": "IS_SHARPE", "result": "ERROR"}], f"a{n}")
    elif kind == "fallback":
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
        _outcome(8, "fallback", "fam_g"),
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
    # Three eligible outcomes and one complete correlation failure.
    assert m.corr_blocked_ratio == pytest.approx(1 / 4)
    assert m.cli_calls_used == 12
    assert m.eligible_per_cli_call == pytest.approx(3 / 12)
    assert m.realized_reward_usd is None and m.roi_reported is None


def test_cache_hits_error_outcomes_and_fallback_never_count_as_eligible(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    outcomes = [
        _outcome(1, "submittable", "fam_a", cache_hit=True, slots=0),
        _outcome(2, "submittable", "fam_b", tier1_metrics={"error": "boom"}),
        _outcome(3, "fallback", "fam_c"),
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


def _events(ledger: AppendOnlyLedger) -> int:
    return len(ledger.query_events(table="events"))


def test_runner_rejects_non_zone_c_ledger(tmp_path: Path) -> None:
    zone_a_ledger = _ledger(tmp_path, ZoneId.ZONE_A)  # built outside the assertion
    with pytest.raises(ZoneAccessDeniedError, match="requires a ZONE_C ledger"):
        W2BenchmarkRunner(zone_a_ledger)
    with pytest.raises(TypeError, match="AppendOnlyLedger"):
        W2BenchmarkRunner(object())  # type: ignore[arg-type]


# ------------------------------------------------------------------ B1: stale / inconsistent evidence
def _with_snapshot(outcome: WQSimOutcome, donor: WQSimOutcome) -> WQSimOutcome:
    assert outcome.tier2_result is not None and donor.tier2_result is not None
    result = dataclasses.replace(
        outcome.tier2_result, check_snapshot=donor.tier2_result.check_snapshot
    )
    return dataclasses.replace(outcome, tier2_result=result)


@pytest.mark.parametrize("donor_kind", ["pending", "error", "fallback", "fail"])
def test_stale_submittable_over_non_passing_snapshot_is_rejected(
    tmp_path: Path, donor_kind: str
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    before = _events(ledger)
    stale = _with_snapshot(_outcome(1, "submittable"), _outcome(1, donor_kind))
    with pytest.raises(PolicyViolationError, match="lifecycle_state"):
        runner.compute_arm_metrics(_cfg(), [stale])
    assert _events(ledger) == before


def _tamper_snapshot(outcome: WQSimOutcome, **update: Any) -> WQSimOutcome:
    assert outcome.tier2_result is not None
    snap = outcome.tier2_result.check_snapshot.model_copy(update=update)
    return dataclasses.replace(
        outcome, tier2_result=dataclasses.replace(outcome.tier2_result, check_snapshot=snap)
    )


@pytest.mark.parametrize(
    "update",
    [
        {"checks": {}},
        {"checks": {"IS_SHARPE": "PENDING", "SELF_CORRELATION": "PASS"}},
        {"checks": {"IS_SHARPE": "ERROR", "SELF_CORRELATION": "PASS"}},
        {"checks": {"IS_SHARPE": "FAIL", "SELF_CORRELATION": "PASS"}},
        {"required_checks": []},
        {"required_checks": ["IS_SHARPE", "SELF_CORRELATION", "MISSING_CHECK"]},
    ],
)
def test_submittable_requires_complete_passing_official_checks(
    tmp_path: Path, update: dict[str, Any]
) -> None:
    runner = _runner(tmp_path)
    with pytest.raises(PolicyViolationError, match="complete passing official checks"):
        runner.compute_arm_metrics(_cfg(), [_tamper_snapshot(_outcome(1, "submittable"), **update)])


def _checks_with(outcome: WQSimOutcome, **changed: str) -> dict[str, str]:
    assert outcome.tier2_result is not None
    return {**outcome.tier2_result.check_snapshot.checks, **changed}


def test_corr_blocked_requires_a_failing_official_check(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    corr = _outcome(1, "corr")
    forged = _tamper_snapshot(corr, checks=_checks_with(corr, SELF_CORRELATION="PASS"))
    with pytest.raises(PolicyViolationError, match="no failing official correlation check"):
        runner.compute_arm_metrics(_cfg(), [forged])


def test_snapshot_block_must_match_arm(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    for field, value in (("region", "EUR"), ("universe", "TOP1000"), ("delay", 0)):
        bad = _tamper_snapshot(_outcome(1, "submittable"), **{field: value})
        with pytest.raises(PolicyViolationError, match=f"snapshot {field}"):
            runner.compute_arm_metrics(_cfg(), [bad])
    ok = _tamper_snapshot(_outcome(1, "submittable"), region="USA", universe="TOP3000", delay=1)
    assert runner.compute_arm_metrics(_cfg(), [ok]).submittable_count == 1


def test_lifecycle_snapshot_mismatch_on_corr_blocked_is_rejected(tmp_path: Path) -> None:
    stale = _with_snapshot(_outcome(1, "corr"), _outcome(1, "submittable"))
    with pytest.raises(PolicyViolationError, match="lifecycle_state"):
        _runner(tmp_path).compute_arm_metrics(_cfg(), [stale])


# ------------------------------------------------------------------ B2: account / role binding
@pytest.mark.parametrize("kind", ["submittable", "corr"])
def test_evidence_for_other_account_is_rejected(tmp_path: Path, kind: str) -> None:
    runner = _runner(tmp_path)
    with pytest.raises(PolicyViolationError, match="account_alias"):
        runner.compute_arm_metrics(_cfg(account_alias="rc_other"), [_outcome(1, kind)])


@pytest.mark.parametrize("kind", ["submittable", "corr"])
def test_result_or_snapshot_account_mismatch_is_rejected(tmp_path: Path, kind: str) -> None:
    runner = _runner(tmp_path)
    base = _outcome(1, kind)
    assert base.tier2_result is not None
    other_result = dataclasses.replace(
        base, tier2_result=dataclasses.replace(base.tier2_result, account_alias="rc_other")
    )
    with pytest.raises(PolicyViolationError, match="account_alias"):
        runner.compute_arm_metrics(_cfg(), [other_result])
    with pytest.raises(PolicyViolationError, match="account_alias"):
        runner.compute_arm_metrics(_cfg(), [_tamper_snapshot(base, account="rc_other")])


@pytest.mark.parametrize("kind", ["submittable", "corr"])
def test_wrong_role_evidence_is_rejected(tmp_path: Path, kind: str) -> None:
    runner = _runner(tmp_path)
    base = _outcome(1, kind)
    assert base.tier2_result is not None
    result_role = dataclasses.replace(
        base, tier2_result=dataclasses.replace(base.tier2_result, account_role="regular")
    )
    with pytest.raises(PolicyViolationError, match="account_role"):
        runner.compute_arm_metrics(_cfg(), [result_role])
    with pytest.raises(PolicyViolationError, match="account_role"):
        runner.compute_arm_metrics(_cfg(), [_tamper_snapshot(base, account_role="regular")])
    with pytest.raises(PolicyViolationError, match="account_role"):
        runner.compute_arm_metrics(_cfg(), [_tamper_snapshot(base, account_role=None)])


def test_result_and_snapshot_must_identify_same_alpha(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    base = _outcome(1, "submittable")
    with pytest.raises(PolicyViolationError, match="snapshot alpha_id"):
        runner.compute_arm_metrics(_cfg(), [_tamper_snapshot(base, alpha_id="other_alpha")])


def test_tier1_pool_account_and_alpha_are_independent_of_tier2(tmp_path: Path) -> None:
    out = dataclasses.replace(
        _outcome(1, "submittable"),
        tier1_account="wq_std_worker_1",
        tier1_alpha_id="tier1_alpha",
        sim_slots_consumed=2,
    )
    m = _runner(tmp_path).compute_arm_metrics(_cfg(), [out])
    assert m.submittable_count == 1
    assert m.sims_executed == 2


# ------------------------------------------------------------------ M1: confounding
def test_fair_block_rejects_different_time_blocks_unless_cross_block_allowed(
    tmp_path: Path,
) -> None:
    runner = _runner(tmp_path)
    control, treatment = _cfg(), _cfg("TREATMENT_1_SEEDING", time_block_id="TB2")
    with pytest.raises(PolicyViolationError, match="time_block_id"):
        runner.validate_fair_block(control, treatment)
    runner.validate_fair_block(control, treatment, allow_cross_block=True)
    with pytest.raises(PolicyViolationError, match="region"):
        runner.validate_fair_block(
            control,
            _cfg("TREATMENT_1_SEEDING", time_block_id="TB2", region="EUR"),
            allow_cross_block=True,
        )


def test_arm_config_rejects_whitespace_in_time_block_id() -> None:
    with pytest.raises(ValueError, match="time_block_id"):
        _cfg(time_block_id="TB 1")


def test_confounding_notes_builder_records_per_arm_block_and_phase(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    arms = [_cfg(), _cfg("TREATMENT_1_SEEDING", time_block_id="TB2")]
    notes = runner.build_confounding_notes(
        arms,
        manual_submit_phases={
            "CONTROL_W05": "BEFORE_MANUAL_SUBMIT",
            "TREATMENT_1_SEEDING": "AFTER_MANUAL_SUBMIT",
        },
    )
    records = parse_confounding_notes(notes, ["CONTROL_W05", "TREATMENT_1_SEEDING"])
    assert records == {
        "CONTROL_W05": ("TB1", "BEFORE_MANUAL_SUBMIT"),
        "TREATMENT_1_SEEDING": ("TB2", "AFTER_MANUAL_SUBMIT"),
    }


def test_confounding_notes_builder_guards(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    ok: dict[str, ManualSubmitPhase] = {"CONTROL_W05": "BEFORE_MANUAL_SUBMIT"}
    with pytest.raises(PolicyViolationError, match="manual_submit_phase must be one of"):
        runner.build_confounding_notes([_cfg()], manual_submit_phases={"CONTROL_W05": "MAYBE"})  # type: ignore[dict-item]
    with pytest.raises(PolicyViolationError, match="arms must be non-empty"):
        runner.build_confounding_notes([], manual_submit_phases=ok)
    with pytest.raises(PolicyViolationError, match="manual_submit_phases must cover"):
        runner.build_confounding_notes([_cfg()], manual_submit_phases={})
    with pytest.raises(PolicyViolationError, match="duplicate arm"):
        runner.build_confounding_notes([_cfg(), _cfg()], manual_submit_phases=ok)


@pytest.mark.parametrize(
    "notes, match",
    [
        ([], "must record time_block_id"),
        (["   "], "must record time_block_id"),
        (["time_block_id= 수동 제출"], "must record time_block_id"),
        (["arm=CONTROL_W05 time_block_id=TB1 수동 제출 전"], "must record time_block_id"),
        (
            ["arm=CONTROL_W05 time_block_id= manual_submit_phase=BEFORE_MANUAL_SUBMIT"],
            "must record",
        ),
        (
            ["arm=CONTROL_W05 time_block_id=TB1 manual_submit_phase=MAYBE"],
            "invalid manual_submit_phase",
        ),
        (
            _notes("CONTROL_W05") + _notes("CONTROL_W05", block="TB2"),
            "duplicate record",
        ),
        (_notes("CONTROL_W05", "TREATMENT_2_LEARNING"), "unreported arms"),
        (
            ["arm=BOGUS_ARM time_block_id=TB1 manual_submit_phase=BEFORE_MANUAL_SUBMIT"],
            "unknown arm",
        ),
    ],
)
def test_report_requires_per_arm_confounding_records(
    tmp_path: Path, notes: list[str], match: str
) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match=match):
        render_w2_comparison_report([_metrics()], confounding_notes=notes, out_path=out)
    assert not out.exists()


def test_report_requires_record_for_every_reported_arm(tmp_path: Path) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="TREATMENT_1_SEEDING"):
        render_w2_comparison_report(
            [_metrics(), _metrics("TREATMENT_1_SEEDING")],
            confounding_notes=_notes("CONTROL_W05"),
            out_path=out,
        )
    assert not out.exists()


def test_report_shows_per_arm_blocks_and_phases(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    control = runner.compute_arm_metrics(_cfg(), _mixed())
    treatment = runner.compute_arm_metrics(
        _cfg("TREATMENT_1_SEEDING", time_block_id="TB2"), _mixed()
    )
    notes = _notes("CONTROL_W05") + _notes(
        "TREATMENT_1_SEEDING", block="TB2", phase="AFTER_MANUAL_SUBMIT"
    )
    text = render_w2_comparison_report(
        [control, treatment],
        confounding_notes=notes,
        out_path=tmp_path / "r.md",
    )
    assert "TREATMENT_1_SEEDING: time_block_id=TB2, manual_submit_phase=AFTER_MANUAL_SUBMIT" in text
    assert "CONTROL_W05: time_block_id=TB1, manual_submit_phase=BEFORE_MANUAL_SUBMIT" in text


# ------------------------------------------------------------------ M2: ROI consistency
@pytest.mark.parametrize(
    "over",
    [
        {
            "realized_reward_usd": 24.0,
            "cli_calls_used": 0,
            "eligible_per_cli_call": 0.0,
            "roi_reported": 99.0,
        },
        {"realized_reward_usd": 24.0, "roi_reported": 99.0},
        {"realized_reward_usd": None, "roi_reported": 99.0},
        {"realized_reward_usd": 0.0, "roi_reported": 1.0},
        {"realized_reward_usd": -3.0, "roi_reported": 1.0},
        {"realized_reward_usd": 24.0, "roi_reported": None},  # computed ROI withheld
    ],
)
def test_unsupported_roi_rejected_by_report_and_ledger(
    tmp_path: Path, over: dict[str, Any]
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    bad = _metrics(**over)
    out = tmp_path / "r.md"
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match="roi_reported"):
        render_w2_comparison_report([bad], confounding_notes=_notes("CONTROL_W05"), out_path=out)
    assert not out.exists()
    with pytest.raises(PolicyViolationError, match="roi_reported"):
        runner.record_arm_metrics(_cfg(), bad, family_attempts={})
    assert _events(ledger) == before


def test_consistent_roi_accepted_by_report_and_ledger(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    outs = _mixed()
    m = runner.compute_arm_metrics(_cfg(), outs, realized_reward_usd=24.0, cli_calls_used=12)
    fam = runner.family_attempts(_cfg(), outs)
    runner.record_arm_metrics(_cfg(), m, family_attempts=fam)
    text = render_w2_comparison_report(
        [m], confounding_notes=_notes("CONTROL_W05"), out_path=tmp_path / "r.md"
    )
    assert "| 24.00 | 2.0000 |" in text


@pytest.mark.parametrize(
    "over, match",
    [
        ({"eligible_per_sim": 0.5}, "eligible_per_sim"),
        ({"eligible_per_cli_call": 0.5}, "eligible_per_cli_call"),
        (
            {"submittable_count": 9, "eligible_per_sim": 9 / 8, "eligible_per_cli_call": 0.75},
            "exceeds sims_executed",
        ),
        ({"distinct_families": 4}, "distinct_families exceeds"),
    ],
)
def test_derived_metric_consistency(tmp_path: Path, over: dict[str, Any], match: str) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match=match):
        render_w2_comparison_report(
            [_metrics(**over)], confounding_notes=_notes("CONTROL_W05"), out_path=out
        )
    assert not out.exists()


# ------------------------------------------------------------------ M3: zero-slot
def test_zero_slot_evaluated_outcomes_are_rejected(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    cfg = _cfg(sim_quota_budget=1)
    with pytest.raises(PolicyViolationError, match="consumed no simulation slot"):
        runner.compute_arm_metrics(
            cfg, [_outcome(1, "submittable"), _outcome(2, "submittable", slots=0)]
        )
    with pytest.raises(PolicyViolationError, match="consumed no simulation slot"):
        runner.compute_arm_metrics(cfg, [_outcome(3, "submittable", slots=0)])
    with pytest.raises(PolicyViolationError, match="consumed no simulation slot"):
        runner.compute_arm_metrics(cfg, [_outcome(4, "corr", slots=0)])


def test_zero_slot_cache_hits_and_unevaluated_outcomes_are_preserved(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    outs = [
        _outcome(1, "submittable"),
        _outcome(2, "submittable", cache_hit=True, slots=0),
        _outcome(3, "tier1_fail", slots=0),
    ]
    m = runner.compute_arm_metrics(_cfg(), outs)
    assert (m.sims_executed, m.submittable_count) == (1, 1)


# ------------------------------------------------------------------ M4: arm names
@pytest.mark.parametrize(
    "name", ["RANDOM_GRAMMAR_DIAG ", " CONTROL_W05", "control_w05", "BOGUS", ""]
)
def test_report_rejects_unknown_or_altered_arm_names(tmp_path: Path, name: str) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="arm_name"):
        render_w2_comparison_report(
            [_metrics(name)], confounding_notes=_notes("CONTROL_W05"), out_path=out
        )
    assert not out.exists()


def test_ledger_rejects_unknown_arm_name_metrics(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match="arm_name"):
        runner.record_arm_metrics(_cfg(), _metrics("CONTROL_W05 "), family_attempts={})
    assert _events(ledger) == before


# ------------------------------------------------------------------ M6: runner validation
@pytest.mark.parametrize("bad", [-1, 0, True, 1.5, "3"])
def test_arm_config_rejects_bad_sim_quota(bad: Any) -> None:
    with pytest.raises(ValueError, match="sim_quota_budget"):
        _cfg(sim_quota_budget=bad)


@pytest.mark.parametrize("field", ["delay", "cli_call_budget"])
@pytest.mark.parametrize("bad", [-1, True, 1.5, "1"])
def test_arm_config_rejects_bad_nonneg_ints(field: str, bad: Any) -> None:
    with pytest.raises(ValueError, match=field):
        _cfg(**{field: bad})


@pytest.mark.parametrize("field", ["account_alias", "universe", "region", "time_block_id"])
@pytest.mark.parametrize("bad", ["", "  ", None, 3])
def test_arm_config_rejects_bad_strings(field: str, bad: Any) -> None:
    with pytest.raises(ValueError, match=field):
        _cfg(**{field: bad})


@pytest.mark.parametrize("bad", [-1, True, 1.5, "1", None])
def test_metrics_reject_invalid_sim_slots(tmp_path: Path, bad: Any) -> None:
    out = dataclasses.replace(_outcome(1, "fail"), sim_slots_consumed=bad)
    with pytest.raises(ValueError, match="sim_slots_consumed"):
        _runner(tmp_path).compute_arm_metrics(_cfg(), [out])


@pytest.mark.parametrize("bad", ["5", "nan", [1], {"a": 1}])
def test_reward_rejects_non_numbers(tmp_path: Path, bad: Any) -> None:
    with pytest.raises(ValueError, match="realized_reward_usd"):
        _runner(tmp_path).compute_arm_metrics(_cfg(), [], realized_reward_usd=bad)


def test_tier2_error_is_unverified_and_never_eligible(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    err = _outcome(1, "error")
    assert err.tier2_result is not None and err.tier2_result.check_snapshot.source == "UNVERIFIED"
    m = runner.compute_arm_metrics(_cfg(), [err, _outcome(2, "corr")])
    assert m.submittable_count == 0
    assert m.corr_blocked_ratio == 1.0  # the ERROR result is not in the denominator


@pytest.mark.parametrize("source", ["UNVERIFIED", "FALLBACK"])
def test_non_official_source_never_counts_even_with_submittable_state(
    tmp_path: Path, source: str
) -> None:
    runner = _runner(tmp_path)
    forced = _tamper_snapshot(_outcome(1, "submittable"), source=source)
    m = runner.compute_arm_metrics(_cfg(), [forced, _outcome(2, "corr")])
    assert m.submittable_count == 0
    assert m.corr_blocked_ratio == 1.0
    fb = _outcome(3, "fallback")
    m2 = runner.compute_arm_metrics(_cfg(), [fb, _outcome(4, "corr")])
    assert (m2.submittable_count, m2.corr_blocked_ratio) == (0, 1.0)


def test_cache_and_tier1_error_exclusions_with_blocked_numerator(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    outs = [
        _outcome(1, "corr"),
        _outcome(2, "corr", cache_hit=True, slots=0),
        _outcome(3, "corr", tier1_metrics={"error": "boom"}),
        _outcome(4, "submittable", cache_hit=True, slots=0),
        _outcome(5, "submittable", tier1_metrics={"error": "boom"}),
    ]
    m = runner.compute_arm_metrics(_cfg(), outs)
    assert m.corr_blocked_ratio == 1.0
    assert m.submittable_count == 0


# ------------------------------------------------------------------ M8: family attempts
def test_family_attempts_cover_repeats_failures_and_cache_hits(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    outs = _mixed() + [_outcome(9, "submittable", "fam_a", cache_hit=True, slots=0)]
    fam = runner.family_attempts(_cfg(sim_quota_budget=10), outs)
    assert fam["fam_a"] == {"simulations": 2, "cache_hits": 1, "eligible": 2, "corr_blocked": 0}
    assert fam["fam_c"] == {"simulations": 1, "cache_hits": 0, "eligible": 0, "corr_blocked": 1}
    assert fam["fam_d"]["simulations"] == 1 and fam["fam_d"]["eligible"] == 0
    assert sorted(fam) == [f"fam_{c}" for c in "abcdefg"]
    assert sum(v["simulations"] for v in fam.values()) == 8


def test_record_arm_metrics_stores_family_attempts(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg()
    outs = _mixed()
    m = runner.compute_arm_metrics(cfg, outs, cli_calls_used=12)
    fam = runner.family_attempts(cfg, outs)
    before = _events(ledger)
    first = runner.record_arm_metrics(cfg, m, family_attempts=fam)
    second = runner.record_arm_metrics(cfg, m, family_attempts=fam)
    rows = ledger.query_events(table="events", filters={"event_type": "W2_ARM_METRICS"})
    assert first == second and len(rows) == 1
    assert _events(ledger) == before + 1
    payload = json.loads(str(rows[0]["payload_json"]))
    assert payload["evidence_label"] == _LABEL
    assert payload["account_alias"] == cfg.account_alias
    assert payload["account_role"] == "research_consultant"
    assert payload["family_attempts"]["fam_a"]["simulations"] == 2
    assert payload["time_block_id"] == "TB1"


@pytest.mark.parametrize(
    "mutate, match",
    [
        (lambda f: f["fam_a"].update(simulations=5), "simulations do not sum"),
        (lambda f: f["fam_a"].update(eligible=0), "eligible do not sum"),
        (lambda f: f["fam_a"].update(simulations=-1), "non-negative ints"),
        (lambda f: f["fam_a"].update(simulations=True), "non-negative ints"),
        (lambda f: f["fam_a"].pop("cache_hits"), "unexpected fields"),
        (lambda f: f.update({" ": dict(f["fam_a"])}), "non-blank"),
    ],
)
def test_record_rejects_bad_family_attempts_without_side_effects(
    tmp_path: Path, mutate: Any, match: str
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    outs = _mixed()
    m = runner.compute_arm_metrics(_cfg(), outs, cli_calls_used=12)
    fam = {k: dict(v) for k, v in runner.family_attempts(_cfg(), outs).items()}
    mutate(fam)
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match=match):
        runner.record_arm_metrics(_cfg(), m, family_attempts=fam)
    assert _events(ledger) == before


def test_record_rejects_mismatched_arm(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    with pytest.raises(PolicyViolationError, match="arm_name"):
        runner.record_arm_metrics(
            _cfg("TREATMENT_1_SEEDING"), _metrics("CONTROL_W05"), family_attempts={}
        )
    assert ledger.query_events(table="events", filters={"event_type": "W2_ARM_METRICS"}) == []


# ------------------------------------------------------------------ report
def test_report_renders_table_label_and_na_reward(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    m = runner.compute_arm_metrics(_cfg(), _mixed(), cli_calls_used=12)
    t1 = runner.compute_arm_metrics(_cfg("TREATMENT_1_SEEDING"), _mixed(), cli_calls_used=12)
    out = tmp_path / "out" / "w2.md"
    text = render_w2_comparison_report(
        [m, t1],
        confounding_notes=_notes("CONTROL_W05", "TREATMENT_1_SEEDING") + ["수동 제출 전"],
        out_path=out,
    )
    assert out.read_text(encoding="utf-8") == text
    assert _LABEL in text
    assert "CONTROL_W05" in text and "TREATMENT_1_SEEDING" in text
    assert "0.3750" in text  # eligible/sim
    assert "0.2500" in text  # corr blocked ratio 1/4
    assert "N/A" in text
    assert "time_block_id" in text and "수동 제출" in text


def _row_cells(text: str, arm: str) -> list[str]:
    line = next(ln for ln in text.splitlines() if ln.startswith(f"| {arm} |"))
    return [c.strip() for c in line.strip("|").split("|")]


@pytest.mark.parametrize(
    "reward, calls, reward_cell, roi_cell",
    [
        (None, 12, "N/A", "N/A (실수령 전 ROI 주장 금지)"),
        (0.0, 12, "N/A", "N/A (실수령 전 ROI 주장 금지)"),
        (-5.0, 12, "N/A", "N/A (실수령 전 ROI 주장 금지)"),
        (24.0, 0, "24.00", "N/A (CLI call 0, 산출 불가)"),
        (24.0, 12, "24.00", "2.0000"),
    ],
)
def test_report_reward_and_roi_cells(
    tmp_path: Path, reward: float | None, calls: int, reward_cell: str, roi_cell: str
) -> None:
    runner = _runner(tmp_path)
    m = runner.compute_arm_metrics(
        _cfg(), _mixed(), realized_reward_usd=reward, cli_calls_used=calls
    )
    text = render_w2_comparison_report(
        [m], confounding_notes=_notes("CONTROL_W05"), out_path=tmp_path / "r.md"
    )
    cells = _row_cells(text, "CONTROL_W05")
    assert cells[-2] == reward_cell and cells[-1] == roi_cell


def test_report_separates_random_grammar_diag_section(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    control = runner.compute_arm_metrics(_cfg(), _mixed())
    diag = runner.compute_arm_metrics(
        _cfg("RANDOM_GRAMMAR_DIAG", sim_quota_budget=2),
        [_outcome(1, "submittable"), _outcome(2, "fail")],
    )
    text = render_w2_comparison_report(
        [control, diag],
        confounding_notes=_notes("CONTROL_W05", "RANDOM_GRAMMAR_DIAG"),
        out_path=tmp_path / "r.md",
    )
    main_part, _, diag_part = text.partition("## RANDOM_GRAMMAR_DIAG 진단")
    assert "| RANDOM_GRAMMAR_DIAG |" not in main_part
    assert "| RANDOM_GRAMMAR_DIAG |" in diag_part


def test_report_rejects_diag_only_duplicates_and_empty_without_writing(tmp_path: Path) -> None:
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


_INF = float("inf")
_NAN = float("nan")


@pytest.mark.parametrize(
    "over, field",
    [
        ({"sims_executed": -1}, "sims_executed"),
        ({"sims_executed": True}, "sims_executed"),
        ({"sims_executed": 8.5}, "sims_executed"),
        ({"submittable_count": -1}, "submittable_count"),
        ({"submittable_count": True}, "submittable_count"),
        ({"submittable_count": 1.5}, "submittable_count"),
        ({"distinct_families": -1}, "distinct_families"),
        ({"distinct_families": True}, "distinct_families"),
        ({"distinct_families": 1.5}, "distinct_families"),
        ({"cli_calls_used": -1}, "cli_calls_used"),
        ({"cli_calls_used": True}, "cli_calls_used"),
        ({"cli_calls_used": 12.5}, "cli_calls_used"),
        ({"eligible_per_sim": -0.1}, "eligible_per_sim"),
        ({"eligible_per_sim": _NAN}, "eligible_per_sim"),
        ({"eligible_per_sim": _INF}, "eligible_per_sim"),
        ({"eligible_per_sim": True}, "eligible_per_sim"),
        ({"eligible_per_sim": "0.375"}, "eligible_per_sim"),
        ({"eligible_per_cli_call": -0.1}, "eligible_per_cli_call"),
        ({"eligible_per_cli_call": _NAN}, "eligible_per_cli_call"),
        ({"eligible_per_cli_call": True}, "eligible_per_cli_call"),
        ({"corr_blocked_ratio": -0.1}, "corr_blocked_ratio"),
        ({"corr_blocked_ratio": 1.5}, "corr_blocked_ratio"),
        ({"corr_blocked_ratio": _NAN}, "corr_blocked_ratio"),
        ({"corr_blocked_ratio": True}, "corr_blocked_ratio"),
        ({"realized_reward_usd": _NAN}, "realized_reward_usd"),
        ({"realized_reward_usd": _INF}, "realized_reward_usd"),
        ({"realized_reward_usd": True}, "realized_reward_usd"),
        ({"realized_reward_usd": "24"}, "realized_reward_usd"),
        ({"realized_reward_usd": 24.0, "roi_reported": _INF}, "roi_reported"),
        ({"realized_reward_usd": 24.0, "roi_reported": _NAN}, "roi_reported"),
        ({"realized_reward_usd": 24.0, "roi_reported": True}, "roi_reported"),
        ({"realized_reward_usd": 24.0, "roi_reported": "2.0"}, "roi_reported"),
    ],
)
def test_report_and_ledger_reject_each_malformed_metric(
    tmp_path: Path, over: dict[str, Any], field: str
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    out = tmp_path / "r.md"
    bad = _metrics(**over)
    with pytest.raises(PolicyViolationError, match=f"malformed metrics.*{field}"):
        render_w2_comparison_report([bad], confounding_notes=_NOTES, out_path=out)
    assert not out.exists()
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match=f"malformed metrics.*{field}"):
        runner.record_arm_metrics(_cfg(), bad, family_attempts={})
    assert _events(ledger) == before


@pytest.mark.parametrize(
    "kind, update",
    [
        ("pending", {"checks": {}}),
        ("pending", {}),
        ("fail", {}),
        ("fail", {"checks": {"IS_SHARPE": "FAIL", "SELF_CORRELATION": "PENDING"}}),
    ],
)
def test_uncountable_official_evidence_keeps_slots_only(
    tmp_path: Path, kind: str, update: dict[str, Any]
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg()
    outcomes = [_outcome(1, "corr"), _tamper_snapshot(_outcome(2, kind, "suspect"), **update)]
    metrics = runner.compute_arm_metrics(cfg, outcomes)
    assert (metrics.sims_executed, metrics.submittable_count, metrics.corr_blocked_ratio) == (
        2,
        0,
        1.0,
    )
    breakdown = runner.family_attempts(cfg, outcomes)
    assert breakdown["suspect"] == {
        "simulations": 1,
        "cache_hits": 0,
        "eligible": 0,
        "corr_blocked": 0,
    }
    runner.record_arm_metrics(cfg, metrics, family_attempts=breakdown)
    (row,) = ledger.query_events(table="events", filters={"event_type": "W2_ARM_METRICS"})
    payload = json.loads(str(row["payload_json"]))
    assert payload["family_attempts"] == breakdown
    assert payload["corr_blocked_ratio"] == 1.0
    text = render_w2_comparison_report(
        [metrics], confounding_notes=_notes(cfg.arm_name), out_path=tmp_path / "r.md"
    )
    assert _row_cells(text, cfg.arm_name)[5] == "1.0000"


def test_noncorrelation_failure_cannot_support_corr_blocked(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    before = _events(ledger)
    corr = _outcome(1, "corr")
    outcome = _tamper_snapshot(
        corr, checks=_checks_with(corr, IS_SHARPE="FAIL", SELF_CORRELATION="PASS")
    )
    for tally in (runner.compute_arm_metrics, runner.family_attempts):
        with pytest.raises(PolicyViolationError, match="no failing official correlation check"):
            tally(_cfg(), [outcome])
    assert _events(ledger) == before


@pytest.mark.parametrize(
    "field, value",
    [
        ("account_alias", "rc_other"),
        ("region", "EUR"),
        ("universe", "TOP1000"),
        ("delay", 0),
        ("sim_quota_budget", 1),
        ("cli_call_budget", 1),
        ("time_block_id", "TB2"),
    ],
)
def test_record_rejects_relabeling_scored_arm(tmp_path: Path, field: str, value: Any) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg()
    outcomes = _mixed()
    metrics = runner.compute_arm_metrics(cfg, outcomes, cli_calls_used=12)
    family = runner.family_attempts(cfg, outcomes)
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match=field):
        runner.record_arm_metrics(
            dataclasses.replace(cfg, **{field: value}), metrics, family_attempts=family
        )
    assert _events(ledger) == before


def test_outputs_require_arm_bound_outcome_evidence(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg()
    bad = _metrics()
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match="arm-bound outcome evidence"):
        runner.record_arm_metrics(cfg, bad, family_attempts=runner.family_attempts(cfg, _mixed()))
    out = tmp_path / "report" / "r.md"
    with pytest.raises(PolicyViolationError, match="arm-bound outcome evidence"):
        render_w2_comparison_report([bad], confounding_notes=_notes(cfg.arm_name), out_path=out)
    assert _events(ledger) == before
    assert not out.parent.exists()


def test_outputs_reject_changed_scored_metrics(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg()
    scored = runner.compute_arm_metrics(cfg, _mixed())
    changed = dataclasses.replace(scored, corr_blocked_ratio=1.0)
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match="arm-bound outcome evidence"):
        runner.record_arm_metrics(
            cfg, changed, family_attempts=runner.family_attempts(cfg, _mixed())
        )
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="arm-bound outcome evidence"):
        render_w2_comparison_report([changed], confounding_notes=_notes(cfg.arm_name), out_path=out)
    assert not out.exists()
    assert _events(ledger) == before


def test_report_rejects_mismatched_account_and_block(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    control = runner.compute_arm_metrics(_cfg(), [_outcome(1, "submittable")])
    other = "another_consultant"
    candidate = _tamper_snapshot(_outcome(2, "submittable"), account=other)
    assert candidate.tier2_result is not None
    candidate = dataclasses.replace(
        candidate, tier2_result=dataclasses.replace(candidate.tier2_result, account_alias=other)
    )
    treatment_cfg = _cfg("TREATMENT_1_SEEDING", account_alias=other)
    treatment = runner.compute_arm_metrics(treatment_cfg, [candidate])
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="account_alias"):
        render_w2_comparison_report(
            [control, treatment],
            confounding_notes=_notes("CONTROL_W05", treatment_cfg.arm_name),
            out_path=out,
        )
    with pytest.raises(PolicyViolationError, match="time_block_id"):
        render_w2_comparison_report(
            [control], confounding_notes=_notes("CONTROL_W05", block="TB2"), out_path=out
        )
    assert not out.exists()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda f: (f["fam_a"].update(eligible=0), f["fam_d"].update(eligible=2)),
        lambda f: f["fam_e"].update(corr_blocked=99),
        lambda f: (f["fam_b"].update(eligible=0), f["fam_d"].update(eligible=1)),
    ],
)
def test_record_rejects_family_counts_inconsistent_with_outcomes(
    tmp_path: Path, mutate: Any
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg()
    outcomes = _mixed()
    metrics = runner.compute_arm_metrics(cfg, outcomes)
    breakdown = runner.family_attempts(cfg, outcomes)
    mutate(breakdown)
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match="family_attempts do not match scored outcomes"):
        runner.record_arm_metrics(cfg, metrics, family_attempts=breakdown)
    assert _events(ledger) == before


@pytest.mark.parametrize(
    "tail",
    ["time_block_id=TB2", "manual_submit_phase=AFTER_MANUAL_SUBMIT", "arm=TREATMENT_1_SEEDING"],
)
def test_report_rejects_repeated_structured_keys(tmp_path: Path, tail: str) -> None:
    cfg = _cfg()
    metrics = _runner(tmp_path).compute_arm_metrics(cfg, _mixed())
    (valid,) = _notes(cfg.arm_name)
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="repeated structured key"):
        render_w2_comparison_report(
            [metrics], confounding_notes=[f"{valid} ({tail})"], out_path=out
        )
    assert not out.exists()


def test_report_rejects_non_string_note(tmp_path: Path) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="must record time_block_id"):
        render_w2_comparison_report([_metrics()], confounding_notes=[None], out_path=out)  # type: ignore[list-item]
    assert not out.exists()


def test_outputs_reject_non_string_arm_name(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    metrics = _metrics(arm_name=[])
    before = _events(ledger)
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="arm_name"):
        render_w2_comparison_report([metrics], confounding_notes=_NOTES, out_path=out)
    with pytest.raises(PolicyViolationError, match="arm_name"):
        runner.record_arm_metrics(_cfg(), metrics, family_attempts={})
    assert not out.exists()
    assert _events(ledger) == before


def test_record_rejects_non_string_family_key(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg()
    outcomes = [_outcome(1, "submittable")]
    metrics = runner.compute_arm_metrics(cfg, outcomes)
    counts = runner.family_attempts(cfg, outcomes)["fam_a"]
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match="family_attempts key must be non-blank"):
        runner.record_arm_metrics(cfg, metrics, family_attempts={1: counts})  # type: ignore[dict-item]
    assert _events(ledger) == before


def test_non_passing_tier1_excludes_stale_tier2_evidence(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    stale = dataclasses.replace(
        _outcome(1, "submittable"), tier1_state=WQLifecycleState.CHECKS_FAIL
    )
    m = runner.compute_arm_metrics(_cfg(), [stale, _outcome(2, "corr")])
    assert (m.submittable_count, m.corr_blocked_ratio) == (0, 1.0)


def test_report_rejects_conflicting_structured_fragment(tmp_path: Path) -> None:
    cfg = _cfg()
    m = _runner(tmp_path).compute_arm_metrics(cfg, _mixed())
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="complete arm record"):
        render_w2_comparison_report(
            [m],
            confounding_notes=_notes(cfg.arm_name) + ["manual_submit_phase=AFTER_MANUAL_SUBMIT"],
            out_path=out,
        )
    assert not out.exists()


@pytest.mark.parametrize("family", [" ", 1])
def test_tally_rejects_invalid_candidate_family(tmp_path: Path, family: Any) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    outcome = _outcome(1, "submittable")
    bad = dataclasses.replace(
        outcome, candidate=dataclasses.replace(outcome.candidate, family=family)
    )
    before = _events(ledger)
    with pytest.raises(PolicyViolationError, match="family_attempts key must be non-blank"):
        runner.compute_arm_metrics(_cfg(), [bad])
    assert _events(ledger) == before


@pytest.mark.parametrize(
    "checks",
    [
        {"IS_SHARPE": "PASS", "SELF_CORRELATION": "FAIL"},
        {"IS_SHARPE": "FAIL", "PROD_CORRELATION": "FAIL"},
        {"IS_SHARPE": "PENDING", "SELF_CORRELATION": "FAIL"},
    ],
    ids=["corr_only_fail", "mixed_fail_with_corr", "incomplete_with_corr_fail"],
)
def test_checks_fail_with_failing_correlation_check_is_rejected(
    tmp_path: Path, checks: dict[str, str]
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    before = _events(ledger)
    disagreeing = _tamper_snapshot(_outcome(2, "fail"), checks=checks, required_checks=list(checks))
    for tally in (runner.compute_arm_metrics, runner.family_attempts):
        with pytest.raises(
            PolicyViolationError, match="CHECKS_FAIL.*failing official correlation check"
        ):
            tally(_cfg(), [_outcome(1, "submittable"), disagreeing])
    assert _events(ledger) == before


def test_checks_fail_without_any_failing_check_is_rejected(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    before = _events(ledger)
    all_pass = _tamper_snapshot(
        _outcome(2, "fail"),
        checks={"IS_SHARPE": "PASS", "SELF_CORRELATION": "PASS"},
        required_checks=["IS_SHARPE", "SELF_CORRELATION"],
    )
    for tally in (runner.compute_arm_metrics, runner.family_attempts):
        with pytest.raises(PolicyViolationError, match="CHECKS_FAIL.*no failing official check"):
            tally(_cfg(), [_outcome(1, "corr"), all_pass])
    assert _events(ledger) == before


def _judge_outcome(
    n: int,
    checks: list[dict[str, Any]],
    *,
    family: str = "fam_corr",
    self_corr: float = 0.1,
    prod_corr: float = 0.1,
) -> WQSimOutcome:
    tier2 = evaluate_tier2_submission_checks(
        f"a{n}",
        _RC,
        "research_consultant",
        {"checks": checks},
        self_corr=self_corr,
        prod_corr=prod_corr,
    )
    spec = WQCandidateSpec(
        expression=f"rank(ts_delta(close, {n}))",
        settings={"region": "USA", "delay": 1, "universe": "TOP3000"},
        genome=None,
        family=family,
        source_tag="w05_ga",
    )
    return WQSimOutcome(
        candidate=spec,
        tier1_account=_RC,
        tier1_alpha_id=f"a{n}",
        tier1_state=WQLifecycleState.METRIC_CHECKED,
        tier1_metrics=dict(_GOOD),
        tier2_result=tier2,
        cache_hit=False,
        sim_slots_consumed=1,
    )


def test_genuine_corr_blocked_with_pending_sibling_counts_in_ratio(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    blocked = _judge_outcome(
        2,
        [
            {"name": "LOW_SHARPE", "result": "PENDING"},
            {"name": "SELF_CORRELATION", "result": "FAIL"},
        ],
    )
    assert blocked.tier2_result is not None
    assert blocked.tier2_result.lifecycle_state is WQLifecycleState.CORR_BLOCKED
    outcomes = [_outcome(1, "submittable", "fam_a"), blocked]
    m = runner.compute_arm_metrics(_cfg(), outcomes)
    assert m.submittable_count == 1
    assert m.corr_blocked_ratio == pytest.approx(0.5)
    assert m.excluded_snapshots == {}
    fam = runner.family_attempts(_cfg(), outcomes)
    assert fam["fam_corr"]["corr_blocked"] == 1


@pytest.mark.parametrize(
    ("check_name", "corr_kwargs"),
    [
        ("SELF_CORRELATION", {"self_corr": 0.75}),
        ("PROD_CORRELATION", {"prod_corr": 0.72}),
    ],
    ids=["pending_self_high_endpoint", "pending_prod_high_endpoint"],
)
def test_genuine_corr_blocked_via_high_endpoint_while_pending_counts_in_ratio(
    tmp_path: Path, check_name: str, corr_kwargs: dict[str, float]
) -> None:
    runner = _runner(tmp_path)
    blocked = _judge_outcome(
        2,
        [{"name": check_name, "result": "PENDING"}],
        **corr_kwargs,
    )
    assert blocked.tier2_result is not None
    assert blocked.tier2_result.lifecycle_state is WQLifecycleState.CORR_BLOCKED
    outcomes = [_outcome(1, "submittable", "fam_a"), blocked]
    m = runner.compute_arm_metrics(_cfg(), outcomes)
    assert m.submittable_count == 1
    assert m.corr_blocked_ratio == pytest.approx(0.5)
    assert m.excluded_snapshots == {}
    fam = runner.family_attempts(_cfg(), outcomes)
    assert fam["fam_corr"]["corr_blocked"] == 1


def test_excluded_snapshots_are_reported_per_reason_in_metrics_ledger_and_report(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg(sim_quota_budget=15)
    submit_only = _judge_outcome(
        12,
        [
            {
                "name": "REGULAR_SUBMISSION",
                "result": "UNVERIFIABLE_WITHOUT_SUBMIT",
                "submit_only": True,
            }
        ],
        family="fam_k",
    )
    assert submit_only.tier2_result is not None
    assert submit_only.tier2_result.lifecycle_state is WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT
    no_tier2 = dataclasses.replace(_outcome(13, "submittable", "fam_l"), tier2_result=None)
    outcomes = [
        *_mixed(),
        _outcome(9, "submittable", "fam_h", cache_hit=True, slots=0),
        _outcome(10, "submittable", "fam_i", tier1_metrics={"error": "boom"}),
        _outcome(11, "error", "fam_j"),
        submit_only,
        no_tier2,
    ]
    m = runner.compute_arm_metrics(cfg, outcomes, cli_calls_used=12)
    assert m.excluded_snapshots == {
        "CACHE_HIT": 1,
        "CHECKS_FAIL": 1,
        "CHECKS_PENDING": 1,
        "FALLBACK_SOURCE": 1,
        "NO_TIER2_RESULT": 1,
        "TIER1_ERROR": 1,
        "TIER1_NOT_METRIC_CHECKED": 1,
        "UNVERIFIABLE_WITHOUT_SUBMIT": 1,
        "UNVERIFIED_SOURCE": 1,
    }
    assert m.submittable_count + 1 + sum(m.excluded_snapshots.values()) == len(outcomes)
    fam = runner.family_attempts(cfg, outcomes)
    runner.record_arm_metrics(cfg, m, family_attempts=fam)
    (row,) = ledger.query_events(table="events", filters={"event_type": "W2_ARM_METRICS"})
    payload = json.loads(str(row["payload_json"]))
    assert payload["excluded_snapshots"] == m.excluded_snapshots
    report = render_w2_comparison_report(
        [m], confounding_notes=_notes(cfg.arm_name), out_path=tmp_path / "r.md"
    )
    for reason, count in m.excluded_snapshots.items():
        assert f"{reason}={count}" in report


@pytest.mark.parametrize(
    "bad_excluded",
    [{"CHECKS_FAIL": -1}, {"CHECKS_FAIL": True}, {" ": 1}, ["CHECKS_FAIL"]],
    ids=["negative", "bool", "blank_key", "not_mapping"],
)
def test_malformed_excluded_snapshots_rejected_by_report_and_ledger(
    tmp_path: Path, bad_excluded: Any
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    bad = _metrics(excluded_snapshots=bad_excluded)
    out = tmp_path / "r.md"
    with pytest.raises(PolicyViolationError, match="excluded_snapshots"):
        render_w2_comparison_report([bad], confounding_notes=_notes("CONTROL_W05"), out_path=out)
    assert not out.exists()
    with pytest.raises(PolicyViolationError, match="excluded_snapshots"):
        runner.record_arm_metrics(_cfg(), bad, family_attempts={})


def _real_judge_outcome(
    n: int,
    checks: list[dict[str, Any]],
    *,
    family: str = "fam_corr",
    self_corr: float = 0.1,
    prod_corr: float = 0.1,
) -> WQSimOutcome:
    tier2 = evaluate_real_tier2(
        f"a{n}",
        _RC,
        "research_consultant",
        {"checks": checks},
        requested={"region": "USA", "delay": 1, "universe": "TOP3000"},
        self_corr=self_corr,
        prod_corr=prod_corr,
    )
    spec = WQCandidateSpec(
        expression=f"rank(ts_delta(close, {n}))",
        settings={"region": "USA", "delay": 1, "universe": "TOP3000"},
        genome=None,
        family=family,
        source_tag="w05_ga",
    )
    return WQSimOutcome(
        candidate=spec,
        tier1_account=_RC,
        tier1_alpha_id=f"a{n}",
        tier1_state=WQLifecycleState.METRIC_CHECKED,
        tier1_metrics=dict(_GOOD),
        tier2_result=tier2,
        cache_hit=False,
        sim_slots_consumed=1,
    )


@pytest.mark.parametrize(
    ("checks", "corr_kwargs"),
    [
        (
            [{"name": "SELF_CORRELATION", "result": "FAIL"}],
            {},
        ),
        (
            [
                {"name": "LOW_2Y_SHARPE", "result": "WARNING"},
                {"name": "SELF_CORRELATION", "result": "FAIL"},
            ],
            {},
        ),
        (
            [
                {
                    "name": "REGULAR_SUBMISSION",
                    "result": "UNVERIFIABLE_WITHOUT_SUBMIT",
                    "submit_only": True,
                },
                {"name": "SELF_CORRELATION", "result": "FAIL"},
            ],
            {},
        ),
        (
            [{"name": "PROD_CORRELATION", "result": "PENDING"}],
            {"prod_corr": 0.85},
        ),
        (
            [
                {"name": "LOW_2Y_SHARPE", "result": "WARNING"},
                {"name": "PROD_CORRELATION", "result": "PENDING"},
            ],
            {"prod_corr": 0.85},
        ),
        (
            [{"name": "SECTOR_CORRELATION", "result": "CORR_TOO_HIGH"}],
            {},
        ),
    ],
    ids=[
        "missing_required_with_self_fail",
        "warning_sibling_with_self_fail",
        "submit_only_sibling_with_self_fail",
        "missing_required_with_pending_high_prod",
        "warning_sibling_with_pending_high_prod",
        "custom_corr_name_with_corr_too_high",
    ],
)
def test_genuine_judge_corr_blocked_cases_count_in_ratio(
    tmp_path: Path, checks: list[dict[str, Any]], corr_kwargs: dict[str, float]
) -> None:
    runner = _runner(tmp_path)
    blocked = _real_judge_outcome(2, checks, **corr_kwargs)
    assert blocked.tier2_result is not None
    assert blocked.tier2_result.lifecycle_state is WQLifecycleState.CORR_BLOCKED
    outcomes = [_outcome(1, "submittable", "fam_a"), blocked]
    m = runner.compute_arm_metrics(_cfg(), outcomes)
    assert m.submittable_count == 1
    assert m.corr_blocked_ratio == pytest.approx(0.5)
    assert m.excluded_snapshots == {}
    fam = runner.family_attempts(_cfg(), outcomes)
    assert fam["fam_corr"]["corr_blocked"] == 1


def test_checks_fail_with_pending_sibling_reports_checks_fail_not_incomplete(
    tmp_path: Path,
) -> None:
    runner = _runner(tmp_path)
    failed = _real_judge_outcome(
        2,
        [
            {"name": "LOW_SHARPE", "result": "FAIL"},
            {"name": "SELF_CORRELATION", "result": "PENDING"},
        ],
    )
    assert failed.tier2_result is not None
    assert failed.tier2_result.lifecycle_state is WQLifecycleState.CHECKS_FAIL
    m = runner.compute_arm_metrics(_cfg(), [_outcome(1, "submittable", "fam_a"), failed])
    assert m.submittable_count == 1
    assert m.corr_blocked_ratio == 0.0
    assert m.excluded_snapshots == {"CHECKS_FAIL": 1}


@pytest.mark.parametrize(
    ("kind", "update"),
    [
        ("corr", {"checks": {}}),
        ("corr", {"checks": {"IS_SHARPE": "PASS", "SELF_CORRELATION": "PENDING"}}),
        ("corr", {"checks": {"IS_SHARPE": "PASS", "SELF_CORRELATION": "ERROR"}}),
        ("corr", {"checks": {"IS_SHARPE": "PASS", "SELF_CORRELATION": "UNVERIFIED"}}),
        ("corr", {"checks": {"IS_SHARPE": "FAIL", "SELF_CORRELATION": "ERROR"}}),
        ("fail", {"checks": {}}),
        ("fail", {"checks": {"IS_SHARPE": "FAIL", "SELF_CORRELATION": "ERROR"}}),
    ],
    ids=[
        "corr_empty_checks",
        "corr_pending_low_endpoint",
        "corr_error_status",
        "corr_unverified_status",
        "corr_fail_with_error",
        "fail_empty_checks",
        "fail_with_error",
    ],
)
def test_self_contradictory_snapshots_raise_policy_violation(
    tmp_path: Path, kind: str, update: dict[str, Any]
) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    before = _events(ledger)
    bad = _tamper_snapshot(_outcome(2, kind, "suspect"), **update)
    for tally in (runner.compute_arm_metrics, runner.family_attempts):
        with pytest.raises(PolicyViolationError):
            tally(_cfg(), [_outcome(1, "submittable"), bad])
    assert _events(ledger) == before


def test_checks_fail_with_custom_corr_too_high_is_rejected(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    corr_high = _real_judge_outcome(2, [{"name": "SECTOR_CORRELATION", "result": "CORR_TOO_HIGH"}])
    assert corr_high.tier2_result is not None
    tampered_snap = corr_high.tier2_result.check_snapshot.model_copy(
        update={"status": WQLifecycleState.CHECKS_FAIL}
    )
    tampered = dataclasses.replace(
        corr_high,
        tier2_result=dataclasses.replace(
            corr_high.tier2_result,
            lifecycle_state=WQLifecycleState.CHECKS_FAIL,
            check_snapshot=tampered_snap,
        ),
    )
    with pytest.raises(PolicyViolationError, match="failing official correlation check"):
        runner.compute_arm_metrics(_cfg(), [_outcome(1, "submittable"), tampered])


def test_corr_blocked_with_noncorr_fail_and_pending_high_corr_is_rejected(
    tmp_path: Path,
) -> None:
    runner = _runner(tmp_path)
    # Judge returns CHECKS_FAIL when a non-correlation check is FAIL, even if corr endpoint is high.
    failed = _real_judge_outcome(
        2,
        [
            {"name": "LOW_SHARPE", "result": "FAIL"},
            {"name": "SELF_CORRELATION", "result": "PENDING"},
        ],
        self_corr=0.85,
    )
    assert failed.tier2_result is not None
    assert failed.tier2_result.lifecycle_state is WQLifecycleState.CHECKS_FAIL
    tampered_snap = failed.tier2_result.check_snapshot.model_copy(
        update={"status": WQLifecycleState.CORR_BLOCKED}
    )
    tampered = dataclasses.replace(
        failed,
        tier2_result=dataclasses.replace(
            failed.tier2_result,
            lifecycle_state=WQLifecycleState.CORR_BLOCKED,
            check_snapshot=tampered_snap,
        ),
    )
    with pytest.raises(PolicyViolationError):
        runner.compute_arm_metrics(_cfg(), [_outcome(1, "submittable"), tampered])


def test_record_arm_metrics_bumps_policy_version_to_v2(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    runner = W2BenchmarkRunner(ledger)
    cfg = _cfg()
    outcomes = _mixed()
    m = runner.compute_arm_metrics(cfg, outcomes, cli_calls_used=12)
    runner.record_arm_metrics(cfg, m, family_attempts=runner.family_attempts(cfg, outcomes))
    (row,) = ledger.query_events(table="events", filters={"event_type": "W2_ARM_METRICS"})
    assert row["policy_version"] == "wq-w2-v2"


def test_judge_full_matrix_matches_w2_classification(tmp_path: Path) -> None:
    from itertools import product

    from silos.worldquant.judge import load_required_checks

    policy = load_required_checks("USA", 1)
    assert policy is not None
    base_checks = [
        {"name": name, "result": "PASS"}
        for name in [*policy.required, "LOW_2Y_SHARPE"]
        if name not in {"LOW_SHARPE", "SELF_CORRELATION", "PROD_CORRELATION"}
    ]
    results = ("PASS", "FAIL", "PENDING", "WARNING", "UNVERIFIED", "ERROR", None)
    endpoints = ((0.1, 0.1), (0.85, 0.1), (0.1, 0.85), (0.85, 0.85))
    runner = _runner(tmp_path)
    cfg = _cfg(sim_quota_budget=2000)

    outcomes: list[WQSimOutcome] = []
    judge_counts: dict[WQLifecycleState, int] = {}
    for idx, (ls, sc, pc, (sv, pv)) in enumerate(
        product(results, results, results, endpoints), start=1
    ):
        checks = list(base_checks)
        for name, res in (
            ("LOW_SHARPE", ls),
            ("SELF_CORRELATION", sc),
            ("PROD_CORRELATION", pc),
        ):
            if res is not None:
                checks.append({"name": name, "result": res})
        outcome = _real_judge_outcome(idx, checks, self_corr=sv, prod_corr=pv)
        assert outcome.tier2_result is not None
        st = outcome.tier2_result.lifecycle_state
        judge_counts[st] = judge_counts.get(st, 0) + 1
        outcomes.append(outcome)

    assert len(outcomes) == 1372
    m = runner.compute_arm_metrics(cfg, outcomes)
    assert m.submittable_count == judge_counts[WQLifecycleState.SUBMITTABLE] == 1
    expected_corr = judge_counts[WQLifecycleState.CORR_BLOCKED]
    assert expected_corr > 0
    assert m.corr_blocked_ratio == pytest.approx(expected_corr / (1 + expected_corr))
    assert m.excluded_snapshots.get("CHECKS_FAIL") == judge_counts[WQLifecycleState.CHECKS_FAIL]
    assert "INCOMPLETE_CHECKS" not in m.excluded_snapshots
    assert 1 + expected_corr + sum(m.excluded_snapshots.values()) == len(outcomes)
