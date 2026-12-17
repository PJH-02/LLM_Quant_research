---
task_id: T0_03
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 5
major_count: 2
---

## Findings

Attempt 1 at `1296868116f5ede1f1b4cfaae787f1eaccc6e14c` requires changes. All reproductions used disposable local databases. Direct SQL used a separate Python SQLite 3.43.1 connection with its default `recursive_triggers=0`. No schema changes or disabled integrity checks were needed. Fixture names below refer to `tests/unit/test_ledger.py`.

### BLOCKER 1 — A hidden rowid collision replaces an event

`registry/migrations/001_init.sql:42–65,554–563` defines a text primary key and checks only the three declared unique keys on insert. A new row can conflict solely on the independent SQLite rowid. The ledger connection's recursive trigger setting does not cover direct clients.

After `append_event(_event(1))` in a fresh ledger, this statement succeeded.

```sql
INSERT OR REPLACE INTO events (
    rowid, event_id, seq_id, idempotency_key, zone, event_type,
    event_timestamp_utc, actor, node_id, campaign_id, silo, spec_hash,
    policy_version, visibility, attempt, schema_version, payload_json,
    event_json, created_at_utc
)
SELECT rowid, 'evt-2', 2, 'idem-2', zone, event_type,
       event_timestamp_utc, actor, node_id, campaign_id, silo, spec_hash,
       policy_version, visibility, attempt, schema_version, payload_json,
       event_json, created_at_utc
FROM events;
```

The sole `(rowid, event_id, seq_id, idempotency_key)` changed from `(1, 'evt-1', 1, 'idem-1')` to `(1, 'evt-2', 2, 'idem-2')`. Integrity check returned `ok`. Eliminate the independent rowid, for example with `WITHOUT ROWID` while preserving the text PK, and test collisions on rowid aliases with fresh declared keys. The existing test at lines 231–233 repeats all declared keys.

### BLOCKER 2 — An initialized handle reads and writes another zone's database

`registry/ledger.py:261–284,301–358,457–485` checks identity only during initialization, after the migration commits. Each operation reopens the path and trusts a cached column map. In one temporary directory, initialize A at `local.sqlite` and B at `other.sqlite`, then run the following with both connections closed between calls.

```python
b.append_event(_event(5))
b.db_path.replace(a.db_path)
a.query_events()            # returned evt-5 from ZONE_B
a.append_event(_event(6))   # returned evt-6
```

The database identity was `ZONE_B` with rows `(ZONE_B, evt-5)` and `(ZONE_A, evt-6)`. Even after `a.initialize()` raised `ZoneAccessDeniedError`, `a.query_events()` returned both rows. Independently, an unmodified A ledger accepted `mandates(mandate_id='m', campaign_id='c', zone='ZONE_B')` and `prompt_jobs(job_id='j', zone='ZONE_C')` through `insert_record`.

Check existing identity before migrating, clear stale initialization state on failure, and check identity in the same read snapshot or write transaction as each operation. Enforce agreement of explicit row zones with the ledger identity. Test both file replacement and ordinary mismatched inserts.

### BLOCKER 3 — WQ checks accept missing consultant authority and missing check names

`registry/migrations/001_init.sql:470–500,636–647` and `registry/ledger.py:441–485` allow records rejected by `core/schemas.py:452–499`. These three calls all succeeded.

```python
w = dict(alpha_id="x", account="pool-1", source="OFFICIAL",
         checks_json={"A": "PASS"}, required_checks_json=["A"], checked_at_utc=TS)
ledger.insert_record("wq_checks", dict(w, status="SUBMISSION_CHECKED"))
ledger.insert_record("wq_checks", dict(w, status="SUBMITTABLE"))
ledger.insert_record("wq_checks", dict(w, status="SUBMITTABLE",
                     account_role="research_consultant", required_checks_json=[None]))
```

The first two stored SQL NULL as the role. SQLite accepts a NULL CHECK result. The third stored `[null]` because NULL fails to match the guard's `NOT IN` predicate. Require a non-null consultant role for both official stages and valid nonblank text names for every required and recorded check. Test missing and null roles, null elements and blank names through both entry points.

### BLOCKER 4 — Verdict evidence constraints accept malformed proof

`registry/migrations/001_init.sql:265–283` searches serialized JSON for a substring and accepts any non-null CI value. Through `insert_record("verdicts", ...)` with distinct IDs and `execution_status="VALID"`, all three cases persisted.

| Evidence status | Additional input | Result |
|---|---|---|
| INCONCLUSIVE | `decision="REJECT", failure_tags_json=[{"INSUFFICIENT_EVIDENCE": False}]` | Object key counted as a tag |
| REFUTED_IN_SCOPE | `refutation_ci_upper="unknown"` | Text counted as a numeric bound |
| REFUTED_IN_SCOPE | `refutation_evidence_ref="\t"` | Whitespace counted as evidence |

Match exact top-level text tags via JSON iteration. Require a finite numeric bound or a genuinely nonblank reference, consistent with `core/schemas.py:273–311`. Add negative tests for these inputs.

### BLOCKER 5 — Card identity changes can erase refinement history and invalidate retries

`registry/migrations/001_init.sql:161–193,699–711` uses `UPDATE OF seq_id`, which misses an update spelled `rowid`. Insert versions 1 and 2 of card `c` under root `r`, campaign `p`, state `PROPOSED`, spec hash `s`, with idempotency keys `"1"` and `"2"`. Execute on a plain connection in autocommit mode.

```sql
UPDATE OR REPLACE cards SET rowid=2 WHERE seq_id=1;
```

The only surviving `(seq_id, version)` was `(2, 1)`. `get_card_refinement_count("r", "p")` fell from 1 to 0. Retrying version 2 returned seq_id 2, now version 1. Compare OLD and NEW identity values on every update, including rowid aliases. Retain allowed lifecycle transitions and verify both the count and the original idempotent row after rejected mutations.

### MAJOR 1 — Explicit strict type check fails

`tests/unit/test_ledger.py:649–659` infers an incompatible type for heterogeneous overrides at the dictionary unpack. Annotate the collection as `list[dict[str, Any]]` or another appropriate mapping type. Both the requested command and a fresh `--no-incremental` run failed with the same diagnostic below.

### MAJOR 2 — UNC and device paths reach filesystem resolution before refusal

`registry/ledger.py:177–195,244–247` calls `raw.resolve(strict=False)` before the lexical UNC/device check. On Windows this can attempt remote filesystem access or stall before the policy exception. The rejection tests check only the eventual exception. Reject obvious UNC, device and sync paths before resolution, then retain checks on the resolved target and volume. Verify that a rejected UNC input never reaches resolution. This is a source-order finding. No network tracing or live mapped-share test was performed.

## Verification Summary

PowerShell 5.1, `PYTHONUTF8=1`, `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`. Baseline `git status --short --branch` printed only `## PJH/t0-03-ledger`. `git rev-parse HEAD` matched the audit checklist SHA above. `git diff --check main...HEAD` returned 0 without diagnostics. `git diff --name-only main...HEAD` returned only these four additions.

```text
core/file_lock.py
registry/ledger.py
registry/migrations/001_init.sql
tests/unit/test_ledger.py
```

`uv run pytest tests/unit/test_ledger.py -q` exited 0.

```text
.........................................................                [100%]
57 passed in 10.74s
```

`uv run mypy --strict core/file_lock.py registry/ledger.py tests/unit/test_ledger.py` exited 1.

```text
tests\unit\test_ledger.py:659: error: Unpacked dict entry 1 has incompatible type "object"; expected "SupportsKeysAndGetItem[str, Any]"  [dict-item]
Found 1 error in 1 file (checked 3 source files)
```

`uv run python tools/dev_gate.py --task T0_03` exited 0.

```text
[ OK ] 1. validate_dag
[ OK ] 2. owned_paths boundary
[ OK ] 3a. ruff check
[ OK ] 3b. ruff format --check
[ OK ] 4. mypy
[ OK ] 5. forbidden path/import AST audit
[ OK ] 6. external repos clean
[ OK ] 7. acceptance / invariant tests
GATE PASSED
```

Additional observations from the source, tests and independent temporary-database probes follow.

- All 25 domain tables, three bookkeeping tables and the grouped view were present. Reinitialization left one migration row at version 1. The budget table matched the supplied 19 names in order and the fixture's types, defaults, nullability and key flags. Both named budget triggers raise `append_only_table_mutation_forbidden`.
- With one row per table, direct UPDATE, DELETE, same-key INSERT OR REPLACE and ON CONFLICT DO UPDATE each raised the expected message on 12/12 protected tables and 3/3 bookkeeping tables. The independent rowid case above used fresh declared keys. All four prohibited card states were rejected.
- Protocol assignment, normal retries, payload conflicts, correction references, manual-only submission history, null versus zero, view grouping and ordinary campaign-scoped refinement tests passed. Table and column allowlists, quoted identifiers and bound values are present. Independent limit checks rejected `True`, 0, -1, 100001, a string and a float.
- Windows tests covered 50 simultaneous writes, thread and process exclusion, reader access during a held sidecar lock and timeout recovery. The lock seeks to byte zero before lock and unlock, with nested cleanup. Windows process handle counts changed by zero over 100 timed-out acquisitions and zero over 100 exceptions inside acquired locks. POSIX locking was reviewed statically.
- Mixed-case and separator variants of OneDrive, Dropbox, Google Drive and GDrive were refused, as was a mixed-case Zone C path for A. The Windows volume check inspects drive type and label. Normal wrong-zone reopening raised the expected exception.

No attestation issued. Re-review is required after fixes.
