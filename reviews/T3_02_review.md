---
task_id: T3_02
commit_sha: a2003fe60e1d00813a768283b70128b9957c0e45
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 0
---

# T3_02 Independent Cross-Family Code Review — Attempt 3 (`a2003fe`)

- **Task**: `T3_02` — OOS-Isolated Procedural Retrospective & Skill Proposal Lifecycle
- **Branch**: `PJH-02/t3-02-retrospective` (base ref: `PJH-02/t3-02-amendment`, amendment sync: `ad831a5`, implementation commit: `a2003fe60e1d00813a768283b70128b9957c0e45`)
- **3-Family Separation**:
  - Designer: `claude / claude-opus-5-5` (`anthropic`, `fc4c8d8`)
  - Implementer: `codex / gpt-6.2-sol` (`openai`, `a2003fe`)
  - Independent Validator: `antigravity / gemini-4-neon` (`google`)
- **Verdict**: **PASS** (`0` blocker, `0` major, `0` minor, `3` non-blocking nits)

---

## 1. Executive Summary

Attempt 3 (`a2003fe`) implements every requirement of the `T3_02` Attempt 3 Mini-Spec Amendment (§10.0–§10.10), unchanged §§4–7, and Coordinator Resolutions 1–3 cleanly, deterministically, and without touching any read-only or out-of-scope file. All 585 independent verification tests pass (3 expected platform `skipif` skips on Windows for POSIX symlink tests while all 3 Windows directory-junction tests pass), `mypy --strict` passes on all 13 Python files, `ruff check` and `ruff format --check` pass cleanly, `tools/dev_gate.py --task T3_02 --base-ref PJH-02/t3-02-amendment` reports `GATE PASSED`, and external read-only repositories (`crypto_research` at `59e13d6`, `GenomicWQB` at `2f57dd2`) are clean.

---

## 2. Section-by-Section Audit (§10.0–§10.9 & Resolutions 1–3)

### 2.1 §10.0 Ownership, Acyclic Imports & Shared Error Convention — PASS
- `git diff --name-only ad831a5..a2003fe` contains exactly the 15 implementation/test files authorized by §10.0 and `plans/TASK_DAG.yaml` (`T3_02.owned_paths`). `PJH-02/t3-02-amendment..HEAD` additionally contains only `research/diagnosis/__init__.py` (owned) and the prior provisional `reviews/T3_02_review.md` replaced by this review.
- Zero read-only files (`autopsy.py`, `controller.py`, `process_stats.py`, `full_pipeline_replay.py`, `freeze_trust.py`, `policies/trust_anchors.yaml`, `skills/common/*.md`, `001_init.sql`, `core/schemas.py`, `core/file_lock.py`, `test_harness_15_fixtures.py`) or `T3_07` files were modified.
- AST import verification confirms strict acyclicity:
  - `core/prompt_compiler.py`: imports only `core.*` and stdlib (zero `research/` imports).
  - `research/diagnosis/skill_patch.py`: imports only `core.exceptions`, `core.prompt_compiler`, stdlib.
  - `research/diagnosis/skill_authorization.py`: imports only `core.contracts`, `core.prompt_compiler`, `evaluation.freeze_trust`, cryptography, stdlib.
  - `research/diagnosis/procedural_handoff.py`: imports only `core.*`, `registry.ledger`, stdlib (honors Resolution 2 — zero imports from `skill_lifecycle` or `retrospective`).
  - `research/diagnosis/skill_lifecycle.py`: imports `procedural_handoff`, `skill_authorization`, `skill_patch`, `core.*`, `evaluation.freeze_trust`, `registry.ledger`.
  - `research/diagnosis/retrospective.py`: imports `procedural_handoff`, `skill_lifecycle`, `skill_patch`, `core.*`, `registry.ledger`.
- All new guard exceptions follow `__init__(self, *, code: str, detail: str = "")`, set `self.code = code`, and export `GUARD_CODES: Final[frozenset[str]]`.

### 2.2 §10.1 (B1 / M1 / M2) Isolation, Producer→Lesson Handoff & Persisted Rows — PASS
- **§10.1.1 Contamination screen**: `_scan` preserves the frozen 33-entry `_BARRED` token set and adds exact `zone_context` (leaf must equal `"ZONE_A"` verbatim with exact `"<path>: zone {value!r} is barred"`), `window_context` (`_WINDOW_KEYS` / `_BARRED_WINDOWS`, allowing numeric windows), and normative `stage_context` (`{4, 5}` int/float or `"4"`/`"5"` tokens, excluding `bool`). Raw records (`runs`, `lessons`, `events`) are screened before projection, and `collect_procedural_inputs` queries only `lessons` (`PROCEDURAL`), cited `runs`, and the 3 procedural `events` types (enforced via spy ledger).
- **§10.1.2 M1 provenance & counting**: Distinct defective `run_id` union drives `should_trigger`; `collect_procedural_inputs` deduplicates by `sorted(set(source_runs))` keeping first `seq_id`; Stage 4/5 contamination takes precedence over `InvalidProvenanceError`; `DATA_GAP`/`BLOCKED_DATA` tags and non-`IMPL_DEFECT` rows are excluded.
- **§10.1.3 `procedural_handoff.py`**: Standalone `_campaign` honors Resolution 2 with identical identifier + 33-token contamination rules raising `ProceduralHandoffError(code="H_CAMPAIGN")`. Queries only Stage 0–3 verdicts, validates run provenance (`H_PROVENANCE`), validates tag shape (`H_VERDICT_SHAPE`), computes `lesson_id` byte-identically to `autopsy.run_autopsy`, copies zero verdict-only columns, inserts idempotently (`H_LESSON_CONFLICT`), and exposes read-only-safe caller hook `ProceduralRetrospectiveEngine.sync_procedural_lessons`.
- **§10.1.4 `validate_proposal_rows` & cache**: Enforces closed per-status schemas (`PROPOSED`, `EVALUATED`, `APPROVED`, `ROLLED_BACK`), exact state transition table (at most one `APPROVED` and one `ROLLED_BACK`), immutable `PROPOSAL_FIELDS`, and full key-for-key cache revalidation including diff re-parse/re-apply.

### 2.3 §10.2 (B2) Single-Target Unified Diff & Trusted Filesystem (`skill_patch.py`) — PASS
- `parse_single_target_diff` enforces `validate_skill_target`, CRLF→LF normalization, C0/NUL rejection (`P_DIFF_ENCODING`), empty refusal (`P_DIFF_EMPTY`), strict preamble and metadata/mode/rename/binary refusal (`P_DIFF_META`), exact `--- a/<S>` / `+++ b/<S>` headers (`P_DIFF_TARGET`, `P_DIFF_HEADER`), count-consumed hunks with strict non-overlap (`P_DIFF_HUNK`), single-file EOF check (`P_DIFF_MULTI_FILE`), and policy-lever token/path-marker rejection on both `+` and `-` lines including `p_value` and `multiple_testing` (`P_DIFF_POLICY_EDIT`).
- `apply_skill_patch` applies with zero fuzz (`P_DIFF_APPLY`), refuses no-ops (`P_DIFF_NOOP`), and preserves `PromptCompiler._placeholders` (`P_DIFF_PLACEHOLDER`).
- `is_link_like` covers both `S_ISLNK` and Win32 `FILE_ATTRIBUTE_REPARSE_POINT`; `check_trusted_path` checks every component from anchor to leaf for links/junctions (`FS_LINK`), alias/8.3/ADS/reserved/case/resolve mismatches (`FS_ALIAS`), exact lower-case suffixes (`FS_SUFFIX`), and protected directories (`FS_PROTECTED`). `read_trusted_text` performs lstat→open→fstat `(st_dev, st_ino, st_size)` comparison (`FS_TOCTOU`), strict UTF-8 decoding (`FS_ENCODING`), and genesis SHA-256 verification (`FS_HASH`).

### 2.4 §10.3 (B3) Content- & Fixture-Bound A/B Evaluation — PASS
- `FixtureCase`, `FixtureManifest`, and `SkillFixtureRun` match §10.3 signatures and validation rules (`F_MANIFEST`).
- `evaluate_proposal_on_fixed_fixtures(proposal_id, fixture_runner, *, fixture_manifest)` runs under manifest lock, checks non-final status (`S_ALREADY_FINAL`), verifies head equality (`S_STALE_PREDECESSOR`), re-applies diff and checks candidate digest/identity (`F_CANDIDATE_MISMATCH`, `F_IDENTICAL`), enforces per-skill ledger fixture lock (`F_FIXTURE_SUBSTITUTED`), invokes `fixture_runner` twice (`BASELINE` then `CANDIDATE`) validating strict boolean coverage (`F_COVERAGE`), computes all 3 metrics and zero-tolerance regressions locally, persists exact `evaluation` payload with `evidence_digest`, and `_check_evaluation` recomputes every derived value on every read (`F_EVIDENCE_MISMATCH`).

### 2.5 §10.4 (B4) Verifiable Local Human Authorization (`skill_authorization.py`) — PASS
- Reuses `evaluation/freeze_trust.py` read-only and leaves `policies/trust_anchors.yaml` untouched (`human_approvers: []` fail-closed default); `_load_skill_anchors` additionally blocks joined reserved tokens such as `human:schedulerbot` with `TrustAnchorError(code="T_ANCHOR_RESERVED_NAME")`.
- Verifies all 6 `S_AUTH_*` guards in exact order (`S_AUTH_SCHEMA` → `S_AUTH_APPROVER` → `S_AUTH_SIGNATURE` → `S_AUTH_BINDING` → `S_AUTH_CHRONO` → `S_AUTH_REPLAY`), enforces 24h max age and post-evaluation/post-approval chronology, checks global ledger nonces with idempotent projection-resume recovery, records only verified `approver_id` as actor in row/event/manifest, deletes `human_approver: str`, and requires `effective_from_campaign` on `rollback_skill`.
- `SkillLifecycleManager.__init__` honors Resolution 3 (`(manifest_path: Path, ledger: AppendOnlyLedger, *, skills_root=None, skill_manifest_path=None, trust_anchors_path=None, clock=system_clock)`).

### 2.6 §10.5 (B5) Append-Only `skill_proposals` & Ledger-Authoritative History — PASS
- `registry/migrations/002_skill_proposals_append_only.sql` matches §10.5.1 verbatim (single `BEGIN IMMEDIATE`/`COMMIT`, zero `PRAGMA`, 3 triggers, schema version 2, no status `CHECK` constraint).
- `registry/ledger.py` implements the narrow multi-migration runner (`SCHEMA_VERSION = 2`, `APPEND_ONLY_TABLES` = 13, pre-run transaction-boundary checks, v1→v2 in-place upgrade, newer schema version refusal before script execution).
- Ledger-only `_history` verification re-validates every `APPROVED`/`ROLLED_BACK` row, evaluation, signature, global nonce, and chain predecessor (`S_HISTORY_TAMPER`) without consulting JSONL. `ROLLED_BACK` row and `SKILL_ROLLBACK` event carry identical `fixture_scores`.

### 2.7 §10.6 (M3) Full EVRL Activation of `procedural_retrospective` — PASS
- `policies/skill_manifest.yaml` adds only `full_evrl_skills: [procedural_retrospective]` with zero edits to existing hashes, versions, or `active_in_evrl_lite`.
- `PromptCompiler(evrl_mode="LITE"|"FULL")` preserves LITE refusal verbatim, allows `markdown_only` skills in FULL iff listed in `full_evrl_skills`, and validates manifest membership.
- `ProceduralRetrospectiveEngine.generate_skill_proposal` checks Full EVRL authorization before context compilation or budget reservation.
- Group E (`tests/unit/test_procedural_retrospective_full_evrl.py`) honors Resolution 1 directly over immutable repo files (no copy/rewrite), verifying `_scan` clean on all dynamic prompt layers and exact verbatim static Layer 1/3 templates, plus LITE refusal with zero budget reservations.

### 2.8 §10.7 (M4) Campaign-Scoped Pin Chain & `PromptCompiler` Integration — PASS
- Canonical campaign ID validation applied across all arguments and persisted reads (`S_CAMPAIGN_ID`).
- Per-skill ledger chain enforces predecessor equality at eval, approval, and verification (`S_STALE_PREDECESSOR`), single live pin per `(skill, campaign)` (`S_CAMPAIGN_ALREADY_PINNED`), unstarted target campaigns (`S_CAMPAIGN_STARTED`, `S_SOURCE_CAMPAIGN`), and unbound-started refusal (`S_CAMPAIGN_UNBOUND_STARTED`).
- `bind_campaign_snapshot`, `resolve_campaign_pins`, and `chain_head` preserve multi-campaign snapshots across later pins and rollbacks; `rollback_skill` enforces head-only scoped rollback (`S_ROLLBACK_NO_ACTIVE_PIN`, `S_ROLLBACK_UNKNOWN_TARGET`, `S_ROLLBACK_SAME_VERSION`).
- `PromptCompiler(..., campaign_pins=...)` validates hash & placeholder parity, exposes `manifest_entry`, `skill_entry`, `skill_text`, `campaign_id`, and compiles verified pinned text.

### 2.9 §10.8 (M5) Recoverable, Idempotent Ledger & Manifest Projection — PASS
- Single authoritative `skill_proposals` insert per transition under `exclusive_file_lock` with pre-insert projection conflict check (`S_PROJECTION_CONFLICT`), lock-protected resume on matching `authorization_digest`, `S_PROJECTION_INCOMPLETE` wrapping on event/manifest I/O failures, and `reconcile_projections()`.
- Whole-file exact prefix validation (`S_MANIFEST_TAMPER`), valid-no-newline and torn-final-line byte-prefix completion, `O_APPEND`/`fsync` writes with trusted-path rechecks, and `pinned_versions()` removed.

### 2.10 §10.9 (M6) Test Suite & Guard Coverage — PASS
- All 13 test groups (R, M, H, G, P, F, D, A, L, C, E, K, X) are implemented with neutral IDs, isolated single-field negative controls, positive controls, and persisted-state invariance checks.
- All 49 / 49 exported `GUARD_CODES` across `procedural_handoff` (4), `skill_patch` (18), `skill_authorization` (6), `skill_lifecycle` (21), and `retrospective` (0) are genuinely raised and asserted via `exc.value.code == ...` in executing tests.
- Only 3 skipped tests exist in the full 588-test run, all from the §10.2.3 platform selector `@pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX symbolic links")` in `tests/unit/test_skill_lifecycle_trust.py:951`.

---

## 3. Non-Blocking Nits (Informational Only)

1. **`research/diagnosis/skill_lifecycle.py:1228-1234` (`_commit` event precheck)**: Uses a speculative `seq_id = history.max_seq + 1` for the pre-insert `_has_event` check. Any unrelated colliding event is always rejected with `S_PROJECTION_CONFLICT` before the authoritative insert, and the actual insert/projection always uses SQLite's real `seq_id`. Only if SQLite's `AUTOINCREMENT` sequence diverged from `max(seq_id) + 1` while an identical event already occupied the key would the precheck conservatively raise `S_PROJECTION_CONFLICT` (fail-closed).
2. **`research/diagnosis/skill_authorization.py:134-140` (`_as_authorization`)**: An envelope dict whose `signature_b64` is a non-string (e.g., `None`) passes `_as_authorization` and fails closed at step 3 with `S_AUTH_SIGNATURE` instead of step 1 `S_AUTH_SCHEMA`. Still strictly fail-closed before binding/chrono/replay checks.
3. **`tests/unit/test_skill_lifecycle_trust.py:975-1003` (`test_guard_inventory_is_represented_in_acceptance_cases`)**: Verifies `GUARD_CODES` membership statically via AST string literals rather than a runtime hook; independent code audit confirmed all 49 / 49 codes are actually raised and asserted at runtime.

---

## 4. Independent Verification Results (Windows 11 / PowerShell 5.1)

Environment: `PYTHONUTF8=1`, `PYTHONDONTWRITEBYTECODE=1`, `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`.

| # | Command | Result | Exit |
|---|---|---|---|
| 1 | `uv run pytest tests/unit/test_procedural_retrospective.py tests/unit/test_procedural_handoff.py tests/unit/test_skill_lifecycle_trust.py tests/unit/test_procedural_retrospective_full_evrl.py tests/unit/test_ledger.py tests/unit/test_prompt_compiler.py tests/prompt_fixtures/test_harness_15_fixtures.py -q` | `585 passed, 3 skipped in 322.42s (0:05:22)` (only 3 POSIX symlink `skipif` tests on win32) | `0` |
| 2 | `uv run mypy --strict research/diagnosis/retrospective.py research/diagnosis/skill_lifecycle.py research/diagnosis/procedural_handoff.py research/diagnosis/skill_patch.py research/diagnosis/skill_authorization.py registry/ledger.py core/prompt_compiler.py tests/unit/test_procedural_retrospective.py tests/unit/test_procedural_handoff.py tests/unit/test_skill_lifecycle_trust.py tests/unit/test_procedural_retrospective_full_evrl.py tests/unit/test_ledger.py tests/unit/test_prompt_compiler.py` | `Success: no issues found in 13 source files` | `0` |
| 3 | `uv run ruff check research/diagnosis registry/ledger.py core/prompt_compiler.py tests/unit/test_procedural_retrospective.py tests/unit/test_procedural_handoff.py tests/unit/test_skill_lifecycle_trust.py tests/unit/test_procedural_retrospective_full_evrl.py tests/unit/test_ledger.py tests/unit/test_prompt_compiler.py` | `All checks passed!` | `0` |
| 4 | `uv run ruff format --check research/diagnosis registry/ledger.py core/prompt_compiler.py tests/unit/test_procedural_retrospective.py tests/unit/test_procedural_handoff.py tests/unit/test_skill_lifecycle_trust.py tests/unit/test_procedural_retrospective_full_evrl.py tests/unit/test_ledger.py tests/unit/test_prompt_compiler.py` | `14 files already formatted` | `0` |
| 5 | `uv run python tools/dev_gate.py --task T3_02 --base-ref PJH-02/t3-02-amendment` | All 7 checks `[ OK ]`, `GATE PASSED` | `0` |
| 6 | `git diff --check PJH-02/t3-02-amendment..HEAD` | Empty output (no whitespace errors); diff paths strictly within `T3_02.owned_paths` (+ provisional `reviews/T3_02_review.md`) | `0` |
| 7 | External repos (`crypto_research`, `GenomicWQB`) | `crypto_research` clean at `59e13d6`; `GenomicWQB` clean at `2f57dd2` | `0` |
