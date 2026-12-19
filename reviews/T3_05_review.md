---
task_id: T3_05
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 1
nit_count: 5
---
# T3_05 Review — Attempt 2

- **Task**: `T3_05` Korea silo PIT audit, data adapter (reverse order / KST / IS_END cut), activation gate
- **Implementer**: openai / codex / gpt-6.2-sol, commit `b76d0d641415d5ea3ec2f12db17653bad313101b` (on top of the Attempt 1 review `e1c9ef1`)
- **Reviewer**: anthropic / claude / claude-opus-5-5 (read-only audit; no owned-path file was modified)
- **Base**: `main`
- **Implementer report**: none. The codex session hit its usage limit after committing, so the reviewer's own mutation pass below is the evidence for check coverage.

## Verdict

**PASS**

- `blocker_count`: 0
- `major_count`: 0
- `minor_count`: 1
- `nit_count`: 5

All four Attempt 1 MAJORs are resolved. All 23 Attempt 1 mutation survivors are now killed by named tests that assert the specific error, issue string or exclusion. The one remaining MINOR and the five NITs do not block attestation.

## Commands run (actual output)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_korea_silo.py -q -rs` | `77 passed in 11.15s`, no skips, no xfails |
| `uv run mypy --strict silos/korea/pit_audit.py silos/korea/data_adapter.py silos/korea/panels.py tests/unit/test_korea_silo.py` | `Success: no issues found in 4 source files` |
| `uv run python tools/dev_gate.py --task T3_05` | all 8 checks `[ OK ]`, `GATE PASSED`, `EXIT=0` |
| `git diff --name-only main...HEAD` | the six `owned_paths` plus `reviews/T3_05_review.md` (the Attempt 1 review commit) |
| `git diff --check main...HEAD` | no output, exit 0 |
| `crypto_research` / `GenomicWQB` `git status --porcelain` and `rev-parse --short HEAD` | clean, `59e13d6` / `2f57dd2` |
| `uv run python -c "import openpyxl"` | `ModuleNotFoundError: No module named 'openpyxl'` (the gate environment has no openpyxl) |
| `git status --porcelain` after the mutation pass and probes | empty |

## Mutation pass (re-run against `b76d0d6`)

The Attempt 1 harness was re-run with the same 57 mutations. Patterns were updated only where the guarded line itself changed (A1, A2, A3, C11), and 13 new mutations were added for the Attempt 2 code: A2 split into A2 (sealed marker in a directory) and A2b (`oos` directory), plus N1–N12. Each mutation was applied in place, one at a time, with `pytest tests/unit/test_korea_silo.py -q -x`. The original bytes were restored in a `finally` block, and `git status --porcelain` was empty afterwards.

**Result: 70 mutations, 65 killed, 5 survived.** All 23 Attempt 1 survivors are killed:

| Attempt 1 survivor | Guard | Killing test (assertion) |
|---|---|---|
| B3 | `SOURCE_PATH_ERROR` sets `failed` | `test_one_unaudited_source_blocks_activation_despite_a_valid_source[resolve]`: `BLOCKED_DATA`, `issues == ["SOURCE_PATH_ERROR: bad.csv (OSError)"]` |
| B4 | `SOURCE_READ_ERROR` sets `failed` | same test `[missing]`: `"SOURCE_READ_ERROR: bad.csv (FileNotFoundError)"` |
| B6 | `NO_IS_ROWS` sets `failed` | same test `[post_is]`: `"NO_IS_ROWS: bad.csv"` |
| B10 | `UNSUPPORTED_SOURCE_TYPE` | same test `[suffix]`: `"UNSUPPORTED_SOURCE_TYPE (bad.txt)"` |
| A3 | `_ZONE_PARTITION` directory | `test_zone_a_rejects_restricted_components_before_open[2025/daily.csv, year=2025/daily.csv]`: `SealedAccessError` matching `SKIP_SEALED_BY_PATH`, with `open` patched to fail |
| A7 | KST cap for local-clock files | `test_bar_end_explicit_offset_still_obeys_kst_cutoff[Z]` (line 598): only the `14:59:59.999Z` row is kept |
| A9 | `UNSUPPORTED_TIMESTAMP_PRECISION` | `test_csv_rejection_is_specific_and_audit_is_fail_closed`: `DID NOT RAISE ValueError` under mutation |
| A18 | empty header cell | same test `[date,,close]`: `INVALID_HEADER` |
| A24 | `date_index >= len(row)` | same test `[open,date,close / 100]`: `INVALID_ROW_WIDTH` |
| B9 | `.xls` refusal | `test_excel_reader_enforces_cut_and_refuses_legacy_format[xls]` (line 401): `BLOCKED_DATA`, `MISSING_EXCEL_READER: convert BIFF .xls to CSV`, engine never imported |
| B12 | Excel `cutoff=cutoff` | `test_excel_reader_enforces_cut_and_refuses_legacy_format[xlsx]` (line 396): only the 2024-12-30 row is audited |
| C2 | prior-day USD/KRW availability | `test_gap_excludes_a_prior_close_unavailable_at_0900` (line 653): `NOT_AVAILABLE` |
| C3 / C4 | B14 first / last endpoint availability | `test_b14_excludes_quotes_unavailable_at_window_endpoint[first/last]` (line 670): `NOT_AVAILABLE` |
| C5 / C6 / C7 / C8 / C9 / C10 | panel clock, availability and instrument guards | `test_panels_reject_invalid_clocks_and_ambiguous_instruments[...]`: the specific `ValueError` / `TypeError` message for each |
| C11 | non-positive / non-finite price | `test_panels_raise_on_nonpositive_or_nonfinite_price`: `ValueError` matching `price must be finite and positive` |

The Attempt 1 review counted 23 survivors but named only the 21 listed above. All 57 Attempt 1 mutation points are now killed, so the two unnamed survivors are killed as well.

New Attempt 2 mutations killed: N1 (NFKC normalisation), N2 and N3 (`UNDECLARED_INTRADAY_CLOCK` raise and its audit-only flag), N4 (Excel midnight datetime to date), N5 (bar-end 09:00 open uses the 09:01 bar), N7 (`skipped_pairs`), N9 (missing-openpyxl typed error) and N10 (`workbook.close()`).

Survivors: A2b (MINOR-A2-1), N6, N8, N11 and N12 (NITs below).

## Attempt 1 findings: disposition

- **MAJOR-1: RESOLVED.** `test_one_unaudited_source_blocks_activation_despite_a_valid_source` pairs a valid source with each of the four defects (resolve `OSError`, missing file, post-cut only, `.txt` suffix). It uses `external_execution_confirmed=True` and asserts `pit_audit_passed is False`, `BLOCKED_DATA`, the exact single issue string, and that the valid source alone is verified. B3, B4, B6 and B10 are killed.
- **MAJOR-2: RESOLVED.** A3, A7 and A9 are killed by the tests named in the table above.
- **MAJOR-3: RESOLVED.**
  - **Real code path**: `tests/unit/test_korea_silo.py:362-409` monkeypatches only `silos.korea.pit_audit.import_module`. `audit_korea_sources` then calls the real `_read_excel` (`pit_audit.py:47-75`), which calls the real `_source_frame(..., cutoff=cutoff)`. This is not a parallel copy: mutation B12 (`cutoff=None` in `_read_excel`) fails it at line 396, and N10 (no `close()`) fails it at line 399.
  - **Missing openpyxl in production**: `_read_excel` raises `_ExcelReaderUnavailable` (a `ValueError` subclass) with `MISSING_EXCEL_READER: install openpyxl or convert to CSV`. The audit records the issue, sets `failed`, and returns `BLOCKED_DATA`. Probed for real in the gate environment (no openpyxl): `('BLOCKED_DATA', False, [], ['MISSING_EXCEL_READER: install openpyxl or convert to CSV (flows.xlsx)', 'NO_VERIFIED_SOURCES'])`. N9 (replacing the raise with an empty frame) is killed at line 358. This is an explicit typed issue, not a silent skip.
  - **Legacy `.xls`**: refused before any import, including for an upper-case `.XLS`. Probe: `MISSING_EXCEL_READER: convert BIFF .xls to CSV (old2.XLS)`, `BLOCKED_DATA`. The test asserts `calls == []`, so the engine is never imported.
  - **`importorskip`**: removed. There are no skips anywhere in the file.
- **MAJOR-4: RESOLVED.** C2–C10 are killed by `test_gap_excludes_a_prior_close_unavailable_at_0900`, `test_b14_excludes_quotes_unavailable_at_window_endpoint` and `test_panels_reject_invalid_clocks_and_ambiguous_instruments`.
- **MINOR-1: RESOLVED.** `_checked_zone_a_path` applies `normalize("NFKC")`, `casefold()` and `rstrip(" .")` to the name and to every directory component, and treats any `sealed` substring as sealed. Eight new parametrised cases assert refusal before `open`. Probes also refused: `x_ＳＥＡＬＥＤ_2025.csv`, `ＵＤＸＵＳＤ_2025.csv`, `udxusd_2025.csv`, `Ｓｅａｌｅｄ/`, `２０２５/`, `year=２０２５/`, `sealed./`, `OOS/`, a real NTFS junction to a `sealed_store/` directory, and a junction to a `.../2025/` directory. One sub-guard is untested; see MINOR-A2-1.
- **MINOR-2: RESOLVED.** A18, A24 and B9 are killed.
- **MINOR-3: RESOLVED.** In audit mode, a naive intraday timestamp with no declared clock raises `UNDECLARED_INTRADAY_CLOCK`, and the audit is `BLOCKED_DATA`. The public loader keeps the documented UTC default (`load_korea_csv_pit_safe` docstring), and that default is tested in `test_audit_rejects_undeclared_intraday_clock_but_loader_uses_utc`. The check runs only on rows that survive the cut. A probe file whose naive intraday row is post-cut, plus a date-only IS row, still verifies. The alias half (TOSS detection via `source.stem`) is untested; see NIT-A2-3.
- **MINOR-4: RESOLVED.** `open_price()` uses the 09:01 bar on a bar-end feed and has no fallback to the 08:59–09:00 bar. `test_bar_end_research_open_uses_the_minute_starting_at_0900` uses an 08:46 pre-open bar and asserts the 105 open. N5 is killed.
- **MINOR-5: RESOLVED.** A non-positive or non-finite price raises `ValueError`. A null price is still treated as missing; probe: all four panels `NOT_AVAILABLE`, no rows. C11 is killed. The non-numeric type branch is untested; see NIT-A2-2.
- **NIT-1: ADDRESSED.** The module docstring states that a hard link is classified by its own path.
- **NIT-2: ADDRESSED.** A comment at `IS_END_KST` records the UTC-versus-KST end-of-day reading for the spec owner.
- **NIT-3: ADDRESSED.** The `audit_korea_sources` docstring binds the confirmation to the KR entry in `policies/silo_backlog.yaml`.
- **NIT-4: ADDRESSED.** The `run_korea_fixed_panels` docstring names the Nasdaq beta-relative gap and the leveraged ETF closing-flow proxy as needing their own series.
- **NIT-5: ADDRESSED.** The docstring states that the cut applies before payload validation (accepted hard-cut design).
- **NIT-6: ADDRESSED.** `skipped_pairs` counts constant-series pairs, and this is tested (N7 is killed).

## Regression probes (synthetic data under the scratchpad only)

- **PIT and KST**:
  - TOSS `bar_end` `2024-12-31 23:59` KST is kept as `14:59 UTC`, and `2025-01-01 00:00` KST is dropped. `09:01` KST maps to `00:01 UTC`.
  - UTC `2024-12-31T23:59:59.999Z` is kept, while `.9991Z` and `2025-01-01T00:00:00Z` are dropped.
  - Explicit `+09:00` `2024-12-31T23:59:59` is kept, and `2025-01-01T00:00:00+09:00` is dropped.
  - Reverse-ordered rows mixed with 2025/2026 rows and an exact duplicate return ascending 2024-12-30 and 2024-12-31 only.
- **Activation gate**:
  - A good source gives `STAGED` with `ext=False` and `ACTIVE` with `ext=True`.
  - `ext=1` raises `TypeError`, and `is_end_date="2025-01-01"` raises `ZoneAccessDeniedError`.
  - An empty list, a directory, and a `.parquet` file paired with a good one each give `BLOCKED_DATA`.
  - A sealed file plus a good file gives `ACTIVE` with a `SKIP_SEALED_BY_NAME` issue (unchanged, tested design).
- **Excel**, with an injected engine through the real `_read_excel`:
  - Mixed `datetime(2025,1,2)`, `datetime(2024,12,31)` and `date(2024,12,30)` cells in `일자` give 2 rows.
  - A naive intraday `datetime` column gives `UNDECLARED_INTRADAY_CLOCK`, `BLOCKED_DATA`.
  - A `bar_end` column keeps `23:59` KST and drops `00:00` KST.
  - Post-cut-only rows give `NO_IS_ROWS`, `BLOCKED_DATA`.
  - A 2025 row with a garbage payload is ignored, and the 2024 row is verified.
- **Skips, xfails and broad excepts**: `grep` for `skip|xfail|except Exception|except:|BaseException|# type: ignore|noqa` over the three modules and the test file finds none. The only assertions removed from the test diff belong to the replaced `importorskip` Excel test, and they are re-asserted (with `last_ts` added) in its replacement. No tolerance was loosened: `pytest.approx` uses its defaults, as in Attempt 1.

## Attempt 2 findings

### MINOR-A2-1 — The `oos` directory-component guard is untested

- **Where**: `silos/korea/data_adapter.py:125`, `or name.split("=", 1)[-1] == "oos"`.
- **Reproduction**: mutation A2b deletes the line, and the suite stays at `77 passed`. The behaviour itself is correct (probe: `OOS/daily.csv` is refused with `SKIP_SEALED_BY_PATH` before `open`). In Attempt 1 this guard shared a line with the `sealed` directory check and was killed together with it. The Attempt 2 rewrite split it out, and no case covers it on its own.
- **Impact**: under the mutation, a file under an `oos/` or `zone=oos/` directory would be opened in Zone A. The row-level cut would still drop 2025+ rows, so nothing leaks. This is the same class as Attempt 1 MINOR-1.
- **Suggested fix**: add `("oos/daily.csv", "SKIP_SEALED_BY_PATH")` and `("zone=OOS/daily.csv", "SKIP_SEALED_BY_PATH")` to `test_zone_a_rejects_restricted_components_before_open`.

### NIT-A2-1

The Excel error branches are untested. `INVALID_EXCEL_WORKBOOK` (`pit_audit.py:61-62`, N11) and the no-active-sheet check (`:65-66`, N12) both survive. Under either mutation, the audit raises a raw `KeyError` or `AttributeError` instead of returning a `BLOCKED_DATA` report. That fails loud, not open, and the path is only reachable with openpyxl installed.

### NIT-A2-2

The `TypeError("Korea panel price must be numeric")` branch (`panels.py:59`, N6) is untested. Under the mutation, a bool or object price is silently dropped. The probe confirms the unmutated code raises for `True`.

### NIT-A2-3

TOSS detection through the resolved stem (`pit_audit.py:111`, `source.stem`, N8) is untested. Under the mutation, an alias without `toss`/`1m` in its name falls back to auto-detection. A naive intraday clock is now refused there as `UNDECLARED_INTRADAY_CLOCK`, so the effect is fail-closed.

### NIT-A2-4

The `sealed` substring marker also refuses names such as `unsealed.csv` (probe: `SKIP_SEALED_BY_NAME`). This over-blocks but is fail-safe. Worth a comment if real inventories use such names.

### NIT-A2-5

A CSV daily file whose `date` column holds `2024-12-30 00:00:00` strings is blocked in audit mode with `UNDECLARED_INTRADAY_CLOCK` (probe). Excel midnight `datetime` cells in a daily date column, by contrast, are normalised to dates (`data_adapter.py:274-283`). The behaviour is explicit and fail-closed, but inconsistent across formats. Consider applying the same midnight-to-date rule to CSV strings in `_DAILY_DATE_COLUMNS`, or documenting the asymmetry.

## Disposition

PASS with 0 BLOCKER, 0 MAJOR, 1 MINOR and 5 NIT. Attestation is issued with `uv run python tools/review_attest.py --task T3_05 --implementer-family openai --reviewer-family anthropic`.

---

# T3_05 Review — Attempt 1 (historical)

- **Task**: `T3_05` Korea silo PIT audit, data adapter (reverse order / KST / IS_END cut), activation gate
- **Implementer**: openai / codex / gpt-6.2-sol, commit `f29c680`
- **Reviewer**: anthropic / claude / claude-opus-5-5 (read-only audit)
- **Base**: `main`

## Verdict

**FAIL**

- `blocker_count`: 0
- `major_count`: 4
- `minor_count`: 5
- `nit_count`: 6

No attestation was issued, because `major_count > 0`.

## Commands run (actual output)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_korea_silo.py -q -rs` | `42 passed, 1 skipped`; `SKIPPED [1] tests\unit\test_korea_silo.py:361: could not import 'openpyxl'` |
| `uv run mypy --strict silos/korea/pit_audit.py silos/korea/data_adapter.py silos/korea/panels.py tests/unit/test_korea_silo.py` | `Success: no issues found in 4 source files` |
| `uv run python tools/dev_gate.py --task T3_05` | all 8 checks `[ OK ]`, `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` | only the six `owned_paths` |
| `git diff --check main...HEAD` | no output |
| `crypto_research` / `GenomicWQB` `git status --porcelain` + `rev-parse` | clean, `59e13d6` / `2f57dd2` |
| `git status --porcelain` after every probe and mutation | empty |

## What passes

- **Signatures** match spec §4: `SEALED_FILENAME_TOKENS`, `KoreaPitAuditReport` (all six fields), `audit_korea_sources(source_paths, *, is_end_date, external_execution_confirmed)`, `IS_END_KST`, `load_korea_csv_pit_safe(csv_path, *, date_col, is_bar_end_kst, allow_zone_b_post_is)` and `run_korea_fixed_panels(bars, usdkrw, ktb)`. `SealedAccessError` is a subclass of `ZoneAccessDeniedError`, so invariant 2 holds. All five required tests in spec §7 exist and pass.
- **Dual activation gate**: `ACTIVE` only when the audit passes and `external_execution_confirmed is True`. Non-bool truthy values are refused with `TypeError`.
- **PIT cut, probed with synthetic data under the scratchpad**:
  - The UTC boundary is inclusive to `.999`, and `.999001` and `.999000001` are excluded.
  - KST `bar_end` maps 09:01 to 00:01 UTC.
  - Explicit `Z` or `+09:00` offsets in a `bar_end` file are capped at the KST end of day (for example, `2024-12-31T20:00:00Z` is excluded).
  - A late `t_available` after the cut drops the row.
  - An empty `available_time` gives `INVALID_TIMESTAMP`, and `available < ts` gives `EVENT_AFTER_AVAILABLE`.
  - Reverse-ordered multi-instrument files are sorted ascending and exact duplicates are removed. Conflicting duplicates and different raw representations of the same instant raise `CONFLICTING_DUPLICATE`.
  - Formats `20241231`, `2024.12.29` and `2024/12/30` parse. `24:00` is rejected.
  - Hard-cut rows are never decoded strictly, so a bad byte in a 2025 row does not fail the file.
- **Sealed protection**:
  - Case variants (`SEALED_2025.CSV`) are refused.
  - A real NTFS junction (`mklink /J`) to a `sealed/` directory is refused as `SKIP_SEALED_BY_PATH`.
  - An 8.3 short name (`SEALED~1`) resolves to its long name and is refused.
  - Directories named `sealed`, `oos`, `2025`, `year=2025` and `2025-01` are refused.
  - File symlinks could not be created without privilege (WinError 1314). The monkeypatched `resolve` test covers that branch.
- **Fail-closed audit**, from probes: an empty list, a missing file, a directory, an empty file and a file with only post-cut rows each give `BLOCKED_DATA`. A missing file plus a valid file also gives `BLOCKED_DATA`.
- **Missing openpyxl** gives an explicit `MISSING_EXCEL_READER ... CSV` issue and `BLOCKED_DATA`, with no crash and no silent pass. This holds both through the monkeypatched test and for real in the gate environment, where openpyxl is absent.
- **UD-02**: no network, SQLite, global state or external-repo paths in the code. The tests use only `tmp_path` synthetic data plus the repo's own `factsheet.yaml`.
- **Factsheet values**:
  - Clocks: 09:00–15:45 regular session and 09:00–15:30 cash.
  - B14 times: CN/HK open 10:30, JP lunch 11:30–12:30 and TW close 14:30, all KST.
  - Pessimistic round-trip costs: KOSDAQ150 futures 12 ticks (reference 4), KOSPI200 futures 4, USD/KRW futures 3.2.
  - Tick tables: the B07 band includes the 200,000 KRW boundary, and ETF ticks are 1 KRW below 2,000 and 5 KRW from 2,000.
  - The three `NOT_AVAILABLE` entries match the spec.

## Guard mutation results

Each guard was disabled in place, one at a time, and `tests/unit/test_korea_silo.py` was re-run. The original bytes were restored in a `finally` block, and `git status` was empty afterwards. Of 57 mutations, 34 were killed and 23 survived. The survivors are grouped below.

## Findings

### MAJOR-1 — Fail-closed flags of the activation audit are untested

- **Where**:
  - `silos/korea/pit_audit.py:94-97`: `SOURCE_PATH_ERROR`, `failed = True`
  - `silos/korea/pit_audit.py:113-123`: `SOURCE_READ_ERROR`, `failed = True`
  - `silos/korea/pit_audit.py:128-131`: `NO_IS_ROWS`, `failed = True`
  - `silos/korea/pit_audit.py:111-112`: the `UNSUPPORTED_SOURCE_TYPE` rejection
- **Reproduction**:
  - Delete the `failed = True` line in any of the three handlers. In each case the suite stays at `42 passed, 1 skipped` (mutations B3, B4, B6).
  - Replace `raise ValueError("UNSUPPORTED_SOURCE_TYPE")` with a branch that returns a one-row frame. The suite still passes (B10).
  - With B4 applied, `audit_korea_sources([missing.csv, valid.csv], external_execution_confirmed=True)` returns `ACTIVE`, although one source could not be read. The current code correctly returns `BLOCKED_DATA`.
  - The existing tests always pair the defective source with nothing, or check only `issues`, so `NO_VERIFIED_SOURCES` hides each mutation.
- **Why it matters**: this is the Korea activation gate (spec §5.1, task item 4: it must fail closed on missing or unverifiable sources). The behaviour is correct today, but no test pins it.
- **Required fix**: in `tests/unit/test_korea_silo.py`, add cases that pair one valid source with each of the following and assert `pit_audit_passed is False` and `BLOCKED_DATA`, with `external_execution_confirmed=True`:
  - (a) a missing path, which gives `SOURCE_READ_ERROR`
  - (b) a `resolve()` that raises `OSError` or `RuntimeError`, which gives `SOURCE_PATH_ERROR`
  - (c) a file with only post-cut rows, which gives `NO_IS_ROWS`
  - (d) an unsupported suffix such as `.parquet` or `.txt`, or a directory, which gives `UNSUPPORTED_SOURCE_TYPE`

### MAJOR-2 — Three Zone A cut and path guards survive mutation

- **Where**:
  - `silos/korea/data_adapter.py:111`: the `_ZONE_PARTITION` directory guard
  - `silos/korea/data_adapter.py:150-151`: the KST cap for local-clock files
  - `silos/korea/data_adapter.py:154-155`: `UNSUPPORTED_TIMESTAMP_PRECISION`
- **Reproduction**:
  - **A3**: change the condition to `if name.split("=", 1)[-1] in {"sealed", "oos"}:`. The suite passes, yet `tmp/2025/daily.csv` and `tmp/year=2025/daily.csv` are then opened in Zone A.
  - **A7**: replace line 151 with `pass`. The suite passes. In a TOSS file, `bar_end` `2024-12-31T20:00:00Z` (that is, 2025-01-01 05:00 KST) is then returned. Unmutated, it is excluded (verified by probe).
  - **A9**: replace the raise with `pass`. The suite passes, and an IS row `2024-12-30T00:00:00.0000001Z` is then silently truncated instead of rejected.
- **Required fix**: add tests that kill each of the three:
  - (a) A partitioned path `tmp_path/"2025"/"x.csv"` and `tmp_path/"year=2025"/"x.csv"` raises `SKIP_SEALED_BY_PATH` before `open`.
  - (b) A `bar_end` file with explicit `Z` or `+00:00` offsets whose UTC time is before the UTC cut but after the KST cut is excluded.
  - (c) A sub-microsecond IS timestamp raises `UNSUPPORTED_TIMESTAMP_PRECISION` from the loader and blocks the audit.

### MAJOR-3 — The shipped Excel reader's IS cut is unverified in the gate (skipped test)

- **Where**: `silos/korea/pit_audit.py:43-69` (`_read_excel`, `cutoff=cutoff` at line 64) and `tests/unit/test_korea_silo.py:361` (`pytest.importorskip("openpyxl")`).
- **Is an Excel source required?** No. Spec §6 makes Excel reading an optional dependency, and the required behaviour when openpyxl is missing is an explicit `MISSING_EXCEL_READER` issue without a crash. That behaviour is implemented and tested without a skip. The skip itself is therefore not a Zero-Mock violation of a required feature.
- **The problem**: the implementation still ships a live openpyxl path that reads Zone A data, and its only test always skips in the gate environment.
  - **B12**: change `cutoff=cutoff` to `cutoff=None` in `_read_excel`. The suite passes (`42 passed, 1 skipped`).
  - In any environment where openpyxl is installed, 2025+ rows from an `.xlsx` would then reach `verified_sources` (rows, `last_ts`) with no gate failure. Invariant 3 is unverified on that path.
- **Required fix (implementer, within owned paths)**: either
  - (a) remove the openpyxl branch so that `.xlsx` always yields `MISSING_EXCEL_READER`, or
  - (b) add a gate-run test that monkeypatches `silos.korea.pit_audit.import_module` to return a minimal in-test workbook engine. It must expose `load_workbook(...).active.iter_rows(values_only=True)` and `close()`, yield a header, a 2025 row and a 2024 row, and the test must assert that only the 2024 row is audited.
- **Alternative (outside owned paths, not counted against the implementer)**: add `openpyxl` to the dev dependency group in `pyproject.toml` / `uv.lock` (T0_01 ownership), so that the existing `:361` test runs in the gate. If the orchestrator chooses this route, MAJOR-3 reduces to that dependency change.

### MAJOR-4 — Panel availability and rejection guards untested

- **Where** (`silos/korea/panels.py`):
  - `:158`: `previous_quote.available_at > timestamp` (C2)
  - `:202-203`: B14 `first` and `last` availability checks (C3, C4)
  - `:81`: ts type check (C10)
  - `:85`: naive ts check (C5)
  - `:96`: `available_time` timezone-awareness check (C7)
  - `:98`: `available < ts` check (C6)
  - `:108`: single instrument per session (C8)
  - `:113`: single instrument per timestamp (C9)
- **Reproduction**: disable each guard (condition removed or set to `if False:`). For every one, the suite stays at `42 passed, 1 skipped`. Only the USD/KRW 09:00 quote availability check (`:156`, C1) is killed, by `test_fixed_panels_never_substitute_a_later_usdkrw_open`.
- **Why it matters**: C2, C3 and C4 are lookahead guards (a quote available after the 09:00 or B14 window boundary must not be used). The rest are fail-loud rejections of malformed or multi-instrument input that would otherwise give silent wrong panels.
- **Required fix**: add one test per guard:
  - a late `available_time` on the prior-day USD/KRW close and on the B14 window endpoints, asserting no row
  - naive ts, naive `available_time`, `available_time < ts` and a non-date ts, asserting the specific `ValueError` or `TypeError`
  - two instruments in one session or at one timestamp, asserting `single instrument`

### MINOR-1 — Sealed tokens are not checked in directories, and Unicode variants bypass the name check

- **Where**: `silos/korea/data_adapter.py:105-112`.
- **Reproduction**: the following were all opened in Zone A (`height == 1`), with no `SealedAccessError`:
  - `tmp/sealed_2025/daily.csv`, `tmp/data_2026/daily.csv` and `tmp/sealed_archive/daily.csv`
  - files named `flow_２０２６.csv` and `KQ150fut_1m_ｓealed_2025.csv` (fullwidth characters)

  The row-level cut still removes any 2025+ rows, so nothing leaks to output, but the "never opened" intent (invariant 2, task item 3, "by path ... Unicode variants") is not met.
- **Required fix**:
  - Apply `unicodedata.normalize("NFKC", ...)` before `casefold()`.
  - Check `SEALED_FILENAME_TOKENS` against every path component, not only `name`.
  - Treat any component containing `sealed` as sealed.
  - Add tests for these cases.

### MINOR-2 — Remaining untested input guards

- **Where**:
  - `silos/korea/data_adapter.py:229`: `not all(header)` (A18). For example, `date,,close` is then silently accepted.
  - `silos/korea/data_adapter.py:247`: `date_index >= len(row)` (A24). Without it an `IndexError` escapes the audit's `except` tuple, so the audit crashes instead of returning a report.
  - `silos/korea/pit_audit.py:44-45`: the `.xls` refusal (B9). It survives only because openpyxl is absent.
- **Required fix**: add header `date,,close`, rows shorter than the date index, and (with an engine stub) an `.xls` file to the invalid-source parametrisation.

### MINOR-3 — Naive intraday timestamps in non-`bar_end` files silently default to UTC

- **Where**: `silos/korea/data_adapter.py:137-138` and the audit auto-detection at `pit_audit.py:101-107`.
- **Reproduction**: `datetime,close` with `2024-12-30 09:01` (a KST wall clock, typical for Korean vendors) loads as `09:01 UTC`, which is 18:01 KST. This is conservative for the cut (no lookahead, no 2025+ leak). However, the clock is wrong with no issue raised, and `run_korea_fixed_panels` then finds no 09:00 or B14 sessions and reports `NOT_AVAILABLE` silently. It also affects a TOSS file reached through an alias whose stem lacks `toss` and `1m`.
- **Required fix**: in audit auto-mode, refuse naive intraday (non-date-only) timestamps unless the clock is declared (`bar_end` header, TOSS stem, or explicit offsets), recording an issue such as `UNDECLARED_INTRADAY_CLOCK`. Alternatively, document and test the UTC default explicitly.

### MINOR-4 — 09:00 open anchor uses the 08:59–09:00 bar for `bar_end` futures data

- **Where**: `silos/korea/panels.py:41-44`.
- **Reproduction**: for `bar_end` data, `quotes[09:00]` is the bar ending at 09:00. KOSPI200 futures trade from 08:45 (`factsheet.yaml` `standard_current`), so that bar exists, and `open_price()` returns its opening, the 08:59 price, instead of the 09:00 open. The bar ending at 09:01 is used only as a fallback. No lookahead results, but the overnight/intraday split is off by one bar, against the factsheet note "research window remains anchored at 09:00".
- **Required fix**: when `uses_bar_end`, take `quotes[09:01].opening` (or `quotes[09:00].closing`) as the 09:00 open, and add a test with an 08:45-session `bar_end` series.

### MINOR-5 — Non-positive or non-finite prices are silently dropped in panels

- **Where**: `silos/korea/panels.py:56-60` and `:78-80` (C11 survives).
- **Reproduction**: a close of `0`, `-1` or `NaN` makes the row disappear from every panel with no issue, while a non-numeric string raises `ValueError`. This is a silent filter (AGENTS.md §4.8).
- **Required fix**: raise on non-positive or non-finite prices (null may stay "missing"), or record them in the panel output, and add a test.

### NIT-1

A hard link to a sealed file under a neutral name is opened, because name and path checks cannot detect it. This is inherent to path-based protection. Document it in the module docstring.

### NIT-2

`IS_END_KST = "2024-12-31 23:59:59.999"`, yet UTC-stamped rows up to `2024-12-31T23:59:59.999Z` (which is 2025-01-01 08:59 KST) are admitted. This follows spec §5.3 (`...999Z`) but contradicts the constant's name. Add a comment so the spec owner can settle which applies.

### NIT-3

`external_execution_confirmed` is a caller argument. The phase plan (§3.4) says it comes from `policies/silo_backlog.yaml` (`KR.external_execution_confirmed: false`). This is acceptable per the spec signature, but the binding to the policy file is left to the caller and should be stated in the docstring.

### NIT-4

`09 §3.1` also lists "Nasdaq beta-relative gap" and a "leveraged ETF closing-flow proxy" as Korea panels. Spec §4.3 lists only four. Either note them as out of scope or report them as `NOT_AVAILABLE` panels.

### NIT-5

Rows beyond the cut are not validated. For example, a row with `event_time` after the cut and an earlier `available_time`, a PIT anomaly, is dropped silently rather than flagged. This is acceptable for the hard-cut design but could be surfaced as an audit issue count.

### NIT-6

`panels.py:239` skips constant-series correlations through `except StatisticsError: continue`. This is documented, but the panel gives no reason when it becomes `NOT_AVAILABLE`. Consider adding a `skipped_pairs` field.

## Disposition

FAIL with 0 BLOCKER and 4 MAJOR. All four MAJORs are test-coverage gaps on guards that already behave correctly, or, for MAJOR-3, a shipped optional path whose IS cut never runs in the gate. Each can be fixed inside `tests/unit/test_korea_silo.py` (or, for MAJOR-3, by removing the openpyxl branch). The dependency route for MAJOR-3 lies outside the owned paths and, if chosen, should not be counted against the implementer. No attestation was issued.
