---
task_id: T1A_03
commit_sha: 98a18bd5c7961ff8af9ab0066a3167a1738d6f07
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 0
major_count: 1
---

# Cross-Family Adversarial Review — T1A_03 UD-04 Fallback Forwarding Hotfix

## Review Summary
- **Target**: `T1A_03` UD-04 fallback forwarding hotfix (`adapters/genomic_wqb/headless_runner.py`, `tests/unit/test_wq_w05_baseline.py`)
- **Commit Reviewed**: `98a18bd5c7961ff8af9ab0066a3167a1738d6f07` on branch `PJH/t1a-03-ud04-fallback-fix`
- **Implementer**: `claude / claude-sonnet-5-5` (`anthropic`)
- **Reviewer**: `antigravity / gemini-4-neon` (`google`, `effort: high`)
- **Verdict**: **FAIL** (`blocker_count: 0`, `major_count: 1`)

The core UD-04 fallback-forwarding change correctly detects top-level and shallow nested fallback markers, forwards `is_summary_fallback=_has_fallback_marker(check)` to `evaluate_tier2_submission_checks`, records `("FALLBACK", "CHECK_UNVERIFIED")` in `wq_checks`, prevents `SUBMITTABLE` promotion/report emission and bandit/streak contamination, and preserves clean official `SUBMITTABLE` paths with zero false positives.

However, `_has_fallback_marker` uses unbounded recursion without cycle detection and fails with an unhandled `RecursionError` on cyclic dicts/lists and deeply nested payloads (including end-to-end through `HeadlessGenomicRunner._tier2`).

---

## Findings

### [MAJOR-1] Unbounded Recursion & Missing Cycle Detection in `_has_fallback_marker` Causes Unhandled `RecursionError`
- **Location**: `adapters/genomic_wqb/headless_runner.py:117-136` (`_has_fallback_marker`), invoked at `adapters/genomic_wqb/headless_runner.py:296` (`HeadlessGenomicRunner._tier2`)
- **Problem**:
  `_has_fallback_marker` recursively calls itself on dict values and list/tuple items (`any(_has_fallback_marker(item) for item in node)`) with neither a visited-container `seen` set nor an explicit iterative stack.
  - Any cyclic `dict` or `list` triggers `RecursionError: maximum recursion depth exceeded` — even when the payload explicitly contains a fallback marker reachable after the cyclic reference (e.g., `d["loop"] = d; d["is_summary_fallback"] = True`).
  - Any deeply nested `dict` (depth >= 1000) or `list`/`tuple` (depth >= 500, because the generator inside `any(...)` consumes two Python stack frames per level) triggers `RecursionError`, contradicting the docstring's `"at any depth"` guarantee.
  - Because `HeadlessGenomicRunner._tier2` calls `_has_fallback_marker(check)` after consuming and settling 1 `research_consultant` simulation slot and before `evaluate_tier2_submission_checks` / `self._mirror.record_evaluation`, an unhandled `RecursionError` crashes the entire `run_batch` / `run_round` loop and drops the Zone C `wq_checks` audit entry instead of failing closed.
- **Independent Runtime Probe Reproduction** (executed in `$env:TEMP`, cleaned up afterwards):
  - `cyclic_dict` (`{"checks": [...], "source": "OFFICIAL", "self": <self>}`): `RAISED RecursionError: maximum recursion depth exceeded`
  - `cyclic_dict_with_fb` (`{"loop": <self>, "is_summary_fallback": True}`): `RAISED RecursionError: maximum recursion depth exceeded`
  - `cyclic_list` (`{"meta": <self-referential list>}`): `RAISED RecursionError: maximum recursion depth exceeded`
  - `deep_dict(2000)` wrapping `{"is_summary_fallback": True}`: `RAISED RecursionError: maximum recursion depth exceeded`
  - `deep_list(1500)` wrapping `{"source": "FALLBACK"}`: `RAISED RecursionError: maximum recursion depth exceeded`
  - `HeadlessGenomicRunner._tier2` with cyclic check payload: `RAISED RecursionError: maximum recursion depth exceeded`
- **Required Fix**:
  1. Replace recursion in `_has_fallback_marker` with an explicit iterative DFS/BFS stack (`stack: list[object] = [node]`) plus a `seen: set[int] = set()` tracking visited container `id(...)` values (`dict`, `list`, `tuple`) so cyclic references are skipped cleanly without infinite loops and arbitrary nesting depths never grow the Python call stack.
  2. Add unit regression tests in `tests/unit/test_wq_w05_baseline.py` covering cyclic `dict`/`list` payloads (both with and without fallback markers), deeply nested payloads (> 1,500 levels), and ambiguous flag values (e.g., `"maybe"`), verifying no `RecursionError` and correct fail-closed behavior through `_has_fallback_marker` and `HeadlessGenomicRunner._tier2`.

### [MINOR-1] Test Coverage Gap for Ambiguous Strings and Traversal Edge Cases
- **Location**: `tests/unit/test_wq_w05_baseline.py:499-513`
- **Note**: `FALLBACK_PAYLOADS` tests `"true"`, `1`, `"PASS 6 capping"`, and 1-level `meta` nesting, but does not include ambiguous strings (e.g., `"maybe"`), deeply nested structures, or cyclic containers. Covered by the regression tests requested in `MAJOR-1`.

---

## Adversarial Checklist Verification

| # | Check | Result | Evidence |
|---|-------|--------|----------|
| 1 | Only `adapters/genomic_wqb/headless_runner.py` and `tests/unit/test_wq_w05_baseline.py` changed vs `main` | **PASS** | `git diff --name-status main..98a18bd5c7961ff8af9ab0066a3167a1738d6f07` reported strictly `M adapters/genomic_wqb/headless_runner.py` and `M tests/unit/test_wq_w05_baseline.py`. |
| 2 | Top-level & nested fallback markers, ambiguous strings (`"maybe"`), cyclic dicts & deep nesting (NO `RecursionError`) | **FAIL** | Top-level, nested, conflicting, `NaN`, empty container, and `"maybe"` markers all returned `True`; however, cyclic dicts/lists and deep nesting (1,500–2,000 levels) all raised unhandled `RecursionError` (`MAJOR-1`). |
| 3 | Explicit `is_summary_fallback=True` forwarding -> `source="FALLBACK"`, `CHECK_UNVERIFIED`, 0 `submittable_reports`, `wq_checks` audit row, unlearnable bandit/streak | **PASS** | Confirmed via independent SQLite runtime probe (`probe_fb`, `probe_amb`) and unit tests: `state_counts={'CHECK_UNVERIFIED': 1}`, `submittable_reports=[]`, `bandit_updates=0`, `wq_checks` row `('FALLBACK', 'CHECK_UNVERIFIED')`, streak preserved. |
| 4 | Realistic clean official PASS payloads reach `SUBMITTABLE` with zero false positives | **PASS** | Confirmed via independent SQLite runtime probe (`probe_ok`) with `source="OFFICIAL"`, `is_summary_fallback=False`, benign nested `checks`/`details`, and explicit false encodings: `state_counts={'SUBMITTABLE': 1}`, 1 report generated, `wq_checks` row `('OFFICIAL', 'SUBMITTABLE')`. |

---

## Mandatory Verification Command Results
- `uv run pytest tests/unit/test_wq_w05_baseline.py -q` -> **exit 0** (`44 passed in 48.48s`)
- `uv run mypy --strict adapters/genomic_wqb/headless_runner.py tests/unit/test_wq_w05_baseline.py` -> **exit 0** (`Success: no issues found in 2 source files`)
- `uv run python tools/dev_gate.py --task T1A_03` -> **exit 0** (`GATE PASSED` across all 7 checks)
- Attestation: **NOT generated** (`verdict: FAIL`); stale `reviews/T1A_03.attest.json` removed.
