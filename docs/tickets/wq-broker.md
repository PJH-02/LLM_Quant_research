# WQ broker · task_a9f0a648f184

Baseline a416042b has no tracked broker and Test-Path scripts/wq_broker.ps1 returned False.
Implement a user-started Windows PS 5.1 broker in scripts/wq_broker.ps1 and tools/wq_broker.py.
Limit other changes to this ticket, tests/unit/test_wq_broker.py and docs/04_TEAM_COLLABORATION.md.
Follow the Orca single-worker restriction. No live or external checkout access, submission,
installation, edits to existing ACLs or changes to the CLI. No Docker or broad pytest run.

Verify full approved Git object identities for both snapshots before execution, isolate imports
and frozen dependencies, confine untrusted queue data to six typed commands, persist reservations
and IDs before launch, and expose only safe output. Exercise rejection, budgets, interruption,
snapshot integrity, fake CLI and private login handling in temporary directories. Document manual
elevated acceptance. Run with PYTHONUTF8=1, OMP_NUM_THREADS=2, POLARS_MAX_THREADS=4.

```powershell
uv run --frozen pytest -q tests/unit/test_wq_broker.py
uv run --frozen ruff check
uv run --frozen ruff format --check
uv run --frozen mypy src tools
uv run --frozen python -c "from pathlib import Path; from tools.dev_gate import scan_forbidden_ast; errors=scan_forbidden_ast(Path.cwd()); print(errors); raise SystemExit(bool(errors))"
$tokens=$null; $errors=$null
[void][System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path scripts/wq_broker.ps1).Path,[ref]$tokens,[ref]$errors)
if ($errors) { throw $errors }
git diff --check
```

## Review record

Confirmed missing on the clean baseline. Orca assigned direct single-worker
implementation. No additional worker or provider was used.

* scripts/wq_broker.ps1:1 starts only in an elevated x64 console. Lines 34–94
  cover trusted inputs and new ACLs. tools/wq_broker.py:44 verifies the Git
  object stream, :145 prepares dependencies and redirects the default module
  root, :208 reads by handle, :270 validates the six commands, :422 filters
  output, :503 reserves IDs and limits, :540 serializes requests, :603 handles
  private login, and :631 contains children. Manual steps are in
  docs/04_TEAM_COLLABORATION.md:172.
* PASS for the scoped checks. tests/unit/test_wq_broker.py:39–282 had 38
  passes and one skip (no Windows file symlink creation privilege). The
  junction and hardlink checks passed. PowerShell 5.1.26100.10248 parsed the
  BOM script. The four directory security descriptors parsed in memory.
  Ruff check and format (236 files), mypy (137 files), forbidden AST scan
  and an offline uv sync dry run passed. No new diff diagnostics.
* BLOCKED for operational approval pending independent cross-family review
  and the manual procedure, including a real file symlink test. No elevation,
  real external snapshot, protected data, live account, Persona or real
  dependency download was tested. Run the repository gate without the Docker
  exclusion later on a suitable host, including Tier A sandbox and canary
  tests. The dispatch permitted only this pytest file.

### Trust boundaries and residual risks

The operator must already have a trustworthy Windows session, private console,
administrator-owned bootstrap, system Python 3.12 and uv. This machine's
discovered user-profile tools are unsuitable. The script cannot authenticate
itself or protect startup before it runs. ACL checks do not audit every DLL,
registry setting, handle, tool dependency, descendant ACL or Zone C file. A
compromised administrator, system, approved commit, lockfile, wheel or existing
session store is outside this boundary. Git runs only in unprivileged export.
The independent full hashes matter, especially for the short external pin.
Only runtime project inputs and top-level server Python files are exported.
The snapshot policy root is rewritten locally. Confirm the pinned modules
need no other resources. A missing binary wheel or job assignment fails closed.

Any process running as this user can consume the granted allowance, request
login, read public results, race or flood the inbox, or stop the broker. The
queue does not authenticate writers or cap non-simulation calls, disk usage
or trusted CLI output size. Only the reviewed CLI's typed output fields are
published. Free text, detailed diagnostics and unknown fields are omitted.
This assumes the approved CLI puts no secrets into public IDs or measurements.
Login stderr goes to the private console. Keep screen recording and transcripts
off. Challenge resumption depends on the pinned client's pending state.

Limits count requested work at admission, rely on the trusted CLI's simulation
bound and local clock, and exclude other clients. Stop, expiry or window close
can terminate an in-flight CLI before final ledger writes or outbox publication.
An accepted remote simulation may survive. No refund, cancellation or automatic
retry is attempted. Reconcile before retrying. Preserve state across upgrades.
Old snapshots, request files and seed files require operator retention decisions.

Suggested docs/03 wording for the coordinator:

> WQ 브로커는 오프라인 단위 검증을 마쳤다. 교차 계열 리뷰와
> docs/04의 관리자 창 검증(독립 해시, NTFS 권한, 고정 모듈, 얼굴 인증,
> 중단 및 원장 대조) 전까지 실운영을 보류한다. 제출은 계속 수동이다.
