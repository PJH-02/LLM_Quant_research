"""Verify the OOS-isolated procedural retrospective and the skill proposal lifecycle (T3_02)."""

from __future__ import annotations

import json
import math
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from core.cli_adapters import CliInvocationResult, detect_quota_exhaustion, sha256_hex
from core.context_compiler import ContextCompiler
from core.contracts import CliProvider, SiloId, ZoneId
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from core.prompt_compiler import PromptCompiler
from core.schemas import BudgetDelta, BudgetRequest, BudgetReservation, LedgerEvent
from registry.ledger import AppendOnlyLedger
from research.diagnosis.retrospective import (
    NoProceduralRecordsError,
    ProceduralRetrospectiveEngine,
    RetrospectiveContaminationError,
    RetrospectiveGenerationError,
)
from research.diagnosis.skill_lifecycle import (
    InvalidSkillProposalError,
    SkillApprovalError,
    SkillLifecycleManager,
)

ROOT = Path(__file__).resolve().parents[2]
ROUTING = ROOT / "policies" / "model_routing.yaml"
CAMPAIGN = "campaign_1"
NEXT_CAMPAIGN = "campaign_2"
SKILL = "skills/common/eda_plan.md"
SKILL_ID = "procedural_retrospective"
GOOD_SCORES = {"schema_first_pass_rate": 0.9, "known_defect_recall": 0.8, "false_alert_rate": 0.1}


# --------------------------------------------------------------------------- fixtures
def make_ledger(tmp_path: Path, name: str = "research.sqlite") -> AppendOnlyLedger:
    ledger = AppendOnlyLedger(tmp_path / name, ZoneId.ZONE_A)
    ledger.initialize()
    return ledger


def add_run(
    ledger: AppendOnlyLedger, run_id: str, *, campaign: str = CAMPAIGN, stage: int = 2
) -> None:
    ledger.insert_record(
        "runs",
        {
            "run_id": run_id,
            "attempt": 1,
            "campaign_id": campaign,
            "stage": stage,
            "spec_hash": "spec",
            "execution_status": "INVALID",
            "payload_json": {},
        },
    )


def add_lesson(
    ledger: AppendOnlyLedger,
    lesson_id: str,
    *,
    runs: list[str] | None = None,
    kind: str = "PROCEDURAL",
    lesson_type: str = "IMPL_DEFECT",
    status: str = "ACTIVE",
    scope: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    supersedes: int | None = None,
) -> int:
    run_ids = runs if runs is not None else [f"run_{lesson_id}"]
    if runs is None:
        add_run(ledger, run_ids[0])
    record: dict[str, Any] = {
        "lesson_id": lesson_id,
        "learning_kind": kind,
        "lesson_type": lesson_type,
        "hypothesis_version": "hyp_1",
        "scope_json": scope or {"window": "IS"},
        "source_runs_json": run_ids,
        "failure_tags_json": ["IMPL_DEFECT"],
        "status": status,
        "payload_json": payload or {"note": "schema field missing"},
    }
    if supersedes is not None:
        record["supersedes_seq_id"] = supersedes
    return ledger.insert_record("lessons", record)


def add_event(
    ledger: AppendOnlyLedger,
    key: str,
    event_type: str,
    payload: dict[str, Any],
    *,
    campaign: str = CAMPAIGN,
) -> None:
    ledger.append_event(
        LedgerEvent(
            event_id=key,
            idempotency_key=key,
            event_type=event_type,
            timestamp="2026-01-01T00:00:00Z",
            actor="tester",
            node_id="local",
            campaign_id=campaign,
            silo=SiloId.CR,
            spec_hash="spec",
            policy_version="V4.3.1-E1",
            visibility="LOCAL",
            payload=payload,
        )
    )


def seed_defects(ledger: AppendOnlyLedger, count: int = 3) -> None:
    for index in range(count):
        add_lesson(ledger, f"lesson_{index}")


def table_count(ledger: AppendOnlyLedger, table: str, **filters: Any) -> int:
    return len(ledger.query_events(table=table, filters=filters or None, limit=100_000))


class StubBudget:
    def __init__(self) -> None:
        self.reserved: list[str] = []
        self.settled: list[tuple[str, str]] = []

    def is_cli_available(self, provider: CliProvider) -> bool:
        return True

    def mark_cli_quota_exhausted(self, provider: CliProvider, cooldown_until_utc: str) -> None:
        raise AssertionError("quota must not be exhausted in these tests")

    def reserve(self, req: BudgetRequest, *, campaign_id: str = "default") -> BudgetReservation:
        reservation_id = f"res-{len(self.reserved) + 1}"
        self.reserved.append(reservation_id)
        return BudgetReservation(reservation_id=reservation_id, request_id=req.request_id)

    def settle(self, reservation_id: str, actual: BudgetDelta, status: str = "SETTLED") -> None:
        if any(reservation_id == done for done, _ in self.settled):
            raise ValueError(f"reservation {reservation_id!r} is unknown or already settled")
        self.settled.append((reservation_id, status))


class FakeRunner:
    def __init__(self, stdout: str) -> None:
        self.stdout = stdout
        self.prompts: list[str] = []

    def invoke(
        self,
        provider: CliProvider,
        model_name: str,
        prompt_text: str,
        *,
        timeout_sec: float,
        work_dir: Path,
        effort: str = "medium",
    ) -> CliInvocationResult:
        self.prompts.append(prompt_text)
        return CliInvocationResult(
            cli_provider=provider,
            model_name=model_name,
            raw_stdout=self.stdout,
            raw_stderr="",
            exit_code=0,
            wall_time_sec=1.5,
            prompt_sha256=sha256_hex(prompt_text),
            output_sha256=sha256_hex(self.stdout),
            quota_exhausted=detect_quota_exhaustion(self.stdout, "", 0, ["rate limit"]),
        )


def proposal_reply(refs: list[str], **overrides: Any) -> str:
    artifact: dict[str, Any] = {
        "affected_skill": SKILL,
        "evidence_refs": refs,
        "minimal_diff": "- emit schema_version\n+ emit schema_version as string",
        "test_fixtures": ["fixture_schema_version_missing"],
        "regression_risks": ["longer output"],
        "rollback_version": "1.0.0",
    }
    artifact.update(overrides)
    return json.dumps({"status": "OK", "artifact_type": "SkillProposal", "artifact": artifact})


def make_prompt_compiler(tmp_path: Path) -> PromptCompiler:
    """Copy the pinned skills and activate the markdown-only retrospective skill."""
    skills = tmp_path / "skills_copy"
    shutil.copytree(ROOT / "skills", skills)
    manifest = yaml.safe_load(
        (ROOT / "policies" / "skill_manifest.yaml").read_text(encoding="utf-8")
    )
    for entry in manifest["skills"]:
        if entry["skill_id"] == SKILL_ID:
            entry["active_in_evrl_lite"] = True
    path = tmp_path / "skill_manifest.yaml"
    path.write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    return PromptCompiler(skills, path)


class Harness:
    def __init__(self, tmp_path: Path, stdout: str = "{}", *, defects: int = 3) -> None:
        self.ledger = make_ledger(tmp_path)
        seed_defects(self.ledger, defects)
        self.budget = StubBudget()
        self.runner = FakeRunner(stdout)
        self.gateway = ModelGateway(
            ROUTING, self.runner, self.budget, self.ledger, transcript_dir=tmp_path / "tx"
        )
        self.engine = ProceduralRetrospectiveEngine(
            make_prompt_compiler(tmp_path), ContextCompiler(), self.gateway, self.ledger
        )

    def refs(self) -> list[str]:
        refs = self.engine.collect_procedural_inputs(CAMPAIGN)["record_refs"]
        assert isinstance(refs, list)
        return [str(ref) for ref in refs]

    def reply_with(self, stdout: str) -> None:
        self.runner.stdout = stdout

    def assert_no_side_effects(self) -> None:
        assert table_count(self.ledger, "skill_proposals") == 0


def engine_for(
    tmp_path: Path, **kwargs: Any
) -> tuple[ProceduralRetrospectiveEngine, AppendOnlyLedger]:
    harness = Harness(tmp_path, defects=0)
    return (
        ProceduralRetrospectiveEngine(
            harness.engine._prompts, ContextCompiler(), harness.gateway, harness.ledger, **kwargs
        ),
        harness.ledger,
    )


# ------------------------------------------------------------ collect: contamination
def test_collect_returns_only_procedural_records(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=2)
    ledger = harness.ledger
    add_lesson(ledger, "market_lesson", kind="MARKET", lesson_type="DEV_POSITIVE_PATTERN")
    add_lesson(ledger, "suspect_lesson", status="SUSPECT")
    add_run(ledger, "run_other", campaign="other_campaign")
    add_lesson(ledger, "other_campaign_lesson", runs=["run_other"])
    old = add_lesson(ledger, "superseded_lesson")
    add_lesson(ledger, "replacement_lesson", supersedes=old)
    add_event(
        ledger, "ev_schema", "SCHEMA_VALIDATION_ERROR", {"job_id": "j1", "detail": "bad json"}
    )
    add_event(ledger, "ev_tool", "TOOL_MISUSE", {"job_id": "j2", "tool": "eda_request"})
    add_event(ledger, "ev_other_type", "SOMETHING_ELSE", {"x": 1})
    add_event(ledger, "ev_other_campaign", "TOOL_MISUSE", {"x": 1}, campaign="other_campaign")
    add_event(
        ledger,
        "ev_invocation",
        "MODEL_CLI_INVOCATION",
        {
            "job_id": "j3",
            "cli_provider": "codex",
            "wall_time_sec": 2.5,
            "tokens": 100,
            "exit_code": 0,
        },
    )
    add_event(
        ledger,
        "ev_invocation_2",
        "MODEL_CLI_INVOCATION",
        {
            "job_id": "j4",
            "cli_provider": "codex",
            "wall_time_sec": 1.5,
            "tokens": 50,
            "exit_code": 0,
        },
    )

    inputs = harness.engine.collect_procedural_inputs(CAMPAIGN)

    lesson_ids = sorted(item["lesson_id"] for item in inputs["impl_defect_lessons"])
    assert lesson_ids == ["lesson_0", "lesson_1", "replacement_lesson"]
    assert [item["event_id"] for item in inputs["schema_errors"]] == ["ev_schema"]
    assert [item["event_id"] for item in inputs["tool_misuse"]] == ["ev_tool"]
    assert len(inputs["invocations"]) == 2
    assert inputs["usage"] == {
        "invocation_count": 2,
        "total_wall_time_sec": 4.0,
        "total_tokens": 150.0,
    }
    assert set(inputs["record_refs"]) == {
        "lesson_0",
        "lesson_1",
        "replacement_lesson",
        "ev_schema",
        "ev_tool",
        "ev_invocation",
        "ev_invocation_2",
    }
    assert len(inputs["inputs_sha256"]) == 64


def test_collect_reports_missing_tokens_as_none(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=0)
    add_event(
        harness.ledger,
        "ev_inv",
        "MODEL_CLI_INVOCATION",
        {"job_id": "j", "cli_provider": "agy", "wall_time_sec": 2.0, "exit_code": 0},
    )
    usage = harness.engine.collect_procedural_inputs(CAMPAIGN)["usage"]
    assert usage == {"invocation_count": 1, "total_wall_time_sec": 2.0, "total_tokens": None}


@pytest.mark.parametrize("wall", [-1.0, float("nan"), "fast", True])
def test_collect_rejects_invalid_latency_measurements(tmp_path: Path, wall: Any) -> None:
    harness = Harness(tmp_path, defects=0)
    bad = {"job_id": "j", "cli_provider": "agy", "wall_time_sec": wall, "exit_code": 0}
    # nan cannot be stored as canonical JSON; store its string form instead.
    if isinstance(wall, float) and math.isnan(wall):
        bad["wall_time_sec"] = "nan"
    add_event(harness.ledger, "ev_inv", "MODEL_CLI_INVOCATION", bad)
    with pytest.raises(ValueError, match="wall_time_sec"):
        harness.engine.collect_procedural_inputs(CAMPAIGN)


CONTAMINATED_PAYLOADS = [
    pytest.param({"oos_sharpe": 1.4}, id="oos-key"),
    pytest.param({"note": "winner on the OOS window"}, id="oos-text"),
    pytest.param({"window": "ZONE_B"}, id="zone-b"),
    pytest.param({"status": "LIVE_PILOT_READY"}, id="live-pilot-ready"),
    pytest.param({"note": "Stage 4 survivor"}, id="stage-4-text"),
    pytest.param({"stage": 5}, id="stage-5-key"),
    pytest.param({"nested": [{"stageResult": "stage5"}]}, id="stage5-nested"),
    pytest.param({"ranking": ["a", "b"]}, id="ranking"),
    pytest.param({"best": "highest Sharpe first"}, id="sharpe"),
    pytest.param({"pass_rate": 0.4}, id="pass-rate"),
    pytest.param({"verdict": "PASS"}, id="verdict"),
    pytest.param({"note": "sealed holdout"}, id="sealed"),
]


@pytest.mark.parametrize("payload", CONTAMINATED_PAYLOADS)
def test_retrospective_blocks_oos_winner_or_stage4_inputs(
    tmp_path: Path, payload: dict[str, Any]
) -> None:
    harness = Harness(tmp_path, defects=2)
    add_lesson(harness.ledger, "tainted", payload=payload)
    with pytest.raises(RetrospectiveContaminationError):
        harness.engine.collect_procedural_inputs(CAMPAIGN)
    with pytest.raises(RetrospectiveContaminationError):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert harness.runner.prompts == []
    harness.assert_no_side_effects()


def test_contamination_via_stage4_source_run(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=2)
    add_run(harness.ledger, "run_stage4", stage=4)
    add_lesson(harness.ledger, "from_stage4", runs=["run_stage4"])
    with pytest.raises(RetrospectiveContaminationError, match="stage"):
        harness.engine.collect_procedural_inputs(CAMPAIGN)
    assert harness.runner.prompts == []


def test_contamination_via_scope_and_failure_event(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=2)
    add_lesson(harness.ledger, "scoped", scope={"window": "OOS"})
    with pytest.raises(RetrospectiveContaminationError):
        harness.engine.collect_procedural_inputs(CAMPAIGN)
    (tmp_path / "second").mkdir()
    harness2 = Harness(tmp_path / "second", defects=2)
    add_event(harness2.ledger, "ev_bad", "TOOL_MISUSE", {"detail": "called on Stage 5 holdout"})
    with pytest.raises(RetrospectiveContaminationError):
        harness2.engine.collect_procedural_inputs(CAMPAIGN)


def test_collect_rejects_blank_campaign_and_non_zone_a_ledger(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=0)
    for bad in ("", "  "):
        with pytest.raises(ValueError, match="campaign_id"):
            harness.engine.collect_procedural_inputs(bad)
    zone_c = AppendOnlyLedger(tmp_path / "wq.sqlite", ZoneId.ZONE_C)
    zone_c.initialize()
    with pytest.raises(ZoneAccessDeniedError):
        ProceduralRetrospectiveEngine(
            harness.engine._prompts, ContextCompiler(), harness.gateway, zone_c
        )


# ----------------------------------------------------------------------------- trigger
def test_triggers_on_3_impl_defects(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=2)
    assert harness.engine.should_trigger(CAMPAIGN) is False
    add_lesson(harness.ledger, "third")
    assert harness.engine.should_trigger(CAMPAIGN) is True


def test_trigger_ignores_market_suspect_superseded_and_other_campaign_lessons(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path, defects=2)
    add_lesson(harness.ledger, "market", kind="MARKET", lesson_type="DEV_POSITIVE_PATTERN")
    add_lesson(harness.ledger, "suspect", status="SUSPECT")
    add_run(harness.ledger, "run_o", campaign="other")
    add_lesson(harness.ledger, "other", runs=["run_o"])
    first = add_lesson(harness.ledger, "dup")
    assert harness.engine.should_trigger(CAMPAIGN) is True  # lesson_0, lesson_1, dup
    add_lesson(harness.ledger, "dup_replacement", status="SUSPECT", supersedes=first)
    assert harness.engine.should_trigger(CAMPAIGN) is False


def test_trigger_on_campaign_end_even_without_defects(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=0)
    assert harness.engine.should_trigger(CAMPAIGN) is False
    assert harness.engine.should_trigger(CAMPAIGN, campaign_ended=True) is True


def test_trigger_count_is_configurable_and_validated(tmp_path: Path) -> None:
    engine, ledger = engine_for(tmp_path, impl_defect_trigger_count=1)
    assert engine.should_trigger(CAMPAIGN) is False
    add_lesson(ledger, "only")
    assert engine.should_trigger(CAMPAIGN) is True
    for bad in (0, -1, True, 2.5):
        with pytest.raises(ValueError, match="impl_defect_trigger_count"):
            (tmp_path / f"bad{bad}").mkdir()
            engine_for(tmp_path / f"bad{bad}", impl_defect_trigger_count=bad)


def test_trigger_does_not_raise_on_contaminated_ledger(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=2)
    add_lesson(harness.ledger, "tainted", payload={"oos_sharpe": 2.0})
    assert harness.engine.should_trigger(CAMPAIGN) is True


# --------------------------------------------------------------------------- generate
def test_generate_skill_proposal_persists_validated_proposal(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.reply_with(proposal_reply(harness.refs()[:2]))
    proposal = harness.engine.generate_skill_proposal(CAMPAIGN)

    assert proposal["affected_skill"] == SKILL
    assert proposal["status"] == "PROPOSED"
    assert proposal["campaign_id"] == CAMPAIGN
    assert proposal["rollback_version"] == "1.0.0"
    assert proposal["proposed_version"] == f"1.0.0+{proposal['proposal_id']}"
    assert len(harness.runner.prompts) == 1
    assert "lesson_0" in harness.runner.prompts[0]
    (row,) = harness.ledger.query_events(table="skill_proposals")
    assert row["proposal_id"] == proposal["proposal_id"] and row["status"] == "PROPOSED"
    assert row["skill_name"] == SKILL
    assert json.loads(row["payload_json"])["minimal_diff"] == proposal["minimal_diff"]
    # The reservation is settled exactly once and never left open.
    assert [status for _, status in harness.budget.settled] == ["SETTLED"]
    # Re-running the same retrospective is idempotent.
    again = harness.engine.generate_skill_proposal(CAMPAIGN)
    assert again["proposal_id"] == proposal["proposal_id"]
    assert table_count(harness.ledger, "skill_proposals") == 1


def test_generate_without_records_does_not_call_gateway(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=0)
    with pytest.raises(NoProceduralRecordsError):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert harness.runner.prompts == [] and harness.budget.reserved == []


@pytest.mark.parametrize(
    "target",
    [
        "policies/release_policy.yaml",
        "policies/skill_manifest.yaml",
        "evaluation/own_judge.py",
        "evaluation/statistics/fdr.py",
        "skills/../policies/release_policy.yaml",
        "skills\\common\\eda_plan.md",
        "/skills/common/eda_plan.md",
        "skills/common/eda_plan.py",
        "skills/policies/budget.md",
        "skills/global_policy_digest.md",
        "skills/common/unknown_skill.md",
    ],
)
def test_skill_proposal_cannot_target_policy_or_judge_files(tmp_path: Path, target: str) -> None:
    harness = Harness(tmp_path)
    harness.reply_with(proposal_reply(harness.refs()[:1], affected_skill=target))
    with pytest.raises((SkillApprovalError, PolicyViolationError)):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    harness.assert_no_side_effects()


def test_policy_target_rejection_is_specific(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.reply_with(
        proposal_reply(harness.refs()[:1], affected_skill="policies/release_policy.yaml")
    )
    with pytest.raises(SkillApprovalError, match="skills/"):
        harness.engine.generate_skill_proposal(CAMPAIGN)


def test_generate_rejects_fabricated_evidence_refs(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.reply_with(proposal_reply(["lesson_0", "invented_ref"]))
    with pytest.raises(InvalidSkillProposalError, match="invented_ref"):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    harness.assert_no_side_effects()


def test_generate_rejects_contaminated_model_output(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.reply_with(
        proposal_reply(harness.refs()[:1], minimal_diff="+ prefer prompts with higher Sharpe")
    )
    with pytest.raises(RetrospectiveContaminationError):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    harness.assert_no_side_effects()


def test_generate_fails_closed_on_gateway_failure(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.reply_with(json.dumps({"status": "BLOCKED", "limitations": ["no data"]}))
    with pytest.raises(RetrospectiveGenerationError, match="BLOCKED"):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    harness.assert_no_side_effects()
    assert len(harness.budget.settled) == 1, harness.budget.settled
    assert harness.budget.settled[0][1] in {"SETTLED", "CANCELLED", "ABORTED_LIMIT"}, (
        harness.budget.settled
    )


def test_generate_refuses_markdown_only_skill_in_shipped_manifest(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    shipped = PromptCompiler(ROOT / "skills", ROOT / "policies" / "skill_manifest.yaml")
    engine = ProceduralRetrospectiveEngine(
        shipped, ContextCompiler(), harness.gateway, harness.ledger
    )
    with pytest.raises(PolicyViolationError, match="markdown_only"):
        engine.generate_skill_proposal(CAMPAIGN)
    harness.assert_no_side_effects()


# --------------------------------------------------------------------- lifecycle
def seed_proposal(
    ledger: AppendOnlyLedger,
    proposal_id: str = "skp_1",
    *,
    skill: str = SKILL,
    campaign: str = CAMPAIGN,
    rollback_version: str = "1.0.0",
) -> dict[str, Any]:
    payload = {
        "proposal_id": proposal_id,
        "campaign_id": campaign,
        "affected_skill": skill,
        "evidence_refs": ["lesson_0"],
        "minimal_diff": "+ line",
        "test_fixtures": ["f1"],
        "regression_risks": ["r1"],
        "rollback_version": rollback_version,
        "proposed_version": f"{rollback_version}+{proposal_id}",
        "policy_version": "V4.3.1-E1",
        "status": "PROPOSED",
    }
    ledger.insert_record(
        "skill_proposals",
        {
            "proposal_id": proposal_id,
            "skill_name": skill,
            "skill_version": payload["proposed_version"],
            "proposer": "test",
            "status": "PROPOSED",
            "payload_json": payload,
        },
        idempotency_key=f"{proposal_id}:PROPOSED",
    )
    return payload


def runner_returning(
    baseline: dict[str, float], candidate: dict[str, float], seen: list[str] | None = None
) -> Callable[[str], dict[str, Any]]:
    def run(version: str) -> dict[str, Any]:
        if seen is not None:
            seen.append(version)
        return dict(baseline if version == "1.0.0" else candidate)

    return run


class Lifecycle:
    def __init__(self, tmp_path: Path) -> None:
        self.ledger = make_ledger(tmp_path)
        self.pins = tmp_path / "pins" / "skill_pins.jsonl"
        self.pins.parent.mkdir()
        self.manager = SkillLifecycleManager(self.pins, self.ledger)

    def evaluated(self, proposal_id: str = "skp_1", **seed: Any) -> None:
        seed_proposal(self.ledger, proposal_id, **seed)
        result = self.manager.evaluate_proposal_on_fixed_fixtures(
            proposal_id, runner_returning(GOOD_SCORES, GOOD_SCORES)
        )
        assert result["fixture_regression_passed"] is True

    def pin_lines(self) -> list[dict[str, Any]]:
        if not self.pins.exists():
            return []
        return [
            json.loads(line)
            for line in self.pins.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def counts(self) -> tuple[int, int, int]:
        return (
            table_count(self.ledger, "skill_proposals"),
            table_count(self.ledger, "events"),
            len(self.pin_lines()),
        )


def test_evaluate_runs_both_versions_on_same_fixtures(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    seed_proposal(life.ledger)
    seen: list[str] = []
    result = life.manager.evaluate_proposal_on_fixed_fixtures(
        "skp_1", runner_returning(GOOD_SCORES, GOOD_SCORES, seen)
    )
    assert seen == ["1.0.0", "1.0.0+skp_1"]
    assert result["fixture_regression_passed"] is True
    assert result["regressions"] == []
    assert result["baseline"] == {"version": "1.0.0", "scores": GOOD_SCORES}
    assert result["candidate"] == {"version": "1.0.0+skp_1", "scores": GOOD_SCORES}
    rows = life.ledger.query_events(table="skill_proposals")
    assert [row["status"] for row in rows] == ["PROPOSED", "EVALUATED"]
    assert json.loads(rows[-1]["payload_json"])["fixture_scores"]["candidate"] == GOOD_SCORES


@pytest.mark.parametrize(
    ("metric", "worse"),
    [
        ("schema_first_pass_rate", 0.89),
        ("known_defect_recall", 0.79),
        ("false_alert_rate", 0.11),
    ],
)
def test_evaluate_flags_each_regression_without_tolerance(
    tmp_path: Path, metric: str, worse: float
) -> None:
    life = Lifecycle(tmp_path)
    seed_proposal(life.ledger)
    candidate = {**GOOD_SCORES, metric: worse}
    result = life.manager.evaluate_proposal_on_fixed_fixtures(
        "skp_1", runner_returning(GOOD_SCORES, candidate)
    )
    assert result["fixture_regression_passed"] is False
    assert result["regressions"] == [metric]


def test_evaluate_accepts_improvements(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    seed_proposal(life.ledger)
    better = {"schema_first_pass_rate": 0.95, "known_defect_recall": 0.9, "false_alert_rate": 0.05}
    result = life.manager.evaluate_proposal_on_fixed_fixtures(
        "skp_1", runner_returning(GOOD_SCORES, better)
    )
    assert result["fixture_regression_passed"] is True


@pytest.mark.parametrize(
    "bad",
    [
        {"schema_first_pass_rate": 0.9, "known_defect_recall": 0.8},
        {**GOOD_SCORES, "sharpe": 1.2},
        {**GOOD_SCORES, "false_alert_rate": 1.5},
        {**GOOD_SCORES, "known_defect_recall": -0.1},
        {**GOOD_SCORES, "schema_first_pass_rate": float("nan")},
        {**GOOD_SCORES, "schema_first_pass_rate": True},
        {**GOOD_SCORES, "schema_first_pass_rate": "0.9"},
    ],
)
def test_evaluate_rejects_malformed_fixture_scores(tmp_path: Path, bad: dict[str, Any]) -> None:
    life = Lifecycle(tmp_path)
    seed_proposal(life.ledger)
    before = life.counts()
    with pytest.raises(InvalidSkillProposalError):
        life.manager.evaluate_proposal_on_fixed_fixtures(
            "skp_1", runner_returning(GOOD_SCORES, bad)
        )
    assert life.counts() == before


def test_evaluate_runner_error_propagates_without_side_effects(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    seed_proposal(life.ledger)

    def boom(version: str) -> dict[str, Any]:
        raise RuntimeError("fixture crashed")

    with pytest.raises(RuntimeError, match="fixture crashed"):
        life.manager.evaluate_proposal_on_fixed_fixtures("skp_1", boom)
    assert life.counts() == (1, 0, 0)


def test_evaluate_guards(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    with pytest.raises(SkillApprovalError, match="unknown proposal"):
        life.manager.evaluate_proposal_on_fixed_fixtures(
            "missing", runner_returning(GOOD_SCORES, GOOD_SCORES)
        )
    seed_proposal(life.ledger, "skp_bad", skill="policies/release_policy.yaml")
    with pytest.raises(SkillApprovalError, match="skills/"):
        life.manager.evaluate_proposal_on_fixed_fixtures(
            "skp_bad", runner_returning(GOOD_SCORES, GOOD_SCORES)
        )
    seed_proposal(life.ledger, "skp_ok")
    with pytest.raises(TypeError):
        life.manager.evaluate_proposal_on_fixed_fixtures("skp_ok", "not callable")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="proposal_id"):
        life.manager.evaluate_proposal_on_fixed_fixtures(
            " ", runner_returning(GOOD_SCORES, GOOD_SCORES)
        )


def test_approve_pins_for_next_campaign_and_rollback_logs_trace(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    life.evaluated()
    version = life.manager.approve_and_pin_for_next_campaign(
        "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
    )
    assert version == "1.0.0+skp_1"

    (pin,) = life.pin_lines()
    assert pin["action"] == "PIN"
    assert pin["skill"] == SKILL and pin["version"] == version and pin["base_version"] == "1.0.0"
    assert pin["effective_from_campaign"] == NEXT_CAMPAIGN
    assert pin["source_campaign_id"] == CAMPAIGN and pin["approver"] == "PJH"
    assert pin["fixture_scores"]["candidate"] == GOOD_SCORES

    rows = life.ledger.query_events(table="skill_proposals")
    assert [row["status"] for row in rows] == ["PROPOSED", "EVALUATED", "APPROVED"]
    (event,) = life.ledger.query_events(
        table="events", filters={"event_type": "SKILL_PROPOSAL_APPROVED"}
    )
    assert event["actor"] == "PJH" and event["campaign_id"] == CAMPAIGN
    payload = json.loads(event["payload_json"])
    assert payload["skill_version"] == version and payload["rollback_version"] == "1.0.0"
    assert payload["effective_from_campaign"] == NEXT_CAMPAIGN
    assert payload["fixture_scores"]["baseline"] == GOOD_SCORES

    life.manager.rollback_skill(SKILL, "1.0.0", reason="regression in field", human_approver="PJH")
    assert [line["action"] for line in life.pin_lines()] == ["PIN", "ROLLBACK"]
    rollback_line = life.pin_lines()[-1]
    assert rollback_line["version"] == "1.0.0" and rollback_line["base_version"] == version
    assert rollback_line["effective_from_campaign"] is None
    (rb_event,) = life.ledger.query_events(table="events", filters={"event_type": "SKILL_ROLLBACK"})
    rb = json.loads(rb_event["payload_json"])
    assert rb["skill_version"] == version and rb["rollback_version"] == "1.0.0"
    assert rb["reason"] == "regression in field" and rb["human_approver"] == "PJH"
    assert rb["fixture_scores"]["candidate"] == GOOD_SCORES
    statuses = [row["status"] for row in life.ledger.query_events(table="skill_proposals")]
    assert statuses[-1] == "ROLLED_BACK"
    assert life.manager.pinned_versions() == {SKILL: "1.0.0"}


def test_approve_requires_human_approver(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    life.evaluated()
    before = life.counts()
    for approver in ("", "  ", "claude", "Codex-6.3", "agy", "orchestrator", "scheduler_bot"):
        with pytest.raises(SkillApprovalError, match="human_approver"):
            life.manager.approve_and_pin_for_next_campaign(
                "skp_1", human_approver=approver, next_campaign_id=NEXT_CAMPAIGN
            )
    with pytest.raises(SkillApprovalError, match="human_approver"):
        life.manager.approve_and_pin_for_next_campaign(
            "skp_1",
            human_approver=None,
            next_campaign_id=NEXT_CAMPAIGN,  # type: ignore[arg-type]
        )
    assert life.counts() == before


def test_approve_never_applies_to_the_running_campaign(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    life.evaluated()
    before = life.counts()
    with pytest.raises(SkillApprovalError, match="next campaign"):
        life.manager.approve_and_pin_for_next_campaign(
            "skp_1", human_approver="PJH", next_campaign_id=CAMPAIGN
        )
    assert life.counts() == before


@pytest.mark.parametrize("table", ["events", "cards", "runs", "cycle_plans"])
def test_approve_rejects_campaign_that_already_started(tmp_path: Path, table: str) -> None:
    life = Lifecycle(tmp_path)
    life.evaluated()
    if table == "events":
        add_event(life.ledger, "ev_started", "CYCLE_STARTED", {"x": 1}, campaign=NEXT_CAMPAIGN)
    elif table == "runs":
        add_run(life.ledger, "run_started", campaign=NEXT_CAMPAIGN)
    elif table == "cards":
        life.ledger.insert_record(
            "cards",
            {
                "card_id": "c1",
                "version": 1,
                "root_id": "c1",
                "lifecycle_state": "PROPOSED",
                "spec_hash": "0" * 64,
                "created_at_utc": "2026-12-22T00:00:00.000000Z",
                "campaign_id": NEXT_CAMPAIGN,
                "payload_json": {},
            },
        )
    else:
        life.ledger.insert_record(
            "cycle_plans",
            {
                "cycle_id": "cy1",
                "campaign_id": NEXT_CAMPAIGN,
                "status": "PLANNED",
                "payload_json": {},
            },
        )
    before = life.counts()
    with pytest.raises(SkillApprovalError, match="already started"):
        life.manager.approve_and_pin_for_next_campaign(
            "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
        )
    assert life.counts() == before


def test_approve_requires_passed_fixture_evaluation(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    seed_proposal(life.ledger)
    with pytest.raises(SkillApprovalError, match="not evaluated"):
        life.manager.approve_and_pin_for_next_campaign(
            "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
        )
    worse = {**GOOD_SCORES, "false_alert_rate": 0.5}
    life.manager.evaluate_proposal_on_fixed_fixtures("skp_1", runner_returning(GOOD_SCORES, worse))
    before = life.counts()
    with pytest.raises(SkillApprovalError, match="regress"):
        life.manager.approve_and_pin_for_next_campaign(
            "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
        )
    assert life.counts() == before
    # A later passing evaluation supersedes the failed one.
    life.manager.evaluate_proposal_on_fixed_fixtures(
        "skp_1", runner_returning(GOOD_SCORES, GOOD_SCORES)
    )
    assert (
        life.manager.approve_and_pin_for_next_campaign(
            "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
        )
        == "1.0.0+skp_1"
    )


def test_approve_guards_unknown_blank_target_and_double_approval(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    with pytest.raises(SkillApprovalError, match="unknown proposal"):
        life.manager.approve_and_pin_for_next_campaign(
            "ghost", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
        )
    life.evaluated()
    for blank in ("", "  "):
        with pytest.raises(ValueError, match="next_campaign_id"):
            life.manager.approve_and_pin_for_next_campaign(
                "skp_1", human_approver="PJH", next_campaign_id=blank
            )
    seed_proposal(life.ledger, "skp_policy", skill="evaluation/own_judge.py")
    with pytest.raises(SkillApprovalError, match="skills/"):
        life.manager.approve_and_pin_for_next_campaign(
            "skp_policy", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
        )
    life.manager.approve_and_pin_for_next_campaign(
        "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
    )
    before = life.counts()
    with pytest.raises(SkillApprovalError, match="already approved"):
        life.manager.approve_and_pin_for_next_campaign(
            "skp_1", human_approver="PJH", next_campaign_id="campaign_3"
        )
    assert life.counts() == before


def test_approve_rejects_second_pin_for_same_skill_and_campaign(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    life.evaluated("skp_1")
    life.evaluated("skp_2")
    life.manager.approve_and_pin_for_next_campaign(
        "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
    )
    before = life.counts()
    with pytest.raises(SkillApprovalError, match="already pinned"):
        life.manager.approve_and_pin_for_next_campaign(
            "skp_2", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
        )
    assert life.counts() == before


def test_rollback_guards_leave_no_trace(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    with pytest.raises(SkillApprovalError, match="no pinned history"):
        life.manager.rollback_skill(SKILL, "1.0.0", reason="x", human_approver="PJH")
    life.evaluated()
    life.manager.approve_and_pin_for_next_campaign(
        "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
    )
    before = life.counts()
    cases: list[tuple[str, str, str, str, str]] = [
        (SKILL, "1.0.0", "why", "claude", "human_approver"),
        (SKILL, "1.0.0", "why", "", "human_approver"),
        (SKILL, "1.0.0", "  ", "PJH", "reason"),
        (SKILL, "9.9.9", "why", "PJH", "unknown version"),
        (SKILL, "1.0.0+skp_1", "why", "PJH", "already the active"),
        (SKILL, " ", "why", "PJH", "target_version"),
        ("policies/release_policy.yaml", "1.0.0", "why", "PJH", "skills/"),
        ("skills/common/never_pinned.md", "1.0.0", "why", "PJH", "no pinned history"),
    ]
    for skill, target, reason, approver, message in cases:
        with pytest.raises((SkillApprovalError, ValueError), match=message):
            life.manager.rollback_skill(skill, target, reason=reason, human_approver=approver)
    assert life.counts() == before


def test_manager_rejects_policy_or_non_jsonl_manifest_locations(tmp_path: Path) -> None:
    ledger = make_ledger(tmp_path)
    for bad_dir in ("policies", "evaluation"):
        (tmp_path / bad_dir).mkdir()
        with pytest.raises(SkillApprovalError, match="manifest_path"):
            SkillLifecycleManager(tmp_path / bad_dir / "pins.jsonl", ledger)
    with pytest.raises(SkillApprovalError, match="manifest_path"):
        SkillLifecycleManager(tmp_path / "skill_manifest.yaml", ledger)
    with pytest.raises(FileNotFoundError):
        SkillLifecycleManager(tmp_path / "missing_dir" / "pins.jsonl", ledger)
    with pytest.raises(TypeError):
        SkillLifecycleManager("pins.jsonl", ledger)  # type: ignore[arg-type]
    zone_c = AppendOnlyLedger(tmp_path / "wq.sqlite", ZoneId.ZONE_C)
    zone_c.initialize()
    with pytest.raises(ZoneAccessDeniedError):
        SkillLifecycleManager(tmp_path / "pins.jsonl", zone_c)


def test_corrupt_pin_manifest_fails_loudly(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    life.evaluated()
    life.pins.write_text("{not json\n", encoding="utf-8")
    with pytest.raises(ValueError, match="pin manifest"):
        life.manager.approve_and_pin_for_next_campaign(
            "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
        )


def test_events_are_stamped_utc(tmp_path: Path) -> None:
    life = Lifecycle(tmp_path)
    life.evaluated()
    life.manager.approve_and_pin_for_next_campaign(
        "skp_1", human_approver="PJH", next_campaign_id=NEXT_CAMPAIGN
    )
    (event,) = life.ledger.query_events(
        table="events", filters={"event_type": "SKILL_PROPOSAL_APPROVED"}
    )
    stamp = datetime.fromisoformat(event["event_timestamp_utc"])
    assert stamp.tzinfo is not None and abs((datetime.now(UTC) - stamp).total_seconds()) < 120
