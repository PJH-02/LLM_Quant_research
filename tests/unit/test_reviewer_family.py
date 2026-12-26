"""The reviewer family exclusion holds when the other families are out of quota (offline fixture)."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from core.clock import utc_iso
from core.contracts import CliProvider
from core.exceptions import BudgetExceededError
from core.host_memory import plan_memory
from core.model_gateway import ModelGateway
from core.schemas import BudgetRequest, JobResult, LessonRecord, PromptJob
from research.cycle.autopsy import AutopsyAndLessonExtractor
from research.cycle.cli import build_controller
from research.cycle.controller import CycleController

ROOT = Path(__file__).resolve().parents[2]
MANDATE = ROOT / "policies/mandates/crypto_evrl_lite_c1.yaml"


@pytest.fixture
def controller(tmp_path: Path) -> CycleController:
    return build_controller(
        MANDATE,
        tmp_path / "zone_a.sqlite",
        offline_fixture=True,
        memory=plan_memory("parallel", 16.0),
    )


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The task of every job the gateway executed."""
    executed: list[str] = []
    execute = ModelGateway.execute_job

    def spy(self: ModelGateway, job: PromptJob, *args: Any, **kwargs: Any) -> JobResult:
        executed.append(job.task_id)
        return execute(self, job, *args, **kwargs)

    monkeypatch.setattr(ModelGateway, "execute_job", spy)
    return executed


def _only_openai_left(controller: CycleController) -> None:
    until = utc_iso(datetime.now(UTC) + timedelta(hours=1))
    for provider in (CliProvider.CLAUDE, CliProvider.AGY):
        controller._skills.budget.mark_cli_quota_exhausted(provider, until)


def test_audit_pauses_the_cycle_instead_of_using_the_implementer_family(
    controller: CycleController, jobs: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    test = controller._test

    def implemented(impl: Any, seed: int, trials: int) -> Any:
        assert impl.family == "openai"
        _only_openai_left(controller)
        return test(impl, seed, trials)

    monkeypatch.setattr(controller, "_test", implemented)
    assert controller.run_cycle(1, use_sandbox=False)["status"] == "PAUSED_QUOTA"
    assert "implement_and_debug" in jobs
    assert "falsification_audit" not in jobs


def _daily_calls_used_up(controller: CycleController) -> None:
    provider = controller._gateway.reviewer_provider()
    with contextlib.suppress(BudgetExceededError):
        for _ in range(200):
            controller._skills.budget.reserve(
                BudgetRequest(request_id=uuid4().hex, cli_provider=provider, calls=1)
            )


@pytest.mark.parametrize("use_up", [_only_openai_left, _daily_calls_used_up])
def test_autopsy_without_another_family_keeps_the_verdict_lesson(
    controller: CycleController,
    jobs: list[str],
    monkeypatch: pytest.MonkeyPatch,
    use_up: Callable[[CycleController], None],
) -> None:
    autopsy = AutopsyAndLessonExtractor.run_autopsy

    def exhausted(self: AutopsyAndLessonExtractor, **kwargs: Any) -> LessonRecord:
        use_up(controller)
        return autopsy(self, **kwargs)

    monkeypatch.setattr(AutopsyAndLessonExtractor, "run_autopsy", exhausted)
    result = controller.run_cycle(1, use_sandbox=False)
    assert result["status"] == "COMPLETED"
    assert result["backtests"] > 0
    assert "symmetric_autopsy" not in jobs
    ledger = controller.ledger
    assert len(ledger.query_events(table="lessons")) == result["registered"]
    events = ledger.query_events(filters={"event_type": "AUTOPSY_QUOTA_EXHAUSTED"})
    assert events
    for event in events:
        payload = json.loads(event["payload_json"])
        assert payload["skill"] == "symmetric_autopsy"
        assert payload["cycle_id"] == event["correlation_id"]
        assert ledger.query_events(table="cards", filters={"card_id": payload["card_id"]})
