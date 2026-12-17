---
task_id: T0_06
implementer_family: google
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: FAIL
blocker_count: 1
major_count: 3
---

# T0_06 Cross-Family Adversarial Review — Attempt 1

- **Target**: branch `PJH/t0-06-prospective-vault`, HEAD `e323bd408bdcdf237ccae9b1fe194a05c77c81ac`
- **Implementer**: `antigravity / gemini-4-hydrogen` (google)
- **Reviewer**: `claude / claude-opus-5-5` (anthropic), read-only audit of the 6 `owned_paths` plus `readonly_refs`
- **Verdict**: **FAIL**. 1 BLOCKER, 3 MAJOR, 4 MINOR, 4 NIT.

The storage core (`vault_storage.py`) is solid: every NUL-guard, atomic-write, capacity and manifest probe passed. The verdict is FAIL because of the scheduled production path. The Task Scheduler command crashes the Python interpreter on every run (B1). The registration script aborts under the standard PS 5.1 `-File` invocation (M1). The CLI entry point also never turns on Zone B enforcement (M2) or capacity alert recording (M3).

---

## 1. Pre-Audit Workspace Check

```
> git rev-parse HEAD
e323bd408bdcdf237ccae9b1fe194a05c77c81ac
> git status --porcelain
(empty)
> git diff --name-only main...HEAD
evaluation/prospective/__init__.py
evaluation/prospective/binance_ingestor.py
evaluation/prospective/vault_storage.py
policies/prospective_vault.yaml
scripts/register_prospective_task.ps1
tests/unit/test_prospective_ingestor.py
```
HEAD matches the target, the tree is clean, and only the 6 `owned_paths` differ from `main`.

---

## 2. Mandatory Verification Commands

```
> uv run pytest tests/unit/test_prospective_ingestor.py -q
12 passed in 4.38s                                   (exit 0)

> uv run mypy --strict evaluation/prospective/ tests/unit/test_prospective_ingestor.py
Success: no issues found in 4 source files           (exit 0)

> uv run python tools/dev_gate.py --task T0_06
[ OK ] 1. validate_dag
[ OK ] 2. owned_paths boundary
[ OK ] 3a. ruff check
[ OK ] 3b. ruff format --check
[ OK ] 4. mypy
[ OK ] 5. forbidden path/import AST audit
[ OK ] 6. external repos clean
[ OK ] 7. acceptance / invariant tests
GATE PASSED                                          (exit 0)
```
All three commands exit `0`. The verdict is still FAIL because of the BLOCKER and MAJOR findings below. The existing tests never run the scheduled command line, and they check the PS1 only for parse errors.

---

## 3. Findings

### BLOCKER

#### B1. The scheduled task crashes Python on every run (`PYTHONUTF8="1 "`)
- **Location**: `scripts/register_prospective_task.ps1:16`, `$WrappedCommand = "set PYTHONUTF8=1 && $UvPath $CommandArgs"`
- **Defect**: In `cmd.exe`, `set VAR=value && …` keeps the space before `&&` in the value, so the child process gets `PYTHONUTF8="1 "`. CPython accepts only `"0"` or `"1"` and aborts during pre-initialization. As registered, the daily task exits `1` before any ingestor code runs, every day. No prospective data is ever collected, and the failure appears only in Task Scheduler's last-run result.
- **Reproduction** (the exact Action argument, with `--help` to avoid network access):
  ```
  > cmd.exe /c "set PYTHONUTF8=1 && uv run python -m evaluation.prospective.binance_ingestor --help"
  Fatal Python error: preconfig_init_utf8_mode: invalid PYTHONUTF8 environment variable value
  Python runtime state: preinitializing
  exit=1

  > cmd.exe /c "set PYTHONUTF8=1&& uv run python -m evaluation.prospective.binance_ingestor --help"
  usage: binance_ingestor.py [-h] [--date DATE] ...
  exit=0
  ```
  I also confirmed `New-ScheduledTaskAction` stores the argument verbatim: `Action.Arguments=[/c set PYTHONUTF8=1 && uv run python -m evaluation.prospective.binance_ingestor --date yesterday]`.
- **Fix**: Use `set "PYTHONUTF8=1" && …`. Add a test that runs the generated wrapped command with `--help` through `cmd.exe /c` and asserts exit `0`.

### MAJOR

#### M1. The registration script aborts under `powershell -File` on PS 5.1 (`$PSScriptRoot` is empty in the param default)
- **Location**: `scripts/register_prospective_task.ps1:1-5`, `[CmdletBinding()]` together with `[string]$RepoRoot = (Split-Path -Parent $PSScriptRoot)`
- **Defect**: In Windows PowerShell 5.1, an advanced script (`[CmdletBinding()]`) started with `powershell.exe -File` has an empty `$PSScriptRoot` while its param defaults are evaluated. `Split-Path` then throws and the script stops before registering. `-File` is the standard way to run an elevated registration script. It works only when the script is dot-sourced or called with `&` inside an existing session. This breaks AGENTS.md §5.3 (PS 5.1 compatibility).
- **Reproduction**:
  ```
  > powershell -NoProfile -ExecutionPolicy Bypass -File scripts\register_prospective_task.ps1 -DryRun
  Split-Path : Cannot bind argument to parameter 'Path' because it is an empty string.
  At ...\register_prospective_task.ps1:5 char:45
  exit=1

  > & scripts\register_prospective_task.ps1 -DryRun      (in-session call operator)
  DryRun: TaskName=QuantResearchOS_ProspectiveVault_Daily Account=quant_eval Time=09:15 (00:15 UTC) Dir=...
  ```
  A 3-line scratch script isolated the cause. The same `param` default works under `-File` without `[CmdletBinding()]` and fails with it.
- **Fix**: Default `$RepoRoot` to `""` and resolve it in the body (`if (-not $RepoRoot) { $RepoRoot = Split-Path -Parent $PSScriptRoot }`), or use `$MyInvocation.MyCommand.Path`. Add a `-File … -DryRun` subprocess test.

#### M2. The production CLI never enforces the Zone B boundary
- **Location**: `evaluation/prospective/binance_ingestor.py:265, 277-279, 428-435`
- **Defect**: `zone_map` defaults to `None`, and `_assert_zone_b` does nothing when it is `None`. `main()`, the only scheduled entry point, never loads `core.zones.load_zone_config(...)`. It also accepts `--vault-root` or a YAML `vault_root` with no boundary check. So `assert_zone_boundary(ZoneId.ZONE_B, …)` runs only in unit tests. `P0_DAY1_FOUNDATION.md` §(T0_05 → T0_06) requires T0_06 to validate the `G:` Zone B vault path and permissions through `core/zones.py`. A wrong `vault_root` (for example under Zone A) would be written without complaint.
- **Reproduction**: Read `main()`: `ProspectiveIngestor(vault_root=..., fetcher=..., min_free_gb=..., max_used_pct=..., nul_threshold=...)` with no `zone_map=`. By inspection, `_assert_zone_b` (`binance_ingestor.py:277-279`) returns immediately when `zone_map is None`, so the CLI path performs no zone check. With `zone_map`, probe §4.2 confirms Zone A, Zone C and out-of-zone roots correctly raise `ZoneAccessDeniedError`.
- **Fix**: In `main()`, load the zone map (`load_zone_config(Path("policies/zones.yaml"))`) and pass `zone_map=`. Policy `vault_root` equals `zones.yaml` `ZONE_B.sealed_vault`, so the default path will pass. Also assert `cfg["zone"] == "ZONE_B"`.

#### M3. Capacity alerts are silently dropped on the production path (no ledger, no log)
- **Location**: `evaluation/prospective/binance_ingestor.py:287-315, 429-435`
- **Defect**: `main()` builds the ingestor with `ledger=None` and `offload_callback=None`. When `free_gb < min_free_gb` or `used_pct > max_used_pct`, `_handle_capacity_check` then emits nothing: no ledger event, no stderr/log line, no non-zero exit. Spec §5.2 says the structured `VAULT_CAPACITY_ALERT` event must be recorded in the ledger. AGENTS.md §4.8 forbids silent fallback. On the scheduled path the alert can never reach anyone, which defeats the capacity guard for the `G:` NUL-corruption mitigation (Q7). The `offload_callback=None` part is acceptable because the hook is wired in T3_07.
- **Fix**: Wire the Zone B local ledger (`zone_map[ZONE_B].ledger_db`, T0_02 ledger) in `main()`. Alternatively, have `ProspectiveIngestor` refuse to continue silently when an alert fires with `ledger is None`, for example by printing a structured alert to stderr and returning a distinct non-zero exit code.

### MINOR

- **m1. `timeout_sec` accepts NaN/Inf** (`binance_ingestor.py:124`). `HttpBinanceFetcher(timeout_sec=float("nan"))` and `timeout_sec=float("inf")` are both accepted (probe output below). An infinite timeout lets a hung scheduled run stall until the 2 h task limit. Add a `math.isfinite` check.
- **m2. Fetched rows are not checked against the requested window, and pagination does not dedupe** (`binance_ingestor.py:346-372`, fetch loops). Rows outside `[start_ms, end_ms]` are written into the `date=<date_utc>` partition and widen `data_min_event_time_ms`/`data_max_event_time_ms`. Those fields feed T2_03's `frozen_at < data_min_event_time` `INDEPENDENT_OOS` check, so independence evidence could be contaminated. Probe: a fetcher returning `open_time=1600000000000` for `2025-01-01` was accepted. A server that re-sends overlapping rows also produces duplicates (probe: 3000 rows from 2 identical pages). Filter or reject out-of-window rows and dedupe on the event-time key.
- **m3. The trigger time is hardcoded to local `09:15`** (`register_prospective_task.ps1:14`). This is correct on this host (`Korea Standard Time`, UTC+9; I verified `StartBoundary` = `…T00:15:00Z`). On a non-KST host it silently schedules a different UTC time. Derive the time from 00:15 UTC (`[DateTime]::SpecifyKind([DateTime]::UtcNow.Date.AddMinutes(15),'Utc').ToLocalTime()`) or assert the host time zone.
- **m4. A rerun of the same date overwrites prior captured data** (`atomic_write_parquet_to_vault` uses `os.replace` onto the existing `part-000.parquet`). The manifest keeps both SHA records, but the first prospective capture is gone from the vault. For an evidence vault, refuse to overwrite, or write `part-<captured_at>.parquet` or a versioned partition.

### NIT

- **n1.** `python -m evaluation.prospective.binance_ingestor` prints `RuntimeWarning: 'evaluation.prospective.binance_ingestor' found in sys.modules after import of package ...` because `evaluation/prospective/__init__.py` eagerly imports the module. This noise appears in every scheduled run.
- **n2.** `main()` ignores the policy keys `manifest_file` and `endpoints`, using the hardcoded `_MANIFEST_FILENAME`/`_ENDPOINTS` instead, and never validates `schema_version`/`zone`. Policy drift would go unnoticed.
- **n3.** `requests.Session()` keeps `trust_env=True`, so a `~/.netrc` entry for `fapi.binance.com` would add an `Authorization: Basic` header. An injected session's `.auth` is also not cleared. Set `session.trust_env = False` and `session.auth = None` to make "no auth header" hold by construction.
- **n4.** `atomic_write_parquet_to_vault` cleans up on `except Exception` only. A `KeyboardInterrupt`/`SystemExit` during write leaves `<target>.tmp.<pid>` behind. Use `except BaseException:`.

---

## 4. Adversarial Probes (independent runtime verification)

The probe script was a scratchpad file outside the repo, run with `uv run python` from the worktree root with `PYTHONPATH=<worktree>`. It wrote all files under a fresh `tempfile.mkdtemp()` and deleted them afterwards. It made no live network calls: `requests.Session.get` was replaced by an in-memory transport. **Result: 103 checks, 101 PASS, 2 FAIL** (both are m1). The PowerShell and cmd probes are in B1 and M1. `git status --porcelain` was empty after probing.

### 4.1 NUL-byte & PyArrow guard (`vault_storage.py`): all PASS
```
[PASS] nul512_straddle@65535 / @65280 / @65025 / @65536 / @130772  -> VaultCorruptionError
[PASS] nul_span_three_chunks (65556-byte run across 3 chunks)       -> VaultCorruptionError
[PASS] nul511_not_flagged_as_nul (falls through to PyArrow check)
[PASS] nul512_at_eof
[PASS] threshold_bool_True / threshold_bool_False                   -> TypeError
[PASS] threshold_0 / -1 / -512                                      -> ValueError
[PASS] threshold_float (512.0)                                      -> TypeError
[PASS] atomic_threshold_bool                                        -> TypeError
[PASS] truncated_parquet / corrupt_footer_parquet / non_parquet_text (no NUL runs) -> VaultCorruptionError (Parquet integrity)
[PASS] missing_file / empty_file                                    -> VaultCorruptionError
[PASS] zero_valued_data_not_false_positive (200k zero ints/floats, ZSTD)
[PASS] zstd_compression - {'ZSTD'}
[PASS] atomic_oserror_on_replace_propagates (ENOSPC) + atomic_oserror_tmp_cleaned
[PASS] atomic_rowcount_mismatch + atomic_rowcount_tmp_cleaned
[PASS] atomic_nul_injected (4 KiB NUL appended after write) + atomic_nul_tmp_cleaned
[PASS] atomic_overwrite_fail + atomic_existing_target_preserved
[PASS] atomic_fsync_called
```
The chunk-boundary carry logic (`trailing_nuls` + `leading_nuls`, plus the all-NUL chunk accumulator) is correct. The atomic sequence was confirmed by reading lines 129-149 and by probing: write to tmp, flush, fsync, NUL scan, PyArrow metadata and table read, row-count check, SHA-256, then `os.replace`. Any failure unlinks the tmp file (`missing_ok=True`) and re-raises.

### 4.2 Path traversal & Zone B isolation: all PASS at the library level (see M2 for the CLI)
```
[PASS] symbol '../escape' 'foo/bar' 'C:\\evil' 'a\x00b' '' '   ' ' BTC' '..' '.' 'BTC.USDT' 'C:evil' -> ValueError
[PASS] date '2025-02-30' '../2025-01-01' '2025-1-01' '2025-13-01' '' '2025-01-01\n' '２０２５-01-01' -> ValueError
[PASS] ingest_symbol_non_str / ingest_bad_date_nonstr                -> ValueError
[PASS] junction_escape_rejected (mklink /J vault/klines_1m -> outside) -> ValueError "escapes vault_root"
[PASS] zone_reject_zoneA / zoneC / outside_all (+ nothing written)  -> ZoneAccessDeniedError
[PASS] zone_b_accept
```

### 4.3 Disk capacity alert, `LedgerEvent` & offload: all PASS at the library level (see M3 for the CLI)
```
[PASS] cap_min_free_bool / max_used_bool / max_used_str              -> TypeError
[PASS] cap_min_free_nan / inf / neg, max_used_neg, max_used_gt100    -> ValueError
[PASS] cap_total_zero_no_div0 (used_pct=100.0, alert)
[PASS] cap_used_pct_alert_event_and_offload (free OK, used 90% > 85%): 1 event, re-validated via LedgerEvent.model_validate; event_type VAULT_CAPACITY_ALERT, timestamp ...\.\d{6}Z, silo CR, visibility ZONE_B; offload_callback(vault_root) called
[PASS] cap_no_alert_no_event
[PASS] cap_zero_free_raises (OSError) + cap_zero_free_alert_first + cap_zero_free_no_parquet
[PASS] cap_ledger_error_propagates (ledger exceptions not swallowed)
```

### 4.4 Prospective timestamps, manifest & empty data: PASS (see m2 for window validation)
```
[PASS] manifest_ts_strict (captured_at_utc matches _UtcTimestamp pattern)
[PASS] manifest_klines_bounds (min open_time / max close_time)
[PASS] manifest_funding_bounds_unsorted
[PASS] manifest_oi_missing (MISSING_REMOTE_DATA, no event-time fields) + manifest_no_oi_parquet
[PASS] manifest_sha_matches
[INFO] rows_outside_day_accepted   -> see m2
[INFO] rerun_appends_manifest_and_overwrites_partition (3 -> 6 lines) -> see m4
```
The manifest writer (`append_manifest_entry`) uses `open("a", encoding="utf-8")`, `flush()` and `os.fsync()`, with `allow_nan=False`.

### 4.5 Public-only `HttpBinanceFetcher`: PASS except m1
```
[PASS] http_scheme_http / http_userinfo / http_timeout_zero / http_timeout_bool -> ValueError
[FAIL] http_timeout_nan_accepted / http_timeout_inf_accepted         -> m1
[PASS] http_injected_session_headers_stripped (X-MBX-APIKEY, Authorization)
[PASS] http_klines_dup_full_page_terminates (2 calls) / backward_terminates (1 call)
[PASS] http_funding_dup_terminates / http_oi_dup_terminates
[PASS] http_klines_paginates (1500+100 rows, 2nd startTime = last open_time + 1)
[PASS] http_error_propagates (429 -> requests.HTTPError) / http_non_list_payload -> TypeError
[PASS] http_urls_public_only {/fapi/v1/klines, /fapi/v1/fundingRate, /futures/data/openInterestHist}
[PASS] http_no_sig_params (no signature/timestamp/recvWindow) / http_no_auth_headers / http_explicit_timeout (15.0)
[PASS] http_symbol_traversal / http_start_gt_end -> ValueError
[INFO] requests.Session().trust_env=True -> n3
```
The source has no API key, HMAC, `/order`, or private-endpoint code. The unit tests make no live network calls (the HTTP test monkeypatches `session.get`).

### 4.6 PowerShell script, YAML policy & hygiene
- `[System.Management.Automation.Language.Parser]::ParseFile(...)` on PS `5.1.26100.10248`: `parse_errors=0`.
- Schedule: `New-ScheduledTaskTrigger -Daily -At "09:15"` gives `StartBoundary=…T00:15:00Z` on this KST host, and the principal is `quant_eval` / S4U / Limited. The command line itself is broken (**B1**), the `-File` invocation aborts (**M1**), and the time is host-TZ dependent (**m3**). No live registration was run; only `-DryRun` and standalone `New-ScheduledTask*` object construction.
- `policies/prospective_vault.yaml` is byte-for-byte equivalent to spec §4.1: all keys and values match.
- Explicit `encoding="utf-8"` is present on all Python text I/O (manifest append, CLI `read_text`, test `read_text`, test `subprocess.run(..., encoding="utf-8")`). There are no forbidden imports (the gate AST audit agrees). There are no silent exception swallows: the only broad `except Exception` either re-raises as `VaultCorruptionError ... from exc` (`vault_storage.py:107`) or unlinks the tmp file and re-raises (`vault_storage.py:147`).

---

## 5. Required to reach PASS
1. **B1**: fix the `cmd.exe` env assignment (`set "PYTHONUTF8=1" && …`) and add an executable test of the wrapped command.
2. **M1**: make `$RepoRoot` resolution work under `powershell -File` on PS 5.1, and test `-File … -DryRun`.
3. **M2**: wire `zone_map` from `policies/zones.yaml` into `main()`.
4. **M3**: wire the Zone B ledger in `main()`, or fail loudly when an alert fires with no ledger.
5. Recommended: m1–m4, n1–n4.

Attestation (`reviews/T0_06.attest.json`) is **not** issued for this attempt.
