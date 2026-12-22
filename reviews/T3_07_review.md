---
task_id: T3_07
commit_sha: 9d1503a5830a3ea0b7ca5b0f7fbed788d56d19fc
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 0
---

# T3_07 Independent Cross-Family Re-Review (Polish `9d1503a`)

Verdict: **PASS**

- `blocker_count = 0`
- `major_count = 0`
- `minor_count = 0`
- `nit_count = 4` (1 new non-blocking test-coverage NIT `A4-n1`, plus 3 user-deferred items: `A3-n2`, `A3-n6`, live `rclone`/Drive/`G:` smoke check)

Reviewed commit `9d1503a5830a3ea0b7ca5b0f7fbed788d56d19fc` (5-item polish on top of Attempt 3 PASS review `6b5bbb8`) against `main`.
- **Implementer**: `openai` (`codex / gpt-6-luna`, medium)
- **Validator**: `google` (`antigravity / gemini-4-neon`, high) — independent model family from `openai` and `anthropic`

Audit methodology:
- Strict read-only inspection of `collaboration/storage/{__init__,rclone_client,ssd_cache,vault_offload}.py`, `policies/drive_storage.yaml`, `scripts/setup_rclone_zones.ps1`, `tests/unit/test_rclone_storage.py`, `reviews/T3_07_review.md`, and `git diff 6b5bbb8..9d1503a`.
- Independent 18-mutant scratch pass and 5 behavioral edge-case probes executed in an isolated temp directory (`tempfile.mkdtemp(prefix="t307_audit_")`) outside the worktree with `PYTHONPATH` targeting the scratch copy (confirmed via `collaboration.storage.rclone_client.__file__`), then deleted.
- Zero live `rclone`, Google Drive, OAuth token/config, or `G:` operations; `scripts/setup_rclone_zones.ps1` was AST-parsed only and never executed.

---

## 1. Polish Closure Table (`6b5bbb8..9d1503a`)

| ID | Polish Requirement | Status | Code / Test / Probe Evidence |
|---|---|---|---|
| **A3-m1** | Direct negative constructor tests independently pinning `transfer_wall_sec`/`metadata_wall_sec` (`inf`, `-inf`, `nan`, `0`, `-1`), missing/non-mapping `timeouts` (`TypeError`), missing `zones` grandparent, relative config path, standalone zone-dir and basename mismatches in a single-zone map, plus defense-in-depth comment on distinctness check | **CLOSED** | `rclone_client.py:80` adds `# Defense in depth: retain uniqueness even if path rules change later.`. `tests/unit/test_rclone_storage.py:55-115` adds `_single_zone_config`, `test_wall_timeout_invalid_values_are_rejected`, `test_timeouts_mapping_is_required`, and `test_single_zone_config_path_clauses_are_pinned`. All 9 independent mutants (`M1-timeouts-isfinite-transfer`, `M1-timeouts-isfinite-meta`, `M1-timeouts-pos-transfer`, `M1-timeouts-pos-meta`, `M1-timeouts-mapping-check`, `M1-cfg-absolute`, `M1-cfg-basename`, `M1-cfg-zonedir`, `M1-cfg-zones-grandparent`) are **KILLED**. |
| **A3-n1** | `vault_offload.py` rejects hard-linked `.parquet` files (`st_nlink > 1`) fail-closed before any upload/ledger/manifest side effect; real `os.link` test asserts `ValueError`, zero uploads, no ledger/manifest writes, both links intact; single-link positive control still offloads | **CLOSED** | `vault_offload.py:80-82` checks `path.lstat().st_nlink > 1` during the pre-upload `os.walk` pass and raises `ValueError(f"vault contains a hard-linked file: {path}")`. `test_offload_rejects_hard_link_before_any_upload_or_write` (`tests/unit/test_rclone_storage.py:164-201`) uses real `os.link`, verifies `uploads == 0`, both links intact (`st_ino` equal, `st_nlink == 2`), empty ledger, no manifest. Mutant `N1-hardlink-check` **KILLED**. Scratch probe `EDGE_HARDLINK_WHOLE_RUN_ABORT` confirmed a vault mixing a normal old `.parquet` and a hard-linked `.parquet` aborts the entire run with zero uploads. Single-link positive controls pass across all offload tests. |
| **A3-n3** | `offload_manifest.jsonl` idempotent on crash-before-`unlink` retry (with `ledger` and `ledger=None`), distinct vault paths with identical bytes produce 2 records, pre-existing non-JSON line (`"keep"`) preserved, execution order test intact, non-empty manifest lacking trailing newline still appends valid JSONL | **CLOSED** | `vault_offload.py:153-179` scans existing manifest lines (ignoring `JSONDecodeError` and non-`dict` values) for `(path, sha256)` match before appending; repairs missing trailing `\n` safely only when `st_size > 0` and final byte `!= b"\n"`; preserves `flush()` + `os.fsync()`. Tests: `test_offload_retry_after_unlink_crash_deduplicates_manifest_and_ledger` (`with_ledger=[False, True]`, lines 204-264), `test_offload_manifest_keeps_distinct_paths_and_repairs_missing_newline` (lines 267-309), `test_offload_success_writes_ledger_then_removes_only_allowlisted_snapshots` (`"keep"` preserved, lines 768, 828-829), `test_offload_order_is_upload_verify_ledger_manifest_delete` (`["upload_verified", "ledger", "manifest", "manifest_fsync", "delete"]`, line 1131). Scratch probes verified 0-byte manifest, partial/corrupt last line without trailing newline + non-dict JSON lines, Windows CRLF manifest (no blank line), and same path with different SHA-256. Mutants `N3-manifest-dedup`, `N3-manifest-path-match`, `N3-manifest-newline-repair` **KILLED** (`N3-manifest-sha-match` noted under `A4-n1`). |
| **A3-n4** | Malformed sibling-zone config entry raises `ZoneAccessDeniedError` naming invalid sibling (`storage config entry for <ZONE> is invalid`), while own-zone errors keep existing wording | **CLOSED** | `rclone_client.py:64-78` catches `ZoneAccessDeniedError` per `candidate_zone`, re-raises unchanged for own `zone`, and raises `ZoneAccessDeniedError(f"storage config entry for {candidate_zone} is invalid") from exc` for sibling zones. Verified by `test_malformed_sibling_config_error_names_sibling` (lines 155-161) and `test_zone_separation_enforces_distinct_rclone_configs` (lines 353, 370, 379). Mutant `N4-sibling-error-msg` **KILLED**. |
| **A3-n5** | Missing `timeouts.idle` or `timeouts.connect` raises `ValueError` naming missing key (never bare `KeyError`); invalid duration strings (`""`, `"0s"`, `"0m0s"`, `"-5s"`, `"abc"`, `"5d"`, `None`/`int`/`bool`) raise `ValueError`; valid compound durations (`"5m"`, `"30s"`, `"1h30m"`, `"500ms"`, `"1.5s"`) accepted and forwarded to `--timeout=` / `--contimeout=` | **CLOSED** | `rclone_client.py:97-108` checks key presence (`ValueError` naming key), type (`str`), `duration_pattern.fullmatch(value)` (`^(?:\d+(?:\.\d+)?(?:ns|us|µs|ms|s|m|h))+$`, also rejecting trailing `\n`), and positive total magnitude (`any(float(amount) > 0 ...)`). Tests: `test_missing_rclone_duration_key_is_value_error`, `test_invalid_rclone_duration_is_value_error`, `test_valid_rclone_durations_pass_through` (lines 117-153). Mutants `N5-missing-key-check`, `N5-duration-pattern`, `N5-duration-positive` all **KILLED**. |

---

## 2. Regression Summary (Attempt 1–3 Protections)

All prior protections remain intact and verified:
- **No `rclone mount`, `--immutable` on uploads, `--config=` on every call**: `rclone_client.py:129-142,222`; covered by `test_zone_separation_enforces_distinct_rclone_configs` and `test_429_rate_limit_retries_with_backoff_and_verifies_sha256`.
- **Unconditional Zone B client check**: `vault_offload.py:44-46` enforces `getattr(rclone_zone_b, "zone", None) == ZoneId.ZONE_B` even when `ledger=None` or client lacks `zone`; covered by `test_offload_refuses_non_zone_b_or_zone_less_clients_before_side_effects`.
- **Junction / reparse directory & file refusal + containment**: `vault_offload.py:48-49,70-71,78-79,83-85`; covered by `test_offload_does_not_follow_ntfs_junction` and `test_offload_rejects_file_reparse_and_resolved_escape`.
- **`.parquet` allowlist & SQLite path rejection**: `vault_offload.py:76`, `rclone_client.py:173-189,215-216,244-261`; covered by offload and download/upload unit tests.
- **Provisional `LedgerEvent` validation before any upload**: `vault_offload.py:92-120`; covered across all 7 required fields by `test_invalid_ledger_event_metadata_fails_before_any_upload`.
- **Strict receipt checks (`sha256`, `bytes`, `complete is True`)**: `vault_offload.py:124-129`; covered by `test_offload_receipt_bytes_and_completion_each_fail_closed` and `test_vault_offload_never_deletes_local_file_if_remote_verify_fails`.
- **`LocalSSDCache` integrity re-hash and monotonic LRU eviction**: `ssd_cache.py` unchanged since `6b5bbb8`; covered by `test_ssd_cache_evicts_lru_and_drops_corrupted_entry` and `test_ssd_cache_rejects_corrupt_atomic_copy_without_leaving_temp`.
- **Test hygiene**: zero `skip`, `xfail`, `approx`, or `except ` patterns in `tests/unit/test_rclone_storage.py`.
- **External repos clean**: `crypto_research` at `59e13d6` (0 dirty lines), `GenomicWQB` at `2f57dd2` (0 dirty lines).

---

## 3. Findings & Deferred Non-Blocking NITs

### BLOCKER
None.

### MAJOR
None.

### MINOR
None.

### NIT (Non-Blocking)
- **A4-n1** (test coverage, non-blocking): In `collaboration/storage/vault_offload.py:164`, the `and record.get("sha256") == digest` half of the `(path, sha256)` manifest deduplication predicate is implemented and confirmed working via behavioral probe (`EDGE_SAME_PATH_DIFF_SHA: OK`), but no unit test exercises re-offloading the same relative path with different content, so mutating that clause to `and True` (`N3-manifest-sha-match`) survives the unit suite. Low risk because vault partitions are immutable (`--immutable`), so a follow-up test is optional.
- **A3-n2** (explicitly deferred by user): `policies/drive_storage.yaml` `local_ssd_cache_max_gb` factory wiring remains untouched (verified absent from `collaboration/storage/*.py`).
- **A3-n6** (explicitly deferred by user): config-file symlink lexical check in `_normalize_config_path` remains untouched.
- **Live environment smoke check** (explicitly deferred by user): live `rclone` / Google Drive / `G:` execution deferred outside this review.

---

## 4. Independent Verification Commands & Outputs

Environment: `PYTHONUTF8=1`, `PYTHONDONTWRITEBYTECODE=1`, `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`.

| # | Command | Exit Code | Exact Output |
|---|---|---|---|
| 1 | `uv run pytest tests/unit/test_rclone_storage.py -q` | `0` | `76 passed in 15.31s` |
| 2 | `uv run mypy --strict collaboration/storage/rclone_client.py collaboration/storage/ssd_cache.py collaboration/storage/vault_offload.py tests/unit/test_rclone_storage.py` | `0` | `Success: no issues found in 4 source files` |
| 3 | `uv run ruff check collaboration/storage tests/unit/test_rclone_storage.py` | `0` | `All checks passed!` |
| 4 | `uv run ruff format --check collaboration/storage tests/unit/test_rclone_storage.py` | `0` | `5 files already formatted` |
| 5 | `uv run python tools/dev_gate.py --task T3_07` | `0` | `[ OK ] 1. validate_dag`, `[ OK ] 2. owned_paths boundary`, `[ OK ] 3a. ruff check`, `[ OK ] 3b. ruff format --check`, `[ OK ] 4. mypy`, `[ OK ] 5. forbidden path/import AST audit`, `[ OK ] 6. external repos clean`, `[ OK ] 7. acceptance / invariant tests`, `GATE PASSED` |
| 6a | `git diff --name-only main...HEAD` | `0` | `collaboration/storage/__init__.py`, `collaboration/storage/rclone_client.py`, `collaboration/storage/ssd_cache.py`, `collaboration/storage/vault_offload.py`, `policies/drive_storage.yaml`, `reviews/T3_07.attest.json`, `reviews/T3_07_review.md`, `scripts/setup_rclone_zones.ps1`, `tests/unit/test_rclone_storage.py` |
| 6b | `git diff --name-only 6b5bbb8..9d1503a` | `0` | `collaboration/storage/rclone_client.py`, `collaboration/storage/vault_offload.py`, `tests/unit/test_rclone_storage.py` |
| 6c | `git diff --check main...HEAD` | `0` | *(empty — no whitespace/conflict issues)* |
| 7 | PowerShell `[System.Management.Automation.Language.Parser]::ParseFile('scripts/setup_rclone_zones.ps1', ...)` | `0` | `PS1_PARSE_ERRORS=0` |
| 8a | `git -C C:\Users\박제형\Desktop\crypto_research rev-parse --short HEAD` & `status --porcelain` | `0` | `59e13d6` *(clean, 0 lines)* |
| 8b | `git -C C:\Users\박제형\Desktop\GenomicWQB rev-parse --short HEAD` & `status --porcelain` | `0` | `2f57dd2` *(clean, 0 lines)* |
| 9 | Independent scratch mutation + edge-case probe (`probe_t3_07.py`, 18 targeted mutants + 5 edge probes) | `0` | Baseline `76 passed in 3.34s`; `17/18` mutants KILLED (`N3-manifest-sha-match` survived -> `A4-n1`); post-restore `76 passed in 3.09s`; all 5 edge probes + test-hygiene + deferred checks `OK` |

---

## 5. Attestation

`verdict == PASS`, `blocker_count == 0`, `major_count == 0`, and `reviewer_family (google) != implementer_family (openai)`. Attestation generated via `tools/review_attest.py` and verified before and after committing `reviews/T3_07_review.md` and `reviews/T3_07.attest.json`.
