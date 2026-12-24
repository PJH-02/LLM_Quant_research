"""T1A_03: W0.5 headless 0-LLM GA baseline runner and engine (offline, scripted clients)."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

from adapters.genomic_wqb.headless_runner import (
    HeadlessGenomicRunner,
    WQCandidateSpec,
    WQSimOutcome,
)
from adapters.genomic_wqb.module_guard import load_pure_module
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade, make_nosubmit_client_class
from core.budget import BudgetManager
from core.contracts import WQLifecycleState, ZoneId
from core.exceptions import BudgetExceededError, PolicyViolationError
from registry.ledger import AppendOnlyLedger
from silos.worldquant.account_router import WQAccountRouter
from silos.worldquant.check_response import has_fallback_marker
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from silos.worldquant.reports import report_path
from silos.worldquant.w05_baseline import W05BaselineEngine
from tests.wq_official import correlation_body, with_required_checks

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY = REPO_ROOT / "policies" / "wq_accounts.yaml"
BUDGET_DEFAULTS = REPO_ROOT / "policies" / "budget_defaults.yaml"
WQB_ROOT = Path(yaml.safe_load(POLICY.read_text(encoding="utf-8"))["genomic_wqb_root"])

pytestmark = pytest.mark.skipif(
    not (WQB_ROOT / "server" / "wqb_api.py").is_file(), reason="GenomicWQB checkout not present"
)

GOOD = {"Sharpe": 1.8, "Turnover": 0.3, "Return": 0.1, "Fitness": 1.2, "Drawdown": 0.05}
STD = "wq_std_worker_1"
RC = "wq_rc_main"


@pytest.fixture(autouse=True)
def _unmount() -> Iterator[None]:
    yield
    for name in [n for n in sys.modules if n.startswith("genomic_wqb_ext")]:
        del sys.modules[name]


def expr(n: int) -> str:
    return f"rank(ts_delta(close, {n}))"


def spec(n: int, family: str = "fam", directive: str | None = None) -> WQCandidateSpec:
    return WQCandidateSpec(
        expression=expr(n),
        settings={"region": "USA", "delay": 1, "universe": "TOP3000"},
        genome={"family": family, "origin": "random", "directive": directive},
        family=family,
        source_tag="w05_ga",
    )


class FakeBrain:
    """Scripted BRAIN: per-expression Tier-1 profile and Tier-2 check response."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.alpha_expr: dict[str, str] = {}
        self.tier1_fail: dict[str, list[str]] = {}  # expr -> failing check names
        self.sim_fail: set[str] = set()
        self.string_metrics = False  # real WqbApiClient.harvest_alpha serialises as str
        self.is_status: dict[str, dict[str, list[Any]]] = {}  # expr -> bucket overrides
        self.progress: dict[str, Any] = {}  # expr -> forced submit_simulation return
        self.check: dict[str, Any] | None = None
        self.counter = 0

    def attach(self, alias: str, role: str, root: Path) -> SafeWqbSessionFacade:
        cls = make_nosubmit_client_class(load_pure_module("wqb_api", wqb_root=root))
        client = cls(f"{alias}@example.invalid", "x")

        def submit_simulation(code: str, settings: dict[str, Any], *a: Any, **k: Any) -> Any:
            self.calls.append((alias, "submit_simulation"))
            if code in self.sim_fail:
                return None
            if code in self.progress:
                return self.progress[code]
            self.counter += 1
            alpha_id = f"{alias}{self.counter}".replace("_", "")
            self.alpha_expr[alpha_id] = code
            return f"progress:{alpha_id}"

        def poll(url: str, *a: Any, **k: Any) -> Any:
            self.calls.append((alias, "poll"))
            return {"status": "COMPLETE", "alpha": {"id": url.split(":", 1)[1]}}

        def harvest_alpha(alpha_id: str) -> Any:
            self.calls.append((alias, "harvest_alpha"))
            code = self.alpha_expr[alpha_id]
            metrics: dict[str, Any] = {
                k: (str(v) if self.string_metrics else v) for k, v in GOOD.items()
            }
            status: dict[str, list[Any]] = {
                "pass": [],
                "fail": [{"name": n} for n in self.tier1_fail.get(code, [])],
                "error": [],
                "pending": [],
                "warning": [],
            }
            status.update(self.is_status.get(code, {}))
            if self.string_metrics:
                return {"metrics": metrics, "is_status": status}
            return {"metrics": metrics, "fail": status["fail"], "is_status": status}

        def get_json(path: str, *a: Any) -> Any:
            if path.endswith("/check"):
                self.calls.append((alias, "check_alpha"))
                return self.check
            return correlation_body(0.24 if "self" in path else 0.35)

        client.submit_simulation = submit_simulation
        client.poll = poll
        client.harvest_alpha = harvest_alpha
        client.get_json = get_json
        return SafeWqbSessionFacade(client, alias, role)


SUBMITTABLE_CHECK: dict[str, Any] = with_required_checks(
    {
        "checks": [
            {"name": "LOW_SHARPE", "result": "PASS"},
            {"name": "SELF_CORR", "result": "PASS"},
        ],
        "required_checks": ["LOW_SHARPE", "SELF_CORR"],
        "universe": "TOP3000",
        "sharpe": 1.8,
    }
)


class Env:
    def __init__(self, tmp_path: Path) -> None:
        accounts = {
            "schema_version": "1.0",
            "accounts": [
                {
                    "alias": RC,
                    "role": "research_consultant",
                    "tier1_sim_enabled": False,
                    "tier2_check_enabled": True,
                    "regions": ["USA"],
                    "default_universe": "TOP3000",
                    "default_delay": 1,
                    "daily_sim_quota": 100,
                },
                {
                    "alias": STD,
                    "role": "standard",
                    "tier1_sim_enabled": True,
                    "tier2_check_enabled": False,
                    "regions": ["USA"],
                    "default_universe": "TOP3000",
                    "default_delay": 1,
                    "daily_sim_quota": 100,
                },
            ],
        }
        yaml_path = tmp_path / "accounts.yaml"
        yaml_path.write_text(yaml.safe_dump(accounts), encoding="utf-8")
        self.budget = BudgetManager(tmp_path / "budget.sqlite", BUDGET_DEFAULTS)
        self.router = WQAccountRouter(yaml_path, self.budget)
        self.ledger = AppendOnlyLedger(tmp_path / "zone_c_ledger.sqlite", ZoneId.ZONE_C)
        self.ledger.initialize()
        self.mirror = WQZoneCLedgerMirror(self.ledger)
        self.brain = FakeBrain()
        roles = {RC: "research_consultant", STD: "standard"}
        self.runner = HeadlessGenomicRunner(
            self.router,
            lambda alias: self.brain.attach(alias, roles[alias], WQB_ROOT),
            self.budget,
            self.mirror,
            wqb_root=WQB_ROOT,
        )
        self.reports = tmp_path / "reports"
        self.engine = W05BaselineEngine(
            self.runner,
            wqb_root=WQB_ROOT,
            reports_dir=self.reports,
            datafield_palette=["close", "open", "volume"],
        )

    def feed(self, specs: list[WQCandidateSpec]) -> None:
        """Make the engine generate exactly ``specs`` for the next round."""
        self.engine.generate_candidates = lambda **_: list(specs)  # type: ignore[method-assign]


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def sim_slots_used(env: Env) -> float:
    return sum(s.usage_pct for s in env.budget.get_throttle_status() if s.resource_kind == "WQ_SIM")


# ------------------------------------------------------------------ required tests


def test_headless_runner_routes_tier1_to_standard_and_tier2_to_rc(env: Env) -> None:
    env.brain.check = SUBMITTABLE_CHECK
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier1_account == STD
    assert out.tier1_state is WQLifecycleState.METRIC_CHECKED
    assert out.tier2_result is not None
    assert out.tier2_result.account_alias == RC
    assert out.tier2_result.lifecycle_state is WQLifecycleState.SUBMITTABLE
    assert out.sim_slots_consumed == 2
    assert [a for a, m in env.brain.calls if m == "check_alpha"] == [RC]
    assert all(a == STD for a, m in env.brain.calls[:3])
    assert env.router.remaining_sim_quota(STD) == 99
    assert env.router.remaining_sim_quota(RC) == 99


def test_headless_runner_rejects_unguarded_client(env: Env) -> None:
    plain = MagicMock()
    plain._nosubmit_guarded = True  # a copied marker must not be trusted
    runner = HeadlessGenomicRunner(
        env.router, lambda alias: plain, env.budget, env.mirror, wqb_root=WQB_ROOT
    )
    with pytest.raises(PolicyViolationError):
        runner.run_batch([spec(3)], campaign_id="c1")
    plain.submit_simulation.assert_not_called()


def test_five_consecutive_failures_mark_family_dormant(env: Env) -> None:
    for n in range(2, 7):
        env.brain.tier1_fail[expr(n)] = ["LOW_SHARPE"]
        assert "fam" not in env.engine.dormant_families
        env.feed([spec(n)])
        env.engine.run_round(campaign_id="c1", round_num=n)
    assert "fam" in env.engine.dormant_families
    # same mutation class stays blocked; a changed class resumes
    assert env.engine._is_blocked(spec(9))
    assert not env.engine._is_blocked(spec(9, directive="decay"))


def test_four_failures_then_pass_does_not_mark_dormant(env: Env) -> None:
    for n in range(2, 6):
        env.brain.tier1_fail[expr(n)] = ["LOW_SHARPE"]
        env.feed([spec(n)])
        env.engine.run_round(campaign_id="c1", round_num=n)
    env.brain.check = SUBMITTABLE_CHECK
    env.feed([spec(7)])
    env.engine.run_round(campaign_id="c1", round_num=7)
    env.brain.tier1_fail[expr(8)] = ["LOW_SHARPE"]
    env.feed([spec(8)])
    env.engine.run_round(campaign_id="c1", round_num=8)
    assert env.engine.dormant_families == {}


def test_error_and_unverified_excluded_from_bandit_update(env: Env) -> None:
    env.brain.check = None  # Tier-2 unverifiable -> CHECK_UNVERIFIED
    env.brain.sim_fail.add(expr(4))  # Tier-1 ERROR
    env.feed([spec(3), spec(4)])
    summary = env.engine.run_round(campaign_id="c1", round_num=1)
    assert summary["state_counts"][WQLifecycleState.CHECK_UNVERIFIED.value] == 1
    assert summary["bandit_updates"] == 0
    assert env.engine.bandit_means == {}
    assert env.engine.elites == []
    # a verified failure does train it
    env.brain.tier1_fail[expr(5)] = ["LOW_SHARPE"]
    env.feed([spec(5)])
    assert env.engine.run_round(campaign_id="c1", round_num=2)["bandit_updates"] == 1
    assert env.engine.bandit_means


def test_submittable_generates_report_without_any_submit_call(env: Env) -> None:
    env.brain.check = SUBMITTABLE_CHECK
    env.feed([spec(3), spec(4)])
    summary = env.engine.run_round(campaign_id="camp/1", round_num=1)
    assert summary["state_counts"] == {WQLifecycleState.SUBMITTABLE.value: 2}  # no halt
    js = report_path(env.reports, "wq_submittable", "camp/1")
    md = js.with_suffix(".md")
    assert summary["submittable_reports"] == [str(md)] and summary["report_error"] is None
    assert len(summary["submittable"]) == 2
    text = md.read_text(encoding="utf-8")
    assert expr(3) in text and expr(4) in text and RC in text and "snapshot" in text
    assert '"account_alias": "wq_rc_main"' in js.read_text(encoding="utf-8")
    assert not [m for _, m in env.brain.calls if m.startswith("submit_a")]
    assert {m for _, m in env.brain.calls} <= {
        "submit_simulation",
        "poll",
        "harvest_alpha",
        "check_alpha",
    }


def test_a_later_run_of_the_campaign_keeps_earlier_successes(env: Env) -> None:
    env.brain.check = SUBMITTABLE_CHECK
    path = report_path(env.reports, "wq_submittable", "c1")
    for number in (3, 4):
        env.engine = W05BaselineEngine(env.runner, wqb_root=WQB_ROOT, reports_dir=env.reports)
        env.feed([spec(number)])
        env.engine.run_round(campaign_id="c1", round_num=number)
    found = json.loads(path.read_text(encoding="utf-8"))["submittable"]
    assert [entry["expression"] for entry in found] == [expr(3), expr(4)]


# ------------------------------------------------------------------ edge cases


@pytest.mark.parametrize("error", [BudgetExceededError("daily limit"), RuntimeError("lost")])
def test_success_survives_an_error_on_a_later_candidate(
    env: Env, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    env.brain.check = SUBMITTABLE_CHECK
    real = env.runner._tier1

    def tier1(candidate: WQCandidateSpec, *args: Any) -> Any:
        if candidate.expression != expr(3):
            raise error
        return real(candidate, *args)

    monkeypatch.setattr(env.runner, "_tier1", tier1)
    env.feed([spec(3), spec(4), spec(5)])
    summary = env.engine.run_round(campaign_id="c1", round_num=1)
    assert str(error) in summary["run_error"]
    assert (summary["candidates"], summary["sim_slots_consumed"]) == (3, 2)
    assert [entry["expression"] for entry in summary["submittable"]] == [expr(3)]
    saved = json.loads(Path(summary["submittable_reports"][0]).with_suffix(".json").read_text())
    assert [entry["expression"] for entry in saved["submittable"]] == [expr(3)]
    env.feed([spec(4)])  # nothing to keep: the error itself
    with pytest.raises(type(error)):
        env.engine.run_round(campaign_id="c1", round_num=2)


@pytest.mark.parametrize("case", ["poll", "ledger", "budget"])
def test_accepted_simulation_that_raises_is_counted_and_shown(
    env: Env, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The only candidate is lost, so there is no success that would keep the summary."""
    env.brain.check = SUBMITTABLE_CHECK

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise OSError("disk full")

    if case == "poll":
        attach = env.brain.attach

        def without_poll(*args: Any) -> SafeWqbSessionFacade:
            client = attach(*args)
            client._client.poll = fail
            return client

        monkeypatch.setattr(env.brain, "attach", without_poll)
    elif case == "ledger":
        monkeypatch.setattr(env.mirror, "record_evaluation", fail)
    else:
        reserve, calls = env.budget.reserve, []

        def limited(*args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 2:  # the consultant's own simulation after Tier-1
                raise BudgetExceededError("daily limit")
            return reserve(*args, **kwargs)

        monkeypatch.setattr(env.budget, "reserve", limited)
    env.feed([spec(3), spec(4)])
    summary = env.engine.run_round(campaign_id="c1", round_num=1)
    slots = {"poll": 1, "ledger": 2, "budget": 1}[case]
    assert summary["sim_slots_consumed"] == slots
    accepted = env.ledger.query_events(filters={"event_type": "WQ_SIM_ACCEPTED"})
    assert len(accepted) == slots
    (lost,) = summary["lost"]
    assert lost["expression"] == expr(3) and len(lost["locations"]) == slots
    assert bool(lost["metrics"]) is (case != "poll")
    text = "daily limit" if case == "budget" else "disk full"
    assert text in lost["error"] and text in summary["run_error"]
    assert summary["submittable"] == [] and summary["bandit_updates"] == 0
    assert env.engine.elites == []


def test_lint_failure_consumes_no_quota(env: Env) -> None:
    bad = WQCandidateSpec(
        "rank(ts_delta(close, 3)", {"region": "USA", "delay": 1}, None, "f", "w05_ga"
    )
    ok, issues, _ = env.runner.lint_and_canonicalize(bad)
    assert not ok and issues
    [out] = env.runner.run_batch([bad], campaign_id="c1")
    assert out.tier1_state is WQLifecycleState.GENERATED
    assert out.sim_slots_consumed == 0 and env.brain.calls == []


def test_cache_hit_reuses_tier1_and_never_grants_submittable(env: Env) -> None:
    env.brain.check = SUBMITTABLE_CHECK
    first, second = env.runner.run_batch([spec(3), spec(3)], campaign_id="c1")
    assert not first.cache_hit and first.sim_slots_consumed == 2
    assert second.cache_hit and second.sim_slots_consumed == 0
    assert second.tier1_state is WQLifecycleState.METRIC_CHECKED
    assert second.tier2_result is None
    assert len([1 for _, m in env.brain.calls if m == "submit_simulation"]) == 2


def test_tier1_failure_skips_tier2_and_queues_turnover_mutation(env: Env) -> None:
    env.brain.tier1_fail[expr(3)] = ["HIGH_TURNOVER"]
    env.feed([spec(3)])
    summary = env.engine.run_round(campaign_id="c1", round_num=1)
    assert summary["state_counts"] == {WQLifecycleState.CHECKS_FAIL.value: 1}
    assert not [1 for _, m in env.brain.calls if m == "check_alpha"]
    assert summary["directed_queue"] == 1
    queued = env.engine.directed_queue[0]
    assert (queued.genome or {})["directive"] == "decay"
    assert queued.expression.startswith("ts_decay_linear(")


def test_failed_simulation_releases_lease_and_is_not_cached(env: Env) -> None:
    env.brain.sim_fail.add(expr(3))
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier1_state is WQLifecycleState.SYNTAX_VALID
    assert "error" in out.tier1_metrics and out.sim_slots_consumed == 0
    assert sim_slots_used(env) == 0
    env.brain.sim_fail.clear()
    [retry] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert not retry.cache_hit and retry.tier1_state is WQLifecycleState.METRIC_CHECKED


def test_tier2_pending_check_is_not_submittable(env: Env) -> None:
    env.brain.check = {
        "checks": [{"name": "LOW_SHARPE", "result": "PENDING"}],
        "required_checks": ["LOW_SHARPE"],
    }
    env.feed([spec(3)])
    summary = env.engine.run_round(campaign_id="c1", round_num=1)
    assert WQLifecycleState.SUBMITTABLE.value not in summary["state_counts"]
    assert not list(env.reports.glob("*"))


def test_generate_candidates_merges_seeds_and_runs_offline(env: Env) -> None:
    seed = WQCandidateSpec(expr(11), {"region": "USA", "delay": 1}, None, "kn", "w1_knowledge")
    cands = env.engine.generate_candidates(round_num=1, n_candidates=4, extra_seeds=[seed])
    assert cands[0] == seed and len(cands) >= 5
    assert all(isinstance(c, WQCandidateSpec) for c in cands)
    again = env.engine.generate_candidates(round_num=1, n_candidates=4, extra_seeds=[seed])
    assert [c.expression for c in again] == [c.expression for c in cands]


def test_outcome_is_frozen_dataclass() -> None:
    fields = WQSimOutcome.__dataclass_fields__
    assert {"tier1_account", "cache_hit", "sim_slots_consumed", "tier2_result"} <= set(fields)


# ------------------------------------------------------------------ attempt-2 regressions


def _tier2_calls(env: Env) -> int:
    return len([1 for _, m in env.brain.calls if m == "check_alpha"])


def test_real_harvest_contract_string_metrics_clean_advances_to_tier2(env: Env) -> None:
    env.brain.string_metrics = True
    env.brain.check = SUBMITTABLE_CHECK
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier1_state is WQLifecycleState.METRIC_CHECKED
    assert out.tier2_result is not None and _tier2_calls(env) == 1


@pytest.mark.parametrize("string_metrics", [True, False])
def test_is_status_fail_blocks_tier1(env: Env, string_metrics: bool) -> None:
    env.brain.string_metrics = string_metrics
    env.brain.is_status[expr(3)] = {"fail": [{"name": "low_sharpe"}, "HIGH_TURNOVER"]}
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier1_state is WQLifecycleState.CHECKS_FAIL
    assert out.tier1_metrics["failed_checks"] == ["LOW_SHARPE", "HIGH_TURNOVER"]
    assert out.tier2_result is None and _tier2_calls(env) == 0


def test_provisional_pending_harvest_reaches_the_official_check(env: Env) -> None:
    env.brain.is_status[expr(3)] = {"pending": [{"name": "SELF_CORRELATION"}]}
    env.brain.check = SUBMITTABLE_CHECK
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier1_state is WQLifecycleState.METRIC_CHECKED
    assert out.tier1_metrics["pending_checks"] == ["SELF_CORRELATION"]
    assert "error" not in out.tier1_metrics and _tier2_calls(env) == 1


def test_is_status_error_blocks_tier1_and_is_unlearnable(env: Env) -> None:
    env.brain.string_metrics = True
    env.brain.is_status[expr(3)] = {"error": [{"name": "SELF_CORRELATION"}]}
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier1_state is WQLifecycleState.CHECKS_FAIL
    assert "error" in out.tier1_metrics
    assert out.tier2_result is None and _tier2_calls(env) == 0
    env.feed([spec(3)])
    summary = env.engine.run_round(campaign_id="c1", round_num=1)
    assert summary["bandit_updates"] == 0 and env.engine.bandit_means == {}


def test_garbage_string_metric_fails_closed(env: Env) -> None:
    env.brain.string_metrics = True
    original = env.brain.attach

    def attach(alias: str, role: str, root: Path) -> SafeWqbSessionFacade:
        facade = original(alias, role, root)
        inner = facade._client
        real = inner.harvest_alpha
        inner.harvest_alpha = lambda a: {
            **real(a),
            "metrics": {**real(a)["metrics"], "Sharpe": "nan"},
        }
        return facade

    env.brain.attach = attach  # type: ignore[method-assign]
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier1_state is WQLifecycleState.CHECKS_FAIL and _tier2_calls(env) == 0


@pytest.mark.parametrize(
    "tier2_check",
    [
        {
            "checks": [{"name": "LOW_SHARPE", "result": "PENDING"}],
            "required_checks": ["LOW_SHARPE"],
        },
        {
            "checks": [{"name": "SELF_CORR", "result": "PASS"}],
            "required_checks": ["SELF_CORR"],
            "requires_submit_only_check": True,
        },
    ],
)
def test_undetermined_checks_do_not_train_or_wipe_streak(
    env: Env, tier2_check: dict[str, Any]
) -> None:
    env.brain.tier1_fail[expr(2)] = ["LOW_SHARPE"]
    env.feed([spec(2)])
    env.engine.run_round(campaign_id="c1", round_num=1)
    streak_before = dict(env.engine._streak)
    env.engine.bandit_means.clear()
    env.engine.bandit_counts.clear()
    env.brain.check = with_required_checks(tier2_check)
    env.feed([spec(3)])
    summary = env.engine.run_round(campaign_id="c1", round_num=2)
    assert set(summary["state_counts"]) <= {
        WQLifecycleState.CHECKS_PENDING.value,
        WQLifecycleState.UNVERIFIABLE_WITHOUT_SUBMIT.value,
    }
    assert summary["bandit_updates"] == 0
    assert env.engine.bandit_means == {} and env.engine.elites == []
    assert env.engine._streak == streak_before


def test_safe_facade_subclass_is_rejected_before_any_call(env: Env) -> None:
    class Sub(SafeWqbSessionFacade):
        pass

    real = env.brain.attach(STD, "standard", WQB_ROOT)
    sub = Sub(real._client, STD, "standard")
    runner = HeadlessGenomicRunner(
        env.router, lambda alias: sub, env.budget, env.mirror, wqb_root=WQB_ROOT
    )
    with pytest.raises(PolicyViolationError):
        runner.run_batch([spec(3)], campaign_id="c1")
    assert env.brain.calls == [] and sim_slots_used(env) == 0


@pytest.mark.parametrize("bad", ["", "   "])
def test_blank_progress_url_is_a_sim_failure(env: Env, bad: str) -> None:
    env.brain.progress[expr(3)] = bad
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert "error" in out.tier1_metrics and sim_slots_used(env) == 0


def test_resumed_mutation_class_can_go_dormant_again(env: Env) -> None:
    for n in range(2, 7):
        env.brain.tier1_fail[expr(n)] = ["LOW_SHARPE"]
        env.feed([spec(n)])
        env.engine.run_round(campaign_id="c1", round_num=n)
    assert env.engine._is_blocked(spec(9))
    for n in range(10, 15):
        env.brain.tier1_fail[expr(n)] = ["LOW_SHARPE"]
        assert not env.engine._is_blocked(spec(n, directive="decay"))
        env.feed([spec(n, directive="decay")])
        env.engine.run_round(campaign_id="c1", round_num=n)
    assert env.engine._is_blocked(spec(20, directive="decay"))
    assert env.engine._is_blocked(spec(21))


# ------------------------------------------------------------------ UD-04 fallback markers

_FALLBACK_BASE: dict[str, Any] = {
    "checks": [{"name": "LOW_SHARPE", "result": "PASS"}],
    "required_checks": ["LOW_SHARPE"],
}

FALLBACK_PAYLOADS: list[dict[str, Any]] = [
    {
        **_FALLBACK_BASE,
        "is_summary_fallback": True,
        "source": "FALLBACK",
        "fallback_reason": "PASS 6 capping",
    },
    {**_FALLBACK_BASE, "is_summary_fallback": True},
    {**_FALLBACK_BASE, "source": "FALLBACK"},
    {**_FALLBACK_BASE, "source": "fallback"},
    {**_FALLBACK_BASE, "summary_fallback": "true"},
    {**_FALLBACK_BASE, "fallback": 1},
    {**_FALLBACK_BASE, "fallback_reason": "PASS 6 capping"},
    {**_FALLBACK_BASE, "meta": {"is_summary_fallback": True}},
]


def _wq_check_rows(env: Env) -> list[dict[str, Any]]:
    return env.ledger.query_events(table="wq_checks")


@pytest.mark.parametrize("payload", FALLBACK_PAYLOADS)
def test_run_batch_fallback_marker_is_check_unverified(env: Env, payload: dict[str, Any]) -> None:
    env.brain.check = payload
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier2_result is not None
    assert out.tier2_result.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
    assert out.tier2_result.check_snapshot.source == "FALLBACK"
    rows = _wq_check_rows(env)
    assert [(r["source"], r["status"]) for r in rows] == [
        ("FALLBACK", WQLifecycleState.CHECK_UNVERIFIED.value)
    ]


@pytest.mark.parametrize("payload", FALLBACK_PAYLOADS)
def test_run_round_fallback_marker_never_submittable_nor_trains(
    env: Env, payload: dict[str, Any]
) -> None:
    env.brain.tier1_fail[expr(2)] = ["LOW_SHARPE"]
    env.feed([spec(2)])
    env.engine.run_round(campaign_id="c1", round_num=1)
    streak_before = dict(env.engine._streak)
    env.engine.bandit_means.clear()
    env.engine.bandit_counts.clear()
    env.brain.check = payload
    env.feed([spec(3)])
    summary = env.engine.run_round(campaign_id="c1", round_num=2)
    assert summary["state_counts"] == {WQLifecycleState.CHECK_UNVERIFIED.value: 1}
    assert WQLifecycleState.SUBMITTABLE.value not in summary["state_counts"]
    assert summary["submittable"] == [] and summary["submittable_reports"] == []
    assert summary["bandit_updates"] == 0
    assert env.engine.bandit_means == {} and env.engine.elites == []
    assert env.engine._streak == streak_before
    assert not list(env.reports.glob("*"))
    last = _wq_check_rows(env)[-1]
    assert last["source"] == "FALLBACK"
    assert last["status"] == WQLifecycleState.CHECK_UNVERIFIED.value


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"source": "OFFICIAL", "is_summary_fallback": False},
        {"source": "official", "is_summary_fallback": False, "fallback_reason": None},
    ],
)
def test_clean_official_payload_still_submittable(env: Env, extra: dict[str, Any]) -> None:
    env.brain.check = {**SUBMITTABLE_CHECK, **extra}
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier2_result is not None
    assert out.tier2_result.lifecycle_state is WQLifecycleState.SUBMITTABLE
    assert out.tier2_result.check_snapshot.source == "OFFICIAL"
    [row] = _wq_check_rows(env)
    assert row["source"] == "OFFICIAL" and row["status"] == WQLifecycleState.SUBMITTABLE.value


# ------------------------------------------------ UD-04 traversal robustness (no RecursionError)

_DEEP = 2000


def _deep_dict(leaf: object, depth: int = _DEEP) -> dict[str, Any]:
    node: dict[str, Any] = {"leaf": leaf}
    for _ in range(depth):
        node = {"n": node}
    return node


def _deep_list(leaf: object, depth: int = _DEEP) -> list[Any]:
    node: list[Any] = [leaf]
    for _ in range(depth):
        node = [node]
    return node


def _cyclic_dict(marker: bool) -> dict[str, Any]:
    d: dict[str, Any] = {}
    d["self"] = d
    if marker:
        d["is_summary_fallback"] = True
    return d


def _cyclic_list(marker: bool) -> list[Any]:
    lst: list[Any] = []
    lst.append(lst)
    if marker:
        lst.append({"source": "FALLBACK"})
    return lst


def test_marker_scan_cycles_terminate_and_detect() -> None:
    assert has_fallback_marker(_cyclic_dict(False)) is False
    assert has_fallback_marker(_cyclic_dict(True)) is True
    assert has_fallback_marker({"meta": _cyclic_list(False)}) is False
    assert has_fallback_marker({"meta": _cyclic_list(True)}) is True
    a: dict[str, Any] = {}
    b: dict[str, Any] = {"a": a}
    a["b"] = b
    a["z"] = {"fallback": "maybe"}
    assert has_fallback_marker(b) is True


def test_marker_scan_shared_reference_not_mistaken_for_cycle() -> None:
    shared = {"fallback": True}
    assert has_fallback_marker({"x": [shared, shared], "y": shared}) is True
    clean = {"fallback": False}
    assert has_fallback_marker({"x": [clean, clean], "y": clean}) is False


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (_deep_dict({"is_summary_fallback": True}), True),
        (_deep_dict({"source": "FALLBACK"}), True),
        (_deep_dict({"fallback": "maybe"}), True),
        (_deep_dict({"is_summary_fallback": False}), False),
        (_deep_list({"source": "FALLBACK"}, 1500), True),
        (_deep_list({"is_summary_fallback": False}, 1500), False),
        (_deep_list({"fallback": "maybe"}, 1500), True),
    ],
)
def test_marker_scan_deep_nesting_no_recursion_error(payload: object, expected: bool) -> None:
    assert has_fallback_marker(payload) is expected


@pytest.mark.parametrize(
    "payload",
    [
        {**_FALLBACK_BASE, "fallback": "maybe"},
        {**_FALLBACK_BASE, "meta": _deep_dict({"is_summary_fallback": True})},
        {**_FALLBACK_BASE, "meta": _deep_list({"source": "FALLBACK"}, 1500)},
        {**_FALLBACK_BASE, "meta": _cyclic_dict(True)},
        {**_FALLBACK_BASE, "meta": _cyclic_list(True)},
    ],
)
def test_run_batch_pathological_fallback_payload_fails_closed(
    env: Env, payload: dict[str, Any]
) -> None:
    env.brain.check = payload
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier2_result is not None
    assert out.tier2_result.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
    assert out.tier2_result.check_snapshot.source == "FALLBACK"
    assert [(r["source"], r["status"]) for r in _wq_check_rows(env)] == [
        ("FALLBACK", WQLifecycleState.CHECK_UNVERIFIED.value)
    ]


def test_run_batch_deep_clean_official_payload_stays_submittable(env: Env) -> None:
    env.brain.check = {**SUBMITTABLE_CHECK, "meta": _deep_dict({"is_summary_fallback": False})}
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert out.tier2_result is not None
    assert out.tier2_result.lifecycle_state is WQLifecycleState.SUBMITTABLE


def test_an_exhausted_consultant_gets_no_extra_simulation(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.brain.check = SUBMITTABLE_CHECK
    env.router.read_usage_from(lambda alias: 100 if alias == RC else 0)
    [out] = env.runner.run_batch([spec(3)], campaign_id="c1")
    assert [a for a, m in env.brain.calls if m == "submit_simulation"] == [STD]
    assert out.sim_slots_consumed == 1 and out.tier2_result is not None
    assert out.tier2_result.lifecycle_state is WQLifecycleState.CHECK_UNVERIFIED
    assert "daily simulations" in out.tier1_metrics["error"]
