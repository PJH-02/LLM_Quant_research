---
task_id: T1A_02
commit_sha: fb9e84435fe73d79fa83aa38ce39c47be6789b0b
implementer_family: google
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 2
major_count: 0
---

# T1A_02 UD-04 embedded fallback re-review

Attempt 2 fixes both examples from the prior review. All ten fallback markers beside `is.checks` now produce `FALLBACK / CHECK_UNVERIFIED` with `is_summary_fallback=True`. Explicit `UNVERIFIED` at either level stays unverified. Two other inputs still qualify for manual submission despite missing or contradictory provenance.

Both examples below reproduce with `evaluate_tier2_submission_checks("probe", "wq_rc_main", "research_consultant", payload)` and no keyword arguments.

## Blocker 1 — A required check marked as fallback counts as official

`silos/worldquant/judge.py:75–90, 127–132, 234–253, 442–466`

```json
{"checks":[{"name":"LOW_SHARPE","result":"PASS","source":"FALLBACK"}],"required_checks":["LOW_SHARPE"]}
```

The judge returns `OFFICIAL / SUBMITTABLE` with `is_summary_fallback=False`. The traversal follows only dictionary values. It skips the list that contains the checks, while `_extract_checks` uses the same list to count the required pass. The result is identical with `is_summary_fallback: true` or `source: "UNVERIFIED"` on the check, including when the list is under `is.checks`.

Inspect the dictionaries supplying individual results in both supported lists. Preserve cycle protection and fallback precedence. Add regression cases for all three markers at both locations. Fallback must produce `FALLBACK / CHECK_UNVERIFIED` with the flag set. An unverified check must produce `UNVERIFIED / CHECK_UNVERIFIED` when no fallback marker is present.

## Blocker 2 — Blank source strings qualify as official

`silos/worldquant/judge.py:130–144, 438–466`

```json
{"is":{"source":"  ","checks":[{"name":"LOW_SHARPE","result":"PASS"}]},"required_checks":["LOW_SHARPE"]}
```

The `not normalized` condition accepts an explicitly supplied empty or whitespace-only string. All four combinations of these strings at the outer level and beside `is.checks` produced `OFFICIAL / SUBMITTABLE`. A blank string is an unrecognized source under the review criteria.

Keep the omitted and null controls. For a supplied string, allow only normalized `OFFICIAL` past the source check, with `FALLBACK` still handled first. Test both blank forms at both levels for `UNVERIFIED / CHECK_UNVERIFIED`.

## Verification

| Check | Result | Exit |
| --- | --- | --- |
| `git diff --check` before review and `git diff --check main..fb9e84435fe73d79fa83aa38ce39c47be6789b0b` | Clean | 0 |
| Implementation diff against `main` at `748b7f5`, excluding reviews | Only `silos/worldquant/judge.py` and `tests/unit/test_wq_judge.py` changed | 0 |
| `uv run pytest tests/unit/test_wq_judge.py -q` | 22 passed | 0 |
| `uv run mypy --strict silos/worldquant/judge.py tests/unit/test_wq_judge.py` | Both files passed | 0 |
| `uv run python tools/dev_gate.py --task T1A_02` | GATE PASSED | 0 |
| Independent baseline | 25/25 passed across outer markers, string keyword, clean controls, duplicates, submit-only flags, pending, error, correlation and precedence | 0 |
| Nested markers and cycles | 15/15 passed, including a clean control and four cyclic graphs, one 1,500 levels deep | 0 |
| Source values and precedence | 37/37 passed for mixed case, nonblank unknowns, non-string inputs, official, omitted, null and conflicting sources | 0 |
| Individual check provenance | 2/8 passed. Only the two official controls passed. | 1 |
| Blank source strings | 0/4 passed | 1 |

The temporary probe script was removed. The pinned external repositories were clean and GenomicWQB contained zero `.pyc` files. The prior attestation was removed. No new attestation was issued.
