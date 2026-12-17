---
task_id: T0_07
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# Cross-Family Adversarial Re-Review: T0_07 (Attempt 2)

- **Audited Commit**: `f4ee19b0a4be6d9999ad3cf2f427277890ff0ff4` (`PJH/t0-07-model-gateway`)
- **Implementer**: `claude / claude-sonnet-5-5` (`family: anthropic`)
- **Reviewer**: `antigravity / gemini-4-neon` (`effort: high`, `family: google`)
- **Owned Paths Verified**: `core/cli_adapters.py`, `core/model_gateway.py`, `policies/model_routing.yaml`, `tests/unit/test_model_gateway.py` (exact 4 owned files plus prior `reviews/T0_07_review.md` relative to `main`; zero paid HTTP SDKs, zero `opencode`, zero USD billing fields).

## Findings

No BLOCKER or MAJOR findings. All 3 BLOCKERs, 3 MAJORs, and 3 Minor observations from Review 1 are verified resolved:

- **BLOCKER-1 (Resolved)**: `tests/unit/test_model_gateway.py` writes wrapper scripts with `encoding="utf-8"` using `"%PYEXE%" "%~dp0cli_script.py" %*` (no `mbcs` or codepage-fragile embedded non-ASCII literals). `test_subprocess_runner_pipes_utf8_stdin_and_sets_pythonutf8` and `dev_gate.py --task T0_07` pass cleanly under Windows 11 UTF-8 console (`Active code page: 65001`).
- **BLOCKER-2 (Resolved)**: `core/model_gateway.py` eliminates silent `ValueError`/`BudgetExceededError` swallowing. `_lease_for()` and `_close()` track per-invocation `_Lease` reservations, cancel unused reservations (`CANCELLED`, `BudgetDelta()`), reserve incremental capacity on fallback and schema repair (failing closed on `BudgetExceededError`), cap incremental settlement wall time at `reserved_wall`, and accurately bill consumed calls across quota fallback, repair, timeout, and exhaustion flows with zero orphaned `RESERVED` rows against real `core.budget.BudgetManager`.
- **BLOCKER-3 (Resolved)**: `core/cli_adapters.py` validates `model_name` and `effort` via `validate_cli_value()` (`^[A-Za-z0-9][A-Za-z0-9 ._:/+@-]*$`), rejects `_CMD_UNSAFE` (`[&|<>^%!\r\n\x00]`) across `[binary, *args]` and `"` in `binary`, and emits `cmd /d /s /c ""binary" ..."` for `.cmd`/`.bat`. Verified live with spaced + parenthesized + Korean (`박제형`/`한글`) paths (both backslash and forward-slash forms) for `.cmd` and `.bat` across `CODEX` and `AGY` arguments, and all tested metacharacter injection payloads raised `PolicyViolationError` before spawn with zero file creation.
- **MAJOR-1 (Resolved)**: `SubprocessCliRunner.invoke()` uses `subprocess.Popen(..., start_new_session=sys.platform != "win32")` and `_kill_tree()` runs `taskkill /F /T /PID <pid>` on Windows (`os.killpg` on POSIX) before draining pipes. Verified live with a 3-level process tree (`cmd -> python -> grandchild python`): returned `exit_code=124` in `1.78s` under `timeout_sec=0.5` with `survivor_exists=False`.
- **MAJOR-2 (Resolved)**: `ModelGateway.__init__` loads `quota_error_patterns` from `policies/model_routing.yaml` into `self._patterns` and applies `detect_quota_exhaustion()` in `_run()`. `extract_json_text()` requires `isinstance(parsed, dict)`. Exit-0 non-JSON and scalar quota outputs (`"429"`, `"Error: 429 Too Many Requests..."`, `'"429 rate limit"'`) return `True`, while valid exit-0 JSON objects return `False`.
- **MAJOR-3 (Resolved)**: `_FENCE` uses line-anchored multiline matching and skips non-`dict` fenced blocks (`python`, JSON arrays, scalars). `ModelGateway._parse()` strips undeclared `_SPOOFABLE` keys before `Draft202012Validator(output_schema)` so strict `additionalProperties: false` schemas pass cleanly, while preserving declared schema properties during validation and stripping/overwriting spoofed top-level and `artifact` IDs prior to `JobResult.model_validate`.
- **Review 1 Minors (Resolved)**: `exclude_family` comparison normalized with `.lower()`; `job.adapter_version` recorded in transcript JSON; case-insensitive `PATH` / `*_CLI_BIN` lookup implemented via `_env_get()`.

### Minor Observations (Non-Blocking)
1. `core/model_gateway.py:371-374`: When `ModelGateway` triggers quota exhaustion via a custom `routing.yaml` pattern not present in the runner's pattern list (`result.quota_exhausted=False`, `quota=True`), `_record()` writes `result.quota_exhausted` (`False`) rather than the effective `quota` boolean into the transcript and `MODEL_CLI_INVOCATION` ledger payload (circuit breaker and fallback still operate properly).
2. `core/cli_adapters.py:59-62`: `_FENCE` expects a newline between opening and closing fence lines, so a degenerate empty fence (```` ```\n``` ````) immediately preceding a valid ```` ```json ```` block is not matched cleanly.
3. `core/cli_adapters.py:154-163`: Passing bare `-` in `CODEX` args directly to a `.ps1` wrapper via `powershell -File` fails with `PSArgumentException` on Windows PowerShell 5.1; standard Windows npm installs resolve `.cmd` first via `PATHEXT`, so this only affects explicit `CODEX_CLI_BIN=*.ps1` overrides.

## Verification Summary
- `git rev-parse HEAD` / `git status --short`: clean working tree at `f4ee19b0a4be6d9999ad3cf2f427277890ff0ff4`.
- `git diff --name-status main...HEAD`: `A core/cli_adapters.py`, `A core/model_gateway.py`, `A policies/model_routing.yaml`, `A reviews/T0_07_review.md`, `A tests/unit/test_model_gateway.py`.
- `chcp`: `Active code page: 65001`.
- `$env:PYTHONUTF8 = "1"; uv run pytest tests/unit/test_model_gateway.py -q`: **PASS** (exit `0` — `27 passed in 9.38s`).
- `$env:PYTHONUTF8 = "1"; uv run mypy --strict core/cli_adapters.py core/model_gateway.py tests/unit/test_model_gateway.py`: **PASS** (exit `0` — `Success: no issues found in 3 source files`).
- `$env:PYTHONUTF8 = "1"; uv run python tools/dev_gate.py --task T0_07`: **PASS** (exit `0` — steps `1`, `2`, `3a`, `3b`, `4`, `5`, `6`, `7` all `[ OK ]`, `GATE PASSED`).
- Adversarial probes (Windows 11):
  - Spaced + parenthesized + Korean `.cmd` (backslash & forward-slash) and `.bat` launchers executed cleanly (`rc=0`) for `CODEX` and `AGY` with UTF-8 stdin and paid API keys stripped.
  - All tested metacharacter payloads in binary path, `model_name`, and `effort` raised `PolicyViolationError` before spawn.
  - 3-level process tree timeout (`timeout_sec=0.5`) exited `124` in `1.78s` with `survivor_exists=False`.
  - Real `BudgetManager` probes confirmed fail-closed `BudgetExceededError` on fallback over-budget (`THROTTLE_95`), clean `CLAUDE(429) -> AGY({bad) -> AGY(OK)` multi-lease settlement, capped wall-time settlement on repair timeout (`905s -> 900s`), strict `additionalProperties: false` and explicit-`job_id` schema spoofing neutralization, and `0` open `RESERVED` rows across all runs.
- **Attestation**: Generated via `tools/review_attest.py` into `reviews/T0_07.attest.json` and verified with `--verify`.
