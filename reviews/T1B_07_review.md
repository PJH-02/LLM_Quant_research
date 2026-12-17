---
task_id: T1B_07
commit_sha: bb043ea8baf5a12ea370bb9b917ba4ed90cf1465
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# T1B_07 Cross-Family Adversarial Code Review (Attempt 2)

- **Reviewed Commit**: `bb043ea8baf5a12ea370bb9b917ba4ed90cf1465` (on top of Attempt 1 review commit `bc5fb4504ba40f063dff15643b5b0d69e75aab9d`)
- **Branch**: `PJH/t1b-07-triage-own-judge`
- **Implementer**: `anthropic` (`claude / claude-opus-5-5`)
- **Reviewer**: `google` (`antigravity / gemini-4-neon`, effort `high`)
- **Overall Assessment**: All **3 Major** findings (`MAJOR-1`..`MAJOR-3`) and all **3 Minor** hardening items (`MINOR-1`..`MINOR-3`) from Attempt 1 have been cleanly and accurately resolved with targeted regression tests and zero behavioral regressions. All mandatory verification gates (`pytest`, `mypy --strict`, `tools/dev_gate.py --task T1B_07`) and independent Python + SQLite adversarial probes pass.

---

## 1. Mandatory Verification Results

All commands executed with `$env:PYTHONUTF8 = "1"` and `$env:PYTHONDONTWRITEBYTECODE = "1"`:

| Check | Command | Exit Code | Result |
|---|---|---:|---|
| Unit Tests | `uv run pytest tests/unit/test_triage_and_own_judge.py -q` | `0` | `23 passed in 2.16s` |
| Strict Typing | `uv run mypy --strict research/hypothesis evaluation/own_judge.py tests/unit/test_triage_and_own_judge.py` | `0` | `Success: no issues found in 6 source files` |
| Dev Gate | `uv run python tools/dev_gate.py --task T1B_07` | `0` | `GATE PASSED` (steps 1–7 OK, external repos clean) |

---

## 2. Attempt 1 Findings Verification

### Resolved Majors (`major_count: 0`)

1. **[MAJOR-1] Empty `auxiliary_predictions=[]` rejection — RESOLVED**
   - **Fix**: `research/hypothesis/card_validator.py:106-113` explicitly rejects empty/falsy `card.auxiliary_predictions` with `INVALID_CARD:AUXILIARY_STATUS`.
   - **Verification**: Verified via unit test (`test_card_validator_rejects_empty_auxiliary_predictions`) and live probes covering both `UNRESOLVED` and `SPECIFIC` cards (`[]`, `None`), whitespace-only fields (`observable`, `expected`, `basis`, `distinguishes_from`), malformed elements (`[object()]`, raw dicts, non-iterables), and `MECHANISM_UNRESOLVED` contradiction on `SPECIFIC` cards. All fail cleanly with `INVALID_CARD:*` reasons.

2. **[MAJOR-2] `record_verdict` ledger/zone/version/root_id scope enforcement — RESOLVED**
   - **Fix**: `evaluation/own_judge.py:522-541` validates `isinstance(ledger, AppendOnlyLedger)` (`TypeError`), `isinstance(card, HypothesisCard)` (`TypeError`), missing or mismatched `evidence_scope["zone"]` vs `ledger.zone.value` (`PolicyViolationError`), and mismatched `card_id`, `stage`, `card_version`, or `root_id` (`ValueError`) before writing.
   - **Verification**: Verified via unit test (`test_record_verdict_enforces_zone_and_card_lineage`) and live probes against real `ZONE_A`, `ZONE_B`, and `ZONE_C` SQLite ledgers. Rejections leave 0 rows written; valid `ZONE_A` inserts are idempotent and protected by SQLite `BEFORE UPDATE`/`BEFORE DELETE` append-only triggers.

3. **[MAJOR-3] Stage 3 Calmar-passing verdict refutation leakage — RESOLVED**
   - **Fix**: `evaluation/own_judge.py:353` passes `refuted=status is EvidenceStatus.REFUTED_IN_SCOPE` into `_verdict(...)`.
   - **Verification**: Verified via unit test (`test_stage3_calmar_advance_does_not_carry_refutation_fields`) and live probes: a Stage 3 Calmar-passing (`calmar=2.0`, `sharpe=0.7`, `max_drawdown=-0.25`) `SUPPORTED_IN_SCOPE + ADVANCE` verdict with Sharpe `ci_upper=0.6 < 1.0` preserves raw CI diagnostics in `verdict.uncertainty["refutation"]` while keeping `refutation_ci_upper=None` and `refutation_evidence_ref=None` (in both `VerdictRecord` and SQLite `verdicts`). True `REFUTED_IN_SCOPE + REJECT` verdicts still populate both refutation columns and create no preservation/dormant queue (`UD-01`); insufficient-evidence verdicts remain `INCONCLUSIVE + REJECT` with `None` refutation columns.

### Resolved Minors

1. **[MINOR-1] Inverted NAV dates — RESOLVED** (`evaluation/own_judge.py:364-365`): `end < start` produces `ExecutionStatus.INVALID` with `"ACCOUNTING"` tag (`"NAV period_end precedes period_start"`).
   - *Non-blocking note*: If a manually constructed NAV is simultaneously inverted and starts in OOS (e.g. `period_start="2025-06-01", period_end="2022-01-01"`), `_check_period` returns `INVALID` (`ACCOUNTING`) rather than raising `PolicyViolationError` because line 367 checks `start < low.date() or end > high.date()` rather than `min(start, end)`/`max(start, end)`. It still fails closed as `INVALID` and never evaluates or advances.
2. **[MINOR-2] Blank `cost_result.blocked_reason` — RESOLVED** (`evaluation/own_judge.py:108-109, 378-381`): Blank strings (`""`, `"   "`, `"\t\n"`) produce `ExecutionStatus.INVALID` (`"ACCOUNTING"`), never emit an empty failure tag, and persist cleanly to SQLite `verdicts` across stages 0–3 without tripping `verdict_evidence_tags_invalid`.
3. **[MINOR-3] Non-finite floats in invalid cards during `_log_batch` — RESOLVED** (`research/hypothesis/triage.py:684-687, 737-746`): `_json_safe` recursively replaces `NaN`, `+Inf`, and `-Inf` with distinct `{"__non_finite__": ...}` markers before `canonical_json_hash`, preventing `TRIAGE_BATCH` logging crashes while preserving deterministic hash separation.

---

## 3. Adversarial Re-Review Probe Summary

| Probe | Scope | Result | Notes |
|---|---|---|---|
| **Probe 1** | MAJOR-1: Empty & malformed `auxiliary_predictions` | **PASS** | `UNRESOLVED` & `SPECIFIC` empty lists fail with `INVALID_CARD:AUXILIARY_STATUS`; `None`, whitespace fields, malformed items, and status contradictions fail cleanly. |
| **Probe 2** | MAJOR-2: `record_verdict` zone/type/lineage & SQLite triggers | **PASS** | Non-`AppendOnlyLedger`/`HypothesisCard` -> `TypeError`; `ZONE_B`/`ZONE_C`/missing/blank zone -> `PolicyViolationError` (0 rows); mismatched `card_version`/`root_id`/`card_id`/`stage` -> `ValueError` (0 rows); `UPDATE`/`DELETE` blocked by SQLite append-only triggers. |
| **Probe 3** | MAJOR-3: Calmar-pass vs `REFUTED_IN_SCOPE` vs `INCONCLUSIVE` | **PASS** | Calmar-pass `ADVANCE` keeps `refutation_ci_upper=None`, `refutation_evidence_ref=None`, and preserves `uncertainty["refutation"]`; true `REFUTED_IN_SCOPE` populates proof fields; insufficient evidence stays `INCONCLUSIVE + REJECT` with `None` proof fields. |
| **Probe 4** | MINOR-1..3: Inverted dates, blank `blocked_reason`, `NaN`/`Inf` triage logging | **PASS** | All three hardening fixes verified at runtime against real SQLite ledgers (stages 0–3 and `TRIAGE_BATCH` events). |
| **Probe 5** | Regression & Baseline Invariants | **PASS** | `UD-01` zero preservation queues, `root_id` refinement cap (`max_refinements_per_root=2`) + `SPEC_LOCKED`, P0-07 5-class triage (no score summing, random/disagreement audit), and `perp:stress/robust_1` primary cost all intact. |

---

## 4. Verdict

- **Verdict**: `PASS` (`blocker_count: 0`, `major_count: 0`)
- **Attestation**: Generated at `reviews/T1B_07.attest.json` via `tools/review_attest.py`.
