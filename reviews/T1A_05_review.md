---
task_id: T1A_05
commit_sha: 5cc0f7faf9c56e55a1ba936aee38fb3018b90de2
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: PASS
blocker_count: 0
major_count: 0
---

# T1A_05 cross-family review · Attempt 5

**PASS.** M4 is resolved. The previous bypasses now fail W0, and the
unchanged B1 and M1–M3 controls still pass. The diff from
`df27b0f95bb2546ba36b386ba3202464a4e2ecc1` changes only
`tests/pipeline/test_wq_zone_c_smoke.py`. No pipeline initializer exists.
The worktree started clean. Diff checks against Attempt 4 and `main...HEAD`
both exited 0.

## M4 · Detector exemption

At lines 379–436, only the tools audit can filter a finding. The required
path is `dev_gate.py`, the line number is 58 and the message is
`string names the submission method`. UTF-8 `Path.read_text` normalizes
newlines before `text.split("\n")` selects the entire physical line.
It must equal `SUBMIT_METHOD = "submit_alpha"`. Exactly one statement in
`tree.body` must intersect that line. It must be an `ast.Assign` starting
and ending on 58 with one `ast.Name` target named `SUBMIT_METHOD` and an
`ast.Constant` value of `"submit_alpha"`. The filter removes a match only
when the match count is one.

I compared raw findings, the helper and filter for tools, the per-root
audit and the full W0 test in a temporary tree with all 12 source roots.
Synthetic gate files were parsed and scanned without executing their code.
**All 37 negative cases preserved the unauthorized findings and failed W0
for the expected directory.** All three exact detector controls passed.

| Cases | Observed result |
| --- | --- |
| Comment shifts and same-line suffixes with form feed, U+2028, vertical tab, U+0085, U+2029 and space | All six comment shifts retained the line 58 warning. Form feed and space suffixes retained the warning. The other four suffixes retained parse errors. |
| Wrapped keyword, annotation, different target, chain, continued assignment and function parameter | All six retained the warning, including cases with exact line text inside a larger statement. |
| Local duplicate, moved line, nested path, indentation, trailing space, trailing comment and CRLF comment shift | Only the legitimate line 58 warning disappeared from the duplicate pair. Line 60 survived. The other six cases kept all findings. |
| Separate file in each of the 12 roots | Each failed for its own root. |
| Exact detector with LF, CRLF or CR | Each emitted the single expected raw warning and passed after filtering. |

The checkout also emitted just the expected tools warning. Independent
filter checks retained two and three identical warnings and mismatched
paths, locations and messages.

## Baseline controls

**B1 and M2.** In five fresh databases I compared round results with a
direct SQLite query. Each round simulated standard `alpha-1`, simulated
consultant `alpha-2` and checked only consultant `alpha-2`, once. Each
database held one matching check.

| Fixture | Status | Source | Report files |
| --- | --- | --- | --- |
| pass_6_capping_fallback | CHECK_UNVERIFIED | FALLBACK | None |
| pending | CHECKS_PENDING | OFFICIAL | None |
| error | CHECK_UNVERIFIED | UNVERIFIED | None |
| corr_blocked | CORR_BLOCKED | OFFICIAL | None |
| submittable | SUBMITTABLE | OFFICIAL | JSON and Markdown |

The JSON identified consultant `alpha-2`. The offline record CLI returned 0.
The same open connection saw empty history become one row for
`alpha-2 / research_consultant / SUBMITTED / MANUAL`. The event list did
not change.

**M1.** The invalid input gave exactly
`FIELD_TYPE_MISMATCH: ts_delta argument 1 expects MATRIX, got VECTOR`,
consumed zero slots, emitted no events and left both quotas at 20.
The `close` and `vec_avg` controls each simulated twice and checked once.

**M3.** The synthetic base sentinel, guarded client and facade controls
passed. Four blocked HTTP variants reached the rejecting adapter zero
times. The control GET reached it once.

## Verification

PowerShell 5.1 ran with `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1`.
Both independent probe runs exited 0 and removed their temporary trees.
Phase gates remain with the coordinator on main.

| Command | Result | Exit |
| --- | --- | ---: |
| `uv run pytest tests/pipeline/test_wq_zone_c_smoke.py -q` | 18 passed in 10.00s | 0 |
| `uv run pytest tests/unit/test_wq_nosubmit.py tests/unit/test_wq_judge.py tests/unit/test_wq_w05_baseline.py tests/unit/test_wq_w1_seeder.py tests/pipeline/test_wq_zone_c_smoke.py -q` | 216 passed in 63.90s (0:01:03) | 0 |
| `uv run mypy --strict tests/pipeline/test_wq_zone_c_smoke.py` | Success: no issues found in 1 source file | 0 |
| `uv run python tools/dev_gate.py --task T1A_05` | GATE PASSED | 0 |
