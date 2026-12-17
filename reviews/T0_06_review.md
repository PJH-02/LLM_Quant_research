---
task_id: T0_06
implementer_family: google
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
---

# T0_06 Cross-Family Adversarial Re-Review — Attempt 2

- **Target**: branch `PJH/t0-06-prospective-vault`, HEAD `0bee8ba4200e166913e46564fe041ada8c5540ba` (`fix(T0_06): resolve all Attempt 1 review findings`)
- **Implementer**: `antigravity / gemini-4-hydrogen` (google)
- **Reviewer**: `claude / claude-opus-5-5` (anthropic), effort `high`. Read-only audit of the 6 `owned_paths` plus `readonly_refs` (`core/zones.py`, `registry/ledger.py` and its `001_init.sql` events schema).
- **Verdict**: **PASS**. 0 BLOCKER, 0 MAJOR, 1 MINOR, 4 NIT (all new and non-blocking). All 12 Attempt 1 findings are **RESOLVED**.

The production path is fixed. The scheduled `cmd.exe` action now runs cleanly with `PYTHONUTF8=1` and no warnings. The registration script works under `powershell -File`, and the trigger time is derived from 00:15 UTC. `main()` enforces Zone B before writing anything, and it persists capacity alerts to the real Zone B `AppendOnlyLedger`. Every Attempt 1 storage-core guarantee still holds.

---

## 1. Pre-Audit Workspace Check

```
> git rev-parse HEAD
0bee8ba4200e166913e46564fe041ada8c5540ba
> git status --porcelain
(empty)
> git diff --name-only main...HEAD
evaluation/prospective/__init__.py
evaluation/prospective/binance_ingestor.py
evaluation/prospective/vault_storage.py
policies/prospective_vault.yaml
reviews/T0_06_review.md
scripts/register_prospective_task.ps1
tests/unit/test_prospective_ingestor.py
```
HEAD matches the target, and the tree is clean. The diff contains only the 6 `owned_paths` plus `reviews/T0_06_review.md`, which holds the Attempt 1 review.

---

## 2. Mandatory Verification Commands (PowerShell 5.1, `PYTHONUTF8=1`)

```
> uv run pytest tests/unit/test_prospective_ingestor.py -q
..................                                                       [100%]
18 passed in 6.68s                                   (exit 0)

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
All three exit `0`. The test file contains all 5 tests required by spec §7 by name. It adds 13 more, covering chunk-boundary NUL, `-File` DryRun plus executing the wrapped cmd, NaN/Inf timeout, netrc/auth, the out-of-window check, dedupe, rerun, `KeyboardInterrupt` cleanup, and CLI Zone B plus ledger.

---

## 3. Disposition of Attempt 1 Findings

| ID | Attempt 1 finding | Fix at `0bee8ba` | Independent verification | Status |
|---|---|---|---|---|
| **B1** | `set PYTHONUTF8=1 && …` gave `PYTHONUTF8="1 "`, so Python crashed with a fatal error | `$WrappedCommand = "set \`"PYTHONUTF8=1\`" && $UvPath $CommandArgs"` (ps1:22) | §4.1: `cmd.exe /c` and a raw `ProcessStartInfo` with the exact stored `Action.Arguments` both exit 0 with empty stderr, and the child sees `PYTHONUTF8='1'`, `sys.flags.utf8_mode=1` | **RESOLVED** |
| **M1** | `$PSScriptRoot` was empty in the param default under `-File` with `[CmdletBinding()]` | `$RepoRoot = ""` default, resolved in the body via `$PSScriptRoot` or `$MyInvocation.MyCommand.Path` (ps1:13-16) | §4.2: `powershell.exe -NoProfile -ExecutionPolicy Bypass -File … -DryRun` exits 0, `Dir=` resolves to the worktree root, `ParseFile` reports 0 errors | **RESOLVED** |
| **M2** | `main()` never enforced Zone B | `main()` calls `load_zone_config(--zones-config, override_root)` and `assert_zone_boundary(ZONE_B, vault_root)` and `assert_zone_boundary(ZONE_B, ledger_db)` before any mkdir, then passes `zone_map=` to the ingestor (binance_ingestor.py:531-562) | §4.3: Zone A, Zone C, `ZONE_C.vault_dir`, outside-all, override-root-itself and `zone_b/../zone_a` traversal all raise `ZoneAccessDeniedError`, and **0 files** are created under the override root | **RESOLVED** |
| **M3** | Capacity alerts were silently dropped on the CLI path | `main()` builds `AppendOnlyLedger(zone_map[ZONE_B].ledger_db, ZONE_B)` and passes `ledger=`. Library callers with `ledger=None` get a structured JSON `VAULT_CAPACITY_ALERT` on `sys.stderr` (binance_ingestor.py:366-395, 546-559) | §4.4: exactly 1 `VAULT_CAPACITY_ALERT` row is in the real Zone B SQLite `events` table, `event_json` re-validates as `LedgerEvent`, and the append-only triggers block UPDATE/DELETE. The `ledger=None` stderr record parses as JSON with the correct fields. With no alert there is no stderr output | **RESOLVED** |
| **m1** | `timeout_sec` accepted NaN/Inf | `math.isfinite` plus a bool/type check (binance_ingestor.py:183-189) | §4.5: NaN, +Inf, −Inf, 0, −1, `True` and `"15"` raise `ValueError`, and `5` is accepted as `5.0` | **RESOLVED** |
| **m2** | No window check, no pagination dedupe | `_validate_and_dedupe_rows` rejects event-time keys outside `[start_ms, end_ms]` with `ValueError` and dedupes on the event-time key (binance_ingestor.py:132-148, 431) | §4.6: out-of-window klines (before/after/far past), funding and OI are rejected before any write. Boundaries are inclusive (`D0`, `END`). Overlapping pages (1000 + 540 rows, 100 overlapping) give 1440 unique rows, and min/max bounds stay correct | **RESOLVED** (see R2-m1 and R2-n1 for residual edges) |
| **m3** | Trigger hardcoded to local `09:15` | `[DateTime]::SpecifyKind(UtcNow.Date.AddMinutes(15),'Utc').ToLocalTime()` (ps1:19-20) | §4.2: DryRun `Time=09:15 (00:15 UTC)` on `Korea Standard Time`, which matches an independent conversion | **RESOLVED** (DST caveat: R2-n3) |
| **m4** | Rerun overwrote `part-000.parquet` | `_safe_partition_path` picks the first free `part-NNN.parquet` (binance_ingestor.py:114-129) | §4.7: three runs produce `part-000/001/002`. `part-000` bytes and SHA are unchanged, all 3 manifest entries have matching SHA-256 values, and no `.tmp.*` files are left | **RESOLVED** (concurrency caveat: R2-n2) |
| **n1** | `RuntimeWarning` from eager package import | `__init__.py` uses `TYPE_CHECKING` imports plus a lazy module `__getattr__` | §4.1/§4.8: `python -W error -m evaluation.prospective.binance_ingestor --help` exits 0. Lazy attributes and `from evaluation.prospective import *` work, and an unknown attribute raises `AttributeError` | **RESOLVED** |
| **n2** | Policy keys ignored or unvalidated | `schema_version == "1.0"`, `zone == "ZONE_B"`, `_validate_endpoints`, `_validate_manifest_file` are wired into `main()` | §4.3: 8 bad configs are rejected before any write. A policy with `endpoints: [funding_rate]` and `manifest_file: alt_manifest.jsonl` is honoured | **RESOLVED** |
| **n3** | `trust_env=True`, injected `.auth` kept | `session.trust_env = False` and `session.auth = None` on default and injected sessions, and the `X-MBX-APIKEY`/`Authorization` headers are popped | §4.5: with a `NETRC` file for `fapi.binance.com`, a control `requests.Session()` adds `Authorization`, and the fetcher's session does **not** | **RESOLVED** |
| **n4** | `except Exception` tmp cleanup | `except BaseException:` unlinks the tmp file and re-raises (vault_storage.py:147-149) | §4.7: `KeyboardInterrupt` and `SystemExit` were injected at `write_parquet` (after a partial tmp file was written), at the NUL scan, and at `os.replace`. All 6 propagate, and the tmp file is removed with no target created | **RESOLVED** |

---

## 4. Independent Adversarial Probes

Probe harness: a reviewer scratch script outside the repo, run with `uv run python` from the worktree root with `PYTHONPATH=<worktree>`. All writes went to a fresh `tempfile.mkdtemp()` and were removed afterwards (`cleanup_tmp_removed: PASS`). It made no live network calls: `requests.Session.get` was replaced by an in-memory transport, and `shutil.disk_usage` and `HttpBinanceFetcher` were monkeypatched where noted. No live task registration was run. **Result: `TOTAL=131 PASS=131 FAIL=0`**, and `git status --porcelain` was empty afterwards.

### 4.1 B1 + n1: the scheduled command runs cleanly
```
> powershell -File scripts\register_prospective_task.ps1 -DryRun   (Command= extracted, --date yesterday -> --help)
wrapped=[set "PYTHONUTF8=1" && uv run python -m evaluation.prospective.binance_ingestor --help]
> cmd.exe /c $wrapped             (PYTHONUTF8 unset in parent)
cmd_exit=0   usage: binance_ingestor.py [-h] [--date DATE] ...   fatal=False   runtimewarning=False

> New-ScheduledTaskAction -Execute cmd.exe -Argument "/c $WrappedCommand"
stored_args=[/c set "PYTHONUTF8=1" && uv run python -m evaluation.prospective.binance_ingestor --date yesterday]
> ProcessStartInfo(cmd.exe, Arguments=<stored_args with --help>)                 exit=0 stderr=[]
> ProcessStartInfo(cmd.exe, Arguments=<stored_args, -c print(PYTHONUTF8, utf8_mode)>)  exit=0 stdout='1' 1 stderr=[]
[PASS] n1_W_error_module_run   (python -W error -m evaluation.prospective.binance_ingestor --help -> exit 0)
```
The raw `ProcessStartInfo` run reproduces how Task Scheduler passes the stored argument string, with no PowerShell re-quoting. The child gets exactly `PYTHONUTF8='1'`.

### 4.2 M1 + m3: `-File` invocation and UTC-derived trigger
```
PSVersion 5.1.26100.10248
> powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\register_prospective_task.ps1 -DryRun
dryrun_exit=0
DryRun: TaskName=QuantResearchOS_ProspectiveVault_Daily Account=quant_eval Time=09:15 (00:15 UTC) Dir=C:\Users\박제형\orca\workspaces\LLM_Quant_research\t0-06-prospective-vault Command=set "PYTHONUTF8=1" && uv run python -m evaluation.prospective.binance_ingestor --date yesterday
parse_errors=0      tz=Korea Standard Time      expected_local=09:15
```

### 4.3 M2 + n2: CLI Zone B enforcement and policy validation (fails before any write)
```
[PASS] M2_cli_reject_zoneA / zoneC / zoneC_vault_dir / outside_all / override_root_itself / traversal_from_B -> ZoneAccessDeniedError
[PASS] M2_nothing_written_after_rejects :: files=[]
[PASS] M2_prod_default_vault_and_ledger_in_zoneB   (real zones.yaml: G:/QuantResearch_ZoneB_Vault + zone_b ledger_db accepted; pure check, no writes)
[PASS] M2_prod_zoneA_root_rejected
[PASS] n2_cfg_reject_schema_2_0 / zone_A / zone_missing / endpoints_unknown / endpoints_empty / endpoints_string / manifest_traversal / not_mapping
[PASS] n2_cfg_no_write_<each of the 8>  :: files=[]
[PASS] n2_policy_endpoints_and_manifest_honoured   (only funding_rate written, alt_manifest.jsonl used)
```

### 4.4 M3: real Zone B `AppendOnlyLedger` persistence and non-silent library alerts
```
main(["--date","2025-01-01","--symbols","BTCUSDT","--override-root",<tmp>]) with disk_usage(total=100GiB, used=90, free=10) and a mocked fetcher
[PASS] M3_cli_rc0
[PASS] M3_ledger_db_in_zoneB :: <tmp>\m3zones\zone_b\zone_b_ledger.sqlite
[PASS] M3_exactly_one_alert_row (read-only sqlite3 URI, events WHERE event_type='VAULT_CAPACITY_ALERT')
[PASS] M3_row_fields :: silo=CR vis=ZONE_B actor=prospective_ingestor
[PASS] M3_payload :: {"date_utc":"2025-01-01","free_gb":10.0,"total_gb":100.0,"used_pct":90.0,...}
[PASS] M3_row_revalidates_as_LedgerEvent (event_json)
[PASS] M3_append_only_triggers_present :: trg_events_no_update/no_delete/no_replace/zone_guard
[PASS] M3_ledger_blocks_UPDATE / DELETE :: append_only_table_mutation_forbidden
[PASS] M3_cli_partition_written_despite_alert
[PASS] M3_lib_stderr_json :: {"event_type":"VAULT_CAPACITY_ALERT","payload":{...},"silo":"CR","timestamp":"...Z","visibility":"ZONE_B"}
[PASS] M3_lib_no_alert_no_stderr
[PASS] M3_zero_free_raises (OSError) + M3_zero_free_alert_first_no_parquet
```
`offload_callback` stays `None` on the CLI path. That is acceptable because spec §5.2 assigns the `rclone` hook to `T3_07`, and the alert itself is now durably recorded.

### 4.5 m1 + n3 + public-only fetcher
```
[PASS] m1_timeout_reject_nan / inf / -inf / 0 / -1 / True / '15' -> ValueError ;  m1_timeout_int_ok
[PASS] n3_default_session (trust_env=False, auth=None)
[PASS] n3_injected_session (auth/X-MBX-APIKEY/authorization stripped)
[PASS] n3_netrc_control_would_leak  (plain requests.Session adds Authorization from NETRC)
[PASS] n3_netrc_guarded_no_auth     (fetcher session does not)
[PASS] base_public_urls_only {/fapi/v1/klines, /fapi/v1/fundingRate, /futures/data/openInterestHist}
[PASS] base_no_sig_params / base_no_extra_kwargs_headers_auth (timeout=15.0) / base_klines_paginates (1500+100, 2nd startTime = last open_time+1)
[PASS] base_src_no_key_material
```

### 4.6 m2: window check and dedupe
```
[PASS] m2_reject_before_day / after_day / far_past (klines) + m2_no_write_* :: []
[PASS] m2_reject_funding_out_of_window / m2_reject_oi_out_of_window
[PASS] m2_inclusive_boundaries (min=D0, max=END for klines; funding at END accepted)
[PASS] m2_dedupe_rows (1540 rows -> 1440 unique) / m2_dedupe_bounds
[INFO] conflicting duplicate (same open_time, close 1.0 vs 999.0) -> 1 row kept, close=[1.0]   -> R2-m1
[INFO] kline close_time=1900000000000 with in-window open_time -> data_max_event_time_ms=1900000000000  -> R2-n1
```

### 4.7 m4 + n4 + baseline storage core (no regressions)
```
[PASS] m4_part000_intact / m4_parts_000_001_002 / m4_manifest_all_parts_with_matching_sha / m4_no_tmp_leftovers
[PASS] n4_{KeyboardInterrupt,SystemExit}_{write_parquet,scan,replace}_propagates + _tmp_cleaned   (12 checks)
[PASS] base_zero_valued_no_false_positive (200k zero ints/floats) / base_zstd {'ZSTD'}
[PASS] base_nul_straddle_65535 / 65280 / 65536 / 65025 / 130000 / base_nul_span_three_chunks / base_nul_at_eof
[PASS] base_nul_511_falls_to_parquet_check / base_nul_overwrite_in_real_parquet (1 KiB zeroed mid-file)
[PASS] base_truncated_parquet / base_empty_file / base_missing_file
[PASS] base_threshold_reject_True / 0 / -1 / 512.0
[PASS] base_atomic_nul_injected + base_atomic_prior_target_preserved_tmp_cleaned / base_fsync_called
[PASS] base_symbol_reject x9 ('../escape','foo/bar','C:\\evil','a\x00b','',' BTC','..','BTC.USDT','C:evil')
[PASS] base_date_reject x5 ('2025-02-30','../2025-01-01','2025-1-01','2025-01-01\n','２０２５-01-01')
[PASS] base_junction_escape_rejected (mklink /J vault\klines_1m -> outside) + base_junction_nothing_outside
[PASS] base_missing_remote_data (2 MISSING_REMOTE_DATA entries, no parquet, no event-time fields) / base_manifest_ts_fields
[PASS] base_lib_zone_reject_ZONE_A / ZONE_C
```

### 4.8 Package hygiene
```
[PASS] n1_lazy_exports_and_star_import :: ProspectiveIngestor VaultCorruptionError scan_for_nul_corruption
[PASS] n1_unknown_attr_AttributeError
[PASS] cleanup_tmp_removed
```

---

## 5. New Findings (Attempt 2) — all non-blocking

### MINOR
- **R2-m1. A conflicting duplicate event key is dropped silently** (`binance_ingestor.py:139-147`). `_validate_and_dedupe_rows` keeps the first row for each event-time key. It does not check that a repeated row is identical. If a page boundary returns the same `open_time` with different values, the second version is discarded with no error or log. The probe confirmed that `close=999.0` was dropped and `close=1.0` kept. Identical re-sent pages, the case m2 targeted, are handled correctly. Suggested hardening: raise `ValueError` when a duplicate key carries a different row (`row != first_row`), in line with AGENTS.md §4.8 (no silent fallback). This does not block, because the vault only ever records one consistent row per key and Binance's overlap behaviour re-sends identical rows.

### NIT
- **R2-n1.** Only the event-time key (`open_time`) is window-checked. A kline `close_time` outside `[start_ms, end_ms]` still widens `data_max_event_time_ms`. T2_03's independence test uses `data_min_event_time_ms`, which is protected, so the impact is cosmetic. Consider also bounding `close_time <= end_ms`.
- **R2-n2.** `_safe_partition_path` (an `exists()` probe) followed by `os.replace` is not atomic across processes. Two concurrent runs for the same partition, such as a scheduled run plus a manual run, could pick the same `part-NNN` and the later `os.replace` would overwrite it. Consider claiming the name with `os.open(O_CREAT|O_EXCL)` or `os.link`.
- **R2-n3.** The trigger is converted from 00:15 UTC once, at registration time. On a DST-observing host, the daily local-time trigger then drifts by ±1 h across DST changes. This host (`Korea Standard Time`) has no DST, so it has no effect here.
- **R2-n4.** `main()` runs `ledger.initialize()` before `_resolve_cli_date(args.date)`, and before `nul_guard`/`disk_alert` values are range-checked (inside `ingest_date`). An invalid `--date` therefore creates or initializes the Zone B ledger DB before failing. No vault files are written in that case. `$UvPath` is also interpolated unquoted, so a custom `-UvPath` containing spaces would break the action. The default `uv` is fine.

---

## 6. Spec Conformance Summary (`plans/tasks/T0_06_prospective_vault_ingestor.md`)
- §4.1 policy YAML: byte-equivalent to the spec block.
- §4.2/§4.3 signatures: present. `ProspectiveIngestor.__init__` adds keyword-only extensions (`zone_map`, `nul_threshold`, `endpoints`, `manifest_file`) with backward-compatible defaults.
- §5.1 atomic `<target>.tmp.<pid>`, ZSTD, flush, fsync, NUL scan (≥512 B) plus PyArrow metadata/table/row-count verification before `os.replace`: verified.
- §5.2 capacity alert, ledger `VAULT_CAPACITY_ALERT`, offload hook, and raising at zero free space: verified, now including the CLI path.
- §5.3 public endpoints only, with no key, signature or netrc auth: verified.
- §5.4 `captured_at_utc` plus `data_min/max_event_time_ms` per partition manifest entry: verified.
- §6 `MISSING_REMOTE_DATA` with no empty partition: verified.
- §7 required tests: all 5 present and passing.
- §4 scheduler: `00:15 UTC` daily, `quant_eval`, S4U/Limited, `uv run python -m evaluation.prospective.binance_ingestor --date yesterday` under `PYTHONUTF8=1`: verified executable.

## 7. Verdict
**PASS.** `blocker_count = 0`, `major_count = 0`, and all three mandatory commands exit `0`. The MINOR and NIT items in §5 are recommended follow-ups and do not block merge. Cross-family attestation (`google` implementer → `anthropic` reviewer) is issued in `reviews/T0_06.attest.json`.
