---
task_id: T1A_05
commit_sha: e3883579f0442aa19b66298f0f1e2afd8e68086c
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 0
major_count: 1
---

# T1A_05 cross-family review · Attempt 4

**FAIL · M4 remains open.** The original duplicate now fails W0 correctly.
The filter can still discard a finding for a different assignment on line 58.
B1 and M1–M3 remain resolved. No attestation issued.

## M4 · Major · The raw line and AST can refer to different code

In `tests/pipeline/test_wq_zone_c_smoke.py:391–400`, `text.splitlines()`
treats form feed (`\f`) and Unicode line separator (`\u2028`) as line
breaks. Python counts neither as a new source line inside a comment. The
AST check accepts **any** top-level assignment at line 58. As a result, the
text can match the detector inside a comment while the finding names a
different assignment. Lines 403–419 then remove the only warning.

I set the smoke module's `ROOT` to a temporary tree containing a harmless
Python file in each of the 12 in-scope directories. I wrote this source
to its `tools/dev_gate.py` as UTF-8. I compiled and scanned the synthetic
source without importing or executing it.

```python
source = (
    "\n" * 56
    + '#\fSUBMIT_METHOD = "submit_alpha"\n'
    + 'OTHER = "submit_alpha"\n'
    + 'def probe(client):\n'
    + '    getattr(client, OTHER)("test")\n'
)
```

- `source.splitlines()[57]` is `SUBMIT_METHOD = "submit_alpha"`.
  Physical line 58 is `OTHER = "submit_alpha"`. The AST confirms target `OTHER`.
- `audit_wqb_no_submit_static(ROOT / "tools")` returned
  `dev_gate.py:58: string names the submission method`.
  `_audit_roots(ROOT, ["tools"])["tools"]` returned `[]`.
  The full `test_w0_static_and_runtime_nosubmit_gate` passed.
- Substituting `\u2028` reproduced the same result. Replacing either separator
  with a space retained the warning and failed W0 for `tools`.
- A second case put the detector and extra code on the same physical line.
  With 57 preceding newlines, the Python string
  `'SUBMIT_METHOD = "submit_alpha"\f; getattr(client, SUBMIT_METHOD)("test")\n'`
  produced both an assignment and a call in the AST. W0 again dropped the
  sole finding and passed.

**Required fix.** Use `text.split("\n")` on the newline-normalized
`Path.read_text` result to compare the full physical line with the exact
detector text. Keep the module-level assignment, location, message and
single-match checks. Add regressions requiring the warning to survive both
the comment and same-line suffix cases. Checking just the AST target would
still miss the suffix case.

## Controls that passed

- The checkout produced only the expected line 58 warning before filtering.
  The exact synthetic detector alone passed W0. Attempt 3's function-local
  duplicate and indirect call produced warnings at lines 58 and 60. Line 60
  survived and W0 failed for `tools`.
- W0 also rejected the moved, nested, indented, trailing-space, function
  parameter and extra-assignment cases. Direct filter probes retained
  duplicate identical diagnostics (two and three copies) and a changed
  message. A separate file with the assignment failed W0 in each of 12 roots.
- **B1 and M2.** I checked fresh SQLite databases for all five rounds.
  Each recorded the standard simulation for `alpha-1`, the consultant
  simulation for `alpha-2` and a single consultant check for `alpha-2`.
  Each round's state matched its one persisted check.

| Fixture | State | Source | Report files |
| --- | --- | --- | --- |
| pass_6_capping_fallback | CHECK_UNVERIFIED | FALLBACK | None |
| pending | CHECKS_PENDING | OFFICIAL | None |
| error | CHECK_UNVERIFIED | UNVERIFIED | None |
| corr_blocked | CORR_BLOCKED | OFFICIAL | None |
| submittable | SUBMITTABLE | OFFICIAL | Markdown and JSON |

The JSON identified the consultant's `alpha-2`. The manual CLI exited 0.
The same open database connection saw history go from empty to one
`alpha-2 / research_consultant / SUBMITTED / MANUAL` record. There was
no further simulated BRAIN event.

- **M1.** The VECTOR input to `ts_delta` returned exactly
  `FIELD_TYPE_MISMATCH: ts_delta argument 1 expects MATRIX, got VECTOR`.
  It consumed zero slots, emitted no events and left both quotas at 20.
  The valid `close` and `vec_avg` controls each completed two simulations
  and one check.
- **M3.** The synthetic base sentinel, guarded client and facade checks
  passed. Four blocked HTTP variants reached the rejecting adapter zero
  times. The control GET reached it once.

## Scope and verification

The diff from `3026801393e1d20c91f00c5ba1bda27e5f563c17` changed only
`tests/pipeline/test_wq_zone_c_smoke.py`. No pipeline initializer exists.
The baseline, commit and three-dot diff checks against main were clean.
Temporary probes exited 0 and their trees were removed. All probes were
offline. The following commands ran in PowerShell 5.1 with `PYTHONUTF8=1`
and `PYTHONDONTWRITEBYTECODE=1`.

| Command | Result | Exit |
| --- | --- | ---: |
| `uv run pytest tests/pipeline/test_wq_zone_c_smoke.py -q` | 10 passed in 9.52s | 0 |
| `uv run pytest tests/unit/test_wq_nosubmit.py tests/unit/test_wq_judge.py tests/unit/test_wq_w05_baseline.py tests/unit/test_wq_w1_seeder.py tests/pipeline/test_wq_zone_c_smoke.py -q` | 208 passed in 51.07s | 0 |
| `uv run mypy --strict tests/pipeline/test_wq_zone_c_smoke.py` | Success: no issues found in 1 source file | 0 |
| `uv run python tools/dev_gate.py --task T1A_05` | GATE PASSED | 0 |

The required suite does not cover the source-line mismatch. Recheck M4
before attestation. Phase gates remain deferred to main.
