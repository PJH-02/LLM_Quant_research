---
task_id: T0_01
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 4
major_count: 4
---
## Findings

Attempt 2 at `82c626578a08b856d9f57937368ad9602ab2341c` against `main`. Hold the merge. The original examples from the review of `51c5d72` now pass their regression checks. The following independent cases still fail. No task attestation was issued.

### BLOCKER

1. **Executable submission paths still pass the AST audit** (prior B1). `tools/dev_gate.py:150–213,243–258` catches aliased imports and direct calls outside the blocking definition. It exempts every constant inside any override named `submit_alpha`. In the designated client, a method body containing `return getattr(c, 'submit_alpha')()` produced no finding. The same lookup in an ordinary runtime file was flagged. Separate research files containing `from importlib import import_module as load` followed by `load('GenomicWQB.server.worker')`, or `s.post(f'/alphas/{ident}/submit')`, also passed. A direct forbidden worker import in a new `knowledge/plugin.py` was never scanned. Restrict the exemption to the blocking definition and diagnostic, check literal dynamic imports and submission URL templates, and include changed Python files outside the fixed directories under the dev-loop §2 exceptions.

2. **Windows environment writes and archive references escape detection** (prior B2). `tools/dev_gate.py:140–147,208–239` catches the six tested uppercase writes and backslash paths. On this Windows target, `os.environ['alpha_unseal'] = '1'` addresses the same variable. It passed, as did `os.environ.__setitem__('ALPHA_UNSEAL', '1')` and `payload = {'ALPHA_UNSEAL': '1'}` followed by `os.environ.update(payload)`. The ordinary path expression `Path('history') / 'example.md'` passed because the directory literal lacks a trailing separator. Conversely, `metadata.update({'note': 'ALPHA_UNSEAL'})` was reported as an environment write. Check environment receivers and keys, Windows case semantics, locally bound literal mappings and path components.

3. **Normalization hides an unowned rename source** (prior B3 and M2). `tools/dev_gate.py:78–96,109–116` now reports the original `base.txt` source of both staged and committed renames. But `tools/validate_dag.py:67` strips meaningful whitespace from Git names. In a temporary Windows repo, commit a file named `" owned.txt"` with one leading space on main. On a task branch rename it to `new.txt` and commit. With only `["owned.txt", "new.txt"]` allowed, Git reported `R100\0 owned.txt\0new.txt\0` and `check_owned_paths` returned `[]`. An untracked file with that leading space also passed. Preserve literal Git names separately from pattern parsing. Case, slash, dot-component and ordinary repository escape tests passed.

4. **Verification can accept unreviewed implementation bytes** (prior B4). `tools/review_attest.py:80–95,225–232` compares HEAD to the worktree without independently checking the index. After a valid review-only commit, change `code.py` from `x = 1` to `x = 2`, stage it, then restore only the worktree to `x = 1`. Git reported `MM code.py` and `git show :code.py` returned `x = 2`, yet verification returned `(True, [])`. After committing the changed code, the stale digest failed as expected, but replacing only JSON `diff_sha256` with the current digest also returned `(True, [])` while `git_head_sha` still named the old implementation. Require a clean implementation index and worktree at verification and compare the non-review tree to the recorded implementation commit. An ancestor check alone allows later code commits.

### MAJOR

1. **One spec can still back two tasks** (prior M1). `tools/validate_dag.py:123–139` rejects identical strings and now rejects absent or invalid reviewer families. Two tasks with disjoint paths, valid families and one physical spec referenced as `plans/tasks/T1.md` and `plans/tasks/./T1.md` yielded `DagValidationResult(ok=True, task_count=2, errors=[])`. Use the same canonical, repository-confined path for uniqueness and reverse registration.

2. **External snapshots miss changes and suppress status errors** (prior M3). `tools/dev_gate.py:261–317` now checks the active branch, HEAD and status return code during validation. In a temporary pinned repo, snapshot a modified `base.txt` and an untracked directory containing `x`. Rewrite the modified file and add `y` under that directory. Both snapshots were `[' M base.txt', '?? untracked/']` and validation returned `[]`. A non-repo directory produced a status error (exit 128) in validation but `external_snapshot` silently recorded an empty list. Propagate capture errors, enumerate untracked files individually and fail closed when unchanged contents cannot be established within read permissions.

3. **Docker exclusion fails for existing markers and module invocation** (prior M4). `tools/dev_gate.py:341–363` leaves both `uv run pytest -m docker` and `uv run python -m pytest tests` unchanged with `skip_docker=True`. The first selects Docker explicitly and the second mistakes Python's module option for a pytest marker. Parse pytest arguments after the executable or module and combine any marker with `not docker`. Construction only, no Docker jobs launched. The canonical commands inspected through P2 did receive the exclusion. Selection returned 7 tasks for P0, 21 each for P1A and P1B at their shared rank, 25 for P2 and an error for P9. P0 did not require Docker.

4. **Conflicting review verdicts are accepted** (prior B4). `tools/review_attest.py:95–106` uses last-key-wins YAML parsing. Replacing a single PASS line with consecutive `verdict: FAIL` and `verdict: PASS` lines and refreshing only `review_sha256` yielded `(True, [])`. Reject duplicate frontmatter keys at creation and verification. A single FAIL, integer blocker count 1, matching same-family declarations and a mismatched reviewer agent were each rejected independently, even with a refreshed review hash.

## Verification Summary

- Clean `PJH/t0-01-scaffold` at the requested SHA before writing this report. Inspected `git diff main...82c626578a08b856d9f57937368ad9602ab2341c` and matched all 21 additions (3,431 lines) to disk, including the 20 owned paths and prior review. Baseline `git diff --check main...HEAD` exited 0. All six archive entries and 13 active specs are non-indexable.
- PowerShell with `PYTHONUTF8=1`. `uv lock --check` exited 0. `uv sync --dev --check` exited 0 with 52 packages and `Would make no changes`. The existing environment needed no sync.
- `uv run pytest tests/unit/test_dev_gate.py -q` exited 0 with `27 passed in 21.45s`. `uv run python tools/validate_dag.py` exited 0 with `OK (32 tasks)`.
- `uv run python tools/dev_gate.py --task T0_01` exited 0 with `GATE PASSED`. All seven steps passed, including Ruff check and format, mypy and authorized read-only external Git checks. Prior M5 is resolved for the reviewed diff. Independent inspection of `_static_targets` confirmed `knowledge/__init__.py` in both lists.
- The suite uses real temporary Git repositories and AST parsing. No mocks concealed the results. Tests at `tests/unit/test_dev_gate.py:229–259` put the bad call outside the exempt method. Lines 291–330 combine FAIL with one blocker and separately test a helper. Lines 368–421 cover new top-level dirt and simple command/target lists. These assertions leave the cases above untested.
- Independent temporary Git fixtures accepted a review-only commit and rejected ordinary unstaged, staged and committed edits with the original digest. All dangerous source examples were parsed only. No external source files were inspected and no submission or environment write was executed by those examples.
