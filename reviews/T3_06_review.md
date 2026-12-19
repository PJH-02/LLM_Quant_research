# T3_06 correctness review — attempt 1

Verdict **FAIL**

- blocker_count = 2
- major_count = 11
- minor_count = 0

Reviewed `e039037` against `main`. The implementer is Anthropic / claude-opus-5-5. The reviewer is OpenAI / gpt-6.3-astra. No attestation issued.

## Findings

Reproductions below use the synthetic `_record_data()` fixture and temporary `Env` in `tests/unit/test_collaboration.py:82,193`. Unless specified, changed inputs were wrapped with `_envelope_bytes` and placed at the matching OWN path. No actual credentials or market data were used.

### BLOCKER B1 — Restricted content reaches the exchange

`collaboration/export/exporter.py:31-46,64-69,108-124`, `collaboration/ingest/importer.py:159-161`

Setting `evaluation.stage=4`, `scope="ZONE_B"`, `metrics_ref="unreleased/result.json"` and `sharing.eligible_for_peer_import=false` wrote the evaluation to Git's exchange directory. Separate nested `statistical_limitations` entries containing `access_token=<redacted>`, `api key: <redacted>`, `contact=person@example.invalid`, `data%2Fsealed%2Fresult.json` or `Ｐassword=<redacted>` each produced a file. Recursion works, but the scanner only normalizes slashes and checks a limited list of strings. The import eligibility check happens after publication.

Require an explicit shareable scope and approved release for evaluation content. Reject private or unreleased results before creating files. Normalize Unicode and encoded path representations, check credential and personal-data fields, and apply the same rules before import. Test each case with an untouched exchange or a reasoned quarantine as appropriate.

### BLOCKER B2 — Namespace isolation ends at the exchange root

`collaboration/export/exporter.py:96-104,113-124`, `collaboration/schema/export_models.py:317-331`

In a temporary pair of distinct registered roots, a Windows junction at `own/export/node_b` pointed to `wq/export/node_b`. Exporting the default OWN record succeeded. The resolved file was physically inside WQ. Root equality alone cannot protect the destination.

Validate resolved, disjoint repository roots and enforce containment of the actual destination and predecessor under the expected researcher directory. Reject redirects through junctions or symlinks on the write path, including challenge writes. Add a Windows regression that checks no file appears in either destination.

### MAJOR M1 — Challenge writes and reveals lack identity checks

`collaboration/export/commit_reveal.py:23-31,53-75,99-109`

In the default unsigned solo environment, `commit_challenge_hashes("peer_ext", "challenge", [card_commit_hash(card)], exchange_root=env.own)` wrote a file. Changing the stored researcher to `node_b`, challenge to `elsewhere` and timestamp to `invalid` still yielded `(True, 1.0)` for the original card.

Apply the effective ACL and registered-root checks to challenge exchange. Validate the stored identity against the path, require a valid UTC time and a unique hash set, and bind the identity and challenge to the commitment. Keep the public call compatible.

### MAJOR M2 — Malformed envelopes can escape quarantine or be applied

`collaboration/ingest/importer.py:144-165`

A record containing a JSON-escaped lone surrogate `\ud800` raised `UnicodeEncodeError` during canonicalization. A record containing `NaN` raised `ValueError`. Both source files remained in place with no reason sidecar. Repeating the eligibility member as `false` then `true` in the otherwise valid envelope was accepted as `IMPORTED` with one exposure row.

Reject duplicate object members and nonfinite values during parsing. Route invalid Unicode, nesting and canonicalization failures through specific rejection reasons. Verify that quarantine preserves the bytes, produces a sidecar and appends no exposure.

### MAJOR M3 — Validation admits contradictory evaluation records

`collaboration/schema/export_models.py:155-159,224,248,254,283-290`, `collaboration/ingest/importer.py:163`

The following separate inputs were imported successfully.

- The evidence period ran from `2023-03-01T16:00:00Z` back to `2023-03-01T09:00:00Z`. Comparing dates loses the time.
- A record omitted `schema_version` and supplied the string `"yes"` for import eligibility.
- A completed evaluation with count 1 claimed `NOT_EVALUATED`. Another claimed `INDEPENDENT_OOS` with `window_exposed_before_evaluation=true` and merely received a warning.

Require explicit wire schema and strict booleans. Compare complete UTC bounds with inclusive date-only ends. Reject inconsistent evaluation counts, classes and independence claims before writing or importing. Warnings cannot validate an already-exposed independent claim.

### MAJOR M4 — Eligibility hides a rewritten version

`collaboration/ingest/importer.py:116-136`

Import a valid v1, then change only `eligible_for_peer_import` to false and rebuild the envelope at the same path. The result was `NOT_ELIGIBLE` with the replacement still present and one existing exposure. The conflict check was never reached.

Check an existing key's digest under the local lock before the eligibility return. Quarantine any changed digest as `VERSION_CONFLICT`. Preserve the no-write, leave-in-place behavior for a first valid ineligible record.

### MAJOR M5 — Exposure resolution can succeed against the wrong ledger or fail after insertion

`collaboration/ingest/importer.py:76-79,97-102,137-138,333-352`

Passing the ledger from one Zone A fixture and the graph from another yielded `IMPORTED` with empty `inherited_exposure_ids` and `exposure_warnings`. In a separate test, one local exposure with `payload_json.artifact_refs=123` caused `PolicyViolationError` during graph traversal. The row count had already increased from one to two.

Require the graph to use the same local database and zone. Resolve and validate the proposed lineage against a consistent snapshot before committing, or make graph verification and insertion atomic. Reject a successful result missing the new exposure ID. Test that graph failures leave the ledger unchanged.

### MAJOR M6 — Superseding a record drops its exposure lineage

`collaboration/ingest/importer.py:283-303,345-361`

Import evaluated run `v` v1, then an unevaluated v2 superseding v1. The v2 result inherited only its own ID and had no warnings. An unevaluated child referencing v2 inherited the child and v2 IDs, with only `OVERLAPPING_MARKET_SAMPLE`. The v1 exposure and `SHARED_EVALUATION_EXPOSURE` disappeared from this lineage.

Include the superseded exposure in the parent union. Keep unresolved predecessors conservative for out-of-order imports. Propagate applicable inherited warnings to peer results and test a descendant through both import orders.

### MAJOR M7 — Known local counts override explicit network uncertainty

`collaboration/ingest/importer.py:242-276,286-295,311-322,353-364`

A record declaring `UNKNOWN_NETWORK_TRIAL_COUNT` with 30 known trials returned `network_trial_count=30` and `has_unknown_peers=false`. The next 30-trial run reported 60 without the warning. A child explicitly referencing an UNKNOWN v1 after a numeric v2 likewise returned 60 while its graph still reported unknown network trials.

Keep the known sum separate from network completeness. Store and propagate declared and referenced uncertainty, including unresolved dependencies of a referenced older version. Return `UNKNOWN` and the flag and warning consistently until the uncertainty is resolved.

### MAJOR M8 — A fixed query limit silently truncates accounting and duplicate detection

`collaboration/ingest/importer.py:37,124-137,209-210`

The importer reads one page of 100,000 exposures for all checks. In a scratch copy changing only that limit to one, three distinct 30-trial imports returned 30, 60 and 60. Retrying the third raised `AppendOnlyViolationError`. The expected total was 90 and the retry should have been ignored.

Look up the exact exposure ID separately. Page through all relevant records or aggregate over the complete local ledger for overlap, versions and totals. Add a boundary test covering both an exact retry and a changed digest beyond the first page.

### MAJOR M9 — Record integrity does not establish artifact validity

`collaboration/schema/export_models.py:179-187,239-243,277-308`, `collaboration/export/exporter.py:108-124`, `collaboration/ingest/importer.py:156-176`

A record with `provenance.code_hash="invalid"`, provenance manifest `other` differing from accounting, and a missing artifact claiming one byte was exported and then imported. The envelope only validates the supplied metadata. Canonical 07 §3 requires verification of actual references, sizes, hashes and permissions.

Validate the code digest and manifest consistency, then verify referenced objects against trusted local file or manifest evidence and permissions before accepting them. Fail closed when evidence is unavailable and distinguish mismatch reasons in tests.

### MAJOR M10 — Incompatible results lack the required comparison flag

`collaboration/ingest/importer.py:311-332,354-365`

Import two runs for the same hypothesis, changing both manifest fields to `another` and the evaluation policy to `v2` on the second. Both were imported, and neither result supplied `comparable`. The stored peer metadata also omits the evaluation policy version needed to check it later.

Preserve the comparison inputs. Mark differing data or versions `comparable=false` per 07 §3 and handle absent comparison evidence conservatively. Keep exposure accounting independent of comparability.

### MAJOR M11 — Three isolated validation removals survived the suite

`tests/unit/test_collaboration.py:282-284,315-365,717-721`, `collaboration/schema/export_models.py:257,318`, `collaboration/ingest/importer.py:72`

Each experiment ran the full collaboration test module in a temporary copy with one guard removed. These three each returned **105 passed, exit 0**.

| Removed guard | Missing regression input |
| --- | --- |
| WQ side of the absolute-path check | Absolute OWN directory and relative WQ directory |
| Rejection of quarantine as an ancestor of an exchange | Use the parent of both exchange directories as quarantine |
| Version lower bound `ge=1` | Version 0 with `supersedes="OWN_DEV:node_b:run_001:v-1"` so the separate predecessor check cannot mask the removal |

Add named negative cases for each. Confirm each removal fails its intended case. The other two isolated removals produced **1 failed, 104 passed, exit 1** each. Removing the importer ACL check failed `test_solo_pilot_allows_node_a_node_b_but_blocks_unapproved_external_peer`. Removing the zone check failed `test_import_requires_ledger_zone_of_active_namespace`. These were five spot checks of the reported 85, not a rerun of all 85.

## Scope and verification

- `git diff --name-only main...HEAD` at `e039037` listed the 11 owned files. Baseline `git status --porcelain` was empty and `git diff --check main...HEAD` exited 0 with no diagnostics.
- `uv run pytest tests/unit/test_collaboration.py -q` reported 105 passed in 29.03s, exit 0.
- `uv run mypy --strict collaboration tests/unit/test_collaboration.py` reported no issues in 11 source files, exit 0.
- `uv run python tools/dev_gate.py --task T3_06` reported `GATE PASSED`, exit 0.
- Read-only Git status showed clean working trees for `crypto_research` at `59e13d6` (main ahead of origin by one) and `GenomicWQB` at `2f57dd2`.
- The specified signatures and 18 accounting fields are present. Evaluation uses a local ledger and local file lock. The five warning codes and explicit false independence flag are present. The matcher uses in-memory FTS5 and returns advisory labels without writing evaluation state. I found no centralized reservation service, silent exception suppression or skipped tests in the reviewed changes.
- The envelope digest, namespace-qualified peer keys and optional matcher threshold of 0.5 are compatible extensions. The eligibility result is appropriate for a first valid ineligible record subject to M4. Publication still requires the separate controls in B1.
- A path filter accidentally returned archived sections alongside the requested current 04 and 07 sections. I excluded those copies from the review criteria. No implementation file was edited.
