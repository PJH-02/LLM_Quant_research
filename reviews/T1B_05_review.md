---
task_id: T1B_05
commit_sha: 1575e47b2d65c3f3b3c9620fd1e6e6fcb6fb220c
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 1
major_count: 6
---

# T1B_05 cross-family review, attempt 1

Run `run_2b672e09374d` reviewed the seven changed files against the task contract and architecture §5. The existing suite passed. Independent probes found a protected-data exposure, missing resource bounds, host exceptions and incorrect leakage verdicts. Withhold attestation pending repair and re-review.

## Blocker

**B1. The data mount exposes protected descendants.** `evaluation/sandbox/docker_runner.py:142–188,301–302` checks the resolved mount root and only calls `is_file()` on its bars file. Docker then exposes the entire tree. In a temporary directory I put synthetic bars alongside `sealed/probe.txt` and `secrets/probe.txt`. With the default runner launched from TEMP, the strategy read both synthetic markers under `/input/data` and returned OK. No real secrets or sealed data were used. A standalone unconfigured `secrets` directory also passed command construction. A junction directly to synthetic Zone B was denied, but a junction inside data to synthetic Zone C passed validation. The latter marker was inaccessible on this Docker Desktop backend.

Stage only approved regular input files in a fresh, trusted directory. Check the bars file itself, reject reparse points and protected paths before mounting, and keep unrelated descendants out of the container. Add live tests for protected siblings and command tests for nested redirects. A read-only mount still permits disclosure.

## Major findings

**M1. Configuration can disable the memory limit and inject Docker options.** `docker_runner.py:120–140,293–309` accepts `memory_limit="0g"`. A live container reported `memory.max=max` instead of the default 3221225472 bytes. The command builder also accepted `image_tag="--privileged"` and `"--help"` as the final argument. These were construction-only tests. An option in that slot leaves no image operand, so this does not demonstrate privileged execution. Boolean CPU was accepted and boolean memory raised an incidental TypeError. Validate types, positive bounded quantities and Docker image references before building any argv. Reject leading dashes and test zero with each memory suffix.

**M2. Malformed output escapes the runner's result contract.** `docker_runner.py:316–318,337–355,392–407` follows file metadata before the exception handler and unconditionally unlinks the signal path on failure. Three live strategies produced uncaught host exceptions.

| Output under /output | Host result |
| --- | --- |
| Symlink named `signals.parquet` pointing at `run_meta.json`, exit 0 | OSError, WinError 1920 |
| Directory named `signals.parquet`, then a strategy exception | PermissionError, WinError 5 |
| Valid parquet and JSON nested 1,500 levels, exit 0 | RecursionError while decoding metadata |

Inspect both expected names without following links, reject reparse points and non-regular files, bound metadata size and nesting, and handle filesystem failures during verification and discard. Return a diagnostic non-OK result with no signals path. Keep cleanup within the dedicated output directory. Add these cases alongside the normal timeout and OOM tests.

**M3. The host buffers arbitrary strategy logs.** `docker_runner.py:85–89,375–397` uses `capture_output=True` and truncates stderr only after the entire process output has been collected. A bounded live probe emitting 8 MiB on each stream reached 25,175,958 peak traced Python bytes on the host while returning just 4,000 stderr characters. The host allocation is outside the container's cgroup. Discard unused stdout and continuously drain stderr into a bounded tail, including on timeout. Test increasing output sizes with a fixed host memory budget.

**M4. Timestamp filtering hides invalid and extra signals.** `entrypoint.py:112–119`, `docker_runner.py:343–355` and `leakage_checks.py:104–114,197–202,259–265` check column presence but let null timestamps disappear during filtering. On 12 synthetic bars with integer timestamps 1 through 12, returning an all-null Int64 `ts` and `close.shift(-1)` produced live OK and passed both checks and the aggregate audit. At cut 6, appending a spurious row at timestamp 7 only to the truncated result also passed because both sides were filtered. Validate signal timestamps before filtering. Compare the entire truncated result with the full result up to the cut as specified in §4.4. Preserve support for legitimate sparse orders.

**M5. Float conversion masks real integer differences.** `leakage_checks.py:144–170` casts every numeric series to Float64, even for determinism at zero tolerance. With the same 12 bars, use an Int64 signal of `2**54 + int(next_close_is_present)` per row. Full and truncated values at cut 6 were 18014398509481985 and 18014398509481984. Prefix and aggregate audit both passed. A future-dependent one-unit change at that magnitude also passed perturbation. Compare integers and decimals without losing precision and test one-unit differences above 2**53.

**M6. Perturbation can alter the past or break valid inputs.** `leakage_checks.py:226–243` recasts the whole decimal column via Float64. At cut 6 the first Decimal(25,5) volume changed from 18014398509481985.00000 to 18014398509481984.00000. With Int8 or UInt8 volumes 100 through 111 and seed 42, the random bump raised Polars InvalidOperationError. With equal integer OHLC prices, independent bumps violated price ordering in four of six future rows. Preserve the original prefix exactly and use representable, coherent future values across OHLC. Add narrow-integer and decimal regression tests.

## Verification

Windows, Docker Desktop 29.7.2, UTF-8 mode and bytecode writes disabled. No Docker skips. Baseline worktree and diff checks were clean.

| Command | Observed result |
| --- | --- |
| `uv run pytest tests/invariants/test_tier_a_sandbox.py -q` | 19 passed in 51.47 s, exit 0 |
| `uv run mypy --strict evaluation/sandbox/ tests/invariants/test_tier_a_sandbox.py` | 5 source files clean, exit 0 |
| `uv run python tools/dev_gate.py --task T1B_05` | GATE PASSED, exit 0 |

- From TEMP, default policy loading resolved all three zones. An overridden map denied synthetic Zone B, Zone C, configured secrets, sealed and sealed_vault roots. Windows denied host file symlink creation with error 1314. Directory junctions and container-created output symlinks were exercised separately.
- The Python 3.12 slim image ran as sandbox_user UID 10001 with the four pinned package versions and expected thread and Python settings. Command flags, POSIX-form Windows mounts, four explicit environment assignments and default live memory, swap, CPU and PID limits matched the contract. Socket and urllib failed, writes to /input, /input/data, /app and / failed with EROFS, and none of the three synthetic host secret variables appeared.
- After writing partial signals, a 12-second timeout returned TIMEOUT with forced removal exit 0. The 256 MiB memory test returned OOM_KILLED with exit 137. A raised exception, invalid return type and missing ts yielded RUNTIME_ERROR. All discarded signals. Extra files and an extra symlink returned POLICY_DENIED. No Tier A containers remained.
- Prefix caught global mean, rank, NaN mask, shifted timestamp and missing-row changes. Future perturbation caught next close, backfill across a gap, next volume, RNG and NaN drift at the affected cut. Default cuts missed a localized change at cut 6, consistent with finite sampling. Causal rolling passed. Entry and exit clocks rejected equal decision and execution, late availability, reversed event order and booleans. Empty, single-timestamp, boolean timestamp and out-of-range inputs raised errors. Two bars yielded one cut. Reversing bars reversed the temporal meaning of row shifts, so callers should supply chronological data.
- Text I/O used explicit UTF-8. Timeout cleanup records the removal exit code but does not verify disappearance in the runner. The live cleanup check found no leftovers. No implementation or test files were edited.
