"""Subscription CLI adapters (agy / claude / codex). No paid HTTP SDK is ever used."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Protocol

from core.contracts import CliProvider
from core.exceptions import PolicyViolationError

__all__ = [
    "CLI_TIMEOUT",
    "DEFAULT_QUOTA_PATTERNS",
    "CliInvocationResult",
    "CliRunner",
    "SubprocessCliRunner",
    "build_command",
    "detect_quota_exhaustion",
    "extract_json_text",
    "sha256_hex",
    "unwrap_agy_stream_json",
    "validate_cli_value",
]

DEFAULT_QUOTA_PATTERNS: tuple[str, ...] = (
    "rate limit",
    "quota exceeded",
    "usage limit",
    "too many requests",
    "429",
)

_ENV_BIN = {
    CliProvider.CLAUDE: "CLAUDE_CLI_BIN",
    CliProvider.CODEX: "CODEX_CLI_BIN",
    CliProvider.AGY: "AGY_CLI_BIN",
}
_DEFAULT_BINARIES: dict[CliProvider, tuple[str, ...]] = {
    CliProvider.CLAUDE: ("claude",),
    CliProvider.CODEX: ("codex",),
    CliProvider.AGY: ("agy", "gemini"),
}
_WINDOWS_USER_BINARIES = {
    CliProvider.CLAUDE: (
        ("USERPROFILE", ".local/bin/claude.exe"),
        ("APPDATA", "npm/claude.cmd"),
        ("APPDATA", "npm/claude.ps1"),
    ),
    CliProvider.CODEX: (
        ("APPDATA", "npm/codex.cmd"),
        ("APPDATA", "npm/codex.ps1"),
    ),
    CliProvider.AGY: (("LOCALAPPDATA", "agy/bin/agy.exe"),),
}
# Paid API keys are removed so a CLI can never silently fall back to metered billing.
_PAID_KEY_VARS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
)
_FENCE = re.compile(
    r"^[ \t]*```[ \t]*[A-Za-z0-9_+-]*[ \t]*\r?\n(.*?)\r?\n[ \t]*```[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/+@-]*$")
_CMD_UNSAFE = re.compile(r"[&|<>^%!\r\n\x00]")
TIMEOUT_EXIT_CODE = 124
CLI_TIMEOUT = "CLI_TIMEOUT"  # what stderr of a CLI killed at its limit says
BINARY_NOT_FOUND_EXIT_CODE = 127


def sha256_hex(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CliInvocationResult:
    cli_provider: CliProvider
    model_name: str
    raw_stdout: str
    raw_stderr: str
    exit_code: int
    wall_time_sec: float
    prompt_sha256: str
    output_sha256: str
    quota_exhausted: bool


class CliRunner(Protocol):
    def invoke(
        self,
        provider: CliProvider,
        model_name: str,
        prompt_text: str,
        *,
        timeout_sec: float,
        work_dir: Path,
        effort: str = "medium",
    ) -> CliInvocationResult: ...


def _balanced_json_end(text: str, start: int = 0) -> int | None:
    """Return index past the first balanced JSON object/array at ``start``, or None."""
    n = len(text)
    i = start
    while i < n and text[i].isspace():
        i += 1
    if i >= n or text[i] not in "{[":
        return None
    stack: list[str] = []
    in_string = False
    escaped = False
    for idx in range(i, n):
        ch = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in "}]":
            if not stack or stack[-1] != ch:
                return None
            stack.pop()
            if not stack:
                return idx + 1
    return None


def _extract_json_or_residual(stdout: str) -> tuple[str | None, str]:
    """Return ``(json_text, scannable_stdout)`` omitting only balanced too-deep JSON payloads."""
    stripped = stdout.strip()
    deep_spans: list[tuple[int, int]] = []
    fence_start = 0
    if stripped:
        try:
            parsed = json.loads(stripped)
        except RecursionError:
            end = _balanced_json_end(stdout)
            if end is not None:
                deep_spans.append((0, end))
                fence_start = end
        except ValueError:
            pass
        else:
            if isinstance(parsed, dict):
                return stripped, ""
    for match in _FENCE.finditer(stdout, fence_start):
        body = match.group(1)
        candidate = body.strip()
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except RecursionError:
            rel_end = _balanced_json_end(body)
            if rel_end is not None:
                body_start = match.start(1)
                deep_spans.append((body_start, body_start + rel_end))
            continue
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return candidate, ""
    if not deep_spans:
        return None, stdout
    parts: list[str] = []
    cursor = 0
    for start, end in deep_spans:
        parts.append(stdout[cursor:start])
        cursor = end
    parts.append(stdout[cursor:])
    return None, "\n".join(parts)


def extract_json_text(stdout: str) -> str | None:
    """Return the JSON *object* text in stdout (plain or fenced), or None if there is none."""
    text, _ = _extract_json_or_residual(stdout)
    return text


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    # Alphanumeric boundaries keep "429" from matching inside "14290" or a hash.
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(pattern)}(?![A-Za-z0-9])", re.IGNORECASE)


def detect_quota_exhaustion(
    stdout: str, stderr: str, exit_code: int, patterns: Sequence[str]
) -> bool:
    """Detect quota errors without flagging a healthy structured JSON answer."""
    if exit_code == 0:
        extracted, residual_stdout = _extract_json_or_residual(stdout)
        if extracted is not None:
            return False
        haystack = f"{stderr}\n{residual_stdout}"
    elif exit_code == TIMEOUT_EXIT_CODE:
        haystack = stderr  # stdout is the unfinished text of the model, which may name anything
    else:
        haystack = f"{stderr}\n{stdout}"
    return any(_pattern_regex(pattern).search(haystack) for pattern in patterns)


def validate_cli_value(label: str, value: str) -> str:
    """Reject model/effort strings that could be interpreted by cmd.exe or a shell."""
    if not _SAFE_VALUE.fullmatch(value):
        raise PolicyViolationError(f"unsafe {label} for CLI invocation: {value!r}")
    return value


def build_command(
    binary: str, args: Sequence[str], platform: str = sys.platform
) -> list[str] | str:
    """Wrap Windows script launchers so CreateProcess never hits WinError 193.

    .cmd/.bat launchers return one literal command-line string for
    ``cmd /d /s /c "<line>"``: /s strips exactly the outer quotes, so a spaced binary path
    and quoted arguments survive. Every metacharacter is rejected beforehand.
    """
    suffix = Path(binary).suffix.lower()
    if platform == "win32":
        if suffix in {".cmd", ".bat"}:
            pieces = [binary, *args]
            if any(_CMD_UNSAFE.search(piece) for piece in pieces) or '"' in binary:
                raise PolicyViolationError("cmd.exe metacharacter in launcher command line")
            line = " ".join([f'"{binary}"', *(subprocess.list2cmdline([a]) for a in args)])
            return f'cmd /d /s /c "{line}"'
        if suffix == ".ps1":
            return [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                binary,
                *args,
            ]
    return [binary, *args]


def _uses_agy_stream_json(provider: CliProvider, binary: str) -> bool:
    return provider is CliProvider.AGY and Path(binary).stem.lower() != "gemini"


def _cli_args(
    provider: CliProvider, model_name: str, effort: str, *, agy_stream: bool = True
) -> list[str]:
    # Prompt text always travels on stdin, never in argv (no shell interpolation).
    if provider is CliProvider.CLAUDE:
        return ["-p", "--model", model_name, "--effort", effort, "--no-session-persistence"]
    if provider is CliProvider.CODEX:
        return [
            "exec",
            "--skip-git-repo-check",
            "--ephemeral",
            "--model",
            model_name,
            "-c",
            f'model_reasoning_effort="{effort}"',
            "-",
        ]
    if provider is CliProvider.AGY and not agy_stream:
        return ["--model", model_name, "-p", "Follow the instructions provided on stdin."]
    return [
        "--model",
        model_name,
        "--effort",
        effort,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
    ]


def _stdin_payload(provider: CliProvider, prompt_text: str, *, agy_stream: bool = True) -> bytes:
    if provider is CliProvider.AGY and agy_stream:
        envelope = {"event": "user", "message": {"content": prompt_text}}
        return (json.dumps(envelope, ensure_ascii=False) + "\n").encode("utf-8")
    return prompt_text.encode("utf-8")


def _utf8_safe(text: str) -> str:
    return text.encode("utf-8", errors="replace").decode("utf-8")


_MAX_STREAM_ERROR_DETAIL = 500


def _is_ascii_alnum(ch: str) -> bool:
    return ("0" <= ch <= "9") or ("A" <= ch <= "Z") or ("a" <= ch <= "z")


def _truncate_diagnostic(text: str, limit: int = _MAX_STREAM_ERROR_DETAIL) -> str:
    """Truncate to at most ``limit`` chars without inventing a word boundary.

    Because ``_pattern_regex`` checks ASCII ``[A-Za-z0-9]`` boundaries, stopping
    only at a position where ``text[cut]`` is not ASCII alphanumeric guarantees
    ``text[:cut]`` can never match a quota pattern that ``text`` did not match.
    """
    if len(text) <= limit:
        return text
    cut = limit
    while cut > 0 and _is_ascii_alnum(text[cut]):
        cut -= 1
    return text[:cut]


def _status_label(status: object) -> str:
    if isinstance(status, str) and status.strip():
        return status
    if isinstance(status, (int, float)) and not isinstance(status, bool):
        return str(status)
    return "UNKNOWN"


def unwrap_agy_stream_json(stdout: str) -> tuple[str, str | None]:
    """Extract the final ``result`` event from agy stream-json NDJSON output."""
    response, bounded, _full = _unwrap_agy_stream_json_parts(stdout)
    return response, bounded


def _unwrap_agy_stream_json_parts(stdout: str) -> tuple[str, str | None, str | None]:
    """Return ``(response, bounded_error, full_error)``; full is un-sliced for quota checks."""
    final: dict[str, object] | None = None
    for raw_line in stdout.split("\n"):
        line = raw_line.rstrip("\r")
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if (
            isinstance(obj, dict)
            and obj.get("event") == "result"
            and isinstance(obj.get("result"), dict)
        ):
            final = obj
    if final is None:
        return stdout, None, None
    res = final["result"]
    assert isinstance(res, dict)
    status = res.get("status")
    raw_response = res.get("response")
    response = _utf8_safe(raw_response) if isinstance(raw_response, str) else ""
    if status == "SUCCESS":
        return response, None, None
    raw_err = res.get("error")
    label = _status_label(status)
    if isinstance(raw_err, str) and raw_err.strip():
        text = _utf8_safe(raw_err)
        return response, text, text
    if raw_err is None or isinstance(raw_err, str):
        text = f"AGY_STREAM_STATUS: {label}"
        return response, text, text
    try:
        detail = json.dumps(raw_err, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        detail = str(raw_err)
    head = f"AGY_STREAM_STATUS: {label}"
    bounded = _truncate_diagnostic(detail)
    bounded_text = f"{head}: {bounded}" if bounded else head
    return response, _utf8_safe(bounded_text), _utf8_safe(f"{head}: {detail}")


def _env_get(env: Mapping[str, str], key: str) -> str | None:
    if key in env:
        return env[key]
    lowered = key.lower()
    return next((value for name, value in env.items() if name.lower() == lowered), None)


def _latest_orca_claude(appdata: Path) -> str | None:
    runtimes = appdata / "orca" / "agent-runtimes" / "claude"
    versions: dict[tuple[int, ...], Path] = {}
    for candidate in runtimes.glob("*/claude.exe"):
        version = candidate.parent.name
        if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) and candidate.is_file():
            versions[tuple(int(part) for part in version.split("."))] = candidate
    return str(versions[max(versions)]) if versions else None


def _resolve_windows_user_binary(provider: CliProvider, env: Mapping[str, str]) -> str | None:
    for variable, relative_path in _WINDOWS_USER_BINARIES[provider]:
        root = _env_get(env, variable)
        if root:
            candidate = Path(root) / relative_path
            if candidate.is_file():
                return str(candidate)
    if provider is CliProvider.CLAUDE:
        appdata = _env_get(env, "APPDATA")
        if appdata:
            return _latest_orca_claude(Path(appdata))
    return None


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.kill()


def _decode(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    return data.decode("utf-8", errors="replace")


class SubprocessCliRunner:
    """Run codex / claude / gemini(agy) as subscription CLIs via subprocess (shell=False)."""

    def __init__(
        self,
        quota_patterns: Sequence[str] = DEFAULT_QUOTA_PATTERNS,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._patterns = tuple(quota_patterns)
        self._env = env

    def resolve_binary(self, provider: CliProvider) -> str | None:
        env = os.environ if self._env is None else self._env
        search_path = _env_get(env, "PATH")
        if search_path is None and self._env is not None:
            search_path = ""
        override = _env_get(env, _ENV_BIN[provider])
        if override:
            if Path(override).is_file():
                return override
            return shutil.which(override, path=search_path)
        for name in _DEFAULT_BINARIES[provider]:
            found = shutil.which(name, path=search_path)
            if found:
                return found
        if sys.platform == "win32":
            return _resolve_windows_user_binary(provider, env)
        return None

    def _child_env(self) -> dict[str, str]:
        base = dict(os.environ if self._env is None else self._env)
        for name in _PAID_KEY_VARS:
            base.pop(name, None)
        base["PYTHONUTF8"] = "1"
        return base

    def _result(
        self,
        provider: CliProvider,
        model_name: str,
        stdout: str,
        stderr: str,
        exit_code: int,
        wall: float,
        prompt_sha: str,
        *,
        quota_stderr: str | None = None,
    ) -> CliInvocationResult:
        return CliInvocationResult(
            cli_provider=provider,
            model_name=model_name,
            raw_stdout=stdout,
            raw_stderr=stderr,
            exit_code=exit_code,
            wall_time_sec=wall,
            prompt_sha256=prompt_sha,
            output_sha256=sha256_hex(stdout),
            quota_exhausted=detect_quota_exhaustion(
                stdout, stderr if quota_stderr is None else quota_stderr, exit_code, self._patterns
            ),
        )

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
        provider = CliProvider(provider)
        validate_cli_value("model_name", model_name)
        validate_cli_value("effort", effort)
        prompt_sha = sha256_hex(prompt_text)
        binary = self.resolve_binary(provider)
        if binary is None:
            names = ", ".join((_ENV_BIN[provider], *_DEFAULT_BINARIES[provider]))
            return CliInvocationResult(
                cli_provider=provider,
                model_name=model_name,
                raw_stdout="",
                raw_stderr=f"CLI_BINARY_NOT_FOUND: no executable for {provider.value} ({names})",
                exit_code=BINARY_NOT_FOUND_EXIT_CODE,
                wall_time_sec=0.0,
                prompt_sha256=prompt_sha,
                output_sha256=sha256_hex(""),
                quota_exhausted=False,
            )
        agy_stream = _uses_agy_stream_json(provider, binary)
        command = build_command(
            binary, _cli_args(provider, model_name, effort, agy_stream=agy_stream)
        )
        started = time.monotonic()
        stdout: str
        stderr: str
        try:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=work_dir,
                env=self._child_env(),
                shell=False,
                start_new_session=sys.platform != "win32",
            )
        except OSError as exc:
            stdout, stderr, code = "", f"CLI_LAUNCH_FAILED: {exc}", BINARY_NOT_FOUND_EXIT_CODE
            wall = time.monotonic() - started
            return self._result(provider, model_name, stdout, stderr, code, wall, prompt_sha)
        quota_stderr: str | None = None
        try:
            out, err = proc.communicate(
                _stdin_payload(provider, prompt_text, agy_stream=agy_stream), timeout=timeout_sec
            )
            stdout, stderr, code = _decode(out), _decode(err), proc.returncode
            if agy_stream:
                stdout, bounded_error, full_error = _unwrap_agy_stream_json_parts(stdout)
                if bounded_error is not None:
                    quota_stderr = (
                        f"{stderr}\n{full_error}".strip()
                        if stderr
                        else (full_error or bounded_error)
                    )
                    stderr = f"{stderr}\n{bounded_error}".strip() if stderr else bounded_error
                    if code == 0:
                        code = 1
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
            stdout = _decode(out)
            stderr = _decode(err) + f"\n{CLI_TIMEOUT}: exceeded {timeout_sec}s"
            code = TIMEOUT_EXIT_CODE
        wall = time.monotonic() - started
        return self._result(
            provider, model_name, stdout, stderr, code, wall, prompt_sha, quota_stderr=quota_stderr
        )
