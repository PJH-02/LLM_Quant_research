---
task_id: T0_03
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: FAIL
blocker_count: 3
major_count: 2
---

## Findings

Attempt 2 at `2dc1cb04e1f55d0110ee35a8b5cd631609676ede` fixes the original reproductions. Three further direct SQL writes violated the underlying invariants on fresh local ledgers. The probes used Python SQLite 3.43.1 with `isolation_level=None` and default `recursive_triggers=0`. They required no schema changes or disabled checks. No attestation issued.

### BLOCKER 1 — A mandate can be reassigned to another zone

`registry/migrations/001_init.sql:76–87,755–758` checks the zone on INSERT alone. With a fresh Zone A ledger `a`, the following succeeds.

```python
a.insert_record("mandates", {"mandate_id": "m", "campaign_id": "c"})
with closing(sqlite3.connect(a.db_path, isolation_level=None)) as conn:
    conn.execute("UPDATE mandates SET zone='ZONE_B' WHERE mandate_id='m'")
print(a.query_events(table="mandates")[0]["zone"])
```

The zone changed from `ZONE_A` to `ZONE_B`. The reader correctly verifies the database identity, then returns the foreign-zone row. Apply the same non-null zone constraint on UPDATE, including conflict updates, and verify the original row remains unchanged. Preserve the existing nullable mandate behavior.

### BLOCKER 2 — An unrecognized WQ result can be stored as SUBMITTABLE

`registry/migrations/001_init.sql:653–680` compares decoded JSON keys and values. On this SQLite build `json_each` truncates them at an escaped NUL. Run the following as SQL with the literal six-character escape `\u0000` in the JSON.

```sql
INSERT INTO wq_checks (
    alpha_id, account, account_role, source, status, checks_json,
    required_checks_json, checked_at_utc, created_at_utc
) VALUES (
    'x', 'consultant-1', 'research_consultant', 'OFFICIAL', 'SUBMITTABLE',
    '{"A":"PASS\u0000ERROR"}', '["A"]',
    '2026-01-02T03:04:05Z', '2026-01-02T03:04:05Z'
);
SELECT status, checks_json, j.value FROM wq_checks, json_each(checks_json) AS j;
```

```text
SUBMITTABLE | {"A":"PASS\u0000ERROR"} | PASS
```

Two more inserts succeeded with `{"A":"PASS"}` against `["A\u0000B"]` and `{"A\u0000B":"PASS"}` against `["A"]`. The required and recorded names differ. The Python API rejected all three cases. Reject embedded NUL escapes in both JSON fields before relying on JSON1 comparisons. Test result, key and required-name mismatches on a fresh connection, together with a valid all-PASS control.

### BLOCKER 3 — A nonmatching verdict tag satisfies the exact evidence rule

`registry/migrations/001_init.sql:735–749` has the same decoding issue in a separate UD-01 constraint. This statement persisted one row.

```sql
INSERT INTO verdicts (
    verdict_id, execution_status, evidence_status, decision,
    failure_tags_json, created_at_utc
) VALUES (
    'v', 'VALID', 'INCONCLUSIVE', 'REJECT',
    '["INSUFFICIENT_EVIDENCE\u0000OTHER"]', '2026-01-02T03:04:05Z'
);
SELECT failure_tags_json, j.value FROM verdicts, json_each(failure_tags_json) AS j;
```

```text
["INSUFFICIENT_EVIDENCE\u0000OTHER"] | INSUFFICIENT_EVIDENCE
```

The only array element differs from both allowed reasons. `insert_record` rejected the equivalent list. Guard `failure_tags_json` against truncation and test both recognized tags with suffixes after escaped NUL. SQLite `integrity_check` returned `ok` with both malformed WQ and verdict rows present.

### MAJOR 1 — A failed identity check during ordinary I/O leaves the handle initialized

`registry/ledger.py:379–412,440` clears the column cache only when `initialize()` starts. `tests/unit/test_ledger.py:1058–1081` tests the uninitialized state only after a second initialization attempt. Using initialized A and B ledgers at neutral local paths, each containing one event, I ran these steps between closed connections.

```python
a.db_path.replace(backup)
b.db_path.replace(a.db_path)
a.query_events()  # caught ZoneAccessDeniedError
a.db_path.replace(b.db_path)
backup.replace(a.db_path)
len(a.query_events())  # 1, without another initialize()
```

No foreign rows were exposed by this swap. The requested invalidation on detection is missing. Clear cached initialization state on read or write identity failure and require explicit reinitialization even after restoration. Use separate initialized handles for each replacement test so each transaction check is exercised.

### MAJOR 2 — SUBMISSION_CHECKED rejects a valid intermediate snapshot

`registry/ledger.py:301,311–315` and `registry/migrations/001_init.sql:508–515` impose a nonempty required list on both official statuses. `tests/unit/test_ledger.py:665,706` enshrines this restriction. I compared the model imported by the ledger with both persistence paths using the same fields.

```python
w = dict(alpha_id="x", account="consultant-1", account_role="research_consultant",
         source="OFFICIAL", status="SUBMISSION_CHECKED")
WQCheckSnapshot.model_validate(dict(w, checks={"A": "PASS"}, required_checks=[],
                                    checked_at="2026-01-02T03:04:05Z"))
a.insert_record("wq_checks", dict(w, checks_json={"A": "PASS"}, required_checks_json=[],
                                  checked_at_utc="2026-01-02T03:04:05Z"))
```

The model accepted `[]`. The API raised `ValueError: SUBMISSION_CHECKED requires a non-empty required_checks list` and direct SQL raised `IntegrityError`. The model itself rejects `[]` for `SUBMITTABLE`. Keep the nonempty requirement for that final status and maintain official source, consultant role and name validation for both. This permits recording the intermediate result without authorizing submission.

## Verification Summary

PowerShell 5.1 with `PYTHONUTF8=1`, `POLARS_MAX_THREADS=4` and `OMP_NUM_THREADS=2`. Before editing, `git status --short --branch` printed only `## PJH/t0-03-ledger`. HEAD matched the assigned SHA. `git diff --check main...HEAD` exited 0 without diagnostics. `git diff --name-status main...HEAD` showed only the following additions.

```text
A	core/file_lock.py
A	registry/ledger.py
A	registry/migrations/001_init.sql
A	reviews/T0_03_review.md
A	tests/unit/test_ledger.py
```

`uv run pytest tests/unit/test_ledger.py -q` exited 0.

```text
........................................................................ [ 48%]
........................................................................ [ 96%]
......                                                                   [100%]
150 passed in 28.25s
```

`uv run mypy --strict core/file_lock.py registry/ledger.py tests/unit/test_ledger.py` exited 0.

```text
Success: no issues found in 3 source files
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

### Disposition of the seven prior findings

- **Prior blocker 1**. `pragma_table_list` confirmed `events.wr=1`. Independent fresh-key collisions using `rowid`, `_rowid_` and `oid` failed in 48/48 cases across 12 protected tables, three bookkeeping tables and cards. All before/after rows matched.
- **Prior blocker 2**. SQL traces showed the existing identity read before the WAL pragma, first binding inside the migration transaction, and verification after BEGIN and before data access for both reads and writes. After swapping in B, query, refinement count, event append, record insert and manual history append all raised `ZoneAccessDeniedError`. The file bytes were unchanged. Failed reinitialization disabled subsequent reads. Explicit foreign zones on mandate and prompt-job inserts were refused. See blocker 1 and major 1 for remaining gaps.
- **Prior blocker 3**. Missing or NULL consultant authority and malformed names are rejected. Both paths rejected NULL roles, pool roles, blank names and null or numeric required names for both official statuses. Valid official controls passed. See blocker 2 and major 2.
- **Prior blocker 4**. Object, nested and substring impostors fail. The SQL and API probes rejected text `unknown`, infinity and whitespace-only proof without a CI. Zero and a genuine reference each worked. Both paths accepted a tab reference alongside a valid zero CI, consistent with the model's alternative proof rule. See blocker 3.
- **Prior blocker 5**. All 11 attempted identity edits failed, including three rowid spellings, six named identity fields, `is_refinement` and `created_at_utc`. Lifecycle advancement yielded `(1, 1, TRIAGED)` and `(2, 2, PROPOSED)`. Refinement count stayed 1 and the version 2 retry returned 2.
- **Prior major 1**. Strict mypy passed on all three files.
- **Prior major 2**. Lexical checks precede resolution at `registry/ledger.py:339–342`. Seven tests with a failing resolution sentinel passed, covering UNC, both device prefixes, sync and wrong-zone inputs. No live share was accessed for these probes.

The 19 budget columns matched the fixture in order, type, nullability, default and key flags. The Git blob segment from `CREATE TABLE IF NOT EXISTS budget_reservations` through the final `END;` of `trg_budget_reservations_no_delete`, including `trg_budget_reservations_no_update`, was byte-identical to attempt 1 at `1296868116f5ede1f1b4cfaae787f1eaccc6e14c`. SHA-256 was `2344b8260274c6a019767d65d23405ba6a9672480980d4b1047273d911c9535f`.
