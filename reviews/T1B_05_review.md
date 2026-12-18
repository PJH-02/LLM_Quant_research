---
task_id: T1B_05
commit_sha: b5b65bb78d7fa29596e461696185e35dd9b43028
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# T1B_05 Third-Family Adversarial Review (Attempt 3)

**PASS.** All Attempt 2 findings (`B1`, `M7`, `M6`, and the Docker digest length gap) are resolved cleanly without regressing Attempt 1 or Attempt 2 security, isolation, output-validation, bounded-memory, or exact-comparison invariants. Reviewed the Attempt 3 diff (`787a905303d54ee2714e5b545514bec81b3dea8f..b5b65bb78d7fa29596e461696185e35dd9b43028`) and all seven owned files at `b5b65bb78d7fa29596e461696185e35dd9b43028`. All independent probes used synthetic data isolated in temporary directories under `%TEMP%`, which were removed after verification.

## Resolution Verification

1. **BLOCKER B1 — Hard-linked regular input rejection (`st_nlink != 1`) [RESOLVED]**
   - `evaluation/sandbox/docker_runner.py:273-295,546-550` enforces `_require_single_link` (`st.st_nlink != 1` raises `ZoneAccessDeniedError`) in `_checked` (via pre-open `os.lstat`) and twice in `_copy_regular` (pre-open `os.lstat` and post-open `os.fstat(fd)` alongside `(st_dev, st_ino)` identity checks).
   - Independently verified on Windows with real `os.link` hard links to both synthetic Zone B files and clean files for all three inputs (`bars.parquet`, `strategy.py`, `spec.json`): both `build_docker_cmd` (raises `ZoneAccessDeniedError`) and `run_strategy` (returns `POLICY_DENIED`, `signals_path=None`, empty `output_dir`) reject every hard-linked input.
   - Independently verified TOCTOU open-handle re-checking (`os.fstat(fd).st_nlink == 2` injected during `os.open`) across all three inputs (`bars.parquet`, `strategy.py`, `spec.json`): every case returns `POLICY_DENIED` and removes its temporary staging directory.
   - Independently verified in a live Docker container that sibling `sealed/`, `secrets/`, and a Windows directory junction `junc/` pointing to synthetic Zone C remain invisible (`/input` exposes only `data/bars.parquet`, `strategy.py`, and `spec.json`).

2. **MAJOR M7 — `build_docker_cmd` populated writable output mount [RESOLVED]**
   - `evaluation/sandbox/docker_runner.py:595-600,707-710,907` enforces `_require_empty_output` (raising `PolicyViolationError`) in `build_docker_cmd` as well as early in `run_strategy`.
   - Independently verified with clean inputs and `out/secrets/probe.txt`, `out/.env`, and `out/empty_sub/`: `build_docker_cmd` raises `PolicyViolationError` before returning argv, `run_strategy` returns `POLICY_DENIED`, and all preexisting contents survive untouched.

3. **MAJOR M6 — OHLC perturbation bounds, mixed numeric dtypes, and aggregate audit preservation [RESOLVED]**
   - `evaluation/sandbox/leakage_checks.py:296-449,599-606` falls back from `_row_bump` to an order-preserving bounded remap (`_remap_row`) on a representable shared grid (`_shared_price_grid`, `_perturb_mixed_prices`) when a uniform translation has no room or when OHLC columns have mixed numeric dtypes, and catches future-perturbation exceptions inside `audit_strategy_leakage` so an incomplete future check fails closed (`future_perturbation_passed=False`, `passed=False`, explicit `future_perturbation: INCOMPLETE` detail) without discarding an already-detected prefix failure.
   - Independently verified both causal (`close.shift(1)` -> `passed=True`) and lookahead (`close.shift(-1)` -> `passed=False`, no exception) strategies across:
     - `UInt8 (0, 102, 103, 255)` and `UInt8 (0, 0, 255, 255)`
     - `Int8 (0, 102, 103, 127)` and `Int8 (-128, -1, 0, 127)`
     - `Int64 (-2**63, 0, 1, 2**63 - 1)`
     - Mixed `Int64` O/H/L + `Float64` `close` (`101, 102, 103.0, 104` and fractional `102.5`)
     - Mixed `Decimal(25, 2)` + `Float64`, `Decimal(25, 2)` + `Decimal(25, 4)`, `Float32` + `Float64`, and `UInt64(2**63 + 100)` + `Int64`
   - Confirmed across seeds `(42, 7, 123, 999)` that prefix rows (`ts <= cut`) remain bit-identical, column dtypes are unchanged, every future row changes, and `low <= min(open, close) <= max(open, close) <= high` holds on every perturbed future row.
   - Confirmed on non-OHLCV bars and on an impossible shared grid (`Decimal(2, 2)` + `Int64` at `0`) that `audit_strategy_leakage` preserves `prefix_truncation: FAILED`, records `future_perturbation: INCOMPLETE`, and fails closed for both lookahead and causal strategies.

4. **Minor — Docker digest length validation [RESOLVED]**
   - `evaluation/sandbox/docker_runner.py:120` validates exact hex digest lengths for `sha256` (64), `sha384` (96), and `sha512` (128).
   - Verified `img@sha256:<32-hex>`, `<63-hex>`, `<65-hex>`, `sha384:<64-hex>`, `sha512:<96-hex>`, and `md5:<32-hex>` all raise `PolicyViolationError`, while valid 64/96/128-hex references are accepted.

## Non-Blocking Minor Observation

- `evaluation/sandbox/docker_runner.py:120` accepts uppercase hex characters (`[0-9a-fA-F]`) in digest references, whereas Docker Desktop `29.7.2` (`docker image inspect -- img@sha256:<64-UPPER>`) rejects uppercase digests with `invalid checksum digest format` (exit 1). This is non-blocking because `--` separates options from `image_tag` and Docker fails closed.

## Independent Verification & Regression Baseline

Host: Windows 11 with Docker Desktop `29.7.2`, `PYTHONUTF8=1`, `PYTHONDONTWRITEBYTECODE=1`, full live Docker (0 skipped).

| Check | Result | Exit Code |
| --- | --- | --- |
| Independent adversarial probe suite (`B1`, `M7`, `M6`, digest, live container cgroups/EROFS/siblings) | All probes passed | `0` |
| `uv run pytest tests/invariants/test_tier_a_sandbox.py -q` | `148 passed in 76.37s` (0 skipped) | `0` |
| `uv run mypy --strict evaluation/sandbox/ tests/invariants/test_tier_a_sandbox.py` | `Success: no issues found in 5 source files` | `0` |
| `uv run python tools/dev_gate.py --task T1B_05` | `GATE PASSED` (all 8 stages including external repos clean) | `0` |

- **Live container isolation baseline**: verified UID/GID `10001`, `--network none` (only `lo` interface; socket and urllib blocked), `--read-only` (`EROFS` on `/`, `/app`, `/input/data`, `/input/strategy.py`), cgroups (`memory.max=3221225472`, `memory.swap.max=0`, `cpu.max=200000 100000`, `pids.max=128`), scrubbed host env allowlist with zero leaked host secrets, malformed outputs returning diagnostic non-OK results (`signals_path=None`, output dir emptied), bounded stderr memory under 32 MiB log streams, OOM exit `137`, timeout forced removal (`container_removed=True`), null `ts` rejection, exact `2**54`/`2**54+1` Int64 and Decimal comparisons, and zero leftover Tier A containers or temporary staging directories.
