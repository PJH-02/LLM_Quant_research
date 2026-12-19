# T3_05 Review — Attempt 1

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
