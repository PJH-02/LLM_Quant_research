---
task_id: T0_05
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# T0_05 Windows Zone A/B/C Isolation & NTFS ACL — Attempt 3 Third-Family Review

Audited Attempt 3 commit `cd84384b6fb9ece4afe2598665226b4e27cb96b7` (`openai` / `codex`) on branch `PJH/t0-05-zones` against `main` (`7e07c5d0d08f9e5dae45f1511a6c51fa937fd129`) as independent third-family reviewer (`google` / `antigravity` / `gemini-4-neon`).

## Findings

No BLOCKER or MAJOR findings. All three BLOCKERs and one MAJOR from Attempt 2 review are resolved and independently verified:

1. **BLOCKER 2 Resolved (`scripts/verify_zone_acl.ps1`)**:
   - Enforces exact local principal identity (`$ComputerName\$Owner`) plus `NT AUTHORITY\SYSTEM` (`SYSTEM`) and `BUILTIN\Administrators` (`Administrators`), rejecting foreign-domain same-name principals (`OTHERDOMAIN\quant_dev` both solo and extra) and unqualified local owner names (`quant_dev`).
   - Uses strict ACE syntax matching (`^(?<id>[^:]+):(?<flags>(?:\((?:OI|CI|I|DENY)\))*)\((?<right>F|M|N)\)$`) with duplicate-flag rejection, blocking malformed tokens (`Everyone:(DENY)(junk)`, `(CI,M,OI)`, `(OI)(OI)(CI)(M)`, `(DENY)(N)`, `(DENY)` without right).
   - Permits explicit denies only for the two other local zone accounts (`$ComputerName\$account`), rejecting grant-defeating denies (`Everyone`, `NT AUTHORITY\SYSTEM`, `BUILTIN\Administrators`, `<owner>`, `BUILTIN\Users`, `NT AUTHORITY\Authenticated Users`, foreign accounts).
   - Under `-Recurse`, checks both child directories and child files (`Get-ChildItem -LiteralPath $dir -Recurse -Force`), verifying complete required grants, exact rights (`M` for owner, `F` for SYSTEM/Administrators), zero extra allow principals, rejection of `(OI)`/`(CI)` on files, rejection of `(I)` on roots, and clean handling of empty directories.
2. **BLOCKER 4 Resolved (`core/zones.py`)**:
   - `load_zone_config` resolves `override_root` to `override_anchor = _norm(override_root)` and validates all resolved zone roots and resolved children (including remapped `ZONE_B.sealed_vault`) stay strictly within `override_anchor` and their own resolved zone root (`external_vault_anchor=None` under override).
   - `assert_zone_boundary` binds access strictly to immutable load-time `_root_anchor` (and `_external_vault_anchor` exclusively for non-override `ZONE_B.sealed_vault`), rejecting both pre-load and post-load Windows Directory Junction redirections (verified with `_winapi.CreateJunction` without admin privileges).
3. **BLOCKER 5 Resolved (`core/zones.py`)**:
   - Implements `utf-8-sig` format-aware parsing for JSON (`json.loads`), YAML (`yaml.safe_load`), TOML (`tomllib.loads`), INI/CFG/CONF (`configparser.ConfigParser` with sectionless fallback and `inline_comment_prefixes=("#", ";")`), and text/script/env files with quote-aware inline `#` stripping.
   - Detects split multiline JSON/YAML/TOML/INI credentials, YAML block scalars, YAML anchors, nested mappings/sequences, and BOM-prefixed files; accepts benign inline comments (`WQB_REGION: KR # BINANCE_API_KEY=example`); fails closed with `PolicyViolationError` on malformed syntax, non-UTF-8/UTF-16 files, unreadable files, non-regular files, and unreadable/missing `scan_dir`.
4. **MAJOR 1 Resolved (`tests/unit/test_zone_isolation.py`)**:
   - `test_assert_zone_boundary_blocks_symlink_escape` skips only on `OSError` with `winerror == 1314` or `errno.EPERM` (verified `NotImplementedError` and `OSError(EIO)` propagate).
   - Zero `Path.resolve()` calls against host `C:/QuantResearchOS/` or `G:/` paths.
5. **Baseline Invariants Verified**:
   - Canonical imports (`core.contracts.ZoneId`, `core.exceptions.ZoneAccessDeniedError`, `core.exceptions.PolicyViolationError`).
   - `policies/zones.yaml` matches `T0_05` §4.1 schema and defaults.
   - `scripts/bootstrap_zones_windows.ps1` enforces Administrator check (`exit 1`), container checks (`-PathType Container`), required Zone B `sealed_vault`, recursive `/reset /T /C /Q`, `/inheritance:r`, exclusive allowlist grants, optional `-ApplyDeny`, post-bootstrap `verify_zone_acl.ps1 -Recurse`, zero PowerShell AST parse errors, and no `<<`, `&&`, or `||`.

### Minor / Informational Notes (Non-Blocking)
- Under `-Recurse`, `scripts/verify_zone_acl.ps1` requires `(OI)(CI)` propagation flags on zone roots (`-Root`) but does not require `(OI)(CI)` on child directories; this cannot grant unauthorized access because all three required principals, exact rights, and zero extra allow principals are still verified on every child directory and file.

## Verification Summary

### 1. Git Baseline & Scope Boundary
- Clean worktree before editing `reviews/` at `HEAD = cd84384b6fb9ece4afe2598665226b4e27cb96b7` (`main = 7e07c5d0d08f9e5dae45f1511a6c51fa937fd129`).
- `git diff --check main...HEAD`: exited `0` (no diagnostics).
- `git diff --name-status main...HEAD`: only the 5 `owned_paths` plus prior `reviews/T0_05_review.md`:
  ```text
  A	core/zones.py
  A	policies/zones.yaml
  A	reviews/T0_05_review.md
  A	scripts/bootstrap_zones_windows.ps1
  A	scripts/verify_zone_acl.ps1
  A	tests/unit/test_zone_isolation.py
  ```

### 2. Required Verification Commands (PowerShell 5.1, `PYTHONUTF8=1`)
- `uv run pytest tests/unit/test_zone_isolation.py -q` (exit `0`):
  ```text
  ..............s......................................................... [ 72%]
  ............................                                             [100%]
  99 passed, 1 skipped in 92.75s (0:01:32)
  ```
  (The single skip is `test_assert_zone_boundary_blocks_symlink_escape` on non-elevated Windows `winerror=1314`; all Windows Directory Junction tests ran and passed.)
- `uv run mypy --strict core/zones.py tests/unit/test_zone_isolation.py` (exit `0`):
  ```text
  Success: no issues found in 2 source files
  ```
- `uv run python tools/dev_gate.py --task T0_05` (exit `0`):
  ```text
  [ OK ] 1. validate_dag
  [ OK ] 2. owned_paths boundary
  [ OK ] 3a. ruff check
  [ OK ] 3b. ruff format --check
  [ OK ] 4. mypy
  [ OK ] 5. forbidden path/import AST audit
  [ OK ] 6. external repos clean
  [ OK ] 7. acceptance / invariant tests
  GATE PASSED
  ```

### 3. Independent Adversarial Probes
- **Python probes (`core/zones.py` & `tests/unit/test_zone_isolation.py`)**: 13/13 passed:
  - `preload_vault_junction`, `preload_root_junction`, `postload_vault_junction` (both outside and junction paths) rejected.
  - `yaml_block`, `yaml_anchor`, `yaml_multidoc`, `missing_scan_dir`, `utf16_fail_closed`, `scan_dir_junction_caught` rejected with `PolicyViolationError`; `inline_yaml_benign` accepted.
  - `NotImplementedError` and `OSError(EIO)` propagated by `test_assert_zone_boundary_blocks_symlink_escape`.
- **PowerShell ACL verifier probes (`scripts/verify_zone_acl.ps1`, host UI culture `en-US`)**:
  - Rejected (`exit=1`): `denySystem`, `denyAdmin`, `denyAuthUsers`, `dupFlag`, `fileWithOI`, `denyNWithDenyFlag`, `unqualifiedOwner`.
  - Passed (`exit=0`): `emptyRecurse`, `denyOtherOnFile`.
