---
task_id: T1B_04
commit_sha: 5e22af910beb655332b4ea906da6048113d61c27
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# T1B_04 | Bounded EDA UTC Window & Zero-Loss Timestamp Parsing — Third-Family Re-Review (Attempt 3)

**Verdict**: **PASS** · `blocker_count=0` · `major_count=0` · `minor_count=0`

- **Task**: `T1B_04` (Attempt 3 third-family re-review)
- **Implementer**: `codex / gpt-6.2-sol` (`implementer_family: openai`)
- **Reviewer**: `antigravity / gemini-4-neon` (`reviewer_family: google`, `effort: high`)
- **Implementation Commit Reviewed**: `5e22af910beb655332b4ea906da6048113d61c27` (on top of Attempt 2 FAIL review commit `678e0068371875abb52ac16dcf3d460b80e5afd0`)
- **Branch**: `PJH/t1b-04-eda-utc-window-fix`
- **Orca Dispatch**: `ctx_bb0ce5b0ad0f`

## Summary

Attempt 3 resolves Attempt 2's sole `Major 1` finding cleanly and without regressions. In `research/observation/fixed_panels.py`, `_utc` now validates raw input strings against ASCII-only regexes (`_ISO_DATE`, `_UTC_TIMESTAMP`) before calling `datetime.fromisoformat`. Any nonzero digit beyond millisecond precision (`fraction[3:]`) or any nonzero fractional/non-UTC timezone offset (`tzfrac` or non-zero offset components) is rejected prior to `datetime.fromisoformat`, eliminating silent sub-microsecond and fractional-offset truncation across both `BoundedEDARunner` and `run_fixed_monitoring`.

## Resolution of Attempt 2 Major 1

1. **Zero-loss pre-conversion raw timestamp validation (`research/observation/fixed_panels.py:24-30, 68-93`)**:
   - `_ISO_DATE` (`\d{4}-\d{2}-\d{2}`, `re.ASCII`) with `.fullmatch()` accepts exact ASCII calendar dates only (rejecting non-ASCII digits, leading/trailing spaces or newlines, compact/week/ordinal forms) and expands `end=True` to `23:59:59.999Z` without overflow even at `9999-12-31`.
   - `_UTC_TIMESTAMP` (`re.ASCII`, `.fullmatch()`) restricts timestamps to `YYYY-MM-DD[Tt ]HH:MM(:SS([.,]frac)?)?` with explicit zero-offset UTC suffix (`[Zz]` or `[+-]00:?00(:?00([.,]tzfrac)?)?`), normalizes trailing lowercase `z` to `Z`, rejects any nonzero digit in `fraction[3:]` or `offset_fraction` before `datetime.fromisoformat`, and retains the post-parse `utcoffset() != timedelta(0) or microsecond % 1000` defense-in-depth check.
2. **Test coverage (`tests/unit/test_observation_eda.py:654-974`)**:
   - Adds paired preflight + execution regressions covering sub-microsecond single mandate endpoints, comma fractions, aliased request/mandate pairs, leading and trailing IS entries, inverted exact-midnight mandate intervals, fractional UTC offsets on Discovery and 2025 cutoff preflight (preflight-only, no OOS access), non-ASCII/compact/week/ordinal timestamps, and lossless positive controls.
   - Asserts zero `budget.reserve` calls, zero `runner._load` calls, audited `REJECTED` rows across `eda_requests`/`eda_queries`/`trials`/`exposures`, `data_accessed=False`, `evaluated_cells == visible_cells == 0`, and zero rows in `budget_reservations` in both ledger and `budget.sqlite`.

## Independent Adversarial Runtime Probes

An independent Python runtime probe script was executed from `$env:TEMP` (cleaned up immediately after completion) using temporary SQLite ledgers/budget DBs and synthetic January 2021 parquet bars:

| Probe Group | Coverage | Result |
| --- | --- | --- |
| Direct `_utc` negative probes | 43 invalid forms × (`end=False`, `end=True`) = 86 checks: sub-microsecond (`.0000001Z`, `,0000001Z`, `.000000001Z`, 16-digit), microsecond (`.0001Z`, `.000001Z`), fractional/non-UTC offsets (`-00:00:00.900`, `+00:00:00.1`, `-00:00:00,900`, `-00:00:00.0000001`, `+000000.0000001`, `-00:00:01`, `+09:00`, `+00`, mixed-colon), non-ASCII digits, leading/trailing spaces & newlines, compact/week/ordinal ISO, naive timestamps, hour `24`, leap second, invalid Feb 29, non-`str` types | 86/86 rejected (`ValueError`/`TypeError`) |
| Direct `_utc` positive lossless probes | 21 checks: `2021-01-01` (start/end), `9999-12-31` end, `Z`/`z`/`t`, `HH:MM`, `.0`/`.00`/`.000`/`.000000`/`.000000000`, `+00:00`/`-00:00`/`+0000`/`-00:00:00.000`/`+00:00:00.0000000`, comma fractions, `.1`/`.123`/`.1230000` | 21/21 exact UTC `datetime` |
| `BoundedEDARunner` negative probes | 54 cases across single/aliased sub-microsecond endpoints, leading & trailing IS entries, inverted exact-midnight mandate, fractional/non-UTC offsets at Discovery (preflight + execute) and 2025 cutoff (preflight-only, no OOS access), non-ASCII/whitespace/newline/compact/week/ordinal/naive/mixed-colon strings, 4 single-null aliases, and 2020/2022/2025 boundary checks under broad untagged mandate | 54/54 cleanly rejected; exact +1 audited `REJECTED` row per call across all 4 ledger tables, `data_accessed=False`, `evaluated_cells=0`, `visible_cells=0`, 0 `reserve`/`_load` calls, 0 `budget_reservations` rows |
| Positive lossless controls & baselines | 6 lossless aliases (`2021-01-01`, `...T00:00:00Z`, `.000Z`, `.000000Z`, `+00:00`, `-00:00:00.000`), canonical `policies/mandates/crypto_evrl_lite_c1.yaml` Discovery/IS windows in both orders, and `run_fixed_monitoring` rejection of sub-microsecond & fractional-offset inputs | All passed (`sample_count=1304` on synthetic Discovery executions; `run_fixed_monitoring` raised `ValueError` prior to data access) |

## Diff Scope & External Repository Cleanliness

- `git diff --name-status 678e0068371875abb52ac16dcf3d460b80e5afd0..5e22af910beb655332b4ea906da6048113d61c27` modified only `research/observation/fixed_panels.py` and `tests/unit/test_observation_eda.py`.
- `git diff --name-status main...HEAD` (before this review commit) contained only `T1B_04` owned files (`research/observation/eda_runner.py`, `research/observation/fixed_panels.py`, `tests/unit/test_observation_eda.py`), `reviews/T1B_04_review.md`, and deleted `reviews/T1B_04.attest.json`.
- Pinned external repositories verified clean:
  - `C:\Users\박제형\Desktop\crypto_research`: `59e13d6`, empty `git status --porcelain`.
  - `C:\Users\박제형\Desktop\GenomicWQB`: `2f57dd2`, empty `git status --porcelain`, `0` `.pyc` files.

## Mandatory Verification Commands

Executed in PowerShell 5.1 with `$env:PYTHONUTF8 = "1"` and `$env:PYTHONDONTWRITEBYTECODE = "1"`:

| Command | Output | Exit |
| --- | --- | --- |
| `uv run pytest tests/unit/test_observation_eda.py -q` | `126 passed in 43.33s` | `0` |
| `uv run mypy --strict research/observation tests/unit/test_observation_eda.py` | `Success: no issues found in 5 source files` | `0` |
| `uv run python tools/dev_gate.py --task T1B_04` | `GATE PASSED` (all 7 checks `[ OK ]`) | `0` |

## Findings

- **Blockers (0)**: None.
- **Majors (0)**: None.
- **Minors (0)**: None.
