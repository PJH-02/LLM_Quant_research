---
task_id: T0_07
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 3
major_count: 3
---

# Cross-Family Adversarial Code Review: T0_07 (Attempt 1)

- **Audited Commit**: `1eaf50842b0640e52bf6ae75e86a41e3cf8922e7` (`PJH/t0-07-model-gateway`)
- **Implementer**: `claude / claude-sonnet-5-5` (`family: anthropic`)
- **Reviewer**: `antigravity / gemini-4-neon` (`effort: high`, `family: google`)
- **Owned Paths Verified**: `core/cli_adapters.py`, `core/model_gateway.py`, `policies/model_routing.yaml`, `tests/unit/test_model_gateway.py` (exact 4-file diff against `main`; zero paid HTTP SDKs, zero `opencode`, zero USD fields).

## Findings

### BLOCKER-1: Acceptance gate & unit test failure on Windows 11 UTF-8 console
- **Location**: `tests/unit/test_model_gateway.py:325-343`
- **Reproduced Evidence**:
  - `uv run pytest tests/unit/test_model_gateway.py -q` exits `1` (`1 failed, 13 passed`).
  - `uv run python tools/dev_gate.py --task T0_07` exits `1` (`[FAIL] 7. acceptance / invariant tests`).
  - Failure: `test_subprocess_runner_pipes_utf8_stdin_and_sets_pythonutf8` fails with `exit_code=1`, `raw_stderr="The system cannot find the path specified.\r\n"`.
- **Root Cause**: Line 328 writes `fake_cli.cmd` with `encoding="mbcs"` (CP949 on Korean Windows, which also violates `AGENTS.md §5.2` UTF-8 I/O rule), embedding the non-ASCII path `C:/Users/박제형/...`. In a Windows 11 UTF-8 console (`GetConsoleCP() == 65001`, `GetACP() == 949`), `cmd.exe` interprets `.cmd` files using the console codepage (`65001`), corrupting CP949-encoded Korean characters in `sys.executable` and `script`.
- **Required Fix**: Write the test wrapper in UTF-8 without codepage-fragile embedded non-ASCII path literals (e.g., use `%~dp0echo_cli.py` and pass the Python executable via an env var, or set `@chcp 65001 >nul` with UTF-8 encoding), and confirm `uv run python tools/dev_gate.py --task T0_07` exits `0` under CP 65001.

### BLOCKER-2: `ModelGateway._settle()` silently swallows `ValueError`/`BudgetExceededError` and zeros out actual usage on fallback & schema repair
- **Location**: `core/model_gateway.py:129-155`, `core/model_gateway.py:285-296`
- **Reproduced Evidence (against real `core.budget.BudgetManager`)**:
  1. **Quota fallback (`CLAUDE` reserved → 429 → `AGY` succeeds)**:
     - Caller reserves `BudgetRequest(request_id="r-fb", cli_provider=CliProvider.CLAUDE, calls=1, session_wall_sec=60)`.
     - `CLAUDE` hits 429 → `mark_cli_quota_exhausted(CLAUDE, ...)` fires → fallback runs on `AGY` and returns `JobStatus.OK`.
     - `_settle()` calls `budget_mgr.settle(res_id, actual=BudgetDelta(cli_provider=AGY, calls=1, session_wall_sec=1.5), status="SETTLED")`.
     - `BudgetManager.settle()` (`core/budget.py:522`) raises `ValueError("actual CLI provider does not match the reservation")`.
     - `_settle()` catches `ValueError` and silently settles `BudgetDelta()` (`cli_provider=None, calls=0, session_wall_sec=0.0`).
     - Observed SQLite `budget_reservations`: `[('RESERVE', 'RESERVED', 'claude', 1, 60.0), ('EXHAUST', 'CLI_EXHAUST', 'claude', 0, 0.0), ('SETTLE', 'SETTLED', None, 0, 0.0)]`.
     - **Impact**: Fallback `AGY` calls are never reserved, never checked against `AGY`'s daily call/wall limits or `THROTTLE_95`, and never billed (0 calls recorded).
  2. **Schema repair (`calls=1` reserved → attempt 1 invalid JSON → repair attempt 2 succeeds, `state.calls=2`)**:
     - `BudgetManager.settle()` (`core/budget.py:525`) raises `BudgetExceededError("actual calls exceeds reserved amount")`.
     - `_settle()` catches `BudgetExceededError` and silently settles `BudgetDelta()` (`calls=0, session_wall_sec=0.0`).
     - Observed SQLite `budget_reservations`: `[('RESERVE', 'RESERVED', 'claude', 1, 60.0), ('SETTLE', 'SETTLED', None, 0, 0.0)]`.
     - **Impact**: Two actual CLI invocations are executed while **0 calls and 0.0s** are charged to the budget ledger, violating `AGENTS.md §4.8` (no silent fallback / exception swallowing) and `T0_07 §5.2` ("원 예약 한도 내").
  3. **Repair followed by exhaustion**: If attempt 1 consumes 1 call on provider A and the repair call hits quota exhaustion across all remaining CLIs, line 289 settles `("CANCELLED", None, 0, 0.0)`, discarding the consumed call on provider A.
- **Required Fix**:
  - Do not silently swallow `ValueError`/`BudgetExceededError` to settle zero usage when CLI calls occurred.
  - On quota fallback to a different provider, release the exhausted provider's unused reservation (`CANCELLED`, `BudgetDelta()`) and, when `budget_mgr` supports `reserve()`, create a new reservation for the fallback provider (enforcing its daily call/wall limits and throttle) and settle it with actual fallback usage.
  - On schema repair, enforce remaining reservation capacity or reserve additional capacity when `budget_mgr` supports `reserve()`, and settle every open reservation accurately. Add real `BudgetManager` tests covering fallback (`CLAUDE -> AGY`) settlement and repair settlement.

### BLOCKER-3: Windows `.cmd`/`.bat` wrapper breaks on paths with spaces + quoted args and is vulnerable to `cmd.exe` command injection
- **Location**: `core/cli_adapters.py:124-150`, `core/cli_adapters.py:240-255`
- **Reproduced Evidence (Windows 11)**:
  1. **Broken quoting with spaces in `.cmd` path**: `build_command()` produces `["cmd", "/c", binary, *args]`. Whenever `binary` contains a space (e.g. `C:\Program Files\...\claude.cmd` or `...\dir with space\w3.cmd`) AND any argument contains spaces or quotes — which happens for every `AGY` call (`"-p", "Follow the instructions provided on stdin."`), every `CODEX` call (`'-c', 'model_reasoning_effort="medium"'`), and spaced model names in `policies/model_routing.yaml` (`"Opus 5.5 medium"`, `"Gemini Neon"`, `"6.2 Sol"`) — `cmd.exe /c` strips the outermost quotes and fails unconditionally with `exit_code=1`:
     - `cmd3`: `cmd /c "C:\...\dir with space\w3.cmd" exec --model m -c model_reasoning_effort=\"medium\" -` → `'C:\...\dir' is not recognized as an internal or external command`
     - `cmd4`: `cmd /c "C:\...\dir with space\w3.cmd" --model "Gemini Neon" -p "Follow the instructions provided on stdin."` → `'C:\...\dir' is not recognized as an internal or external command`
  2. **Command injection via `cmd.exe` metacharacters**:
     - `SubprocessCliRunner.invoke(CliProvider.CLAUDE, "m&type>pwned.txt", ...)` against a `.cmd` wrapper executed shell redirection and created `pwned.txt` on disk (`pwned.txt created?: True`).
     - `SubprocessCliRunner.invoke(CliProvider.CODEX, "m", ..., effort="low&echo INJECTED")` executed `echo INJECTED` in `cmd.exe` (`stdout: 'INJECTED\\"" -\r\n'`).
- **Required Fix**: Validate `model_name` and `effort` against unsafe shell metacharacters (`&`, `|`, `<`, `>`, `%`, `!`, `^`, newlines, quotes) and invoke `.cmd`/`.bat` launchers safely without `cmd /c` outer-quote stripping or metacharacter interpretation (e.g., via safe `cmd /d /s /c` quoting with strict arg validation/escaping or PowerShell `-File`/safe invocation). Add regression tests for spaced `.cmd` paths with spaced/quoted args and metacharacter rejection/neutralization.

### MAJOR-1: Windows timeout leaks grandchild processes and blocks `invoke()` past `timeout_sec`
- **Location**: `core/cli_adapters.py:245-260`
- **Reproduced Evidence**: Running `SubprocessCliRunner.invoke(..., timeout_sec=0.5)` against a `.cmd` wrapper spawning a 2.0s child Python process blocked for **`2.16s`** and left the grandchild alive (`survived.txt` created after timeout). `subprocess.run(..., timeout=...)` terminates only `cmd.exe`, leaving child `node.exe`/CLI processes alive holding inherited stdout/stderr pipes open until exit.
- **Required Fix**: Use `subprocess.Popen` directly and kill the full process tree on timeout (`taskkill /F /T /PID <pid>` on `win32`; process-group `os.killpg` on POSIX) before draining pipes.

### MAJOR-2: `quota_error_patterns` in `policies/model_routing.yaml` is unused dead config, and `detect_quota_exhaustion()` misses exit-0 stdout quota errors / JSON-primitive false-negatives
- **Location**: `core/model_gateway.py:82-104`, `core/cli_adapters.py:91-121`
- **Reproduced Evidence**:
  - `ModelGateway.__init__` never reads `config["quota_error_patterns"]` from `policies/model_routing.yaml`.
  - `extract_json_text("429")` returns `"429"` (accepts non-dict JSON primitives despite its docstring `"Return the JSON object text in stdout"`), so `detect_quota_exhaustion("429", "rate limit", 0, patterns)` returns `False`.
  - `detect_quota_exhaustion("Error: 429 Too Many Requests - rate limit exceeded", "", 0, patterns)` returns `False` because `exit_code == 0` with non-JSON stdout only inspects `stderr`.
- **Required Fix**: Load and apply `quota_error_patterns` from `policies/model_routing.yaml` in `ModelGateway`; require `isinstance(parsed, dict)` in `extract_json_text()`; when `exit_code == 0` and `extract_json_text(stdout) is None`, scan `f"{stderr}\n{stdout}"` while continuing to return `False` for valid exit-0 JSON object responses.

### MAJOR-3: `extract_json_text()` breaks on multi-fence responses, and `_parse()` validates `output_schema` before stripping spoofable top-level IDs
- **Location**: `core/cli_adapters.py:56, 91-103`, `core/model_gateway.py:241-265`
- **Reproduced Evidence**:
  - `extract_json_text('Code:\n```python\n123\n```\nResult:\n```json\n{"status": "OK"}\n```')` returned `None` because `_FENCE` matched the closing ```` ``` ```` of the `python` fence as an opening fence and spanned across the `json` fence. A plain fence containing `123` before a JSON object fence returned `"123"` instead of finding the JSON object.
  - `ModelGateway._parse()` runs `Draft202012Validator(output_schema)` before removing `_SPOOFABLE` keys (`job_id`, `card_id`, `model_manifest_id`, `prompt_sha256`). With a strict schema (`"additionalProperties": false`, matching `JobResult`'s `extra="forbid"`), a spoofed top-level `"job_id": "evil"` fails schema validation (`Additional properties are not allowed ('job_id' was unexpected)`) instead of being stripped/overwritten cleanly.
- **Required Fix**: Parse fenced code blocks with line-anchored fence matching and skip non-`dict` JSON candidates; strip/overwrite untrusted `_SPOOFABLE` fields (unless explicitly declared in `output_schema.get("properties", {})`) before running `Draft202012Validator`.

### Minor Observations (Non-Blocking)
- `ModelGateway._eligible()` compares `exclude_family` case-sensitively (`_FAMILY[route.provider] != exclude_family`); normalizing `.lower()` prevents case-mismatch bypasses.
- `ModelGateway._record()` omits `job.adapter_version` from the transcript JSON (while recording `cli_provider`, `model_name`, `model_manifest_id`, `effort`, prompt/stdout/stderr, hashes, exit code, wall time).
- `SubprocessCliRunner.resolve_binary()` reads `env.get("PATH")` case-sensitively when a plain `dict` is supplied on Windows.

## Verification Summary
- `git status --short`: clean at commit `1eaf50842b0640e52bf6ae75e86a41e3cf8922e7`.
- `git diff --name-only main...HEAD`: `core/cli_adapters.py`, `core/model_gateway.py`, `policies/model_routing.yaml`, `tests/unit/test_model_gateway.py` (exact match to `owned_paths`).
- `uv run pytest tests/unit/test_model_gateway.py -q`: **FAIL** (exit `1` — `1 failed, 13 passed`; failed: `test_subprocess_runner_pipes_utf8_stdin_and_sets_pythonutf8`).
- `uv run mypy --strict core/cli_adapters.py core/model_gateway.py tests/unit/test_model_gateway.py`: **PASS** (exit `0` — `Success: no issues found in 3 source files`).
- `uv run python tools/dev_gate.py --task T0_07`: **FAIL** (exit `1` — steps 1–6 `[ OK ]`, step 7 `[FAIL] acceptance / invariant tests`).
- Adversarial probes against real `BudgetManager`, `SubprocessCliRunner`, `build_command`, `detect_quota_exhaustion`, `extract_json_text`, and `ModelGateway._parse` reproduced all 3 BLOCKERs and 3 MAJORs above.
- **Attestation**: `reviews/T0_07.attest.json` intentionally **NOT** created (`verdict: FAIL`, `blocker_count: 3`).
