---
task_id: T1A_01
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# Adversarial Code Re-Review: `T1A_01` (Attempt 2)

- **Target Branch / Commit**: `PJH/t1a-01-wq-nosubmit` @ `cc175807e3cebcffb519e6fc672d928eef58bdc6`
- **Implementer**: `claude / claude-opus-5-5` (`anthropic`)
- **Reviewer**: `antigravity / gemini-4-neon` (`google`, `effort: high`)
- **Overall Assessment**: **PASS**. All 2 `MAJOR` findings and both `MINOR` recommendations from Attempt 1 (`d4a68cd`) were cleanly, thoroughly resolved in Attempt 2 (`cc17580`) with comprehensive regression tests and zero regressions on baseline W0 invariants. All 67 independent adversarial probes, all 49 unit tests, `mypy --strict`, and `tools/dev_gate.py --task T1A_01` passed with exit code `0`.

---

## 1. Pre-Audit Workspace Hygiene Check

- `git rev-parse HEAD`: `cc175807e3cebcffb519e6fc672d928eef58bdc6` (exact match)
- `git status --porcelain`: empty
- `git diff --name-only main...HEAD`: strictly T1A_01's 6 `owned_paths` plus `reviews/T1A_01_review.md`:
  - `adapters/genomic_wqb/__init__.py`
  - `adapters/genomic_wqb/module_guard.py`
  - `adapters/genomic_wqb/nosubmit_client.py`
  - `adapters/genomic_wqb/vault.py`
  - `policies/wq_accounts.yaml`
  - `reviews/T1A_01_review.md`
  - `tests/unit/test_wq_nosubmit.py`
- External `C:\Users\박제형\Desktop\GenomicWQB`: pinned at `2f57dd2`; `git status --porcelain -uall` == empty before and after all probes/tests (zero `__pycache__`/`.pyc`).

---

## 2. Disposition of Attempt 1 Findings

| ID | Severity | Status | Verification Summary |
|---|---|---|---|
| **MAJOR-1** | MAJOR | **RESOLVED** | `adapters/genomic_wqb/module_guard.py` now descends into all `ast.FormattedValue` nodes in `visit_JoinedStr` (via `_visit_formatted_values`, covering nested `format_spec`) and traverses non-literal operands of folded `+` chains in `visit_BinOp` (via `_visit_folded_operands`) without duplicating literal hits. `_blocking_stub_strings` now accepts ONLY plain `ast.Constant(str)` arguments to `SubmitForbiddenError(...)`, rejecting f-strings, `+`-folded expressions, keyword non-literals, `from` causes, and any expression in decorators/defaults. All 4 Attempt 1 repros plus 11 additional bypass variants were flagged; production codebase static audit remains `[]`. |
| **MAJOR-2** | MAJOR | **RESOLVED** | `_NoSubmitAudit._dynamic_import` + `_call_arg` extract `name`, `package`, `fromlist`, and `level` from both positional and keyword arguments (even after starred args), resolving relative `import_module` names against `package` with `importlib` dot-anchor semantics. `_relative_ref` flags any forbidden module component or `submit_alpha` in relative `from .` / `from ..` imports and relative dynamic imports while allowing benign relative imports (e.g. `from . import helpers`). All 5 Attempt 1 repros plus 18 additional variants were flagged. |
| **MINOR-1** | MINOR | **RESOLVED** | `_HARDENED_MARK` was removed. `SafeWqbSessionFacade.__init__` now enforces `_is_hardened_client(client)`, requiring `isinstance(client, _NoSubmitClientMixin)` AND exact class identity (`type(client) is cls`) against `_CLASS_CACHE` factory-built classes. Marker spoofs, raw `WqbApiClient`, direct `_NoSubmitClientMixin` subclasses, and subclasses of `NoSubmitWqbClient` overriding `submit_alpha` or `session` are all rejected with `TypeError`, while genuine factory-built instances work cleanly. |
| **MINOR-2** | MINOR | **RESOLVED** | `adapters/genomic_wqb/vault.py` `_write_secret` now names temp files `.{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp`, eliminating intra-process `O_EXCL` `FileExistsError` temp-name collisions across threads and cleaning up temp files on `BaseException`. (Note: under simultaneous multi-thread contention on the exact same alias on Windows NTFS, `os.replace` may raise transient `PermissionError` while cleaning up `.tmp` cleanly and preserving an intact credential file; zero `FileExistsError` collisions and zero orphan `.tmp` files occurred.) |

---

## 3. Independent Adversarial Probe Matrix (External Temp Dir, Cleaned Up)

Executed 67 independent probes outside the repository (`0 failures`):

| Category | Probes Executed | Result |
|---|---|---|
| **MAJOR-1** (`ast.FormattedValue` & Fake Blocking Stub) | 15 adversarial fixtures: all 4 Attempt 1 repros + nested format spec (`f"{x:{client.submit_alpha('a')}}"`), doubly-nested format spec (`f"{x:{y:{__import__('superalpha')}}}"`), URL literal in format spec (`f"{x:/alphas/abc/submit}"`), multi-segment `+` chains, nested `BinOp` + `JoinedStr`, `JoinedStr + JoinedStr`, fake stubs with keyword f-string, `raise ... from ...`, decorator call, default-arg call, and `BinOp` message; plus clean production audit across `core`, `research`, `evaluation`, `adapters`, `silos`, `registry`, `collaboration` (7 dirs) | **22/22 PASS** (15/15 adversarial flagged; 7/7 prod dirs `[]`) |
| **MAJOR-2** (Keyword & Relative Imports) | 23 adversarial fixtures: all 5 Attempt 1 repros + `from ..submit_push import push`, `from ...server.worker import run`, `from . import submit_alpha`, `from .wqb_api import submit_alpha`, `import_module('.', package='genomic_wqb_ext.server.submit_push')`, `import_module('..', package='genomic_wqb_ext.server.submit_push.sub')`, `import_module('..submit_push', package='genomic_wqb_ext.server.sub')`, `import_module('.' + 'submit' + '_push', ...)`, `__import__` with `fromlist` (`list`/`tuple`/`set`/kwarg/`submit_alpha`), `__import__` with `level=1`/`2` (positional/kwarg/empty name + `fromlist`), and starred-arg + `name=` kwarg | **23/23 PASS** (23/23 flagged) |
| **MINOR-1** (`SafeWqbSessionFacade` Identity) | Genuine real `wqb_api` factory client accepted; marker spoof (`_W0_NOSUBMIT_HARDENED = True`), raw `WqbApiClient`, subclass overriding `submit_alpha`, subclass overriding `session` property, and direct `_NoSubmitClientMixin` subclass all rejected with `TypeError` | **6/6 PASS** |
| **MINOR-2** (`vault._write_secret` Concurrency) | 8-thread concurrent writes across 16 distinct aliases (100% roundtrip); 4-thread × 20 concurrent writes to one shared alias (0 `FileExistsError` collisions, intact final credential, 0 leftover `.tmp` files) | **4/4 PASS** |
| **Baseline Invariants** | All 7 `FORBIDDEN_MODULES` blocked by runtime `sys.meta_path` guard; real `NoSubmitWqbClient` blocks `submit_alpha()` and `session.post(.../alphas/abc/submit)` with `SubmitForbiddenError`; `WqbCredentialVault` denies `ZONE_A`/`ZONE_B` with `ZoneAccessDeniedError`; external `GenomicWQB` `git status --porcelain -uall` == `""` @ `2f57dd2` | **12/12 PASS** |

---

## 4. Mandatory Verification Commands (Exact Outputs)

```text
$env:PYTHONUTF8 = "1"; $env:PYTHONDONTWRITEBYTECODE = "1"

=== PYTEST ===
uv run pytest tests/unit/test_wq_nosubmit.py -q
.................................................                        [100%]
49 passed in 1.87s
PYTEST_EXIT=0

=== MYPY ===
uv run mypy --strict adapters/genomic_wqb/ tests/unit/test_wq_nosubmit.py
Success: no issues found in 5 source files
MYPY_EXIT=0

=== DEV_GATE ===
uv run python tools/dev_gate.py --task T1A_01
[ OK ] 1. validate_dag
[ OK ] 2. owned_paths boundary
[ OK ] 3a. ruff check
[ OK ] 3b. ruff format --check
[ OK ] 4. mypy
[ OK ] 5. forbidden path/import AST audit
[ OK ] 6. external repos clean
[ OK ] 7. acceptance / invariant tests
GATE PASSED
DEV_GATE_EXIT=0
```

---

## 5. Attestation Decision

- **`verdict: PASS`** (`blocker_count: 0`, `major_count: 0`).
- Cross-family attestation (`implementer_family: anthropic`, `reviewer_family: google`) generated at `reviews/T1A_01.attest.json` via `tools/review_attest.py` and verified post-commit (`VERIFIED`, exit code `0`).
