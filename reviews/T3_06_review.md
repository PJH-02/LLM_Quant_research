# T3_06 correctness review — Attempt 2

Verdict **FAIL**

- blocker_count = 2
- major_count = 7
- minor_count = 0

Reviewed `d1d1ac81a2b3f84784c26e37b3148754e895ccc9` against `main`. Implementer Anthropic / claude-opus-5-5. Reviewer OpenAI / gpt-6.3-astra. Attestation withheld.

## Attempt 1 disposition

The IDs below retain the original numbering. A partial fix means the original example passed but a variation exposed a remaining defect.

| ID | Result | Evidence from the rerun |
| --- | --- | --- |
| B1 | Partial | The combined Stage 4, ZONE_B, unreleased and ineligible case raised `RestrictedContentError` and quarantined as `RESTRICTED_CONTENT`. All five original secret and encoded examples raised `ExportBlockedError` and quarantined as `SECRET_DETECTED`. Other fields still leak. |
| B2 | Partial | Real Windows junctions at the researcher and challenge directories blocked writes. The original redirect raised `ExchangePathError` and left WQ empty. An alias resolving beneath WQ failed ACL validation. Quarantine can still cross namespaces. |
| M1 | Partial | The unsigned external committer, changed identity, wrong path, invalid UTC date and duplicate hashes were rejected. Ambiguous JSON still verifies. |
| M2 | Partial | Lone surrogate, NaN, overflow, duplicate eligibility and deep nesting now produce reasoned quarantine. A long Windows path still loses the reason or prevents the move. |
| M3 | Closed | Reversed same-day UTC bounds, omitted schema, string eligibility, evaluated `NOT_EVALUATED` and exposed `INDEPENDENT_OOS` were rejected. The combined missing-schema and string-eligibility probe returned `SCHEMA_INVALID`. |
| M4 | Closed | A changed eligibility flag on an imported key gave `VERSION_CONFLICT`. First-time ineligibility still leaves the file in place. |
| M5 | Partial | Wrong database and zone were rejected. Malformed local artifact and parent arrays failed before insertion. A failed final graph check still leaves a durable row. |
| M6 | Partial | v1 → v2 → child retained all three IDs and shared exposure with explicit peer references. Reverse import order initially produced `UNKNOWN_EXPOSURE` and later resolved in the graph. Other parent fields are dropped. |
| M7 | Closed for explicit peer links | A declared UNKNOWN with 30 known trials stayed UNKNOWN at 60. An UNKNOWN v1 followed by numeric v2 and a child referencing v1 or v2 stayed UNKNOWN in that lineage. An unresolved v1 dependency also propagated. See M6 for the missing links. |
| M8 | Closed | Page size 1 gave 30, 60, 90. Retrying the third gave `DUPLICATE_IGNORED` and changing its digest gave `VERSION_CONFLICT`. |
| M9 | Partial | Bad code digest and inconsistent manifests gave `SCHEMA_INVALID`. Missing bytes gave `ArtifactVerificationError` and `ARTIFACT_MISSING`. Store registration can still cross namespaces. |
| M10 | Partial | Changed manifests and evaluation policy now yield `comparable=false`. A different code version, period or instrument still yields true. |
| M11 | Original three closed, new gaps | Removing WQ absoluteness, quarantine ancestor rejection or version ≥ 1 individually failed the respective regression. Other reachable removals still pass the full suite. |

## Findings

All reproductions use synthetic records and fresh temporary directories. Use `Env`, `_record_data()`, `_place`, `_link_dir`, `_commit`, `_reveal` and `_import` from `tests/unit/test_collaboration.py:104-307,553-560,816-823`. The fixture stages valid artifact bytes. Each export/import probe used the same record with a valid envelope digest unless the probe specifically tests malformed JSON.

### BLOCKER B1 — Restricted text reaches the private exchange

`collaboration/export/exporter.py:64-86,121-153,262-269`, `collaboration/ingest/importer.py:278-287`, `collaboration/export/commit_reveal.py:91-119`

**Reproduce** by setting `evaluation_accounting.statistical_limitations` to a singleton list containing each of the following in separate runs. Each wrote a record, returned `IMPORTED` and added one exposure.

- `ZONE_B/result.json`, `%7Aone%5Fb%2Fresult.json`, `unreleased%2Fresult.json`, `restricted/metrics.json`, `sealed/result.json`, `Zone B unreleased evaluation result`
- `id_token=<redacted>`, `full_name=<redacted>`, `date_of_birth=<redacted>`, `live_account_id=<redacted>`

Only the two evaluation references receive the broader restricted-token check. A challenge named `ZONE_B_SEALED` or `access_token_redacted` also wrote its ID into the filename and JSON and verified as `(True, 1.0)`.

**Required fix** Apply the same normalized content policy to every shared text field and identifier, including challenge metadata. Cover token assignments, personal and live-account fields, encoded references and free text. Distinguish legitimate accounting labels from restricted content. Reject before publication and quarantine on import with no exposure. Test both paths and unchanged destinations.

### BLOCKER B2 — Quarantine can write rejected OWN files into WQ

`collaboration/ingest/importer.py:169-184,201-219,304-323`, `collaboration/schema/export_models.py:404-410,421-434`

**Reproduce** by constructing `e = Env(tmp_path)`, then calling `_link_dir(e.quarantine, e.wq / "export" / "node_b")`. The new directory was a Windows junction. Place malformed JSON under OWN and call `e.import_(path)`. The result was `QUARANTINED`. Both returned paths resolved inside WQ. The importer caches a resolved quarantine path at construction and never rechecks it against the current ACL when moving bytes or writing the sidecar.

Separately, validating an ACL with the drive root as OWN and the fixture's WQ path on that drive succeeded. Appending another separator to a root that already ends in one defeats the prefix test. This probe performed ACL validation only.

**Required fix** Check disjoint roots with path-component ancestry including drive roots. Validate the actual quarantine destination against the current exchanges at use time. Reject redirected components and guard both writes against redirection. Leave the source intact on unsafe destinations. Add a post-construction Windows junction test asserting zero WQ bytes and a drive-root validation test.

### MAJOR M1 — Conflicting commit identities verify

`collaboration/export/commit_reveal.py:135-167`

**Reproduce** by committing one card as node_a and inserting `"researcher_id":"peer_ext",` immediately before the original researcher member. Reveal returned `(True, 1.0)`. The JSON decoder silently selected the last identity before validation.

**Required fix** Reject duplicate members before constructing the commit model. Exercise repeated identity, namespace, timestamp, hash list and commitment members, even when the last value matches the original.

### MAJOR M2 — Long Windows paths break quarantine

`collaboration/ingest/importer.py:304-323`

**Reproduce** with malformed bytes `b'{'` under `export/node_a` in the temporary fixture. A basename of 135 copies of `x` plus `.json` gave a 226-character source, a 250-character moved path and a 262-character reason path. The sidecar write raised an OS error after the source disappeared. With 155 copies, the 246-character source remained in place and the move raised `FileNotFoundError` (WinError 3). Shorter controls produced both files.

**Required fix** Use a bounded quarantine name independent of the input basename. Keep the original path in metadata. Ensure both destination paths work on Windows before consuming the source and recover consistently from sidecar failures. Test both boundaries.

### MAJOR M5 — A rejected graph result leaves an imported exposure

`collaboration/ingest/importer.py:243-257,424-437,558-564`, `tests/unit/test_collaboration.py:1782-1801`

**Reproduce** by extending the existing `_DroppingGraph` test with a row count and a retry through the ordinary importer. After `ExposureLineageError` there was one row. The retry returned `DUPLICATE_IGNORED`. The test currently stops at the exception. The initial walk checks existing rows, then the final walk runs after insertion.

**Required fix** Validate the proposed exposure and parent union before durable insertion or commit only after successful verification in the same transaction. Preserve append-only storage. Assert zero new rows on failure and `IMPORTED` on a valid retry.

### MAJOR M6 — Declared parents can lose both exposure and uncertainty

`collaboration/ingest/importer.py:439-467,477-505`, `collaboration/schema/export_models.py:240-248,292-294,393-401`

**Reproduce** with `_run_versions()` from `tests/unit/test_collaboration.py:1803`. Give evaluated v1 an UNKNOWN trial count and import v1 then unevaluated v2. On the child put `OWN_DEV:node_a:v:v2` in both `provenance.parents` and `evaluation_accounting.parent_ids`, leaving `peer_records_referenced=[]`. The child inherited only itself, reported only `OVERLAPPING_MARKET_SAMPLE` and returned 60 known trials with `has_unknown_peers=false`. With the same key in the explicit peer list it inherited all three IDs, shared evaluation and UNKNOWN with a known subtotal of 60.

**Required fix** Resolve recognized parent keys from both fields into the same namespace-checked union, or require matching explicit references and reject inconsistent records. Preserve uncertainty for unresolved parentage. Test each field alone, both together and out-of-order arrivals.

### MAJOR M9 — One namespace's artifact can validate the other

`collaboration/schema/export_models.py:435-442,469-471`, `collaboration/export/exporter.py:198-231`

**Reproduce** by staging only the default OWN artifact. Configure `wq_artifact_dir` to the same directory as `own_artifact_dir`. Change the record namespace and classification to WQ and call `export_research_record` directly, avoiding the fixture's automatic staging. The normal WQ artifact path did not exist. The WQ export succeeded using the OWN bytes.

**Required fix** Validate disjoint namespace stores and separation from exchange trees, lexically and after resolution. Reject store aliases, junctions and nested roots in ACL validation and verify both import and export fail closed.

### MAJOR M10 — Comparison ignores code and sample differences

`collaboration/ingest/importer.py:54-60,457-476,518-548`

**Reproduce** with two distinct runs for the same hypothesis and manifest. In separate trials change only the second code hash to another valid digest, change BTCUSDT to ETHUSDT, or narrow the periods used, IS window and evidence period to 2023. All returned `comparable=true`. The instrument change even removed the overlap warning. Only two manifest fields and two policy versions are compared.

**Required fix** Persist and compare the available code version, markets, instruments and actual evaluation periods/windows as required by 07 §§3–4. Normalize equivalent forms. Report mismatches, treat missing evidence conservatively and preserve exposure accounting.

### MAJOR M11 — Reachable check removals still pass all 274 tests

`tests/unit/test_collaboration.py:476-509,597-634,1252-1298,1302-1351,1429-1457,1614-1676,1919-1960,2160-2176`

**Reproduce** in separate scratch copies with one change at a time. Run the targeted tests with `-x`, then run the full unmodified collaboration test module for every survivor. I counted **155 isolated changes** covering the content, path and challenge checks plus selected schema, ledger and artifact checks. **136** produced a failing test (exit 1). **19** returned **274 passed** (exit 0). I excluded setup errors, malformed edits and duplicate trials. This is an independent sample with finer-grained removals. The original 228-entry list was unavailable for one-to-one comparison.

Each row lists independent changes. Numbers in parentheses count surviving removals.

| Source | Removed or relaxed check | Distinguishing regression to add |
| --- | --- | --- |
| `collaboration/export/exporter.py:81,85` (4) | Delete one needle from the compact marker tuples | Test `auth_token`, `session_token`, `api_token` and `email` each followed by `=<redacted>`. Assert the expected marker in isolation and rejection in both directions. |
| `collaboration/export/exporter.py:105,107,116` (3) | Drop initial NFKC, post-decode NFKC or format-character removal separately | `x％252541` gained a spurious encoding warning. `%EF%BC%B0assword` lost its password marker. `to\u200bken=<redacted>` with an actual zero-width space lost its assignment marker. |
| `collaboration/export/exporter.py:167,215` (2) | Drop `is_symlink()` or omit the final artifact component from link checks | Exercise a real symlink and a linked final artifact separately. This host denied native symlink creation with WinError 1314. Real junctions were available and tested. Junction tests alone did not detect the symlink removal. |
| `collaboration/export/commit_reveal.py:42-43,144,182` (4) | Widen schema version or namespace to str, remove ordering while retaining uniqueness, or drop the dict test | I verified the changed readers accepted version `1.0`, a recomputed invalid namespace in WQ and a reversed unique list with the original commitment, each as `(True, 1.0)`. A nonempty string in the reveal list returned `(False, 0.0)` instead of raising. |
| `collaboration/schema/export_models.py:194,326` (2) | Permit a dot segment or widen sharing classification to str | Test `bundle/./metrics.json` and validate an unknown classification directly with `ExportSharing`. The outer record's separate consistency check still catches a classification mismatch. |

**Required fix** Add independent negative and normalization-control cases for the reachable differences. Exercise a symlink-capable environment for the native symlink case. Re-run each removal and show the intended test fails.

The other four survivors are equivalent at the current exchange interfaces, with the following limits.

| Source | Judgment |
| --- | --- |
| `collaboration/schema/export_models.py:158` | Only the explicit membership test for dot and double dot is redundant. The path pattern already requires an alphanumeric first character and both also end in a dot. Removing the entire condition or just the trailing-dot check failed the suite. |
| `collaboration/schema/export_models.py:208` | Removing `allow_inf_nan=False` makes no difference for the current field types. No floating-point field accepts such values and envelope parsing independently rejects them. |
| `collaboration/export/commit_reveal.py:35,36` | Removing each `strict=True` separately was equivalent for JSON and checked writer arguments. The tested lax string types additionally accepted Python bytes, which JSON cannot produce. Removing the digest pattern itself failed the suite. |

## Specification judgments and verification

- 07 §3 supports sharing unsuccessful records. Import eligibility is a separate flag. Publishing a valid ineligible record is defensible only when the content is shareable and passes all checks. B1 prevents acceptance.
- Reusing development scope names for WQ is acceptable as a stage filter. A WQ record imported through the Zone C fixture with the WQ namespace and classification. This did not establish account, check or reward permissions. 07 §§3 and 6 keep those separate.
- Refusing artifacts with the default commented-out stores is correct. A code digest can be checked for format here because the wire contract supplies no trusted source object to recompute it from. That establishes no source authenticity. Actual artifact bytes still require verification, and differing code versions must inform comparison.
- UD-02 accounting uses the local ledger and local file lock. Peer results returned `independence_restored_by_warnings=false`. Keeping historical UNKNOWN in descendant lineage while separately summing the latest known trial totals is conservative. A later unrelated run can use the resolved current network. M6 identifies where lineage is lost.
- The matcher computes tags, canonical spec identity and in-memory SQLite FTS5 terms and returns advisory labels. I found no central evaluation service, skipped tests, relaxed numerical tolerance, fabricated production results or swallowed exceptions in the reviewed changes. The duplicate-member behavior in M1 needs explicit rejection.
- Review criteria used the task and phase, `evaluation/exposure.py`, root 04 §3 and root 07 §§2–4 and 6. No production or owned test file was changed.

| Command or check | Observed result |
| --- | --- |
| `uv run pytest tests/unit/test_collaboration.py -q` | 274 passed in 13.94s, exit 0 |
| `uv run mypy --strict collaboration tests/unit/test_collaboration.py` | Success, no issues found in 11 source files, exit 0 |
| `uv run python tools/dev_gate.py --task T3_06` | `GATE PASSED`, exit 0 |
| `git diff --name-only main...HEAD` at the reviewed SHA | The 11 owned paths and the previous review |
| `git diff --check main...HEAD` | No diagnostics, exit 0. Initial `git status --porcelain` was empty. |
| Read-only external Git status | Clean `crypto_research` at `59e13d6` (main ahead by one) and clean `GenomicWQB` at `2f57dd2` |
| Attestation and `--verify` | Not run because blockers and majors remain. |
