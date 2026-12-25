# WQ broker · task_a9f0a648f184

## Review remediation task_b77a1fe0ded0

Baseline 1e6a9e5 had no changes or diff diagnostics. Handle B1, M1–M9 and
m1–m5, m7–m9 in this ticket's existing scope. Keep the six commands, frozen
dependencies, isolated user-started console and no submission. No src edits,
external checkout, elevation, protected state, live access, Docker or software
installation. Use the scoped commands below, fake CLI and temporary paths.
Add static launch-order, pin and access checks, test error filtering, stop,
midnight, throttling and artifact integrity. Parse both scripts in PS 5.1.

## Follow-up task_6b278b986a28

At e78509d the setup script was absent and serve stopped at every date change.
First commit adds scripts/wq_broker_setup.ps1 and non-elevated staging, replacing
manual copying with one confirmation and verification before activation.
Second commit permits 12-hour default sessions up to seven days, caps admission
using the verified account policy and resets reservations by UTC date. Keep the
existing file scope plus the new script. Run the commands below and parse both
scripts. No elevation, live services, real protected files or external checkouts.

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

## Setup and update acceptance (task_6b278b986a28)

**Trust the checkout setup script before launching it elevated.** The script
cannot authenticate itself. Check the printed command, its script and both
full Git IDs against a trusted review. An independently checked copy on
protected media is safer if the checkout can change between review and launch.
The subject and date identify the commit, not its trustworthiness. Use a
private, clean, 64-bit Windows PowerShell 5.1 console without transcription.
The user's Windows session, OS, system Python tree and DLLs, approved code,
dependencies, Zone C and existing broker state must be trusted.

1. Run the non-admin stage command from docs/04. It exports HEAD and the
   pinned external server Python files and downloads the [uv 0.11.2 Windows
   x64 wheel](https://pypi.org/project/uv/0.11.2/#files). Verify SHA-256
   `d4dbcecf6daca8605f46fba232f49e9b49d06ebe3b9cba5e59e608c5be03890e`.
   The installer only prints instructions for the [official x64 Python installer](https://www.python.org/downloads/release/python-31210/)
   when missing. Verify the PSF signature, [all-user options](https://docs.python.org/3.12/using/windows.html)
   and local patch policy. Confirm no software is installed automatically.
2. Compare displayed subjects, dates and full IDs. Cancel and verify no
   new files. Change a staged object, module or wheel in a disposable copy
   and expect rejection before activation. A project commit changing
   tools/wq_broker.py must update the setup script's brokerSha256 to the raw
   LF Git blob's SHA-256 in the same commit. The unit test enforces this.
3. Confirm Administrators ownership and no standard-user writes to the
   bootstrap, Python tree, state, session root, snapshot, venv or outbox.
   Check both NTFS effective rights and ordinary access. Standard user
   access should allow inbox files and outbox reads only. Try the setup
   again during a run and expect a lock error. After stopping, repeat setup
   and check previous usage, IDs and old run folders. Existing ACLs must
   remain unchanged. Activation replaces files individually with the receipt
   last. Retry setup after interruption. Failed staging folders, temporary
   exports and previous snapshots may remain for manual cleanup.
4. Start with zero limits. Rename a complete UTF-8 (no BOM) temporary
   inbox file to test-1.json containing
   `{"id":"test-1","command":"status","args":{}}`. Check outbox privacy,
   link rejection including file symlinks, duplicate IDs after restart,
   interrupted work and no orphan after stop, expiry or console close.
   Ensure both explicit and default GenomicWQB roots use the protected
   snapshot. Test live login only under separate approval. Confirm that
   Persona links never enter outbox and a new login ID resumes the check.
5. Request schema and limits:
   IDs start with a lowercase ASCII letter or digit, then lowercase letters,
   digits, hyphens or underscores, at most 48 characters. UTF-8 files up to
   64 KiB. Only wq_rc_main. status and login take empty args. check requires
   expression, correlation requires alpha_id and catalog accepts datasets.
   All three accept region, universe and delay. evolve requires catalog
   (Zone C catalogs filename), campaign_id and sims. Optional seed and seeds
   array. Each seed has expression, settings (region, universe, delay) and
   genome (source_atom_ids and economic_idea).

## Follow-up review record

Orca required direct single-worker implementation. No additional provider.
Clean baseline. Two confirmed changes on PJH-02/wq-broker.

1. Setup (90a34e8). The absent script is now scripts/wq_broker_setup.ps1:1.
   Trust and provisioning checks start at :49, commit metadata at :81 and
   confirmation and protected copying at :124. In the final module,
   tools/wq_broker.py:166 exports unprivileged, :205 checks both full IDs,
   :217 verifies uv, :231–257 publishes and rechecks approved artifacts.
   tests/unit/test_wq_broker.py:283 and :295 exercise the verifier pin,
   wheel rejection and preservation of state and runs. The first commit
   passed 40 tests with one skip. docs/04_TEAM_COLLABORATION.md:172 contains
   the short Korean procedure.
2. Duration and budgets. The new test at tests/unit/test_wq_broker.py:320
   failed before the change when the active request crossed UTC midnight.
   tools/wq_broker.py:620–698 now reserves each entire request on its
   admission date, even if it finishes tomorrow. The next request uses
   the new UTC day without changing earlier records. At :753–806 the
   verified account quota caps both limits. Default duration is 12 hours,
   maximum 168 hours or an explicit UTC deadline within seven days.
   The command argument table is at :35. No parallel or recovery commands.
   Tests at :361 and :373 cover deadlines and caps including zero quota.

PASS for scoped checks. 44 passed, one skipped for Windows file symlink
privilege. Real hardlink and junction tests passed. Ruff check and format
(236 files), mypy (137 files), forbidden AST and diff checks passed. Both
BOM scripts parsed on Windows PowerShell 5.1.26100.10248. The isolated
commit-display function printed a real project subject/date and refused
a different ID. The published uv wheel digest and archive entry were checked
without executing the binary.

BLOCKED for live acceptance. No elevation, protected data, real external
repository, actual update, live services, Docker or full repository gate.
Complete the checklist above, cross-family review and later repository gate
including Docker Tier A sandbox and canary tests. The setup script is
trusted directly from the writable checkout. Untrusted staging paths can
change and disrupt copying. Integrity depends on the independently trusted
script and verifier pin, approved full IDs and official wheel hash.
Preexisting machine/tool trust and residual risks below still apply.

Suggested docs/03 wording for the coordinator:

> WQ 브로커는 관리자 설치와 최대 7일 실행을 지원한다. 설치 스크립트의
> 출처, 관리자 권한 및 실제 업데이트는 별도 검증이 필요하다. 교차 계열
> 리뷰와 수동 점검이 끝날 때까지 실운영은 보류한다. 제출은 계속 수동이다.

## Original review record (e78509d, before guided setup)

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
