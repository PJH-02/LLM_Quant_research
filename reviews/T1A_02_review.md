---
task_id: T1A_02
commit_sha: df17e60c0b4469dbcb873a0eeb1be825d72ec265
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: PASS
blocker_count: 0
major_count: 0
---

# T1A_02 UD-04 provenance re-review, attempt 3

**PASS.** Both blockers from the review at `6a91568` are resolved. No new blocker or major finding arose in the fallback and source changes.

## Findings

1. **Individual checks now participate in provenance decisions.** In `silos/worldquant/judge.py`, `_iter_payload_dicts` uses a stack and tracks container identities across dictionaries, lists and tuples. With a required `LOW_SHARPE` pass in either `checks` or `is.checks`, a check carrying `source="FALLBACK"`, a true or malformed fallback flag, or a fallback reason produced `FALLBACK / CHECK_UNVERIFIED` with `is_summary_fallback=True`. Fallback took precedence over conflicting sources. With no fallback marker, unverified, unknown and non-string sources produced `UNVERIFIED / CHECK_UNVERIFIED` with the flag false.
2. **Blank sources now fail closed.** `_has_non_official_source` accepts a supplied string only when it normalizes to `OFFICIAL`. Empty and whitespace-only values failed closed at the root, beside `is.checks` and on checks in both lists. Omitted, null and normalized official sources preserved `OFFICIAL / SUBMITTABLE` for complete all-pass controls.

## Independent verification

The probes used the real Tier-2 judge with a research consultant account alias. For each payload case, two evaluations agreed with the expected lifecycle, snapshot and provenance. Container identities and contents stayed unchanged. Both temporary scripts were removed.

| Probe coverage | Passed |
| --- | ---: |
| Root and nested container markers, invalid sources, blanks and clean controls | 174/174 |
| Individual check markers, invalid sources, blanks and clean controls | 116/116 |
| Combinations of root, nested and check sources | 125/125 |
| Second-position checks and tuple-valued checks | 20/20 |
| Cycles and shared references at depths 0, 1,500 and 2,100, with each reachable dictionary visited once | 30/30 |
| Keywords, result states, duplicates, submit-only flags, precedence, correlation IDs, dictionary checks, repeated reuse, missing responses and role guard | 165/165 |
| Supplemental tuple metadata and simultaneous outer and nested lists | 24/24 |

The tuple metadata cases isolate traversal while keeping the check list valid. A tuple used as the check collection itself remains unsupported by `_extract_checks`.

| PowerShell 5.1 command | Result | Exit |
| --- | --- | ---: |
| `git diff --check` before review and `git diff --check main..df17e60c0b4469dbcb873a0eeb1be825d72ec265` at the initial base | Clean | 0 |
| `uv run pytest tests/unit/test_wq_judge.py -q` | 28 passed | 0 |
| `uv run mypy --strict silos/worldquant/judge.py tests/unit/test_wq_judge.py` | Both files passed | 0 |
| `uv run python tools/dev_gate.py --task T1A_02` | All stages passed | 0 |

## Scope and follow-up

At review start, `main` was `748b7f5`. The two-dot diff contained only `silos/worldquant/judge.py`, `tests/unit/test_wq_judge.py`, this report and deletion of the prior attestation. During verification, `main` advanced to `2de1133`. Its four unrelated T1A_03 paths then appeared in the two-dot comparison. The merge base remained `748b7f5` and the three-dot diff still contained exactly the four expected paths. The attempt 3 commit itself changed only the judge and its tests.

**Existing minor finding from the main-branch review (MINOR-E).** A separate probe reproduced `SUBMITTABLE` for an otherwise complete all-pass list under `is.checks` with `is.requires_submit_only_check=True`. The parser reads this flag at the root and on individual checks. The sibling location is outside the documented flag locations and the provenance patch leaves that parser unchanged. A follow-up should honor or reject this nested flag explicitly.
