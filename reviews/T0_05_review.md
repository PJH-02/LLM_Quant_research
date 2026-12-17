---
task_id: T0_05
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 3
major_count: 1
---

# T0_05 Windows zone isolation, attempt 2

Reviewed `45f7864f4ff7d9cbe7396f8fc07fdf49c29261d9` on `PJH/t0-05-zones` against `main` at `8aac883dbfd42b7bff3a682700e4541500b04108`. The required gate passed. Three isolation and credential checks still fail on independent fixtures. Attestation withheld.

## Findings

### BLOCKER 2 — The verifier accepts an unrelated account as the local owner

`scripts/verify_zone_acl.ps1:54-69,93-132` matches the last component of the owner name in any domain except BUILTIN and NT AUTHORITY. A domain principal with the same short name can replace or supplement the required local user and pass the check. These accounts can have different SIDs.

I ran the verifier with process-local command fixtures for four existing directories and `-Recurse`. In the passing control each root had SYSTEM and Administrators full control and the machine-qualified local user Modify, all with OI and CI. Replacing only the A user with `OTHERDOMAIN\quant_dev:(OI)(CI)(M)` produced the first result below. Appending that ACE alongside the local user produced the second.

```text
foreignOnly exit=0 Zone ACL verification passed.
foreignExtra exit=0 Zone ACL verification passed.
```

The parser also treats any token list containing DENY or N as a deny and joins sorted tokens with commas before comparing rights (lines 37–46, 101–120). Appending `Everyone:(DENY)(junk)` or replacing the owner flags with one malformed group `(CI,M,OI)` passed. An explicit Everyone deny of Full Control also passed despite covering the required users. With recursion, lines 114 and 151–155 skip rights and completeness checks on child directories and enumerate directories only. A cache with only SYSTEM or with Full Control for the zone user passed. A fixture exposing a ledger with Everyone Modify to file enumeration was never queried.

```text
malformed exit=0 Zone ACL verification passed.
malformed2 exit=0 Zone ACL verification passed.
denyEveryone exit=0 Zone ACL verification passed.
childFull exit=0 Zone ACL verification passed.
childOnlySys exit=0 Zone ACL verification passed.
fileAllow exit=0 Zone ACL verification passed.
```

Compare exact identities against the local account and well-known SIDs. Reject unrecognized ACE syntax and denies that defeat the required grants. Check files and directories with rights appropriate for each, allowing expected inheritance on descendants. Add same-name foreign account, malformed ACE and protected descendant fixtures.

### BLOCKER 4 — Remapped vault and other configured paths can authorize an external directory

`core/zones.py:138-186,225-245,255-273` applies the external B vault exception when validating the remapped result. It also checks the three roots against each other without checking their resolved locations under the override. At access time every configured child is an independent grant.

I used Windows directory junctions entirely inside a temporary directory. Using the test helper's normal temporary policy, I created sibling directories `override` and `outside`, then used `_winapi.CreateJunction` to point `override/zone_b/sealed_vault` at `outside`. I confirmed the junction resolved to that sibling, loaded the policy with `override_root=override` and called `assert_zone_boundary(ZONE_B, outside / "probe", zmap)`. Both calls returned normally. Each case below used a separate junction. The ordinary A cache before loading was the negative control.

```text
zone_b\sealed_vault junction= True resolved outside= True
  loaded, outside ALLOWED
zone_a\cache junction= True resolved outside= True
  pre-load: rejected
zone_a junction= True resolved outside= True
  loaded, outside ALLOWED
post-load cache outside ALLOWED
```

For the last case I loaded a clean map first, then created the A cache junction and checked A against the outside path. No concurrent change was necessary. Require every resolved override root to stay under the resolved override directory and every remapped child to stay in its own root. Bind access to validated roots and the original non-override B vault only. Reject redirected grants at use time. Include junction tests that run without symlink privileges.

### BLOCKER 5 — Valid multiline credentials pass the file scan

`core/zones.py:296-326` reads UTF-8 with BOM support, then matches each physical line independently. A legal line break between key and value leaves the match with an empty value. Both examples below parsed as mappings with a nonempty value using `json.loads` and `yaml.safe_load` respectively. Each was the sole file in a temporary scan directory, written with `encoding="utf-8-sig"`. Both calls to `assert_no_order_keys({}, scan_dir)` returned normally.

```json
{"BINANCE_API_KEY":
 "fixture"}
```

```yaml
BINANCE_API_KEY:
  fixture
```

The reverse also occurs. The benign YAML line `WQB_REGION: KR # BINANCE_API_KEY=example` raised `PolicyViolationError`. The scanner ignores full-line comments but matches assignments inside inline comments.

```text
.env rejected
a.yaml rejected
a.toml rejected
a.ps1 rejected
a.ini rejected
flat.json rejected
split.json accepted
split.yaml accepted
inline.yaml rejected
comment.env accepted
meta.yaml accepted
```

Scan structured formats with format-aware parsing, including nested mappings and sequences. Preserve detection of simple assignments in scripts and environment files. Test both multiline values and inline comments, and define how unreadable or malformed inputs fail closed.

### MAJOR 1 — A non-privilege symlink failure still skips the test

`tests/unit/test_zone_isolation.py:260-267` now propagates unexpected OS errors but separately skips `NotImplementedError`. The requested skip condition is limited to Windows error 1314 or EPERM. A focused run traced the real exception and then varied only `Path.symlink_to` in process. The real skip is justified on this machine.

```text
observed actual 1314 22
actual SKIP
observed EPERM None 1
EPERM SKIP
observed EIO None 5
EIO raised
NotImplementedError SKIP
```

Remove the extra skip. The production-path lookup part of this finding is resolved. An instrumented full rerun that raised on any `Path.resolve` under the configured C: base or on G: recorded zero attempts.

## Verification Summary

Windows PowerShell 5.1.26100.10248 with `PYTHONUTF8=1`, `POLARS_MAX_THREADS=4` and `OMP_NUM_THREADS=2`. Before editing, `git status --short --branch` showed only `## PJH/t0-05-zones` and HEAD matched the assigned commit. Baseline `git diff --check main...HEAD` exited 0 with no diagnostics. `git diff --name-status main...HEAD` returned the five owned paths and the previous review.

```text
A	core/zones.py
A	policies/zones.yaml
A	reviews/T0_05_review.md
A	scripts/bootstrap_zones_windows.ps1
A	scripts/verify_zone_acl.ps1
A	tests/unit/test_zone_isolation.py
```

`uv run pytest tests/unit/test_zone_isolation.py -q` exited 0.

```text
..............s...............................................           [100%]
61 passed, 1 skipped in 27.42s
```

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

The additional instrumented pytest run exited 0.

```text
SKIPPED [1] tests\unit\test_zone_isolation.py:266: symlink creation requires a privilege this account lacks
61 passed, 1 skipped in 52.18s
production resolve attempts 0
```

### Prior findings and positive controls

- **BLOCKER 1 resolved in the rerun fixture.** `scripts/bootstrap_zones_windows.ps1:99-104,130-132` resets recursively, removes inheritance, writes the three grants and invokes recursive verification. I repeated the A action twice with stale Everyone and Users grants on the protected root, child and grandchild. The fixture reported the following final state. No native ACL changes, account operations or production bootstrap were performed.
- **BLOCKER 3 resolved.** Both scripts require containers. The bootstrap tests rejected a missing vault drive, a vault file and a zone file, and created the missing vault directory on an available fixture drive. The verifier failed a missing vault and a file in place of C.
- **BLOCKER 2 partially resolved.** The original unparseable output, broad and cross-zone allows, inherited root and missing principal cases failed as expected. Explicit cross-zone deny forms passed.
- **BLOCKER 4 partially resolved.** With and without override, the temporary policy denied 22 of 22 other-actor checks each and allowed all own paths. Both modes rejected parent traversal, a sibling cache, an outside ledger and an external A vault.
- **BLOCKER 5 partially resolved.** All six single-line BOM fixtures above were detected. Full-line comments and ordinary WQ metadata passed.

```text
two runs + recursive verify exit 0
ACE|C:\FxZones\zone_a|NT AUTHORITY\SYSTEM:(OI)(CI)(F)
ACE|C:\FxZones\zone_a|BUILTIN\Administrators:(OI)(CI)(F)
ACE|C:\FxZones\zone_a|HOST\quant_dev:(OI)(CI)(M)
stray explicit ACEs 0
```

Independent verifier control exit codes with process-local `Test-Path`, `Get-ChildItem` and `icacls` fixtures follow.

```text
baseline exit=0
unparsed exit=1
everyone exit=1
evalOnC exit=1
inherited exit=1
missingSys exit=1
missingAdmin exit=1
missingOwner exit=1
deny exit=0
denyN exit=0
missingVault exit=1
fileC exit=1
childExtra exit=1
```
