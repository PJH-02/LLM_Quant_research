---
task_id: T1B_03
commit_sha: d1fc1bc148cbe0431e7c0bbe093c08d88dec610d
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 0
major_count: 2
---

# T1B_03 Cross-Family Adversarial Re-Review (Attempt 2)

- **Task**: `T1B_03` — 6-Layer Prompt Compiler, Provenance Context Compiler & 13 Own Skills
- **Branch**: `PJH/t1b-03-prompt-compiler`
- **Commit Reviewed**: `d1fc1bc148cbe0431e7c0bbe093c08d88dec610d` (prior review commit `b54072868c40b21ff3c243cde2455053bfec3d2f`)
- **Implementer**: `anthropic` (`claude / claude-opus-5-5`)
- **Reviewer**: `google` (`antigravity / gemini-4-neon`, effort `high`)
- **Verdict**: **FAIL** (`blocker_count: 0`, `major_count: 2`, `minor_count: 1`)

---

## 1. Mandatory Verification Commands (Observed Output)

All commands were executed with `$env:PYTHONUTF8 = "1"` and `$env:PYTHONDONTWRITEBYTECODE = "1"`:

| Command | Exit Code | Observed Result |
|---|---|---|
| `uv run pytest tests/unit/test_prompt_compiler.py -q` | `0` | `105 passed in 20.75s` |
| `uv run mypy --strict core/prompt_compiler.py core/context_compiler.py skills/__init__.py tests/unit/test_prompt_compiler.py` | `0` | `Success: no issues found in 4 source files` |
| `uv run python tools/dev_gate.py --task T1B_03` | `0` | All 7 gate stages `[ OK ]` (`validate_dag`, `owned_paths`, `ruff check`, `ruff format --check`, `mypy`, `forbidden AST audit`, `external repos clean`, `acceptance/invariant tests`) -> `GATE PASSED` |

---

## 2. Attempt 1 Findings Disposition (Verified via Real Python Probes in `$env:TEMP`)

| Attempt 1 Finding | Status | Verification Summary |
|---|---|---|
| **MAJOR-1** (9 provenance/Zone B/OOS/Stage 4–5 bypass vectors + camelCase + zero false positives) | **RESOLVED (for all Attempt 1 vectors); 2 NEW edge-case bypasses found in Attempt 2's `_present()`/`_content_labels()`** | All 20/20 Attempt 1 probes (colon-delimited tags, suffixed `source_kind`, `derived_from_peer_perf=True` for `ENGINEER`/`BLIND_AUDIT`, nested metadata dicts, camelCase `containsSealedOrOos`/`sourceKind`/`derivedFromPeerPerf`/`oosPassBit`) are blocked in both `strict=False` and `strict=True`. Benign Korean/English prose mentioning `"oos"`, `"stage4"`, `"zone_b"`, and `"peer_perf"` passed with 0 false positives across 5 role/mode combinations. However, Attempt 2's new `_present()` and `_content_labels()` helpers introduce `MAJOR-2A` and `MAJOR-2B` below. |
| **MAJOR-2** (`DIRECTOR` `WQ_SUMMARY` secret/credential firewall & Own/WQ symmetry) | **RESOLVED** | All 14/14 universal secret/credential/raw-expression probes (`TRADING_SECRET`, `WQ_CREDENTIALS`, `WQ_EXPRESSION`, `API_KEY`, `RAW_EXPRESSION`, nested `api_key`/`secret`/`token`/`password`/`credentials`/`cookie`/`wq_credentials`/`alpha_expression`/`raw_expression`) are blocked in BOTH Own and `WQ` modes. Valid vetted `WQ` context items (Pool A `ATOM`, `WQ_CHECK` failure diagnostic with `template`/`diagnostics`, `WQ_SUMMARY` metadata) are admitted in `WQ` mode without false positives. `DIRECTOR` `WQ_SUMMARY` is permitted ONLY from `ZONE_C` in `KNOWLEDGE`/`CROSS_RESEARCH` when clean, and rejected in `RETROSPECTIVE`/`BLIND_AUDIT`/`FRESH`/`EMPIRICAL`/`FAILURE` and for non-`DIRECTOR` roles. `WQ_*` kinds and `wq`/`wq_*` tags are symmetrically blocked in Own modes even in `ZONE_A`. |
| **MAJOR-3** (`verify_pack()` & `compile_job()` fail-closed integrity) | **RESOLVED** | All 8/8 forged `CompiledContextPack` probes (extra smuggled keys, stripped/mismatched `inherited_exposure_refs`, duplicate `item_id`, non-dict `items` element, non-list `items`/`excluded_item_ids`/`inherited_exposure_refs`) raise `ContextPackIntegrityError`/`ValueError` from `verify_pack()` and `PolicyViolationError` from `PromptCompiler.compile_job()` (never `AttributeError`). |
| **MINOR-1** (`pack.task_id in {job.task_id, skill.skill_id}`) | **RESOLVED** | Verified in `PromptCompiler.compile_job()` (`core/prompt_compiler.py:463-467`). |
| **MINOR-2** (`_safe_json()` escaping of `\u2028`, `\u2029`, Bidi overrides, C1 controls) | **RESOLVED** | All target ranges escaped as `\uXXXX` while preserving readable Korean/Unicode prose and valid JSON round-trip (`core/prompt_compiler.py:92-94, 114-122`). |
| **MINOR-3** (`output_schema_version` & adapter text validation) | **RESOLVED** | Newlines/CR/controls/blank rejected in `job.output_schema_version` (`core/prompt_compiler.py:468-471`); non-blank single-line strings enforced across all 6 adapter text keys and `guidance` (`core/prompt_compiler.py:99-106, 412-419`). |
| **MINOR-4** (dead `_OWN_PRIVATE_TAGS`) | **RESOLVED** | Replaced by live `_OWN_PRIVATE` wired at `core/context_compiler.py:344`. |
| **Baseline** (manifest SHA-256 tamper, CRLF/LF parity, 6-layer order, `<UNTRUSTED_DATA_ONLY>` breakout) | **PASS** | All verified cleanly on temporary corpus copies (`crlf_vs_lf_identical_prompt_sha=True`, 1-byte adapter tamper rejected, 6-layer order preserved, tag breakout and C0/NUL/ESC neutralized). |

---

## 3. New Findings (Attempt 2)

### MAJOR-2A — Boolean `False` PASS-bit / Stage 4–5 / OOS Keys Bypass Both `ContextCompiler` and `PromptCompiler` (`core/context_compiler.py:287-289, 306-307`)
- **Severity**: **MAJOR** (`H04`, `P18`, `04 §3`, `11 §8`, `T1B_03` §5.1)
- **Root Cause**:
  `_present(value)` (`core/context_compiler.py:287-289`) returns `False` for `value is False` across **all** content keys:
  ```python
  def _present(value: Any) -> bool:
      """A content key counts unless its value is an explicit ``None`` or ``False``."""
      return value is not None and value is not False
  ```
  While skipping `False` is valid for explicit provenance-disclaimer flags such as `contains_sealed_or_oos: False` and `derived_from_peer_perf: False`, a PASS/FAIL bit or Stage 4/5 evaluation boolean represented as `False` (`{"oos_pass_bit": False}`, `{"oosPassBit": False}`, `{"stage4_pass": False}`) **is** a 1-bit OOS/Stage 4–5 FAIL signal. Because `_present(False)` drops the key from `content_keys`, the item bypasses `ContextCompiler.compile(strict=False)`, `ContextCompiler.compile(strict=True)`, `ContextCompiler.verify_pack()`, **and** `PromptCompiler.compile_job()`, placing the OOS FAIL bit verbatim into Layer 5 of the compiled prompt. (Notably, `tests/unit/test_prompt_compiler.py:973` already tests integer `0` as a FAIL bit via `{"oos_pass_bit": 0}`, so `False` is an unintended gap.)
- **Reproducible Probe Evidence**:
  - `ContextItem("n4", "OBSERVATION", ZoneId.ZONE_A, (), {"meta": {"oos_pass_bit": False}})` -> `lenient_admitted=True`, `strict_admitted=True`, `verify_pack=PASSED_VERIFY`, `compile_job` emits `"oos_pass_bit": false` in `user_prompt` (`oos_pass_bit_false_in_compiled_prompt: True`).
  - `ContextItem("n5", "OBSERVATION", ZoneId.ZONE_A, (), {"meta": {"oosPassBit": False}})` -> `lenient_admitted=True`, `strict_admitted=True`, `verify_pack=PASSED_VERIFY`.
  - `ContextItem("n6", "PROCESS_ERROR", ZoneId.ZONE_A, (), {"meta": {"stage4_pass": False}})` in `RETROSPECTIVE` -> `lenient_admitted=True`, `strict_admitted=True`, `verify_pack=PASSED_VERIFY`.
- **Required Fix**:
  - Restrict the `value is False` exemption in `_content_labels()` strictly to explicit provenance-disclaimer boolean keys (e.g., `_FALSE_DISCLAIMER_KEYS = frozenset({"contains_sealed_or_oos", "derived_from_peer_perf"})`), so that any other barred key (`oos_pass_bit`, `oosPassBit`, `stage4_pass`, `shadow_live_promoted`, `api_key`, etc.) is still labeled when its value is `False`.
  - Add regression tests verifying `{"oos_pass_bit": False}`, `{"oosPassBit": False}`, and `{"stage4_pass": False}` are blocked in both `strict=False` and `strict=True`, while `{"contains_sealed_or_oos": False, "derived_from_peer_perf": False}` remains admitted.

### MAJOR-2B — `tuple` Containers Inside `ContextItem.content` Bypass `ContextCompiler.compile()` and Produce Contaminated Packs (`core/context_compiler.py:309, 312`)
- **Severity**: **MAJOR** (`H04`, `P18`, `T1B_03` §5.1, `ContextCompiler.compile()`/`verify_pack()` consistency)
- **Root Cause**:
  `ContextItem.__post_init__` validates `self.content` with `json.dumps(...)`, which accepts Python `tuple` containers (idiomatic alongside frozen dataclasses and `ContextItem.provenance_tags: tuple[str, ...]`). However, `_content_labels()` only inspects `isinstance(value, list)` (line 309) and `isinstance(node, list)` (line 312), silently skipping any `tuple`. Because `ContextCompiler.compile()` runs `exclusion_reasons(candidate, ...)` **before** `candidate.packed()` (which JSON-round-trips `tuple` -> `list`), contaminated candidates containing tuples pass `compile(strict=False)` AND `compile(strict=True)` unstripped and are written into `pack.items` as JSON lists. Although `PromptCompiler.compile_job()` later rejects such a pack via `verify_pack()`, `ContextCompiler.compile()` itself violates `T1B_03` §5.1 (`strict=True` fails to raise; `strict=False` fails to exclude and emits a self-contradictory `CompiledContextPack` that immediately fails `ContextCompiler.verify_pack()`).
- **Reproducible Probe Evidence**:
  - `ContextItem("n1", "OBSERVATION", ZoneId.ZONE_A, (), {"rows": ({"zone": "ZONE_B", "contains_sealed_or_oos": True},)})` -> `lenient_admitted=True`, `strict_admitted=True`, `verify_pack=FAILED_VERIFY(ContextContaminationError)`.
  - `ContextItem("n2", "OBSERVATION", ZoneId.ZONE_A, (), {"meta": {"provenance_tags": ("window:oos",)}})` -> `lenient_admitted=True`, `strict_admitted=True`, `verify_pack=FAILED_VERIFY(ContextContaminationError)`.
  - `ContextItem("n3", "WQ_SUMMARY", ZoneId.ZONE_C, (), {"accounts": ({"api_key": "sk-live-123"},)})` -> `lenient_admitted=True`, `strict_admitted=True`, `verify_pack=FAILED_VERIFY(ContextContaminationError)`.
- **Required Fix**:
  - Traverse `(list, tuple)` in `_content_labels()` at both line 309 (`isinstance(value, (list, tuple))`) and line 312 (`elif isinstance(node, (list, tuple)):`), and/or normalize `ContextItem.content` into plain JSON lists on construction.
  - Add unit tests confirming tuple-wrapped metadata dicts, tuple `provenance_tags`, and tuple-wrapped secrets inside `content` are blocked by `ContextCompiler.compile()` in both `strict=False` and `strict=True`.

---

### Minor Finding (Non-Blocking Hardening)
- **MINOR-2A (`core/context_compiler.py:125-127`)**: `_META_VALUE_KEYS` inspects string values under `source_kind`, `kind`, `zone`, `provenance_tags`, `provenance`, `tags`, `tag`, which satisfies Attempt 1's specification, but does not inspect structured metadata keys such as `window` (e.g., `{"meta": {"window": "OOS"}}`), `stage` (`{"meta": {"stage": "stage4"}}`), `origin` (`{"meta": {"origin": "own_private"}}`), or `source` (`{"meta": {"source": "peer_perf"}}`). Consider adding these structured provenance keys if low false-positive risk is confirmed.

---

## 4. Attestation Status

Per cross-family review protocol (`verdict: FAIL`, `major_count: 2`), **`reviews/T1B_03.attest.json` has NOT been generated**. `core/prompt_compiler.py` has zero remaining findings; once the two small surgical fixes in `core/context_compiler.py` (`MAJOR-2A`, `MAJOR-2B`) and their regression tests are added, Attempt 3 is ready for fast PASS attestation.
