# T1B_04 | Bounded EDA UTC window re-review, Attempt 2

**FAIL** · `blocker_count=0` · `major_count=1`

Codex (openai) reviewed Claude's (anthropic) implementation at `159628a7ad11fb2c688eb74a6c7e867323f351e7` under Orca dispatch `ctx_3e8dfdd1e266`. Both original reproductions are fixed. One additional case still lets an out-of-mandate request execute.

## Major 1 — Timestamp precision loss changes the admission decision

At `research/observation/eda_runner.py:71–79`, `_endpoint` compares aliases only after `_utc` has converted them to datetimes. That conversion can discard nonzero digits. The containment and inversion checks at lines 126–136 then use the shortened instants. This affects even a single canonical endpoint.

Reproduce with the January 2021 synthetic fixture and the standard Discovery request from `tests/unit/test_observation_eda.py`. Use these request and mandate windows with zero previous attempts.

```json
{
  "request_window": {"zone_label": "DISCOVERY", "start": "2021-01-01", "end": "2021-01-02"},
  "allowed_windows": [
    {"window": "discovery", "start_utc": "2021-01-01T00:00:00.0000001Z", "end_utc": "2021-01-02T23:59:59.999Z"}
  ]
}
```

The request starts 100 ns before the mandate permits. Preflight returned `(True, '')`. Execution recorded `COMPLETED`, `data_accessed=True`, one evaluated cell and 1,304 samples. A lower bound ending in `.000001Z` correctly failed the millisecond precision check. A lower bound ending in `.001Z` correctly failed containment.

- Pairing the same seven-digit timestamp with `start="2021-01-01"` on either the request or the mandate also completed with 1,304 samples. Putting the equivalent conflicting pair on a separate IS entry for January 1, 2022 completed in both entry orders.
- Setting the mandate end to exact midnight with that 100 ns later start made an inverted interval appear equal. An exact-midnight point request completed with one evaluated cell and zero samples.
- The conversion also lost a fractional offset. Adaptive Dev preflight accepted `2024-12-31T23:59:59.999-00:00:00.900` as the end, despite a nonzero offset that would place the instant past the cutoff. It rejected `-00:00:01` and `+09:00`. This cutoff probe used preflight only. No out-of-sample data was accessed.

Validate each raw timestamp before any lossy conversion. Reject nonzero precision beyond milliseconds and non-UTC offsets, preserving valid date-only bounds, UTC forms and equivalent aliases. Add paired preflight and execution regressions for the synthetic cases above. Require a fresh audited rejection for each call before reservation or data access.

## Attempt 1 regressions and compatibility

Independent PowerShell 5.1 probes used schema-validated requests with distinct IDs, temporary SQLite databases and synthetic bars. Temporary fixtures were cleaned up.

| Cases | Result |
| --- | --- |
| 13 defective IS entries before and after a matching Discovery entry | 52 rejected calls across both methods. Covered malformed dates, missing endpoints, conflicting aliases, inverted bounds, logical labels including `oos`, `live`, integer and null, and invalid explicit zones. |
| Four single-null pairings on both request and mandate | 16 rejected calls across both methods |
| Campaign boundaries, zone mismatches, conflicting end and microsecond precision | 18 rejected calls across both methods |

Each of the 86 calls added exactly one request, query, trial and exposure with `REJECTED`, a reason, zero evaluated and visible cells, and `data_accessed=False`. Call tracing counted zero `reserve` or `_load` calls. Both reservation tables stayed empty.

Eleven valid preflights passed, covering full Discovery and Adaptive Dev ranges in both orders, untagged windows, explicit `RECENT_OBS`, explicit zone precedence over `is` and `oos`, mixed case and equivalent aliases. Valid Discovery execution returned 1,304 synthetic samples. Ordinary UTC boundary checks at 2020, 2022 and 2025 held even with a broad untagged mandate.

## Scope and verification

The initial working tree was clean. Relative to `95e44e0256c93c85eb425a9cdafb6a2f400c0c7d`, only the runner and its unit test changed. The `main...HEAD` diff additionally contained the prior review and deleted attestation. Both diff checks exited 0. The pinned external repositories were clean at `59e13d6` and `2f57dd2`. GenomicWQB contained zero bytecode files.

| Command | Result | Exit |
| --- | --- | --- |
| `uv run pytest tests/unit/test_observation_eda.py -q` | 77 passed in 29.48s | 0 |
| `uv run mypy --strict research/observation/eda_runner.py tests/unit/test_observation_eda.py` | Success: no issues found in 2 source files | 0 |
| `uv run python tools/dev_gate.py --task T1B_04` | GATE PASSED | 0 |

Attestation withheld pending repair and independent re-review.
