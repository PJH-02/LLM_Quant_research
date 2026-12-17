---
task_id: T1B_02
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# Cross-Family Adversarial Code Re-Review: T1B_02 (Attempt 2)

- **Target Commit**: `855dfbc39a5c2910aaf34c224a7e5a1360b58062` (`PJH/t1b-02-knowledge-fts5`)
- **Implementer**: `claude / claude-sonnet-5-5` (`anthropic`)
- **Reviewer**: `antigravity / gemini-4-neon` (`google`, `effort: high`)
- **Verdict**: `PASS` (`blocker_count: 0`, `major_count: 0`)

---

## 1. Pre-Audit Workspace & Boundary Check

- `git rev-parse HEAD`: `855dfbc39a5c2910aaf34c224a7e5a1360b58062` (exact match).
- `git status --porcelain`: empty (clean worktree).
- `git diff --name-only main...HEAD`: strictly T1B_02's 7 `owned_paths` (9 files) plus `reviews/T1B_02_review.md`:
  - `knowledge/atoms/pool_a_initial.yaml`
  - `knowledge/atoms/pool_b_practitioner.yaml`
  - `knowledge/atoms/pool_c_crypto_clock.yaml`
  - `knowledge/corpus/corpus_manifest.yaml`
  - `policies/mechanism_families.yaml`
  - `research/knowledge/__init__.py`
  - `research/knowledge/atom_loader.py`
  - `research/knowledge/fts_store.py`
  - `reviews/T1B_02_review.md`
  - `tests/unit/test_knowledge_fts5.py`

---

## 2. Disposition of Attempt 1 Findings

| Finding | Severity (Attempt 1) | Status (Attempt 2) | Verification Summary |
|---|---|---|---|
| **MAJOR-1** | MAJOR | **RESOLVED** | `research/knowledge/fts_store.py` now parses `evidence_scope` prior to WQ filtering and excludes any atom under `public_only_for_wq=True` when `_has_private_own_field(payload)` OR `_has_private_own_field(evidence_scope)` is `True` (lines 268–273). `_has_private_own_field()` checks underscore-delimited casefolded segments against `_OWN_PRIVATE_SEGMENTS = frozenset({"own", "private"})` recursively across dicts and lists (lines 20, 61–70). All Attempt 1 leak probes (`A-OWN-SCOPE-ONLY`, `A-EXACT-OWN-KEY`, `A-EXACT-PRIVATE-KEY`), suffix/infix/mixed-case/nested probes, and `raw_payload`-only probes were blocked (`wq=['A-CLEAN']`), while all 7 public `knowledge/atoms/pool_a_initial.yaml` atoms (including `observable_proxy_candidates.crypto`) and clean keys (`known_drawdown`, `owner_type`) passed without false positives. |
| **MINOR-1** | MINOR | **RESOLVED** | `_ManifestEntry._glob_variants()` (lines 37–49) expands `/**/` into zero-directory and multi-directory glob forms. Custom manifest probe (`custom_allowed/` allow + `custom_allowed/**/*.md` deny) rejected zero-depth (`custom_allowed/x.md`), depth-1 (`custom_allowed/sub/x.md`), and depth-3 (`custom_allowed/a/b/c/x.md`) paths with `ArchiveIndexingForbiddenError`, while `custom_allowed/x.yaml` and `knowledge/atoms/ok.yaml` indexed cleanly. Direct `_ManifestEntry("skills/**/*.md", ...)` match verified for `skills/x.md` and `skills/a/b/x.md`. |
| **MINOR-2** | MINOR | **RESOLVED** | `atoms_meta` now declares `id INTEGER PRIMARY KEY` (line 150) and `search()` joins `m.id = atoms_fts.rowid` (line 256). `PRAGMA table_info(atoms_meta)` confirmed `id == ("INTEGER", 1)`. `DELETE` + `VACUUM` preserved IDs `[1, 3, 5]` and FTS5 search returned exact matches `['V-1', 'V-3', 'V-5']`. Independent true legacy DB migration probe (pre-Attempt-2 `atoms_meta` with no `id` column and a `rowid` gap `[1, 3, 4]`) verified `_migrate_atoms_meta_id()` migrates all rows preserving exact `rowid -> id` mapping, `UNIQUE(atom_id)` constraint, post-`VACUUM` search integrity, subsequent inserts, and idempotent `initialize()`. |

### Non-Blocking Observations (Informational Only)
1. **Legacy migration unit test coverage (`tests/unit/test_knowledge_fts5.py` lines 360–374)**: `test_legacy_atoms_meta_migrates_preserving_search` runs `CREATE TABLE atoms_meta AS SELECT * FROM atoms_old` after `s.initialize()`, which retains the `id` column name (`"id" in columns` is `True`), so `_migrate_atoms_meta_id()` returns early on line 181 during that test. Independent runtime verification against a true `id`-less Attempt 1 schema with a `rowid` gap confirmed the production migration code works cleanly without corruption or row loss.
2. **Multi-`/**/` glob edge case (`research/knowledge/fts_store.py` lines 41–48)**: `_glob_variants()` replaces only the leftmost `/**/` per iteration, so multi-`/**/` patterns (e.g. `a/**/b/**/c.md`) or leading `**/*.md` are not fully expanded. Neither pattern exists in `policies/doc_manifest.yaml` or `T1B_02` requirements.

---

## 3. Independent Adversarial Probe Outputs

Executed in an isolated external temporary directory (cleaned up immediately; zero untracked files left in the worktree):

```text
PROBE1_POOL_A_ALL_PASS: 7/7 atoms passed cleanly (including observable_proxy_candidates.crypto)
PROBE1_LEAK_ISOLATION: PASS (all=11, wq=['A-CLEAN'])
PROBE2_ZERO_DEPTH_GLOBS: PASS (0-depth, 1-depth, 3-depth .md blocked; .yaml allowed)
PROBE3A_EXPLICIT_ID_VACUUM: PASS (ids=[1, 3, 5], hits=['V-1', 'V-3', 'V-5'])
PROBE3B_TRUE_LEGACY_MIGRATION: PASS (migrated=[(1, 'LEG-1'), (3, 'LEG-3'), (4, 'LEG-4')], post_insert=['LEG-1', 'LEG-3', 'LEG-4', 'LEG-5'])
PROBE4A_HYGIENE_AST_SCAN: PASS (0 hardcoded archive literals, all file I/O explicit utf-8)
PROBE4B_BASELINE_INVARIANTS: PASS (manifest block, unicode61 EN+KO, untrusted flag, SchemaValidationError, SUSPECT persistence)
```

---

## 4. Mandatory Verification Command Outputs

Executed in PowerShell 5.1 with `$env:PYTHONUTF8 = "1"`:

```text
=== PYTEST ===
uv run pytest tests/unit/test_knowledge_fts5.py -q
....................................                                     [100%]
36 passed in 3.58s
PYTEST_RC=0

=== MYPY ===
uv run mypy --strict research/knowledge/ tests/unit/test_knowledge_fts5.py
Success: no issues found in 4 source files
MYPY_RC=0

=== DEV_GATE ===
uv run python tools/dev_gate.py --task T1B_02
[ OK ] 1. validate_dag
[ OK ] 2. owned_paths boundary
[ OK ] 3a. ruff check
[ OK ] 3b. ruff format --check
[ OK ] 4. mypy
[ OK ] 5. forbidden path/import AST audit
[ OK ] 6. external repos clean
[ OK ] 7. acceptance / invariant tests
GATE PASSED
DEV_GATE_RC=0
```

---

## 5. Attestation Decision

All Attempt 1 findings (`MAJOR-1`, `MINOR-1`, `MINOR-2`) are resolved and independently verified, zero regressions were found, and all mandatory checks (`pytest`, `mypy --strict`, `dev_gate.py --task T1B_02`) exited `0`. Verdict is **`PASS`** (`blocker_count: 0`, `major_count: 0`); cross-family attestation `reviews/T1B_02.attest.json` is generated and verified.
