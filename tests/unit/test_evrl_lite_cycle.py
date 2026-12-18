"""EVRL-Lite controller contracts with local SQLite and synthetic market data."""

from __future__ import annotations

import json
import os
import runpy
import sqlite3
import subprocess
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from core.contracts import EvidenceStatus, ExecutionStatus, LessonType, VerdictDecision, ZoneId
from core.exceptions import CliQuotaExhaustedError
from core.model_gateway import ModelGateway
from core.schemas import HypothesisCard, JobResult, PromptJob, VerdictRecord
from evaluation.own_judge import OwnStage0To3Judge
from evaluation.sandbox.docker_runner import DockerTierARunner, SandboxExecutionResult
from research.cycle.cli import _fixture_card, build_controller
from research.cycle.controller import _OFFLINE_SOURCE, CycleController
from research.cycle.slot_allocator import EVRL_LITE_DEFAULT_SLOTS, FixedSlotAllocator

ROOT = Path(__file__).resolve().parents[2]
MANDATE = ROOT / "policies/mandates/crypto_evrl_lite_c1.yaml"


def fixture_controller(path: Path) -> CycleController:
    path.mkdir()
    return build_controller(MANDATE, path / "zone_a.sqlite", offline_fixture=True)


def test_k12_slot_distribution_includes_open_discovery_and_r06_1() -> None:
    slots = FixedSlotAllocator().allocate(
        campaign_id="campaign",
        cycle_idx=1,
        seed=42,
        available_map_cells=[],
        open_contradictions=[],
        lessons=[],
    )
    assert len(slots) == 12
    assert Counter(slot["route"] for slot in slots) == EVRL_LITE_DEFAULT_SLOTS
    assert [slot["effective_route"] for slot in slots] == [
        "R03",
        "R03",
        "R03",
        "R03",
        "R03",
        "R03",
        "R03",
        "R03",
        "R01",
        "R03",
        "RANDOM",
        "R01",
    ]


def test_orient_cycle_plan_deterministic_for_same_seed(tmp_path: Path) -> None:
    first, _ = fixture_controller(tmp_path / "first")._orient(1, seed=42)
    second, _ = fixture_controller(tmp_path / "second")._orient(1, seed=42)
    for key in ("slots", "context_snapshot_id"):
        assert json.dumps(first[key]) == json.dumps(second[key])


def test_open_discovery_proposed_new_family_runs_through_triage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = fixture_controller(tmp_path / "open")
    jobs: list[tuple[PromptJob, str | None]] = []
    execute = ModelGateway.execute_job

    def capture(
        self: ModelGateway,
        job: PromptJob,
        compiled_prompt: str,
        output_schema: dict[str, Any],
        *,
        work_dir: Path,
        exclude_family: str | None = None,
    ) -> JobResult:
        jobs.append((job, exclude_family))
        return execute(
            self,
            job,
            compiled_prompt,
            output_schema,
            work_dir=work_dir,
            exclude_family=exclude_family,
        )

    monkeypatch.setattr(ModelGateway, "execute_job", capture)
    result = controller.run_cycle(1, use_sandbox=False)
    assert result["candidates"] == 12
    rows = controller.ledger.query_events(table="cards", filters={"slot": "OPEN_DISCOVERY"})
    assert len(rows) == 1
    card = json.loads(rows[0]["payload_json"])["card"]
    assert card["map_cell"]["mechanism_family"] == "PROPOSED_NEW"
    assert rows[0]["lifecycle_state"] == "REGISTERED"
    jobs_by_skill = {
        job.task_id: (job, excluded) for job, excluded in jobs if job.card_id == card["card_id"]
    }
    roles = ["implement_and_debug", "falsification_audit", "symmetric_autopsy"]
    snapshots = {jobs_by_skill[skill][0].context_snapshot_id for skill in roles}
    assert len(snapshots) == 3
    assert jobs_by_skill["falsification_audit"][1] == "openai"
    assert jobs_by_skill["symmetric_autopsy"][1] == "openai"
    runs = controller.ledger.query_events(table="runs", filters={"card_id": card["card_id"]})
    for run in runs:
        metadata = json.loads(run["payload_json"])
        assert metadata["sandbox_mode"] == "OFFLINE_ISOLATED"
        assert metadata["audit_family"] != metadata["implementation_family"]
    lessons = controller.ledger.query_events(
        table="lessons",
        filters={
            "hypothesis_version": f"{card['card_id']}:v1",
        },
    )
    assert [item["lesson_type"] for item in lessons] == ["EVIDENCE_GAP"]


def test_two_consecutive_zero_survivor_cycles_emit_warning_without_stopping(tmp_path: Path) -> None:
    controller = fixture_controller(tmp_path / "diagnostic")
    results = controller.run_campaign(3, use_sandbox=False)
    assert [result["stage2_survivors"] for result in results] == [0, 0, 0]
    assert all(result["status"] == "COMPLETED" for result in results)
    assert all(len(result["cycle_plan"]["slots"]) == 12 for result in results)
    warnings = controller.ledger.query_events(filters={"event_type": "DIAGNOSTIC_WARNING"})
    assert len(warnings) >= 1
    assert json.loads(warnings[0]["payload_json"])["cycle_idx"] == 2


def test_cli_quota_exhaustion_settles_budget_and_pauses_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = tmp_path / "quota"
    controller = fixture_controller(directory)
    original = ModelGateway.execute_job

    def exhaust(self: ModelGateway, job: PromptJob, *args: object, **kwargs: object) -> JobResult:
        if job.task_id == "symmetric_autopsy":
            raise CliQuotaExhaustedError("all")
        return original(self, job, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ModelGateway, "execute_job", exhaust)
    assert controller.run_cycle(1, use_sandbox=False)["status"] == "PAUSED_QUOTA"
    for table in ("cycle_plans", "cards", "runs", "verdicts", "lessons", "scope_verdicts"):
        assert controller.ledger.query_events(table=table) == []
    assert len(controller.ledger.query_events(filters={"event_type": "CYCLE_PAUSED_QUOTA"})) == 1
    with closing(sqlite3.connect(directory / "zone_a.budget.sqlite")) as conn:
        assert conn.execute(
            "SELECT count(*) FROM reservation_ledger WHERE status = 'RESERVED'"
        ).fetchone() == (0,)


def test_cli_offline(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "research.cycle.cli", "run"]
    env = {**os.environ, "PYTHONUTF8": "1"}
    help_result = subprocess.run(command + ["--help"], cwd=ROOT, check=True, capture_output=True)
    assert b"--offline-fixture" in help_result.stdout
    result = subprocess.run(
        command
        + [
            "--mandate",
            str(MANDATE),
            "--cycles",
            "1",
            "--offline-fixture",
            "--ledger-path",
            str(tmp_path / "zone_a.sqlite"),
            "--json",
        ],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    assert json.loads(result.stdout)[0]["status"] == "COMPLETED"


def test_stage_one_autopsy_uses_structured_lesson_without_model(tmp_path: Path) -> None:
    controller = fixture_controller(tmp_path / "short")
    lesson = controller._autopsy.run_autopsy(
        card=HypothesisCard.model_validate(_fixture_card(1, False)),
        verdict=VerdictRecord(
            execution_status=ExecutionStatus.INVALID,
            evidence_status=None,
            decision=None,
            failure_tags=["DATA_GAP"],
            evidence_scope={"zone": ZoneId.ZONE_A.value, "stage": 1},
        ),
        trade_summary={},
        bt_summary={},
        campaign_id=controller.mandate.campaign_id,
    )
    assert lesson.type is LessonType.DATA_GAP
    assert controller.ledger.query_events(filters={"event_type": "MODEL_CLI_INVOCATION"}) == []


def test_tier_a_execution_metadata_and_freeze_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = fixture_controller(tmp_path / "docker")
    calls = 0

    def tier_a(
        self: DockerTierARunner,
        *,
        data_dir: Path,
        strategy_file: Path,
        spec_file: Path,
        output_dir: Path,
    ) -> SandboxExecutionResult:
        nonlocal calls
        calls += 1
        assert strategy_file.read_text(encoding="utf-8") == _OFFLINE_SOURCE
        proposal = runpy.run_path(str(strategy_file))["propose_orders"]
        spec = json.loads(spec_file.read_text(encoding="utf-8"))
        bars = pl.read_parquet(data_dir / "bars.parquet")
        path = output_dir / "signals.parquet"
        proposal(bars, spec["params"]).write_parquet(path)
        return SandboxExecutionResult("OK", path, 0.0, 0, "")

    evaluate = OwnStage0To3Judge.evaluate

    def passes_is(self: OwnStage0To3Judge, **kwargs: Any) -> VerdictRecord:
        verdict = evaluate(self, **kwargs)
        assert verdict.execution_status is ExecutionStatus.VALID
        return verdict.model_copy(
            update={
                "evidence_status": EvidenceStatus.SUPPORTED_IN_SCOPE,
                "decision": VerdictDecision.ADVANCE,
                "failure_tags": [],
            }
        )

    monkeypatch.setattr(DockerTierARunner, "run_strategy", tier_a)
    monkeypatch.setattr(OwnStage0To3Judge, "evaluate", passes_is)
    result = controller.run_cycle(1)
    assert calls > result["registered"] > 0
    assert len(result["freeze_pending"]) == result["stage2_survivors"] > 0
    assert len(controller.ledger.query_events(filters={"event_type": "FREEZE_PENDING"})) == len(
        result["freeze_pending"]
    )
    assert {
        json.loads(row["payload_json"])["sandbox_mode"]
        for row in controller.ledger.query_events(table="runs")
    } == {"DOCKER_TIER_A"}
