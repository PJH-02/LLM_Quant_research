"""TDD unit tests for WQ 2-tier account router, fail-closed judge, and Zone C ledger/CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from core.budget import BudgetManager
from core.contracts import WQLifecycleState, ZoneId
from core.exceptions import BudgetExceededError, PolicyViolationError, ZoneAccessDeniedError
from core.schemas import BudgetRequest
from core.zones import load_zone_config
from registry.ledger import AppendOnlyLedger
from silos.worldquant.account_router import AccountRoleError, WQAccountRouter
from silos.worldquant.judge import WQEvaluationResult, evaluate_tier1_metrics
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from silos.worldquant.manual_submit_cli import main as manual_submit_main
from tests.wq_official import evaluate_completed as evaluate_tier2_submission_checks

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ACCOUNTS_YAML = _REPO_ROOT / "policies" / "wq_accounts.yaml"
_BUDGET_DEFAULTS = _REPO_ROOT / "policies" / "budget_defaults.yaml"
_ZONES_YAML = _REPO_ROOT / "policies" / "zones.yaml"


def _make_budget_mgr(tmp_path: Path) -> BudgetManager:
    return BudgetManager(tmp_path / "budget.sqlite", _BUDGET_DEFAULTS)


def _make_zone_c_ledger(tmp_path: Path) -> tuple[AppendOnlyLedger, Path]:
    override_root = tmp_path / "zones"
    override_root.mkdir(parents=True, exist_ok=True)
    zone_map = load_zone_config(_ZONES_YAML, override_root=override_root)
    zone_c = zone_map[ZoneId.ZONE_C]
    zone_c.root.mkdir(parents=True, exist_ok=True)
    ledger = AppendOnlyLedger(zone_c.ledger_db, ZoneId.ZONE_C)
    ledger.initialize()
    return ledger, override_root


def test_account_router_tier1_uses_all_and_tier2_requires_rc(tmp_path: Path) -> None:
    budget_mgr = _make_budget_mgr(tmp_path)
    router = WQAccountRouter(_ACCOUNTS_YAML, budget_mgr)

    used = {"wq_rc_main": 0}
    with pytest.raises(PolicyViolationError, match="no record"):
        router.pick_tier1_sim_account("USA", 1)
    router.read_usage_from(lambda alias: used.get(alias, 0))

    # Tier-1 picks account with largest remaining sim quota (wq_rc_main has 400 vs 200).
    tier1_first = router.pick_tier1_sim_account("USA", 1)
    assert tier1_first == "wq_rc_main"

    # Consume 250 slots on wq_rc_main -> remaining 150 < 200 on wq_std_worker_1.
    used["wq_rc_main"] = 250
    tier1_second = router.pick_tier1_sim_account("USA", 1)
    assert tier1_second == "wq_std_worker_1"

    # Tier-2 strictly returns research_consultant and rejects standard accounts.
    assert router.pick_tier2_check_account("USA") == "wq_rc_main"
    assert router.pick_tier2_check_account("GLB") == "wq_rc_main"
    router.assert_tier2_allowed("wq_rc_main")

    with pytest.raises(AccountRoleError):
        router.assert_tier2_allowed("wq_std_worker_1")
    with pytest.raises(AccountRoleError):
        router.pick_tier2_check_account("EUR")

    # Standard role forced into evaluate_tier2_submission_checks raises AccountRoleError.
    with pytest.raises(AccountRoleError):
        evaluate_tier2_submission_checks(
            "alpha_std_1",
            "wq_std_worker_1",
            "standard",
            {"checks": [{"name": "IS_SHARPE", "result": "PASS"}], "required_checks": ["IS_SHARPE"]},
        )


def test_account_router_rejects_standard_with_tier2_enabled(tmp_path: Path) -> None:
    bad_yaml = tmp_path / "bad_accounts.yaml"
    bad_yaml.write_text(
        yaml.safe_dump(
            {
                "schema_version": "1.0",
                "accounts": [
                    {
                        "alias": "bad_std",
                        "role": "standard",
                        "tier1_sim_enabled": True,
                        "tier2_check_enabled": True,
                        "regions": ["USA"],
                        "default_delay": 1,
                        "daily_sim_quota": 100,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(AccountRoleError):
        WQAccountRouter(bad_yaml, _make_budget_mgr(tmp_path))


def test_account_router_respects_budget_throttle(tmp_path: Path) -> None:
    budget_mgr = _make_budget_mgr(tmp_path)
    budget_mgr.init_campaign_limits("default", {"wq_sim_slots": 100})
    budget_mgr.reserve(BudgetRequest(request_id="req1", wq_sim_slots=95))
    router = WQAccountRouter(_ACCOUNTS_YAML, budget_mgr)
    with pytest.raises(BudgetExceededError):
        router.pick_tier1_sim_account("USA", 1)


def test_tier1_metrics_evaluation() -> None:
    state_ok, report_ok = evaluate_tier1_metrics(
        "alpha_t1_ok",
        "wq_std_worker_1",
        {
            "Sharpe": 1.85,
            "Turnover": 0.22,
            "Return": 0.14,
            "Fitness": 1.15,
            "Drawdown": 0.06,
        },
    )
    assert state_ok is WQLifecycleState.METRIC_CHECKED
    assert report_ok["alpha_id"] == "alpha_t1_ok"
    assert report_ok["account_alias"] == "wq_std_worker_1"

    state_nan, report_nan = evaluate_tier1_metrics(
        "alpha_t1_nan",
        "wq_std_worker_1",
        {
            "Sharpe": float("nan"),
            "Turnover": 0.22,
            "Return": 0.14,
            "Fitness": 1.15,
            "Drawdown": 0.06,
        },
    )
    assert state_nan is WQLifecycleState.CHECKS_FAIL
    assert "Sharpe" in report_nan["invalid_metrics"]

    state_missing, report_missing = evaluate_tier1_metrics(
        "alpha_t1_missing",
        "wq_std_worker_1",
        {"Sharpe": 1.5, "Turnover": 0.2},
    )
    assert state_missing is WQLifecycleState.CHECKS_FAIL
    assert set(report_missing["missing_metrics"]) == {"Return", "Fitness", "Drawdown"}


def test_pending_and_error_and_fallback_never_submittable() -> None:
    pending_resp = {
        "checks": [
            {"name": "IS_SHARPE", "result": "PASS"},
            {"name": "SELF_CORRELATION", "result": "PENDING"},
        ],
        "required_checks": ["IS_SHARPE", "SELF_CORRELATION"],
    }
    res_pending = evaluate_tier2_submission_checks(
        "alpha_pending", "wq_rc_main", "research_consultant", pending_resp
    )
    assert res_pending.lifecycle_state is WQLifecycleState.CHECKS_PENDING
    assert res_pending.check_snapshot.status is WQLifecycleState.CHECKS_PENDING

    error_resp = {
        "checks": [
            {"name": "IS_SHARPE", "result": "PASS"},
            {"name": "SUB_UNIVERSE_SHARPE", "result": "ERROR"},
        ],
        "required_checks": ["IS_SHARPE", "SUB_UNIVERSE_SHARPE"],
    }
    res_error = evaluate_tier2_submission_checks(
        "alpha_error", "wq_rc_main", "research_consultant", error_resp
    )
    assert res_error.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
    assert res_error.check_snapshot.status is WQLifecycleState.CHECK_UNVERIFIED

    # Summary fallback ("PASS 6 capping" symptom) must NEVER become SUBMITTABLE.
    fallback_resp = {
        "checks": [
            {"name": "IS_SHARPE", "result": "PASS"},
            {"name": "IS_FITNESS", "result": "PASS"},
            {"name": "IS_TURNOVER", "result": "PASS"},
            {"name": "WEIGHT", "result": "PASS"},
            {"name": "SUB_UNIVERSE", "result": "PASS"},
            {"name": "SELF_CORRELATION", "result": "PASS"},
        ],
        "required_checks": [
            "IS_SHARPE",
            "IS_FITNESS",
            "IS_TURNOVER",
            "WEIGHT",
            "SUB_UNIVERSE",
            "SELF_CORRELATION",
        ],
    }
    res_fallback = evaluate_tier2_submission_checks(
        "alpha_fallback",
        "wq_rc_main",
        "research_consultant",
        fallback_resp,
        is_summary_fallback=True,
    )
    assert res_fallback.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
    assert res_fallback.check_snapshot.source == "FALLBACK"

    res_none = evaluate_tier2_submission_checks(
        "alpha_none", "wq_rc_main", "research_consultant", None
    )
    assert res_none.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED


def test_unverifiable_without_submit_state() -> None:
    resp = {
        "checks": [
            {"name": "IS_SHARPE", "result": "PASS"},
            {"name": "PROD_CORRELATION", "result": "UNVERIFIED", "submit_only": True},
        ],
        "required_checks": ["IS_SHARPE", "PROD_CORRELATION"],
    }
    res = evaluate_tier2_submission_checks(
        "alpha_submit_only", "wq_rc_main", "research_consultant", resp
    )
    assert res.lifecycle_state is WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT
    assert res.check_snapshot.status is WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT


def test_corr_failure_marks_corr_blocked_with_ids() -> None:
    resp = {
        "checks": [
            {"name": "IS_SHARPE", "result": "PASS"},
            {
                "name": "SELF_CORRELATION",
                "result": "FAIL",
                "value": 0.82,
                "limit": 0.70,
                "blocked_ids": ["alpha_peer_1", "alpha_peer_2"],
            },
        ],
        "required_checks": ["IS_SHARPE", "SELF_CORRELATION"],
    }
    res = evaluate_tier2_submission_checks(
        "alpha_corr_fail",
        "wq_rc_main",
        "research_consultant",
        resp,
        self_corr=0.82,
    )
    assert res.lifecycle_state is WQLifecycleState.CORR_BLOCKED
    assert res.corr_blocked_ids == ("alpha_peer_1", "alpha_peer_2")
    assert res.check_snapshot.status is WQLifecycleState.CORR_BLOCKED


def test_clean_all_pass_becomes_submittable_with_account_timestamp() -> None:
    resp = {
        "region": "USA",
        "universe": "TOP3000",
        "delay": 1,
        "alpha_type": "REGULAR",
        "sharpe": 2.1,
        "returns": 0.16,
        "fitness": 1.4,
        "drawdown": 0.05,
        "turnover": 0.21,
        "check_version": "v2",
        "response_ids": ["resp_001"],
        "checks": [
            {"name": "IS_SHARPE", "result": "PASS", "value": 2.1, "limit": 1.58},
            {"name": "SELF_CORRELATION", "result": "PASS", "value": 0.42, "limit": 0.7},
            {"name": "PROD_CORRELATION", "result": "PASS", "value": 0.35, "limit": 0.7},
        ],
        "required_checks": ["IS_SHARPE", "SELF_CORRELATION", "PROD_CORRELATION"],
    }
    res = evaluate_tier2_submission_checks(
        "alpha_clean_1",
        "wq_rc_main",
        "research_consultant",
        resp,
        self_corr=0.42,
        prod_corr=0.35,
    )
    assert isinstance(res, WQEvaluationResult)
    assert res.lifecycle_state is WQLifecycleState.SUBMITTABLE
    assert res.account_alias == "wq_rc_main"
    assert res.account_role == "research_consultant"
    assert res.checked_at_utc.endswith("Z")
    assert res.check_snapshot.account == "wq_rc_main"
    assert res.check_snapshot.checked_at == res.checked_at_utc
    assert res.check_snapshot.source == "OFFICIAL"
    assert res.check_snapshot.status is WQLifecycleState.SUBMITTABLE


def test_ledger_mirror_rejects_zone_a_and_records_evaluation(tmp_path: Path) -> None:
    override_root = tmp_path / "zones"
    override_root.mkdir(parents=True, exist_ok=True)
    zone_map = load_zone_config(_ZONES_YAML, override_root=override_root)
    zone_a = zone_map[ZoneId.ZONE_A]
    zone_a.root.mkdir(parents=True, exist_ok=True)
    zone_a_ledger = AppendOnlyLedger(zone_a.ledger_db, ZoneId.ZONE_A)
    zone_a_ledger.initialize()

    with pytest.raises(ZoneAccessDeniedError):
        WQZoneCLedgerMirror(zone_a_ledger)

    zone_c_ledger, _ = _make_zone_c_ledger(tmp_path)
    mirror = WQZoneCLedgerMirror(zone_c_ledger)
    res = evaluate_tier2_submission_checks(
        "alpha_mirror_1",
        "wq_rc_main",
        "research_consultant",
        {
            "checks": [{"name": "IS_SHARPE", "result": "PASS"}],
            "required_checks": ["IS_SHARPE"],
        },
    )
    event_id = mirror.record_evaluation(res, cost_calls=1, sim_slots_used=1)
    assert event_id
    checks = zone_c_ledger.query_events(table="wq_checks", filters={"alpha_id": "alpha_mirror_1"})
    assert len(checks) == 1
    assert checks[0]["status"] == "SUBMITTABLE"

    reward_id = mirror.record_reward("wq_rc_main", "2026-12", 125.5, ["alpha_mirror_1"])
    assert reward_id
    with pytest.raises(ValueError):
        mirror.record_reward("wq_rc_main", "2026-12", -10.0, ["alpha_mirror_1"])
    with pytest.raises(TypeError):
        mirror.record_reward("wq_rc_main", "2026-12", True, ["alpha_mirror_1"])


def test_manual_submit_cli_appends_user_reported_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger, override_root = _make_zone_c_ledger(tmp_path)
    exit_code = manual_submit_main(
        [
            "record",
            "--alpha-id",
            "alpha_manual_1",
            "--account",
            "wq_rc_main",
            "--note",
            "Submitted in BRAIN UI",
            "--zones-config",
            str(_ZONES_YAML),
            "--override-root",
            str(override_root),
        ]
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["alpha_id"] == "alpha_manual_1"
    assert payload["submission_verification"] == "USER_REPORTED"

    rows = ledger.query_events(
        table="wq_submission_history", filters={"alpha_id": "alpha_manual_1"}
    )
    assert len(rows) == 1
    assert rows[0]["submission_method"] == "MANUAL"
    assert rows[0]["recorded_by"] == "HUMAN"
    assert rows[0]["submission_verification"] == "USER_REPORTED"

    # --platform-confirmed flag records PLATFORM_CONFIRMED
    exit_code2 = manual_submit_main(
        [
            "record",
            "--alpha-id",
            "alpha_manual_2",
            "--account",
            "wq_rc_main",
            "--platform-confirmed",
            "--zones-config",
            str(_ZONES_YAML),
            "--override-root",
            str(override_root),
        ]
    )
    assert exit_code2 == 0
    rows2 = ledger.query_events(
        table="wq_submission_history", filters={"alpha_id": "alpha_manual_2"}
    )
    assert len(rows2) == 1
    assert rows2[0]["submission_verification"] == "PLATFORM_CONFIRMED"


def test_manual_submit_cli_rejects_zone_ab_paths(tmp_path: Path) -> None:
    override_root = tmp_path / "zones"
    override_root.mkdir(parents=True, exist_ok=True)
    zone_map = load_zone_config(_ZONES_YAML, override_root=override_root)
    zone_a_db = zone_map[ZoneId.ZONE_A].ledger_db
    zone_b_db = zone_map[ZoneId.ZONE_B].ledger_db

    with pytest.raises(ZoneAccessDeniedError):
        manual_submit_main(
            [
                "record",
                "--alpha-id",
                "alpha_bad_zone",
                "--account",
                "wq_rc_main",
                "--zones-config",
                str(_ZONES_YAML),
                "--override-root",
                str(override_root),
                "--ledger-db",
                str(zone_a_db),
            ]
        )
    with pytest.raises(ZoneAccessDeniedError):
        manual_submit_main(
            [
                "record",
                "--alpha-id",
                "alpha_bad_zone_b",
                "--account",
                "wq_rc_main",
                "--zones-config",
                str(_ZONES_YAML),
                "--override-root",
                str(override_root),
                "--ledger-db",
                str(zone_b_db),
            ]
        )


def test_manual_submit_cli_help_has_zero_runtime_warnings() -> None:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "silos.worldquant.manual_submit_cli", "--help"],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0
    assert "RuntimeWarning" not in proc.stderr


def test_duplicate_check_names_fail_closed_to_check_unverified() -> None:
    for dup_result in ("FAIL", "PENDING", "UNVERIFIED"):
        resp = {
            "checks": [
                {"name": "A", "result": "PASS"},
                {"name": "B", "result": dup_result},
                {"name": "B", "result": "PASS"},
            ],
            "required_checks": ["A", "B"],
        }
        res = evaluate_tier2_submission_checks(
            f"alpha_dup_{dup_result.lower()}",
            "wq_rc_main",
            "research_consultant",
            resp,
        )
        assert res.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
        assert res.check_snapshot.status is WQLifecycleState.CHECK_UNVERIFIED


def test_submit_only_and_requires_submit_only_check_flags() -> None:
    # Non-boolean submit_only must fail closed (CHECK_UNVERIFIED, never SUBMITTABLE).
    for bad_flag in ("true", 1, "yes", "false"):
        resp_bad = {
            "checks": [
                {"name": "A", "result": "PASS"},
                {"name": "B", "result": "PASS", "submit_only": bad_flag},
            ],
            "required_checks": ["A", "B"],
        }
        res_bad = evaluate_tier2_submission_checks(
            "alpha_bad_submit_only",
            "wq_rc_main",
            "research_consultant",
            resp_bad,
        )
        assert res_bad.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED

    # Top-level requires_submit_only_check=True -> UNVERIFIABLE_WITHOUT_SUBMIT.
    resp_top = {
        "checks": [
            {"name": "A", "result": "PASS"},
            {"name": "B", "result": "PASS"},
        ],
        "required_checks": ["A", "B"],
        "requires_submit_only_check": True,
    }
    res_top = evaluate_tier2_submission_checks(
        "alpha_top_req_submit",
        "wq_rc_main",
        "research_consultant",
        resp_top,
    )
    assert res_top.lifecycle_state is WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT

    # Per-check requires_submit_only_check=True -> UNVERIFIABLE_WITHOUT_SUBMIT.
    resp_item = {
        "checks": [
            {"name": "A", "result": "PASS"},
            {"name": "B", "result": "PASS", "requires_submit_only_check": True},
        ],
        "required_checks": ["A", "B"],
    }
    res_item = evaluate_tier2_submission_checks(
        "alpha_item_req_submit",
        "wq_rc_main",
        "research_consultant",
        resp_item,
    )
    assert res_item.lifecycle_state is WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT


def test_nonfinite_check_value_limit_and_none_corr_are_sanitized_and_persistable(
    tmp_path: Path,
) -> None:
    zone_c_ledger, _ = _make_zone_c_ledger(tmp_path)
    mirror = WQZoneCLedgerMirror(zone_c_ledger)

    resp_nan = {
        "checks": [
            {"name": "A", "result": "PASS", "value": float("nan"), "limit": 1.0},
            {"name": "B", "result": "PASS", "value": 0.5, "limit": float("inf")},
        ],
        "required_checks": ["A", "B"],
    }
    res_nan = evaluate_tier2_submission_checks(
        "alpha_nan_val",
        "wq_rc_main",
        "research_consultant",
        resp_nan,
    )
    assert res_nan.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
    assert mirror.record_evaluation(res_nan, cost_calls=1, sim_slots_used=0)

    res_none = evaluate_tier2_submission_checks(
        "alpha_none_nan_corr",
        "wq_rc_main",
        "research_consultant",
        None,
        self_corr=float("nan"),
        prod_corr=float("inf"),
    )
    assert res_none.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
    assert mirror.record_evaluation(res_none, cost_calls=1, sim_slots_used=0)


def test_ledger_mirror_rejects_inconsistent_evaluation_result(tmp_path: Path) -> None:
    from dataclasses import replace

    zone_c_ledger, _ = _make_zone_c_ledger(tmp_path)
    mirror = WQZoneCLedgerMirror(zone_c_ledger)
    res = evaluate_tier2_submission_checks(
        "alpha_consistent",
        "wq_rc_main",
        "research_consultant",
        {
            "checks": [
                {"name": "IS_SHARPE", "result": "PASS"},
                {"name": "SELF_CORRELATION", "result": "PENDING"},
            ],
            "required_checks": ["IS_SHARPE", "SELF_CORRELATION"],
        },
    )
    tampered = replace(res, lifecycle_state=WQLifecycleState.SUBMITTABLE)
    with pytest.raises(ValueError):
        mirror.record_evaluation(tampered, cost_calls=1, sim_slots_used=0)


def test_corr_too_high_result_and_contradictory_corr_blocked_ids() -> None:
    resp_corr_res = {
        "checks": [
            {"name": "IS_SHARPE", "result": "PASS"},
            {"name": "SELF_CORRELATION", "result": "CORR_TOO_HIGH", "blocked_ids": ["p1"]},
        ],
        "required_checks": ["IS_SHARPE", "SELF_CORRELATION"],
    }
    res_corr = evaluate_tier2_submission_checks(
        "alpha_corr_too_high",
        "wq_rc_main",
        "research_consultant",
        resp_corr_res,
    )
    assert res_corr.lifecycle_state is WQLifecycleState.CORR_BLOCKED
    assert res_corr.corr_blocked_ids == ("p1",)

    resp_contradictory = {
        "checks": [
            {"name": "IS_SHARPE", "result": "PASS"},
            {"name": "SELF_CORRELATION", "result": "PASS"},
        ],
        "required_checks": ["IS_SHARPE", "SELF_CORRELATION"],
        "corr_blocked_ids": ["zz"],
    }
    res_contradictory = evaluate_tier2_submission_checks(
        "alpha_contradictory_corr",
        "wq_rc_main",
        "research_consultant",
        resp_contradictory,
    )
    assert res_contradictory.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
    assert res_contradictory.corr_blocked_ids == ()


def test_tier1_non_pass_checks_fail_closed_and_no_hardcoded_zero_cutoff() -> None:
    for bad_status in ("PENDING", "WARNING", "ERROR", "UNKNOWN"):
        state, _ = evaluate_tier1_metrics(
            "alpha_t1_nonpass",
            "wq_std_worker_1",
            {
                "Sharpe": 1.85,
                "Turnover": 0.22,
                "Return": 0.14,
                "Fitness": 1.15,
                "Drawdown": 0.06,
                "checks": [{"name": "IS_SHARPE", "result": bad_status}],
            },
        )
        assert state is WQLifecycleState.CHECKS_FAIL

    state_zero, _ = evaluate_tier1_metrics(
        "alpha_t1_no_cutoff",
        "wq_std_worker_1",
        {
            "Sharpe": 0.0,
            "Turnover": 0.22,
            "Return": 0.0,
            "Fitness": 0.0,
            "Drawdown": 0.06,
            "checks": [{"name": "IS_SHARPE", "result": "PASS"}],
        },
    )
    assert state_zero is WQLifecycleState.METRIC_CHECKED


def test_manual_submit_cli_default_zones_config_works_outside_repo_root(tmp_path: Path) -> None:
    from silos.worldquant.manual_submit_cli import _DEFAULT_ZONES_CONFIG

    assert _DEFAULT_ZONES_CONFIG.is_absolute()
    assert _DEFAULT_ZONES_CONFIG.exists()


def test_embedded_fallback_markers_fail_closed_without_kwarg() -> None:
    base_checks = [{"name": "LOW_SHARPE", "result": "PASS"}]
    base_required = ["LOW_SHARPE"]

    fallback_payloads: list[dict[str, object]] = [
        {"is_summary_fallback": True, "checks": base_checks, "required_checks": base_required},
        {"source": "FALLBACK", "checks": base_checks, "required_checks": base_required},
        {"source": "fallback", "checks": base_checks, "required_checks": base_required},
        {"summary_fallback": "true", "checks": base_checks, "required_checks": base_required},
        {"fallback": 1, "checks": base_checks, "required_checks": base_required},
        {"fallback": "1", "checks": base_checks, "required_checks": base_required},
        {"is_summary_fallback": "yes", "checks": base_checks, "required_checks": base_required},
        {
            "is_summary_fallback": ["capping"],
            "checks": base_checks,
            "required_checks": base_required,
        },
        {
            "summary_fallback": {"reason": "capping"},
            "checks": base_checks,
            "required_checks": base_required,
        },
        {
            "fallback_reason": "PASS 6 capping",
            "checks": base_checks,
            "required_checks": base_required,
        },
        {
            "summary_fallback_reason": "capping",
            "checks": base_checks,
            "required_checks": base_required,
        },
        {
            "fallback_reason": ["capping"],
            "checks": base_checks,
            "required_checks": base_required,
        },
    ]

    for idx, payload in enumerate(fallback_payloads):
        res = evaluate_tier2_submission_checks(
            f"alpha_embedded_fb_{idx}",
            "wq_rc_main",
            "research_consultant",
            payload,
        )
        assert res.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
        assert res.check_snapshot.status is WQLifecycleState.CHECK_UNVERIFIED
        assert res.check_snapshot.source == "FALLBACK"
        assert res.report_summary["is_summary_fallback"] is True

    # Truthy non-bool kwarg also fails closed to FALLBACK + CHECK_UNVERIFIED.
    clean_payload: dict[str, object] = {
        "source": "OFFICIAL",
        "is_summary_fallback": False,
        "checks": base_checks,
        "required_checks": base_required,
    }
    res_kwarg_truthy = evaluate_tier2_submission_checks(
        "alpha_kwarg_truthy",
        "wq_rc_main",
        "research_consultant",
        clean_payload,
        is_summary_fallback="true",  # type: ignore[arg-type]
    )
    assert res_kwarg_truthy.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
    assert res_kwarg_truthy.check_snapshot.source == "FALLBACK"

    # Control check: clean official PASS payload still becomes SUBMITTABLE.
    res_official = evaluate_tier2_submission_checks(
        "alpha_clean_official",
        "wq_rc_main",
        "research_consultant",
        clean_payload,
    )
    assert res_official.lifecycle_state is WQLifecycleState.SUBMITTABLE
    assert res_official.check_snapshot.source == "OFFICIAL"
    assert res_official.report_summary["is_summary_fallback"] is False

    # Control check: clean PASS payload without source/is_summary_fallback keys also becomes SUBMITTABLE.
    res_official_minimal = evaluate_tier2_submission_checks(
        "alpha_clean_official_minimal",
        "wq_rc_main",
        "research_consultant",
        {"checks": base_checks, "required_checks": base_required},
    )
    assert res_official_minimal.lifecycle_state is WQLifecycleState.SUBMITTABLE
    assert res_official_minimal.check_snapshot.source == "OFFICIAL"
    assert res_official_minimal.report_summary["is_summary_fallback"] is False


def test_nested_is_checks_fallback_markers_fail_closed() -> None:
    base_checks = [{"name": "LOW_SHARPE", "result": "PASS"}]
    base_required = ["LOW_SHARPE"]

    # Clean nested control without markers -> OFFICIAL / SUBMITTABLE.
    res_clean_nested = evaluate_tier2_submission_checks(
        "alpha_nested_clean",
        "wq_rc_main",
        "research_consultant",
        {"is": {"checks": base_checks}, "required_checks": base_required},
    )
    assert res_clean_nested.lifecycle_state is WQLifecycleState.SUBMITTABLE
    assert res_clean_nested.check_snapshot.source == "OFFICIAL"
    assert res_clean_nested.report_summary["is_summary_fallback"] is False

    # Clean nested control with explicit OFFICIAL -> OFFICIAL / SUBMITTABLE.
    res_clean_nested_official = evaluate_tier2_submission_checks(
        "alpha_nested_clean_official",
        "wq_rc_main",
        "research_consultant",
        {
            "is": {"source": "OFFICIAL", "is_summary_fallback": False, "checks": base_checks},
            "required_checks": base_required,
        },
    )
    assert res_clean_nested_official.lifecycle_state is WQLifecycleState.SUBMITTABLE
    assert res_clean_nested_official.check_snapshot.source == "OFFICIAL"
    assert res_clean_nested_official.report_summary["is_summary_fallback"] is False

    nested_fallback_payloads: list[dict[str, object]] = [
        {"is": {"source": "FALLBACK", "checks": base_checks}, "required_checks": base_required},
        {"is": {"source": "fallback", "checks": base_checks}, "required_checks": base_required},
        {
            "is": {"is_summary_fallback": True, "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "is": {"summary_fallback": "true", "checks": base_checks},
            "required_checks": base_required,
        },
        {"is": {"fallback": 1, "checks": base_checks}, "required_checks": base_required},
        {
            "is": {"is_summary_fallback": "yes", "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "is": {"is_summary_fallback": ["capping"], "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "is": {"summary_fallback": {"reason": "capping"}, "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "is": {"fallback_reason": "PASS 6 capping", "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "is": {"summary_fallback_reason": "capping", "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "is": {"fallback_reason": ["capping"], "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "source": "OFFICIAL",
            "is": {"source": "FALLBACK", "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "source": "FALLBACK",
            "is": {"source": "OFFICIAL", "checks": base_checks},
            "required_checks": base_required,
        },
    ]

    for idx, payload in enumerate(nested_fallback_payloads):
        res = evaluate_tier2_submission_checks(
            f"alpha_nested_fb_{idx}",
            "wq_rc_main",
            "research_consultant",
            payload,
        )
        assert res.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
        assert res.check_snapshot.status is WQLifecycleState.CHECK_UNVERIFIED
        assert res.check_snapshot.source == "FALLBACK"
        assert res.report_summary["is_summary_fallback"] is True


def test_explicit_unverified_and_non_official_source_fail_closed() -> None:
    base_checks = [{"name": "LOW_SHARPE", "result": "PASS"}]
    base_required = ["LOW_SHARPE"]

    unverified_payloads: list[dict[str, object]] = [
        {"source": "UNVERIFIED", "checks": base_checks, "required_checks": base_required},
        {"source": "unverified", "checks": base_checks, "required_checks": base_required},
        {"source": "SCRAPED", "checks": base_checks, "required_checks": base_required},
        {"source": 123, "checks": base_checks, "required_checks": base_required},
        {"source": True, "checks": base_checks, "required_checks": base_required},
        {"source": ["OFFICIAL"], "checks": base_checks, "required_checks": base_required},
        {
            "is": {"source": "UNVERIFIED", "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "is": {"source": "unverified", "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "is": {"source": "CACHED", "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "is": {"source": 42, "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "source": "OFFICIAL",
            "is": {"source": "UNVERIFIED", "checks": base_checks},
            "required_checks": base_required,
        },
    ]

    for idx, payload in enumerate(unverified_payloads):
        res = evaluate_tier2_submission_checks(
            f"alpha_unverified_src_{idx}",
            "wq_rc_main",
            "research_consultant",
            payload,
        )
        assert res.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
        assert res.check_snapshot.status is WQLifecycleState.CHECK_UNVERIFIED
        assert res.check_snapshot.source == "UNVERIFIED"
        assert res.report_summary["is_summary_fallback"] is False

    # FALLBACK takes precedence over UNVERIFIED across outer and nested objects.
    precedence_payloads: list[dict[str, object]] = [
        {
            "source": "UNVERIFIED",
            "is_summary_fallback": True,
            "checks": base_checks,
            "required_checks": base_required,
        },
        {
            "source": "UNVERIFIED",
            "is": {"source": "FALLBACK", "checks": base_checks},
            "required_checks": base_required,
        },
        {
            "source": "FALLBACK",
            "is": {"source": "UNVERIFIED", "checks": base_checks},
            "required_checks": base_required,
        },
    ]
    for idx, payload in enumerate(precedence_payloads):
        res_fb = evaluate_tier2_submission_checks(
            f"alpha_fb_over_unverified_{idx}",
            "wq_rc_main",
            "research_consultant",
            payload,
        )
        assert res_fb.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
        assert res_fb.check_snapshot.source == "FALLBACK"
        assert res_fb.report_summary["is_summary_fallback"] is True

    # Clean OFFICIAL (case-insensitive) and omitted/None source controls remain SUBMITTABLE.
    official_controls: list[dict[str, object]] = [
        {"source": "official", "checks": base_checks, "required_checks": base_required},
        {"source": None, "checks": base_checks, "required_checks": base_required},
        {"checks": base_checks, "required_checks": base_required},
        {"is": {"source": "official", "checks": base_checks}, "required_checks": base_required},
    ]
    for idx, ctrl_payload in enumerate(official_controls):
        res_ok = evaluate_tier2_submission_checks(
            f"alpha_official_ctrl_{idx}",
            "wq_rc_main",
            "research_consultant",
            ctrl_payload,
        )
        assert res_ok.lifecycle_state is WQLifecycleState.SUBMITTABLE
        assert res_ok.check_snapshot.source == "OFFICIAL"
        assert res_ok.report_summary["is_summary_fallback"] is False


def _assert_fallback(payload: dict[str, object], alpha_id: str) -> None:
    res = evaluate_tier2_submission_checks(alpha_id, "wq_rc_main", "research_consultant", payload)
    assert res.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED, alpha_id
    assert res.check_snapshot.status is WQLifecycleState.CHECK_UNVERIFIED, alpha_id
    assert res.check_snapshot.source == "FALLBACK", alpha_id
    assert res.report_summary["is_summary_fallback"] is True, alpha_id


def _assert_unverified(payload: dict[str, object], alpha_id: str) -> None:
    res = evaluate_tier2_submission_checks(alpha_id, "wq_rc_main", "research_consultant", payload)
    assert res.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED, alpha_id
    assert res.check_snapshot.status is WQLifecycleState.CHECK_UNVERIFIED, alpha_id
    assert res.check_snapshot.source == "UNVERIFIED", alpha_id
    assert res.report_summary["is_summary_fallback"] is False, alpha_id


def _assert_official_submittable(payload: dict[str, object], alpha_id: str) -> None:
    res = evaluate_tier2_submission_checks(alpha_id, "wq_rc_main", "research_consultant", payload)
    assert res.lifecycle_state is WQLifecycleState.SUBMITTABLE, alpha_id
    assert res.check_snapshot.status is WQLifecycleState.SUBMITTABLE, alpha_id
    assert res.check_snapshot.source == "OFFICIAL", alpha_id
    assert res.report_summary["is_summary_fallback"] is False, alpha_id


def _wrap_checks(location: str, checks: object) -> dict[str, object]:
    if location == "outer":
        return {"checks": checks, "required_checks": ["LOW_SHARPE"]}
    return {"is": {"checks": checks}, "required_checks": ["LOW_SHARPE"]}


_CHECK_LOCATIONS = ("outer", "is")


def test_individual_check_fallback_markers_fail_closed_at_both_locations() -> None:
    fallback_markers: list[dict[str, object]] = [
        {"source": "FALLBACK"},
        {"source": " fallback "},
        {"is_summary_fallback": True},
        {"is_summary_fallback": "true"},
        {"summary_fallback": True},
        {"fallback": 1},
        {"fallback_reason": "capping"},
        {"summary_fallback_reason": "PASS 6 capping"},
        {"source": "UNVERIFIED", "is_summary_fallback": True},
    ]
    for location in _CHECK_LOCATIONS:
        for idx, marker in enumerate(fallback_markers):
            check: dict[str, object] = {"name": "LOW_SHARPE", "result": "PASS", **marker}
            _assert_fallback(_wrap_checks(location, [check]), f"chk_fb_{location}_{idx}")
            # Tuple container and second-position check are also inspected.
            other: dict[str, object] = {"name": "OTHER", "result": "PASS"}
            _assert_fallback(
                _wrap_checks(location, (other, check)), f"chk_fb_tuple_{location}_{idx}"
            )

    # Fallback on a check beats an explicit UNVERIFIED elsewhere.
    _assert_fallback(
        {
            "source": "UNVERIFIED",
            "is": {"checks": [{"name": "LOW_SHARPE", "result": "PASS", "source": "FALLBACK"}]},
            "required_checks": ["LOW_SHARPE"],
        },
        "chk_fb_precedence",
    )


def test_individual_check_non_official_source_fail_closed_at_both_locations() -> None:
    sources: list[object] = [
        "UNVERIFIED",
        "unverified",
        "SCRAPED",
        "",
        "   ",
        7,
        True,
        ["OFFICIAL"],
    ]
    for location in _CHECK_LOCATIONS:
        for idx, src in enumerate(sources):
            check: dict[str, object] = {"name": "LOW_SHARPE", "result": "PASS", "source": src}
            _assert_unverified(_wrap_checks(location, [check]), f"chk_unv_{location}_{idx}")
            other: dict[str, object] = {"name": "OTHER", "result": "PASS", "source": "OFFICIAL"}
            _assert_unverified(
                _wrap_checks(location, (other, check)), f"chk_unv_tuple_{location}_{idx}"
            )


def test_individual_check_official_controls_remain_submittable() -> None:
    controls: list[dict[str, object]] = [
        {"name": "LOW_SHARPE", "result": "PASS", "source": "OFFICIAL"},
        {"name": "LOW_SHARPE", "result": "PASS", "source": " official "},
        {"name": "LOW_SHARPE", "result": "PASS", "source": None},
        {"name": "LOW_SHARPE", "result": "PASS"},
        {"name": "LOW_SHARPE", "result": "PASS", "is_summary_fallback": False},
    ]
    for location in _CHECK_LOCATIONS:
        for idx, check in enumerate(controls):
            _assert_official_submittable(
                _wrap_checks(location, [check]), f"chk_ok_{location}_{idx}"
            )


def test_blank_source_strings_fail_closed_at_all_levels() -> None:
    base_checks = [{"name": "LOW_SHARPE", "result": "PASS"}]
    for idx, blank in enumerate(("", "   ", "\t\n")):
        _assert_unverified(
            {"source": blank, "checks": base_checks, "required_checks": ["LOW_SHARPE"]},
            f"blank_outer_{idx}",
        )
        _assert_unverified(
            {"is": {"source": blank, "checks": base_checks}, "required_checks": ["LOW_SHARPE"]},
            f"blank_is_{idx}",
        )
        _assert_unverified(
            {
                "source": blank,
                "is": {"source": blank, "checks": base_checks},
                "required_checks": ["LOW_SHARPE"],
            },
            f"blank_both_{idx}",
        )
        _assert_unverified(
            {
                "source": "OFFICIAL",
                "is": {"source": blank, "checks": base_checks},
                "required_checks": ["LOW_SHARPE"],
            },
            f"blank_is_official_outer_{idx}",
        )
        for location in _CHECK_LOCATIONS:
            check: dict[str, object] = {"name": "LOW_SHARPE", "result": "PASS", "source": blank}
            _assert_unverified(_wrap_checks(location, [check]), f"blank_chk_{location}_{idx}")

    # Omitted and None sources at every level remain official.
    _assert_official_submittable(
        {
            "source": None,
            "is": {"source": None, "checks": [{"name": "LOW_SHARPE", "result": "PASS"}]},
            "required_checks": ["LOW_SHARPE"],
        },
        "blank_none_ctrl",
    )
    _assert_official_submittable(
        {"checks": base_checks, "required_checks": ["LOW_SHARPE"]}, "blank_omitted_ctrl"
    )


def test_cyclic_check_containers_terminate_and_detect_markers() -> None:
    for location in _CHECK_LOCATIONS:
        # Clean cyclic list: a check dict referencing its own containing list.
        clean_check: dict[str, object] = {"name": "LOW_SHARPE", "result": "PASS"}
        clean_list: list[object] = [clean_check]
        clean_check["meta"] = {"siblings": clean_list}
        _assert_official_submittable(_wrap_checks(location, clean_list), f"cyc_ok_{location}")

        # Cyclic list containing itself with a fallback check dict deeper inside.
        fb_list: list[object] = [{"name": "LOW_SHARPE", "result": "PASS"}]
        inner: list[object] = [fb_list]
        inner.append({"source": "FALLBACK"})
        fb_list[0]["meta"] = [inner]  # type: ignore[index]
        fb_list[0]["self"] = fb_list[0]  # type: ignore[index]
        _assert_fallback(_wrap_checks(location, fb_list), f"cyc_fb_{location}")

        # Cyclic list with a non-official source inside.
        unv_check: dict[str, object] = {"name": "LOW_SHARPE", "result": "PASS"}
        unv_list: list[object] = [unv_check]
        unv_check["meta"] = ({"loop": unv_list}, [{"source": ""}])
        _assert_unverified(_wrap_checks(location, unv_list), f"cyc_unv_{location}")

        # Shared (non-cyclic) reference used twice is still inspected.
        shared: dict[str, object] = {"source": "FALLBACK"}
        shared_check: dict[str, object] = {
            "name": "LOW_SHARPE",
            "result": "PASS",
            "a": shared,
            "b": [shared],
        }
        _assert_fallback(_wrap_checks(location, [shared_check]), f"shared_fb_{location}")


def _deep_wrap(leaf: dict[str, object], depth: int) -> object:
    node: object = leaf
    for level in range(depth):
        if level % 3 == 0:
            node = [node]
        elif level % 3 == 1:
            node = (node,)
        else:
            node = {"wrap": node}
    return node


def test_deeply_nested_check_wrappers_do_not_recurse_and_detect_markers() -> None:
    depth = 2000
    for location in _CHECK_LOCATIONS:
        fb_check: dict[str, object] = {
            "name": "LOW_SHARPE",
            "result": "PASS",
            "meta": _deep_wrap({"source": "FALLBACK"}, depth),
        }
        _assert_fallback(_wrap_checks(location, [fb_check]), f"deep_fb_{location}")

        flag_check: dict[str, object] = {
            "name": "LOW_SHARPE",
            "result": "PASS",
            "meta": _deep_wrap({"is_summary_fallback": True}, depth),
        }
        _assert_fallback(_wrap_checks(location, [flag_check]), f"deep_flag_{location}")

        unv_check: dict[str, object] = {
            "name": "LOW_SHARPE",
            "result": "PASS",
            "meta": _deep_wrap({"source": "UNVERIFIED"}, depth),
        }
        _assert_unverified(_wrap_checks(location, [unv_check]), f"deep_unv_{location}")

        ok_check: dict[str, object] = {
            "name": "LOW_SHARPE",
            "result": "PASS",
            "meta": _deep_wrap({"source": "OFFICIAL"}, depth),
        }
        _assert_official_submittable(_wrap_checks(location, [ok_check]), f"deep_ok_{location}")
