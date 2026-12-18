---
task_id: T1B_07
commit_sha: bff3b121a1935de242192232d947abbb4c068fd2
implementer_family: anthropic
reviewer_family: openai
reviewer_agent: codex
reviewer_model: gpt-6.3-astra
verdict: PASS
blocker_count: 0
major_count: 0
minor_count: 0
---

# Campaign 1 mandate hotfix review, attempt 2

**Verdict: PASS** · **BLOCKER: 0** · **MAJOR: 0**

BLOCKER-1 is resolved on `PJH/t1b-07-mandate-eda-align` against `main` at
`22a0a93cf3723e86ef41eeae6859fa4f822cf9e9`. The original Discovery case
now passes for all eight statistics with the registered UTC endpoints.
The implementation is by Claude Sonnet 5.5 (Anthropic). Codex
(gpt-6.3-astra, high, OpenAI) independently reviewed it.

## Registered policy and runtime behavior

The implementation diff adds six dataset IDs and eight statistics to
`policies/mandates/crypto_evrl_lite_c1.yaml`. It leaves the UTC keys and
dates intact. No runner code changes in this diff. I passed
`resolve_mandate_policy(load_mandate_policy(path).mandate).mandate` to
`BoundedEDARunner.validate_request`. The loaded and resolved policies
compared equal. The serialized mandate stayed identical throughout and
neither registered window contained `start` or `end` aliases.

I used a temporary Zone A `AppendOnlyLedger`, a local `BudgetManager`
initialized with 100 EDA cells, a real `CryptoLegacyDataBridge` pointing
at temporary paths, and the registered three-attempt limit. These checks
exercise validation only. They make no claims about data availability or
execution. I removed the temporary scripts and databases.

Each adaptive `scan_response` request had a fresh request and question ID,
one expected cell and a clock aligned to the request start. I tested
`mean_return`, `median_return`, `t_stat_hac`, `hit_rate`, `rank_ic`,
`dispersion`, `quantile_spread` and `cond_2x2_contrast`. The contrast
used two conditions on volume and open. Every acceptance below returned
exactly `(True, "")` and produced no rejection record.

| Request window (UTC) | Dataset coverage | Accepted |
| --- | --- | ---: |
| DISCOVERY, 2020-01-01 through 2021-12-31 23:59:59.999 | All seven individually | 56/56 |
| ADAPTIVE_DEV, 2022-01-01 through 2024-12-31 23:59:59.999 | All seven individually | 56/56 |
| Jan 1 to Jan 2 at midnight in 2021 and 2022 | `bars_1m` | 16/16 |
| Discovery with two prior attempts | `bars_1m`, `mean_return` | 1/1 |

The seven IDs were `crypto_legacy_campaign_1`, `bars_1m`, `funding`,
`bars_1m@perp`, `funding@perp`, `open_interest` and `mark_price`.

## Rejection and budget audit

| Input | Returned with `False` |
| --- | --- |
| `hac` (evaluation bundle only) | EDA operation or statistic is outside the allowlist |
| `bars_5m` | EDA dataset is outside the mandate |
| End at 2025-01-01T00:00:00Z | EDA window reaches the Zone A cutoff |
| End one minute beyond cutoff | EDA window reaches the Zone A cutoff |
| Three prior attempts for the question | EDA question attempt limit reached (3) |

Each control added one `REJECTED` row in `eda_requests`. The campaign,
request and question IDs matched, the stored reason equaled the returned
reason, and visible and evaluated cells were both zero. The budget database
and Zone A reservation rows matched their initial snapshots after every
control. There were zero `RESERVED` rows.

## Regression coverage and invariants

The added tests in `tests/unit/test_triage_and_own_judge.py` use real
policy resolution, runner, budget and ledger instances. They check the exact
success tuple across both windows, four distinct reasons with case-specific
substrings, four audit rows and the last permitted attempt. They contain
no mocks or relaxed success criteria. The test helper uses a 2021 clock for
both windows. The independent probe also passed with clocks aligned to IS.

The registered `crypto_evrl_lite_c1` policy retains all six evaluation
bundles, `LOW_BREADTH_2020`, and the Zone A OOS exclusion.
Stage 3 keeps `perp:stress/robust_1`, Calmar ≥ 2.0 or Sharpe ≥ 1.0, and
absolute drawdown ≤ 0.25. Refutation retains a 1.0 net Sharpe effect at
95% confidence. Budgets remain two refinements per root, three attempts
per question, 12 batch slots and six ready executions. The diff introduces
no preservation queue, `SIGNAL_POOL` or `LIVE_PILOT` path.

## Verification

The initial worktree and index were clean. Baseline `git diff --check`
and `git diff --check main...HEAD` produced no diagnostics. The branch
diff is confined to the mandate, the judge test and the two T1B_07 review
artifacts. Both external worktrees were clean at their pins,
`crypto_research` at `59e13d6` and `GenomicWQB` at `2f57dd2`.
The latter contained zero `.pyc` files.

All four commands exited 0 with UTF-8 enabled and bytecode writes disabled.

```text
uv run pytest tests/unit/test_triage_and_own_judge.py -q
26 passed in 7.33s

uv run pytest tests/unit/test_evrl_lite_cycle.py -q
23 passed in 151.51s (0:02:31)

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
