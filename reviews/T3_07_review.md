---
task_id: T3_07
commit_sha: 6a76e2fab4344e9b03ac16d214e563f9735a26d9
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: FAIL
blocker_count: 2
major_count: 5
minor_count: 6
---

# T3_07 cross-family review: Attempt 1 (`6a76e2f`)

Verdict **FAIL**

- blocker_count = 2 (B1, B2)
- major_count = 5 (M1–M5)
- minor_count = 6 (m1–m6)
- nit_count = 5 (n1–n5)

Reviewed `6a76e2fab4344e9b03ac16d214e563f9735a26d9` against main `727029b`. Implementer: OpenAI / codex gpt-6-luna. Reviewer: Anthropic / claude-opus-5-5. No attestation is issued (`blocker_count > 0`).

How this audit was run:
- It was read-only.
- Every probe ran under a fresh `tempfile.mkdtemp()` directory or in a scratch copy of the three modules plus the test file. Imports from the scratch copy were confirmed with `__file__`.
- Owned files in the worktree were not modified.
- The rule against touching real storage was followed: no real `rclone` call, no remote, no `G:`, no rclone config or token was read, and the setup script was parse-checked only. It was never executed.

## Gate and command outputs (actual)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_rclone_storage.py -q` | `5 passed in 0.41s` |
| `uv run mypy --strict <3 modules + test>` | `Success: no issues found in 4 source files` |
| `uv run python tools/dev_gate.py --task T3_07` | `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` | exactly the 7 owned paths |
| `git diff --check main...HEAD` | exit 0, no output |
| PowerShell `Parser::ParseFile(scripts/setup_rclone_zones.ps1)` | `errors=0` |
| `crypto_research` | HEAD `59e13d6`, `status --porcelain` 0 lines |
| `GenomicWQB` | HEAD `2f57dd2`, `status --porcelain` 0 lines |

The gate is green. The defects below are behavioral and test-coverage defects that the gate does not see.

---

## BLOCKER

### B1: Offload follows Windows junctions, uploads files from outside the vault to Zone B, then deletes them at their real location
- **Where**: `collaboration/storage/vault_offload.py:32-35`, `:62`.
- **Cause**:
  - `root.rglob("*")` on Python 3.12 descends into NTFS junctions, because `Path.is_symlink()` is `False` for junctions.
  - `path.is_file()` follows the link.
  - No containment check against `root.resolve()` follows.
  - The file is then uploaded through the Zone B client, and `path.unlink()` deletes the target file itself.
- **Reproduction** (tmp only, fake client that returns a correct receipt):
  ```
  vault/                          outside/zone_a_secret.parquet  (mtime=1)
  mklink /J vault\junc outside    -> rc 0
  offload_old_vault_partitions(vault, OkClient())
  uploaded: ['junc/zone_a_secret.parquet', ...]
  outside file exists: False
  ```
- **Impact**:
  - Content from another zone or tree is copied into the Zone B vault remote. That breaks zone isolation (07 §5: "봉인 및 prospective evaluation 자료는 별도 계정/권한 저장 영역", i.e. sealed and prospective-evaluation material goes in a separate account/permission storage area).
  - The file is irreversibly deleted outside `vault_root`.
- **Required fix**:
  - Walk with `os.walk(root, followlinks=False)` or an equivalent.
  - Reject any entry where `is_symlink()` or `is_junction()` is true, on the entry itself and on every ancestor up to the root.
  - Require `path.resolve(strict=True).is_relative_to(root.resolve(strict=True))` before hashing or uploading.
  - Add a test that creates a junction with `_winapi.CreateJunction` (and a file symlink where the OS allows it) and asserts that the outside file is neither uploaded nor deleted.

### B2: Offload uploads and deletes the append-only `prospective_manifest.jsonl` and in-flight `*.tmp.<pid>` files
- **Where**: `collaboration/storage/vault_offload.py:33`.
- **Cause**:
  - The only exclusions are `offload_manifest.jsonl` and names ending in `.tmp`.
  - The read-only ref `evaluation/prospective/vault_storage.py` writes its append-only manifest to `vault_root / "prospective_manifest.jsonl"` (lines 20, 204).
  - It writes temp files as `f"{name}.tmp.{os.getpid()}"` (line 127), which do not end in `.tmp`.
  - Any file in the vault becomes a candidate once its mtime is 14 days old, and that includes the prospective manifest whenever no append happened for 14 days.
- **Reproduction** (tmp only):
  ```
  vault/{prospective_manifest.jsonl, p.parquet, x.parquet.tmp.1234}  (mtime=1)
  uploaded: [..., 'p.parquet', 'prospective_manifest.jsonl', 'x.parquet.tmp.1234']
  prospective manifest exists: False
  ```
- **Impact**:
  - The local append-only prospective manifest is deleted. The next `append_manifest_entry` silently starts a fresh file, which breaks the append-only chain (AGENTS §4.8).
  - The spec says to offload only "냉각 파티션" (cold partitions).
  - Uncommitted temp files are published as immutable snapshots.
- **Required fix**:
  - Offload only cold *partition* files, with an explicit allowlist (e.g. `*.parquet`).
  - Never offload manifest or ledger files (`*.jsonl`, `prospective_manifest.jsonl`, `offload_manifest.jsonl`, `*.sqlite*`, `*.db*`) or temp files matching `*.tmp` or `*.tmp.*`.
  - Add tests for each exclusion.

---

## MAJOR

### M1: Zone config isolation checks only `remote_root`; ZONE_A accepts the Zone B rclone config file
- **Where**: `collaboration/storage/rclone_client.py:47-57`.
- **Spec**: §5.2 says "ZONE_A 클라이언트가 ZONE_B **설정**/리모트에 접근하려 하면 즉시 `ZoneAccessDeniedError`" (if a ZONE_A client tries to reach ZONE_B's **config** or remote, raise `ZoneAccessDeniedError` immediately).
- **Reproduction**:
  - With `ZONE_A.config_path = "C:/QuantResearchOS/zones/zone_b/rclone_zone_b.conf"` and `remote_root = "zone_a_gdrive:x"`, the client constructs without error.
  - Every command then runs with `--config=C:/QuantResearchOS/zones/zone_b/rclone_zone_b.conf`, which uses Zone B's OAuth token.
  - Duplicate config paths across zones are also accepted.
- **Required fix**:
  - Reject a `config_path` that does not belong to the zone, for example by requiring the `zones/zone_a/rclone_zone_a.conf` pattern, or by checking parent and filename against the zone id.
  - Reject configs whose zone `config_path`s are not pairwise distinct after `resolve()`.
  - Add a negative test for each.

### M2: `upload_immutable_snapshot` can overwrite an existing remote snapshot
- **Where**: `collaboration/storage/rclone_client.py:114`.
- **Cause**: `copyto` runs without `--immutable` and without a pre-existence check. 07 §5 says "Snapshot publishing: immutable file upload … overwrites 금지" (overwrites forbidden).
- **Reproduction**: the recorded argv is `['rclone','copyto',<local>,'zone_a_gdrive:x/ledger.bin','--config=…']`, and `--immutable present: False`. A second upload of different bytes to the same `remote_rel_path` replaces the verified object in the Zone B vault.
- **Required fix**:
  - Pass `--immutable`, or run a pre-flight `lsjson`/`sha256sum` and raise when an object exists with a different hash. An identical hash may be treated as idempotent.
  - Add a test asserting the flag or the refusal.

### M3: The real-runner path replaces the whole child environment with `{"PYTHONUTF8": "1"}`
- **Where**: `collaboration/storage/rclone_client.py:83`.
- **Cause**: The child loses `SYSTEMROOT`, `PATH`, `TEMP`/`TMP`, `USERPROFILE`, `LOCALAPPDATA`, `APPDATA` and `HTTPS_PROXY`/`HTTP_PROXY`.
- **Reproduction** (local process only, no rclone):
  - `subprocess.run([sys.executable,'-I','-c','import socket; …'], env={'PYTHONUTF8':'1'})` exits 1 with `Fatal Python error: _Py_HashRandomization_Init: failed to get random numbers`.
  - `cmd /c set` under the same env shows only `COMSPEC, PATHEXT, PROMPT, PYTHONUTF8`.
- **Impact**:
  - Windows CSPRNG and Winsock provider initialization need `SystemRoot`. rclone (Go, TLS) depends on both, as well as on the cache dir and proxy variables.
  - Under the storage rule this was not run against real rclone, but the production default path (`cmd_runner=None`) is at high risk of failing every network operation.
  - That path also has no test at all (see M5: G06).
- **Required fix**:
  - Use `env={**os.environ, "PYTHONUTF8": "1"}`.
  - Add a test that runs the default runner against a fake `rclone` executable under `tmp_path` (prepend it to `PATH` via monkeypatch) and asserts the inherited `SYSTEMROOT`.

### M4: §7 required tests are only partially implemented
- `test_vault_offload_never_deletes_local_file_if_remote_verify_fails` (§7.4: "성공 시에만 정리 및 원장 기록", i.e. clean up and record to the ledger only on success): the success branch is not tested. Removing `path.unlink()` (G30) or `append(entry)` (G29) leaves the suite green. The receipt-mismatch branch (G27) and the age cutoff (G26) are also unexercised.
- `test_setup_rclone_zones_ps1_valid_powershell_syntax` (§7.5: "구문 검증", syntax validation): the test only asserts substrings and never parses. A script with a syntax error passes. **Required**: invoke `powershell.exe -NoProfile -NonInteractive -Command "[System.Management.Automation.Language.Parser]::ParseFile(<path>,[ref]$null,[ref]$e); if($e.Count){exit 1}"` with an argument list (or skip only when `powershell.exe` is genuinely absent, with an explicit reason), and assert exit 0. The script must not be executed.
- `test_429_rate_limit_retries_with_backoff_and_verifies_sha256`: the backoff is never asserted. `base_delay_sec: 0` is used and sleep is a no-op, so G11 (exponential becomes constant) survives. Assert the recorded sleep durations (e.g. `[2.0]`, or `[d, 2d]` for two failures).
- `test_ssd_cache_evicts_lru_and_drops_corrupted_entry`: with `max_bytes=4` and two 4-byte entries, any eviction order passes, so G23 (MRU-evict) survives. Use capacity for 2 entries, touch the older one via `get_verified`, insert a third, and assert that the untouched entry is the one evicted.

### M5: Rejection guards that stay green when removed: 27 of 31 mutants survive
Each mutant was applied one at a time in a scratch copy, then `pytest tests/unit/test_rclone_storage.py`. The baseline is `5 passed`.

| ID | Guard (file:line) | Result |
|---|---|---|
| G01 | zone literal check `rclone_client.py:36` | SURVIVED |
| G02 | `mode == rclone_cli_copy` `:42` | SURVIVED |
| G03 | missing zone cfg `:45` | SURVIVED |
| G04 | remote_root prefix → `ZoneAccessDeniedError` `:57` | KILLED |
| G05 | `mount` prohibited `:65` (§5.1) | SURVIVED |
| G06 | rclone not on PATH → winget `FileNotFoundError` `:70` (§6) | SURVIVED |
| G07 | remote abs / `..` / empty `:88` | SURVIVED |
| G08 | remote `.sqlite`/`.db` `:90` (§5.4) | SURVIVED |
| G09 | non-429/403 error raises immediately `:100` | SURVIVED |
| G10 | retry exhaustion raises `:100` | SURVIVED |
| G11 | exponential backoff `:102` | SURVIVED |
| G12 | local hash precheck `:111` | SURVIVED |
| G13 | size JSON parse error `:121-122` | SURVIVED |
| G14 | remote sha mismatch `:124` | KILLED |
| G15 | remote byte-size mismatch `:125` | SURVIVED |
| G16 | download sha mismatch + unlink `:142` | SURVIVED |
| G17 | cache `max_bytes` validation `ssd_cache.py:14` | SURVIVED |
| G18 | cache digest format `:21` | SURVIVED |
| G19 | `get_verified` drops corrupt entry `:37` (§5.5) | KILLED |
| G20 | `put` source hash `:46` | SURVIVED |
| G21 | `put` oversize `:50` | SURVIVED |
| G22 | `put` replaces corrupt existing entry `:53` | SURVIVED |
| G23 | LRU order (MRU-evict mutant) `:60` | SURVIVED |
| G24 | eviction disabled `:64` | KILLED |
| G25 | offload `min_age_days` validation `vault_offload.py:26` | SURVIVED |
| G26 | offload age cutoff `:35` | SURVIVED |
| G27 | offload receipt verification `:41-46` | SURVIVED |
| G28 | offload manifest/tmp skip `:33` | SURVIVED |
| G29 | ledger append `:61` | SURVIVED |
| G30 | local unlink on success `:62` | SURVIVED |
| G31 | ledger without `append` → `TypeError` `:59` | SURVIVED |

Required fix: add a focused test that fails when each surviving guard is removed. The guards covering §5.1, §5.4, §6, G15, G16, G26, G27 and G30 are spec invariants, and they currently have no regression protection at all.

---

## MINOR

### m1: `selective_download` writes straight to `local_dest`, leaving partial files and overwriting before verification
- **Where**: `rclone_client.py:139-144`.
- **Reproduction**: the runner writes 2 of 4 bytes to the destination and returns rc 1. The result is `RuntimeError: rclone copyto failed: connection reset`, the partial destination is left behind (`True b'da'`), and an existing good `local_dest` is clobbered before the hash check.
- **Fix**: download to a sibling temp path, verify it, `os.replace` it into place, and unlink the temp on any exception. 07 §5 says "미완료 snapshot 읽기 금지" (do not read incomplete snapshots).

### m2: No subprocess timeout
- **Where**: `rclone_client.py:78-84`.
- **Issue**: A hung rclone (stalled OAuth refresh, network) blocks forever. Nothing surfaces.
- **Fix**: pass `timeout=`, configurable in `drive_storage.yaml`, and convert `subprocess.TimeoutExpired` into a raised error (no retry-as-success).

### m3: The SQLite guard is suffix-only and checks only the remote name
- **Where**: `rclone_client.py:90`.
- **Reproduction**: the client accepts `ledger.sqlite`, uploaded as `ledger.bin`. It also accepts the remote names `x.sqlite3`, `x.db-wal` and `x.sqlite-journal`.
- **Fix**: check both the local and remote names against `.sqlite`, `.sqlite3`, `.db`, and the `-wal`/`-shm`/`-journal` sidecars. Optionally sniff the `SQLite format 3\0` header.

### m4: Whole-file `read_bytes()` for hashing
- **Where**: `rclone_client.py:110,141` and `vault_offload.py:37`.
- **Issue**: Partitions of several GB on the 15.7 GB host risk OOM.
- **Fix**: stream the hash in chunks, as `ssd_cache._hash` already does.

### m5: Cache eviction deletes any file in `cache_root`, and `put` is not atomic
- **Where**: `ssd_cache.py:57-65`.
- **Reproduction**: a foreign `cache/README` file was evicted (`foreign file in cache root survives: False`).
- **Issue**: `shutil.copyfile` writes straight to the final content path. A concurrent `get_verified` sees a partial file, hashes it as a mismatch, and unlinks the file another process is writing. On Windows that raises `PermissionError`.
- **Fix**:
  - Evict only names matching the 64-hex digest pattern.
  - Copy to `<digest>.tmp.<pid>`, verify the hash, then `os.replace` it into place.

### m6: Retry classification is a raw substring match on `"429"`/`"403"` over all of stderr and stdout
- **Where**: `rclone_client.py:100`.
- **Reproduction**: a `directory not found` error for `p_20240429.parquet` was retried (2 attempts).
- **Fix**: match rclone's HTTP status patterns, e.g. `Error 429`, `rateLimitExceeded`, `userRateLimitExceeded`, `Error 403: … rate`, and not bare digits.

## NIT
- n1: `rclone_client.py:79`: no `--` end-of-options marker before positional paths. A relative local path beginning with `-` would be parsed as a flag. `--config` is appended last, so it still wins. Resolve local paths to absolute paths, or insert `--`.
- n2: `rclone_client.py:80-81`: `text=True` without `encoding="utf-8"` decodes rclone output with the parent's locale codepage when the parent lacks `PYTHONUTF8`.
- n3: `policies/drive_storage.yaml:3`: `local_ssd_cache_max_gb` is not consumed anywhere. `LocalSSDCache` takes `max_bytes` only.
- n4: `vault_offload.py:24`: `ledger: Any` instead of the spec's `AppendOnlyLedger` type. `ZoneId` is redefined locally instead of reusing the shared definition.
- n5: `scripts/setup_rclone_zones.ps1`:
  - Static read: there are no credentials and no remote or destructive commands. `New-Item -Directory -Force` is non-destructive.
  - It is PS 5.1-compatible, with no `&&`, ternary, `??` or heredoc.
  - It prints the `rclone config --config` commands rather than running install or OAuth. That is acceptable, but the doc comment should state it.

## Conformant items (verified)
- No `mount` subcommand is invoked anywhere, and the guard exists (untested; see G05).
- `--config=<zone conf>` is passed on every call, and argv is a list (no shell string).
- `remote_root` prefix pinning rejects `zone_b_vault_gdrive:` for ZONE_A (G04 killed).
- Upload verifies remote sha256 **and** bytes before it returns `complete: True`. A missing or empty `sha256sum` output fails closed.
- Offload deletes only after the receipt check, the fsynced manifest append and the ledger append. A raised `DriveIntegrityError` preserves the local file (tested).
- `get_verified` re-hashes on every hit and drops corrupt entries (tested). LRU ordering works when probed directly with distinct timestamps (`a kept True, b kept False`), but it is not tested (G23).
- Missing rclone raises `FileNotFoundError` with the `winget install Rclone.Rclone` hint (code-read; untested).
