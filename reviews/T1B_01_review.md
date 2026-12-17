---
task_id: T1B_01
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# Cross-Family Adversarial Review Report — T1B_01 (Attempt 1)

- **Target Branch / Commit**: `PJH/t1b-01-crypto-adapter` @ `a019e0b0d082db9273a7e43c62ed580694c1dcd1`
- **Implementer**: `codex / gpt-6.2-sol` (`openai`)
- **Reviewer**: `antigravity / gemini-4-neon` (`google`, `effort: high`)
- **Verdict**: **PASS** (`blocker_count: 0`, `major_count: 0`, `minor_count: 4`)

---

## 1. Pre-Audit Workspace & Boundary Check

Executed in PowerShell 5.1 with `$env:PYTHONUTF8 = "1"`:
- `git rev-parse HEAD` -> `a019e0b0d082db9273a7e43c62ed580694c1dcd1` (exact match).
- `git status --porcelain` -> empty.
- `git diff --name-only main...HEAD` -> exact 9 `owned_paths` only:
  1. `adapters/crypto_legacy/__init__.py`
  2. `adapters/crypto_legacy/bt_bridge.py`
  3. `adapters/crypto_legacy/data_bridge.py`
  4. `adapters/crypto_legacy/exposure_importer.py`
  5. `adapters/crypto_legacy/o0_inventory.py`
  6. `policies/silo_backlog.yaml`
  7. `silos/crypto/__init__.py`
  8. `silos/crypto/factsheet.yaml`
  9. `tests/unit/test_crypto_adapter.py`
- External `C:\Users\박제형\Desktop\crypto_research` (`59e13d6`): `git --no-optional-locks status --porcelain` empty before and after all tests and probes; zero new `.pyc` files written (baseline and post-probe count identical at 792).

---

## 2. Mandatory Verification Commands & Exact Outputs

```powershell
$env:PYTHONUTF8 = "1"; $env:PYTHONDONTWRITEBYTECODE = "1"
uv run pytest tests/unit/test_crypto_adapter.py -q
uv run mypy --strict adapters/crypto_legacy/ silos/crypto/ tests/unit/test_crypto_adapter.py
uv run python tools/dev_gate.py --task T1B_01
```

Observed outputs (all exit code `0`):
- **pytest**: `14 passed in 8.51s` (`PYTEST_EC=0`)
- **mypy --strict**: `Success: no issues found in 7 source files` (`MYPY_EC=0`)
- **dev_gate.py --task T1B_01**:
  ```text
  [ OK ] 1. validate_dag
  [ OK ] 2. owned_paths boundary
  [ OK ] 3a. ruff check
  [ OK ] 3b. ruff format --check
  [ OK ] 4. mypy
  [ OK ] 5. forbidden path/import AST audit
  [ OK ] 6. external repos clean
  [ OK ] 7. acceptance / invariant tests
  GATE PASSED
  ```
  (`GATE_EC=0`)

---

## 3. Independent Adversarial Probes (External Temp Dir, Cleaned Up)

All probes ran in an isolated temporary script under `$env:TEMP` with `sys.dont_write_bytecode = True` and `$env:PYTHONDONTWRITEBYTECODE = "1"`, then removed immediately (`PROBE_EC=0`):

1. **Zone A Temporal Firewall & `ALPHA_UNSEAL` (`adapters/crypto_legacy/data_bridge.py`) — PASS**
   - Verified `ZONE_A_ALLOWED_END_MS == 1735689599999` (`2024-12-31T23:59:59.999Z`).
   - Verified `load_bars_window` raises `SealedAccessError` (subclass of `ZoneAccessDeniedError`) for `2025-01-01T00:00:00Z`, `2025-01-01`, `2024-12-31T23:59:59.999001Z` (sub-ms overflow above `1735689599999`), `2024-12-31T23:59:59-01:00` (TZ offset crossing into 2025 UTC), and `2025-06-15T12:00:00Z`.
   - Verified `get_pit_universe` raises `SealedAccessError` for `as_of_date` in `2025-01-01`, `2025-01-01T00:00:00Z`, and `2024-12-31T23:59:59.999001Z`.
   - Verified `sealed`/`oos` path segments and traversal (`../sealed/bars_1m`, `..\sealed\bars_1m`, `../sealed`, `sealed`, `oos`) raise `SealedAccessError` across both `load_bars_window` and `get_pit_universe`.
   - Verified setting `ALPHA_UNSEAL` (both `"1"` and `""`) raises `SealedAccessError` across `load_bars_window`, `get_pit_universe`, `load_tick_bp_table`, and `build_o0_inventory` when `allow_zone_b_sealed=False`.
   - Verified via AST/source inspection that zero runtime code writes to `os.environ["ALPHA_UNSEAL"]`.

2. **Discovery (`2020–2021`) vs IS (`2022–2024`) Isolation & `alpha.explore` Lock — PASS**
   - Constructed a synthetic DataRoot containing `discovery/` (`2020-01`, `2020-12`, `2021-01`, `2021-12`), `is/` (`2022-01`, `2024-12`), plus decoy `sealed/` and `is/.../month=2025-01` partitions.
   - Executed Discovery (`2020-12-31T23:59:00Z`..`2021-01-01T00:00:00Z`, confirming `LowBreadthWarning`), Discovery (`2021-01-01` only, confirming no 2020 warning), and IS (`2024-12-01T00:00:00Z`..`2024-12-31T23:59:59.999Z`) sequentially in the same Python process — all succeeded cleanly and `"alpha.explore" not in sys.modules`.
   - Verified `get_pit_universe` filters rows whose `available_ms > end_ms` (`FUTURE_AVAIL` excluded).
   - Verified cross-window violations (`2022` in `discovery`, `2020`/`2021` in `is`) and inverted ranges (`start_utc > end_utc`) fail closed with `ValueError`.

3. **Cost Factsheet, Backlog & `bt_bridge.py` — PASS**
   - Verified `silos/crypto/factsheet.yaml`: Q6 Campaign 1 windows (`discovery` 2020–2021 with 2020 `low_breadth_warning: true`, `is` 2022–2024, `oos` 2025+ `zone_a_allowed: false`), `stage_3_primary: perp_taker_pessimistic` (`perp:stress/robust_1`, 5.0 bp + 1.0 tick one-way / 10.0 bp + 2.0 ticks round-trip), `perp:base/base` marked `informational_only: true` and `decision_eligible: false`, `maker` marked `capability_available: false` and `status: BLOCKED_CAPABILITY`, and all 5 pre-registered stress episodes (`2020-03`, `2021-05`, `2022-05`, `2022-11`, `2023-03`).
   - Verified `policies/silo_backlog.yaml` matches `T1B_01` §4.1 (`CR`, `WQ`, `KR`, `US`, `FX`).
   - Verified `build_cost_model` blocks `"maker"` / `"MAKER"` / `"Maker"` with `PolicyViolationError("BLOCKED_CAPABILITY: ...")`, and `run_legacy_backtest` blocks `order_type="MAKER"`.
   - Verified real `alpha.bt.engine.run_backtest` execution via `run_legacy_backtest`:
     - `perp:stress/robust_1` fill_bp = `7.0` (5 + 1*2), `perp:stress/base` = `6.0`, `perp:base/base` = `1.0`, `spot:stress/robust_1` = `12.0`.
     - Verified exact fee (`-1.414`), funding (`-1.02`), and price (`+20.0`) PnL accounting on a 5-bar sequence; verified `spot` with `funding=None` succeeds while `perp` with `funding=None` raises `EngineError` (no silent funding skip).
   - Verified `check_no_lookahead_and_causality` catches both a deliberate lookahead signal (`close.shift(-1)`) and a deliberate lookahead fill (order target depending on final bar close) by raising `LookaheadError`.
   - Verified `LEGACY_STATS_CALIBRATION` exact boolean mapping against `T1B_01` §4.4 and `crypto_research/docs/stats_calibration.md`, and verified `stats_calibration_metadata` returns `uncalibrated_warning` for `fama_macbeth`, `ecm`, `event_bootstrap`, and `panel_bootstrap` and omits it for the 6 calibrated methods.

4. **Exposure Importer & O0 Inventory — PASS**
   - Ran `import_legacy_exposures` against real `C:\Users\박제형\Desktop\crypto_research\registry\runs.jsonl` with `crypto_ag_root=None` and an in-memory `LedgerProtocol`: produced 6 valid `core.schemas.ExposureEvent` instances (`source="LEGACY_IMPORT"`), persisted 6 valid `LedgerEvent` records, logged a warning for unavailable `crypto_research_ag`, and left `crypto_research` clean.
   - Ran `build_o0_inventory` on the synthetic DataRoot containing `sealed/` and `month=2025-01`: returned a valid `core.schemas.DataManifest` (`zone=ZoneId.ZONE_A`, 6 approved partition refs, zero `sealed`/`2025` refs, required 2020 low-breadth warning and `BTCST`/`JUP` lineage entries).

5. **Code Hygiene — PASS**
   - Verified via AST inspection of `adapters/crypto_legacy/*.py`: explicit `encoding="utf-8"` on all file opens/reads and `subprocess.run`, `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1` on `subprocess.run`, strict typing (`mypy --strict` clean), zero bare `except:` or silent `except ...: pass`.

---

## 4. Findings Summary

- **BLOCKER**: 0
- **MAJOR**: 0
- **MINOR (Non-blocking hardening notes for future follow-up)**:
  1. `adapters/crypto_legacy/bt_bridge.py` (line 78): If a caller supplies an `orders` DataFrame whose `order_type` column has Polars dtype `pl.Null` (all-null untyped literal), `pl.col("order_type").str.to_uppercase()` raises `polars.exceptions.SchemaError`. Normal `Utf8` columns (including nullable `Utf8` with `None` rows) work cleanly; guarding `orders.schema["order_type"] != pl.Null` would make this defensive against untyped null columns.
  2. `adapters/crypto_legacy/bt_bridge.py` (lines 46–49): `build_cost_model` raises `PolicyViolationError("BLOCKED_CAPABILITY...")` only for exact `"maker"` (case-insensitive); compound strings like `"perp:maker/base"` fail closed with `ValueError("Unsupported cost scenario")` rather than `BLOCKED_CAPABILITY`.
  3. `adapters/crypto_legacy/exposure_importer.py` (line 47): `_YEAR = re.compile(r"\b(\d{4})(?=$|[-/_])")` catches standard ISO dates and `year=`/`month=` partitions, but `\b` does not match an underscore-prefixed token such as `bars_2025_01` (nor compact 8-digit `20250101`). Because the importer never opens referenced data or spec files, this cannot leak sealed data, but tightening the boundary check to `(?<![0-9])(20\d{2})` on date/path fields would harden metadata filtering further.
  4. `adapters/crypto_legacy/exposure_importer.py` (lines 213–214): `if callable(getattr(ledger, "append_event", None)):` would silently skip persistence if an invalid non-`LedgerProtocol` object were passed at runtime; calling `ledger.append_event(...)` directly is preferable fail-fast behavior.

---

## 5. Final Decision

All T1B_01 acceptance criteria, Zone A firewall invariants, Campaign 1 Discovery/IS isolation guarantees, pessimistic cost factsheet rules, real legacy backtest accounting, O0 inventory, exposure import, read-only external repo cleanliness, and mandatory verification gates (`pytest`, `mypy --strict`, `dev_gate.py`) passed with zero blockers and zero majors.

**Verdict: `PASS`** — authorized for cross-family attestation (`reviews/T1B_01.attest.json`).
