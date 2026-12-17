---
task_id: T0_05
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 5
major_count: 1
---

# T0_05 Windows zone isolation, attempt 1

Reviewed `a7006731ba4ffd03eeeaaa238aa21296a4a513a1` on `PJH/t0-05-zones`. The automated gate passed. The following failures prevent attestation.

## Findings

### BLOCKER 1 — Bootstrap preserves unexpected explicit grants

`scripts/bootstrap_zones_windows.ps1:61-76,85-94` promises an exclusive ACL even when a directory already exists. With an existing directory and default switches, the isolated `Set-ZoneAcl` function issued just these two calls to an in-memory command recorder.

```text
synthetic icacls arguments: C:\ReviewFixture\zone_a /inheritance:r
synthetic icacls arguments: C:\ReviewFixture\zone_a /grant:r SYSTEM:(OI)(CI)F Administrators:(OI)(CI)F quant_dev:(OI)(CI)M
acl applied: C:\ReviewFixture\zone_a -> quant_dev
```

Removing inherited entries and replacing grants for these three principals leaves unrelated explicit grants intact. For example, an existing explicit Everyone Modify grant survives. Existing protected subdirectories are also skipped. The optional denies cover only the named accounts. Enforce the exclusive matrix from §4.3 or fail on unexpected entries, including protected children. Add a rerun test with a pre-existing explicit grant.

### BLOCKER 2 — ACL verification accepts unverified or overbroad permissions

`scripts/verify_zone_acl.ps1:17-22,36-56` checks for a short list of account names and treats no match as success. A synthetic successful command returning only `unexpected output` passed. So did adding `Everyone:(OI)(CI)(M)` on A or `HOST\quant_eval:(OI)(CI)(M)` on C. The latter violates the B→C boundary in §5 even though §4.3 singles out quant_dev for C. The script never establishes the expected grants or checks inheritance. This also lets the bootstrap defect pass verification.

Require a readable, complete ACL with the expected principal identities, rights, inheritance and propagation flags. Reject unexpected allows and unverifiable results. Distinguish deny entries from allows. Exercise the checker with the positive and negative fixtures below.

### BLOCKER 3 — Missing sealed vault reports success

`scripts/verify_zone_acl.ps1:21,28-34` explicitly marks the vault optional. With all three local directories present and only the configured vault absent, the verifier warned and exited 0. `scripts/bootstrap_zones_windows.ps1:97-107` also reports completion when the vault drive is missing. Zone B can therefore appear ready without any evidence that the configured vault is isolated. Return a failing or incomplete result for an unavailable required vault. Check that each target is a directory, since plain `Test-Path` also accepts files.

### BLOCKER 4 — A configured child path can escape its zone and the test override

`core/zones.py:109-115,140-175,197-203` preserves parent segments during lexical remapping, validates only root overlap and ledger uniqueness for paths, and then authorizes every listed path independently. In an in-memory copy of the policy with temporary roots, set A's `cache_dir` to `<A root>/../../outside`. Load with `override_root=<fixture>` and check A against the resulting cache child. The resolved target falls outside the fixture and the guard returns normally. Without an override, a cache directory alongside the three roots also becomes an allowed location.

```text
cache_dir normal ACCEPT under base True actor A ALLOW
cache_dir override ACCEPT under base False actor A ALLOW
```

Validate normalized containment of each child in its own root, including after remapping. Confine the independent external grant to the designated B vault in real configuration. Under override, require the vault to remain within the remapped B root too. Test both malformed configurations and ordinary path traversal.

### BLOCKER 5 — The order-key scan misses a first-line key in a Windows text file

`core/zones.py:206-224` reads UTF-8 with the leading byte order mark preserved. The anchored expression misses the first assignment in that case. In-memory file fixtures supplied the same lowercase assignment with a nonempty dummy value to `assert_no_order_keys({}, scan_dir=...)`. The plain `.env` raised `PolicyViolationError`. Adding only U+FEFF at the beginning returned normally. A plain `keys.yaml` containing the equivalent mapping was also ignored by the extension filter.

```text
live_order_key.txt plain REJECT
.env plain REJECT
.env BOM ACCEPT
keys.yaml plain ACCEPT
wq.ini plain ACCEPT
```

Handle the UTF-8 signature, define coverage for credential-bearing configuration formats, and add positive and negative file fixtures. Retain the checks for comments and ordinary WQ metadata.

### MAJOR 1 — Unit tests resolve real host paths

`tests/unit/test_zone_isolation.py:56-59,72-79` calls the loader without an override. `core/zones.py:82-84,159-160` invokes filesystem-aware `Path.resolve(strict=False)` for roots and ledgers. Intercepting those calls for the two default resolutions in the first test produced the following result.

```text
intercepted default Path.resolve calls: 12 distinct: 6 drives: ['C:']
```

These were metadata lookups under the configured C: base. No G: resolution was observed in this probe. Check literal production defaults directly in the YAML and use temporary roots and ledger paths for resolution and overlap tests. No unit test executed account creation or changed host ACLs.

## Verification Summary

Windows PowerShell 5.1.26100.10248 with `PYTHONUTF8=1`, `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`. Initial `git status --short --branch` showed only `## PJH/t0-05-zones`. `git diff --check main...HEAD` produced no diagnostics and exited 0. `git diff --name-only main...HEAD` returned exactly the five owned paths.

```text
core/zones.py
policies/zones.yaml
scripts/bootstrap_zones_windows.ps1
scripts/verify_zone_acl.ps1
tests/unit/test_zone_isolation.py
```

`uv run pytest tests/unit/test_zone_isolation.py -q` exited 0.

```text
......s......                                                            [100%]
12 passed, 1 skipped in 2.04s
```

A focused rerun with Python exception tracing observed `OSError` with `winerror 1314` at symlink creation before the skip at line 141. The missing privilege justifies this skip. The guard assertion is outside the exception handler, and the symlink case remains unverified here. Limit the skip to expected capability errors so unrelated filesystem failures surface.

`uv run python tools/dev_gate.py --task T0_05` exited 0.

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

The shipped YAML matches §4.1. The three imported types are identical to the canonical definitions. With the supplied policy all 11 paths remapped inside their respective roots, and all 22 other-actor checks denied access across all six directions. Traversal into B, a prefix sibling, an unrelated directory and a mixed-case path were denied. Different-drive containment returned false. A's own child and B's vault child were accepted. Non-null A secrets, duplicate roots and duplicate ledgers raised policy errors. All 13 lowercase forbidden environment names were rejected, and WQ metadata was accepted.

PowerShell AST checks and read-only verifier runs used process-local `Test-Path` and `icacls` functions. The baseline returned SYSTEM and Administrators full control plus each owner Modify, all with object and container inheritance. Each case varied one input. No production bootstrap or native ACL mutation was run. The bootstrap checks the current Windows principal for Administrator before account operations and uses secure input or random initialization.

```text
scripts/bootstrap_zones_windows.ps1 parse_errors=0 prohibited_tokens=0
scripts/verify_zone_acl.ps1 parse_errors=0 prohibited_tokens=0
expected exit=0 Zone ACL verification passed.
explicit exit=1 FAIL: C:\ReviewFixture\zone_a grants access to quant_eval: HOST\quant_eval:(OI)(CI)(M)
deny exit=0 Zone ACL verification passed.
missingA exit=1 FAIL: missing directory: C:\ReviewFixture\zone_a
missingVault exit=0 optional directory not present, skipped: C:\ReviewFixture\vault Zone ACL verification passed.
broad exit=0 Zone ACL verification passed.
extraC exit=0 Zone ACL verification passed.
unrecognized exit=0 Zone ACL verification passed.
```
