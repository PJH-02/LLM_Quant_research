"""Tests for Zone C knowledge seeding and official failure routing."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.headless_runner import WQCandidateSpec
from core.contracts import CliProvider, JobStatus, ZoneId
from core.exceptions import BudgetExceededError, CliQuotaExhaustedError
from core.model_gateway import ModelGateway
from core.schemas import JobResult
from silos.worldquant.failure_diagnosis import W1FailureDiagnoser
from silos.worldquant.judge import WQEvaluationResult, evaluate_tier2_submission_checks
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from silos.worldquant.w1_seeder import (
    W1KnowledgeSeeder,
    ZoneIsolationFilterError,
    filter_public_atoms_for_wq,
    validate_generator_grammar,
)

SKILL_DIR = Path(__file__).resolve().parents[2] / "skills" / "wq"


@pytest.fixture
def gateway() -> MagicMock:
    model = MagicMock(spec=ModelGateway)
    model.select_route.return_value = (CliProvider.CODEX, "test-model", "low")
    model._budget = MagicMock()
    model._budget.reserve.return_value.reservation_id = "w1-test-reservation"
    return model


def public_atom() -> dict[str, Any]:
    return {
        "atom_id": "A-001",
        "pool": "A",
        "source_type": "public_literature",
        "claim": "Liquidity constraints can amplify price moves.",
    }


def draft(**overrides: Any) -> dict[str, Any]:
    return {
        "economic_idea": "Relative volume can identify pressure.",
        "fields": ["volume"],
        "operators": ["rank", "ts_mean", "ts_zscore"],
        "expression_template": "rank(ts_zscore(ts_mean(volume, {short}), {long}))",
        "parameter_slots": {"short": [2, 3, 4], "long": [10, 20, 30, 40]},
        "expected_behavior": "Increase weight when relative volume increases.",
        "family": "relative_volume",
        "source_atom_ids": ["A-001"],
    } | overrides


def propose(gateway: MagicMock, *atoms: dict[str, Any]) -> list[WQCandidateSpec]:
    seeder = W1KnowledgeSeeder(gateway, MagicMock(spec=WQZoneCLedgerMirror), SKILL_DIR)
    return seeder.propose_templates(
        region="USA",
        universe="TOP3000",
        delay=1,
        public_atoms=list(atoms),
        allowed_fields={"volume", "close"},
        allowed_ops={"rank", "ts_mean", "ts_zscore"},
        recent_families=["old_family"],
        campaign_id="wq-test",
        field_categories={"volume": "liquidity", "close": "price"},
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"own_experiment_id": "test"},
        {"notes": [{"OwnSharpe": 0.5}, {"own_calmar": 0.2}]},
        {"provenance": {"data_zone": "Zone B"}},
        {"tags": ["public", "sealed"]},
        {"evidence_scope": "own"},
        {"source": {"private_metrics": False}},
        {"source": {"is_public": False}},
        {"evidence_scope": {"origin": "OWN_EXPERIMENT"}},
        {"tags": ["origin: private research"]},
        {"metrics": [{"derived_from_own_pnl": True}]},
        {"visibility": "LOCAL"},
    ],
)
def test_filter_rejects_own_experiment_atoms(gateway: MagicMock, extra: dict[str, Any]) -> None:
    valid = public_atom()
    filtered = filter_public_atoms_for_wq([valid])
    assert filtered == [valid] and filtered[0] is not valid
    with pytest.raises(ZoneIsolationFilterError):
        propose(gateway, valid, valid | extra)
    gateway.execute_job.assert_not_called()


def test_filter_requires_explicit_public_literature_in_pool_a() -> None:
    assert (
        filter_public_atoms_for_wq(
            [
                {"atom_id": "A-1", "pool": "A", "source_type": "paper"},
                {"atom_id": "B-1", "pool": "B", "source_type": "public_literature"},
                {"atom_id": "A-2", "pool": "A", "source_type": "interview", "public": True},
            ]
        )
        == []
    )
    public = {
        "mechanism_id": "m1",
        "pool": "A",
        "source_type": "paper",
        "visibility": "PUBLIC",
        "source_zone": "ZONE_A",
        "source": "Doe (2017), Section 2",
    }
    assert filter_public_atoms_for_wq([public]) == [public]


@pytest.mark.parametrize(
    "invalid",
    [
        draft(fields=["fake_magic_field"]),
        draft(operators=["invented_rank"]),
        draft(
            expression_template="rank(fake_magic_field) + {window}", parameter_slots={"window": [5]}
        ),
        draft(
            expression_template="invented_rank(volume, {window})", parameter_slots={"window": [5]}
        ),
        draft(parameter_slots={"short": ["close"], "long": [20]}),
        draft(source_atom_ids=["invented-atom"]),
    ],
)
def test_w1_seeder_rejects_hallucinated_field_or_operator(
    gateway: MagicMock,
    invalid: dict[str, Any],
) -> None:
    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK, artifact={"templates": [invalid]}
    )
    assert propose(gateway, public_atom()) == []


def test_w1_seeder_validates_and_expands_template_slots(gateway: MagicMock) -> None:
    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK, artifact={"templates": [draft()]}
    )
    candidates = propose(gateway, public_atom())
    assert len(candidates) == 8
    assert len({candidate.expression for candidate in candidates}) == 8
    for candidate in candidates:
        assert isinstance(candidate, WQCandidateSpec)
        assert candidate.family == "relative_volume"
        assert candidate.source_tag == "w1_knowledge"
        assert candidate.genome is not None
        assert candidate.genome["source_atom_ids"] == ["A-001"]
        assert candidate.genome["economic_idea"] == draft()["economic_idea"]
        assert candidate.settings == {"region": "USA", "universe": "TOP3000", "delay": 1}
    job, prompt, schema = gateway.execute_job.call_args.args
    assert job.zone is ZoneId.ZONE_C and job.task_id == "WQ_TEMPLATE"
    assert job.budget_reservation_id == "w1-test-reservation"
    assert "A-001" in prompt and "old_family" in prompt
    response = json.dumps({"status": "OK", "artifact": {"templates": [draft()]}})
    parsed, error = ModelGateway._parse(job, response, schema, "test-sha")
    assert not error and parsed is not None and parsed.status is JobStatus.OK
    response = json.dumps({"status": "OK", "artifact": {"templates": [draft(extra_field=True)]}})
    parsed, error = ModelGateway._parse(job, response, schema, "test-sha")
    assert parsed is None and "schema validation failed" in error


@pytest.mark.parametrize("use_fallback", [False, True])
def test_grammar_rejects_too_many_categories_depth_and_malformed_expressions(
    monkeypatch: pytest.MonkeyPatch,
    use_fallback: bool,
) -> None:
    if use_fallback:

        def no_external_parser(name: str) -> Any:
            raise FileNotFoundError(name)

        monkeypatch.setattr(module_guard, "load_pure_module", no_external_parser)

    def validate(expression: str) -> list[str]:
        return validate_generator_grammar(
            expression,
            allowed_fields={"close", "volume", "earnings"},
            allowed_ops={"rank", "ts_mean", "add", "divide", "max", "abs"},
            field_categories={"close": "price", "volume": "liquidity", "earnings": "fundamental"},
        )

    assert not validate("rank(ts_mean(close, 5))")
    assert not validate("rank(divide(close, max(abs(volume), 0.001)))")
    assert any("categories" in issue for issue in validate("rank(add(close, volume, earnings))"))
    assert any("depth" in issue for issue in validate("rank(" * 30 + "close" + ")" * 30))
    assert validate("rank(close) trailing")
    assert validate("rank(close, window=5)")
    assert any("denominator" in issue for issue in validate("rank(divide(close, volume))"))


def official_result(
    checks: dict[str, str],
    *,
    attempt: int = 1,
    fallback: bool = False,
) -> WQEvaluationResult:
    evaluation = evaluate_tier2_submission_checks(
        "alpha-one",
        "rc-one",
        "research_consultant",
        {
            "checks": [{"name": name, "result": status} for name, status in checks.items()],
            "required_checks": list(checks),
            "region": "USA",
            "universe": "TOP3000",
            "delay": 1,
        },
        is_summary_fallback=fallback,
    )
    checked_at = f"2026-01-01T00:00:{attempt:02d}Z"
    return replace(
        evaluation,
        checked_at_utc=checked_at,
        check_snapshot=evaluation.check_snapshot.model_copy(update={"checked_at": checked_at}),
    )


@pytest.mark.parametrize("turnover_check", ["TURNOVER_FAIL", "HIGH_TURNOVER", "LOW_TURNOVER"])
def test_failure_diagnoser_routes_turnover_without_llm_call(
    gateway: MagicMock,
    turnover_check: str,
) -> None:
    result = W1FailureDiagnoser(gateway, SKILL_DIR).diagnose(
        official_result({turnover_check: "FAIL"}),
        campaign_id="wq-test",
    )
    assert result["action"] == "DELEGATE_DIRECTED_MUTATION"
    gateway.execute_job.assert_not_called()


@pytest.mark.parametrize("status", ["ERROR", "UNVERIFIED", "PENDING"])
def test_failure_diagnoser_ignores_check_unverified_from_learning(
    gateway: MagicMock,
    status: str,
) -> None:
    diagnoser = W1FailureDiagnoser(gateway, SKILL_DIR)
    for _ in range(2):
        result = diagnoser.diagnose(
            official_result(
                {"LOW_SHARPE": "FAIL", "HIGH_TURNOVER": "FAIL", "CHECK_PENDING": status}
            ),
            campaign_id="wq-test",
        )
        assert result["action"] == "RETRY_TECHNICAL_CHECK"
        assert result["include_in_learning"] is False
    assert (
        diagnoser.diagnose(
            official_result({"LOW_SHARPE": "FAIL"}),
            campaign_id="wq-test",
        )["action"]
        == "DEFER"
    )
    gateway.execute_job.assert_not_called()


def test_diagnosis_retries_fallback_and_submission_only_snapshots(gateway: MagicMock) -> None:
    diagnoser = W1FailureDiagnoser(gateway, SKILL_DIR)
    for result in (
        official_result({"LOW_SHARPE": "FAIL"}, fallback=True),
        official_result({"LOW_SHARPE": "FAIL", "UNVERIFIABLE_WITHOUT_SUBMIT": "UNVERIFIED"}),
    ):
        assert diagnoser.diagnose(result, campaign_id="wq-test") == {
            "action": "RETRY_TECHNICAL_CHECK",
            "include_in_learning": False,
        }
    gateway.execute_job.assert_not_called()


@pytest.mark.parametrize("error", [BudgetExceededError("test"), CliQuotaExhaustedError("all")])
def test_w1_quota_fallback(gateway: MagicMock, error: Exception) -> None:
    gateway.execute_job.side_effect = error
    assert propose(gateway, public_atom()) == []
    diagnoser = W1FailureDiagnoser(gateway, SKILL_DIR)
    assert (
        diagnoser.diagnose(official_result({"LOW_FITNESS": "FAIL"}), campaign_id="wq-test")[
            "action"
        ]
        == "DEFER"
    )
    assert (
        diagnoser.diagnose(
            official_result({"LOW_FITNESS": "FAIL"}, attempt=2), campaign_id="wq-test"
        )["action"]
        == "DEFER"
    )
    assert gateway.execute_job.call_count == 2


@pytest.mark.parametrize("check", ["LOW_SHARPE", "LOW_FITNESS", "SELF_CORRELATION"])
def test_failure_diagnoser_models_only_distinct_repeated_official_failures(
    gateway: MagicMock,
    check: str,
) -> None:
    proposal: dict[str, Any] = {
        "action": "MutationClassProposal",
        "mutation_class": "feature_family",
        "reason": "New data",
    }
    gateway.execute_job.return_value = JobResult(status=JobStatus.OK, artifact=proposal)
    diagnoser = W1FailureDiagnoser(gateway, SKILL_DIR)
    first = official_result({check: "FAIL"})
    for campaign in ("wq-test", "wq-test", "another-campaign"):
        assert diagnoser.diagnose(first, campaign_id=campaign)["action"] == "DEFER"
    gateway.execute_job.assert_not_called()
    assert (
        diagnoser.diagnose(official_result({check: "FAIL"}, attempt=2), campaign_id="wq-test")
        == proposal
    )
    gateway.execute_job.assert_called_once()
    job, prompt, _ = gateway.execute_job.call_args.args
    assert job.zone is ZoneId.ZONE_C and job.task_id == "WQ_FAILURE_DIAGNOSIS"
    context = json.loads(prompt.rsplit("\n", 1)[-1])
    assert context["failed_checks"] == [check]
