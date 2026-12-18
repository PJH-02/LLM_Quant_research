---
task_id: T1B_05
commit_sha: ca210132fefc86a97836b6095e663059aa46de9a
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 1
major_count: 2
---

# T1B_05 cross-family review, attempt 2

**FAIL.** The original live regressions were fixed, but two paths still expose synthetic protected files and the leakage audit can abort on valid OHLC bars. Withhold attestation. I reviewed the four-file diff from `ff6160f` and the seven owned files at the commit above. All independent data and markers were synthetic and confined to temporary directories.

## Blocker

**B1. Staging accepts a second name for a protected file.** In `evaluation/sandbox/docker_runner.py:273–287,536–573,593–607`, the component and resolved-path checks reject redirects. A hard link is a regular file. The pre-open and post-open identity checks agree even when another name for that file is in a protected zone.

I used the temporary zone map and wrote 12 synthetic rows under its Zone B root. The original data directory returned POLICY_DENIED before Docker. An otherwise clean directory with a hard link named `bars.parquet` to that same file passed. Windows reported `samefile=True` and a link count of 2. A live `run_strategy` returned OK, exit 0, and the returned timestamp and close columns exactly matched the protected fixture. This requires a preexisting alias or someone able to create one on the same volume. The container did not create the alias.

Reject multiply linked regular inputs in the common source validator and check link count again on the open handle before copying. Cover bars, strategy and spec through both public entry points. Keep the existing junction and sibling tests.

## Major findings

**M7. Direct command construction permits a populated writable output mount.** `docker_runner.py:585–590,697–700,725–734,895–896` enforces the empty-output rule only on the high-level run path. With clean input and a synthetic `out/secrets/probe.txt`, `run_strategy` returned POLICY_DENIED. Calling `build_docker_cmd` on the same paths succeeded. Running that exact argv exited 0 and the resulting `marker_visible` column was true after the strategy read the synthetic marker. The whole directory was mounted read-write. The probe left the marker intact.

Call the empty-output check in the builder too, keeping the early check in the runner. Add a command test with a nested marker, verify denial before launch, and verify the original contents survive.

**M6. Perturbation can discard an already detected prefix failure by raising.** In `evaluation/sandbox/leakage_checks.py:296–312,363–374,507–510`, a common additive shift has no room when low is zero and high is the dtype maximum. The shared-dtype check also rejects ordinary mixed numeric prices. With timestamps 1 through 12, repeat each row below and return `ts` with `close.shift(-1)`. Prefix at cut 6 failed correctly in every case. The aggregate audit raised ValueError for the first three cases instead of returning the required `passed=False` (task §5.3).

| Price types | Low, open, close, high | Aggregate result |
| --- | --- | --- |
| UInt8 | 0, 102, 103, 255 | No room for a shift |
| Int8 | 0, 102, 103, 127 | No room for a nonnegative shift |
| Int64 with Float64 close | 101, 102, 103, 104 | Mixed dtypes rejected |
| Int64 control | 101, 102, 103, 104 | Returned false |

Use a bounded order-preserving remap when a translation cannot fit, with representable values for each column. Preserve the prefix and original dtypes. Test both causal and next-close strategies on these rows. If a future check cannot run, preserve the failed prefix verdict and explicitly report the incomplete check.

## Minor validation gap

`docker_runner.py:117–122,164–171` accepted `img@sha256:` followed by 32 lowercase hex digits. Local `docker image inspect` rejected it with “invalid checksum digest length” (exit 1). Validate the length for the digest algorithm. The tested option-like operands were rejected and the image followed `--`.

## Independent verification

Windows with Docker Desktop 29.7.2, UTF-8 enabled, bytecode writes disabled, no Docker skips. Baseline status, baseline diff check and the implementation range diff check were clean.

| Command | Result | Exit |
| --- | --- | --- |
| `uv run pytest tests/invariants/test_tier_a_sandbox.py -q` | 130 passed in 78.26 s | 0 |
| `uv run mypy --strict evaluation/sandbox/ tests/invariants/test_tier_a_sandbox.py` | 5 source files clean | 0 |
| `uv run python tools/dev_gate.py --task T1B_05` | GATE PASSED, including external repository checks | 0 |

- **Path and mount checks.** Direct Zone B/C, configured secrets and sealed vault, standalone protected segments, nested and ancestor junctions, and a redirected strategy path were denied. The builder rejected polluted data and nested redirects. Host symlink creation was unavailable (WinError 1314). Live container-created symlinks exercised output handling. With protected siblings, the only input files were `data/bars.parquet`, `strategy.py` and `spec.json`. Marker reads failed. No staging directories remained after success or failure.
- **M1 and isolation.** All 31 independent invalid configuration cases raised PolicyViolationError before argv construction, including booleans, zero and negative memory, excess limits, options, whitespace and controls. The live default process ran as UID 10001 with only loopback, no synthetic host secrets, 3221225472 bytes of memory, zero swap, two CPUs and 128 PIDs. All four write probes returned EROFS. The live socket and URL tests passed. Text I/O used UTF-8.
- **M2.** A signal symlink to metadata returned POLICY_DENIED (exit 0). A directory with a child link followed by an exception returned RUNTIME_ERROR (exit 1). Valid parquet with 1,500-level metadata or 65,551-byte metadata returned RUNTIME_ERROR (exit 0). Each result included a diagnostic and no signal path. Each output directory was empty and the outside sentinel was unchanged.
- **M3.** Popen discards stdout and a reader drains stderr to a 16 KiB tail. At 2 and 12 MiB per stream the traced host Python peaks were 270,315 and 270,297 bytes. Both returned 4,000 characters ending with the marker. The 12-second timeout reported forced removal exit 0 and `container_removed=True`. At 256 MiB the memory probe returned OOM_KILLED, exit 137. Both discarded partial output.
- **M4 and M5.** All-null Int64 timestamps with next-close signals failed live and raised explicit validation errors in both checks and the aggregate audit. An extra truncated row at timestamp 7 failed at cut 6. Sparse causal orders passed. Int64 and Decimal(25,5) differences between 2**54 and 2**54 + 1 failed determinism at zero tolerance, prefix and future comparisons with a reported gap of one.
- **M6 controls.** Decimal(25,5) volume of 18014398509481985.00001 kept its exact prefix and dtype. Int8 and UInt8 volumes 100 through 111 changed without overflow. Equal prices at 127 and narrow ranges 254–255, 0–1 and 100–101 maintained ordered OHLC on every future row.
