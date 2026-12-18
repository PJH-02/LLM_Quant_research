# T1B_04 | Bounded EDA UTC window review

**FAIL** · `blocker_count=0` · `major_count=2`

Reviewed `7e13292c0bfdda70e6edc677d7e8f89e45f2222e` (parent `03f5700`) against `main` at `8c2270b`.
The implementer was Claude (anthropic). Codex (openai) performed the independent review under Orca dispatch `ctx_d54959fc0b4f`.
The implementation diff contains only `research/observation/eda_runner.py` and `tests/unit/test_observation_eda.py`. The initial working tree was clean and `git diff --check main..HEAD` exited 0.

## Major 1 — A match bypasses validation of the remaining mandate

At `research/observation/eda_runner.py:116–121`, `_contained` returns on the first match. With the canonical Discovery entry and an IS entry whose `start_utc` is `"malformed"`, a Discovery request for January 1–2, 2021 returned `(True, "")` when Discovery came first. Reversing the entries rejected the same request. Execution with the bad entry last recorded `COMPLETED` and evaluated 1,304 synthetic samples.

A trailing missing endpoint or conflicting alias also passed. An inverted interval and an unknown logical label were silently skipped even before a valid entry. Existing malformed-mandate tests supply only one entry.

Validate every entry before granting access. Check endpoint presence, alias agreement, lower ≤ upper and label validity independently of whether an entry matches. Defer the decision until the scan finishes. Test both orders through preflight and execution, including a malformed entry in a different zone.

## Major 2 — Explicit null aliases are ignored

At `research/observation/eda_runner.py:71–78`, `dict.get` and the `is not None` filter conflate absent keys and explicit nulls. This request passed schema validation and preflight, then recorded `COMPLETED` with 1,304 synthetic samples.

```json
{"zone_label":"DISCOVERY","start":"2021-01-01","start_utc":null,"end":"2021-01-02"}
```

All four positions for a null alias paired with a valid counterpart passed. A mandate with `start: null` beside a valid `start_utc` also passed. The tests cover both start aliases null together, leaving the single-null case open.

Use key membership to distinguish omission from explicit null. Parse every supplied value and compare normalized instants. Add request and mandate tests for both directions on each endpoint. Both findings should produce an audited rejection before data access or reservation.

## Independent verification

Probes used fresh temporary SQLite databases, the synthetic January 2021 fixture and the window shapes in `crypto_evrl_lite_c1.yaml` lines 20–28. Each case used a distinct question ID. The temporary directories were cleaned up.

- Canonical Discovery (2020–2021) and Adaptive Dev (2022–2024) returned `(True, "")`. Opposite zones, crossing the boundary, pre-2020, the exact 2025 cutoff and later requests were rejected.
- Plain, UTC and equivalent paired keys worked. Date-only bounds resolved to midnight and 23:59:59.999 UTC. Midnight as an end alias disagreed, and .999999 precision was rejected. Blank, malformed, non-null invalid and conflicting values failed closed.
- Mixed-case logical names mapped correctly. Standalone `oos`, `live` and non-string labels did not match. Explicit `zone_label` took precedence over both `is` and `oos` in conflicting entries. The test suite explicitly expects precedence for `is`. Legacy untagged and explicit `RECENT_OBS` windows worked.
- All 44 rejected calls produced request, query, trial and exposure records with reasons, zero evaluated and visible cells, and no data access. Both reservation tables were empty before the two unexpected executions. Each execution subsequently reserved and settled one cell with no outstanding reservation.

## Required checks

| Command | Result | Exit |
| --- | --- | --- |
| `uv run pytest tests/unit/test_observation_eda.py -q` | 50 passed in 31.80s | 0 |
| `uv run mypy --strict research/observation/eda_runner.py tests/unit/test_observation_eda.py` | Success: no issues found in 2 source files | 0 |
| `uv run python tools/dev_gate.py --task T1B_04` | GATE PASSED | 0 |

Both pinned external repositories were clean at their expected revisions. GenomicWQB contained zero bytecode files. The required checks passed without detecting the two failures above. The stale attestation was removed. Re-review is required after repair.
