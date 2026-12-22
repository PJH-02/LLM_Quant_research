---
task_id: T3_07
commit_sha: 3d98fe8604db4d5d7538c2a736e8c9d2df9f3a8e
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 1
---

# T3_07 cross-family review: Attempt 3 (`3d98fe8`)

Verdict **PASS**

- blocker_count = 0
- major_count = 0
- minor_count = 1 (A3-m1)
- nit_count = 6 (A3-n1 to A3-n6)

Reviewed `3d98fe8` (bounded repair on top of the Attempt 2 FAIL review `677f0da`, which covered implementation `d900b7e`) against `main`. Implementer: OpenAI / codex gpt-6-luna. Reviewer: Anthropic / claude-opus-5-5 (Claude CLI). The Attempt 1 review (`c1b1f21`) and the Attempt 2 review (`677f0da`) are in git history.

How this audit was run:
- It was read-only. `git status --porcelain` was empty at the start and stayed empty until this file was written.
- The implementer's guard-probe report (`t3_07_attempt3_guard_probe.md`) was not relied on.
- A fresh mutation pass ran in a scratch copy: `collaboration/`, `tests/{__init__,conftest}.py`, `tests/unit/{__init__,test_rclone_storage}.py` and `scripts/setup_rclone_zones.ps1`, imported via `PYTHONPATH`. `__file__` confirmed the scratch module was the one imported.
  - Each mutant was applied alone, `pytest -q -x -rf` was run, the first failing test name was recorded, and the file was restored.
  - The baseline was `30 passed` before the pass and after the last restore.
- Behavioral probes ran under a fresh `tempfile.mkdtemp()` directory (`t307probe_*`), which was deleted afterwards. Junctions were unlinked with `rmdir` before deletion.
- Storage rule followed:
  - No real `rclone` was run, and no remote, Google Drive, `G:` or rclone config/token was touched.
  - The default-runner probe used a fake `rclone.bat` in the tmp dir, prepended to `PATH`. Before the call, the probe asserted that `shutil.which("rclone")` resolved to the fake.
  - `scripts/setup_rclone_zones.ps1` was parse-checked only and never executed.

## Gate and command outputs (actual)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_rclone_storage.py -q` | `30 passed in 1.20s`, exit 0 |
| `uv run mypy --strict <3 modules + test>` | `Success: no issues found in 4 source files`, exit 0 |
| `uv run python tools/dev_gate.py --task T3_07` | checks 1–7 `[ OK ]`, `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` | the 7 owned paths plus `reviews/T3_07_review.md`, exit 0 |
| `git diff --name-only 677f0da 3d98fe8` | `rclone_client.py`, `ssd_cache.py`, `vault_offload.py`, `policies/drive_storage.yaml`, `tests/unit/test_rclone_storage.py`: the 5 paths allowed by the ticket |
| `git diff --check main...HEAD` | exit 0, no output |
| PowerShell `Parser::ParseFile(scripts/setup_rclone_zones.ps1)` | `errors=0` |
| `crypto_research` | HEAD `59e13d6`, `status --porcelain` 0 lines |
| `GenomicWQB` | HEAD `2f57dd2`, `status --porcelain` 0 lines |
| `pytest -k <each §7 name>` | each of the 5 §7 names gives `1 passed, 29 deselected` |
| grep for `skip`/`xfail`/`approx`/`except ` in the test file | no matches |
| Other consumers of `drive_storage.yaml` / `RcloneDriveClient` / `offload_old_vault_partitions` | none outside `collaboration/storage` and the test, so replacing `timeout_sec` with `timeouts:` breaks no caller |

## Attempt 2 findings: closure table

| ID | Attempt 2 finding | Status | Evidence (this review) |
|---|---|---|---|
| A2-M1 | Offload accepts a non-Zone B client when `ledger=None`; a missing `zone` defaults to Zone B | **CLOSED** | `vault_offload.py:44-46` reads `getattr(…, "zone", None)` and checks it against `ZoneId.ZONE_B` before validating the root, walking or uploading. Probes are listed below the table. Test: `test_offload_refuses_non_zone_b_or_zone_less_clients_before_side_effects`. |
| A2-M2 | 4 safety guards survive removal | **CLOSED** | All four are now killed, each by a named test: V-client-zone by `test_offload_refuses_non_zone_b_or_zone_less_clients_before_side_effects`; V-receipt-bytes by `test_offload_receipt_bytes_and_completion_each_fail_closed[wrong-bytes]`; V-receipt-complete by `…[complete-false]`; V-identity-time by `test_offload_ledger_idempotency_distinct_files_and_zone_guard`, which now re-runs with timestamp `2026-12-22T01:00:00Z`. Two extra variants are also killed by the zone test: V-client-zone-default (restoring the `ZONE_B` default) and V-client-zone-ledger-only (checking only when a ledger is present). |
| A2-m1 | Config ownership is a substring test that `..` bypasses | **CLOSED** | `_normalize_config_path` (`rclone_client.py:91-105`) rejects `..` in the raw parts, normalizes with `ntpath.normpath`, and requires an absolute path ending `zones/<zone_dir>/rclone_<zone_dir>.conf` (case-folded). The Attempt 2 payload is rejected both with the shipped layout and with ZONE_B absent (`rclone config path cannot contain traversal components`; test `test_config_traversal_rejected_even_when_other_zone_is_absent`). Probes also reject: `zones/zone_b/rclone_zone_a.conf`, `zones/zone_a/rclone_zone_b.conf`, `C:/evil/zone_a/rclone_zone_a.conf`, the relative `zones/zone_a/rclone_zone_a.conf`, and the inner `…/zone_a/x/../rclone_zone_a.conf`. Mixed case, backslashes and UNC paths that end in the correct suffix are accepted. |
| A2-m2 | A 60 s wall clock kills large `copyto` | **CLOSED** | `copyto` (upload and download) uses `transfer_wall_sec: 1800.0` and adds `--timeout=5m --contimeout=30s`. `sha256sum` and `size` use `metadata_wall_sec: 30.0` without those flags. 1800 s covers 512 MB at about 0.28 MB/s. A missing `timeouts` mapping raises `TypeError`, a missing key raises `KeyError`, and `inf`/`nan`/`0`/`-1` raise `ValueError: … must be positive`. `TimeoutExpired` propagates from both upload and download, and the download temp file is cleaned up. The fake-`rclone.bat` argv tail for `copyto` was `[…, '--config=C:\QuantResearchOS\zones\zone_a\rclone_zone_a.conf', '--timeout=5m', '--contimeout=30s']`. R-timeout-same, R-timeout-swapped, R-timeout-dropped, R-idle-flag and R-contimeout-flag are killed. |
| A2-m3 | Ledger fields validated only after the immutable upload | **CLOSED** | A provisional `LedgerEvent(...)` is built from the real metadata, path and sha before each upload. The final event is `model_validate`d from it plus the actual receipt. The `or ""` / `or SiloId.CR` fallbacks are gone. Probe: `timestamp="not-a-time"` gives `uploads before failure []` and the local file is kept. The test is parametrized over all 7 fields. V-provisional-unvalidated (`LedgerEvent.model_construct`) is killed by `test_invalid_ledger_event_metadata_fails_before_any_upload[timestamp]`. |
| A2-m4 | Three §7 test names missing | **CLOSED** | `test_zone_separation_enforces_distinct_rclone_configs`, `test_429_rate_limit_retries_with_backoff_and_verifies_sha256` and `test_vault_offload_never_deletes_local_file_if_remote_verify_fails` exist and pass individually with `-k`. |

A2-M1 probes, all with `ValueError: vault offload requires a Zone B client`:
- A real ZONE_A `RcloneDriveClient` (injected runner) with `ledger=None`: `copyto target []`, local file kept, no manifest.
- A real ZONE_A client with a Zone B ledger: nothing uploaded.
- A client without `zone`, both with `ledger=None` and with a Zone B ledger: `uploads []`, local file kept.
- Success path still works: a real ZONE_B client with a Zone B ledger uploads to `zone_b_vault_gdrive:r/v.parquet`, writes `rows 1` and deletes the local file.

Attempt 2 NITs:
- A2-n2 is closed: the fallbacks are replaced by `None` checks plus `assert` narrowing.
- A2-n3 is closed: `/x`, `\x`, `C:x` and `C:\x` are rejected and tested; R-remote-leading-slash and R-remote-drive are killed.
- A2-n6 is closed: a docstring documents the whole-run abort.
- A2-n1, A2-n5 and the duplicate manifest line from A2-n7 remain open; they are carried below as A3-n1 to A3-n3.
- A2-n4 needs nothing further: R-env is still killed, and the real-process check was re-done.

## Attempt 1 protections (regression check): all still hold
- **B1 (junctions)**: a real `mklink /J` in the vault, a nested junction and a junction vault root are all refused, with `uploads []` and the outside `secret.parquet` kept. A vault reached through a junction ancestor still offloads `2024/01/d.parquet`. A real symlink cannot be created on this host (`WinError 1314`). V-root-reparse, V-dir-reparse, V-file-reparse and V-containment are killed.
- **B2 (allow-list)**: `uploads ['UPPER.PARQUET','p.parquet']`. Kept: `prospective_manifest.jsonl`, `offload_manifest.jsonl`, `x.parquet.tmp.1234`, `q.parquet.tmp`, `y.tmp`, `z.sqlite`, `w.db-wal`, `a.json` and the directory `dir.parquet`. V-allowlist is killed.
- **M1, M2, M3**:
  - The Zone B config for ZONE_A is rejected, and so is a Zone B remote root.
  - `--immutable` is on uploads.
  - The fake `rclone.bat` child saw `SYSTEMROOT=C:\WINDOWS`, `PATH`, `TEMP=C:\Users\…\Temp` and `PYTHONUTF8=1`.
- **Ledger order and idempotency**:
  - Order is upload with verify, then ledger, manifest, fsync and unlink (V-fsync and V-unlink-before-upload killed).
  - A ledger failure keeps the file.
  - Two files with the same bytes give 2 rows. A re-run with a new timestamp gives no new row.
  - Crash probe: a failure at `unlink` keeps the file, and the re-run gives `rows 1` and deletes the file.
  - `ledger=None` writes 1 manifest line.
- **Receipt**: wrong `bytes`, `complete: False` and a missing `complete` each raise `Remote verification receipt is incomplete`, and the local file is kept.

## ssd_cache change review
- New `_touch` (`ssd_cache.py:35-43`) stamps the target with `max(time_ns(), newest_entry_atime_ns + 1 ms)`. Eviction now sorts by `st_atime_ns`. `_touch` runs on every hit, on every put of an existing verified entry, and on every new entry before eviction.
- This gives a strict LRU order even with coarse filesystem timestamps. It does not weaken integrity: re-hash on hit, atomic temp-verify-replace, the foreign-file filter and the capacity refusal are unchanged.
- C-touch-on-hit, C-evict-mru, C-foreign-evict, C-corrupt-drop, C-temp-verify and C-temp-cleanup are killed.

## Mutation pass (independent, 77 mutants: 65 killed, 12 survived)
Killed (first failing test recorded for each):
- **Repair targets**: V-client-zone, V-client-zone-default, V-client-zone-ledger-only, V-receipt-bytes, V-receipt-complete, V-identity-time, V-provisional-unvalidated.
- **vault_offload, other guards**: V-min-age, V-root-reparse, V-ledger-zone, V-metadata, V-dir-reparse, V-allowlist, V-file-reparse, V-containment, V-age-cutoff, V-receipt-sha, V-ledger-append, V-spec-hash, V-identity-path, V-fsync, V-manifest-write, V-no-unlink, V-unlink-before-upload.
- **rclone_client**:
  - timeouts and remote paths: R-timeout-same, R-timeout-swapped, R-timeout-dropped, R-idle-flag, R-contimeout-flag, R-remote-leading-slash, R-remote-drive;
  - zone, config and process guards: R-zone-literal, R-mode, R-remote-root, R-mount, R-which, R-env, R-immutable, R-config-flag;
  - path and SQLite guards: R-remote-dotdot, R-remote-sqlite, R-local-sqlite;
  - retry: R-retry-never, R-retry-always, R-backoff-flat;
  - hash, size and download: R-local-hash, R-remote-hash, R-remote-size, R-size-parse, R-download-hash, R-download-temp-cleanup.
- **ssd_cache**: C-max-bytes, C-digest-format, C-corrupt-drop, C-source-hash, C-oversize, C-existing-corrupt, C-temp-verify, C-touch-on-hit, C-foreign-evict, C-no-evict, C-evict-mru, C-temp-cleanup.

Survived, with the effect of each removal on real inputs:

| Mutant | Removal | Effect of removal (probed or traced) |
|---|---|---|
| R-cfg-traversal | `..` pre-check | Redundant: the payload normalizes to `zones\zone_b\rclone_zone_b.conf` and is then rejected by the basename and zone-dir checks. |
| R-cfg-basename | basename clause | Redundant for any Zone B config path, which is still rejected by the zone-dir clause. Only `zones/zone_a/<other>.conf` would become acceptable. |
| R-cfg-zone-dir | zone-dir clause | Redundant for the real Zone B config, which is still rejected by the basename clause. Only `zones/zone_b/rclone_zone_a.conf` would become acceptable. |
| R-cfg-zones-dir | `zones` grandparent clause | No test pins this clause. Removing it would accept `C:/evil/zone_a/rclone_zone_a.conf`. |
| R-cfg-absolute | absolute-path clause | No test pins this clause. Removing it would accept a CWD-relative `zones/zone_a/rclone_zone_a.conf`. |
| R-cfg-substring-revert | primary call replaced by the old substring check | Masked: the distinctness loop also runs `_normalize_config_path` on the client's own zone entry, so the full check still applies. |
| R-distinct | distinctness check | Dead code: per-zone directory and basename rules make paths structurally distinct. |
| R-timeouts-finite | `isfinite` clause | No test pins this clause. Removing it would let `transfer_wall_sec: .inf` silently disable the wall-clock limit, though the rclone idle timeout would still catch stalls. |
| R-timeouts-positive | `<= 0` clause | No test pins this clause. With it removed, zero or negative values raise `TimeoutExpired` at once, so they still fail closed. |
| R-timeouts-required | missing mapping replaced by an injected default | This is a fallback injection, not a removal. A plain removal still fails with `TypeError` on `None[...]`. No test asserts that a missing `timeouts` raises. |
| C-touch-monotonic | `+1 ms` logical clock | LRU tie-break robustness only. The tests do not hit coarse timestamps. |
| C-touch-new-entry | touch before eviction | `mkstemp` and `copyfile` already give the new entry a current atime, and the entry is excluded from eviction anyway. |

No survivor reopens a crossing to the Zone B config file or remote, or enables a local delete without verification. Each guard the Attempt 2 review required is killed by a named test. The survivors are layered redundancy or untested config-validation clauses added for the A2 minors, so they are graded MINOR (A3-m1) and NIT, not MAJOR.

---

## BLOCKER

None.

## MAJOR

None.

## MINOR

### A3-m1: New config-validation clauses have no direct tests
- **Where**:
  - `collaboration/storage/rclone_client.py:74-86`: the timeouts `isfinite`/positive checks and the required `timeouts` mapping.
  - `rclone_client.py:98-102`: the `is_absolute` and `zones` grandparent clauses; the basename and zone-dir clauses are only covered together.
- **Reproduction**: in the scratch copy, R-timeouts-finite, R-timeouts-positive, R-cfg-zones-dir and R-cfg-absolute each stay at `30 passed`. With R-timeouts-finite applied, a config with `transfer_wall_sec: .inf` would be accepted and every `copyto` would run with no wall-clock limit.
- **Fix**: add negative constructor tests for:
  - `transfer_wall_sec`/`metadata_wall_sec` of `.inf`, `.nan`, `0` and `-1`, and a missing `timeouts` mapping;
  - config paths `C:/x/zone_a/rclone_zone_a.conf` (no `zones` parent) and `zones/zone_a/rclone_zone_a.conf` (relative);
  - `zones/zone_b/rclone_zone_a.conf` and `zones/zone_a/rclone_zone_b.conf`, so that the zone-dir and basename clauses are each pinned alone.

  Remove the now-unreachable distinctness check, or keep it with a comment that it is defense in depth.

## NIT
- **A3-n1** (from A2-n1) `vault_offload.py:78`: a hard-linked `*.parquet` inside the vault whose other link is outside is still uploaded, and only the in-vault link is removed. Consider rejecting `st_nlink > 1`.
- **A3-n2** (from A2-n5) `policies/drive_storage.yaml:3`: no module reads `local_ssd_cache_max_gb`.
- **A3-n3** (from A2-n7) `vault_offload.py:150-154`: a re-run after a crash at `unlink` appends a second manifest record for the same `(path, sha256)`. The ledger is idempotent, but the manifest is not.
- **A3-n4** `rclone_client.py:64-70`: constructing any zone's client now validates every zone's `config_path`. A malformed ZONE_C entry makes `RcloneDriveClient("ZONE_A", …)` raise `rclone config is not permitted for ZONE_C`. This fails closed, but the message names the wrong zone for the caller. Say "storage config entry for ZONE_C is invalid".
- **A3-n5** `rclone_client.py:86-87`: a missing `idle` or `connect` raises a bare `KeyError('idle')`, and the duration strings are not validated (rclone would reject them at run time with a non-zero exit). Raise a `ValueError` that names the missing key.
- **A3-n6**: `--config` is now passed in backslash form (`C:\QuantResearchOS\zones\…`). rclone on Windows accepts this. The old `Path.resolve()` symlink normalization in the distinctness check was replaced by pure lexical normalization, so a file symlink `zone_a/rclone_zone_a.conf → zone_b/rclone_zone_b.conf` is no longer detected. Creating one needs elevated privileges on this host, and hard links were never detected.

## Conformant (verified)
- No `mount` is invoked, `--config` is passed on every call, argv is a list, and `--immutable` is on uploads.
- Non-zero rclone exits raise `RuntimeError` with the stderr, retry exhaustion raises, and `TimeoutExpired` propagates from upload and download.
- No skips, no loosened tolerances, no swallowed exceptions. The `except BaseException` in `selective_download` re-raises after cleanup.
- The real `AppendOnlyLedger.append_event` is used with `VAULT_PARTITION_OFFLOADED` and `spec_hash` equal to the file SHA-256. A Zone B ledger and a Zone B client are required.
- `setup_rclone_zones.ps1` is unchanged since Attempt 2 and parses with 0 errors.

## Attestation
`blocker_count == 0` and `major_count == 0`, so an attestation is issued with `uv run python tools/review_attest.py --task T3_07 --implementer-family openai --reviewer-family anthropic` and checked with `--verify`. A3-m1 and the NITs are recommended for a follow-up and do not block the merge.
