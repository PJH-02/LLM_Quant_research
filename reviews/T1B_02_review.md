---
task_id: T1B_02
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 0
major_count: 1
---

# Cross-Family Adversarial Code Review: T1B_02 (Attempt 1)

- **Target Commit**: `c7e54e3492bda4e84ee04d2845340e91ba8f0f97` (`PJH/t1b-02-knowledge-fts5`)
- **Implementer**: `claude / claude-sonnet-5-5` (`anthropic`)
- **Reviewer**: `antigravity / gemini-4-neon` (`google`, `effort: high`)
- **Verdict**: `FAIL` (`blocker_count: 0`, `major_count: 1`, `minor_count: 2`)

---

## 1. Pre-Audit Workspace & Boundary Check

- `git rev-parse HEAD`: `c7e54e3492bda4e84ee04d2845340e91ba8f0f97` (exact match).
- `git status --porcelain`: empty (clean worktree).
- `git diff --name-only main...HEAD`: 9 files, strictly within T1B_02's 7 `owned_paths`:
  - `knowledge/atoms/pool_a_initial.yaml`
  - `knowledge/atoms/pool_b_practitioner.yaml`
  - `knowledge/atoms/pool_c_crypto_clock.yaml`
  - `knowledge/corpus/corpus_manifest.yaml`
  - `policies/mechanism_families.yaml`
  - `research/knowledge/__init__.py`
  - `research/knowledge/atom_loader.py`
  - `research/knowledge/fts_store.py`
  - `tests/unit/test_knowledge_fts5.py`

---

## 2. Findings

### [MAJOR-1] `FTSKnowledgeStore.search(..., public_only_for_wq=True)` leaks Own-private fields in `evidence_scope` and exact `"own"` / `"private"` keys

- **Location**: `research/knowledge/fts_store.py` lines `20`, `52–61`, `236–258`.
- **Policy / Spec Basis**: `04 §1` & `04 §2 (5)` (Zone A Own → Zone C WQ isolation: *"Pool A atom 중 출처가 공개 문헌이고 Own 실험·성과 필드가 없는 것은 사본을 만들어 WQ(Zone C)에서 쓸 수 있다. Own 실험 결과·lesson·성과는 WQ로 넘기지 않는다"*); `plans/tasks/T1B_02_knowledge_corpus_and_fts5_store.md` §5 item 5.
- **Root Cause**:
  1. In `search()`, `_has_private_own_field()` is executed **only** on `payload = json.loads(row["raw_payload_json"])` (lines 237–239). It is **never** executed on `evidence_scope = json.loads(row["evidence_scope_json"])` (line 248). Because `KnowledgeAtom` exposes `evidence_scope` and `raw_payload` as independent fields (and callers using the Python API—including `tests/unit/test_knowledge_fts5.py:189`—construct `KnowledgeAtom` with `raw_payload={}`), any Pool A atom with Own-private keys in `evidence_scope` (e.g., `own_run_id`, `own_sharpe`, `private_pnl`) and an empty or non-mirroring `raw_payload` bypasses the WQ filter and is returned to Zone C callers with its `evidence_scope` intact.
  2. `_OWN_PRIVATE_KEY_PREFIXES = ("own_", "private_")` checks only `str(key).casefold().startswith(_OWN_PRIVATE_KEY_PREFIXES)` (lines 20, 55). Exact keys `"own"` and `"private"` (e.g., `own: {sharpe: 1.9}` or `private: true`)—as well as suffix forms such as `*_own` or `*_private`—are not caught even when present in both `raw_payload` and `evidence_scope`.
- **Runtime Reproduction (Probe 3)**:
  - Indexed `A-OWN-SCOPE-ONLY` (`pool="A"`, `is_public_literature=True`, `evidence_scope={"market": "binance_perp", "own_run_id": "run_42", "own_sharpe": 2.1}`, `raw_payload={}`), `A-EXACT-OWN-KEY` (`evidence_scope={"own": {"sharpe": 1.9}}`, `raw_payload={"own": {"sharpe": 1.9}}`), and `A-EXACT-PRIVATE-KEY` (`evidence_scope={"private": True}`, `raw_payload={"private": True}`).
  - Calling `store.search("wqprobe", public_only_for_wq=True, limit=50)` returned all three leaked atoms alongside `A-CLEAN`:
    - `WQ hits: ['A-CLEAN', 'A-EXACT-OWN-KEY', 'A-EXACT-PRIVATE-KEY', 'A-OWN-SCOPE-ONLY']`
- **Required Fix**:
  1. Parse `evidence_scope = json.loads(row["evidence_scope_json"])` before filtering, and reject when `public_only_for_wq` is `True` if `_has_private_own_field(payload)` **or** `_has_private_own_field(evidence_scope)` is `True`.
  2. Expand `_has_private_own_field()` key detection to match exact `"own"` / `"private"` keys and underscore-delimited `"own"` / `"private"` segments (e.g., `own`, `own_*`, `*_own`, `private`, `private_*`, `*_private` — plus any Own experiment/run/lesson/sharpe/pnl keys if added under `own`/`private`), without false-positiving on public `observable_proxy_candidates.crypto` in `pool_a_initial.yaml`.
  3. Add unit tests in `tests/unit/test_knowledge_fts5.py` covering `evidence_scope`-only Own fields (with `raw_payload={}`) and exact `"own"` / `"private"` keys under `public_only_for_wq=True`.

---

### [MINOR-1] `_ManifestEntry.matches` glob `**/` misses zero-depth paths (`skills/x.md`)

- **Location**: `research/knowledge/fts_store.py` lines `34–39`.
- **Details**: `fnmatch.fnmatchcase("skills/x.md", "skills/**/*.md")` returns `False` because `fnmatch` requires a literal directory segment for `**/`. Under the current `policies/doc_manifest.yaml`, `skills/x.md` still fails closed via the allowlist (`"path is not an explicitly allowed indexable path"`), so no exploit exists today. However, Probe 1 confirmed that under a custom manifest allowing `custom_allowed/` and blocking `custom_allowed/**/*.md` (`doc_type: PROMPT`, `researcher_indexable: false`), `custom_allowed/x.md` was allowed while `custom_allowed/sub/x.md` was blocked.
- **Recommendation**: Support zero-or-more directory segments for `/**/` (e.g., matching both `pattern` and `pattern.replace("/**/", "/")` iteratively, or using regex translation of POSIX glob patterns).

### [MINOR-2] `atoms_meta` relies on implicit SQLite `rowid` for `atoms_fts` join

- **Location**: `research/knowledge/fts_store.py` lines `140–155`, `203`, `225`.
- **Details**: `atoms_meta` has no explicit `id INTEGER PRIMARY KEY` column and joins `atoms_meta.rowid = atoms_fts.rowid`. While safe while no rows are deleted, declaring `id INTEGER PRIMARY KEY` guarantees `rowid` stability across any future `VACUUM` operations.

---

## 3. Independent Adversarial Probe Summary

All runtime probes were executed from an external scratch directory so the worktree remained untouched.

| # | Audit Area | Result | Evidence |
|---|---|---|---|
| 1 | Archive / Non-Indexable Path Blocking (`policies/doc_manifest.yaml`) | **PASS** (with `MINOR-1` note) | All 25 disallowed path vectors—6 Archive paths, `ACTIVE_SPEC`, `RUNTIME_POLICY`, `PROMPT`, unlisted paths, `.` / `""`, `..` traversals, Windows backslashes, mixed case, absolute outside-repo paths, embedded NUL, and NTFS directory junctions (`knowledge/atoms/junc_archive` → `archive_v4_1/`, `knowledge/atoms/junc_outside` → outside dir)—raised `ArchiveIndexingForbiddenError`. Zero hardcoded archive strings exist in `research/knowledge/*.py`; dynamic custom manifest enforcement verified. |
| 2 | FTS5 (`unicode61`), Query Sanitization & Prompt-Injection Flag | **PASS** | `sqlite_master` confirmed both `atoms_fts` and `dev_notes_fts` use `USING fts5(..., tokenize = 'unicode61')`. English (`"forced liquidation"`), Korean (`"호가 단위"`, `"펀딩 정산"`), and mixed (`"tick 호가"`) queries returned expected hits. All 13 adversarial queries (`-foo:bar*"()`, `OR AND NOT NEAR/3 ^`, `' OR 1=1 --`, `""`, whitespace, `"forced\x00liquidation"`, `"___"`, `"_"`, `"forced_flow_reversal"`, punctuation, prompt-injection string, 200-token query) returned lists with zero `sqlite3.OperationalError`. Every hit carried `"data_only_untrusted": True` and non-blank `"source_family"`. |
| 3 | WQ Public-Only Isolation (`public_only_for_wq=True`) | **FAIL (`MAJOR-1`)** | Pool B, Pool C (including `is_public_literature=True`), Pool A `is_public_literature=False`, `pool="B"` + `public_only_for_wq=True`, and Pool A with `own_crypto_results` in `raw_payload` were properly excluded. **However**, `A-OWN-SCOPE-ONLY` (`evidence_scope` Own keys with `raw_payload={}`), `A-EXACT-OWN-KEY`, and `A-EXACT-PRIVATE-KEY` leaked through `search(..., public_only_for_wq=True)`. |
| 4 | Atom Schema Validation & `transfer_status = "SUSPECT"` | **PASS** | All 15 invalid YAML/schema vectors (missing/blank `claim_type`, missing/blank `source_locator`, blank `atom_id`/`source_family`/`name`/`body_text`, invalid `pool`/`transfer_status`, Pool B invariant violations, non-dict item, malformed YAML, empty `atoms`) raised `SchemaValidationError`. `update_transfer_status_suspect` was atomic on mixed valid+unknown IDs (no partial update), handled duplicate IDs, safely parameterized SQL metacharacters and Korean reasons, left non-target atoms untouched, and persisted `"SUSPECT"` across fresh `FTSKnowledgeStore` re-open. |
| 5 | Seed Corpus, Controlled Vocabulary & Hygiene | **PASS** | `policies/mechanism_families.yaml` has all 10 controlled families from `T1B_02` §4.1 plus `proposed_new` approval workflow. `pool_a_initial.yaml` has 7 atoms with complete `06 §2.2` fields (`(A,C,E,B,T,F)`, `return_source`, `observable_proxy_candidates`, `not_established`, provenance). `pool_b_practitioner.yaml` has all 14 `B01`–`B14` (`practitioner_heuristic`, `is_public_literature: false`). `pool_c_crypto_clock.yaml` covers Binance 8h funding (`00:00`/`08:00`/`16:00 UTC`), delisting, maintenance margin, and tick size. `corpus_manifest.yaml` groups `퀀트선만` + `퀀트팀선만 Q&A` (+ MM note) under shared `source_family: imjincheol_session_2026_11_23` and registers 7 academic papers. AST scan confirmed explicit `encoding="utf-8"` on all Python text file I/O and zero silent exception swallows. |

### Seed Corpus Caveats (Compliant / Non-Blocking per `06 §2.2` & `04 §2`)
- `M-CARRY-004` attributes Carry to `Koijen, Moskowitz, Pedersen & Vrugt (2018), 'Carry'` (historically accurate; `06 §2.2` L67 lists both Koijen et al. 2018 and Asness et al. 2013), while `Asness, Moskowitz & Pedersen (2013)` is accurately captured in `M-CSMOM-006`. Compliant.
- Pool A `source_locator` tags `"(section reference to be verified against the original text)"` and `evidence_scope.sample_period: "unverified_pending_source_check"` (and similar verification reminders in Pool B/C) comply with `04 §2` (no fabricated citations or unverified claims promoted as fact) and `06 §2.2` L61 (`실제 원문 확인 필요`). Non-blocking.

---

## 4. Mandatory Verification Command Outputs

Executed in PowerShell 5.1 with `$env:PYTHONUTF8 = "1"`:

```text
=== PYTEST ===
uv run pytest tests/unit/test_knowledge_fts5.py -q
.........................                                                [100%]
25 passed in 4.88s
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

Because `major_count = 1` (`MAJOR-1` WQ public-only isolation leak in `FTSKnowledgeStore.search`), `verdict` is **`FAIL`**. Per review protocol, `reviews/T1B_02.attest.json` is **NOT** generated. Once `MAJOR-1` (and ideally `MINOR-1`/`MINOR-2`) is resolved and covered by tests, re-submit for Attempt 2 cross-family audit.
