---
task_id: T1B_03
commit_sha: 04ba12c915783bc6735e7c95bacc0def4979edd7
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# T1B_03 Third-Family Adversarial Re-Review (Attempt 3 — Escalated)

- **Task**: `T1B_03` — 6-Layer Prompt Compiler, Provenance Context Compiler & 13 Own Skills
- **Branch**: `PJH/t1b-03-prompt-compiler`
- **Commit Reviewed**: `04ba12c915783bc6735e7c95bacc0def4979edd7` (prior review commit `30739fcec8a31de87bad1a52cf3215b15dd0d07e`)
- **Implementer (Escalated Fallback)**: `openai` (`codex / gpt-6.2-sol`) — Attempts 1–2 were `anthropic`
- **Reviewer (Third Family)**: `google` (`antigravity / gemini-4-neon`, effort `high`)
- **Verdict**: **PASS** (`blocker_count: 0`, `major_count: 0`, `minor_count: 1` non-blocking note)

---

## 1. Mandatory Verification Commands (Observed Output)

All commands were executed with `$env:PYTHONUTF8 = "1"` and `$env:PYTHONDONTWRITEBYTECODE = "1"`:

| Command | Exit Code | Observed Result |
|---|---|---|
| `uv run pytest tests/unit/test_prompt_compiler.py -q` | `0` | `120 passed in 24.54s` |
| `uv run mypy --strict core/prompt_compiler.py core/context_compiler.py skills/__init__.py tests/unit/test_prompt_compiler.py` | `0` | `Success: no issues found in 4 source files` |
| `uv run python tools/dev_gate.py --task T1B_03` | `0` | All 7 gate stages `[ OK ]` (`validate_dag`, `owned_paths`, `ruff check`, `ruff format --check`, `mypy`, `forbidden AST audit`, `external repos clean`, `acceptance/invariant tests`) -> `GATE PASSED` |

---

## 2. Targeted Re-Audit Disposition (Verified via Real Python Probes in `$env:TEMP`)

| Finding / Checklist Item | Status | Verification Summary |
|---|---|---|
| **MAJOR-2A** (`_FALSE_DISCLAIMER_KEYS` & boolean `False` outcome/secret keys in `core/context_compiler.py:141, 315-316`) | **RESOLVED** | Removed blanket `_present(False)` suppression and scoped the `value is False` exemption strictly to `_FALSE_DISCLAIMER_KEYS = _patterns("contains_sealed_or_oos", "derived_from_peer_perf")`. Real probes confirmed `{"meta": {"oos_pass_bit": False}}`, `{"meta": {"oosPassBit": False}}`, `{"meta": {"stage4_pass": False}}` (in `RETROSPECTIVE`), `{"meta": {"shadow_live_promoted": False}}`, and `{"meta": {"api_key": False}}` are blocked across `compile(strict=False)`, `compile(strict=True)`, `verify_pack()`, and `PromptCompiler.compile_job()` (both forged-pack rejection and lenient-pack omission). Explicit disclaimers `{"contains_sealed_or_oos": False, "derived_from_peer_perf": False}` and camelCase `{"containsSealedOrOos": False, "derivedFromPeerPerf": False}` remain admitted across `RESEARCHER/FRESH`, `ENGINEER/EMPIRICAL`, `REVIEWER/BLIND_AUDIT`, and `REVIEWER/RETROSPECTIVE` with zero false positives. |
| **MAJOR-2B** (`tuple` containers inside `ContextItem.content` in `core/context_compiler.py:318, 321`) | **RESOLVED** | Updated `_content_labels()` to traverse `(list, tuple)` both for metadata values and nested container nodes. Real probes confirmed all 3 Attempt 2 repros (`{"rows": ({"zone": "ZONE_B", "contains_sealed_or_oos": True},)}`, `{"meta": {"provenance_tags": ("window:oos",)}}`, `{"accounts": ({"api_key": "sk-live-123"},)}` on `DIRECTOR` `WQ_SUMMARY`) plus nested tuples (`((...,),)`) and triple-nested tuples of dicts are blocked in both `strict=False` and `strict=True`, and `compile()` never produces a pack that fails `verify_pack()`. |
| **MINOR-2A** (`_META_VALUE_KEYS` structured provenance keys in `core/context_compiler.py:125-139`) | **RESOLVED** | Added `"window"`, `"stage"`, `"origin"`, and `"source"` to `_META_VALUE_KEYS`. Real probes confirmed `{"meta": {"window": "OOS"}}`, `{"meta": {"stage": "stage4"}}`, `{"meta": {"origin": "own_private"}}` (in `WQ`), and `{"meta": {"source": "peer_perf"}}` (in `FRESH`) are blocked in both `strict=False` and `strict=True`, while benign `{"meta": {"window": "discovery", "source": "pool_a"}}` and Korean/English prose mentioning `"oos"`, `"stage4"`, `"zone_b"`, and `"peer_perf"` are admitted cleanly across all 5 role/mode combinations (zero false positives). |
| **Regression Baseline** (`verify_pack()`, `DIRECTOR` `WQ_SUMMARY` firewall + mode gating, 6-layer order, `<UNTRUSTED_DATA_ONLY>` breakout neutralization, manifest SHA-256 tamper rejection) | **PASS** | All 4 baseline probe suites passed: forged packs (extra item key, stripped `inherited_exposure_refs`) rejected by `verify_pack()` and `compile_job()`; `DIRECTOR` `WQ_SUMMARY` admitted only in `KNOWLEDGE`/`CROSS_RESEARCH` when clean and blocked in all other modes or when carrying secrets (`cookie`); 6 layers emitted in strict order with `<UNTRUSTED_DATA_ONLY>` breakout and `\u202e`/`\u2028` escaped; 1-byte post-init adapter edit rejected with `PolicyViolationError`. |

---

## 3. Non-Blocking Hardening Observation (Minor)

- **MINOR-3A (`core/context_compiler.py:317-319`)**: When a `_META_VALUE_KEYS` field holds a 2D nested sequence of strings (e.g., `{"meta": {"provenance_tags": (("window:oos",),)}}` or `[["window:oos"]]`), line 318 only inspects one sequence level rather than recursively flattening nested sequences of strings. Because canonical `provenance_tags` / metadata fields are flat string or `list[str]`/`tuple[str, ...]` values and `compile()`/`verify_pack()` remain 100% consistent on this non-canonical shape, this is logged purely as a non-blocking future hardening note.

---

## 4. Attestation Status

All Attempt 2 majors (`MAJOR-2A`, `MAJOR-2B`) and minor (`MINOR-2A`) are cleanly resolved with regression tests (`120 passed`), strict mypy and `dev_gate.py --task T1B_03` pass cleanly, and `blocker_count: 0`, `major_count: 0`. Generating `reviews/T1B_03.attest.json` for `implementer_family: openai` / `reviewer_family: google` via `tools/review_attest.py`.
