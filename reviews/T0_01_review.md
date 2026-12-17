---
task_id: T0_01
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 4
major_count: 5
---
## Findings

Reviewed `51c5d727c700870a8574f545d14544aad132e1c6` against `main`. Hold the merge until the following cases have regression tests and pass a fresh review.

### BLOCKER

1. **The submission guard exempts executable code.** `tools/dev_gate.py:123–144,179–180` skips the whole no-submit client. A fixture at `adapters/genomic_wqb/nosubmit_client.py` containing a forbidden worker import and `client.submit_alpha(1)` produced zero findings. In another runtime file, `from pkg import submit_alpha as fn` followed by `fn()` also passed. Parse the client and exempt only the blocking override's definition name. Check imported symbol names before aliasing and scan function bodies.
2. **Runtime writes and Windows archive paths escape the audit.** `tools/dev_gate.py:145–167` checks top-level call arguments and literal forward-slash substrings. A runtime fixture containing `os.environ.update({'ALPHA_UNSEAL': '1'})` and `r'history\example.md'` passed. Check mapping keys in environment updates and normalize Windows path separators before matching. The examples were parsed only.
3. **A committed rename can delete an unowned file.** `tools/dev_gate.py:78–97` collects only the destination of a committed rename from Git's name-only output. In a clean fixture branch, a committed `base.txt → owned.txt` rename showed `R100` and passed with only `owned.txt` allowed. Use `--no-renames` for the committed comparison or parse both names from NUL-delimited status records.
4. **Verification can approve a review that says FAIL.** `tools/review_attest.py:178–208` checks the JSON verdict and the Markdown digest independently. In a temporary repository I changed the review to `FAIL` with one blocker. The stale digest failed, then changing only `review_sha256` in the JSON made verification return `(True, [])`. Reparse the review during verification, require PASS and integer zero, and compare task, families and reviewer identity with the payload. Share validation with creation.

### MAJOR

1. **DAG registration and family checks accept incomplete assignments.** `tools/validate_dag.py:99–117,138–146` accepted two tasks sharing one existing spec and separately accepted a reviewer without a family. Track each canonical spec's owner, require a one-to-one mapping to task specs, and validate both families against the allowed set before comparing them.
2. **Parallel ownership misses Windows aliases.** `tools/validate_dag.py:52–69` returned false for `Core/` versus `core/a.py` and for `core/a.py` versus `core/./a.py`. Normalize case and path components consistently for the Windows target, including the ownership gate. Reject paths escaping the repository.
3. **External integrity checks can pass the wrong checkout.** `tools/dev_gate.py:190–209` accepted a temporary repository on a different branch and commit while its local `main` still pointed at the pin. It also discards the status command's exit code and has no pre-run comparison for pre-existing changes. Verify the checked-out branch and HEAD, fail on Git errors, and compare with a pre-run snapshot when applicable.
4. **Phase and Docker selection are ineffective.** `tools/dev_gate.py:266–279` uses only the presence of a phase argument. Any phase name selects the entire suite and requests Docker by default. With `--skip-docker`, individual task commands still run unchanged. Validate the phase, select tests through that phase, derive Docker requirements from selected tasks and apply exclusions to task runs too.
5. **Changed Python files can miss static checks.** `tools/dev_gate.py:34–44,255–263` uses fixed directory lists. Even this diff's `knowledge/__init__.py` falls outside Ruff and mypy. Include changed Python files in lint and formatting, and changed production modules in strict typing. I checked the omitted package separately with the other directories.

## Verification Summary

- PowerShell 5.1 on Windows. Clean starting worktree. `git diff --check main...HEAD` exited 0. All 20 added files matched the task's ownership list.
- `uv lock --check` exited 0 with 52 packages. Project and lock metadata match the specified Python floor, dependencies, editable build, markers and Ruff settings. All six archive entries and all 13 active specifications are non-indexable.
- `uv run pytest tests/unit/test_dev_gate.py -q` exited 0 with 8 passed. `uv run python tools/validate_dag.py` exited 0 with `OK (32 tasks)`. The supplied tests cover the ordinary prefix collision, cycle and same-family cases.
- Ruff check and format check exited 0 across 16 Python files. Strict mypy exited 0 across 12 source files. The actual branch returned no ownership or runtime AST errors. Both commands in the task's acceptance list passed independently.
- Separate temporary fixtures reproduced the false passes above. Attestation creation rejected FAIL and a nonzero blocker count. Verification accepted a review-only commit and detected unstaged, staged and committed code edits. No real external repository was used for the checkout fixture.
- `uv run python tools/dev_gate.py --task T0_01` exited 0 with `GATE PASSED`. All seven steps passed, including the read-only Git checks authorized by the coordinator. The supplied gate does not exercise the failing cases above.
- No task attestation issued.
