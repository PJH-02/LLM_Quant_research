"""Verify the OOS-isolated procedural retrospective and the skill proposal lifecycle (T3_02)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from core.cli_adapters import CliInvocationResult, detect_quota_exhaustion, sha256_hex
from core.context_compiler import ContextCompiler
from core.contracts import CliProvider, SiloId, ZoneId, canonical_json_hash
from core.exceptions import PolicyViolationError, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from core.prompt_compiler import PromptCompiler, normalized_sha256
from core.schemas import BudgetDelta, BudgetRequest, BudgetReservation, JobResult, LedgerEvent
from registry.ledger import AppendOnlyLedger
from research.diagnosis.retrospective import (
    _BARRED,
    InvalidProvenanceError,
    NoProceduralRecordsError,
    ProceduralRetrospectiveEngine,
    RetrospectiveContaminationError,
    RetrospectiveGenerationError,
    _scan,
)
from research.diagnosis.skill_lifecycle import (
    InvalidSkillProposalError,
    SkillApprovalError,
)
from research.diagnosis.skill_patch import POLICY_LEVER_TOKENS, POLICY_PATH_MARKERS

ROOT = Path(__file__).resolve().parents[2]
ROUTING = ROOT / "policies" / "model_routing.yaml"
CAMPAIGN = "campaign_1"
SKILL = "skills/common/eda_plan.md"
SKILL_ID = "procedural_retrospective"
INSTRUCTION = "- Validate JSON fields before emitting output."
DIFF = f"--- a/{SKILL}\n+++ b/{SKILL}\n@@ -0,0 +1 @@\n+{INSTRUCTION}\n"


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
    tags: list[str] | None = None,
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
        "failure_tags_json": tags if tags is not None else ["IMPL_DEFECT"],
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

    def cancel_if_open(self, reservation_id: str) -> bool:
        if reservation_id not in self.reserved or any(
            reservation_id == done for done, _ in self.settled
        ):
            return False
        self.settle(reservation_id, BudgetDelta(), "CANCELLED")
        return True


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


class TrackingGateway(ModelGateway):
    executions = 0

    def execute_job(self, *args: Any, **kwargs: Any) -> JobResult:
        self.executions += 1
        return super().execute_job(*args, **kwargs)


def proposal_reply(refs: list[str], **overrides: Any) -> str:
    artifact: dict[str, Any] = {
        "affected_skill": SKILL,
        "evidence_refs": refs,
        "minimal_diff": DIFF,
        "test_fixtures": ["fixture_schema_version_missing"],
        "regression_risks": ["longer output"],
        "rollback_version": "1.0.0",
    }
    artifact.update(overrides)
    return json.dumps({"status": "OK", "artifact_type": "SkillProposal", "artifact": artifact})


def make_prompt_compiler() -> PromptCompiler:
    return PromptCompiler(
        ROOT / "skills", ROOT / "policies" / "skill_manifest.yaml", evrl_mode="FULL"
    )


class Harness:
    def __init__(self, tmp_path: Path, stdout: str = "{}", *, defects: int = 3) -> None:
        self.ledger = make_ledger(tmp_path)
        seed_defects(self.ledger, defects)
        self.budget = StubBudget()
        self.runner = FakeRunner(stdout)
        self.gateway = TrackingGateway(
            ROUTING, self.runner, self.budget, self.ledger, transcript_dir=tmp_path / "tx"
        )
        self.engine = ProceduralRetrospectiveEngine(
            make_prompt_compiler(), ContextCompiler(), self.gateway, self.ledger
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
    add_run(harness.ledger, "r3", stage=4)
    add_lesson(harness.ledger, "l3", runs=["r3"])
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
def test_prompt_states_the_rules_a_proposal_is_validated_against(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    # The insertion hunk the prompt describes, for two lines.
    added = ["- State every field of the schema.", "- Name each instrument once."]
    diff = "\n".join(
        [f"--- a/{SKILL}", f"+++ b/{SKILL}", "@@ -0,0 +1,2 @@", *(f"+{x}" for x in added)]
    )
    harness.reply_with(proposal_reply(harness.refs()[:1], minimal_diff=diff + "\n"))
    assert harness.engine.generate_skill_proposal(CAMPAIGN)["status"] == "PROPOSED"

    layer = harness.runner.prompts[0].split("=== LAYER 6: STRICT JSON OUTPUT SCHEMA", 1)[1]
    schema = json.JSONDecoder().raw_decode(layer.split("\n", 2)[2])[0]
    rules = schema["properties"]["artifact"]["description"]
    for path, skill_id in harness.engine._skill_pins().items():
        assert f"{path} (version {harness.engine._prompts.skill_entry(skill_id).version})" in rules
    barred = ["_".join(pattern) for pattern in _BARRED]
    for word in (*POLICY_LEVER_TOKENS, *POLICY_PATH_MARKERS, *barred, "PASSED", "FAILED"):
        assert word in rules
    for phrase in ("evidence_refs holds only IDs from process_record_refs", "@@ -0,0 +1,N @@"):
        assert phrase in rules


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
    with pytest.raises(RetrospectiveGenerationError, match="Full EVRL PromptCompiler"):
        engine.generate_skill_proposal(CAMPAIGN)
    harness.assert_no_side_effects()


# ===================================================================== B1/M1/M2 repairs
def assert_refused_before_model(harness: Harness) -> None:
    assert harness.gateway.executions == 0
    assert harness.runner.prompts == [] and harness.budget.reserved == []
    harness.assert_no_side_effects()


@pytest.mark.parametrize(
    ("event_type", "payload"),
    [
        pytest.param(
            "SCHEMA_VALIDATION_ERROR",
            {"meta": [{"evaluation_result": "PASS", "failure_outcome": "FAIL"}]},
            id="nested-outcome-keys",
        ),
        pytest.param(
            "SCHEMA_VALIDATION_ERROR", {"meta": [{"sample": "HISTORICAL_PASS"}]}, id="outcome-word"
        ),
        pytest.param(
            "TOOL_MISUSE",
            {"events": [{"window": "PROSPECTIVE", "stage": [4, 5]}]},
            id="prospective-stage-list",
        ),
        pytest.param("TOOL_MISUSE", {"detail": {"stage": [5]}}, id="stage-list-only"),
        pytest.param("TOOL_MISUSE", {"stage_ids": [4]}, id="stage-ids-key"),
        pytest.param("TOOL_MISUSE", {"scope": {"stage": {"n": "4"}}}, id="stage-nested-object"),
        pytest.param("SCHEMA_VALIDATION_ERROR", {"detail": "FAILED"}, id="failed-word"),
        pytest.param(
            "MODEL_CLI_INVOCATION",
            {"wall_time_sec": 2, "stage": 4, "scope": {"window": "OOS"}},
            id="invocation-extras",
        ),
    ],
)
def test_raw_event_payload_is_screened_before_projection(
    tmp_path: Path, event_type: str, payload: dict[str, Any]
) -> None:
    harness = Harness(tmp_path)
    add_event(harness.ledger, "ev_raw", event_type, payload)
    with pytest.raises(RetrospectiveContaminationError):
        harness.engine.collect_procedural_inputs(CAMPAIGN)
    with pytest.raises(RetrospectiveContaminationError):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert_refused_before_model(harness)


def test_process_metrics_and_stage_two_stay_collectable(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    add_event(
        harness.ledger,
        "ev_ok",
        "SCHEMA_VALIDATION_ERROR",
        {"schema_first_pass_rate": 0.8, "stage": 2, "stages": [1, 2], "SCHEMA_FIRST_PASS_RATE": 1},
    )
    add_event(
        harness.ledger,
        "ev_inv_ok",
        "MODEL_CLI_INVOCATION",
        {"job_id": "j", "wall_time_sec": 2, "tokens": 5, "note": {"stage": 3}},
    )
    inputs = harness.engine.collect_procedural_inputs(CAMPAIGN)
    assert {"ev_ok", "ev_inv_ok"} <= set(inputs["record_refs"])
    assert inputs["usage"]["total_wall_time_sec"] == 2.0


@pytest.mark.parametrize(
    "run_payload",
    [
        pytest.param({"scope": {"window": "OOS", "stage": 5}}, id="nested-oos-stage"),
        pytest.param({"note": "Stage 4 survivors"}, id="stage-text"),
        pytest.param({"result": {"outcome": "kept"}}, id="outcome-key"),
    ],
)
def test_source_run_payload_is_screened_even_for_a_stage_two_run(
    tmp_path: Path, run_payload: dict[str, Any]
) -> None:
    harness = Harness(tmp_path, defects=2)
    harness.ledger.insert_record(
        "runs",
        {
            "run_id": "run_tainted",
            "attempt": 1,
            "campaign_id": CAMPAIGN,
            "stage": 2,
            "spec_hash": "spec",
            "execution_status": "INVALID",
            "payload_json": run_payload,
        },
    )
    add_lesson(harness.ledger, "from_tainted_run", runs=["run_tainted"])
    with pytest.raises(RetrospectiveContaminationError):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert_refused_before_model(harness)


@pytest.mark.parametrize("campaign", ["OOS_c1", "campaign_stage4_best", "zone_b_run"])
def test_campaign_identity_is_screened_before_use(tmp_path: Path, campaign: str) -> None:
    harness = Harness(tmp_path)
    for call in (
        harness.engine.collect_procedural_inputs,
        harness.engine.generate_skill_proposal,
        harness.engine.should_trigger,
    ):
        with pytest.raises(RetrospectiveContaminationError):
            call(campaign)
    assert_refused_before_model(harness)


@pytest.mark.parametrize("campaign", [" campaign_1", "campaign_1 ", "campaign_1\n"])
def test_campaign_identity_must_be_exact(tmp_path: Path, campaign: str) -> None:
    harness = Harness(tmp_path)
    for call in (
        harness.engine.collect_procedural_inputs,
        harness.engine.generate_skill_proposal,
        harness.engine.should_trigger,
    ):
        with pytest.raises(ValueError, match="campaign_id"):
            call(campaign)
    assert_refused_before_model(harness)


@pytest.mark.parametrize(
    "diff",
    [
        "if evaluation result is PASS choose this model, else FAIL",
        "+ keep the prospective split",
        "+ rank by outcome",
    ],
)
def test_generated_diff_with_outcome_logic_is_rejected(tmp_path: Path, diff: str) -> None:
    harness = Harness(tmp_path)
    harness.reply_with(proposal_reply(harness.refs()[:1], minimal_diff=diff))
    with pytest.raises(RetrospectiveContaminationError):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert len(harness.runner.prompts) == 1
    harness.assert_no_side_effects()


def seed_run_row(ledger: AppendOnlyLedger, run_id: str, campaign: str, attempt: int = 1) -> None:
    ledger.insert_record(
        "runs",
        {
            "run_id": run_id,
            "attempt": attempt,
            "campaign_id": campaign,
            "stage": 2,
            "spec_hash": "spec",
            "execution_status": "INVALID",
            "payload_json": {},
        },
    )


@pytest.mark.parametrize(
    "sources",
    [
        pytest.param(["run_a1", "run_b1", "run_ghost"], id="mixed-and-unknown"),
        pytest.param(["run_a1", "run_b1"], id="mixed-only"),
        pytest.param(["run_a1", "run_ghost"], id="unknown-only"),
    ],
)
def test_ambiguous_source_provenance_is_rejected(tmp_path: Path, sources: list[str]) -> None:
    harness = Harness(tmp_path, defects=2)
    seed_run_row(harness.ledger, "run_a1", "campaign_1")
    seed_run_row(harness.ledger, "run_b1", "campaign_9")
    add_lesson(harness.ledger, "linked", runs=sources)
    with pytest.raises(InvalidProvenanceError):
        harness.engine.should_trigger("campaign_1")
    with pytest.raises(InvalidProvenanceError):
        harness.engine.collect_procedural_inputs("campaign_1")
    with pytest.raises(InvalidProvenanceError):
        harness.engine.generate_skill_proposal("campaign_1")
    assert_refused_before_model(harness)


def test_conflicting_attempts_of_one_source_run_are_rejected(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=2)
    seed_run_row(harness.ledger, "run_c1", "campaign_1", attempt=1)
    seed_run_row(harness.ledger, "run_c1", "campaign_9", attempt=2)
    add_lesson(harness.ledger, "conflicted", runs=["run_c1"])
    with pytest.raises(InvalidProvenanceError):
        harness.engine.collect_procedural_inputs("campaign_1")
    assert_refused_before_model(harness)


def test_non_list_source_runs_are_rejected(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=2)
    add_lesson(harness.ledger, "odd_sources", runs=[7])  # type: ignore[list-item]
    assert harness.engine.should_trigger(CAMPAIGN) is False


def test_lessons_without_resolvable_sources_are_not_eligible_anywhere(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=2)
    add_lesson(harness.ledger, "orphan", runs=["run_ghost"])
    add_lesson(harness.ledger, "no_sources", runs=[])
    assert harness.engine.should_trigger(CAMPAIGN) is False
    assert len(harness.engine.collect_procedural_inputs(CAMPAIGN)["impl_defect_lessons"]) == 2


def test_duplicate_rows_count_as_one_occurrence(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=0)
    seed_run_row(harness.ledger, "run_d1", CAMPAIGN)
    for index in range(3):
        add_lesson(harness.ledger, f"dup_row_{index}", runs=["run_d1"])
    assert harness.engine.should_trigger(CAMPAIGN) is False
    inputs = harness.engine.collect_procedural_inputs(CAMPAIGN)
    assert [item["lesson_id"] for item in inputs["impl_defect_lessons"]] == ["dup_row_0"]


def test_same_lessons_on_distinct_runs_are_distinct_occurrences(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=0)
    for index in range(3):
        seed_run_row(harness.ledger, f"run_k{index}", CAMPAIGN)
        add_lesson(harness.ledger, f"dup_row_{index}", runs=[f"run_k{index}"])
    assert harness.engine.should_trigger(CAMPAIGN) is True


@pytest.mark.parametrize("tags", [["DATA_GAP"], [], ["EVIDENCE_GAP", "DATA_GAP"]])
def test_only_actual_impl_defect_tags_are_counted(tmp_path: Path, tags: list[str]) -> None:
    harness = Harness(tmp_path, defects=0)
    for index in range(3):
        add_lesson(harness.ledger, f"typed_only_{index}", tags=tags)
    assert harness.engine.should_trigger(CAMPAIGN) is False
    assert harness.engine.collect_procedural_inputs(CAMPAIGN)["impl_defect_lessons"] == []
    with pytest.raises(NoProceduralRecordsError):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert_refused_before_model(harness)


def test_impl_defect_tag_among_other_tags_counts(tmp_path: Path) -> None:
    harness = Harness(tmp_path, defects=0)
    for index in range(3):
        add_lesson(harness.ledger, f"tagged_{index}", tags=["EVIDENCE_GAP", "IMPL_DEFECT"])
    assert harness.engine.should_trigger(CAMPAIGN) is True


def test_runs_without_derived_lessons_do_not_trigger(tmp_path: Path) -> None:
    """No lesson is derived or invented from run/verdict tags (no producer contract yet)."""
    harness = Harness(tmp_path, defects=0)
    for index in range(3):
        seed_run_row(harness.ledger, f"run_v{index}", CAMPAIGN)
    assert harness.engine.should_trigger(CAMPAIGN) is False
    with pytest.raises(NoProceduralRecordsError):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert_refused_before_model(harness)


# ------------------------------------------------------------- M2: cached / persisted rows
def valid_cached_payload(harness: Harness, **overrides: Any) -> dict[str, Any]:
    inputs = harness.engine.collect_procedural_inputs(CAMPAIGN)
    proposal_id = (
        "skp_"
        + canonical_json_hash({"campaign_id": CAMPAIGN, "inputs_sha256": inputs["inputs_sha256"]})[
            :16
        ]
    )
    payload: dict[str, Any] = {
        "proposal_id": proposal_id,
        "campaign_id": CAMPAIGN,
        "affected_skill": SKILL,
        "evidence_refs": [inputs["record_refs"][0]],
        "minimal_diff": DIFF,
        "test_fixtures": ["f1"],
        "regression_risks": ["r1"],
        "rollback_version": "1.0.0",
        "proposed_version": f"1.0.0+{proposal_id}",
        "inputs_sha256": inputs["inputs_sha256"],
        "policy_version": "V4.3.1-E1",
        "status": "PROPOSED",
        "proposer": "test",
        "baseline_sha256": normalized_sha256(harness.engine._prompts.skill_text("eda_plan")),
        "candidate_sha256": normalized_sha256(
            INSTRUCTION + "\n" + harness.engine._prompts.skill_text("eda_plan")
        ),
    }
    payload.update(overrides)
    return payload


def store_cached(harness: Harness, payload: dict[str, Any], **columns: Any) -> str:
    record: dict[str, Any] = {
        "proposal_id": payload["proposal_id"],
        "skill_name": payload["affected_skill"],
        "skill_version": payload["proposed_version"],
        "proposer": "test",
        "status": payload["status"],
        "payload_json": payload,
    }
    record.update(columns)
    harness.ledger.insert_record(
        "skill_proposals", record, idempotency_key=f"{payload['proposal_id']}:cached"
    )
    return str(payload["proposal_id"])


def test_clean_cached_proposal_is_returned_without_a_model_call(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    payload = valid_cached_payload(harness)
    store_cached(harness, payload)
    assert harness.engine.generate_skill_proposal(CAMPAIGN) == {
        k: v for k, v in payload.items() if k != "proposer"
    }
    assert harness.runner.prompts == [] and harness.budget.reserved == []
    assert table_count(harness.ledger, "skill_proposals") == 1


@pytest.mark.parametrize(
    ("overrides", "columns", "error"),
    [
        pytest.param(
            {"affected_skill": "evaluation/own_judge.py"}, {}, SkillApprovalError, id="eval-target"
        ),
        pytest.param(
            {"affected_skill": "policies/release_policy.yaml"},
            {},
            SkillApprovalError,
            id="policy-target",
        ),
        pytest.param(
            {"affected_skill": "skills/common/unknown_skill.md"},
            {},
            SkillApprovalError,
            id="unpinned-target",
        ),
        pytest.param(
            {"minimal_diff": "+ OOS winner"}, {}, RetrospectiveContaminationError, id="diff"
        ),
        pytest.param({"campaign_id": "campaign_9"}, {}, InvalidSkillProposalError, id="campaign"),
        pytest.param({"inputs_sha256": "0" * 64}, {}, InvalidSkillProposalError, id="stale-inputs"),
        pytest.param({"rollback_version": "0.9.0"}, {}, InvalidSkillProposalError, id="rollback"),
        pytest.param({"evidence_refs": ["invented"]}, {}, InvalidSkillProposalError, id="evidence"),
        pytest.param({"evidence_refs": []}, {}, InvalidSkillProposalError, id="empty-evidence"),
        pytest.param({"status": "EVALUATED"}, {}, InvalidSkillProposalError, id="payload-status"),
        pytest.param({}, {"status": "APPROVED"}, InvalidSkillProposalError, id="column-status"),
        pytest.param(
            {}, {"skill_name": "skills/common/other.md"}, InvalidSkillProposalError, id="col-skill"
        ),
        pytest.param({}, {"skill_version": "9.9.9"}, InvalidSkillProposalError, id="col-version"),
        pytest.param({"extra": "field"}, {}, InvalidSkillProposalError, id="extra-field"),
        pytest.param({"test_fixtures": []}, {}, InvalidSkillProposalError, id="no-fixtures"),
        pytest.param({"policy_version": "V0"}, {}, InvalidSkillProposalError, id="policy-version"),
    ],
)
def test_cached_proposal_is_revalidated(
    tmp_path: Path, overrides: dict[str, Any], columns: dict[str, Any], error: type[Exception]
) -> None:
    harness = Harness(tmp_path)
    store_cached(harness, valid_cached_payload(harness, **overrides), **columns)
    with pytest.raises(error):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert harness.runner.prompts == [] and harness.budget.reserved == []
    assert table_count(harness.ledger, "skill_proposals") == 1  # nothing added or changed


@pytest.mark.parametrize(
    "value",
    [
        "schema_first_pass_rate",
        "first pass rate",
        "bypass",
        "password",
        "compass",
        "tool call failed",
        {"stage": 2},
        {"stage": [0, 1, 3]},
        {"zone": "ZONE_A"},
        {"window": {"start_ms": 0, "end_ms_exclusive": 1}},
        {"retries": 4},
        "evaluation_harness",
        "run_c1_card7_0",
    ],
)
def test_screen_accepts_procedural_records(value: Any) -> None:
    _scan(value, "record")


@pytest.mark.parametrize(
    "value",
    [
        {"meta": [{"evaluation_result": "PASS"}]},
        {"failure_outcome": "FAIL"},
        {"sample": "HISTORICAL_PASS"},
        {"events": [{"window": "PROSPECTIVE"}]},
        {"stage": [4, 5]},
        {"scope": {"stage": "5"}},
        {"zone": "B"},
        {"scope": {"window": "OOS"}},
        "sharpe",
        "leaderboard",
        "LIVE_PILOT_READY",
        "derived_result",
        "pass_rate",
    ],
)
@pytest.mark.parametrize("location", ["SCHEMA_VALIDATION_ERROR", "TOOL_MISUSE", "lesson", "run"])
def test_screen_refuses_contamination_in_each_source(
    tmp_path: Path, location: str, value: Any
) -> None:
    harness = Harness(tmp_path, defects=0)
    payload = {"record": value}
    if location == "lesson":
        add_lesson(harness.ledger, "l1", payload=payload)
    elif location == "run":
        harness.ledger.insert_record(
            "runs",
            {
                "run_id": "r1",
                "attempt": 1,
                "campaign_id": CAMPAIGN,
                "stage": 0,
                "spec_hash": "s1",
                "payload_json": payload,
            },
        )
        add_lesson(harness.ledger, "l1", runs=["r1"])
    else:
        add_event(harness.ledger, "e1", location, payload)
    with pytest.raises(RetrospectiveContaminationError):
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert_refused_before_model(harness)


@pytest.mark.parametrize("key", ["zone", "window", "split", "segment", "period", "sample", "phase"])
def test_screen_checks_nested_context_leaves(key: str) -> None:
    value = "B" if key == "zone" else "test"
    with pytest.raises(RetrospectiveContaminationError):
        _scan({key: {"tag": [{"value": value}]}}, "record")


def test_collect_uses_only_exact_procedural_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path, defects=1)
    query = harness.ledger.query_events
    calls = []

    def capture(**kwargs: Any) -> list[dict[str, Any]]:
        calls.append((kwargs["table"], kwargs["filters"]))
        return query(**kwargs)

    monkeypatch.setattr(harness.ledger, "query_events", capture)
    harness.engine.collect_procedural_inputs(CAMPAIGN)
    assert calls == [
        ("lessons", {"learning_kind": "PROCEDURAL"}),
        ("runs", {"run_id": "run_lesson_0"}),
        *(
            ("events", {"event_type": kind, "campaign_id": CAMPAIGN})
            for kind in ("SCHEMA_VALIDATION_ERROR", "TOOL_MISUSE", "MODEL_CLI_INVOCATION")
        ),
    ]


def test_one_lesson_can_count_two_runs(tmp_path: Path) -> None:
    engine, ledger = engine_for(tmp_path, impl_defect_trigger_count=2)
    for key in ("r1", "r2"):
        add_run(ledger, key)
    add_lesson(ledger, "l1", runs=["r1", "r2"])
    assert engine.should_trigger(CAMPAIGN)
    assert len(engine.collect_procedural_inputs(CAMPAIGN)["impl_defect_lessons"]) == 1


@pytest.mark.parametrize("change", [{"kind": "MARKET"}, {"lesson_type": "DATA_GAP"}])
def test_kind_and_type_are_separate_guards(tmp_path: Path, change: dict[str, Any]) -> None:
    harness = Harness(tmp_path, defects=2)
    add_lesson(harness.ledger, "l1", **change)
    assert not harness.engine.should_trigger(CAMPAIGN)


def test_duplicate_source_lessons_with_different_payloads_count_as_one(tmp_path: Path) -> None:
    engine, ledger = engine_for(tmp_path, impl_defect_trigger_count=2)
    add_run(ledger, "r1")
    for index in range(2):
        add_lesson(ledger, f"l{index}", runs=["r1"], payload={"index": index})
    assert not engine.should_trigger(CAMPAIGN)
    assert [
        row["lesson_id"]
        for row in engine.collect_procedural_inputs(CAMPAIGN)["impl_defect_lessons"]
    ] == ["l0"]


def test_generate_rejects_unrelated_diff_headers(tmp_path: Path) -> None:
    from research.diagnosis.skill_patch import SkillPatchError

    harness = Harness(tmp_path)
    harness.reply_with(
        proposal_reply(harness.refs()[:1], minimal_diff=DIFF.replace(SKILL, "evaluation/judge.py"))
    )
    with pytest.raises(SkillPatchError) as exc:
        harness.engine.generate_skill_proposal(CAMPAIGN)
    assert exc.value.code == "P_DIFF_TARGET"
    harness.assert_no_side_effects()
