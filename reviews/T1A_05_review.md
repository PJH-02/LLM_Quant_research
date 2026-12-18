---
task_id: T1A_05
commit_sha: df6795efbca58de7b899cc3f34c92d74972528f0
implementer_family: google
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 1
major_count: 4
---

# T1A_05 cross-family review

**FAIL.** The real offline round promoted the supplied summary fallback to an official
SUBMITTABLE record and wrote a candidate report. UD-04 requires this case to fail
closed. No attestation issued.

## B1 · The negative test bypasses a reproducible fallback promotion

At `tests/pipeline/test_wq_zone_c_smoke.py:346–379`, the test discards the runner
and supplies `is_summary_fallback=True` directly to the judge. In the actual flow,
`adapters/genomic_wqb/headless_runner.py:256–262` passes only the response
dictionary. The judge uses a separate keyword defaulting to false
(`silos/worldquant/judge.py:299,365–389`). The fixture's embedded flag therefore
does not prevent its single PASS from being treated as official.

I reproduced this with a fresh temporary directory per case, the test's
`_offline_context`, and the following inputs. The seed matches the W1 example.

```python
responses, _, _, ledger, _, runner, brain, stub = _offline_context(tmp_path)
brain.check_response = responses["pass_6_capping_fallback"]
seed = WQCandidateSpec("rank(ts_delta(close, 5))", {"region": "USA", "delay": 1},
                       None, "liquidity", "w1_knowledge")
engine = W05BaselineEngine(runner, wqb_root=stub, reports_dir=tmp_path / "reports")
result = engine.run_round(campaign_id="offline-wq", round_num=1, extra_seeds=[seed])
rows = ledger.query_events(table="wq_checks")
```

| Fixture | Round state | Ledger source | Reports |
| --- | --- | --- | ---: |
| pending | CHECKS_PENDING | OFFICIAL | 0 |
| error | CHECK_UNVERIFIED | UNVERIFIED | 0 |
| pass_6_capping_fallback | SUBMITTABLE | OFFICIAL | 1 |
| corr_blocked | CORR_BLOCKED | OFFICIAL | 0 |
| submittable | SUBMITTABLE | OFFICIAL | 1 |

The JSON report also contained a SUBMITTABLE snapshot for the fallback.
Passing the keyword directly returned CHECK_UNVERIFIED. This demonstrates a
pre-existing runner/judge integration defect hidden by the new test. Route that
fix to the upstream owner. Exercise the negative payloads through independent
rounds and assert the exact state, the mirrored status and source, and absence
of candidate reports. Keep the failing regression until the upstream fix lands.

## M1 · No type-mismatched seed reaches validation

At lines 316–343 the only draft contains an unknown field. It is rejected by
the allowlist, then the runner receives an empty list. The MATRIX/VECTOR case
only compares a JSON string to a constant. The temporary lint module at lines
62–66 accepts every nonempty expression. A regression that accepts every
wrongly typed registered field would pass.

Use a registered field with a genuine incompatible operator input type and a
matching valid control. Exercise the real pre-simulation rejection path with
an offline typed catalog or lint response. Assert the specific rejection,
zero simulation calls and unchanged quota for the invalid case. If validation
is missing upstream, report the gap and retain the regression.

## M2 · The account check and manual handoff are unverified

At lines 114–125 only simulations append to `brain.calls`. The `all` at lines
301–303 therefore always succeeds over an empty sequence. My successful round
logged just the standard and consultant simulations. A wrong-account check
would receive the same response. Lines 299–313 check file existence and
record a hardcoded alpha ID through the mirror, which accepts an independent
manual record. The separate CLI test uses a different ledger and alpha.

Record each check's alias and alpha ID. Require exactly one consultant check
on the consultant simulation's ID after the standard simulation. Match it
against the report and `wq_checks`, then record that reported identity through
the CLI on the same Zone C database and verify the resulting history row.

## M3 · The W0 probes share a failure path and lack offline containment

At lines 48–60 and 223–237 the synthetic base method delegates to the same
HTTP path that the second probe tests. If the method override disappeared,
the HTTP guard alone could satisfy both exception assertions. This client also
lacks the rejecting adapter mounted at line 112 on other clients. A regression
in HTTP blocking could send the probe to a real service host.

Make the synthetic base method raise a distinct assertion if reached. Use a
reserved invalid host and a rejecting transport for the HTTP probe. Require
the guard exception and zero transport calls independently of the method test.

## M4 · The static audit omits Python packages

Lines 209–222 use a fixed list that excludes tracked Python files under
`knowledge/` and `tools/`. A forbidden import added there would evade this
test. Cover all in-scope Python package and executable roots under §7, using
the repository exclusions and checking coverage so new roots cannot silently
escape inspection.

## Scope and independent verification

- Reviewed the Google implementation by antigravity / gemini-4-hydrogen.
  The branch diff from merge base `32d789b` contains only the two requested
  fixtures and smoke module. The direct comparison with `main` at `748b7f5`
  also reflects main-only T1B_05 work. Both diff checks exited 0. The worktree
  started clean. Neither the pipeline initializer nor stale stub tree exists.
- The JSON contains the seven requested payloads plus the type mismatch.
  The YAML loader produced four KnowledgeAtom objects. Three public atoms pass
  filtering and including the Own atom raises the isolation error.
- The happy path uses the real gateway, budget, initialized Zone C ledger,
  mirror, seeder, baseline with extra seeds, runner, router and judge. No
  MagicMock or candidate generator replacement. Synthetic modules live in
  temporary directories. The separate manual CLI, SQLite UPDATE and DELETE
  denial, and both Zone A denial checks passed.
- Both pinned external repositories were clean at baseline, with zero GenomicWQB
  bytecode files. The task gate also passed its external repository check.

With `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1`, I obtained the following
results on the reviewed commit.

| Command | Result | Exit |
| --- | --- | ---: |
| `uv run pytest tests/pipeline/test_wq_zone_c_smoke.py -q` | 5 passed | 0 |
| `uv run pytest tests/unit/test_wq_nosubmit.py tests/unit/test_wq_judge.py tests/unit/test_wq_w05_baseline.py tests/unit/test_wq_w1_seeder.py tests/pipeline/test_wq_zone_c_smoke.py -q` | 160 passed | 0 |
| `uv run mypy --strict tests/pipeline/test_wq_zone_c_smoke.py` | No issues | 0 |
| `uv run python tools/dev_gate.py --task T1A_05` | GATE PASSED | 0 |

The additional offline probe completed with exit 0 and printed the observations
above. The fallback result violates acceptance despite the passing commands.
