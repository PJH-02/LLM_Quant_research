# WQ broker · task_a9f0a648f184

Current state after the review of 1e6a9e5 (FAIL: 1 BLOCKER, 9 MAJOR). User steps are in
docs/04 section 6. Older records are at the end and no longer describe the code.

## Request format

One UTF-8 file without BOM, at most 64 KiB, in `C:\Program Files\WQBroker\inbox`, named
`<id>.json`. Write it under another ending and rename it. An id has 1 to 48 lower-case letters,
digits, `-` or `_`, starts with a letter or digit and is used once.

`{"id": "<id>", "command": "<command>", "args": {...}}`

| command | args (optional ones in brackets) | simulations |
| --- | --- | --- |
| status | none | 0 |
| login | [account] | 0, at most 6 per hour |
| catalog | [datasets, region, universe, delay] | 0 |
| catalog | add_settings_to (nothing else): copy that catalogue with the allowed settings | 0 |
| check | expression, [region, universe, delay, catalog, settings] | 1 |
| correlation | alpha_id, [region, universe, delay] | 0 |
| recover | none: read accepted simulations whose result is missing | 0 |
| evolve | catalog, campaign_id, sims, [seed, seeds, parallel, settings] | at most sims |

`catalog` and `add_settings_to` are file names in Zone C's catalogs folder. `parallel` is 1 to 3.
`settings` is an object with some of these six. The grid has its own arguments, or is the one of
the catalogue.

| setting | JSON value |
| --- | --- |
| decay | whole number, 0 to 512 |
| truncation | number, 0 to 1 |
| neutralization, unitHandling | upper-case name, for example "SECTOR" |
| pasteurization, nanHandling | "ON" or "OFF" |

BRAIN's own list decides after that. It is in the catalogue, so check needs `catalog` for any
setting other than the defaults.

The only account is wq_rc_main. A seed has expression, settings (region, universe, delay, and any
of the six) and genome (source_atom_ids, economic_idea, and settings_reason if one of the six is
set). There is no submission command.

`tools/wq_request.py` writes a request in the right way, waits and prints the answer. Exit code 0
is success, 1 an error in the answer, 2 not sent, 3 no answer in time (default 600 s; ask again
with `--wait <id>`, never send it twice).

## Reply format

`C:\Program Files\WQBroker\outbox\<id>.json` with id, finished_utc, exit_code, error, error_text,
notices and output. `error` is null or one of these codes. `notices` lists codes of the same kind
found inside the output, for example a 429 in one trial of a run that went on.

A login that needs a face check gets two files. `<id>.json` says WAITING_FOR_USER at once and is
never changed. When that login ends, `<id>.final.json` appears with the same fields: error null and
output.status `authenticated`, or a code such as LOGIN_REQUIRED (stopped with `q`), LOGIN_FAILED,
RATE_LIMITED or INTERRUPTED (STOP, Ctrl+C, the end time or a closed window; after a closed window
it is written at the next start). No other request gets a final file.

`unread_simulations` is there when a command ended before it read the result of simulations that
BRAIN had accepted, after STOP, Ctrl+C or a lost session. It lists their locations. Send `recover`
(after a login if needed). They are paid for, so do not send the same expressions again.

`check` refuses a region, universe or delay that policies/wq_required_checks.yaml does not list.
With `"collect_evidence": true` it simulates there, only to see the official checks: the result
can never be SUBMITTABLE. On a grid that the policy lists, the argument is refused.

`unknown_simulations` lists simulations whose answer was lost. Each is charged, and BRAIN may or
may not run it. No request sends such an expression again: a `check` or `evolve` leaves it out,
and only the user, who can look in BRAIN, may use the CLI's own `check --repeat-lost`.

| code | meaning |
| --- | --- |
| LOGIN_REQUIRED | send a login request |
| WAITING_FOR_USER | the user must finish the face check in the window; later requests wait, at most 30 minutes; read `<id>.final.json` next |
| FACE_CHECK_TIMEOUT | only in `<id>.final.json`: the face check was not finished within 30 minutes of the link. The login ended and later requests run; those that need a session say LOGIN_REQUIRED. Send a new login when the user is there |
| LOGIN_FAILED | BRAIN refused the login itself, for example wrong credentials; do not repeat it |
| LOGIN_LIMIT | too many logins in the last hour |
| RATE_LIMITED | HTTP 429, try later |
| QUOTA_USED | the CLI's own daily quota is used up, or has less left than the request asks for; error_text says how many are left |
| LIMIT_EXCEEDED | more than the day's allowance, with what the broker already admitted counted |
| ACCESS_DENIED | HTTP 403, a permission or the session |
| BRAIN_UNREACHABLE | timeout or no connection |
| INVALID_REQUEST | error_text says which part; use a new id |
| INTERRUPTED | STOP, Ctrl+C or a closed window; output holds what was saved |
| CLI_FAILED, INVALID_OUTPUT | anything else, see error_text |

`catalog` returns the new catalogue in `output.path`, and `status` lists all of them in
`output.catalogs.finished[].path`. The last part of that path is the `catalog` argument of evolve.

Texts that may hold a link, credential, cookie or token are replaced by a note. Fields that the
broker does not know are left out and named in `omitted`. The full text is in the window only.

## Adding commands or settings

In tools/wq_broker.py: ARGUMENTS or SETTINGS, the check in command(), and FIELDS or DATA for new
output. A unit test compares the table with the CLI's options. Then update brokerSha256 in the
setup script, which a unit test compares too, and run setup again.

## Decisions

- Python: the setup unpacks python 3.12.10 from nuget.org into its own release folder. The
  package is published by the Python Software Foundation and documented by
  [python.org](https://docs.python.org/3.12/using/windows.html#the-nuget-org-packages) for
  machines without a system-wide install. The pinned SHA-256 belongs to the file whose SHA-512
  equals the packageHash in NuGet's catalogue, and python.exe and python312.dll carry a valid
  signature of the foundation. The user's per-user 3.12.2 is not touched.
- m8: python.org documents that per-user and all-users installs can both exist and that the
  launcher prefers per-user ones. It does not say what the all-users 3.12.10 installer does to
  an existing per-user 3.12.2. No installer is used, so the question no longer matters here.
- Start check: every file name, link and hard link, the content of our code, the client and
  Python's binaries, but only size and time of the libraries. Hashing all 0.5 GB took 298 s the
  first time and 22 s the second time on this PC, the present check 5 to 7 s under load.
- Limits: a request counts for its UTC day of admission with the most that it can start. For
  evolve that is `sims`, which includes the robustness runs. If it ends on another day, the
  simulations it reports count for every later day as well. After any error, or without such a
  number, its full amount does.
- The CLI's quota: its budget stops at 95 % of 400 a day over all accounts, so the
  allowance is 380, for one request and for the day. The user asked on 2026-12-26 to start
  without questions. The window takes requests for seven days. The
  broker reads what is left from `status` (`simulations_today`) before each request that
  simulates, and refuses one that the CLI could not finish. That count includes simulations
  started without the broker.
- What a finished request did not use comes back. Used is the larger of the CLI's report and the
  growth of the ledger's count, in which a POST without an answer counts. After INTERRUPTED,
  CLI_FAILED or INVALID_OUTPUT the full amount stays used, because something may be missing there.
- The end time stops admission. STOP and Ctrl+C close the input of the CLI, which raises
  KeyboardInterrupt there. After 120 s it is ended. A login ends with the session.

## What the user trusts, and gaps that remain

- **The setup script is started from the writable checkout and cannot check itself.** It is
  trusted like brain_session.ps1 today. It checks everything else against fixed hashes and the
  ids that the user confirms.
- **HKCU\Environment.** Windows gives an elevated process the user's variables before any script
  line runs. A program of the user can set .NET profiler variables (COR_ENABLE_PROFILING,
  COR_PROFILER, COR_PROFILER_PATH) there and so load its own DLL into the elevated PowerShell.
  Neither the shortcut nor the script can prevent this. Before setup, look at the output of
  `Get-Item HKCU:\Environment`: no name should start with COR_, CORECLR_ or COMPLUS_.
- Any program of the user can place its own shortcut with the same name elsewhere. Start only
  from the Start folder. The UAC window shows the command line under "Show more details".
- Any program of the user can use the allowance, read results, queue logins, stop the broker or
  hold files open. A reply that stays locked for 10 s ends the broker. Its copy is then in the
  run folder.
- Administrators, the system, the approved commits, the locked packages and the content of
  Zone C are trusted. At start the owner and write permissions of C:\QuantResearchOS, zones and
  zone_c are checked, not each file below.
- Closing the window or a crash ends the CLI at once. The request is answered INTERRUPTED at
  the next start, without its results. That start also charges the full amount to every day from
  the request until then, because nobody knows when it stopped. The ledger has the accepted
  simulations and `recover` reads them. It also has the intention to send, written before each
  POST, so one that was cut off there is charged, shown once as UNKNOWN and not sent again.
- After a forced kill or a power cut, wait ten minutes and send `recover`. Only then does it settle
  a reservation that the crash left open. Until that, the day has one simulation less.
- The first start on a requests database of an older version charges its newest request once more
  to every later day, today included. Today's allowance may be gone, and is back the next UTC day.
- Write whole numbers in a request: `"decay": 4`, not `4.0`, which is refused before spending.
- Do not write a lost expression in another way, for example with a comment or `-0`: only spaces,
  the form of a number, needless brackets and a semicolon at the end are known to mean the same.
- The CLI stops with an error at 100,000 ledger events of one kind, after about 264 days with 380
  simulations a day. See docs/03_REMAINING_WORK.md.
- An interrupt that arrives while the CLI writes its report or its last line can still lose
  that output, as in the CLI itself.

## Face check

The user presses Enter in the window, and the CLI completes the link that it showed, without
asking for a new one. If the login ends before that (q, 30 minutes, STOP, closed window), the next
login first completes the challenge that is still stored, so a face check that was finished
meanwhile counts and no new link is needed. In the pinned client (2f57dd2, server/wqb_api.py)
`pending_persona(resolve=False)` returns the inquiry from the stored file without a request. If
BRAIN says that it is not finished or has expired, the login goes on with a link as before. Only
a live login shows how long BRAIN keeps a finished check.

## Checks by hand (not run yet)

1. Setup: cancel once and see that nothing was written. Then confirm. Time it. Change one byte
   of a staged file in a copy and see it refused.
2. As the normal user: the Start folder opens in Explorer, files can be added to inbox but not
   folders, outbox can be read but not written, release and state cannot be opened.
3. The shortcut asks for elevation and shows the inbox within seconds. Start it twice: the
   second window reports the lock.
4. Without a simulation: status, an unknown command, a reused id, a symbolic link in inbox.
5. STOP and Ctrl+C during a request, and closing the window. No python.exe is left.
6. Live, after approval: a login with a face check. Only this shows whether BRAIN accepts the
   Enter, how long a link stays valid, and that no link reaches the outbox. Once, finish the face
   check after closing the window, and see that the next login needs no link.
7. Live: `catalog`, then `check` with `settings`, then `evolve` with `parallel` 3 and STOP while
   three run. `unread_simulations` names them, and `recover` reads them after the next start.

## Commands

```powershell
$env:PYTHONUTF8=1; $env:OMP_NUM_THREADS=2; $env:POLARS_MAX_THREADS=4
uv run --frozen pytest -q tests/unit/test_wq_broker.py tests/unit/test_wq_request.py
uv run --frozen pytest -q tests/unit/test_wq_broker_end_to_end.py  # the committed code, about 2 minutes
uv run --frozen ruff check
uv run --frozen ruff format --check
uv run --frozen mypy src tools
```

# History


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
