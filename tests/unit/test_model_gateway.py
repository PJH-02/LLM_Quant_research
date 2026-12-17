"""Verify subscription-CLI routing, repair, quota breaker, and transcript auditing."""

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core import cli_adapters
from core.budget import BudgetManager
from core.cli_adapters import (
    CliInvocationResult,
    SubprocessCliRunner,
    build_command,
    detect_quota_exhaustion,
    sha256_hex,
)
from core.contracts import CliProvider, JobStatus, ZoneId
from core.exceptions import CliQuotaExhaustedError
from core.model_gateway import ModelGateway
from core.schemas import BudgetRequest, LedgerEvent, PromptJob

ROOT = Path(__file__).resolve().parents[2]
ROUTING = ROOT / "policies" / "model_routing.yaml"
DEFAULTS = ROOT / "policies" / "budget_defaults.yaml"
SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["status"],
    "properties": {"status": {"enum": ["OK", "BLOCKED"]}},
}
OK_BODY = json.dumps({"status": "OK", "artifact_type": "note", "artifact": {"x": 1}})
QUOTA_STDERR = "Error 429: Rate limit reached"


def make_job(reservation_id: str = "res-1", role: str = "DIRECTOR") -> PromptJob:
    deadline = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return PromptJob(
        job_id="job-real",
        zone=ZoneId.ZONE_A,
        role=role,  # type: ignore[arg-type]
        task_id="task",
        mandate_id="mandate",
        card_id="card-real",
        policy_hash="ph",
        role_version="1",
        skill_version="1",
        adapter_version="1",
        model_manifest_id="manifest-real",
        context_snapshot_id="ctx",
        context_mode="full",
        allowed_tools=[],
        allowed_dataset_ids=[],
        allowed_windows=[],
        budget_reservation_id=reservation_id,
        max_tool_calls=0,
        max_output_tokens=1000,
        deadline=deadline,
        output_schema_version="1",
    )


def reply(
    provider: CliProvider, prompt: str, stdout: str = "", stderr: str = "", code: int = 0
) -> CliInvocationResult:
    return CliInvocationResult(
        cli_provider=provider,
        model_name="m",
        raw_stdout=stdout,
        raw_stderr=stderr,
        exit_code=code,
        wall_time_sec=1.5,
        prompt_sha256=sha256_hex(prompt),
        output_sha256=sha256_hex(stdout),
        quota_exhausted=detect_quota_exhaustion(stdout, stderr, code, ["rate limit", "429"]),
    )


Script = Callable[[CliProvider, str], CliInvocationResult]


class FakeRunner:
    def __init__(self, script: Script) -> None:
        self.script = script
        self.calls: list[tuple[CliProvider, str]] = []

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
        self.calls.append((provider, prompt_text))
        return self.script(provider, prompt_text)


class MockBudget:
    def __init__(self) -> None:
        self.exhausted: dict[CliProvider, str] = {}

    def is_cli_available(self, provider: CliProvider) -> bool:
        return provider not in self.exhausted

    def mark_cli_quota_exhausted(self, provider: CliProvider, cooldown_until_utc: str) -> None:
        self.exhausted[provider] = cooldown_until_utc


class Ledger:
    def __init__(self) -> None:
        self.events: list[LedgerEvent] = []

    def append_event(self, event: LedgerEvent) -> str:
        self.events.append(event)
        return event.event_id

    def query_events(
        self, *, table: str, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        return []


def gateway(
    tmp_path: Path, runner: FakeRunner, budget: Any, ledger: Ledger | None = None
) -> ModelGateway:
    return ModelGateway(ROUTING, runner, budget, ledger, transcript_dir=tmp_path / "tx")


def transcripts(tmp_path: Path) -> list[dict[str, Any]]:
    files = sorted((tmp_path / "tx").glob("*.json"))
    return [json.loads(f.read_text(encoding="utf-8")) for f in files]


def test_execute_job_records_transcript_and_overwrites_untrusted_ids(tmp_path: Path) -> None:
    spoof = {
        "status": "OK",
        "job_id": "evil",
        "card_id": "evil",
        "model_manifest_id": "evil",
        "prompt_sha256": "evil",
        "artifact": {"job_id": "evil", "card_id": "evil", "keep": "한글"},
    }
    runner = FakeRunner(lambda p, t: reply(p, t, stdout="```json\n" + json.dumps(spoof) + "\n```"))
    ledger = Ledger()
    result = gateway(tmp_path, runner, MockBudget(), ledger).execute_job(
        make_job(), "prompt 한글", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.OK
    assert result.artifact == {
        "job_id": "job-real",
        "card_id": "card-real",
        "keep": "한글",
    }
    (record,) = transcripts(tmp_path)
    assert record["job_id"] == "job-real" and record["card_id"] == "card-real"
    assert record["model_manifest_id"] == "manifest-real"
    assert record["prompt_text"] == "prompt 한글"
    assert record["prompt_sha256"] == sha256_hex("prompt 한글")
    assert record["output_sha256"] == sha256_hex(record["raw_stdout"])
    assert {"raw_stderr", "wall_time_sec", "cli_provider", "model_name", "exit_code"} <= set(record)
    (event,) = ledger.events
    assert event.payload["job_id"] == "job-real"


def test_artifact_ids_overwritten_with_prompt_hash(tmp_path: Path) -> None:
    body = json.dumps(
        {"status": "OK", "artifact": {"prompt_sha256": "x", "model_manifest_id": "x"}}
    )
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=body))
    result = gateway(tmp_path, runner, MockBudget()).execute_job(
        make_job(), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.artifact == {
        "prompt_sha256": sha256_hex("p"),
        "model_manifest_id": "manifest-real",
    }


def test_schema_repair_once_preserves_original_attempt(tmp_path: Path) -> None:
    outputs = iter(["{not json", OK_BODY])
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=next(outputs)))
    result = gateway(tmp_path, runner, MockBudget()).execute_job(
        make_job(), "ORIGINAL PROMPT", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.OK
    first, second = transcripts(tmp_path)
    assert first["raw_stdout"] == "{not json" and first["prompt_text"] == "ORIGINAL PROMPT"
    assert "ORIGINAL PROMPT" not in runner.calls[1][1]
    assert "validation error" in runner.calls[1][1].lower()
    assert second["raw_stdout"] == OK_BODY


def test_two_consecutive_schema_failures_are_technical_failure(tmp_path: Path) -> None:
    bad = json.dumps({"status": "NOPE"})
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=bad))
    result = gateway(tmp_path, runner, MockBudget()).execute_job(
        make_job(), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.TECHNICAL_FAILURE
    assert len(runner.calls) == 2 and len(transcripts(tmp_path)) == 2


def test_quota_exhausted_triggers_circuit_breaker_and_fallback(tmp_path: Path) -> None:
    def script(provider: CliProvider, prompt: str) -> CliInvocationResult:
        if provider is CliProvider.CLAUDE:
            return reply(provider, prompt, stderr=QUOTA_STDERR, code=1)
        return reply(provider, prompt, stdout=OK_BODY)

    budget = MockBudget()
    runner = FakeRunner(script)
    result = gateway(tmp_path, runner, budget).execute_job(
        make_job(), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.OK
    assert [c[0] for c in runner.calls] == [CliProvider.CLAUDE, CliProvider.AGY]
    assert set(budget.exhausted) == {CliProvider.CLAUDE}
    assert budget.exhausted[CliProvider.CLAUDE].endswith("Z")


def test_all_clis_exhausted_raises_cli_quota_error(tmp_path: Path) -> None:
    runner = FakeRunner(lambda p, t: reply(p, t, stderr=QUOTA_STDERR, code=1))
    budget = MockBudget()
    with pytest.raises(CliQuotaExhaustedError):
        gateway(tmp_path, runner, budget).execute_job(make_job(), "p", SCHEMA, work_dir=tmp_path)
    assert set(budget.exhausted) == {CliProvider.CLAUDE, CliProvider.AGY}
    with pytest.raises(CliQuotaExhaustedError):
        gateway(tmp_path, runner, budget).select_route("DIRECTOR")


def test_real_budget_manager_opens_breaker_and_releases_reservation(tmp_path: Path) -> None:
    db = tmp_path / "budget.sqlite"
    manager = BudgetManager(db, DEFAULTS)
    reservation = manager.reserve(
        BudgetRequest(
            request_id="r1", cli_provider=CliProvider.CLAUDE, calls=1, session_wall_sec=60
        )
    )
    runner = FakeRunner(lambda p, t: reply(p, t, stderr=QUOTA_STDERR, code=1))
    with pytest.raises(CliQuotaExhaustedError):
        gateway(tmp_path, runner, manager).execute_job(
            make_job(reservation.reservation_id), "p", SCHEMA, work_dir=tmp_path
        )
    assert not manager.is_cli_available(CliProvider.CLAUDE)
    assert not manager.is_cli_available(CliProvider.AGY)
    with closing(sqlite3.connect(db)) as conn:
        row = conn.execute(
            "SELECT status FROM reservation_ledger WHERE reservation_id = ?",
            (reservation.reservation_id,),
        ).fetchone()
    assert row == ("CANCELLED",)


def test_real_budget_manager_settles_successful_job(tmp_path: Path) -> None:
    db = tmp_path / "budget.sqlite"
    manager = BudgetManager(db, DEFAULTS)
    reservation = manager.reserve(
        BudgetRequest(
            request_id="r2", cli_provider=CliProvider.CLAUDE, calls=1, session_wall_sec=60
        )
    )
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=OK_BODY))
    gateway(tmp_path, runner, manager).execute_job(
        make_job(reservation.reservation_id), "p", SCHEMA, work_dir=tmp_path
    )
    with closing(sqlite3.connect(db)) as conn:
        row = conn.execute(
            "SELECT status, calls FROM reservation_ledger WHERE reservation_id = ?",
            (reservation.reservation_id,),
        ).fetchone()
    assert row == ("SETTLED", 1)


def test_cross_family_route_selection_excludes_implementer_family(tmp_path: Path) -> None:
    gw = gateway(tmp_path, FakeRunner(lambda p, t: reply(p, t)), MockBudget())
    for attempt in (1, 2, 3):
        provider, _, _ = gw.select_route("REVIEWER", exclude_family="anthropic", attempt=attempt)
        assert provider in {CliProvider.CODEX, CliProvider.AGY}
    assert gw.select_route("REVIEWER")[0] is CliProvider.CODEX


def test_routing_policy_has_no_opencode_or_usd() -> None:
    text = ROUTING.read_text(encoding="utf-8").lower()
    assert "opencode" not in text and "usd" not in text and "api_key" not in text


def test_missing_binary_returns_127_without_crash(tmp_path: Path) -> None:
    runner = SubprocessCliRunner(env={"PATH": str(tmp_path)})
    result = runner.invoke(CliProvider.CODEX, "m", "hi", timeout_sec=5, work_dir=tmp_path)
    assert result.exit_code == 127 and not result.quota_exhausted
    assert result.raw_stderr.startswith("CLI_BINARY_NOT_FOUND")
    assert result.prompt_sha256 == sha256_hex("hi")


def test_windows_script_wrappers() -> None:
    assert build_command("C:/x/claude.cmd", ["-p"], "win32") == [
        "cmd",
        "/c",
        "C:/x/claude.cmd",
        "-p",
    ]
    assert build_command("C:/x/a.BAT", [], "win32")[:2] == ["cmd", "/c"]
    ps = build_command("C:/x/codex.ps1", ["exec"], "win32")
    assert ps[:5] == ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
    assert build_command("/usr/bin/claude", ["-p"], "linux") == ["/usr/bin/claude", "-p"]
    assert build_command("C:/x/claude.cmd", [], "linux") == ["C:/x/claude.cmd"]


def test_subprocess_runner_pipes_utf8_stdin_and_sets_pythonutf8(tmp_path: Path) -> None:
    import sys

    script = tmp_path / "echo_cli.py"
    script.write_text(
        "import os,sys\n"
        "data=sys.stdin.buffer.read().decode('utf-8')\n"
        "sys.stdout.buffer.write((data+'|'+os.environ.get('PYTHONUTF8','')+'|'"
        "+str('OPENAI_API_KEY' in os.environ)).encode('utf-8'))\n",
        encoding="utf-8",
    )
    wrapper = tmp_path / "fake_cli.cmd" if sys.platform == "win32" else tmp_path / "fake_cli"
    if sys.platform == "win32":
        # cmd.exe reads batch files in the ANSI/OEM code page, not UTF-8.
        wrapper.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="mbcs")
    else:
        wrapper.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8"
        )
        wrapper.chmod(0o755)
    import os

    env = dict(os.environ) | {"CODEX_CLI_BIN": str(wrapper), "OPENAI_API_KEY": "secret"}
    result = SubprocessCliRunner(env=env).invoke(
        CliProvider.CODEX, "m", "안녕 prompt", timeout_sec=30, work_dir=tmp_path
    )
    assert result.exit_code == 0
    assert result.raw_stdout == "안녕 prompt|1|False"
    assert result.output_sha256 == sha256_hex(result.raw_stdout)
    assert not result.quota_exhausted


def test_quota_detection_never_flags_healthy_json() -> None:
    patterns = list(cli_adapters.DEFAULT_QUOTA_PATTERNS)
    healthy = json.dumps({"status": "OK", "artifact": "mentions rate limit and 429"})
    assert not detect_quota_exhaustion(healthy, "", 0, patterns)
    assert not detect_quota_exhaustion("```json\n" + healthy + "\n```", "", 0, patterns)
    assert detect_quota_exhaustion("", "Usage Limit reached", 1, patterns)
    assert detect_quota_exhaustion("not json", "Too Many Requests", 0, patterns)
    assert not detect_quota_exhaustion("", "pid 14290 failed", 1, patterns)
