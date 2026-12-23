"""Freeze metric contract, required-check gating and evidence grade H/P (W1-FREEZE-BRIDGE)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from core.contracts import (
    EvidenceStatus,
    ExecutionStatus,
    OwnLifecycleState,
    VerdictDecision,
    canonical_json_hash,
)
from core.schemas import ResearchMandate
from evaluation.candidate_report import (
    _OOS,
    GRADE_PREFIX,
    HISTORICAL_BANNER,
    SchemaValidationError,
    _Header,
    _performance_metric,
    check_rendering,
)
from evaluation.freeze import FreezeApprovalError, _require_is_metrics
from evaluation.freeze_trust import (
    EVIDENCE_GRADES,
    effective_disposition,
    evidence_grade,
    finite_number,
)
from evaluation.own_judge import CHECK_STATUSES, lifecycle_after_verdict
from evaluation.statistics.mvs import run_mvs_bundle
from evaluation.statistics.nav_accounting import NAVMetrics
from research.hypothesis import load_mandate_policy
from tests.unit.test_freeze_and_report import METRICS, make_case
from tests.unit.test_triage_and_own_judge import (
    FACTSHEET_PATH,
    MANDATE_PATH,
    _cost,
    _evaluate,
    _mvs,
    _nav,
    make_card,
)


@pytest.fixture
def factsheet() -> dict[str, Any]:
    return dict(yaml.safe_load(FACTSHEET_PATH.read_text(encoding="utf-8")))


@pytest.fixture
def mandate() -> ResearchMandate:
    return load_mandate_policy(MANDATE_PATH).mandate


@pytest.fixture
def strong_nav() -> NAVMetrics:
    # Same seed and window as the Own Judge suite's passing Stage 3 NAV.
    nav = _nav(np.random.default_rng(7).normal(0.003, 0.01, 730), "2022-01-01", "2023-12-31")
    assert not nav.short_sample_warning
    return nav


# Exactly what OwnStage0To3Judge records for a Stage 3 NAV (plus report-only extras).
OWN_JUDGE_METRICS = {
    key: value for key, value in METRICS.items() if key not in ("calmar", "sharpe")
} | {
    "net_calmar": 1.8,
    "net_sharpe": 1.3,
    "es_95": -0.031,
    "max_recovery_bars": 42,
}


# ============================================================================ 1. freeze metrics
@pytest.mark.parametrize(
    "metrics",
    [
        {"max_drawdown": -0.12, "net_calmar": 1.8, "net_sharpe": 1.3},
        {"max_drawdown": -0.12, "calmar": 1.8, "sharpe": 1.3},
        {"max_drawdown": -0.12, "net_calmar": 1.8, "sharpe": 1.3},
        {"max_drawdown": -0.12, "calmar": 1.8, "net_calmar": 1.8, "sharpe": 1, "net_sharpe": 1.0},
    ],
    ids=["own-judge", "legacy", "mixed", "matching-dual"],
)
def test_is_metrics_accept_canonical_legacy_and_matching_dual(metrics: dict[str, Any]) -> None:
    _require_is_metrics(metrics)


@pytest.mark.parametrize(
    "metrics",
    [
        {"net_calmar": 1.8, "net_sharpe": 1.3},
        {"max_drawdown": None, "net_calmar": 1.8, "net_sharpe": 1.3},
        {"max_drawdown": float("nan"), "net_calmar": 1.8, "net_sharpe": 1.3},
        {"max_drawdown": True, "net_calmar": 1.8, "net_sharpe": 1.3},
        {"max_drawdown": -0.12, "net_sharpe": 1.3},
        {"max_drawdown": -0.12, "net_calmar": 1.8},
        {"max_drawdown": -0.12, "net_calmar": None, "net_sharpe": 1.3},
        {"max_drawdown": -0.12, "net_calmar": float("inf"), "net_sharpe": 1.3},
        {"max_drawdown": -0.12, "net_calmar": "1.8", "net_sharpe": 1.3},
        {"max_drawdown": -0.12, "calmar": 1.8, "net_calmar": None, "net_sharpe": 1.3},
        {"max_drawdown": -0.12, "calmar": 1.8, "net_calmar": float("nan"), "net_sharpe": 1.3},
        {"max_drawdown": -0.12, "calmar": 1.8, "net_calmar": 1.9, "net_sharpe": 1.3},
        {"max_drawdown": -0.12, "net_calmar": 1.8, "sharpe": 1.3, "net_sharpe": 1.3 + 1e-9},
    ],
    ids=[
        "no-drawdown",
        "none-drawdown",
        "nan-drawdown",
        "bool-drawdown",
        "no-calmar",
        "no-sharpe",
        "none-calmar",
        "inf-calmar",
        "string-calmar",
        "dual-none",
        "dual-nan",
        "conflicting-calmar",
        "conflicting-sharpe",
    ],
)
def test_is_metrics_reject_missing_nonfinite_or_conflicting(metrics: dict[str, Any]) -> None:
    with pytest.raises(FreezeApprovalError) as exc:
        _require_is_metrics(metrics)
    assert exc.value.code == "F_IS_METRICS"


def test_freeze_request_accepts_own_judge_metrics_and_digests_stored_dict(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"metrics": OWN_JUDGE_METRICS})
    evidence = case.request()["is_evidence"]
    assert evidence["metrics_digest"] == canonical_json_hash(OWN_JUDGE_METRICS)


def test_freeze_request_rejects_conflicting_dual_metrics(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"metrics": {**METRICS, "net_sharpe": 9.9}})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_IS_METRICS"
    assert case.state() == before


HUGE = 10**400  # a valid JSON integer that no float can hold


def test_finite_number_rejects_oversized_int() -> None:
    assert finite_number(10**300) is True
    assert finite_number(HUGE) is False
    assert finite_number(-HUGE) is False


@pytest.mark.parametrize("key", ["max_drawdown", "net_calmar", "net_sharpe"])
def test_is_metrics_reject_oversized_int(key: str) -> None:
    metrics = {"max_drawdown": -0.12, "net_calmar": 1.8, "net_sharpe": 1.3, key: HUGE}
    with pytest.raises(FreezeApprovalError) as exc:
        _require_is_metrics(metrics)
    assert exc.value.code == "F_IS_METRICS"


def test_is_metrics_reject_oversized_dual_int() -> None:
    metrics = {"max_drawdown": -0.12, "calmar": HUGE, "net_calmar": HUGE, "net_sharpe": 1.3}
    with pytest.raises(FreezeApprovalError) as exc:
        _require_is_metrics(metrics)
    assert exc.value.code == "F_IS_METRICS"


def test_freeze_request_rejects_oversized_int_metric(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"metrics": {**OWN_JUDGE_METRICS, "net_sharpe": HUGE}})
    before = case.state()
    with pytest.raises(FreezeApprovalError) as exc:
        case.request()
    assert exc.value.code == "F_IS_METRICS"
    assert case.state() == before


# ============================================================================ 2. evidence grade
def test_evidence_grade_maps_usable_classes() -> None:
    assert evidence_grade("HISTORICAL_PASS") == "H"
    assert evidence_grade("INDEPENDENT_OOS") == "P"
    assert EVIDENCE_GRADES == {"HISTORICAL_PASS": "H", "INDEPENDENT_OOS": "P"}


@pytest.mark.parametrize("klass", ["NOT_EVALUATED", "UNKNOWN", "", "historical_pass", None])
def test_evidence_grade_rejects_unusable_classes(klass: Any) -> None:
    with pytest.raises(ValueError):
        evidence_grade(klass)


@pytest.mark.parametrize("klass", ["HISTORICAL_PASS", "INDEPENDENT_OOS"])
def test_grade_leaves_ud03_disposition_unchanged(klass: str) -> None:
    assert effective_disposition(
        execution_status="VALID",
        evidence_class=klass,
        decision="ADVANCE",
        evidence_status="SUPPORTED_IN_SCOPE",
        reason_codes=[],
    ) == (OwnLifecycleState.LIVE_PILOT_READY, None)


def test_report_models_reject_grade_class_mismatch() -> None:
    header = {"title": "Candidate Report", "evidence_class": "HISTORICAL_PASS", "warning": None}
    assert _Header.model_validate({**header, "evidence_grade": "H"}).evidence_grade == "H"
    with pytest.raises(ValueError):
        _Header.model_validate({**header, "evidence_grade": "P"})
    oos = {
        "effective_disposition": "LIVE_PILOT_READY",
        "evidence_status": "SUPPORTED_IN_SCOPE",
        "evidence_class": "INDEPENDENT_OOS",
        "released_projection": {},
    }
    assert _OOS.model_validate({**oos, "evidence_grade": "P"}).evidence_grade == "P"
    for grade in ("H", "X"):
        with pytest.raises(ValueError):
            _OOS.model_validate({**oos, "evidence_grade": grade})


# ============================================================================ 3. candidate report
def test_performance_metric_resolves_aliases() -> None:
    assert _performance_metric({"net_sharpe": 1.3}, {}, "sharpe", ("net_sharpe",)) == 1.3
    assert _performance_metric({"sharpe": 1.3}, {}, "sharpe", ("net_sharpe",)) == 1.3
    assert _performance_metric({}, {"es_95": -0.03}, "expected_shortfall", ("es_95",)) == -0.03
    assert _performance_metric({"net_sharpe": None}, {}, "sharpe", ("net_sharpe",)) == "UNKNOWN"
    both = {"sharpe": 1.3, "net_sharpe": 1.3}
    assert _performance_metric(both, {}, "sharpe", ("net_sharpe",)) == 1.3


@pytest.mark.parametrize("other", [1.4, float("nan"), "1.3", True])
def test_performance_metric_rejects_conflicting_aliases(other: Any) -> None:
    with pytest.raises(ValueError, match="sharpe"):
        _performance_metric({"sharpe": 1.3, "net_sharpe": other}, {}, "sharpe", ("net_sharpe",))


@pytest.mark.parametrize(
    ("record", "name", "aliases"),
    [
        ({"expected_shortfall": None, "es_95": -0.05}, "expected_shortfall", ("es_95",)),
        ({"expected_shortfall": -0.05, "es_95": None}, "expected_shortfall", ("es_95",)),
        (
            {"recovery_period": None, "max_recovery_bars": 5},
            "recovery_period",
            ("max_recovery_bars",),
        ),
        ({"sharpe": None, "net_sharpe": 1.3}, "sharpe", ("net_sharpe",)),
    ],
)
def test_performance_metric_rejects_explicit_none_beside_number(
    record: dict[str, Any], name: str, aliases: tuple[str, ...]
) -> None:
    with pytest.raises(ValueError, match=name):
        _performance_metric(record, {}, name, aliases)
    # The same disagreement split across metrics and uncertainty.
    first, second = list(record.items())
    with pytest.raises(ValueError, match=name):
        _performance_metric(dict([first]), dict([second]), name, aliases)


@pytest.mark.parametrize(
    "record",
    [
        {},
        {"expected_shortfall": None},
        {"es_95": None},
        {"expected_shortfall": None, "es_95": None},
    ],
    ids=["both-absent", "report-name-none", "alias-none", "both-none"],
)
def test_performance_metric_unknown_without_a_recorded_number(record: dict[str, Any]) -> None:
    assert _performance_metric(record, {}, "expected_shortfall", ("es_95",)) == "UNKNOWN"


@pytest.mark.parametrize(
    "record",
    [
        {"es_95": HUGE},
        {"expected_shortfall": HUGE, "es_95": HUGE},
        {"expected_shortfall": -0.05, "es_95": HUGE},
    ],
    ids=["alias-only", "both", "one"],
)
def test_performance_metric_rejects_oversized_int(record: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="expected_shortfall"):
        _performance_metric(record, {}, "expected_shortfall", ("es_95",))


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"expected_shortfall": None}, "expected_shortfall"),
        ({"recovery_period": None}, "recovery_period"),
        ({"es_95": HUGE}, "expected_shortfall"),
        ({"es_95": HUGE, "expected_shortfall": HUGE}, "expected_shortfall"),
    ],
    ids=["none-vs-es95", "none-vs-recovery-bars", "oversized-alias", "oversized-dual"],
)
def test_report_rejects_unusable_alias_values(
    tmp_path: Path, changes: dict[str, Any], field: str
) -> None:
    case = make_case(tmp_path, stage3={"metrics": {**OWN_JUDGE_METRICS, **changes}})
    bundle = case.ready()
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_SCHEMA"
    assert exc.value.field == field
    assert case.state() == before


def test_report_maps_own_judge_metrics_and_renders_grade(tmp_path: Path) -> None:
    case = make_case(tmp_path, stage3={"metrics": OWN_JUDGE_METRICS})
    path = case.report(case.ready())
    data = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    assert data["sections"]["performance_index_metrics"] == {
        "max_drawdown": -0.12,
        "calmar": 1.8,
        "sharpe": 1.3,
        "expected_shortfall": -0.031,
        "recovery_period": 42,
    }
    assert data["header"]["evidence_grade"] == "H"
    oos = data["sections"]["is_and_oos_results_with_evidence_class"]["oos"]
    assert (oos["evidence_class"], oos["evidence_grade"]) == ("HISTORICAL_PASS", "H")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[:3] == [
        "# Candidate Report",
        "Evidence class: HISTORICAL_PASS",
        "HISTORICAL_PASS (NOT INDEPENDENT_OOS)",
    ]
    assert [line for line in lines if line.startswith(GRADE_PREFIX)] == ["Evidence grade: H"]


def test_report_rejects_conflicting_alias_metrics(tmp_path: Path) -> None:
    metrics = {**OWN_JUDGE_METRICS, "expected_shortfall": -0.5}
    case = make_case(tmp_path, stage3={"metrics": metrics})
    bundle = case.ready()
    before = case.state()
    with pytest.raises(SchemaValidationError) as exc:
        case.report(bundle)
    assert exc.value.code == "R_SCHEMA"
    assert exc.value.field == "expected_shortfall"
    assert case.state() == before


def test_rendering_requires_one_matching_grade_line(tmp_path: Path) -> None:
    case = make_case(tmp_path)
    markdown = case.report(case.ready()).read_text(encoding="utf-8")
    check_rendering(markdown, "HISTORICAL_PASS")
    for tampered in (
        markdown.replace("Evidence grade: H", "Evidence grade: P"),
        markdown.replace("Evidence grade: H\n", ""),
        markdown + "\nEvidence grade: H\n",
    ):
        with pytest.raises(SchemaValidationError) as exc:
            check_rendering(tampered, "HISTORICAL_PASS")
        assert exc.value.code == "R_RENDER"
    with pytest.raises(SchemaValidationError) as exc:
        check_rendering(markdown, "NOT_EVALUATED")
    assert exc.value.code == "R_RENDER"


def test_rendering_rejects_misplaced_grade_line(tmp_path: Path) -> None:
    case = make_case(tmp_path)
    markdown = case.report(case.ready()).read_text(encoding="utf-8")
    assert markdown.splitlines()[3:5] == ["", "Evidence grade: H"]
    without = markdown.replace("Evidence grade: H\n", "", 1)
    fence = "## known_limitations\n\n```json\n"
    assert without.count(fence) == 1
    for misplaced in (
        # Only inside a section's fenced code block.
        without.replace(fence, fence + "Evidence grade: H\n"),
        # As a plain body line under a section heading.
        without.replace("## known_limitations\n", "## known_limitations\nEvidence grade: H\n"),
        # At the very end of the document.
        without + "Evidence grade: H\n",
        # Inside the header, before the blank line that closes it.
        without.replace(HISTORICAL_BANNER + "\n", HISTORICAL_BANNER + "\nEvidence grade: H\n"),
    ):
        with pytest.raises(SchemaValidationError) as exc:
            check_rendering(misplaced, "HISTORICAL_PASS")
        assert exc.value.code == "R_RENDER"
    # Correct position plus a second copy hidden in a fenced block is still rejected.
    with pytest.raises(SchemaValidationError) as exc:
        check_rendering(markdown.replace(fence, fence + "Evidence grade: H\n"), "HISTORICAL_PASS")
    assert exc.value.code == "R_RENDER"


# ============================================================================ 4. own judge gating
def _judge(
    factsheet: dict[str, Any],
    mandate: ResearchMandate,
    nav: NAVMetrics,
    *,
    stage: int = 3,
    **extra: Any,
) -> Any:
    card = make_card("gated")
    cost = _cost(factsheet, 0.002, 0.1)
    return _evaluate(
        card, mandate, stage=stage, cost=cost, nav=nav, mvs=_mvs(stage, cost, nav, **extra)
    )


def test_absent_required_checks_keeps_legacy_verdict(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics
) -> None:
    card = make_card("gated")
    cost = _cost(factsheet, 0.002, 0.1)
    absent_mvs = _mvs(3, cost, strong_nav)
    absent_mvs.pop("required_checks", None)
    legacy = _evaluate(card, mandate, stage=3, cost=cost, nav=strong_nav, mvs=absent_mvs)
    explicit_none = _judge(factsheet, mandate, strong_nav, required_checks=None)
    default_bundle = _judge(factsheet, mandate, strong_nav)
    assert (legacy.execution_status, legacy.evidence_status, legacy.decision) == (
        ExecutionStatus.VALID,
        EvidenceStatus.SUPPORTED_IN_SCOPE,
        VerdictDecision.ADVANCE,
    )
    assert legacy.failure_tags == []
    assert "required_checks" not in legacy.uncertainty
    assert explicit_none.verdict_id == legacy.verdict_id
    assert (
        default_bundle.execution_status,
        default_bundle.evidence_status,
        default_bundle.decision,
    ) == (
        ExecutionStatus.VALID,
        EvidenceStatus.SUPPORTED_IN_SCOPE,
        VerdictDecision.ADVANCE,
    )
    assert default_bundle.failure_tags == []
    assert set(default_bundle.uncertainty["required_checks"].values()) == {"NOT_APPLICABLE"}
    assert legacy.metrics["es_95"] == strong_nav.es_95
    assert legacy.metrics["max_recovery_bars"] == strong_nav.max_recovery_bars


def test_mvs_triggered_unrun_check_blocks_own_judge_advance(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics
) -> None:
    card = make_card("gated")
    cost = _cost(factsheet, 0.002, 0.1)
    mvs = run_mvs_bundle(
        stage=3,
        pit_clock_verified=True,
        next_bar_execution_verified=True,
        cost_result=cost,
        nav_metrics=strong_nav,
        factsheet=factsheet,
        folds=[(date(2022, 1, 1), date(2022, 12, 31)), (date(2023, 1, 1), date(2023, 12, 31))],
        overlapping_horizon=True,
    )
    mvs["nav_cost_model"] = cost.method
    assert mvs["required_checks"]["hac"] == "REQUIRED"
    verdict = _evaluate(card, mandate, stage=3, cost=cost, nav=strong_nav, mvs=mvs)
    assert (verdict.execution_status, verdict.evidence_status, verdict.decision) == (
        ExecutionStatus.VALID,
        EvidenceStatus.INCONCLUSIVE,
        VerdictDecision.REJECT,
    )
    assert "REQUIRED_CHECK_NOT_PASSED" in verdict.failure_tags
    assert "CHECK_HAC_REQUIRED" in verdict.failure_tags


def test_own_judge_metrics_satisfy_freeze_contract(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics
) -> None:
    _require_is_metrics(_judge(factsheet, mandate, strong_nav).metrics)


@pytest.mark.parametrize("status", ["NOT_APPLICABLE", "PASS"])
def test_passing_required_checks_advance(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics, status: str
) -> None:
    checks = {"walk_forward": status, "placebo": "PASS"}
    verdict = _judge(factsheet, mandate, strong_nav, required_checks=checks)
    assert (verdict.execution_status, verdict.evidence_status, verdict.decision) == (
        ExecutionStatus.VALID,
        EvidenceStatus.SUPPORTED_IN_SCOPE,
        VerdictDecision.ADVANCE,
    )
    assert verdict.uncertainty["required_checks"] == {"placebo": "PASS", "walk_forward": status}
    assert lifecycle_after_verdict(verdict, stage=3) is OwnLifecycleState.IS_EVALUATED


@pytest.mark.parametrize("status", ["REQUIRED", "RUNNING", "FAIL", "INCONCLUSIVE"])
def test_unpassed_required_check_blocks_stage3_advance(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics, status: str
) -> None:
    checks = {"walk_forward": status, "placebo": "PASS"}
    verdict = _judge(factsheet, mandate, strong_nav, required_checks=checks)
    assert (verdict.execution_status, verdict.evidence_status, verdict.decision) == (
        ExecutionStatus.VALID,
        EvidenceStatus.INCONCLUSIVE,
        VerdictDecision.REJECT,
    )
    assert verdict.failure_tags == [
        "INSUFFICIENT_EVIDENCE",
        "REQUIRED_CHECK_NOT_PASSED",
        f"CHECK_WALK_FORWARD_{status}",
    ]
    assert verdict.refutation_ci_upper is None
    assert lifecycle_after_verdict(verdict, stage=3) is OwnLifecycleState.REJECTED


@pytest.mark.parametrize("status", ["REQUIRED", "RUNNING", "FAIL", "INCONCLUSIVE"])
def test_unpassed_required_check_does_not_gate_early_stage(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics, status: str
) -> None:
    verdict = _judge(
        factsheet, mandate, strong_nav, stage=2, required_checks={"walk_forward": status}
    )
    assert verdict.decision is VerdictDecision.ADVANCE


@pytest.mark.parametrize("stage", [0, 1, 2, 3])
def test_errored_required_check_is_invalid(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics, stage: int
) -> None:
    checks = {"walk_forward": "ERROR", "placebo": "PASS"}
    verdict = _judge(factsheet, mandate, strong_nav, stage=stage, required_checks=checks)
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert verdict.evidence_status is None and verdict.decision is None
    assert "REQUIRED_CHECK_ERROR" in verdict.failure_tags
    assert verdict.uncertainty["required_checks"] == {"placebo": "PASS", "walk_forward": "ERROR"}
    assert lifecycle_after_verdict(verdict, stage=stage) is OwnLifecycleState.INVALID


@pytest.mark.parametrize(
    "required",
    [
        ["walk_forward"],
        "PASS",
        {"walk_forward": "PASSED"},
        {"walk_forward": "pass"},
        {"walk_forward": None},
        {"   ": "PASS"},
        {7: "PASS"},
    ],
    ids=["list", "string", "unknown-status", "lowercase", "none-status", "blank-name", "int-name"],
)
def test_malformed_required_checks_are_invalid(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics, required: Any
) -> None:
    verdict = _judge(factsheet, mandate, strong_nav, required_checks=required)
    assert verdict.execution_status is ExecutionStatus.INVALID
    assert "MVS_MALFORMED" in verdict.failure_tags
    assert "required_checks" not in verdict.uncertainty


def test_all_check_statuses_are_covered() -> None:
    assert CHECK_STATUSES == {
        "NOT_APPLICABLE",
        "REQUIRED",
        "RUNNING",
        "PASS",
        "FAIL",
        "INCONCLUSIVE",
        "ERROR",
    }


def test_unpassed_check_combines_with_insufficient_evidence(
    factsheet: dict[str, Any], mandate: ResearchMandate, strong_nav: NAVMetrics
) -> None:
    verdict = _judge(
        factsheet,
        mandate,
        strong_nav,
        required_checks={"walk_forward": "RUNNING"},
        evidence={"sufficient": False},
    )
    assert (verdict.execution_status, verdict.evidence_status, verdict.decision) == (
        ExecutionStatus.VALID,
        EvidenceStatus.INCONCLUSIVE,
        VerdictDecision.REJECT,
    )
    assert verdict.failure_tags == [
        "INSUFFICIENT_EVIDENCE",
        "REQUIRED_CHECK_NOT_PASSED",
        "CHECK_WALK_FORWARD_RUNNING",
    ]
