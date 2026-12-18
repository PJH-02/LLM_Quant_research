---
task_id: T1B_08
commit_sha: 7cdf10eeb13ef1f61ffa5c946221bc3d5fb14026
implementer_family: openai
reviewer_family: google
reviewer_agent: antigravity
reviewer_model: gemini-4-neon
verdict: PASS
blocker_count: 0
major_count: 0
---

# T1B_08 EVRL Hotfix — Cross-Family Adversarial Review (`antigravity / gemini-4-neon`)

## Verdict: `PASS` (`blocker_count: 0`, `major_count: 0`)

Commit `7cdf10eeb13ef1f61ffa5c946221bc3d5fb14026` cleanly implements both hotfix objectives — (1) carrying `ECONOMIC_REJECT` lessons into `R06` context with strict `UD-01` anti-reactivation enforcement and explicit `DEV_LESSON` context compilation, and (2) supporting real Bounded Cross-EDA in `_FixtureRunner.invoke` — within strict `owned_paths` boundaries. Independent adversarial runtime probes in `$env:TEMP`, `pytest`, `mypy --strict`, and `tools/dev_gate.py --task T1B_08` all pass with zero regressions.

---

## Focused Adversarial Audit Findings

### 1. Diff Scope (`main..7cdf10eeb13ef1f61ffa5c946221bc3d5fb14026`) — PASS
- `git diff --name-only main..7cdf10eeb13ef1f61ffa5c946221bc3d5fb14026` touches **only** the 4 expected files:
  - `research/cycle/cli.py`
  - `research/cycle/controller.py`
  - `research/cycle/slot_allocator.py`
  - `tests/unit/test_evrl_lite_cycle.py`
- No forbidden paths (`AGENTS.md` §3) read, cited, or modified; external pinned repositories untouched.

### 2. `FixedSlotAllocator` (`research/cycle/slot_allocator.py`) — PASS
- **Code Inspection**:
  - `"ECONOMIC_REJECT"` is added to `_LESSON_TYPES` (`lines 28-34`).
  - When `effective == "R06"` and `len(pool) > limit`, if both `DEV_POSITIVE_PATTERN` and `ECONOMIC_REJECT` lessons exist in the `canonical_json_hash`-sorted pool, `required = [rng.choice(positive), rng.choice(rejected)]` guarantees at least one of each type, and remaining slots are filled via `rng.sample(remaining, min(len(remaining), limit - len(required)))` without duplicates (`lines 97-110`).
  - `EVRL_LITE_DEFAULT_SLOTS` (12 slots total) and `_FALLBACK` mappings remain unchanged.
- **Independent Runtime Probe (`$env:TEMP`)**:
  - Probed across 50 seeds with large mixed pools (`4 DEV_POSITIVE_PATTERN`, `4 ECONOMIC_REJECT`, `6 BOUNDARY_CONDITION`, `3 CLOSED_SCOPE`, plus ignored `EVIDENCE_GAP` and `IMPL_DEFECT`): every seed yielded 3 unique lessons containing at least one `DEV_POSITIVE_PATTERN` and one `ECONOMIC_REJECT`, zero ignored types, and byte-identical results under reversed input order.
  - Verified edge cases: `len(pool) == 3`, duplicate identical lesson dicts in `pool`, and `ECONOMIC_REJECT`-only pools (`len=5`) all behave cleanly without duplicates or `ValueError`.

### 3. `CycleController._generate` & Strict `UD-01` Guard (`research/cycle/controller.py`) — PASS
- **Code Inspection**:
  - Sampled lessons in `slot["context"]` (`"lesson_id" in entry`) are extracted as explicit `_item(entry["lesson_id"], "DEV_LESSON", entry)` entries and stripped from the `TASK` item's `context` list (`lines 574-587`), preventing payload duplication while feeding `DEV_LESSON` items cleanly through `ContextCompiler` in `KNOWLEDGE` mode.
  - `parent_refs` explicitly excludes `ECONOMIC_REJECT` and `CLOSED_SCOPE` (`entry.get("type") not in {"ECONOMIC_REJECT", "CLOSED_SCOPE"}`, `lines 626-631`), preventing rejected strategies from ever granting `root_id`/`parents` inheritance or reactivation under `UD-01`.
  - Non-`R06` slots remain blocked from parent inheritance (`route == "R06"`, `line 634`).
- **Independent Runtime Probe (`$env:TEMP`)**:
  - Probed all 5 `_LESSON_TYPES` (`DEV_POSITIVE_PATTERN`, `BOUNDARY_CONDITION`, `COMPETING_EVIDENCE`, `ECONOMIC_REJECT`, `CLOSED_SCOPE`) as proposed `parents`:
    - `ECONOMIC_REJECT` and `CLOSED_SCOPE` → strictly blocked (`card.parents == []`, fresh `card.root_id == card.card_id`).
    - `DEV_POSITIVE_PATTERN`, `BOUNDARY_CONDITION`, `COMPETING_EVIDENCE` → linked cleanly to parent `root_id` and `parents=[proposed]` on `R06`, and strictly blocked on `R01`.
  - Verified compiled `KNOWLEDGE` mode `hypothesis_card` prompts carry every sampled lesson as a `source_kind == "DEV_LESSON"` item with exact `lesson_id`, `type`, and `scope`, with `TASK.content["context"] == []`.
  - Verified across 2 full cycles (6 `FRESH` prompts + 6 `BLIND_AUDIT` prompts) that `FRESH` and `BLIND_AUDIT` prompts have **0** `DEV_LESSON`, `OBSERVATION`, or `EDA_RESULT` leaks.

### 4. `_FixtureRunner.invoke` Bounded EDA Support (`research/cycle/cli.py`) — PASS
- **Code Inspection**:
  - Shared `_FIXTURE_DISCOVERY_BOUNDS = ("2021-01-01T00:00:00Z", "2021-01-01T23:59:59Z")` keeps observation bounds and fixture EDA bounds consistent (`lines 40, 260, 422`).
  - `_fixture_eda_plan()` reads `eda-policy` from the compiled prompt, selects an approved single-variable `extract_state` statistic (raising `ValueError` rather than faking results if none is authorized), clamps the Discovery window to `[fixture_start, fixture_end]`, and emits a valid PIT market clock (`event_ms < available_ms == decision_ms < execution_ms`) (`lines 234-291`).
  - `_FixtureRunner.invoke()` handles both `eda_plan` and `eda_interpret` (`next_action: "PROPOSE_CARD"`) cleanly (`lines 316-322`).
- **Independent Runtime Probe (`$env:TEMP`)**:
  - Verified all 6 single-variable `extract_state` statistics (`mean_return`, `median_return`, `dispersion`, `hit_rate`, `quantile_spread`, `t_stat_hac`) individually through `controller._explore()`: all 6 returned `eda_status == "PROPOSE_CARD"`, recorded `COMPLETED` in `eda_requests`, and left `0` leaked `RESERVED` leases in budget SQLite.
  - Executed a full 2-cycle E2E offline campaign with a temporary Cross-EDA-enabled mandate authorizing `bars_1m`, `crypto_legacy_campaign_1`, `ALLOWED_STATISTICS`, and `extract_state`:
    - Cycle 1 & Cycle 2: `status=COMPLETED`, `eda_queries=1`, `eda_status=PROPOSE_CARD`, `observations=10`, `candidates=12`, `registered=3`, `lessons=3`.
    - Validated Discovery PIT clock (`event_ms=1609459260000 < available_ms=1609459319999 == decision_ms=1609459319999 < execution_ms=1609459320000`, `zone_label="DISCOVERY"`, `2021-01-01`).
    - Confirmed `EDA_RESULT` flowed into `open_discovery` (`EMPIRICAL`) and `hypothesis_card` (`KNOWLEDGE`), `0` leaks into `FRESH`/`BLIND_AUDIT`, and `0` leaked `RESERVED` leases in budget SQLite.

---

## Minor / Informational Notes (Non-Blocking)
1. **Allowlist vs. denylist in `parent_refs` (`research/cycle/controller.py:626-631`)**: `parent_refs` currently uses a denylist (`entry.get("type") not in {"ECONOMIC_REJECT", "CLOSED_SCOPE"}`). Because `FixedSlotAllocator._LESSON_TYPES` already restricts `R06` to 5 types, this is safe in normal operation; in a future hardening pass, checking an explicit allowlist or excluding any `hypothesis_version` that also carries a rejected verdict/lesson would make the guard even more defense-in-depth.

---

## Mandatory Verification Commands

All executed in PowerShell 5.1 with `$env:PYTHONUTF8 = "1"` and `$env:PYTHONDONTWRITEBYTECODE = "1"` on commit `7cdf10eeb13ef1f61ffa5c946221bc3d5fb14026`:
- `uv run mypy --strict research/cycle tests/unit/test_evrl_lite_cycle.py` → **PASS** (`Success: no issues found in 6 source files`, exit `0`)
- `uv run pytest tests/unit/test_evrl_lite_cycle.py -q` → **PASS** (`23 passed in 241.48s (0:04:01)`, exit `0`)
- `uv run python tools/dev_gate.py --task T1B_08` → **PASS** (`GATE PASSED`, all 7 checks OK, exit `0`)
