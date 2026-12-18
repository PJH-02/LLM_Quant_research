# T1B_07 Campaign 1 mandate hotfix review

**FAIL** — The registered policy rejects all eight Cross-EDA requests on `bars_1m`.

| Field | Value |
| --- | --- |
| verdict | FAIL |
| blocker_count | 1 |
| major_count | 0 |
| minor_count | 0 |
| implementer_family | anthropic |
| reviewer_family | openai |
| Reviewer | Codex / gpt-6.3-astra, high |
| Implementation | `339cd11a8c04a568e9a1cfbb8c8469bd35e9464d` |
| Base | `main` at `8c2270b6ed1ed1d568125ce6ead8ac5484d8f30a` |

## BLOCKER-1 — The runner cannot read the registered window endpoints

`policies/mandates/crypto_evrl_lite_c1.yaml:26–34` declares both windows with
`start_utc` and `end_utc`. In `research/observation/eda_runner.py:179`,
`_validate` checks containment before checking statistics or datasets. With
the loaded mandate, `validate_request` returns the following for every statistic.

```text
(False, 'Invalid EDA window: Window endpoints must be ISO dates or UTC timestamps')
```

The endpoint mismatch predates this diff and still blocks the hotfix's required
behavior. The regression at `tests/unit/test_triage_and_own_judge.py:779–809`
checks membership and policy values without submitting a request to the runner.
This explains why the gate passes despite the rejection.

### Reproduction and isolation

I used a temporary Zone A `AppendOnlyLedger`, an initialized local `BudgetManager`
with 100 EDA cells, and the policy's three-attempt limit. I called
`BoundedEDARunner.validate_request` with fresh request and question IDs, zero
prior attempts, and `load_mandate_policy(...).mandate`. No data fetch or
execution was needed. The probe used the following inputs.

- `scan_response` on `["bars_1m"]`, adaptive, one expected cell.
- Window `{"zone_label":"DISCOVERY","start":"2021-01-01T00:00:00Z","end":"2021-01-02T00:00:00Z"}`.
- Clock in milliseconds for event, availability, decision and execution respectively
  `1609459200000`, `1609459260000`, `1609459260000`, `1609459320000`.
- Variables `["volume","close"]`. For `cond_2x2_contrast` use
  `["volume","open","close"]` with `["volume > 0","open > 0"]`.

| Mandate supplied to validation | Result |
| --- | --- |
| Unmodified registered mandate | 0 of 8 accepted, identical window error |
| Only a `start` or only an `end` alias on each window | Same error for `mean_return` |
| Both aliases copied from the corresponding UTC fields in memory | 8 of 8 accepted, each returned `(True, '')` |

The control kept every date unchanged. It still rejected `hac` as an EDA
statistic, an unlisted dataset, a request at the OOS cutoff and a fourth attempt.
`resolve_mandate_policy` correctly refused the altered copy because it differed
from the registered file. Caller-side mutation therefore cannot resolve the issue.

**Required for acceptance.** Align the runner's window parsing with the canonical
UTC fields while retaining existing request syntax, containment and OOS checks.
Coordinate the runner change with its owner. Add a regression that calls
`validate_request` with the unmodified resolved mandate for each of the eight
statistics and checks rejection at the cutoff. Re-run the probe before attesting.

## Checks that passed

- `git diff --name-only main..339cd11a8c04a568e9a1cfbb8c8469bd35e9464d` listed only the mandate YAML and the judge test above. Baseline `git diff --check` exited 0 with no diagnostics.
- The loaded and resolved policies and mandates were equal. The 14 distinct entries exactly cover the eight Cross-EDA statistics and six evaluation bundles. The legacy ID and all six bridge IDs matched `_DATASET.fullmatch`.
- Cost remains `perp:stress/robust_1`. The `CALMAR_OR_SHARPE` rule keeps minima 2.0 and 1.0, absolute drawdown cap 0.25 and net Sharpe refutation effect 1.0 at 95% confidence.
- Discovery 2020–2021 retains `LOW_BREADTH_2020`. IS covers 2022–2024. Zone A excludes OOS from `2025-01-01T00:00:00Z`. Budgets remain two refinements, three EDA attempts, batch size 12 and six ready executions.

## Verification on the implementation commit

All three commands exited 0 in PowerShell 5.1 with UTF-8 enabled and bytecode writes disabled.

```text
uv run pytest tests/unit/test_triage_and_own_judge.py -q
........................                                                 [100%]
24 passed in 8.05s

uv run mypy --strict tests/unit/test_triage_and_own_judge.py
Success: no issues found in 1 source file

uv run python tools/dev_gate.py --task T1B_07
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

The sibling T1B_08 hotfix is scheduled to add `_FixtureRunner` support for
`eda_plan` and `eda_interpret` before merge, followed by combined regression
on main. This review invoked the runner directly and excludes that fixture
from the verdict. The previous attestation was removed pending a passing review.
