"""Tests for Zone C knowledge seeding and official failure routing."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.headless_runner import WQCandidateSpec
from core.contracts import CliProvider, JobStatus, SiloId, ZoneId
from core.exceptions import BudgetExceededError, CliQuotaExhaustedError, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from core.schemas import JobResult
from registry.ledger import AppendOnlyLedger
from research.knowledge.atom_loader import KnowledgeAtom
from research.knowledge.fts_store import FTSKnowledgeStore
from silos.worldquant.failure_diagnosis import W1FailureDiagnoser
from silos.worldquant.judge import WQEvaluationResult, evaluate_tier2_submission_checks
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from silos.worldquant.w1_seeder import (
    W1KnowledgeSeeder,
    WQTemplateDraft,
    ZoneIsolationFilterError,
    draft_to_candidates,
    filter_public_atoms_for_wq,
    validate_generator_grammar,
)
from skills.wq import WQ_FAILURE_DIAGNOSIS, WQ_TEMPLATE, load_skill
from tests.wq_official import with_required_checks

SKILL_DIR = Path(__file__).resolve().parents[2] / "skills" / "wq"


@pytest.fixture
def gateway() -> MagicMock:
    model = MagicMock(spec=ModelGateway)
    model._silo = SiloId.WQ
    model._ledger = None
    model._transcript_dir = SKILL_DIR / "zone_c" / "transcripts"
    model._default_timeout = 137.0
    model.select_route.return_value = (CliProvider.CODEX, "test-model", "low")
    model.budget = MagicMock()
    model.budget.reserve.return_value.reservation_id = "w1-test-reservation"
    return model


def public_atom() -> dict[str, Any]:
    return {
        "atom_id": "A-001",
        "pool": "A",
        "source_type": "public_literature",
        "body_text": "Liquidity constraints can amplify price moves.",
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


def propose(
    gateway: MagicMock,
    *atoms: dict[str, Any],
    mirror: WQZoneCLedgerMirror | None = None,
) -> list[WQCandidateSpec]:
    seeder = W1KnowledgeSeeder(gateway, mirror, SKILL_DIR)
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
    assert (
        filtered == [{key: valid[key] for key in ("atom_id", "pool", "body_text")}]
        and filtered[0] is not valid
    )
    with pytest.raises(ZoneIsolationFilterError):
        propose(gateway, valid, valid | extra)
    gateway.execute_job.assert_not_called()


def test_filter_requires_explicit_public_literature_in_pool_a(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="silos.worldquant.w1_seeder")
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
    assert filter_public_atoms_for_wq([public]) == [
        {"atom_id": "m1", "pool": "A", "source_locator": "Doe (2017), Section 2"}
    ]
    assert any("3" in record.message for record in caplog.records)


@pytest.fixture
def canonical_atom() -> KnowledgeAtom:
    return KnowledgeAtom(
        atom_id="A-001",
        pool="A",
        name="Liquidity constraints",
        claim_type="theoretical",
        source_locator="Doe (2017), Section 2",
        source_family="market_microstructure",
        evidence_scope={"market": "equities"},
        transfer_status="dev_supported",
        contradictory_evidence=["exp-42 failed"],
        is_public_literature=True,
        body_text="Liquidity constraints amplify price moves.",
        raw_payload={"lesson_ids": ["exp-42"]},
    )


@pytest.mark.parametrize("through_fts", [False, True])
def test_canonical_public_provenance_reaches_seeder(
    gateway: MagicMock,
    canonical_atom: KnowledgeAtom,
    tmp_path: Path,
    through_fts: bool,
) -> None:
    atom = canonical_atom.model_dump()
    if through_fts:
        manifest = tmp_path / "knowledge" / "manifest.yaml"
        manifest.parent.mkdir()
        manifest.write_text(
            "entries:\n- path: knowledge/public.yaml\n  doc_type: KNOWLEDGE\n"
            "  researcher_indexable: true\n",
            encoding="utf-8",
        )
        store = FTSKnowledgeStore(tmp_path / "knowledge.sqlite", manifest)
        store.initialize()
        store.index_atoms([canonical_atom], source_path=Path("knowledge/public.yaml"))
        (atom,) = store.search("liquidity", public_only_for_wq=True)
    safe = {
        key: atom[key]
        for key in (
            "atom_id",
            "pool",
            "name",
            "claim_type",
            "source_locator",
            "source_family",
            "body_text",
        )
    }
    assert filter_public_atoms_for_wq([atom]) == [safe]
    assert filter_public_atoms_for_wq([atom | {"is_public_literature": False}]) == []
    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK,
        artifact={"templates": [draft()]},
    )
    assert len(propose(gateway, atom)) == 8
    prompt = gateway.execute_job.call_args.args[1]
    assert json.loads(prompt.rsplit("\n", 1)[-1])["public_atoms"] == [safe]


def test_atom_projection_removes_experiment_state_and_performance(gateway: MagicMock) -> None:
    own_derived = {
        "transfer_status": "dev_supported",
        "lesson_ids": ["marker"],
        "source_experiment_id": "marker",
        "experiment_ids": ["marker"],
        "run_id": "marker",
        "campaign_id": "marker",
        "contradictory_evidence": ["exp-42 own run failed"],
        "suspect_reason": "marker",
        "raw_payload": {"backtest_sharpe": 9.1},
        "backtest_sharpe": 9.1,
        "pnl": 83.5,
        "ownsharpe": 4.0,
        "evidence_scope": {"market": "equity", "nested": {"pnl": 3}},
    }
    atom = public_atom() | own_derived
    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK,
        artifact={"templates": [draft()]},
    )
    assert len(propose(gateway, atom)) == 8
    prompt = gateway.execute_job.call_args.args[1]
    assert json.loads(prompt.rsplit("\n", 1)[-1])["public_atoms"] == [
        {"atom_id": "A-001", "pool": "A", "body_text": atom["body_text"]},
    ]


def test_deep_atom_fails_with_zone_error() -> None:
    nested: Any = "paper"
    for _ in range(3000):
        nested = [nested]
    with pytest.raises(ZoneIsolationFilterError):
        filter_public_atoms_for_wq([public_atom() | {"extra": nested}])


def test_runtime_imports_from_outside_repo(tmp_path: Path) -> None:
    process = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            "-c",
            "import silos.worldquant.w1_seeder; import silos.worldquant.failure_diagnosis",
        ],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert process.returncode == 0, process.stderr


def test_default_skill_loading_outside_repo(
    gateway: MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK,
        artifact={"templates": [draft()]},
    )
    seeder = W1KnowledgeSeeder(gateway)
    assert seeder.propose_templates(
        region="USA",
        universe="TOP3000",
        delay=1,
        public_atoms=[public_atom()],
        allowed_fields={"volume"},
        allowed_ops={"rank", "ts_mean", "ts_zscore"},
        recent_families=[],
        campaign_id="wq-test",
    )
    template_prompt = gateway.execute_job.call_args.args[1]
    assert template_prompt.startswith(load_skill(SKILL_DIR, WQ_TEMPLATE).rstrip())

    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK,
        artifact={"action": "DEFER", "reason": "Insufficient evidence"},
    )
    diagnoser = W1FailureDiagnoser(gateway)
    for attempt in (1, 2):
        diagnoser.diagnose(
            official_result({"LOW_FITNESS": "FAIL"}, attempt=attempt),
            campaign_id="wq-test",
            family="liquidity",
        )
    diagnosis_prompt = gateway.execute_job.call_args.args[1]
    assert diagnosis_prompt.startswith(load_skill(SKILL_DIR, WQ_FAILURE_DIAGNOSIS).rstrip())


@pytest.mark.parametrize(
    ("silo", "ledger_zone", "transcript_zone"),
    [
        (SiloId.CR, None, "zone_c"),
        (SiloId.WQ, ZoneId.ZONE_A, "zone_c"),
        (SiloId.WQ, None, "zone_a"),
        (SiloId.WQ, None, "unscoped"),
        (SiloId.WQ, ZoneId.ZONE_C, "zone_b"),
        (SiloId.WQ, ZoneId.ZONE_C, "zone_c_zone_a"),
    ],
)
def test_gateway_rejects_wrong_silo_or_zone_before_call(
    gateway: MagicMock,
    tmp_path: Path,
    silo: SiloId,
    ledger_zone: ZoneId | None,
    transcript_zone: str,
) -> None:
    gateway._silo = silo
    gateway._ledger = MagicMock(zone=ledger_zone) if ledger_zone is not None else None
    gateway._transcript_dir = tmp_path / transcript_zone / "transcripts"
    with pytest.raises(ZoneAccessDeniedError):
        propose(gateway, public_atom())
    gateway.select_route.assert_not_called()
    gateway.execute_job.assert_not_called()


def test_seeder_records_zone_c_provenance(gateway: MagicMock, tmp_path: Path) -> None:
    ledger = AppendOnlyLedger(tmp_path / "zone_c.sqlite", ZoneId.ZONE_C)
    ledger.initialize()
    mirror = WQZoneCLedgerMirror(ledger)
    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK,
        artifact={"templates": [draft()]},
    )
    other_atom = public_atom() | {"atom_id": "A-002"}
    assert len(propose(gateway, public_atom(), other_atom, mirror=mirror)) == 8
    (event,) = ledger.query_events(filters={"event_type": "WQ_SKILL_PROVENANCE"})
    assert event["silo"] == "WQ" and event["visibility"] == "ZONE_C"
    payload = json.loads(event["payload_json"])
    assert payload["source_atom_ids"] == ["A-001"]
    assert payload["input_atom_ids"] == ["A-001", "A-002"]
    job = gateway.execute_job.call_args.args[0]
    assert event["correlation_id"] == job.job_id
    assert event["policy_version"] == job.skill_version
    gateway.execute_job.side_effect = CliQuotaExhaustedError("all")
    assert propose(gateway, public_atom(), mirror=mirror) == []
    events = ledger.query_events(filters={"event_type": "WQ_SKILL_PROVENANCE"})
    assert {json.loads(event["payload_json"])["outcome"] for event in events} == {
        "PROPOSED",
        "DEFER",
    }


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
    assert gateway.budget.reserve.call_args.args[0].session_wall_sec == 137.0
    assert "A-001" in prompt and "old_family" in prompt
    for rule in (
        "reverse",
        "0.00000001",
        "not_equal",
        "uncategorized",
        "trailing",
        "5-3000",
        "제출",
        "scientific notation",
        "max(abs(x)",
        "add(abs(x)",
    ):
        assert rule in prompt
    gateway.select_route.assert_called_once_with("RESEARCHER")
    assert "exclude_family" not in gateway.execute_job.call_args.kwargs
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
            allowed_ops={"rank", "ts_mean", "add", "divide", "max", "abs", "power"},
            field_categories={"close": "price", "volume": "liquidity", "earnings": "fundamental"},
        )

    assert not validate("rank(ts_mean(close, 5))")
    assert not validate("rank(divide(close, max(abs(volume), 0.001)))")
    assert any("categories" in issue for issue in validate("rank(add(close, volume, earnings))"))
    assert any("depth" in issue for issue in validate("rank(" * 30 + "close" + ")" * 30))
    assert validate("rank(close) trailing")
    assert validate("rank(close, window=5)")
    assert validate("rank(close,)")
    assert validate("rank(close ** 2)")
    assert any("denominator" in issue for issue in validate("rank(divide(close, volume))"))


def official_result(
    checks: dict[str, str],
    *,
    attempt: int = 1,
    fallback: bool = False,
) -> WQEvaluationResult:
    payload = {
        "checks": [{"name": name, "result": status} for name, status in checks.items()],
        "required_checks": list(checks),
        "region": "USA",
        "universe": "TOP3000",
        "delay": 1,
    }
    if "FAIL" not in checks.values():
        payload = with_required_checks(payload)
    evaluation = evaluate_tier2_submission_checks(
        "alpha-one",
        "rc-one",
        "research_consultant",
        payload,
        is_summary_fallback=fallback,
        self_corr=0.1,
        prod_corr=0.1,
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
            family="liquidity",
        )
        assert result["action"] == "RETRY_TECHNICAL_CHECK"
        assert result["include_in_learning"] is False
    assert (
        diagnoser.diagnose(
            official_result({"LOW_SHARPE": "FAIL"}),
            campaign_id="wq-test",
            family="liquidity",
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
        diagnoser.diagnose(
            official_result({"LOW_FITNESS": "FAIL"}),
            campaign_id="wq-test",
            family="liquidity",
        )["action"]
        == "DEFER"
    )
    assert (
        diagnoser.diagnose(
            official_result({"LOW_FITNESS": "FAIL"}, attempt=2),
            campaign_id="wq-test",
            family="liquidity",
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
        "mutation_class": "field_swap",
        "reason": "Try an independent field in the same mechanism",
    }
    gateway.execute_job.return_value = JobResult(status=JobStatus.OK, artifact=proposal)
    diagnoser = W1FailureDiagnoser(gateway, SKILL_DIR)
    first = official_result({check: "FAIL"})
    for campaign in ("wq-test", "wq-test", "another-campaign"):
        assert (
            diagnoser.diagnose(
                first,
                campaign_id=campaign,
                family="liquidity",
            )["action"]
            == "DEFER"
        )
    gateway.execute_job.assert_not_called()
    assert (
        diagnoser.diagnose(
            official_result({check: "FAIL"}, attempt=2),
            campaign_id="wq-test",
            family="liquidity",
            expression="rank(volume)",
        )
        == proposal
    )
    gateway.execute_job.assert_called_once()
    job, prompt, _ = gateway.execute_job.call_args.args
    assert job.zone is ZoneId.ZONE_C and job.task_id == "WQ_FAILURE_DIAGNOSIS"
    context = json.loads(prompt.rsplit("\n", 1)[-1])
    assert context["failed_checks"] == [check]
    assert context["family"] == "liquidity"
    assert context["expression"] == "rank(volume)"


def test_diagnosis_tracks_threshold_per_family_and_check(gateway: MagicMock) -> None:
    diagnoser = W1FailureDiagnoser(gateway, SKILL_DIR)
    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK,
        artifact={"action": "DEFER", "reason": "Insufficient evidence"},
    )

    def observe(attempt: int, family: str | None, **checks: str) -> None:
        evaluation = official_result(checks, attempt=attempt)
        if family == "beta":
            evaluation = replace(
                evaluation,
                report_summary={"family": "beta", "expression": "rank(close)"},
            )
            family = None
        diagnoser.diagnose(evaluation, campaign_id="wq-test", family=family)

    observe(1, None, LOW_SHARPE="FAIL")
    observe(2, None, LOW_SHARPE="FAIL")
    observe(3, "alpha", LOW_SHARPE="FAIL")
    observe(4, "beta", LOW_SHARPE="FAIL")
    observe(5, "alpha", LOW_FITNESS="FAIL")
    gateway.execute_job.assert_not_called()
    observe(6, "alpha", LOW_SHARPE="FAIL")
    observe(7, "alpha", LOW_SHARPE="FAIL")
    gateway.execute_job.assert_called_once()
    observe(8, "beta", LOW_SHARPE="FAIL")
    prompt = gateway.execute_job.call_args.args[1]
    context = json.loads(prompt.rsplit("\n", 1)[-1])
    assert context["family"] == "beta" and context["expression"] == "rank(close)"
    observe(9, "alpha", LOW_FITNESS="FAIL")
    assert gateway.execute_job.call_count == 3
    observe(10, "alpha", LOW_SHARPE="PASS")
    observe(11, "alpha", LOW_SHARPE="FAIL")
    assert gateway.execute_job.call_count == 3
    observe(12, "alpha", LOW_SHARPE="FAIL")
    assert gateway.execute_job.call_count == 4


@pytest.mark.parametrize(
    "artifact",
    [
        {"action": "MutationClassProposal", "mutation_class": "unsupported", "reason": "change"},
        {
            "action": "MutationClassProposal",
            "mutation_class": "submit_to_brain",
            "reason": "change",
        },
        {"action": "MutationClassProposal", "mutation_class": "decay", "reason": "Submit this now"},
        {
            "action": "MutationClassProposal",
            "mutation_class": "decay",
            "reason": "Use submit_alpha",
        },
        {"action": "DEFER", "reason": "POST /alphas/x/submit"},
        *(
            {"action": "NewTemplateDraft", "draft": draft(**overrides), "reason": "New mechanism"}
            for overrides in (
                {"economic_idea": "Submit this alpha"},
                {"expected_behavior": "제출"},
                {"expression_template": "submit_to_brain(volume)"},
                {"operators": ["submit_alpha"]},
                {"family": "submission_request"},
                {"source_atom_ids": ["submit-alpha"]},
                {"parameter_slots": {"submit_now": [5]}},
            )
        ),
        {"action": "NewTemplateDraft", "draft": draft(), "reason": "Use POST /alphas/x/submit"},
    ],
)
def test_diagnosis_defers_unapproved_classes_and_submission_text(
    gateway: MagicMock,
    artifact: dict[str, Any],
) -> None:
    gateway.execute_job.return_value = JobResult(status=JobStatus.OK, artifact=artifact)
    diagnoser = W1FailureDiagnoser(gateway, SKILL_DIR)
    for attempt in (1, 2):
        result = diagnoser.diagnose(
            official_result({"LOW_FITNESS": "FAIL"}, attempt=attempt),
            campaign_id="wq-test",
            family="liquidity",
        )
    gateway.execute_job.assert_called_once()
    assert result["action"] == "DEFER" and result["include_in_learning"] is False


@pytest.mark.parametrize(("field", "expected"), [("fake_magic_field", 0), ("volume", 1)])
def test_diagnosis_draft_requires_validation_before_seeding(
    gateway: MagicMock,
    tmp_path: Path,
    field: str,
    expected: int,
) -> None:
    ledger = AppendOnlyLedger(tmp_path / "zone_c.sqlite", ZoneId.ZONE_C)
    ledger.initialize()
    gateway._ledger = ledger
    gateway.execute_job.return_value = JobResult(
        status=JobStatus.OK,
        artifact={
            "action": "NewTemplateDraft",
            "draft": draft(
                fields=[field],
                operators=["rank"],
                expression_template=f"rank({field})",
                parameter_slots={},
                source_atom_ids=[],
            ),
            "reason": "Additional evidence suggests volume should be used directly",
        },
    )
    diagnoser = W1FailureDiagnoser(gateway)
    for attempt in (1, 2):
        diagnosis = diagnoser.diagnose(
            official_result({"LOW_FITNESS": "FAIL"}, attempt=attempt),
            campaign_id="wq-test",
            family="liquidity",
            expression="rank(own_sharpe)",
        )
    assert diagnosis["action"] == "NewTemplateDraft"
    job, prompt, _ = gateway.execute_job.call_args.args
    assert "expression" not in json.loads(prompt.rsplit("\n", 1)[-1])
    (event,) = ledger.query_events(filters={"event_type": "WQ_SKILL_PROVENANCE"})
    assert event["correlation_id"] == job.job_id
    assert json.loads(event["payload_json"])["outcome"] == "NewTemplateDraft"

    settings = {"region": "USA", "universe": "TOP3000", "delay": 1}
    candidates = draft_to_candidates(
        WQTemplateDraft(**diagnosis["draft"]),
        allowed_fields={"volume"},
        allowed_ops={"rank"},
        settings=settings,
    )
    assert len(candidates) == expected
