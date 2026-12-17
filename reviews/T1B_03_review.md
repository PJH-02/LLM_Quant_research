---
task_id: T1B_03
commit_sha: 1dc35144546adad428df6894e5bf4d074af626d5
implementer_family: anthropic
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: FAIL
blocker_count: 0
major_count: 3
---

# T1B_03 Cross-Family Adversarial Code Review (Attempt 1)

- **Task**: `T1B_03` — 6-Layer Prompt Compiler, Provenance Context Compiler & 13 Own Skills
- **Branch**: `PJH/t1b-03-prompt-compiler`
- **Commit Reviewed**: `1dc35144546adad428df6894e5bf4d074af626d5`
- **Implementer**: `anthropic` (`claude / claude-opus-5-5`)
- **Reviewer**: `google` (`antigravity / gemini-4-neon`, effort `high`)
- **Verdict**: **FAIL** (`blocker_count: 0`, `major_count: 3`, `minor_count: 4`)

---

## 1. Mandatory Verification Commands (Observed Output)

All commands were executed with `$env:PYTHONUTF8 = "1"` and `$env:PYTHONDONTWRITEBYTECODE = "1"`:

| Command | Exit Code | Observed Result |
|---|---|---|
| `uv run pytest tests/unit/test_prompt_compiler.py -q` | `0` | `33 passed in 4.67s` |
| `uv run mypy --strict core/prompt_compiler.py core/context_compiler.py skills/__init__.py tests/unit/test_prompt_compiler.py` | `0` | `Success: no issues found in 4 source files` |
| `uv run python tools/dev_gate.py --task T1B_03` | `0` | All 7 gate stages `[ OK ]` (`validate_dag`, `owned_paths`, `ruff check`, `ruff format --check`, `mypy`, `forbidden AST audit`, `external repos clean`, `acceptance/invariant tests`) -> `GATE PASSED` |

---

## 2. Verification of Implementer Design Notes

1. **`cli_provider=None` raises `NeedInputError` instead of picking a default adapter** — **ALIGNED**. `PromptJob` (`core/schemas.py`) has no `cli_provider` field (`adapter_version` and `model_manifest_id` only). Failing closed with `NeedInputError(["cli_provider"], ...)` avoids silent adapter fallback (`AGENTS.md` §4.8, `11 §2`).
2. **`job.context_snapshot_id` must equal `pack.snapshot_id`** — **ALIGNED**. Enforces cryptographic binding between controller-authorized job and context pack (`11 §2`). (See `MINOR-1` regarding `pack.task_id`.)
3. **Own modes drop `ZONE_C` items except a `WQ_SUMMARY` for the `DIRECTOR`** — **PARTIALLY ALIGNED / DEFECT (`MAJOR-2`)**. `11 §4 DIRECTOR` explicitly permits `dev/허용된 WQ summary`, so a vetted `WQ_SUMMARY` exception for `DIRECTOR` is justified in principle, but the current implementation lacks `trading_secrets`/credential/raw-expression guards (`11 §8`), permits `WQ_SUMMARY` in unintended modes (`RETROSPECTIVE`, `BLIND_AUDIT`), omits symmetric `WQ_*`/`wq_*` blocking in Own modes, and has zero test coverage.
4. **Policy/spec item over `token_budget` raises `BudgetExceededError`** — **ALIGNED**. Prevents silent dropping of mandatory policy/spec layers while deterministically truncating lower priorities (`observation > atom > lesson`) with `len(json_bytes) // 3` (`T1B_03` §6).
5. **Adapter `max_context_tokens` values marked `limits_provenance: ASSUMPTION`** — **ALIGNED**. Accurately reflects `11 §9` / `11 §11` (`초기 운영 가정`, unmeasured limits).

---

## 3. Audit Summary by Probe Area

### Probe 1 — Skills Corpus, Manifest Integrity & Tamper Resistance: **PASS**
- All required deliverables exist and match canonical text in `11 §3–§5.14`:
  - `skills/__init__.py`, `skills/global_policy_digest.md` (`11 §3` + `UD-01`–`UD-04`), 4 `skills/roles/*.md` (`director`, `researcher`, `engineer`, `reviewer`), 13 `skills/common/*.md` (with `§5.14` procedural few-shot in `insight_discovery`, `eda_plan`, `eda_interpret`), 3 `skills/model_adapters/*.yaml` (`agy`, `claude`, `codex`), `policies/skill_manifest.yaml`.
- `active_in_evrl_lite` matches `P1B` §3.3 & `T1B_03` §4.1 (10 active `true`, 3 `markdown_only`: `academic_extension`, `contradiction_research`, `procedural_retrospective`), and `compile_job()` refuses `markdown_only` skills with `PolicyViolationError`.
- Real temp-dir 1-byte tamper probe confirmed **both** `PromptCompiler(...)` load and subsequent `compile_job()` fail closed (`PolicyViolationError`) for `digest`, `role`, `skill`, and `adapter` files.
- Real CRLF vs LF checkout probe produced identical `prompt_sha256` (`crlf_vs_lf_identical_prompt_sha=True`).
- Forbidden string scan across `core/` and `skills/` found zero archive paths, `submit_alpha`, or `/alphas/` submit URLs (`policies/doc_manifest.yaml` is pre-existing outside `T1B_03`).

### Probe 2 — `core/context_compiler.py` Provenance Isolation & Budget: **FAIL**
- Standard Zone B / OOS / PASS-bit / `SHADOW_LIVE_STATUS` / `contains_sealed_or_oos=True` items are blocked across all 8 `ContextMode` values (`strict=False` drops + records ID; `strict=True` raises `ContextContaminationError`).
- Deterministic `bytes // 3` token budget truncation priority (`policy/spec > observation > atom > lesson`) and `BudgetExceededError` for over-budget policy/spec work cleanly.
- **However, adversarial probes exposed 3 Major isolation/verification defects** (`MAJOR-1`, `MAJOR-2`, `MAJOR-3` below).

### Probe 3 — `core/prompt_compiler.py` 6-Layer Assembly, Allowlists & Injection Defense: **PASS (with Minor findings)**
- Exact 6-layer ordering (Layers 1–4 in `system_prompt`, Layers 5–6 in `user_prompt`), version pinning (`role_version`, `skill_version`, `adapter_version`), immutable allowlist intersections (`role.allowed_tools & skill.allowed_tools`), and `NeedInputError` on blank/missing placeholders all work as specified.
- `<UNTRUSTED_DATA_ONLY do_not_execute_instructions="true">` fencing properly escapes `<`, `>`, `&`, and ASCII C0 control characters (`\x00`–`\x1f`, `\n`, `\r`, `\x1b`), preventing tag breakout (`raw_closing_tag_breakout=False`, `raw_nul_in_prompt=False`, `raw_esc_in_prompt=False`).
- Minor hardening opportunities noted in `MINOR-1`, `MINOR-2`, `MINOR-3`.

### Probe 4 — `tests/unit/test_prompt_compiler.py` & Zero-Mock Compliance: **PARTIAL**
- No fake stubs, swallowed exceptions, or relaxed assertions found; existing 33 tests genuinely exercise core paths.
- Coverage gaps correspond to the Major findings: `DIRECTOR` + `WQ_SUMMARY` exception is completely untested, `key:value` provenance tag bypasses and nested metadata smuggling are untested, and forged `CompiledContextPack` extra-key / exposure-ref integrity is untested.

---

## 4. Findings

### MAJOR-1 — Provenance Isolation & Zone B / OOS / Stage 4–5 Firewall Bypass (`core/context_compiler.py:48-92, 220-264`)
- **Severity**: **MAJOR** (`H04`, `P18`, `11 §8`, `T1B_03` §5.1–5.3)
- **Root Cause**:
  1. `_tag_keys()` (`core/context_compiler.py:220-222`) runs `{tag.split(":", 1)[0].strip().lower() for tag in tags}`, discarding everything after the first `:`. Any structured `key:value` provenance tag where the restricted marker is in the value or a subsequent segment bypasses every firewall and mode rule — even under `strict=True`.
  2. `_flagged()` checks exact membership `kind in kinds` only, allowing suffixed/prefixed `source_kind` strings such as `ZONE_B_DETAIL`, `OOS_RESULT`, or `STAGE4_WINNER` to bypass the firewall.
  3. Tag sets do not cover their corresponding kind names (e.g., `_FRESH_TAGS` omits `peer_result`, `dev_perf_summary`, `dev_perf_ranking`, `strategy_ranking`, `peer_score`), and `ENGINEER` / `BLIND_AUDIT` do not check `item.derived_from_peer_perf` (nor include `derived_from_peer_perf` in `_ENGINEER_TAGS` / `_BLIND_TAGS`).
  4. Nested structured metadata inside `item.content` (e.g., `{"meta": {"zone": "ZONE_B", "contains_sealed_or_oos": True, "oos_pass_bit": 1}}`) is never inspected.
- **Reproducible Probe Evidence** (all silently admitted with `len(pack.items) == 1`):
  - `ContextItem("s1", "OBSERVATION", ZoneId.ZONE_A, ("window:oos",), {"x": 1})` in `FRESH` -> **ADMITTED**
  - `ContextItem("s2", "OBSERVATION", ZoneId.ZONE_A, ("zone:zone_b",), {"x": 1})` in `KNOWLEDGE` -> **ADMITTED**
  - `ContextItem("s3", "PROCESS_ERROR", ZoneId.ZONE_A, ("stage:stage4",), {"x": 1})` in `RETROSPECTIVE` -> **ADMITTED**
  - `ContextItem("s4", "ATOM", ZoneId.ZONE_A, ("source:peer_perf",), {"x": 1})` in `FRESH` -> **ADMITTED**
  - `ContextItem("s5", "ATOM", ZoneId.ZONE_C, ("origin:own_private",), {"x": 1})` in `WQ` -> **ADMITTED**
  - `source_kind` = `"ZONE_B_DETAIL"` / `"OOS_RESULT"` / `"STAGE4_WINNER"` -> **ADMITTED**
  - `provenance_tags=("peer_result",)` or `("dev_perf_summary",)` in `FRESH` -> **ADMITTED**
  - `derived_from_peer_perf=True` for `ENGINEER` (`source_kind="MAP_SUMMARY"`) -> **ADMITTED**
  - `content={"meta": {"zone": "ZONE_B", "contains_sealed_or_oos": True}}` -> **ADMITTED**
- **Required Fix**:
  - Inspect all colon/delimiter-separated segments (both keys and values, normalized lowercase) of `provenance_tags`, not just segment `[0]`.
  - Add token/prefix/boundary matching on `source_kind` for sealed/OOS/Zone B/Stage 4–5/Shadow-LIVE patterns (e.g., split on `_`/`-`/whitespace or regex word boundaries for `ZONE_B`, `OOS`, `SEALED`, `PASS_BIT`, `PASS_FAIL`, `SHADOW_LIVE`, `STAGE4`, `STAGE5`, `HELD_OUT`).
  - Align `_FRESH_TAGS`, `_ENGINEER_TAGS`, `_BLIND_TAGS`, `_RETRO_TAGS` with their corresponding kind sets and block `derived_from_peer_perf=True` for `ENGINEER` / `BLIND_AUDIT` as appropriate.
  - Recursively scan structured `content` dicts for explicit contamination metadata keys/flags (e.g., `contains_sealed_or_oos` truthy, `zone` == `ZONE_B`, `source_kind` matching sealed kinds, `provenance_tags` matching barred tags, `derived_from_peer_perf` truthy in `FRESH`) without false-positiving on free-text prose strings.
  - Add unit tests covering all of the above bypass vectors in both `strict=False` and `strict=True`.

### MAJOR-2 — `DIRECTOR` `WQ_SUMMARY` Exception Lacks Secret/Credential/Expression Guards & Asymmetric Own/WQ Isolation (`core/context_compiler.py:90-91, 240-250`)
- **Severity**: **MAJOR** (`11 §1.4`, `11 §4 DIRECTOR`, `11 §8`, `UD-04`)
- **Root Cause**:
  1. `core/context_compiler.py:247-250` allows any `ZoneId.ZONE_C` item with `source_kind == "WQ_SUMMARY"` whenever `role == "DIRECTOR"` in any non-`WQ` mode — including `RETROSPECTIVE` and `BLIND_AUDIT` — without checking for `trading_secrets`, WQ credentials, account secrets, or raw WQ alpha expressions (`11 §8` explicitly excludes `trading secrets` for `DIRECTOR`).
  2. There is no general `trading_secret` / credential / secret guard anywhere in `ContextCompiler`, so `TRADING_SECRET` items pass through for `DIRECTOR` (and other roles) in Own modes.
  3. While `WQ` mode blocks `kind.startswith("OWN_")` and `own`/`own_*` tags even in `ZONE_C`, Own modes only check `item.zone is ZoneId.ZONE_C` and do not symmetrically block `WQ_*` kinds or `wq_*` provenance tags when `zone == ZoneId.ZONE_A`.
  4. `tests/unit/test_prompt_compiler.py` contains zero tests for `DIRECTOR` + `WQ_SUMMARY`.
- **Reproducible Probe Evidence**:
  - `ContextItem("s12", "WQ_SUMMARY", ZoneId.ZONE_C, ("trading_secret", "wq_credentials"), {"api_key": "secret", "alpha_expression": "rank(close)"})` for `DIRECTOR` in `KNOWLEDGE` -> **ADMITTED**
  - `ContextItem("s15", "TRADING_SECRET", ZoneId.ZONE_A, ("trading_secret",), {"key": "live_api_key"})` for `DIRECTOR` in `KNOWLEDGE` -> **ADMITTED**
  - `ContextItem("s16", "WQ_SUMMARY", ZoneId.ZONE_C, (), {"yield": 0.2})` for `DIRECTOR` in `RETROSPECTIVE` -> **ADMITTED**
  - `ContextItem("s13", "WQ_EXPRESSION", ZoneId.ZONE_A, ("wq_raw",), {"expr": "rank(close)"})` for `RESEARCHER` in `KNOWLEDGE` -> **ADMITTED**
- **Required Fix**:
  - Add a universal secret/credential firewall (`TRADING_SECRET`, `WQ_CREDENTIALS`, `ACCOUNT_SECRET`, `API_KEY`, `RAW_EXPRESSION` / `WQ_EXPRESSION` kinds & tags, plus structured `content` key checks for credential/secret/raw-expression fields such as `api_key`, `secret`, `password`, `token`, `credentials`, `cookie`, `wq_credentials`, `alpha_expression`, `raw_expression` on `WQ_SUMMARY` / `DIRECTOR`).
  - Restrict the `DIRECTOR` `WQ_SUMMARY` exception to mandate/summary Own modes only (explicitly disallowing `BLIND_AUDIT`, `RETROSPECTIVE`, and `FRESH`).
  - Symmetrically block `WQ_*` kinds and `wq`/`wq_*` provenance tags in Own modes regardless of `item.zone` (except vetted `DIRECTOR` `WQ_SUMMARY`).
  - Add unit tests explicitly exercising allowed `DIRECTOR` `WQ_SUMMARY` vs rejected credential/raw-expression/secret/wrong-mode/wrong-role cases.

### MAJOR-3 — `ContextCompiler.verify_pack()` Allows Smuggled Extra Keys, Stripped Exposure Refs, and Unhandled `AttributeError` (`core/context_compiler.py:164-175, 374-401` & `core/prompt_compiler.py:540-545`)
- **Severity**: **MAJOR** (`11 §8` exposure inheritance, fail-closed integrity contract)
- **Root Cause**:
  1. `ContextItem.from_packed(entry)` (`core/context_compiler.py:165-175`) only extracts the 7 known fields and ignores any extra keys present in `entry`. However, `PromptCompiler._render_context()` serializes the raw `pack.items` dict verbatim (`_safe_json(pack.items)`), so extra unvalidated keys inside a rehashed/constructed `CompiledContextPack` pass `verify_pack()` and enter Layer 5.
  2. `verify_pack()` hashes `pack.inherited_exposure_refs` into `pack_content_sha256`, but never verifies that `pack.inherited_exposure_refs == _exposure_refs(restored_items)`. A constructed pack can carry exposure-tagged items while omitting `inherited_exposure_refs`, silently breaking exposure inheritance (`11 §8`).
  3. `verify_pack()` does not check `isinstance(pack.items, list)` or `isinstance(entry, dict)` before calling `entry.get(...)` in `from_packed()`, causing an unhandled `AttributeError` that escapes `PromptCompiler._check_binding()`'s `except (TypeError, ValueError)`.
- **Reproducible Probe Evidence**:
  - Forged `CompiledContextPack` with matching `content_sha256`/`snapshot_id`, an extra key `"smuggled_extra": "ZONE_B_LEAK"` on `items[0]`, and `inherited_exposure_refs=[]` (despite `provenance_tags=["exposure:exp-1"]`) -> `ContextCompiler.verify_pack(forged_pack)` **PASSED** (`forged_pack_extra_key_and_stripped_exposure_accepted=True`).
  - Forged `CompiledContextPack` with `items=["not_a_dict"]` and matching `content_sha256` passed to `PromptCompiler.compile_job()` -> raised unhandled `AttributeError: 'str' object has no attribute 'get'` instead of `PolicyViolationError`.
- **Required Fix**:
  - In `ContextItem.from_packed()`, validate `isinstance(entry, dict)` and exact key equality `set(entry.keys()) == _PACKED_ITEM_KEYS` (raising `ValueError` / `TypeError` otherwise).
  - In `verify_pack()`, validate `isinstance(pack.items, list)`, `isinstance(pack.excluded_item_ids, list)`, `isinstance(pack.inherited_exposure_refs, list)`, no duplicate `item_id`s, and `pack.inherited_exposure_refs == _exposure_refs(restored_items)`.
  - Add unit tests verifying that extra keys, stripped `inherited_exposure_refs`, and non-dict `pack.items` all fail closed with `ValueError` / `PolicyViolationError`.

---

### Minor Findings (Recommended Hardening for Attempt 2)

- **MINOR-1 (`core/prompt_compiler.py:529-550`)**: `_check_binding()` checks `role`, `context_mode`, `context_snapshot_id`, and `zone`, but does not check `pack.task_id` against `job.task_id` or resolved `skill.skill_id`. Probe confirmed a pack compiled with `task_id="insight_discovery"` was accepted for `job.task_id="hypothesis_card"`. Recommend enforcing `pack.task_id in {job.task_id, skill.skill_id}`.
- **MINOR-2 (`core/prompt_compiler.py:89, 97-102`)**: `_safe_json()` escapes `<`, `>`, `&` and ASCII C0 controls via `json.dumps`, preventing tag breakout, but leaves Unicode line separators (`\u2028`, `\u2029`), Bidi override controls (`\u202a`–`\u202e`, `\u2066`–`\u2069`), and C1 control characters (`\u007f`–`\u009f`) unescaped. Escape these characters in `_safe_json()` while preserving Korean/Unicode prose.
- **MINOR-3 (`core/prompt_compiler.py:380-389, 491`)**: `job.output_schema_version` is interpolated into the Layer 6 header without newline rejection (`output_schema_version_newline_injected=True`), and `_adapter_settings()` verifies key presence in `_ADAPTER_FILE_KEYS` but not non-blank string values for `limits_provenance`, `instruction_placement`, `reasoning_effort`, `json_schema_mode`, `family`, and `adapter_id`.
- **MINOR-4 (`core/context_compiler.py:90`)**: `_OWN_PRIVATE_TAGS` is defined but never referenced (dead code).

---

## 5. Attestation Status

Per cross-family review protocol (`verdict: FAIL`, `major_count: 3`), **`reviews/T1B_03.attest.json` has NOT been generated**. After the implementer resolves `MAJOR-1`, `MAJOR-2`, and `MAJOR-3` (and ideally `MINOR-1`–`MINOR-4`), re-submit for Attempt 2 cross-family review.
