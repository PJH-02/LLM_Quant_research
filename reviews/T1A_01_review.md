---
task_id: T1A_01
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 0
major_count: 2
---

# Adversarial Code Audit: `T1A_01` (Attempt 1)

- **Target Branch / Commit**: `PJH/t1a-01-wq-nosubmit` @ `d4a68cd2a7df82343e07295c4bf3d7b72041edb9`
- **Implementer**: `claude / claude-opus-5-5` (`anthropic`)
- **Reviewer**: `antigravity / gemini-4-neon` (`google`, `effort: high`)
- **Overall Assessment**: The runtime import guard (`ForbiddenImportFinder` + `_SourceOnlyLoader`), the double no-submit HTTP/method barrier (`NoSubmitWqbClient` + `SafeWqbSessionFacade`), the Zone C Fernet vault (`WqbCredentialVault`), and `policies/wq_accounts.yaml` are all strongly engineered and passed every runtime bypass probe. However, adversarial AST probing uncovered **2 MAJOR defects** in `audit_wqb_no_submit_static` (`adapters/genomic_wqb/module_guard.py`) that allow direct `submit_alpha(...)` calls, `self.session.post(.../submit)` inside a fake blocking stub, and forbidden-module imports to evade static detection completely (returning `[]`).

---

## 1. Pre-Audit Workspace Hygiene Check

- `git rev-parse HEAD`: `d4a68cd2a7df82343e07295c4bf3d7b72041edb9` (exact match)
- `git status --porcelain`: empty
- `git diff --name-only main...HEAD`: exactly the 6 `owned_paths`:
  - `adapters/genomic_wqb/__init__.py`
  - `adapters/genomic_wqb/module_guard.py`
  - `adapters/genomic_wqb/nosubmit_client.py`
  - `adapters/genomic_wqb/vault.py`
  - `policies/wq_accounts.yaml`
  - `tests/unit/test_wq_nosubmit.py`
- External `C:\Users\박제형\Desktop\GenomicWQB` `git status --porcelain -uall`: empty before and after all probes/tests (zero `__pycache__`/`.pyc`).

---

## 2. Findings

### MAJOR Findings (`major_count: 2`)

#### [MAJOR-1] `audit_wqb_no_submit_static` skips `ast.FormattedValue` expressions inside f-strings (`visit_JoinedStr`, `visit_BinOp`, and `_blocking_stub_strings`)
- **Location**: `adapters/genomic_wqb/module_guard.py` lines 293–319, 386–395
- **Root Cause**:
  1. `_NoSubmitAudit.visit_JoinedStr` evaluates `self._string(node, _folded(node))` and never visits `ast.FormattedValue` children in `node.values`.
  2. `_folded(node)` folds any `ast.JoinedStr` (replacing arbitrary `FormattedValue` expressions with `"x"`), and `visit_BinOp` returns early without visiting children whenever `_folded(node) is not None` — so `Constant + JoinedStr` also skips every expression inside `{...}`.
  3. `_blocking_stub_strings` exempts any `ast.JoinedStr` passed to `SubmitForbiddenError(...)` without rejecting `ast.FormattedValue` expressions, allowing a `submit_alpha` definition inside `adapters/genomic_wqb/nosubmit_client.py` to execute arbitrary calls inside `raise SubmitForbiddenError(f"...")` while still passing the static audit.
- **Verified Adversarial Repros (all returned `[]`)**:
  - `def f(client): return f"{client.submit_alpha('abc')}"` → `[]`
  - `def f(): return f"{__import__('submit_push')}"` → `[]`
  - `def f(client): return 'x' + f"{client.submit_alpha('abc')}"` → `[]`
  - Inside `adapters/genomic_wqb/nosubmit_client.py`:
    ```python
    from core.exceptions import SubmitForbiddenError
    class C:
        def submit_alpha(self, alpha_id):
            raise SubmitForbiddenError(f"{self.session.post('https://api.worldquantbrain.com/alphas/abc/submit')}")
    ```
    → `[]`
- **Required Fix**:
  - In `visit_JoinedStr`, descend into every `ast.FormattedValue` in `node.values` (without double-visiting `ast.Constant` string chunks).
  - In `visit_BinOp`, do not skip descending into embedded `ast.FormattedValue` nodes when `_folded(node)` succeeds (or only short-circuit pure `Constant`-only `+` folds).
  - In `_blocking_stub_strings`, reject any `ast.JoinedStr` containing `ast.FormattedValue` (require pure `ast.Constant` string arguments to `SubmitForbiddenError(...)`, or reject any non-literal `FormattedValue` expression).
  - Add regression tests in `tests/unit/test_wq_nosubmit.py` covering all 4 repros above.

#### [MAJOR-2] `audit_wqb_no_submit_static` misses keyword-argument and relative forbidden-module imports
- **Location**: `adapters/genomic_wqb/module_guard.py` lines 341–353, 365–376
- **Root Cause**:
  1. `_NoSubmitAudit.visit_Call` only inspects `node.args[0]` for `import_module` / `__import__`, ignoring keyword `name=...` and ignoring relative `package=...` resolution (`importlib.import_module(".submit_push", package="genomic_wqb_ext.server")`).
  2. `_NoSubmitAudit.visit_ImportFrom` only checks `self._module_ref` when `node.level == 0 or "server" in parts`, skipping relative imports such as `from . import submit_push` and `from .submit_push import push`.
- **Verified Adversarial Repros (all returned `[]`)**:
  - `importlib.import_module(name='genomic_wqb_ext.server.submit_push')` → `[]`
  - `__import__(name='submit_push')` → `[]`
  - `importlib.import_module('.submit_push', package='genomic_wqb_ext.server')` → `[]`
  - `from . import submit_push` → `[]`
  - `from .submit_push import push` → `[]`
- **Required Fix**:
  - In `visit_Call`, extract `name` from `node.args[0]` or keyword `name=...` (for both `import_module` and `__import__`) and `package` from `node.args[1]` or keyword `package=...` (for `import_module`); when `name` starts with `"."`, resolve against `package` (e.g., `f"{package}.{name.lstrip('.')}"`) and also check `name.lstrip(".")` against forbidden modules.
  - In `visit_ImportFrom`, check relative imports (`node.level > 0`) for forbidden module names (e.g., flag `base`/`alias.name` against `FORBIDDEN_MODULES` cleanly while confirming `test_static_audit_passes_on_production_codebase` stays `[]`).
  - Add regression tests in `tests/unit/test_wq_nosubmit.py` covering all 5 repros above.

### MINOR Findings (Non-Blocking Recommendations)

1. **[MINOR-1] Marker-attribute check vs `isinstance` in `SafeWqbSessionFacade.__init__`** (`adapters/genomic_wqb/nosubmit_client.py:286`):
   - `getattr(type(client), _HARDENED_MARK, False)` can be satisfied by any unhardened class setting `_W0_NOSUBMIT_HARDENED = True`. Prefer `isinstance(client, _NoSubmitClientMixin)` to enforce genuine MRO hardening.
2. **[MINOR-2] Intra-process temp-file name collision in `vault._write_secret`** (`adapters/genomic_wqb/vault.py:95`):
   - `f".{path.name}.{os.getpid()}.tmp"` with `os.O_EXCL` can raise `FileExistsError` if two threads in the same process concurrently write the same alias. Include `threading.get_ident()` or `secrets.token_hex(6)`.

---

## 3. Adversarial Probe Matrix (Executed in External Temp Dir & Cleaned Up)

| Domain | Probe | Result | Notes |
|---|---|---|---|
| `module_guard` | All 7 `FORBIDDEN_MODULES` via `load_pure_module` (bare, uppercase, `server.<mod>`, `genomic_wqb_ext.server.<mod>`) | **PASS** | All raised `ForbiddenModuleImportError` |
| `module_guard` | All 7 `FORBIDDEN_MODULES` via `importlib.import_module` (bare, title-case, `<mod>.sub`, `server.<mod>`, `server.<MOD>`, `server.<mod>.helper`, `genomic_wqb_ext.server.<mod>`, mixed case, submodules) | **PASS** | All raised `ForbiddenModuleImportError` (note: when `server` package is not on `sys.path`, Python raises `ModuleNotFoundError` for parent `server` before consulting `meta_path` for child `server.<mod>`; with `root` on `sys.path`, all `server.<mod>*` variants raise `ForbiddenModuleImportError`) |
| `module_guard` | 1-hop transitive imports for all 7 forbidden modules + 2-hop `bandit -> helper -> submit_push` | **PASS** | All raised `ForbiddenModuleImportError`; zero `.EXEC` markers |
| `module_guard` | Non-allowlisted modules (`auth`, `db`, `helper_non_forbidden`, `Alpha_Ast`, `alpha_ast.sub`, `../app`, `""`) | **PASS** | All rejected with `ValueError` |
| `module_guard` | Real `GenomicWQB` `alpha_ast`, `criteria`, `wqb_api` loaded with `sys.dont_write_bytecode = False` | **PASS** | All worked; `GenomicWQB` `git status --porcelain -uall` == `""`; zero `__pycache__` |
| `module_guard` | `audit_wqb_no_submit_static` on production dirs (`core`, `research`, `evaluation`, `adapters`, `silos`, `registry`, `collaboration`) | **PASS** | Returned `[]` |
| `module_guard` | `audit_wqb_no_submit_static` standard violation fixtures | **PASS** | All 12 fixtures flagged |
| `module_guard` | `audit_wqb_no_submit_static` f-string `FormattedValue` & fake stub `JoinedStr` bypasses | **FAIL** | **MAJOR-1**: returned `[]` on 4 bypass fixtures |
| `module_guard` | `audit_wqb_no_submit_static` keyword `import_module(name=...)`, relative `import_module('.submit_push', package=...)`, and `from . import submit_push` | **FAIL** | **MAJOR-2**: returned `[]` on 5 bypass fixtures |
| `nosubmit_client` | `submit_alpha()` on `NoSubmitWqbClient` (real `WqbApiClient` base) and `SafeWqbSessionFacade` | **PASS** | Unconditional `SubmitForbiddenError`, 0 requests sent |
| `nosubmit_client` | 18 URL evasion variants × 7 verbs + `request` (pos & kwarg) + `session.send` + unbound `Session.send`/`post`/`request` + `adapter.send` + `client.get_json` + `facade.get_json` | **PASS** | All raised `SubmitForbiddenError` before transport (real `HTTPAdapter.send` hard-bombed to guarantee zero wire traffic) |
| `nosubmit_client` | Session reassignment, pre-mounted adapter, kwarg `mount(prefix=..., adapter=...)`, `client.__dict__["_w0_session"]` tamper, direct `session.adapters["https://"]` mutation, 302 redirect to `/alphas/abc/submit` | **PASS** | All raised `SubmitForbiddenError` before any submit request reached transport |
| `nosubmit_client` | Unbound superclass `WqbApiClient.submit_alpha(client, "abc")` | **PASS** | Blocked at HTTP layer (`submit_error:blocked BRAIN alpha submission request`); 0 submit requests sent |
| `nosubmit_client` | `SafeWqbSessionFacade` public surface & `__slots__` | **PASS** | Exact 14 allowlisted methods + `submit_alpha` + `account_alias` + `account_role` |
| `nosubmit_client` | `SafeWqbSessionFacade` marker spoof (`_W0_NOSUBMIT_HARDENED = True`) | **NOTE** | **MINOR-1**: accepted fake class; recommend `isinstance(client, _NoSubmitClientMixin)` |
| `nosubmit_client` | Default `session_file=None` disables persistence into `GenomicWQB`; explicit path inside `GenomicWQB` refused | **PASS** | `session_file is None` on real client; `PolicyViolationError` on checkout path |
| `vault` | `ZONE_A`, `ZONE_B`, and raw `"ZONE_C"` (both default `policies/zones.yaml` and `override_root`) | **PASS** | All raised `ZoneAccessDeniedError` |
| `vault` | Vault inside git worktree (`LLM_Quant_research`), `GenomicWQB`, synthetic `.git` dir, synthetic `.git` worktree file | **PASS** | All refused with `PolicyViolationError` |
| `vault` | Valid `ZONE_C` round-trip, UTF-8, zero plaintext on disk, password hidden in `repr`, file-swap attack, bit-flip tamper, corrupted key, missing key, missing credential | **PASS** | All passed fail-closed |
| `policy` | `policies/wq_accounts.yaml` §4.1 schema & zero secrets | **PASS** | Exact match, zero passwords/cookies/tokens/emails |

---

## 4. Mandatory Verification Commands (Exact Outputs)

```text
$env:PYTHONUTF8 = "1"; $env:PYTHONDONTWRITEBYTECODE = "1"

=== PYTEST ===
uv run pytest tests/unit/test_wq_nosubmit.py -q
..............................                                           [100%]
30 passed in 9.56s
(exit code: 0)

=== MYPY ===
uv run mypy --strict adapters/genomic_wqb/ tests/unit/test_wq_nosubmit.py
Success: no issues found in 5 source files
(exit code: 0)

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
(exit code: 0)
```

---

## 5. Attestation Decision

- **`verdict: FAIL`** (`blocker_count: 0`, `major_count: 2`).
- Per review policy, `reviews/T1A_01.attest.json` was **NOT** generated.
- Re-review after Attempt 2 resolves **MAJOR-1** and **MAJOR-2** (and optionally **MINOR-1** / **MINOR-2**) with regression tests.
