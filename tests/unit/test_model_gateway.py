"""Verify subscription-CLI routing, repair, quota breaker, and transcript auditing."""

import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from core import cli_adapters
from core.budget import BudgetManager
from core.cli_adapters import (
    CliInvocationResult,
    SubprocessCliRunner,
    build_command,
    detect_quota_exhaustion,
    extract_json_text,
    sha256_hex,
    unwrap_agy_stream_json,
)
from core.clock import utc_iso
from core.contracts import CliProvider, JobStatus, ZoneId
from core.exceptions import BudgetExceededError, CliQuotaExhaustedError, PolicyViolationError
from core.model_gateway import ModelGateway
from core.schemas import BudgetDelta, BudgetRequest, LedgerEvent, PromptJob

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
    # Every CLI call is a new session: the retry repeats the task, the answer and its error.
    assert runner.calls[1][1].startswith("ORIGINAL PROMPT\n")
    assert json.dumps("{not json") in runner.calls[1][1]
    assert "Validation error: response contains no parseable JSON object" in runner.calls[1][1]
    # A caller such as the WQ seeder does not state the schema in its prompt, so the retry does.
    assert runner.calls[1][1].endswith(json.dumps(SCHEMA, ensure_ascii=False, sort_keys=True))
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


def test_routing_policy_uses_cli_model_ids() -> None:
    model_ids = {
        "agy": {"gemini-4-neon-high", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-low"},
        "claude": {"claude-opus-5-5", "claude-sonnet-5-5"},
        "codex": {"gpt-6.2-sol", "gpt-6.3-astra", "gpt-6-luna"},
    }
    policy = yaml.safe_load(ROUTING.read_text(encoding="utf-8"))
    for role, routes in policy["static_routing"].items():
        entries = (
            routes["candidates"] if role == "REVIEWER" else [routes["primary"], routes["fallback"]]
        )
        for route in entries:
            model = route["model"]
            assert re.fullmatch(r"[a-z0-9][a-z0-9._-]*", model), (role, model)
            assert model in model_ids[route["cli"]], (role, route)


def test_missing_binary_returns_127_without_crash(tmp_path: Path) -> None:
    runner = SubprocessCliRunner(env={"PATH": str(tmp_path)})
    result = runner.invoke(CliProvider.CODEX, "m", "hi", timeout_sec=5, work_dir=tmp_path)
    assert result.exit_code == 127 and not result.quota_exhausted
    assert result.raw_stderr.startswith("CLI_BINARY_NOT_FOUND")
    assert result.prompt_sha256 == sha256_hex("hi")


def test_windows_script_wrappers() -> None:
    line = build_command("C:/x y/claude.cmd", ["-p", "--model", "Gemini Neon"], "win32")
    assert line == 'cmd /d /s /c ""C:/x y/claude.cmd" -p --model "Gemini Neon""'
    assert isinstance(build_command("C:/x/a.BAT", [], "win32"), str)
    ps = build_command("C:/x/codex.ps1", ["exec"], "win32")
    assert isinstance(ps, list) and ps[:5] == [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
    ]
    assert build_command("/usr/bin/claude", ["-p"], "linux") == ["/usr/bin/claude", "-p"]
    assert build_command("C:/x/claude.cmd", [], "linux") == ["C:/x/claude.cmd"]
    with pytest.raises(PolicyViolationError):
        build_command("C:/x/claude.cmd", ["a&b"], "win32")


def make_cli(directory: Path, script_body: str, name: str = "fake_cli") -> Path:
    """Create a launcher (.cmd on Windows) around a Python script; interpreter via PYEXE."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "cli_script.py").write_text(script_body, encoding="utf-8")
    if sys.platform == "win32":
        wrapper = directory / f"{name}.cmd"
        wrapper.write_text('@echo off\r\n"%PYEXE%" "%~dp0cli_script.py" %*\r\n', encoding="utf-8")
    else:
        wrapper = directory / name
        wrapper.write_text(
            '#!/bin/sh\n"$PYEXE" "$(dirname "$0")/cli_script.py" "$@"\n', encoding="utf-8"
        )
        wrapper.chmod(0o755)
    return wrapper


def cli_env(**extra: str) -> dict[str, str]:
    return dict(os.environ) | {"PYEXE": sys.executable} | extra


ECHO_SCRIPT = (
    "import json,os,sys\n"
    "data=sys.stdin.buffer.read().decode('utf-8')\n"
    "out=json.dumps({'stdin':data,'argv':sys.argv[1:],'utf8':os.environ.get('PYTHONUTF8'),"
    "'key':'OPENAI_API_KEY' in os.environ},ensure_ascii=False)\n"
    "sys.stdout.buffer.write(out.encode('utf-8'))\n"
)


def test_subprocess_runner_pipes_utf8_stdin_and_sets_pythonutf8(tmp_path: Path) -> None:
    wrapper = make_cli(tmp_path / "bin", ECHO_SCRIPT)
    env = cli_env(CODEX_CLI_BIN=str(wrapper), OPENAI_API_KEY="secret")
    result = SubprocessCliRunner(env=env).invoke(
        CliProvider.CODEX, "m", "안녕 prompt", timeout_sec=30, work_dir=tmp_path
    )
    assert result.exit_code == 0
    payload = json.loads(result.raw_stdout)
    assert payload["stdin"] == "안녕 prompt" and payload["utf8"] == "1" and not payload["key"]
    assert result.output_sha256 == sha256_hex(result.raw_stdout)
    assert not result.quota_exhausted


def test_subprocess_runner_passes_claude_effort_and_disables_session_persistence(
    tmp_path: Path,
) -> None:
    wrapper = make_cli(tmp_path / "claude bin", ECHO_SCRIPT)
    runner = SubprocessCliRunner(env=cli_env(CLAUDE_CLI_BIN=str(wrapper)))
    result = runner.invoke(
        CliProvider.CLAUDE,
        "claude-opus-5-5",
        "prompt",
        timeout_sec=30,
        work_dir=tmp_path,
        effort="high",
    )
    assert result.exit_code == 0, result.raw_stderr
    payload = json.loads(result.raw_stdout)
    assert payload["argv"] == [
        "-p",
        "--model",
        "claude-opus-5-5",
        "--effort",
        "high",
        "--no-session-persistence",
    ]
    assert payload["stdin"] == "prompt"


def test_spaced_launcher_path_with_quoted_args_for_codex_and_agy(tmp_path: Path) -> None:
    wrapper = make_cli(tmp_path / "dir with space", ECHO_SCRIPT, "w3")
    runner = SubprocessCliRunner(env=cli_env(CODEX_CLI_BIN=str(wrapper), AGY_CLI_BIN=str(wrapper)))
    codex = runner.invoke(
        CliProvider.CODEX, "Opus 5.5", "p", timeout_sec=30, work_dir=tmp_path, effort="medium"
    )
    assert codex.exit_code == 0, codex.raw_stderr
    assert json.loads(codex.raw_stdout)["argv"] == [
        "exec",
        "--skip-git-repo-check",
        "--ephemeral",
        "--model",
        "Opus 5.5",
        "-c",
        'model_reasoning_effort="medium"',
        "-",
    ]
    agy = runner.invoke(CliProvider.AGY, "Gemini Neon", "p", timeout_sec=30, work_dir=tmp_path)
    assert agy.exit_code == 0, agy.raw_stderr
    agy_payload = json.loads(agy.raw_stdout)
    assert agy_payload["argv"] == [
        "--model",
        "Gemini Neon",
        "--effort",
        "medium",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
    ]
    assert json.loads(agy_payload["stdin"]) == {"event": "user", "message": {"content": "p"}}


AGY_STREAM_SCRIPT = (
    "import json,sys\n"
    "env=json.loads(sys.stdin.buffer.read().decode('utf-8'))\n"
    "prompt=env['message']['content']\n"
    "mode=sys.argv[sys.argv.index('--model')+1]\n"
    "def emit(o):\n"
    "    sys.stdout.buffer.write((json.dumps(o,ensure_ascii=False)+'\\n').encode('utf-8'))\n"
    "emit({'event':'progress','text':'thinking'})\n"
    "if mode=='ok':\n"
    "    body=json.dumps({'status':'OK','echo':prompt},ensure_ascii=False)\n"
    "    emit({'event':'result','result':{'status':'SUCCESS','response':'```json\\n'+body+'\\n```'}})\n"
    "else:\n"
    "    emit({'event':'result','result':{'status':'ERROR','response':'','error':'429 quota exceeded'}})\n"
)


def test_agy_stream_json_success_unwraps_response_and_hashes_original_prompt(
    tmp_path: Path,
) -> None:
    wrapper = make_cli(tmp_path / "bin", AGY_STREAM_SCRIPT, "agy")
    runner = SubprocessCliRunner(env=cli_env(AGY_CLI_BIN=str(wrapper)))
    prompt = "한글 프롬프트 ✓"
    result = runner.invoke(CliProvider.AGY, "ok", prompt, timeout_sec=30, work_dir=tmp_path)
    assert result.exit_code == 0, result.raw_stderr
    assert result.raw_stdout.lstrip().startswith("```json")
    assert '"event"' not in result.raw_stdout
    assert json.loads(extract_json_text(result.raw_stdout)) == {"status": "OK", "echo": prompt}
    assert result.output_sha256 == sha256_hex(result.raw_stdout)
    assert result.prompt_sha256 == sha256_hex(prompt)
    assert not result.quota_exhausted


def test_agy_stream_json_error_status_forces_nonzero_exit_and_quota(tmp_path: Path) -> None:
    wrapper = make_cli(tmp_path / "bin", AGY_STREAM_SCRIPT, "agy")
    runner = SubprocessCliRunner(env=cli_env(AGY_CLI_BIN=str(wrapper)))
    result = runner.invoke(CliProvider.AGY, "bad", "p", timeout_sec=30, work_dir=tmp_path)
    assert result.exit_code == 1
    assert "429 quota exceeded" in result.raw_stderr
    assert result.quota_exhausted is True


def test_unwrap_agy_stream_json_edge_cases() -> None:
    assert unwrap_agy_stream_json("plain text") == ("plain text", None)
    assert unwrap_agy_stream_json("") == ("", None)
    noisy = 'noise\n\n{"event":"result","result":"not-a-dict"}\n'
    assert unwrap_agy_stream_json(noisy) == (noisy, None)
    no_error = '{"event":"result","result":{"status":"CANCELLED","response":"part"}}'
    assert unwrap_agy_stream_json(no_error) == ("part", "AGY_STREAM_STATUS: CANCELLED")
    no_status = '{"event":"result","result":{"response":5}}'
    assert unwrap_agy_stream_json(no_status) == ("", "AGY_STREAM_STATUS: UNKNOWN")
    last_wins = (
        '{"event":"result","result":{"status":"ERROR","error":"x"}}\n'
        '{"event":"result","result":{"status":"SUCCESS","response":"final"}}\n'
    )
    assert unwrap_agy_stream_json(last_wins) == ("final", None)


def test_metacharacters_in_model_or_effort_are_rejected_before_spawn(tmp_path: Path) -> None:
    wrapper = make_cli(tmp_path / "bin", ECHO_SCRIPT)
    runner = SubprocessCliRunner(
        env=cli_env(CLAUDE_CLI_BIN=str(wrapper), CODEX_CLI_BIN=str(wrapper))
    )
    with pytest.raises(PolicyViolationError):
        runner.invoke(
            CliProvider.CLAUDE, "m&type>pwned.txt", "p", timeout_sec=10, work_dir=tmp_path
        )
    with pytest.raises(PolicyViolationError):
        runner.invoke(
            CliProvider.CODEX,
            "m",
            "p",
            timeout_sec=10,
            work_dir=tmp_path,
            effort="low&echo INJECTED",
        )
    for bad in ('a"b', "a'b", "a|b", "a%b", "a!b", "a^b", "a;b", "a`b", "a$b", "a\nb", "a\0b"):
        with pytest.raises(PolicyViolationError):
            runner.invoke(CliProvider.CLAUDE, bad, "p", timeout_sec=10, work_dir=tmp_path)
    assert not (tmp_path / "pwned.txt").exists() and not Path("pwned.txt").exists()


def test_timeout_kills_whole_process_tree(tmp_path: Path) -> None:
    survivor = tmp_path / "survived.txt"
    script = f"import time,sys\ntime.sleep(2.0)\nopen({str(survivor)!r},'w').write('alive')\n"
    wrapper = make_cli(tmp_path / "bin", script)
    runner = SubprocessCliRunner(env=cli_env(CLAUDE_CLI_BIN=str(wrapper)))
    started = time.monotonic()
    result = runner.invoke(CliProvider.CLAUDE, "m", "p", timeout_sec=0.5, work_dir=tmp_path)
    elapsed = time.monotonic() - started
    assert result.exit_code == 124 and "CLI_TIMEOUT" in result.raw_stderr
    assert elapsed < 1.8
    time.sleep(3.0)
    assert not survivor.exists()


def test_path_lookup_is_case_insensitive_for_plain_env_dict(tmp_path: Path) -> None:
    make_cli(tmp_path / "bin", ECHO_SCRIPT, "codex")
    runner = SubprocessCliRunner(env={"Path": str(tmp_path / "bin"), "PATHEXT": ".CMD;.EXE"})
    assert runner.resolve_binary(CliProvider.CODEX) is not None


def test_windows_claude_uses_highest_orca_version_unless_overridden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_adapters, "sys", SimpleNamespace(platform="win32"))
    runtimes = tmp_path / "orca" / "agent-runtimes" / "claude"
    for version in ("2.1.1000", "2.1.357", "tmp", "99.0.0-tmp"):
        launcher = runtimes / version / "claude.exe"
        launcher.parent.mkdir(parents=True)
        launcher.touch()
    (runtimes / "99.0.0").mkdir()
    env = {"Path": str(tmp_path / "empty"), "AppData": str(tmp_path)}
    runner = SubprocessCliRunner(env=env)
    assert runner.resolve_binary(CliProvider.CLAUDE) == str(runtimes / "2.1.1000" / "claude.exe")
    override = tmp_path / "custom-claude.exe"
    override.touch()
    env["Claude_Cli_Bin"] = str(override)
    assert runner.resolve_binary(CliProvider.CLAUDE) == str(override)


def test_windows_binary_lookup_ignores_ambient_paths_with_explicit_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_cli(tmp_path / "bin", ECHO_SCRIPT, "claude")
    launcher = tmp_path / "npm" / "claude.cmd"
    launcher.parent.mkdir()
    launcher.touch()
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(cli_adapters, "sys", SimpleNamespace(platform="win32"))
    for env in ({"PATH": str(tmp_path)}, {}):
        runner = SubprocessCliRunner(env=env)
        assert runner.resolve_binary(CliProvider.CLAUDE) is None
        result = runner.invoke(CliProvider.CLAUDE, "m", "p", timeout_sec=5, work_dir=tmp_path)
        assert result.exit_code == 127


@pytest.mark.parametrize(
    ("provider", "variable", "relative_path"),
    [
        (CliProvider.CLAUDE, "UserProfile", ".local/bin/claude.exe"),
        (CliProvider.CLAUDE, "AppData", "npm/claude.cmd"),
        (CliProvider.CLAUDE, "AppData", "npm/claude.ps1"),
        (CliProvider.AGY, "LocalAppData", "agy/bin/agy.exe"),
        (CliProvider.CODEX, "AppData", "npm/codex.cmd"),
        (CliProvider.CODEX, "AppData", "npm/codex.ps1"),
    ],
)
def test_windows_user_install_fallbacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: CliProvider,
    variable: str,
    relative_path: str,
) -> None:
    monkeypatch.setattr(cli_adapters, "sys", SimpleNamespace(platform="win32"))
    launcher = tmp_path / relative_path
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    runner = SubprocessCliRunner(env={"PATH": str(tmp_path / "empty"), variable: str(tmp_path)})
    assert runner.resolve_binary(provider) == str(launcher)


def test_extract_json_text_handles_multi_fence_and_scalars() -> None:
    mixed = 'Code:\n```python\n123\n```\nResult:\n```json\n{"status": "OK"}\n```'
    assert extract_json_text(mixed) == '{"status": "OK"}'
    assert extract_json_text("429") is None
    assert extract_json_text("```\n[1,2]\n```") is None


def test_extract_json_text_skips_deeply_nested_candidates() -> None:
    deep_array = "[" * 2000 + "]" * 2000
    deep_object = '{"a":' * 2000 + "{}" + "}" * 2000
    assert extract_json_text(deep_array) is None
    assert extract_json_text(deep_object) is None
    mixed = f'```json\n{deep_array}\n```\n```json\n{{"status": "OK"}}\n```'
    assert extract_json_text(mixed) == '{"status": "OK"}'
    patterns = list(cli_adapters.DEFAULT_QUOTA_PATTERNS)
    assert detect_quota_exhaustion(deep_array, "Error 429: rate limit", 0, patterns) is True
    assert detect_quota_exhaustion(deep_object, "", 0, patterns) is False


def test_exit_zero_deeply_nested_json_with_429_is_unparseable_not_quota(tmp_path: Path) -> None:
    patterns = list(cli_adapters.DEFAULT_QUOTA_PATTERNS)
    deep_429 = '{"a":' * 2000 + '{"code": 429}' + "}" * 2000
    deep_escaped = '{"a":' * 2000 + '{"msg": "escaped \\" } ] 429"}' + "}" * 2000
    fenced_deep_429 = f"```json\n{deep_429}\n```"
    fenced_deep_escaped = f"```json\n{deep_escaped}\n```"
    deep_array = "[" * 2000 + "]" * 2000

    # Exit-0 balanced too-deep JSON containing data value 429 is unparseable, not quota exhaustion.
    assert detect_quota_exhaustion(deep_429, "", 0, patterns) is False
    assert detect_quota_exhaustion(deep_escaped, "", 0, patterns) is False
    assert detect_quota_exhaustion(fenced_deep_429, "", 0, patterns) is False
    assert detect_quota_exhaustion(fenced_deep_escaped, "", 0, patterns) is False

    # Real quota messages outside a balanced deep JSON answer are still found.
    assert (
        detect_quota_exhaustion(
            f"Error 429: rate limit\n```json\n{deep_array}\n```", "", 0, patterns
        )
        is True
    )
    assert detect_quota_exhaustion(deep_429, "Error 429: rate limit", 0, patterns) is True
    assert detect_quota_exhaustion(deep_429, "", 1, patterns) is True

    # End-to-end through ModelGateway: unparseable repair -> TECHNICAL_FAILURE, no quota breaker.
    budget = MockBudget()
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=deep_429, code=0))
    result = gateway(tmp_path, runner, budget).execute_job(
        make_job(), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.TECHNICAL_FAILURE
    assert not budget.exhausted
    assert [c[0] for c in runner.calls] == [CliProvider.CLAUDE, CliProvider.CLAUDE]


@pytest.mark.parametrize(
    "stdout",
    [
        "[" * 2000 + "]" * 2000 + "\nError 429: rate limit",
        '{"a":' * 2000 + "{}" + "}" * 2000 + "\nError 429: rate limit",
        "Error 429: rate limit\n" + "[" * 2000 + "]" * 2000,
        "[" * 2000 + "\nError 429: rate limit",
        "[" * 2000 + "]" * 2000 + "\n```json\nError 429: rate limit\n```",
        "```json\n" + "[" * 2000 + "\nError 429: rate limit\n```",
        "```json\n" + '{"a":' * 2000 + "{}" + "}" * 2000 + "\nError 429: rate limit\n```",
        "```json\n" + "[" * 2000 + "]" * 2000 + "\n```\nError 429: rate limit",
    ],
    ids=[
        "after_unfenced_deep_array",
        "after_unfenced_deep_object",
        "before_unfenced_deep_array",
        "after_unterminated_deep_array",
        "fenced_quota_after_unfenced_deep_array",
        "inside_fence_after_unterminated_deep",
        "inside_fence_after_balanced_deep_object",
        "after_fenced_deep_array",
    ],
)
def test_exit_zero_quota_outside_deep_json_is_still_detected(tmp_path: Path, stdout: str) -> None:
    patterns = list(cli_adapters.DEFAULT_QUOTA_PATTERNS)
    assert detect_quota_exhaustion(stdout, "", 0, patterns) is True

    # End-to-end through ModelGateway: must trip the breaker and fall back to AGY.
    def script(provider: CliProvider, prompt: str) -> CliInvocationResult:
        if provider is CliProvider.CLAUDE:
            return reply(provider, prompt, stdout=stdout, code=0)
        return reply(provider, prompt, stdout=OK_BODY)

    budget = MockBudget()
    runner = FakeRunner(script)
    result = gateway(tmp_path, runner, budget).execute_job(
        make_job(), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.OK
    assert set(budget.exhausted) == {CliProvider.CLAUDE}
    assert [c[0] for c in runner.calls] == [CliProvider.CLAUDE, CliProvider.AGY]


def test_exit_zero_non_object_output_scans_stdout_for_quota() -> None:
    patterns = list(cli_adapters.DEFAULT_QUOTA_PATTERNS)
    assert detect_quota_exhaustion("429", "", 0, patterns)
    assert detect_quota_exhaustion(
        "Error: 429 Too Many Requests - rate limit exceeded", "", 0, patterns
    )
    assert not detect_quota_exhaustion('{"status": "OK"}', "429 rate limit", 0, patterns)


def test_gateway_uses_quota_patterns_from_routing_yaml(tmp_path: Path) -> None:
    custom = tmp_path / "routing.yaml"
    custom.write_text(
        ROUTING.read_text(encoding="utf-8").replace('  - "429"', '  - "frobnicated"'),
        encoding="utf-8",
    )

    def script(provider: CliProvider, prompt: str) -> CliInvocationResult:
        if provider is CliProvider.CLAUDE:
            return replace(
                reply(provider, prompt, stderr="account frobnicated", code=1),
                quota_exhausted=False,
            )
        return reply(provider, prompt, stdout=OK_BODY)

    budget = MockBudget()
    gw = ModelGateway(custom, FakeRunner(script), budget, None, transcript_dir=tmp_path / "tx")
    assert gw.execute_job(make_job(), "p", SCHEMA, work_dir=tmp_path).status is JobStatus.OK
    assert set(budget.exhausted) == {CliProvider.CLAUDE}


def test_strict_schema_accepts_spoofed_ids_that_are_stripped(tmp_path: Path) -> None:
    strict = {**SCHEMA, "additionalProperties": False}
    body = json.dumps({"status": "OK", "job_id": "evil", "prompt_sha256": "evil"})
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=body))
    result = gateway(tmp_path, runner, MockBudget()).execute_job(
        make_job(), "p", strict, work_dir=tmp_path
    )
    assert result.status is JobStatus.OK and len(runner.calls) == 1


def test_exclude_family_is_case_insensitive_and_transcript_has_adapter_version(
    tmp_path: Path,
) -> None:
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=OK_BODY))
    gw = gateway(tmp_path, runner, MockBudget())
    assert gw.select_route("REVIEWER", exclude_family="OpenAI")[0] is CliProvider.CLAUDE
    gw.execute_job(make_job(), "p", SCHEMA, work_dir=tmp_path)
    assert transcripts(tmp_path)[0]["adapter_version"] == "1"


def settle_rows(db: Path) -> list[tuple[str, str, str | None, int, float]]:
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(
            "SELECT reservation_id, status, cli_provider, calls, session_wall_sec "
            "FROM budget_reservations WHERE event_type = 'SETTLE' ORDER BY seq_id"
        ).fetchall()


def reserve_claude(manager: BudgetManager, request_id: str) -> str:
    return manager.reserve(
        BudgetRequest(
            request_id=request_id, cli_provider=CliProvider.CLAUDE, calls=1, session_wall_sec=60
        )
    ).reservation_id


def test_real_budget_quota_fallback_reserves_and_bills_fallback_provider(tmp_path: Path) -> None:
    db = tmp_path / "budget.sqlite"
    manager = BudgetManager(db, DEFAULTS)
    reservation_id = reserve_claude(manager, "r-fb")

    def script(provider: CliProvider, prompt: str) -> CliInvocationResult:
        if provider is CliProvider.CLAUDE:
            return reply(provider, prompt, stderr=QUOTA_STDERR, code=1)
        return reply(provider, prompt, stdout=OK_BODY)

    result = gateway(tmp_path, FakeRunner(script), manager).execute_job(
        make_job(reservation_id), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.OK
    rows = settle_rows(db)
    assert rows[0] == (reservation_id, "CANCELLED", None, 0, 0.0)
    (_, status, provider, calls, wall) = rows[1]
    assert (status, provider, calls, wall) == ("SETTLED", "agy", 1, 1.5)
    assert len(rows) == 2


def test_a_repair_reserves_its_time_after_the_first_call_gave_its_own_back(tmp_path: Path) -> None:
    db = tmp_path / "budget.sqlite"
    manager = BudgetManager(db, DEFAULTS)

    def reserve(name: str, seconds: float) -> str:
        request = BudgetRequest(
            request_id=name, cli_provider=CliProvider.CLAUDE, calls=1, session_wall_sec=seconds
        )
        return manager.reserve(request).reservation_id

    reserve("earlier", 13_000)  # of the 13,680 seconds a day allows
    outputs = iter(["{bad", OK_BODY])
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=next(outputs)))
    job = make_job(reserve("job", 600)).model_copy(
        update={"deadline": utc_iso(datetime.now(UTC) + timedelta(seconds=600))}
    )
    result = gateway(tmp_path, runner, manager).execute_job(job, "p", SCHEMA, work_dir=tmp_path)
    assert result.status is JobStatus.OK
    assert [row[1:] for row in settle_rows(db)] == [("SETTLED", "claude", 1, 1.5)] * 2


def test_a_returned_reservation_is_never_used_again(tmp_path: Path) -> None:
    """The first CLI comes back into the routes after the job had moved on from it."""
    db = tmp_path / "budget.sqlite"
    manager = BudgetManager(db, DEFAULTS)
    reservation = manager.reserve(
        BudgetRequest(request_id="r", cli_provider=CliProvider.AGY, calls=1, session_wall_sec=60)
    )

    def script(provider: CliProvider, prompt: str) -> CliInvocationResult:
        if provider is CliProvider.CLAUDE:
            return reply(provider, prompt, stderr=QUOTA_STDERR, code=1)
        return reply(provider, prompt, stdout=OK_BODY)

    subject = gateway(tmp_path, FakeRunner(script), manager)
    eligible = subject._eligible
    reads: list[int] = []

    def changing(*args: Any) -> Any:
        reads.append(1)
        routes = eligible(*args)  # claude, then agy
        return [r for r in routes if r.provider is CliProvider.AGY] if len(reads) == 1 else routes

    subject._eligible = changing  # type: ignore[method-assign]
    result = subject.execute_job(
        make_job(reservation.reservation_id), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.OK
    billed = [row[1:4] for row in settle_rows(db) if row[1] == "SETTLED"]
    assert billed == [("SETTLED", "agy", 1)]


def test_a_cooldown_after_the_reservation_bills_the_cli_that_ran(tmp_path: Path) -> None:
    db = tmp_path / "budget.sqlite"
    manager = BudgetManager(db, DEFAULTS)
    reservation_id = reserve_claude(manager, "r-late")
    until = utc_iso(datetime.now(UTC) + timedelta(hours=1))
    manager.mark_cli_quota_exhausted(CliProvider.CLAUDE, until)
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=OK_BODY))
    result = gateway(tmp_path, runner, manager).execute_job(
        make_job(reservation_id), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.OK
    assert [call[0] for call in runner.calls] == [CliProvider.AGY]
    assert [row[1:4] for row in settle_rows(db)] == [("CANCELLED", None, 0), ("SETTLED", "agy", 1)]


def test_a_settled_job_cannot_be_run_again(tmp_path: Path) -> None:
    manager = BudgetManager(tmp_path / "budget.sqlite", DEFAULTS)
    job = make_job(reserve_claude(manager, "r-once"))
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=OK_BODY))
    subject = gateway(tmp_path, runner, manager)
    assert subject.execute_job(job, "p", SCHEMA, work_dir=tmp_path).status is JobStatus.OK
    with pytest.raises(ValueError, match="already settled"):
        subject.execute_job(job, "p", SCHEMA, work_dir=tmp_path)
    assert len(runner.calls) == 1


@pytest.mark.parametrize("first", ["cooldown", "repair"])
def test_every_call_of_a_job_counts_against_its_campaign(tmp_path: Path, first: str) -> None:
    manager = BudgetManager(tmp_path / "budget.sqlite", DEFAULTS)
    manager.init_campaign_limits("C", {"calls": 2})

    def reserve(name: str, provider: CliProvider) -> str:
        request = BudgetRequest(
            request_id=name, cli_provider=provider, calls=1, session_wall_sec=60
        )
        return manager.reserve(request, campaign_id="C").reservation_id

    if first == "cooldown":  # Claude is reserved, then AGY has to take over
        job = make_job(reserve("job", CliProvider.CLAUDE))
        until = utc_iso(datetime.now(UTC) + timedelta(hours=1))
        manager.mark_cli_quota_exhausted(CliProvider.CLAUDE, until)
        manager.settle(
            manager.reserve(
                BudgetRequest(request_id="spent", cli_provider=CliProvider.AGY, calls=1),
                campaign_id="C",
            ).reservation_id,
            BudgetDelta(cli_provider=CliProvider.AGY, calls=1),
        )
        allowed = 0
    else:
        job = make_job(reserve("job", CliProvider.CLAUDE))
        allowed = 1
    runner = FakeRunner(lambda p, t: reply(p, t, stdout="{bad"))
    with pytest.raises(BudgetExceededError, match="would exceed the limit for calls"):
        gateway(tmp_path, runner, manager).execute_job(job, "p", SCHEMA, work_dir=tmp_path)
    assert len(runner.calls) == allowed
    billed = [row[1:4] for row in settle_rows(tmp_path / "budget.sqlite") if row[3]]
    assert billed == [("SETTLED", "agy" if first == "cooldown" else "claude", 1)]


def test_the_unfinished_text_of_a_model_is_no_quota_message(tmp_path: Path) -> None:
    text = "the exchange has a rate limit"
    runner = FakeRunner(
        lambda p, t: reply(p, t, stdout=text, stderr="CLI_TIMEOUT: exceeded 5s", code=124)
    )
    budget = MockBudget()
    result = gateway(tmp_path, runner, budget).execute_job(
        make_job(), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.TECHNICAL_FAILURE and not budget.exhausted
    assert detect_quota_exhaustion("", "429 rate limit\nCLI_TIMEOUT: x", 124, ["rate limit"])


def test_real_budget_schema_repair_bills_two_calls(tmp_path: Path) -> None:
    db = tmp_path / "budget.sqlite"
    manager = BudgetManager(db, DEFAULTS)
    reservation_id = reserve_claude(manager, "r-rep")
    outputs = iter(["{bad", OK_BODY])
    runner = FakeRunner(lambda p, t: reply(p, t, stdout=next(outputs)))
    result = gateway(tmp_path, runner, manager).execute_job(
        make_job(reservation_id), "p", SCHEMA, work_dir=tmp_path
    )
    assert result.status is JobStatus.OK
    rows = settle_rows(db)
    assert [(r[1], r[2], r[3], r[4]) for r in rows] == [
        ("SETTLED", "claude", 1, 1.5),
        ("SETTLED", "claude", 1, 1.5),
    ]
    assert rows[0][0] == reservation_id


def test_real_budget_exhaustion_after_first_attempt_keeps_consumed_call(tmp_path: Path) -> None:
    db = tmp_path / "budget.sqlite"
    manager = BudgetManager(db, DEFAULTS)
    reservation_id = reserve_claude(manager, "r-ex")
    claude_outputs = iter([reply(CliProvider.CLAUDE, "p", stdout="{bad")])

    def script(provider: CliProvider, prompt: str) -> CliInvocationResult:
        if provider is CliProvider.CLAUDE:
            first = next(claude_outputs, None)
            if first is not None:
                return first
        return reply(provider, prompt, stderr=QUOTA_STDERR, code=1)

    with pytest.raises(CliQuotaExhaustedError):
        gateway(tmp_path, FakeRunner(script), manager).execute_job(
            make_job(reservation_id), "p", SCHEMA, work_dir=tmp_path
        )
    rows = settle_rows(db)
    assert rows[0] == (reservation_id, "SETTLED", "claude", 1, 1.5)
    assert [r[1] for r in rows[1:]] == ["CANCELLED"] * (len(rows) - 1)
    assert len(rows) == 3
    assert manager.all_clis_exhausted() or not manager.is_cli_available(CliProvider.CLAUDE)


def test_incremental_reserve_over_budget_fails_closed_and_settles_first(tmp_path: Path) -> None:
    class Budget(MockBudget):
        def __init__(self) -> None:
            super().__init__()
            self.settled: list[tuple[str, int, str]] = []

        def reserve(self, req: BudgetRequest) -> Any:
            raise BudgetExceededError("MODEL_CLI would exceed the limit for calls")

        def settle(self, reservation_id: str, actual: BudgetDelta, status: str) -> None:
            self.settled.append((reservation_id, actual.calls, status))

    budget = Budget()
    runner = FakeRunner(lambda p, t: reply(p, t, stdout="{bad"))
    with pytest.raises(BudgetExceededError):
        gateway(tmp_path, runner, budget).execute_job(make_job(), "p", SCHEMA, work_dir=tmp_path)
    assert len(runner.calls) == 1
    # The first call was complete and is billed before the next reservation is refused.
    assert budget.settled == [("res-1", 1, "SETTLED")]


def test_quota_detection_never_flags_healthy_json() -> None:
    patterns = list(cli_adapters.DEFAULT_QUOTA_PATTERNS)
    healthy = json.dumps({"status": "OK", "artifact": "mentions rate limit and 429"})
    assert not detect_quota_exhaustion(healthy, "", 0, patterns)
    assert not detect_quota_exhaustion("```json\n" + healthy + "\n```", "", 0, patterns)
    assert detect_quota_exhaustion("", "Usage Limit reached", 1, patterns)
    assert detect_quota_exhaustion("not json", "Too Many Requests", 0, patterns)
    assert not detect_quota_exhaustion("", "pid 14290 failed", 1, patterns)


def _agy_script(lines_expr: str, exit_code: int = 0, sleep: float = 0.0) -> str:
    return (
        "import sys,time\n"
        "sys.stdin.buffer.read()\n"
        f"for ln in {lines_expr}:\n"
        "    sys.stdout.buffer.write(ln.encode('utf-8','surrogatepass')+b'\\n')\n"
        "    sys.stdout.buffer.flush()\n"
        f"time.sleep({sleep})\n"
        f"sys.exit({exit_code})\n"
    )


def _result_line(status: object, response: object = "", **extra: object) -> str:
    return json.dumps(
        {"event": "result", "result": {"status": status, "response": response, **extra}},
        ensure_ascii=False,
    )


def _agy_runner(tmp_path: Path, lines: list[str], **kw: Any) -> SubprocessCliRunner:
    script = _agy_script(repr(lines), **kw)
    wrapper = make_cli(tmp_path / "bin", script, "agy")
    return SubprocessCliRunner(env=cli_env(AGY_CLI_BIN=str(wrapper)))


def test_unwrap_agy_literal_unicode_separators_do_not_split_records() -> None:
    sep = "\u0085\u2028\u2029"
    stream = (
        _result_line("ERROR", error="early") + "\n" + _result_line("SUCCESS", f"a{sep}b") + "\r\n"
    )
    assert unwrap_agy_stream_json(stream) == (f"a{sep}b", None)
    err = _result_line("ERROR", "", error=f"429 quota exceeded{sep}x")
    assert unwrap_agy_stream_json(err) == ("", f"429 quota exceeded{sep}x")


def test_agy_invoke_error_with_separators_forces_quota(tmp_path: Path) -> None:
    line = _result_line("ERROR", "", error="429 quota exceeded\u2028tail")
    result = _agy_runner(tmp_path, [line]).invoke(
        CliProvider.AGY, "m", "p", timeout_sec=30, work_dir=tmp_path
    )
    assert result.exit_code == 1 and result.quota_exhausted is True


@pytest.mark.parametrize(
    "bad", ["[" * 2000 + "]" * 2000, "[" * 2000, "9" * 4301], ids=["closed", "truncated", "bigint"]
)
def test_agy_pathological_lines_are_skipped(tmp_path: Path, bad: str) -> None:
    good = _result_line("SUCCESS", "ok")
    assert unwrap_agy_stream_json(bad + "\n" + good) == ("ok", None)
    result = _agy_runner(tmp_path, [bad, good]).invoke(
        CliProvider.AGY, "m", "p", timeout_sec=60, work_dir=tmp_path
    )
    assert result.exit_code == 0 and result.raw_stdout == "ok"


def test_gemini_executable_keeps_plain_stdin_and_no_unwrap(tmp_path: Path) -> None:
    wrapper = make_cli(tmp_path / "bin", ECHO_SCRIPT, "gemini")
    runner = SubprocessCliRunner(env=cli_env(AGY_CLI_BIN=str(wrapper)))
    result = runner.invoke(CliProvider.AGY, "m", "한글 p", timeout_sec=30, work_dir=tmp_path)
    assert result.exit_code == 0, result.raw_stderr
    payload = json.loads(result.raw_stdout)
    assert payload["argv"] == ["--model", "m", "-p", "Follow the instructions provided on stdin."]
    assert payload["stdin"] == "한글 p"


def test_agy_escaped_lone_surrogate_is_hash_safe(tmp_path: Path) -> None:
    line = '{"event":"result","result":{"status":"SUCCESS","response":"a\\ud800b"}}'
    out, err = unwrap_agy_stream_json(line)
    assert err is None
    sha256_hex(out)
    result = _agy_runner(tmp_path, [line]).invoke(
        CliProvider.AGY, "m", "p", timeout_sec=30, work_dir=tmp_path
    )
    assert result.exit_code == 0
    assert result.output_sha256 == sha256_hex(result.raw_stdout)


def test_agy_non_string_error_preserved_and_quota(tmp_path: Path) -> None:
    line = _result_line("ERROR", "", error={"message": "429 quota exceeded"})
    _out, err = unwrap_agy_stream_json(line)
    assert (
        err is not None
        and "429 quota exceeded" in err
        and err.startswith("AGY_STREAM_STATUS: ERROR: ")
    )
    result = _agy_runner(tmp_path, [line]).invoke(
        CliProvider.AGY, "m", "p", timeout_sec=30, work_dir=tmp_path
    )
    assert result.exit_code == 1
    assert "429 quota exceeded" in result.raw_stderr
    assert result.quota_exhausted is True


def test_agy_timeout_preserves_partial_stream_without_unwrap(tmp_path: Path) -> None:
    partial = _result_line("SUCCESS", "should-not-unwrap")
    runner = _agy_runner(tmp_path, [partial], sleep=30.0)
    result = runner.invoke(CliProvider.AGY, "m", "p", timeout_sec=3, work_dir=tmp_path)
    assert result.exit_code == 124
    assert '"event"' in result.raw_stdout and "CLI_TIMEOUT" in result.raw_stderr


def test_agy_preexisting_exit_code_and_stderr_preserved(tmp_path: Path) -> None:
    line = _result_line("ERROR", "", error="boom")
    script = (
        "import sys\nsys.stdin.buffer.read()\n"
        f"print({line!r})\nsys.stderr.write('prior')\nsys.exit(7)\n"
    )
    wrapper = make_cli(tmp_path / "bin", script, "agy")
    runner = SubprocessCliRunner(env=cli_env(AGY_CLI_BIN=str(wrapper)))
    result = runner.invoke(CliProvider.AGY, "m", "p", timeout_sec=30, work_dir=tmp_path)
    assert result.exit_code == 7
    assert result.raw_stderr == "prior\nboom"


def test_unwrap_agy_non_dict_lines_and_odd_status_types() -> None:
    junk = '[]\n123\nnull\n"str"\n'
    assert unwrap_agy_stream_json(junk + _result_line("SUCCESS", "ok")) == ("ok", None)
    assert unwrap_agy_stream_json(_result_line(9)) == ("", "AGY_STREAM_STATUS: 9")
    assert unwrap_agy_stream_json(_result_line(False)) == ("", "AGY_STREAM_STATUS: UNKNOWN")
    assert unwrap_agy_stream_json(_result_line(None)) == ("", "AGY_STREAM_STATUS: UNKNOWN")
    assert unwrap_agy_stream_json(_result_line("", 5)) == ("", "AGY_STREAM_STATUS: UNKNOWN")


def test_agy_metacharacters_rejected(tmp_path: Path) -> None:
    runner = _agy_runner(tmp_path, [])
    with pytest.raises(PolicyViolationError):
        runner.invoke(CliProvider.AGY, "m&x", "p", timeout_sec=5, work_dir=tmp_path)
    with pytest.raises(PolicyViolationError):
        runner.invoke(CliProvider.AGY, "m", "p", timeout_sec=5, work_dir=tmp_path, effort="a|b")


@pytest.mark.parametrize("late", [True, False], ids=["late_message", "early_message"])
def test_agy_structured_error_quota_independent_of_field_order(tmp_path: Path, late: bool) -> None:
    pad = "x" * 600
    error = (
        {"metadata": pad, "message": "429 quota exceeded"}
        if late
        else {"message": "429 quota exceeded", "metadata": pad}
    )
    line = _result_line("ERROR", "", error=error)
    result = _agy_runner(tmp_path, [line]).invoke(
        CliProvider.AGY, "m", "p", timeout_sec=30, work_dir=tmp_path
    )
    assert result.exit_code == 1
    assert result.quota_exhausted is True
    assert len(result.raw_stderr) <= 600


def _padded_error(word: str, start: int) -> dict[str, str]:
    head = '{"m": "'
    error = {"m": " " * (start - len(head)) + word}
    detail = json.dumps(error, ensure_ascii=False)
    assert detail.index(word.strip()) == start
    return error


class _AgyOnlyRunner:
    def __init__(self, real: SubprocessCliRunner) -> None:
        self.real = real
        self.calls: list[CliProvider] = []
        self.last: CliInvocationResult | None = None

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
        self.calls.append(provider)
        assert provider is CliProvider.AGY, "unexpected fallback call"
        self.last = self.real.invoke(
            provider,
            model_name,
            prompt_text,
            timeout_sec=timeout_sec,
            work_dir=work_dir,
            effort=effort,
        )
        return self.last


def test_agy_truncated_split_429_token_does_not_trigger_gateway_cooldown(tmp_path: Path) -> None:
    error = _padded_error("4290", 497)
    line = _result_line("ERROR", "", error=error)
    runner = _AgyOnlyRunner(_agy_runner(tmp_path, [line]))
    budget = MockBudget()
    result = gateway(tmp_path, runner, budget).execute_job(
        make_job(role="RESEARCHER"),
        "p",
        SCHEMA,
        work_dir=tmp_path,  # type: ignore[arg-type]
    )
    res = runner.last
    assert res is not None
    assert res.exit_code == 1 and res.quota_exhausted is False
    assert not detect_quota_exhaustion(
        "", res.raw_stderr, res.exit_code, cli_adapters.DEFAULT_QUOTA_PATTERNS
    )
    assert result.status is JobStatus.TECHNICAL_FAILURE
    assert not budget.exhausted
    assert runner.calls == [CliProvider.AGY]


def test_agy_bare_long_integer_error_truncates_cleanly(tmp_path: Path) -> None:
    line = _result_line("ERROR", "", error=int("4290" + "0" * 600))
    assert unwrap_agy_stream_json(line) == ("", "AGY_STREAM_STATUS: ERROR")
    result = _agy_runner(tmp_path, [line]).invoke(
        CliProvider.AGY, "m", "p", timeout_sec=30, work_dir=tmp_path
    )
    assert result.exit_code == 1 and result.quota_exhausted is False
    assert result.raw_stderr == "AGY_STREAM_STATUS: ERROR"


def test_agy_truncated_split_rate_limit_word_is_not_quota(tmp_path: Path) -> None:
    line = _result_line("ERROR", "", error=_padded_error("rate limited", 490))
    result = _agy_runner(tmp_path, [line]).invoke(
        CliProvider.AGY, "m", "p", timeout_sec=30, work_dir=tmp_path
    )
    assert result.exit_code == 1 and result.quota_exhausted is False
    assert not detect_quota_exhaustion(
        "", result.raw_stderr, result.exit_code, cli_adapters.DEFAULT_QUOTA_PATTERNS
    )
