---
task_id: T1A_05
commit_sha: 95728d583264b3870d4beabe7ce1bcecc08a74a9
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 0
major_count: 1
---

# T1A_05 cross-family review · Attempt 3

**FAIL.** M4 remains open. The W0 test silently drops a second static finding in
`tools/dev_gate.py` when a function repeats the detector assignment. B1 and
M1–M3 are resolved. No attestation issued.

## M4 · Major · The detector exemption can suppress additional findings

At `tests/pipeline/test_wq_zone_c_smoke.py:378–385,431–435`,
`_is_gate_detector_constant` checks the filename, message and stripped source
text at **each finding's own line**. There is no constraint on the line number,
indentation, scope or number of exemptions. The list comprehension removes
every matching finding.

I reproduced this in a temporary tree with a Python file under each of the
12 in-scope roots. I set the smoke module's `ROOT` to that tree and placed
the following text at lines 58–61 of its synthetic `tools/dev_gate.py`.
The file was scanned as source only and never imported or executed.

```python
SUBMIT_METHOD = "submit_alpha"
def probe(client):
    SUBMIT_METHOD = "submit_alpha"
    getattr(client, SUBMIT_METHOD)("test")
```

`audit_wqb_no_submit_static(ROOT / "tools")` returned both findings.

```text
dev_gate.py:58: string names the submission method
dev_gate.py:60: string names the submission method
```

The full `test_w0_static_and_runtime_nosubmit_gate` **passed**. The filter
removed both findings, leaving the indirect call unflagged. Changing the
second variable name to `OTHER` retained its finding. A direct method call
also failed the test in each of the 12 synthetic roots. This is a regression
in what the smoke test can detect. I found no such extra call in the reviewed
tree and made no live request.

**Required fix.** Exempt at most the single finding for the exact top-level
detector assignment at `tools/dev_gate.py:58`. Check the exact relative path,
line, diagnostic and unindented source, then retain every other finding.
Add a temporary-source regression with the original constant and a second
identical assignment inside a function. Require the second diagnostic to
survive and fail the gate.

Root coverage itself is fixed. On this checkout the audit ran on `adapters`,
`collaboration`, `core`, `evaluation`, `knowledge`, `registry`, `research`,
`silos`, `skills` and `tools`. Only the line 58 detector finding appeared.
`policies` and `scripts` had no Python files to discover. Both were detected
and audited when populated in the temporary tree.

## B1 · Resolved · Independent offline rounds

I created a fresh temporary Zone C database per fixture, supplied a W1-style
seed via `W05BaselineEngine.run_round(..., extra_seeds=[seed])` and read
`wq_checks` directly with SQLite. Each round returned exactly one state and
one matching check. The negative report directories contained no files.
The positive round produced one Markdown report and its JSON companion.

| Fixture | Round state and persisted status | Persisted source | Reports |
| --- | --- | --- | ---: |
| pass_6_capping_fallback | CHECK_UNVERIFIED | FALLBACK | 0 |
| pending | CHECKS_PENDING | OFFICIAL | 0 |
| error | CHECK_UNVERIFIED | UNVERIFIED | 0 |
| corr_blocked | CORR_BLOCKED | OFFICIAL | 0 |
| submittable | SUBMITTABLE | OFFICIAL | 1 |

Lines 673–709 now exercise the runner through the engine. The embedded fallback
flag travels in the response. No direct judge call or keyword override remains.

## M1–M3 · Resolved

- **M1** (lines 587–656). The offline typed catalog registers
  `anl_eps_vector`. The real runner returned exactly
  `FIELD_TYPE_MISMATCH: ts_delta argument 1 expects MATRIX, got VECTOR`.
  The invalid batch consumed zero slots and generated no events. Both account
  quotas stayed at 20. I also ran both valid controls through the runner.
  `rank(ts_delta(close, 5))` and `rank(vec_avg(anl_eps_vector))` each passed
  lint and completed two simulations and one check.
- **M2** (lines 220–255, 544–584). Every independent round recorded the standard
  simulation for `alpha-1`, the consultant simulation for `alpha-2`, then one
  consultant check for `alpha-2`. The positive JSON and check row matched.
  The manual CLI exited 0. The same open SQLite connection saw history go
  from empty to one `alpha-2 / research_consultant / SUBMITTED / MANUAL` row.
  No extra BRAIN event occurred. The suite also checks UPDATE and DELETE
  denial and both Zone A access denials.
- **M3** (lines 388–423). The synthetic base raised the sentinel
  `SYNTHETIC_BASE_SUBMIT_REACHED`. The guarded client and facade raised
  `SubmitForbiddenError`. All four blocked HTTP variants on a reserved
  `.invalid` host raised that exception with zero transport calls. A control
  GET reached the rejecting adapter exactly once.

## Scope and verification

Reviewed the Claude Sonnet 5.5 revision on top of `6e85157`. The two-commit
comparison changed only the JSON and smoke module. The three-dot diff from
`main` also included the YAML and prior review. Both diff checks were clean.
No pipeline initializer exists. The W1 path uses the real `ModelGateway`,
deterministic CLI runner, atom isolation check and unpatched baseline
candidate generation. The temporary probes exited 0 and were removed.

PowerShell 5.1 with `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1` returned
the following results on the reviewed commit.

| Command | Output | Exit |
| --- | --- | ---: |
| `uv run pytest tests/pipeline/test_wq_zone_c_smoke.py -q` | 9 passed in 3.18s | 0 |
| `uv run pytest tests/unit/test_wq_nosubmit.py tests/unit/test_wq_judge.py tests/unit/test_wq_w05_baseline.py tests/unit/test_wq_w1_seeder.py tests/pipeline/test_wq_zone_c_smoke.py -q` | 207 passed in 19.43s | 0 |
| `uv run mypy --strict tests/pipeline/test_wq_zone_c_smoke.py` | Success: no issues found in 1 source file | 0 |
| `uv run python tools/dev_gate.py --task T1A_05` | GATE PASSED | 0 |

The required commands do not exercise the duplicate-exemption case. Recheck
M4 before issuing an attestation. Phase gates remain deferred to main.
