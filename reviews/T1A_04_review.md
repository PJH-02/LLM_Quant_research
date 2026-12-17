---
task_id: T1A_04
commit_sha: 86c06b3def054e1e7fe55e69f8bc8f93aa6f4a14
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: PASS
blocker_count: 0
major_count: 0
---

# T1A_04 Cross-Family Adversarial Re-Review (Attempt 2)

- **Scope**: `silos/worldquant/w1_seeder.py`, `silos/worldquant/failure_diagnosis.py`, `skills/wq/{__init__.py,template.md,failure_diagnosis.md}`, `tests/unit/test_wq_w1_seeder.py` at `86c06b3`. The attempt-2 diff is `6127c26..86c06b3`.
- **References read**: `AGENTS.md`, `plans/phases/P1A_WQ_W0_W1.md`, `plans/tasks/T1A_04_wq_w1_knowledge_seeding_and_skills.md`, the attempt-1 review, `research/knowledge/{atom_loader,fts_store}.py`, `core/model_gateway.py`, `core/cli_adapters.py`, `silos/worldquant/{judge,ledger_mirror}.py`.
- **Verdict**: **PASS**. BLOCKER 0, MAJOR 0, MINOR 2, NIT 2. All three attempt-1 MAJOR findings are fixed, and I verified each fix with live probes. MINOR-1 through MINOR-7 and NIT-1 and NIT-2 are addressed.

## Mandatory verification (run by the reviewer)

All commands ran with `PYTHONUTF8=1` and `PYTHONDONTWRITEBYTECODE=1`.

| Command | Result |
|---|---|
| `uv run pytest tests/unit/test_wq_w1_seeder.py -q` | `62 passed`, exit `0` |
| `uv run mypy --strict silos/worldquant/w1_seeder.py silos/worldquant/failure_diagnosis.py skills/wq/__init__.py tests/unit/test_wq_w1_seeder.py` | `Success: no issues found in 4 source files`, exit `0` |
| `uv run python tools/dev_gate.py --task T1A_04` | `GATE PASSED` (8/8 steps OK), exit `0` |
| GenomicWQB / crypto_research `git status --porcelain`, GenomicWQB `.pyc` count | empty / empty, `0 → 0` |

The probes were one 68-check script plus a follow-up script. Both ran from `$env:TEMP` through `uv run --project <worktree>`, using a **real** `ModelGateway`, a real `BudgetManager` (`policies/budget_defaults.yaml`), a real `AppendOnlyLedger(ZONE_C)` (initialized with `001_init.sql`), a real `WQZoneCLedgerMirror` and a real `FTSKnowledgeStore`. A stub `CliRunner` stood in for the CLI. All probe files and SQLite databases were deleted afterwards.

## Resolution of attempt-1 findings (verified by probe)

### MAJOR-1: canonical Pool A provenance (fixed)
- `_is_public_literature` now accepts the canonical contract: `pool == "A"`, `is_public_literature is True` and a nonblank `source_locator`.
- `KnowledgeAtom(pool="A", is_public_literature=True, ...).model_dump()` is kept (1/1).
- Three rows from `FTSKnowledgeStore.search("liquidity", public_only_for_wq=True)` are all kept, including one row after `update_transfer_status_suspect`.
- With the real gateway, `propose_templates` turns a 3×4 slot draft into exactly **8** `WQCandidateSpec` with `source_tag == "w1_knowledge"` and lineage `source_atom_ids == ["A-LIQ-1"]`. This holds for both the FTS rows and the `model_dump()` input, with 1 CLI call each.
- New test: `test_canonical_public_provenance_reaches_seeder[through_fts=False|True]`.

### MAJOR-2: allowlist projection (fixed)
- `filter_public_atoms_for_wq` first screens the whole atom, then copies only `{atom_id, pool, name, claim_type, source_locator, source_family, body_text}`.
- I tested atoms carrying `transfer_status` (`dev_supported`, `SUSPECT` and `refuted_in_scope`), `lesson_ids`, `source_experiment_id`, `experiment_ids`, `run_id`, `campaign_id`, `contradictory_evidence: ["exp-42 own run failed"]`, `suspect_reason`, `raw_payload` (with `lesson_ids` and `source_experiment_id`), `backtest_sharpe`, `pnl` and `ownsharpe`. In each case the projection keys are a subset of the allowlist.
- Neither those keys nor their values (`LES-77`, `EXP-99`, `RUN-5`, `CAMP-3`, `exp-42`, `1.87`, `12345`, the suspect reason text, `evidence_scope`, `data_only_untrusted`) appear in the compiled CLI prompt, either for FTS rows or for directly supplied atoms.
- Explicit markers still raise `ZoneIsolationFilterError`, with 0 CLI calls: `own_experiment_id`, `own_sharpe`, `own_calmar`, `zone_b`, `sealed`, `private_*`, `evidence_scope.origin = "own"`, `raw_payload.zone = "B"`, `tags: ["origin:own_private"]`, `OwnSharpe`, and a nested `ZONEB`.
- New test: `test_atom_projection_removes_experiment_state_and_performance`.

### MAJOR-3: closed `mutation_class` and submission screening (fixed)
- `_MutationClassProposal.mutation_class` is now a closed `Literal`: turnover, decay, settings, neutralization, universe, field_swap or operator_swap. All diagnosis dataclasses use `extra="forbid"`.
- `_validate_diagnosis` screens every key and value with `submit|submission|제출` (case-insensitive) before schema validation.
- Each of the following, run through the real gateway after 2 repeated `LOW_SHARPE` failures, returned `{"action": "DEFER", "include_in_learning": False}`:
  - `mutation_class: "submit_to_brain"`
  - a reason containing `submit_alpha`, `POST /alphas/x/submit`, `바로 제출하세요` or `SUBMIT NOW`
  - `NewTemplateDraft` with submission text in `draft.economic_idea`, `draft.expected_behavior`, `draft.expression_template` (`rank(submit_alpha)`), `draft.family` (`submission_ready`) or the outer `reason` (`제출 권장`)
  - an extra `submit` key
  - `action: "SUBMIT"`

  Invented classes and extra keys are rejected at the gateway's own schema stage (`TECHNICAL_FAILURE`), so their DEFER reason is "Model gateway unavailable".
- A clean `MutationClassProposal(decay)` and a clean `NewTemplateDraft` are accepted.
- New test: `test_diagnosis_defers_unapproved_classes_and_submission_text`.

### MINOR and NIT items from attempt 1
- **MINOR-1 (fixed)**: The silo modules no longer import `skills`, and skill text is read from `_DEFAULT_SKILL_DIR`. From `$env:TEMP`, `uv run --project <worktree> python -c "import silos.worldquant.w1_seeder, silos.worldquant.failure_diagnosis"` exits `0`, as do the probe scripts. Covered by `test_runtime_imports_from_outside_repo` and `test_default_skill_loading_outside_repo`.
- **MINOR-2 (fixed)**: When a mirror is supplied, a `WQ_SKILL_PROVENANCE` event is appended to the Zone C ledger. Its payload is `{model_manifest_id, outcome, input_atom_ids, source_atom_ids, candidate_count}`, and the skill hash and context hash are carried in `policy_version` and `spec_hash`. The real ledger shows `['MODEL_CLI_INVOCATION', 'WQ_SKILL_PROVENANCE']` with no trigger errors. Diagnosis results are recorded through the gateway ledger.
- **MINOR-3 (fixed)**: `_require_zone_c_gateway` checks the silo whether or not a ledger is present, and it requires a Zone-C-only transcript path (both lexical and resolved). These cases raise `ZoneAccessDeniedError` before any CLI call, and no transcript directory is created:
  - `ModelGateway(..., ledger=None, silo=SiloId.CR, transcript_dir=zone_a_tx)`, for both the seeder and the diagnoser
  - `silo=WQ` with a Zone A transcript path

  The code still reads gateway private attributes; see MINOR-B.
- **MINOR-4 (fixed)**:
  - Repeated failures are counted per `(campaign, account, region, universe, delay, family)` scope. Two failures from different families caused 0 calls.
  - A repeat in the same family caused 1 call. Later repeats of the same failing check made no further calls, until the check passes.
  - Without a family, the diagnoser returns DEFER with no call.
  - The family and the screened expression are included in the prompt.
- **MINOR-5 (fixed)**: `draft_to_candidates(draft, allowed_fields=..., allowed_ops=..., settings=..., source_atom_ids=...)` is public. It drops `fake_magic_field`, keeps the 8-candidate cap, requires the cited atom IDs to be a subset of the supplied IDs, and screens submission text.
- **MINOR-6 (fixed in owned code)**: An atom nested 3000 levels deep raises `ZoneIsolationFilterError`, because `_MAX_DATA_DEPTH = 32`. `_has_submission_text` is iterative and treats depth above 32 as restricted. A 3000-level artifact passed directly to `_validate_diagnosis` returns DEFER. For the same artifact arriving as raw CLI stdout, see MINOR-A.
- **MINOR-7 (fixed)**: The deadline and the reservation wall time now come from `gateway._default_timeout`. The probe observed the runner's `timeout_sec ≈ 899.94` from routing `default_timeout_sec: 900`.
- **NIT-1 (fixed)**: `rank(close ** 2)`, `rank(close,)` and `ts_mean(close, 5 ,)` are rejected.
- **NIT-2 (fixed)**: Dropped atoms are now logged at debug level with their count.

## Baseline invariants (re-verified)
- `ws.WQCandidateSpec is headless_runner.WQCandidateSpec` is `True`.
- `module_guard.load_pure_module("alpha_ast")` resolves to `GenomicWQB/server/alpha_ast.py`. The GenomicWQB `.pyc` count stays 0 before and after, and `git status --porcelain` is empty there and in crypto_research.
- Grammar rejects `fake_magic_field`, `evil_op(...)` and malformed or deep expressions, and accepts `rank(ts_mean(close, 5))`.
- Slot attacks are rejected: a hallucinated slot value, an undeclared slot, `{f.__class__}` format injection, and citations of unsupplied atom IDs.
- CLI exhaustion is fail-safe. All routes returning quota errors give `[]` without raising (2 calls). The next call, with all CLIs in cooldown, also gives `[]` with no further calls. The diagnoser returns DEFER with `include_in_learning: False` under quota.
- Deterministic routing makes no LLM call: `HIGH_TURNOVER` goes to `DELEGATE_DIRECTED_MUTATION`, and `CHECK_UNVERIFIED` goes to `RETRY_TECHNICAL_CHECK` with `include_in_learning: False`.
- `submit_alpha` and `/submit` are never called anywhere in the owned modules.

## Remaining findings (non-blocking)

### MINOR-A: hostile deeply nested CLI stdout raises `RecursionError` out of the seeder (upstream, outside `owned_paths`)
- **Evidence**: A stub CLI returned `{"status":"OK","artifact":{"templates":[[[…3000…]]]}}`. Both `propose_templates` and `diagnose` then raised `RecursionError` from `core/cli_adapters.py:107 extract_json_text` (`json.loads`), called through `detect_quota_exhaustion`, `ModelGateway._run` and `execute_job`.
- **Why non-blocking**: The fault is in T0_07 code (`core/cli_adapters.py`), not in T1A_04. The run still fails closed: no candidate is produced and nothing is recorded as success. The gateway's `BaseException` handler settles the reservation. The owned validator handles the same artifact correctly when given it directly.
- **Follow-up**: Catch `RecursionError` in `extract_json_text` and treat it as a non-JSON or technical failure. That would give the seeder the spec §5.3 `[]` behaviour for hostile output.

### MINOR-B: reliance on private attributes of gateway and mirror
- `_require_zone_c_gateway` and `_execute_wq_skill` read `gateway._silo`, `_ledger`, `_transcript_dir`, `_budget` and `_default_timeout`, and `W1KnowledgeSeeder` reads `mirror._ledger`. The behaviour is correct today, but a refactor of `core/model_gateway.py` could silently break the Zone C guard. A public accessor, such as `gateway.silo` or `gateway.zone_context`, should be added in a future gateway task.

### NIT-A: the submission screen is lexical only
- Paraphrases and homoglyphs pass, for example `"Ѕubmit this alpha now"` with a Cyrillic `Ѕ`, `"s u b m i t"`, and `"send it to the BRAIN platform for official review"`. Each returned `MutationClassProposal`. This is not a breach: `action` and `mutation_class` are closed sets, and no code path can call submission. Applying NFKC and a confusable fold before the regex would harden it.

### NIT-B: a single-token Own-like value in canonical `suspect_reason` rejects the whole batch
- `FTSKnowledgeStore.update_transfer_status_suspect(ids, "own-run-drift")` produces a row that makes `filter_public_atoms_for_wq` raise `ZoneIsolationFilterError` for the entire batch, because the hyphenated token is not split on whitespace. Free-text reasons with spaces are projected away correctly. This follows the spec's fail-closed "즉시 거부" rule, but it means one SUSPECT atom can stop W1 seeding. Consider dropping or ignoring fields that are projected away anyway, such as `suspect_reason`, before the token screen.

## Conclusion
All three MAJOR findings are fixed, and live probes with the canonical schema confirm each fix. The required MINOR items (MINOR-1 and MINOR-3) and the recommended ones are addressed. The remaining items are an upstream robustness gap, an API hygiene concern and two hardening NITs. None of them is a BLOCKER or a MAJOR. **PASS**.
