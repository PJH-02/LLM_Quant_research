---
task_id: T1A_04
commit_sha: 24fe873e36bcb4aee614c9b8a16af5c3344fcdf1
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: FAIL
blocker_count: 0
major_count: 3
---

# T1A_04 Cross-Family Adversarial Review (Attempt 1)

- **Scope**: `silos/worldquant/w1_seeder.py`, `silos/worldquant/failure_diagnosis.py`, `skills/wq/{__init__.py,template.md,failure_diagnosis.md}`, `tests/unit/test_wq_w1_seeder.py` at `24fe873`.
- **References read**: `AGENTS.md`, `plans/phases/P1A_WQ_W0_W1.md`, `plans/tasks/T1A_04_wq_w1_knowledge_seeding_and_skills.md`, `core/model_gateway.py`, `adapters/genomic_wqb/{headless_runner,module_guard}.py`, `silos/worldquant/{judge,ledger_mirror}.py`, `04 §1-2`, `06 §8.3`, `11 §7`. I also read `research/knowledge/{atom_loader,fts_store}.py` (the merged T1B_02 Pool A atom schema and its `public_only_for_wq` export), because they are the real upstream of `filter_public_atoms_for_wq`.
- **Verdict**: **FAIL**. BLOCKER 0, MAJOR 3, MINOR 7, NIT 2.

## Mandatory verification (run by the reviewer)

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_wq_w1_seeder.py -q` | `33 passed` |
| `uv run mypy --strict silos/worldquant/w1_seeder.py silos/worldquant/failure_diagnosis.py skills/wq/__init__.py tests/unit/test_wq_w1_seeder.py` | `Success: no issues found in 4 source files` |
| `uv run python tools/dev_gate.py --task T1A_04` | exit `0`, `GATE PASSED` (all 8 steps OK) |
| `grep -rniE "submit_alpha\|/submit"` over the two silo modules and `skills/wq/` | 0 matches |
| GenomicWQB `git status --porcelain`, `.pyc` count before/after the real `alpha_ast` probe | empty, `0 → 0` |

All probes ran with `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1`, using scripts and SQLite files under `$env:TEMP`, which were deleted afterwards.

## What holds (verified by probe)

- `WQCandidateSpec` is imported from `adapters.genomic_wqb.headless_runner` (`ws.WQCandidateSpec is hr.WQCandidateSpec` → `True`).
- `validate_generator_grammar` gives the same results with the real GenomicWQB `alpha_ast`, loaded via `module_guard` from `GenomicWQB/server/alpha_ast.py` with 0 `.pyc` written, and with the fallback parser. It rejects `fake_magic_field`, `evil_op(...)`, three categories, depth 9 (accepts depth 8), unbalanced parentheses, `;` multi-statements, `?:`, keyword args, attributes, `IfExp`, bool and inf constants, chained compares, an unguarded `close / volume`, and `__import__(os)`.
- `propose_templates`, run end-to-end with a **real** `ModelGateway`, a real `BudgetManager`, a real `AppendOnlyLedger(ZONE_C)` with `001_init.sql` and `WQZoneCLedgerMirror`, and a stub CLI runner:
  - A 1×3×4 = 12 combination draft gives exactly 8 candidates, all with `source_tag == "w1_knowledge"` and lineage `{source_atom_ids, family, economic_idea}` preserved. The ledger records `MODEL_CLI_INVOCATION` with no trigger or schema failure.
  - Slot-substitution attacks are rejected: a hallucinated slot value drops the draft, and an undeclared `evil_op` slot drops the draft. A declared but uncatalogued op drops the draft. An operator name substituted into a field position is dropped per candidate, and `{f.__class__}` format injection is rejected. Post-expansion validation runs per candidate: `rank(divide(volume, {d}))` with `d ∈ [5, 0, close]` yields only `rank(divide(volume, 5))`.
  - Quota exhaustion on all routes (2 CLI calls, both quota), all CLIs in cooldown, and malformed output (1 schema repair) all return `[]` without raising. A Zone A / CR gateway ledger raises `ZoneAccessDeniedError` before any CLI call.
- `W1FailureDiagnoser` with the real gateway: `CHECK_UNVERIFIED`, `ERROR`, `PENDING`, `UNVERIFIABLE_WITHOUT_SUBMIT` and summary fallback all route to `RETRY_TECHNICAL_CHECK` with `include_in_learning: False` and 0 CLI calls. `TURNOVER_FAIL` and `HIGH_TURNOVER` (even together with `LOW_SHARPE`) route to `DELEGATE_DIRECTED_MUTATION` with 0 CLI calls. An `action: "SUBMIT"` artifact fails the schema and gives `DEFER`, and so does quota exhaustion.
- The direct and nested Own/private/Zone B/sealed markers listed in the spec and brief are all blocked: `own_experiment_id`, `own_sharpe`, `own_calmar`, `zone_b`, `sealed`, `own_*`, `private_*`, `evidence_scope="own"`, `origin:own_private`, `zone:zone_b`, `zone: "B"`, `OwnSharpe`/`ownSharpe`/`ZONEB`, nesting inside dicts, lists and tuples, sets and bytes, and cycles.

## Findings

### MAJOR-1: canonical public Pool A atoms are silently dropped, so W1 seeding does nothing on the repo's real knowledge store
- **Where**: `silos/worldquant/w1_seeder.py:157-182` (`_is_public_literature`, `filter_public_atoms_for_wq`).
- **What**: The filter only treats an atom as public literature if it has an invented `source_type`/`source`/`source.type` label from `{public_literature, paper, ...}` plus `public`/`is_public`/`visibility`. The repo's canonical schema, `research/knowledge/atom_loader.KnowledgeAtom` (T1B_02, merged), marks provenance with `is_public_literature: bool` and `source_locator`, and has no `source_type`. Its dedicated Zone C export, `FtsStore.search(..., public_only_for_wq=True)`, returns rows in exactly that shape.
- **Evidence**: `filter_public_atoms_for_wq([KnowledgeAtom(pool="A", is_public_literature=True, ...).model_dump()])` keeps **0** atoms. The same is true for a `FtsStore.search(public_only_for_wq=True)` row. As a result, `propose_templates` returns `[]` before any LLM call for every real atom. The unit tests only cover ad-hoc atom shapes and never the canonical schema.
- **Fix**: Recognise the canonical provenance contract: `pool == "A"` and `is_public_literature is True`, with `source_locator` as the citation. Add a test that feeds `KnowledgeAtom.model_dump()` and an `FtsStore.search(public_only_for_wq=True)` row through the filter and `propose_templates`.

### MAJOR-2: Own experiment results and lineage fields pass the Zone A→C filter and are copied verbatim into the Zone C prompt
- **Where**: `silos/worldquant/w1_seeder.py:46-49, 113-154, 178-182`, and `propose_templates` at `:448-464`, which puts whole atoms into `context["public_atoms"]`.
- **What**: Filtering is a denylist of `own|private|sealed|zone_b|...` tokens, followed by a `deepcopy` of the **entire** atom. 04 §2(5) says to copy only atoms "출처가 공개 문헌이고 Own 실험·성과 필드가 없는 것" and states "Own 실험 결과·lesson·성과는 WQ로 넘기지 않는다". 04 §2 (V4.3)(3) defines `transfer_status` (`dev_supported`, `refuted_in_scope`, `SUSPECT`) as state derived from Own runs, so it is an Own experiment result field.
- **Evidence**: Each of the following stays in a kept atom (`kept=1`) and is forwarded to the CLI prompt:
  - `transfer_status: "dev_supported"` and `"SUSPECT"`
  - `lesson_ids`, `source_experiment_id`, `experiment_ids`, `run_id`, `campaign_id`
  - `contradictory_evidence: ["exp-42 own run failed"]`
  - `backtest_sharpe`, `pnl`, `ownsharpe`

  The filter rejects only `experiment_id` and `lesson_id` by exact name, so plural and prefixed forms slip through. Once MAJOR-1 is fixed by accepting canonical atoms, every canonical atom will carry `transfer_status` into Zone C.
- **Fix**: Copy a projection, not the whole atom. Allowlist the keys that may reach Zone C, for example `atom_id`, `pool`, `name`, `claim_type`, `source_locator`, `source_family`, `body_text`, and a screened `evidence_scope`. Always drop `transfer_status`, `contradictory_evidence` (or keep only public citations), `suspect_reason`, `raw_payload`, and any `*experiment*`, `*lesson*`, `*run_id*`, `*campaign*` or metric keys. Keep raising `ZoneIsolationFilterError` for explicit Own markers. Add tests for the leaks listed above.

### MAJOR-3: diagnosis output is not checked for submission suggestions, which breaks spec §5.4 ("어떤 프롬프트·출력에서도 Submit 명령 생성 금지")
- **Where**: `silos/worldquant/failure_diagnosis.py:54-76, 183-187`.
- **What**: Only the `action` literal is enforced. `mutation_class` and `reason` are free-form strings, and the validated artifact goes back to the caller unchanged. The brief's Probe 3 requires the diagnoser to "reject malformed outputs or submission suggestions". The code does not enforce the skill's "Never recommend platform submission" rule.
- **Evidence**: The stub CLI returned `{"action": "MutationClassProposal", "mutation_class": "submit_to_brain", "reason": "Submit this alpha now via /alphas/x/submit"}`. `diagnose()` returned it **as is**, after one real gateway call. The same unscreened path applies to `NewTemplateDraft.draft.economic_idea`, `expected_behavior` and `reason`.
- **Fix**: Restrict `mutation_class` to the GenomicWQB directed-mutation classes (a `Literal` or enum such as turnover/decay, settings/neutralization, universe, or field/operator swap). Reject, and return `DEFER` for, any artifact whose string values match a submit pattern (`submit`, `/alphas/.../submit`, `submit_alpha`, `제출`). Add tests for both.

### MINOR-1: the new silo modules import the unpackaged `skills` top-level, so they fail outside the repo-root cwd
- `w1_seeder.py:28` and `failure_diagnosis.py:19` run `from skills.wq import ...`, but `pyproject.toml` `[tool.hatch.build.targets.wheel] packages` does not list `skills`. Running `uv run --project <worktree> python -c "import silos.worldquant.w1_seeder"` from `$TEMP` raises `ModuleNotFoundError: No module named 'skills'`. This is the first wheel-package module to import `skills`. `skill_dir` is already injected, so the constants and the loader can live in the silo modules, which needs no change outside `owned_paths`.

### MINOR-2: the `mirror` argument of `W1KnowledgeSeeder` is unused
- `w1_seeder.py:431-433` discards `mirror`. Proposals, their source atom IDs and the `DEFER`/quota outcome are not recorded in Zone C beyond the gateway's generic `MODEL_CLI_INVOCATION` event. 04 §2 asks for source IDs and versions to be recorded per model call, so either use the mirror or document why the gateway event is sufficient.

### MINOR-3: the Zone C guard is skipped for gateways without a ledger, and the code reaches into gateway private attributes
- `w1_seeder.py:360-364` checks silo and zone only when `gateway._ledger is not None`. In a probe, a `ModelGateway(..., ledger=None, silo=SiloId.CR, transcript_dir=<zone_a path>)` ran the WQ_TEMPLATE prompt and wrote the Zone C transcript to that directory. The code also depends on `_ledger`, `_silo` and `_budget`. Fail closed when `gateway._silo is not SiloId.WQ`, whether or not a ledger is present.

### MINOR-4: family scoping of repeated failures is dead code, and the LLM is called on every failure after the second
- `failure_diagnosis.py:102-109` reads `report_summary["family"]`, but `judge.evaluate_tier2_submission_checks` never sets it, so the family is always `None`. SHARPE failures of unrelated families in the same campaign, account and settings therefore count as "repeated" (06 §8.3 is per family). The counter returns every check with `count >= 2`, so each later failure triggers another CLI call. The prompt context also omits the expression and family the model would need.

### MINOR-5: `NewTemplateDraft` from diagnosis is returned unvalidated, and there is no public path to validate it before seeding
- In a probe, `draft.fields == ["fake_magic_field"]` was returned as is. Expansion and validation live only inside `propose_templates` and `_expanded_expressions`, so a consumer has no supported way to apply the §5.2 whitelist and grammar check to a diagnosis draft. Expose a `draft_to_candidates(draft, allowed_fields, allowed_ops, ...)` helper, or validate the draft in `diagnose`.

### MINOR-6: deep nesting raises `RecursionError` instead of `ZoneIsolationFilterError`
- `_check_atom` is recursive, so an atom nested 3000 levels deep raises `RecursionError` out of `filter_public_atoms_for_wq` and `propose_templates`. It still fails closed, but with an undocumented exception type. Use an explicit depth cap, or iterate.

### MINOR-7: a 60 s job deadline also caps the CLI timeout for template generation
- With `_CALL_SECONDS = 60` (`w1_seeder.py:33, 416`), `ModelGateway._run` uses `timeout = min(default_timeout_sec=900, remaining≈60)`. Real RESEARCHER CLI sessions that run longer end as `TECHNICAL_FAILURE` and return `[]` silently. Derive the deadline from the routing policy's `default_timeout_sec`, or make it a parameter.

### NIT-1
- `**` is mapped to `power` and emitted verbatim, which is not FASTEXPR syntax. A trailing comma, as in `rank(close,)`, is accepted.

### NIT-2
- Atoms that are not Pool A or not literature are dropped silently instead of raising. This matches the spec's "만 사본 허용", but a debug log of the drop count would make a misconfigured upstream (see MAJOR-1) visible.

## Required for re-review
1. Fix MAJOR-1 to MAJOR-3, with tests that use the canonical `KnowledgeAtom` / `FtsStore` row shapes and adversarial diagnosis artifacts.
2. Address MINOR-1 (import packaging) and MINOR-3 (Zone C guard). The remaining MINOR and NIT items are recommended.
3. Re-run `pytest`, `mypy --strict` and `dev_gate.py --task T1A_04`.
