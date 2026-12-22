---
task_id: T3_07
commit_sha: d900b7e4c14d898038ba7fe7ff94b130b355d9ad
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: FAIL
blocker_count: 0
major_count: 2
minor_count: 4
---

# T3_07 cross-family review: Attempt 2 (`d900b7e`)

Verdict **FAIL**

- blocker_count = 0
- major_count = 2 (A2-M1, A2-M2)
- minor_count = 4 (A2-m1 to A2-m4)
- nit_count = 7 (A2-n1 to A2-n7)

Reviewed `d900b7e4c14d898038ba7fe7ff94b130b355d9ad` (on `05f9d6b`) against `main`. Implementer: OpenAI / codex gpt-6-luna. Reviewer: Anthropic / claude-opus-5-5 (Claude CLI; it continues an antigravity draft that ran out of quota). The Attempt 1 review is in git history (`c1b1f21`). No attestation is issued (`major_count > 0`).

How this audit was run:
- It was read-only, and owned files in the worktree were not modified.
- The preserved antigravity draft was used only as a checklist. Every claim in it was re-run, and where results differ (the guard-removal tally) this review reports its own numbers.
- Behavioral probes ran under a fresh `tempfile.mkdtemp()` directory (`t307probe_*`).
- The guard-removal pass ran in a scratch copy of `collaboration/`, `tests/{__init__,conftest}.py`, `tests/unit/{__init__,test_rclone_storage}.py` and `scripts/setup_rclone_zones.ps1`, imported via `PYTHONPATH`. `__file__` confirmed that the scratch `vault_offload.py` was the module imported. Each mutant was applied alone, `pytest -q -x` was run, and the file was restored. The baseline before and after was `16 passed`.
- Storage rule followed: no real `rclone` call, no remote, no Google Drive, no `G:`, and no rclone config or token was read. The default-runner probe used a fake `rclone.bat` under the tmp dir, prepended to `PATH`. Before the call, the probe asserted that `shutil.which("rclone")` resolved to the fake. `scripts/setup_rclone_zones.ps1` was parse-checked only and never executed.
- Before any probe ran, the process list showed no leftover T3_07 mutation processes. The only pytest running belonged to a different worktree.
- The implementer's guard-removal report (51 killed, 0 survived) was not relied on. The independent pass found 5 survivors, 4 of them safety-relevant.

## Gate and command outputs (actual)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_rclone_storage.py -q` | `16 passed in 3.78s`, exit 0 |
| `uv run mypy --strict <3 modules + test>` | `Success: no issues found in 4 source files`, exit 0 |
| `uv run python tools/dev_gate.py --task T3_07` | checks 1–7 `[ OK ]`, `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` | the 7 owned paths plus `reviews/T3_07_review.md` |
| `git diff --check main...HEAD` | exit 0, no output |
| PowerShell `Parser::ParseFile(scripts/setup_rclone_zones.ps1)` | `errors=0` |
| `crypto_research` | HEAD `59e13d6`, `status --porcelain` 0 lines |
| `GenomicWQB` | HEAD `2f57dd2`, `status --porcelain` 0 lines |

## Attempt 1 findings: closure table

| ID | Attempt 1 finding | Status | Evidence (this review) |
|---|---|---|---|
| B1 | Offload follows NTFS junctions; uploads and deletes outside files | **CLOSED** | A real `mklink /J vault\junc outside` (rc 0) gives `ValueError: vault contains a reparse directory`, `uploads []`, and `secret.parquet` is kept. A nested junction (`vault\a\b\j`) is refused the same way, and a vault root that is itself a junction gives `vault_root must be a regular, non-reparse directory`. There is no over-refusal: a vault reached through a junction *ancestor* offloads `2024/01/d.parquet` and deletes it. A real symlink cannot be created on this host (`WinError 1314`). The file-symlink path is covered by the `is_symlink`/`S_ISREG` checks and a monkeypatched test. The mutants V-root-reparse, V-dir-reparse, V-file-reparse and V-containment are all killed. |
| B2 | Uploads and deletes `prospective_manifest.jsonl` and `*.tmp.<pid>` | **CLOSED** | The allow-list is `*.parquet`. Probe vault: `uploads ['UPPER.PARQUET','p.parquet']`. Kept: `prospective_manifest.jsonl`, `offload_manifest.jsonl`, `x.parquet.tmp.1234`, `q.parquet.tmp`, `y.tmp`, `z.sqlite`, `w.db-wal`, `a.json`, and the directory `dir.parquet`. This matches `vault_storage.atomic_write_parquet_to_vault`, which writes `<name>.parquet.tmp.<pid>` and then `os.replace`s it to `*.parquet`. V-allowlist is killed. |
| M1 | ZONE_A accepts Zone B `config_path` | **CLOSED** for the original scenario; a variant remains as A2-m1 | `zones/zone_b/rclone_zone_b.conf` for ZONE_A gives `ZoneAccessDeniedError: rclone config is not permitted for ZONE_A`. A Zone B `remote_root` for ZONE_A is rejected (tested). Duplicate config paths give `distinct`. R-config-owner, R-remote-root and R-distinct are killed. A `..` variant gets past the substring check (A2-m1). |
| M2 | `copyto` without `--immutable` | **CLOSED** | `--immutable` is in the `copyto` argv (`rclone_client.py:156`), and the test asserts it. R-immutable is killed. |
| M3 | Child env replaced by `{PYTHONUTF8: 1}` | **CLOSED** | Real `subprocess.run` against a fake `rclone.bat` on `PATH` printed `SYSTEMROOT=C:\WINDOWS`, `PATH` set, `TEMP=C:\Users\…\Temp` and `PYTHONUTF8=1`. Its argv tail was `['version', '--config=C:/QuantResearchOS/zones/zone_a/rclone_zone_a.conf']`. R-env is killed. |
| M4 | §7 tests partial | **CLOSED** in substance; naming is open as A2-m4 | The `.ps1` test runs `Parser::ParseFile` for real and fails (not skips) without `powershell.exe`. Backoff is asserted as `[2.0]` and `[2.0, 4.0]`. The LRU test touches the older entry and asserts that the untouched one is evicted (C-touch-on-hit killed). The offload success test asserts the ledger row, the manifest line, the deletion and the preserved non-allow-listed files. |
| M5 | 27/31 guards survive removal | **NOT CLOSED** → A2-M2 | Independent pass: 56 mutants, **51 killed, 5 survived**. Four survivors are safety guards: V-client-zone, V-receipt-bytes, V-receipt-complete and V-identity-time. The fifth, V-allowlist-case, errs toward refusing (A2-n7). |
| m1 | Download writes partial or unverified data to `local_dest` | **CLOSED** | Downloads go to a `mkstemp` sibling, are verified, then `os.replace`d; the temp file is unlinked on `BaseException`. R-download-hash and R-download-temp-cleanup are killed. |
| m2 | No subprocess timeout | **CLOSED**; the default value is A2-m2 | `timeout=self.timeout_sec` is passed. `TimeoutExpired` propagates and is not retried. R-timeout is killed. |
| m3 | SQLite guard was suffix-only and remote-only | **CLOSED** | Local and remote names are both checked against `.sqlite`, `.sqlite3` and `.db`, plus the `-wal`, `-shm` and `-journal` sidecars. R-remote-sqlite and R-local-sqlite are killed. |
| m4 | Whole-file `read_bytes()` | **CLOSED** | All three modules hash in 1 MiB chunks. |
| m5 | Eviction deletes foreign files; `put` is not atomic | **CLOSED** | Only `[0-9a-f]{64}` names are evicted (C-foreign-evict killed). `put` writes to `<digest>.tmp.<pid>.*`, verifies, then calls `os.replace`; the `finally` cleans up (C-temp-verify and C-temp-cleanup killed). |
| m6 | Retry on a bare `"429"`/`"403"` substring | **CLOSED** | The regex is anchored to `Error 429`, `429 Too Many Requests`, `(user)rateLimitExceeded` and `Error 403: … rate`. An ordinary failure makes 1 call (R-retry-always killed). |

Attempt 1 NITs:
- n1 is closed: local paths go through `resolve()`.
- n2 is closed: `encoding="utf-8"` is used.
- n3 is still open (A2-n5).
- n4 is partly closed: `vault_offload` uses `AppendOnlyLedger | None` and `core.contracts.ZoneId`, but `rclone_client` keeps a local `Literal`.
- n5 is closed: the script has a doc comment.

## Ledger recording (check 2): verified
- It uses the real `AppendOnlyLedger.append_event` with `event_type="VAULT_PARTITION_OFFLOADED"` and `spec_hash` equal to the file SHA-256 (V-spec-hash and V-ledger-append killed).
- A Zone A ledger raises `vault offload ledger and client must both use Zone B` (V-ledger-zone killed). Missing metadata is refused before any upload (V-metadata killed).
- A real `RcloneDriveClient("ZONE_A")` together with a Zone B ledger is refused with `targets []` and the local file kept. A real `ZONE_B` client together with a Zone B ledger uploads to `zone_b_vault_gdrive:r/v.parquet`, writes `rows 1` and deletes the local file.
- The order is: upload (the client verifies remote SHA-256 and bytes), receipt check, ledger, manifest write, fsync, unlink. The test asserts this sequence. V-unlink-before-upload, V-manifest-write, V-fsync and V-no-unlink are killed.
- A ledger failure leaves the local file in place (tested).
- Two files with the same content at different paths give 2 rows. The same path and content again gives no new row (V-identity-path killed).
- Probe: a crash at `unlink`, after the ledger and the manifest, leaves the file present. A re-run with a *different* timestamp gives `rows 1` and deletes the file. The test suite does not pin this behavior (V-identity-time survives, see A2-M2).
- `ledger=None` writes the manifest only (`manifest lines 1`, tested).

## SHA-256 cache (check 3): verified
- Every hit is re-hashed. A corrupt or partial entry is deleted and `None` is returned (C-corrupt-drop killed).
- Writes are atomic: copy to a temp file, verify, `os.replace`. The temp file is removed on failure.
- LRU uses atime, refreshed with `os.utime` on each hit and put. Foreign files are never evicted. An entry larger than capacity is refused.

---

## BLOCKER

None.

---

## MAJOR

### A2-M1: Vault offload accepts a non-Zone B client when `ledger=None`, and treats a client with no `zone` as Zone B
- **Where**: `collaboration/storage/vault_offload.py:44-47`.
- **Cause**:
  - The client-zone check runs only inside `if ledger is not None:`.
  - The check reads `getattr(rclone_zone_b, "zone", ZoneId.ZONE_B)`, so a client with no `zone` attribute is assumed to be Zone B. That is a silent fallback to the permissive value (AGENTS §4.8).
- **Reproduction** (tmp vault, real `RcloneDriveClient` with an injected runner, no network):
  ```
  offload_old_vault_partitions(vault, RcloneDriveClient("ZONE_A", cfg, cmd_runner=fake))
  -> OK ['...\\zm\\vault\\v.parquet']
     copyto target ['zone_a_gdrive:r/v.parquet']   local deleted True
  offload_old_vault_partitions(vault2, NZ(), ledger=<Zone B ledger>, timestamp=..., ...)   # NZ has no .zone
  -> OK ['...\\nz\\vault\\n.parquet']   uploads ['n.parquet']   local False
  ```
- **Impact**:
  - A prospective or sealed vault partition is copied into the Zone A (own-development) Drive, and the only local copy is then deleted.
  - 07 §5 says "봉인 및 prospective evaluation 자료는 별도 계정/권한 저장 영역" (sealed and prospective-evaluation material goes in a separate account/permission storage area). Spec §5.2 requires zone separation.
  - A Zone A client with a Zone A config and remote root passes every check in `RcloneDriveClient`, so nothing else catches it.
  - The test suite does not detect it: V-client-zone survives (A2-M2).
- **Required fix**:
  - Before any walk or upload, and regardless of `ledger`, require the client's `zone` to equal `ZoneId.ZONE_B`. Raise when the attribute is missing; no default.
  - Optionally also require `receipt["remote_path"]` to start with the Zone B remote root.
  - Add tests: a ZONE_A `RcloneDriveClient` (injected runner) is refused with `ledger=None`, and a client without `zone` is refused. Each must assert that nothing was uploaded and the local file is kept.

### A2-M2: 4 offload safety guards stay green when removed (independent pass: 51/56 killed)
Each mutant was applied alone in the scratch copy, then `pytest tests/unit/test_rclone_storage.py -q -x` was run. The baseline was `16 passed`, both before the pass and after the last restore.

| ID | Guard (file:line) | Mutation | Result |
|---|---|---|---|
| V-client-zone | client half of the zone check, `vault_offload.py:46` | `ledger.zone != ZONE_B or client_zone != ZONE_B` → `ledger.zone != ZONE_B` | **SURVIVED** (`16 passed`) |
| V-receipt-bytes | receipt byte-size check, `vault_offload.py:86` | `or receipt.get("bytes") != path.stat().st_size` → `or False` | **SURVIVED** (`16 passed`) |
| V-receipt-complete | receipt completeness check, `vault_offload.py:87` | `or receipt.get("complete") is not True` → `or False` | **SURVIVED** (`16 passed`) |
| V-identity-time | idempotency identity, `vault_offload.py:100` | add `{timestamp}` to `identity` | **SURVIVED** (`16 passed`) |

- **Why these matter**:
  - V-receipt-bytes and V-receipt-complete guard spec §5.3: no local delete before remote `sha256` **and** `bytes` are verified. The guards do work today (probe: wrong `bytes`, `complete: False` and a missing `complete` each raise `Remote verification receipt is incomplete`, and the local file is kept). But the only receipt test (`Client(True)`) breaks the sha256 alone, so a regression that drops either check would let a local file be deleted with no test failing.
  - V-identity-time: the "same file twice gives no duplicate" test re-runs with the *same* timestamp. A refactor that puts the timestamp into the idempotency key would therefore pass, yet a T0_06 callback re-run after a crash (which always carries a new timestamp) would append a duplicate `VAULT_PARTITION_OFFLOADED` row to an append-only ledger.
  - Note: the preserved draft listed "identity with time" as killed. With the mutation above it survives in this pass.
- **Required fix**: add these tests:
  - (a) A receipt with the correct sha but the wrong `bytes`, and (b) a receipt with `complete` False or missing. Each must assert `RuntimeError`, no ledger row, no manifest line, and the local file kept.
  - (c) The idempotency re-run uses a different `timestamp` and asserts the row count is unchanged.
  - (d) The client-zone tests from A2-M1, which kill V-client-zone.

The other 51 mutants were killed:
- rclone_client (22): zone literal, mode, config ownership, remote-root prefix, distinctness, mount, which/winget, env, timeout kwarg, `--immutable`, remote abs/`..`, remote SQLite, local SQLite, retry never, retry always, exponential backoff, local hash, remote hash, remote size, size-parse fallback, download hash, download temp cleanup, `--config` on every call.
- ssd_cache (11): `max_bytes`, digest format, corrupt drop, source hash, oversize, corrupt existing entry, temp verify, touch on hit, foreign eviction, no eviction, temp cleanup.
- vault_offload (18): min-age, root reparse, ledger zone, metadata, dir reparse, allow-list, file reparse, containment, age cutoff, receipt sha, ledger append, spec_hash, identity without path, fsync, manifest write, unlink, unlink before upload.

---

## MINOR

### A2-m1: The config-ownership check is a substring test that `..` can bypass
- **Where**: `collaboration/storage/rclone_client.py:52-55`.
- **Reproduction**: ZONE_A `config_path = "C:/QuantResearchOS/zones/zone_a/rclone_zone_a.conf/../../zone_b/rclone_zone_b.conf"`:
  - With ZONE_B absent from the YAML, it is **accepted** (`-> OK C:/…/zone_a/rclone_zone_a.conf/../../zone_b/rclone_zone_b.conf`).
  - Every call then passes that `--config=…`, which normalizes to `C:\QuantResearchOS\zones\zone_b\rclone_zone_b.conf`.
- **Why MINOR**:
  - With the shipped layout, the distinctness check catches it (`Zone rclone config paths must be distinct`).
  - The `remote_root` pin (`zone_a_gdrive:`) means rclone would look up a section that Zone B's config does not define.
- **Fix**:
  - Normalize first (`os.path.normpath` or `Path.resolve()`).
  - Then require `name == "rclone_zone_a.conf"`, `parent.name == "zone_a"` and `parent.parent.name == "zones"`, and reject any `..` component.
  - Add a negative test.

### A2-m2: A wall-clock 60 s timeout applies to the whole `copyto`
- **Where**: `policies/drive_storage.yaml:9` (`timeout_sec: 60.0`), `rclone_client.py:74,99`.
- **Issue**:
  - `subprocess.run(timeout=60)` kills any transfer that takes longer than 60 s.
  - 07 §5 sizes partitions at "128~512MB". A 512 MB partition needs about 8.5 MB/s sustained to finish in time.
  - Large offloads and downloads therefore raise `TimeoutExpired`. This fails closed (the local file is kept), but the `G:` offload does not work for realistic partition sizes.
- **Fix**:
  - Use rclone's idle timeouts (`--timeout`, `--contimeout`) to catch stalls.
  - Give transfer commands a generous, separate wall-clock limit (or scale it by file size), and keep a short one for `sha256sum` and `size`.

### A2-m3: Ledger event fields are validated only after the immutable upload
- **Where**: `vault_offload.py:48-54` checks only for `None`, while `LedgerEvent(...)` is built at `:101-121`, after the upload.
- **Reproduction**: `timestamp="not-a-time"` gives `uploads before failure ['i.parquet']`, then a pydantic `ValidationError` (timestamp pattern). The local file is kept, but an immutable remote object now exists with no ledger record.
- **Fix**: build and validate a provisional `LedgerEvent`, or validate the metadata fields, before the first upload.

### A2-m4: Three §7 tests do not exist under their required names
- **Where**: `tests/unit/test_rclone_storage.py`.
- **Issue**: spec §7 names three tests that exist under other names:

  | Spec §7 name | Name in the test file |
  |---|---|
  | `test_zone_separation_enforces_distinct_rclone_configs` | `test_zone_separation_checks_config_and_remote_paths` |
  | `test_429_rate_limit_retries_with_backoff_and_verifies_sha256` | `test_429_backoff_and_upload_verification_guards` |
  | `test_vault_offload_never_deletes_local_file_if_remote_verify_fails` | `test_offload_rejects_bad_receipt_age_and_ledger_failure` |

  Running `-k <spec name>` therefore selects nothing, which breaks spec-to-test traceability.
- **Fix**: rename these tests to the §7 names.

## NIT
- **A2-n1** `vault_offload.py:72`: a hard link inside the vault (`S_ISREG`, resolves inside root) to a file elsewhere on the same volume is uploaded. Only the link is unlinked, and the other file survives. Consider rejecting `st_nlink > 1`.
- **A2-n2** `vault_offload.py:104-111`: `timestamp or ""`, `silo or SiloId.CR` and the like are unreachable after the `None` check, but they read like fallbacks. Narrow with `assert` or local variables instead.
- **A2-n3** `rclone_client.py:103-104`: on Windows, `Path("/x").is_absolute()` is `False`. `_remote("/x.parquet")` gives `…_ZoneB_Vault//x.parquet`, and `_remote("C:x.parquet")` is accepted. Reject a leading `/` or `\` and any drive component.
- **A2-n4** `test_rclone_storage.py:224-245`: the M3 test monkeypatches `subprocess.run` instead of running a fake executable. It still detects env replacement (R-env killed), and this review confirmed the behavior with a fake `rclone.bat`.
- **A2-n5** `policies/drive_storage.yaml:3`: no module reads `local_ssd_cache_max_gb` (carried over from n3).
- **A2-n6** `vault_offload.py:62-65`: one reparse directory anywhere aborts the whole offload run. This fail-closed behavior is acceptable, but document it so operators know why `G:` space is not freed.
- **A2-n7**:
  - `vault_offload.py:70`: removing `.lower()` (V-allowlist-case) survives, because no test uses an upper-case `.PARQUET`. Without it the offload would refuse more files, not fewer, so this is not a safety guard; add a case only if case-insensitive matching is intended.
  - On a re-run after a crash at `unlink`, the manifest receives a second record for the same path, because the manifest is written before `unlink`. Consider deduplicating by `(path, sha256)`.

## Conformant (verified)
- No `mount` is invoked anywhere, and the guard is tested.
- `--config=<zone conf>` is passed on every call, and argv is a list.
- Upload verifies remote sha256 and bytes before returning `complete: True`. Missing or malformed size output fails closed.
- Non-zero rclone exits raise `RuntimeError` carrying the stderr. Retry exhaustion raises. `TimeoutExpired` propagates.
- No skips, no loosened tolerances, no swallowed exceptions. The `except BaseException` in `selective_download` re-raises after cleanup.
- `setup_rclone_zones.ps1` parses with 0 errors, uses no `&&` or heredoc, contains no credentials and does not run OAuth.

## Required for PASS
1. A2-M1: enforce the client zone unconditionally, with no default, and add the tests.
2. A2-M2: kill V-client-zone, V-receipt-bytes, V-receipt-complete and V-identity-time with focused tests.
3. Fix the MINORs (A2-m1 to A2-m4) in the same pass; this is recommended, not required.
