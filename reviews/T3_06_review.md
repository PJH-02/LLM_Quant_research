---
task_id: T3_06
commit_sha: b60aa9745a6d4b32d0c45903c8119e3da580e044
implementer_family: openai
reviewer_family: anthropic
reviewer_agent: claude
reviewer_model: claude-opus-5-5
verdict: FAIL
blocker_count: 0
major_count: 2
minor_count: 3
---

# T3_06 cross-family review — Attempt 3

Verdict **FAIL**

- blocker_count = 0
- major_count = 2
- minor_count = 3
- nit_count = 2

Reviewed `b60aa9745a6d4b32d0c45903c8119e3da580e044` (parent merge `8125b60`) against `main`, judged against spec §10 and the three orchestrator rulings (no skips; 64-character quarantine basename; path-failure precedence). Implementer: OpenAI / gpt-6.2-sol. Reviewer: Anthropic / claude-opus-5-5. This was a read-only audit. Every probe ran in fresh directories under the reviewer's scratch area, with real Windows junctions (`_winapi.CreateJunction`, the same primitive `_link_dir` uses). Every single-check removal ran in a scratch copy of the 11 owned files, imported ahead of the worktree through `PYTHONPATH`. No owned file was edited. Attestation is withheld because two MAJORs remain.

Most of Attempt 3 is solid. B1 is closed across 405 content probes. The post-construction quarantine junction, drive-root ACLs, nested/equal/trailing-separator roots, M1, M5, M6 and M10 all hold under variation. Two gaps remain. Both are in the B2/M9 path-safety surface, and both let the original harm come back.

## Attempt 2 disposition

| ID | Result | Evidence (Attempt 3 rerun and variations) |
| --- | --- | --- |
| B1 | **Closed** | 41 strings × 9 placements = 369 raw imports. The strings are all 15 Attempt 1/2 reproductions plus 26 variants: zero-width/word-joiner/soft-hyphen splits, `%E2%80%8B`, single/double HTML entities, `%2573`, fullwidth letters and `＠`, `api\u00a0key:`, `Authorization: Bearer …`, `x-api-token:`, `sk-…`, `AKIA…`, `900101-1234567`, `e-mail`, `liveAccount`, and a 6-layer `%25` chain. The placements are `statistical_limitations`, `hypothesis.mechanism`, `failure_tags`, `provenance.exposure_ids`, `metrics_ref`, `instruments`, an extra top-level key, a `windows` dict key and a nested extra key. Every probe returned `QUARANTINED` with the §10.1b precedence reason and 0 exposure rows. 27 pattern-valid twins, one in every patterned string field (run, campaign, hypothesis id/family/inputs/mechanism/horizon, all provenance ids, parents, exposure ids, root/lineage/policy/cohort ids, record-key refs, markets, instruments, failure tags, bundle refs, artifact kind/object id), raised the matching `ExportBlockedError` subclass, left the exchange tree unchanged, and quarantined on import. 9 challenge ids (`ZONE_B_SEALED`, `access_token_redacted`, `Sealed`, `my.password`, `contact_list`, `zone-b`, `Unreleased-1`, `vault`, `id-token`) raised on commit with no file written, and hand-written commits with a recomputed commitment raised `CommitRevealError` on reveal. Enum values (`EvidenceClass`, `EvidenceStatus`, `ExecutionStatus`, `VerdictDecision`) scan clean. |
| B2 | **Partial** (see A3-M1, A3-M2) | All of these held: quarantine junctioned after construction to `wq/export/node_b`, to the OWN source directory, to the OWN store and to an unrelated directory; the quarantine *parent* junctioned to `wq/export` after construction (`QuarantinePathError`, source intact, other roots byte-identical); drive-root ACLs (`C:/`, `C:\`, `C:\.`, `C:\\\\`, `…\..\..` up to the root), the drive-relative `C:`, equal, case-equal, nested-with-trailing-separator and dot-segment roots, and quarantine equal to or inside an exchange, containing a store, at a drive root or relative (`SchemaValidationError`). Two gaps remain. Device-namespace and loopback-share spellings of a root defeat disjointness (A3-M1). The `assert_no_redirect` root-component check has no killing test (A3-M2). |
| M1 | **Closed** | Duplicate members at the top level, nested and deep, lone surrogate key/value, NaN, `1e999`, 70-deep and 200 000-deep nesting quarantine with the specific reason. Commit duplicates, `1.0` schema, invalid namespace, reversed unique hashes, `["x"]` and `[{}]` reveal input all raise. Removing duplicate-key rejection, the depth check, the key surrogate check, `parse_float`, sortedness, `strptime` or the empty-card check each fails a named test. |
| M2 | **Closed** | Basenames are exactly 64 characters (`<22-char stamp>_<30 hex>.quarantine`). The sidecar records the full digest and original path. 259/260-character boundaries hold for the sidecar, the export target and the commit file. A source over 259 characters raises `ExchangePathError` before opening. The S0/S1/S2 seams, the verify-failure unlink and the existing-entry collision all fail closed with the source intact. |
| M5 | **Closed** | Reran `_DroppingGraph`: `ExposureLineageError`, 0 rows, retry `IMPORTED`, then `DUPLICATE_IGNORED`, 1 row. Variation: a graph whose walk raises `RuntimeError` gives 0 new rows, removes the `peer_import_verify_*` directory, leaves the source intact, and a retry gives `IMPORTED` then `DUPLICATE_IGNORED`. Same result with a resolved parent present (1 → 1 rows on failure, 2 after retry). A graph constructor rejection or a backup failure gives `LedgerMismatchError` with 0 rows. |
| M6 | **Closed** | UNKNOWN v1 → numeric v2 → child via `provenance.parents`, `parent_ids`, `peer_records_referenced` or `peer_evaluation_info_used` alone: each inherits {v1, v2, child}, carries `SHARED_EVALUATION_EXPOSURE`, and `network_trial_count == "UNKNOWN"`. An unimported union key gives UNKNOWN plus `UNKNOWN_EXPOSURE`. A peer-local `_PathId` parent leaves the count numeric (30) while the graph stays unresolved. The out-of-order test resolves without rewriting. Each union member, `supersedes`, peer-local mapping and the unresolved→UNKNOWN branch has a killing test. |
| M9 | **Partial** (see A3-M1) | Equal, nested and in-exchange stores and a store junctioned to the other store or exchange fail at ACL load. A store root aliased after load fails export and import with `SchemaValidationError` (source intact, 0 rows). A junction inside a store fails export with `ExchangePathError` and import with `ARTIFACT_PATH_INVALID` quarantine and 0 rows (ruling 3). The Attempt 2 M9 reproduction still succeeds when one store is spelled `\\?\<same dir>`. |
| M10 | **Closed** | Single-field changes give `comparable=false` with exactly that field in `mismatches`: code hash, `ETHUSDT`, an extra market, an added `oos` window key, and `periods_used.end` at `T12:00:00Z`. `V4.3.1-E1`, a date-only end vs `T23:59:59.999999Z`, and a date-only start vs `T00:00:00Z` are comparable. Warnings and row counts equal the control, except that a different instrument legitimately drops `OVERLAPPING_MARKET_SAMPLE` (§10.7). The first import reports `NO_COUNTERPART`. Missing basis gives `MISSING:<field>` (test 3075). |
| M11 | **Partial** (see A3-M2, A3-m1, A3-m2, A3-m3) | 68 independent removals were run (table below). 58 were killed by a named test. 10 survived the full 476-test module. Of those, 5 are equivalent under the §10.2d single-operator threat model, 2 are fail-open survivors (A3-M2), and 3 are fail-loud or boundary-only (A3-m1, A3-m2). The implementer's 233-row table reports none of the 10 as survivors, and 8 of them have no row at all. |

## §10 conformance

| § | Result | Note |
| --- | --- | --- |
| 10.1 a/b/c | Conformant | Patterns, closed `StatisticalLimitation`, unique lists and same-namespace refs across all 5 reference fields. Normalization order is NFKC → bounded decode → Cf strip → NFKC/`\`→`/`/casefold. Same needle and regex lists. Precedence is RESTRICTED > SECRET > PERSONAL. Three call sites: export scans the dump and then revalidates; import scans the raw record after the hash and before the schema; commit/reveal. |
| 10.2 a/b | **Non-conformant** (A3-M1) | §10.2a's "drive or UNC anchor" is implemented as "any anchor", so `\\?\C:\…` and `//?/C:/…` are accepted. §10.6 requires that "an alias … to another root is detected". The `\\?\` and `\\localhost\C$` aliases are not. |
| 10.2 c | Implemented; root component **untested** (A3-M2) | `redirect_kind` is the only link test. The `_lstat` seam covers `S_IFLNK` and the reparse bit. |
| 10.2 d/e/f/g | Conformant | Use-time reload and checks run before each write. Length checks happen before the source is read. Exclusive create. The S0/S1/S2 sequence. Rulings 2 and 3 hold. |
| 10.2 h | Conformant to ruling 1 | No native symlink test and no `pytest.skip`/`xfail` anywhere. The seam covers both bits, and real junction tests remain. |
| 10.3 | Conformant | Invalid UTF-8 bytes map to `INVALID_JSON`. §10.3 names no separate reason for this, so it is not a finding. |
| 10.4 | Conformant (A3-n1) | The shadow backup is taken under the lock and walked. There is a single real insert, and `TemporaryDirectory` cleanup errors propagate. |
| 10.5 | Conformant | The union is persisted in `meta["parent_record_keys"]`, and `_network_trials` traverses it. |
| 10.6 | **Non-conformant** (A3-M1) | Store aliasing through `\\?\`. |
| 10.7 | Conformant | All 10 fields, normalized and persisted. Missing evidence is conservative. Exposure is unchanged. |
| 10.8 | **Non-conformant** (A3-M2, A3-m3) | 2 fail-open survivors, and the table has no row for 8 reachable checks. The 4 named equivalents (rows 16–19: dot-ID membership, `allow_inf_nan`, the two commit `strict=True` flags) are the same checks the openai reviewer accepted at `export_models.py:158,208` and `commit_reveal.py:35,36` of `d1d1ac8`. |
| 10.9 | Conformant | Local ledger only, local lock, temporary shadow. No BRAIN path and no LLM matcher. |
| 10.10 | Conformant | Every listed test exists, except the native symlink test, which ruling 1 waived. |

## Findings

### MAJOR A3-M1 — Device-namespace and loopback-share root spellings defeat disjointness, so the B2 and M9 harms return

`collaboration/schema/export_models.py:674-693` (`roots_disjoint`), `:676` (anchor test), `:737-744`. Reached from `ExchangeRepos.separate_repos` (`:767-770`), `PeerImporter.__init__` (`collaboration/ingest/importer.py:173-177`) and the use-time checks (`importer.py:359-366`, `exporter.py:73-74,111-112`).

`ntpath.realpath` keeps a `\\?\` prefix that the input already carried, and it does not map UNC administrative shares to drives. Both of §10.2b's passes therefore compare `('\\\\?\\c:\\', …)` or `('\\\\localhost\\c$\\', …)` against `('c:\\', …)` and find them disjoint, even though they name the same directory.

**Reproduce** (each in a fresh directory; `Env`, `_place`, `_record_data`, `_write_acl` and `_files` from the test module):

1. Quarantine into WQ. Run `e = Env(root)`, then `PeerImporter(e.acl, e.ledger, e.graph, Path("\\\\?\\" + str(e.wq / "export" / "node_b")))`. Place `b'{"note": "password=hunter2", "zone_b": "sealed"}'` at `own/export/node_b/run_001_v1.json` and import it. The result is `QUARANTINED ENVELOPE_INVALID`, the OWN source is gone, and the rejected OWN bytes, secret included, are now at `wq/export/node_b/<stamp>_<hash>.quarantine` beside a `.reason.json`. Spelling the quarantine as `\\localhost\C$\…\wq\export\node_b` gives the same result.
2. Nested exchanges. `_write_acl(root, own=Path("\\\\?\\" + str(own)), wq=own / "wq", stores=False)` loads. A WQ record exported with `export_research_record(..., exchange_root=own / "wq")` is written under the OWN exchange tree.
3. M9 store alias. Set `own_artifact_dir: <store>` and `wq_artifact_dir: \\?\<store>`, and stage only the OWN artifact bytes. The WQ export verifies against them and publishes.

The same ACL probe accepted `//?/C:/…` and `\\localhost\C$\…` while rejecting `\\.\C:\…`.

**Required fix** Canonicalize every member of `R` before both passes:
- Reject device-namespace roots (`\\?\`, `\\.\`, `//?/`, `//./`), or strip `\\?\` and `\\?\UNC\` to the plain drive or UNC form.
- Also compare file identity: walk each root's nearest existing ancestor chain and compare `os.stat(...)` `(st_dev, st_ino)` against the other roots and their ancestors. This also catches loopback shares, `subst` and mapped-drive aliases that no lexical rule can.

Apply this at load and at use. Add tests for a `\\?\` OWN/WQ exchange, a `\\?\` store and a `\\?\`/`\\localhost\X$` quarantine. Each must fail export and import closed with the source intact and every root byte-identical. The spec owner should also note that the §10.2b algorithm alone cannot meet §10.6's alias requirement.

### MAJOR A3-M2 — Two reachable fail-open checks survive single removal; neither is in the §10.8 table

1. **Root component of `assert_no_redirect`.** `collaboration/schema/export_models.py:710`, mandated by §10.2c ("on `root` and on every component"). In a scratch copy, change `for part in ("", *target.relative_to(root).parts):` to `for part in target.relative_to(root).parts:` and run the full module: **476 passed in 560.16s, exit 0**. Effect, shown on the mutant with real junctions:
   - With the quarantine root junctioned to an unrelated `root/elsewhere`, importing malformed OWN bytes returns `QUARANTINED` and writes both files through the junction.
   - With the OWN exchange root replaced by a junction to an unrelated directory, `export_research_record` publishes `export/node_b/run_001_v1.json` into that directory.

   The unmodified code raises `QuarantinePathError` and `ExchangePathError` respectively. Disjointness cannot catch this, because the redirect target overlaps no other root.

2. **Quarantine member of the use-time root set in `verify_artifacts`.** `collaboration/export/exporter.py:112` (`check_root_set_at_use(acl, quarantine)`, §10.2d step 1 "rebuild `R` with the importer's quarantine" before the store is read). Remove that line: **476 passed in 409.85s, exit 0**. Reachable without a race: junction the quarantine to `wq/export/node_b` before calling import, then import a valid artifact-bearing OWN record. The unmodified code fails closed (`ARTIFACT_PATH_INVALID`, then `QuarantinePathError`, 0 rows). The mutant returns `IMPORTED` and appends a row while the quarantine overlaps WQ. Export is unaffected, because `load_peer_acl` already validates the ACL members.

**Required fix** Add killing tests:
- A real junction (and the `_lstat` seam) at the quarantine root to a non-overlapping directory, and at an exchange root to a non-overlapping directory. Assert `QuarantinePathError` / `ExchangePathError`, the source intact, and nothing in the redirect target.
- An artifact-bearing valid import with a quarantine junctioned into WQ before the call. Assert `QuarantinePathError`, 0 rows and the source intact.

Add both checks to the §10.8 table with the full-module exit-1 command.

### MINOR A3-m1 — Upper-bound relaxations of two §10 constants survive

- `collaboration/schema/export_models.py:131`: changing `_MAX_DECODE_ROUNDS` from 4 to 5 gives **476 passed in 471.69s, exit 0**. The §10.8 row 5 controls pin only the lower bound: `x％252541` settles in round 4, and the obfuscation control needs 8 rounds to settle.
- `collaboration/schema/export_models.py:329`: changing `depth >= _MAX_JSON_DEPTH` to `>` gives **476 passed in 353.27s, exit 0**. The only depth controls are 70 and 200 000 levels.

Neither relaxation lets content through. Every wire field rejects `%`/`&` and deep structures, so an affected string or tree still quarantines, as `SCHEMA_INVALID`. That is why these are MINOR.

**Required fix** Add exact-boundary controls: a string that settles in round 5 must flag `encoding_obfuscation`, and 65 nested containers must give `NESTING_TOO_DEEP` while 64 do not.

### MINOR A3-m2 — Legacy-row branch in `_network_trials` is untested

`collaboration/ingest/importer.py:509-514`. Forcing the new-row path (`if True:`) passes the full module (**476 passed in 536.45s, exit 0**). That mutant raises `KeyError` on any `peer_import` row without `parent_record_keys`, such as a row written by the unmerged Attempt 1/2 format or appended directly through the ledger API. The failure is loud, so this is MINOR. The opposite removal, always taking the legacy path, is killed by the M6 tests.

**Required fix** Add a test that appends a pre-union `peer_import` row (explicit references and `supersedes` only) and asserts the network count and UNKNOWN propagation through it.

### MINOR A3-m3 — §10.8 table omits reachable checks

The duty requires one row per guard. These checks have no row: `importer.py:371,375,383,396,404` (the four `_check_quarantine_path` call sites and the template length pre-check), `export_models.py:710` (root component), `exporter.py:112` (use-time root set), `importer.py:509` (legacy branch), and the `importer.py:586` inherited-warning union.

I removed the re-checks at `:371`, `:396` and `:404` and the template pre-check at `:375` one at a time; each passed the full module (476 passed). I did not run a removal of `:383`. Each of the four is redundant with the `importer.py:382-385` loop, which validates both destinations before the first write, so it only matters under a concurrent change between steps. §10.2d puts that race outside the threat model, so I accept these as equivalent. The `| inherited` union (`importer.py:586`) also passed the full module. It only changes the stored payload: every result and later walk reaches the same parent rows through `parent_exposure_ids`, so I accept it as equivalent too.

**Required fix** List these rows in the report as equivalents with their rationale, alongside the A3-M2 and A3-m1/m2 killers.

### NIT A3-n1 — Shadow-walk exceptions are not mapped

`collaboration/ingest/importer.py:266,296`. §10.4.3 says a raising step results in `ExposureLineageError` or `PolicyViolationError`. A graph whose walk raises `RuntimeError` propagates `RuntimeError`. It still fails closed with 0 rows and cleanup done.

### NIT A3-n2 — Raw token formats outside the closed needle list

`ghp_16C7e42F…`, `xoxb-1234-5678-abcdefgh` and a dotted JWT all match `_PathId` and scan to `[]` (`export_models.py:134-183`). §10.1b fixes the list, so this is a contract observation, not an implementation defect.

## Single-check removal sample (reviewer, independent of the implementer's driver)

Each change was made alone in a fresh scratch copy (`collaboration/`, `policies/`, `tests/`, `pyproject.toml`), with the worktree venv and `PYTHONPATH` set to the copy. I confirmed that `collaboration.__file__` resolves to the copy. The command was `python -m pytest tests/unit/test_collaboration.py -x -q -p no:cacheprovider [-k <targeted>]`. Survivors of the targeted run were rerun on the full module.

| Area | Removed or relaxed (file:line) | First failing test (exit 1) |
| --- | --- | --- |
| B1 | needle `cookie` (`export_models.py:143`) | `test_scan_flags_each_secret_needle_alone[cookie-cookie]` |
| B1 | needle `zoneb` (`:135`) | `test_review_content_reproductions[…statistical_limitations…]` |
| B1 | needle `liveaccount` (`:167`) | `test_review_content_reproductions[…]` |
| B1 | assignment regex (`:176`) | `test_scan_normalization_controls[zero_width]` |
| B1 | email regex (`:181`) | `test_scan_flags_each_personal_needle_alone[person@example.invalid-…]` |
| B1 | `unquote` (`:272`) | `test_scan_normalization_controls[fullwidth_percent]` |
| B1 | `html.unescape` (`:272`) | `test_scan_normalization_controls[html]` |
| B1 | obfuscation marker (`:277`) | `test_scan_normalization_controls[decode_limit]` |
| B1 | Cf strip (`:278`) | `test_scan_normalization_controls[zero_width]` |
| B1 | casefold (`:279`) | `test_review_content_reproductions[…]` |
| B1 | scan keys (`:259`) | `test_sensitive_scan_covers_keys_and_nested_values` |
| B1 | scan lists (`:261`) | `test_sensitive_scan_covers_keys_and_nested_values` |
| B1 | precedence order (`:248-249`) | `test_scan_reason_precedence_reports_all_markers` |
| B1 | `_Label` pattern (`:377`) | `test_review_content_reproductions[hypothesis.mechanism-…]` |
| B1 | `StatisticalLimitation` → `str` (`:550`) | `test_review_content_reproductions[…]` |
| B1 | export scan (`exporter.py:143`) | `test_export_blocks_each_sensitive_pattern[Password: hunter2-password]` |
| B1 | commit scan (`commit_reveal.py:106`) | `test_challenge_content_validated_on_commit_and_reveal[ZONE_B_SEALED-…]` |
| B1 | reveal scan (`commit_reveal.py:172`) | `test_challenge_content_validated_on_commit_and_reveal[ZONE_B_SEALED-…]` |
| B1 | import scan (`importer.py:331`) | `test_import_quarantines_secret_and_sealed_markers` |
| B1 | cross-namespace `parents` (`export_models.py:648`) | `test_cross_namespace_parent_ref_fails_schema[provenance.parents]` |
| B1 | instrument trailing dot (`:383`) | `test_closed_wire_field_rejects_invalid_identifier[…instruments-value23]` |
| B1 | unique lists (`:424`) | `test_record_schema_rejects_duplicate_list_items[hypothesis.inputs-…]` |
| B2 | absolute/anchor (`:676`) | `test_acl_requires_absolute_exchange_repos` |
| B2 | lexical pass (`:680`) | `test_acl_rejects_lexically_nested_roots_even_when_they_resolve_apart` |
| B2 | resolved pass (`:680`) | `test_acl_rejects_exchange_roots_that_resolve_to_one_directory` |
| B2 | reverse containment (`:688`) | `test_acl_requires_separate_exchange_repos[outer/own-outer]` |
| B2 | reparse bit (`:703`) | `test_export_refuses_junction_redirect_into_the_other_namespace` |
| B2 | **root component (`:710`)** | **none: 476 passed, exit 0 (A3-M2)** |
| B2 | final component (`:710`) | `test_redirect_seam_reparse_attribute_blocks_write` |
| B2 | `assert_no_redirect` call (`:730`) | `test_export_refuses_junction_redirect_into_the_other_namespace` |
| B2 | resolved containment (`:731`) | `test_export_checks_resolved_containment_even_after_lstat` |
| B2 | quarantine in use-time root set (`:739`) | `test_import_revalidates_quarantine_after_constructor` |
| B2 | quarantine existing entry (`importer.py:384`) | `test_quarantine_never_overwrites_an_existing_entry[entry]` |
| B2 | importer init disjointness (`importer.py:175`) | `test_importer_refuses_quarantine_inside_an_exchange_repo` |
| B2 | source length (`importer.py:199`) | `test_import_checks_source_path_limit_before_opening` |
| B2 | source root containment (`importer.py:208`) | `test_import_refuses_paths_outside_the_active_exchange` |
| B2 | export re-check after mkdir (`exporter.py:179`) | `test_export_reloads_policy_between_preparation_and_exclusive_create` |
| B2 | export target length (`exporter.py:79`) | `test_export_target_path_boundary[260]` |
| B2 | store root path (`exporter.py:121`) | `test_export_verifies_artifacts_against_the_trusted_store[junction-…]` |
| B2 | `ARTIFACT_PATH_INVALID` mapping (`importer.py:356`) | `test_import_quarantines_artifacts_that_do_not_verify[junction-…]` |
| B2 | **use-time root set in `verify_artifacts` (`exporter.py:112`)** | **none: 476 passed, exit 0 (A3-M2)** |
| B2 | `_check_quarantine_path` at `importer.py:371` / `:396` / `:404`, template length `:375` | none: 476 passed each; equivalent without a race (A3-m3) |
| M2 | source unlink (`importer.py:414`) | `test_corrupted_import_moved_to_quarantine[_invalid_json-INVALID_JSON]` |
| M1 | duplicate key (`export_models.py:307`) | `test_malformed_envelopes_…[_duplicate_member-DUPLICATE_KEY]` |
| M1 | depth (`:329`) | `test_malformed_envelopes_…[_deep_nesting-NESTING_TOO_DEEP]` |
| M1 | key surrogates (`:333`) | `test_malformed_envelopes_…[_lone_surrogate_key-INVALID_UNICODE]` |
| M1 | `parse_float` (`:354`) | `test_malformed_envelopes_…[_overflowing_float-NONFINITE_NUMBER]` |
| M1 | commit sortedness, uniqueness kept (`commit_reveal.py:183`) | `test_reveal_rejects_reversed_unique_hashes` |
| M1 | commit `strptime` (`commit_reveal.py:180`) | `test_reveal_requires_a_valid_utc_commit_time` |
| M1 | empty reveal card (`commit_reveal.py:218`) | `test_reveal_rejects_tampered_commitment_and_non_card_payloads` |
| M1 | commit `_path_id(challenge_id)` (`commit_reveal.py:105`) | `test_commit_never_overwrites_and_validates_inputs` |
| M1 | `_MAX_DECODE_ROUNDS` 4 → 5 (`export_models.py:131`) | none: 476 passed, exit 0 (A3-m1) |
| M1 | depth `>=` → `>` (`:329`) | none: 476 passed, exit 0 (A3-m1) |
| M5 | required resolved parents (`importer.py:301`) | `test_shadow_omitted_resolved_parent_leaves_no_child_row` |
| M5 | required own exposure (`:301`) | `test_result_missing_the_new_exposure_is_rejected` |
| M5 | shadow failure wrap (`:283`) | `test_shadow_graph_constructor_failure_leaves_zero_rows` |
| M5 | walk the real ledger instead of the shadow (`:251`) | `test_result_missing_the_new_exposure_is_rejected` |
| M6 | `provenance.parents` in union (`:542`) | `test_parent_union_preserves_exposure_and_unknown[via0]` |
| M6 | `parent_ids` in union (`:542`) | `test_parent_union_preserves_exposure_and_unknown[via1]` |
| M6 | `peer_evaluation_info_used` in union (`:546`) | `test_parent_union_preserves_exposure_and_unknown[via3]` |
| M6 | `supersedes` in union (`:548`) | `test_superseding_version_keeps_the_superseded_exposure` |
| M6 | unresolved reference → UNKNOWN (`:518`) | `test_network_trial_count_is_unknown_…[unimported_reference]` |
| M6 | peer-local mapping (`:553`) | `test_peer_local_parent_ids_are_unresolved_without_affecting_network_trials` |
| M6 | legacy-row branch forced (`:509`) | none: 476 passed, exit 0 (A3-m2) |
| M6 | inherited-warning union (`:586`) | none: 476 passed; equivalent (A3-m3) |

## Verification

| Command or check | Observed result |
| --- | --- |
| `uv run pytest tests/unit/test_collaboration.py -q` (`-p no:cacheprovider`) | 476 passed in 304.04s, exit 0 |
| `uv run mypy --strict collaboration tests/unit/test_collaboration.py` | `Success: no issues found in 11 source files`, exit 0 |
| `uv run python tools/dev_gate.py --task T3_06` | checks 1–7 `[ OK ]`, `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` | the 11 owned paths plus `reviews/T3_06_review.md` |
| `git diff --check main...HEAD` | no output, exit 0; initial `git status --porcelain` empty |
| Skips and loosened assertions | no `pytest.skip`/`skipif`/`xfail` in the test module; `pytest.approx` appears only in two matcher-ratio asserts at default tolerance |
| Read-only external status | `crypto_research` clean at `59e13d6` (`main...origin/main [ahead 1]`); `GenomicWQB` clean at `2f57dd2` |
| Attestation | Not run: major_count = 2 |
