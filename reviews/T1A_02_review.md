---
task_id: T1A_02
commit_sha: e0cf2b62b10997ec1e01790f2d76db1781270923
implementer_family: google
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 2
major_count: 0
---

# T1A_02 UD-04 embedded fallback review

The hotfix closes the top-level fallback cases in the brief. Two response shapes still let unverified checks qualify as official. Both behaviors also reproduced on `main` at `748b7f5`.

## Blocker 1 — The judge ignores fallback markers beside nested checks

`silos/worldquant/judge.py:75–105, 175–177, 347–349, 400–424`

`_extract_checks` accepts checks from `is.checks` when top-level checks are absent. The new fallback detector reads only the outer dictionary. The following response therefore reaches the all-pass branch even though the object supplying the checks explicitly labels them as fallback.

```json
{"is":{"source":"FALLBACK","checks":[{"name":"LOW_SHARPE","result":"PASS"}]},"required_checks":["LOW_SHARPE"]}
```

All ten nested variants returned `OFFICIAL / SUBMITTABLE` and reported `is_summary_fallback=False`. UD-04 requires `FALLBACK / CHECK_UNVERIFIED` with the report flag set. Inspect both the outer response and the object supplying the checks. A fallback marker in either must take precedence. Add regression tests for nested markers and a clean nested control.

## Blocker 2 — The judge promotes an explicitly unverified source

`silos/worldquant/judge.py:85–87, 400–424`

```json
{"source":"UNVERIFIED","checks":[{"name":"LOW_SHARPE","result":"PASS"}],"required_checks":["LOW_SHARPE"]}
```

The source comparison recognizes only `FALLBACK`. The all-pass branch then replaces the explicit `UNVERIFIED` source with `OFFICIAL` and assigns `SUBMITTABLE`. Preserve `UNVERIFIED / CHECK_UNVERIFIED` for this input. Test it alongside clean `OFFICIAL` and omitted-source controls, keeping fallback precedence.

## Verification

Both examples use `evaluate_tier2_submission_checks("probe", "wq_rc_main", "research_consultant", payload)` without a fallback keyword. The temporary probe scripts were removed.

| Check | Result | Exit |
| --- | --- | --- |
| `git diff --check main..e0cf2b62b10997ec1e01790f2d76db1781270923` | Clean. Only the judge and its unit test changed in the implementation diff. | 0 |
| `uv run pytest tests/unit/test_wq_judge.py -q` | 20 passed | 0 |
| `uv run mypy --strict silos/worldquant/judge.py tests/unit/test_wq_judge.py` | Both files passed | 0 |
| `uv run python tools/dev_gate.py --task T1A_02` | GATE PASSED | 0 |
| Independent controls | All 25 passed, including ten outer markers, the string keyword, clean passes, duplicates, submit-only, pending, error, correlation and fallback precedence | 0 |
| Markers next to `is.checks` | All ten failed, covering both source spellings, three flag names, unexpected values and both reason fields | 1 |
| Explicit `UNVERIFIED` source | Failed | 1 |
| Comparison with `main` | Confirmed the top-level fallback fix and reproduced both remaining issues | 0 |

The tracked task specification is `plans/tasks/T1A_02_wq_two_tier_judge_and_ledger.md`. The filename in the brief was absent. No attestation was issued.
