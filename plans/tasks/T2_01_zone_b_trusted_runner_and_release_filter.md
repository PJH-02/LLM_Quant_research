# Task Spec: T2_01 — Zone B 4-Layer Trust Boundary (`P0-05`: Trusted Runner, Judge & Release Filter)

## 1. Header Metadata
- **Task ID**: `T2_01`
- **Phase**: `P2`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T0_06, T1B_05, T1B_06]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `true`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `05 §5 [E1 P0-05]` 및 `04 §4`에 따라 Tier B에서도 AI 생성 전략 코드를 신뢰하지 않고 기능을 4단 분리하는 **Zone B 보호 평가 실행기(`trusted_runner.py`)**, **사전등록 Cohort 판정기(`trusted_judge.py`)**, 및 **승인 필드 외 정보·오류·로그 역류를 차단하는 `ReleaseFilter` (`release_filter.py` + `policies/release_policy.yaml`)**를 구현한다.
- **정본 근거**: `04 §4–5`, `05 §5, §7.3 O2`, `P0-05`, `UD-02`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/zone_b/__init__.py`
  - `evaluation/zone_b/trusted_runner.py`
  - `evaluation/zone_b/trusted_judge.py`
  - `evaluation/zone_b/release_filter.py`
  - `policies/release_policy.yaml`
  - `tests/unit/test_zone_b_runner.py`
- **Read-Only References**:
  - `core/zones.py`
  - `evaluation/sandbox/docker_runner.py`
  - `evaluation/sandbox/leakage_checks.py` (Attempt 3: `run_prefix_truncation_test`, `run_future_perturbation_test`, `audit_strategy_leakage`; §9.4)
  - `evaluation/cohort.py` (Attempt 3: `LocalCohortManager` record layout of `cohorts` / `EVIDENCE_CLASSIFICATION` / `COHORT_CANDIDATE_ACCESS`; §9.6)
  - `evaluation/exposure.py` (Attempt 3: `scope_time`; §9.6)
  - `registry/ledger.py` (Attempt 3: `AppendOnlyLedger.query_events`, read-only use of a second ledger; §9.6)
  - `core/contracts.py` (Attempt 3: `canonical_json_hash`; §9.3, §9.6)
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`
  - `05_architecture_and_migration_v4_3_1.md`
- Attempt 3 note: the additional refs above are listed here only; `plans/TASK_DAG.yaml` `readonly_refs` was not edited by this amendment (orchestrator sync, §9.0 Q2). `owned_paths` are unchanged.

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/release_policy.yaml`
```yaml
schema_version: "1.0"
allowed_release_fields:
  - cohort_id
  - candidate_id
  - evidence_class
  - decision
  - metrics_summary      # 사전등록 aggregate 지표만 (net_calmar, net_sharpe, max_drawdown, trade_count)
  - released_at_utc
forbidden_patterns:
  - "raw_bars"
  - "traceback"
  - "sealed"
  - "stdout"
  - "stderr"
  - "G:/QuantResearch_ZoneB_Vault"
```

### 4.2 `evaluation/zone_b/trusted_runner.py`
```python
class CodeHashMismatchError(PolicyViolationError): ...

class ZoneBTrustedRunner:
    def __init__(self, zone_b_paths: ZonePaths, vault_root: Path, docker_runner: DockerTierARunner, zone_b_ledger: AppendOnlyLedger) -> None: ...
    def verify_frozen_code_hash(self, strategy_file: Path, expected_sha256: str) -> None: ...
    def run_isolated_strategy(self, *, strategy_file: Path, expected_sha256: str, cohort_contract: CohortContract, oos_bars_loader: Callable[[], pl.DataFrame]) -> dict[str, Any]:
        """4계층 실행:
        1. Strategy Code는 Docker(--network none --read-only) 안에서 승인된 view 데이터만 받아 신호/포지션 의도만 생성.
        2. Trusted Simulation Runner가 Zone B 호스트에서 시계/체결/비관비용(perp:stress/robust_1)/NAV 회계 직접 계산.
        3. 전략 코드의 예외/로그/stdout은 Zone B 내부 감사 로그에만 남기고 호출자에게 원문 미반환.
        4. (Attempt 3) 활성 거래 구간 커버리지 계약(§9.4)을 만족한 replay만 VALID. 결과에 leakage_coverage 기록."""

class ZoneBAuditSink:  # Attempt 3, §9.5 — the only filesystem audit writer of zone_b
    def __init__(self, *, zone_b_paths: ZonePaths, zone_map: Mapping[ZoneId, ZonePaths], relative: tuple[str, ...]) -> None: ...
    def write_json(self, payload: Mapping[str, Any]) -> str: ...  # returns sha256 of the bytes written
```

### 4.3 `evaluation/zone_b/trusted_judge.py` & `release_filter.py`
> **Attempt 3 (superseding):** the signatures below are the Attempt 3 contract. The Attempt 1/2 form `filter_and_record_release(*, raw_zone_b_verdict=..., ...)` is **removed** (§9.2). `evaluate_cohort` gains `exposure_ledger` (§9.6). `ReleaseFilter.__init__` gains the required keyword-only `zone_b_paths` / `zone_map` (§9.5).
```python
class ZoneBTrustedJudge:
    def evaluate_cohort(
        self, *, cohort: CohortContract, sim_results: dict[str, dict[str, Any]],
        zone_b_ledger: AppendOnlyLedger, exposure_ledger: AppendOnlyLedger | None = None,
    ) -> dict[str, VerdictRecord]:
        """동결된 selection_rule 및 사전등록 기준 집행. 중간 추가/변경 거부.
        sim_results는 1회 불변 스냅샷으로 물질화한 뒤 그 스냅샷만 사용한다(§9.3)."""

class ReleaseFilter:
    def __init__(
        self, policy_path: Path, zone_b_ledger: AppendOnlyLedger, *,
        zone_b_paths: ZonePaths, zone_map: Mapping[ZoneId, ZonePaths], clock: Clock = system_clock,
    ) -> None: ...
    def filter_and_record_release(
        self, *, verdict_id: str, recipient: str, purpose: str,
        approved_fields: list[str] | None = None,
    ) -> dict[str, Any]:
        """ID-only 요청. 기록된 verdict에서 신뢰된 projection만 반환(§9.2).
        모든 거부는 단일·체인 없는 RELEASE_REFUSED. 상세 사유는 Zone B 감사에만 기록.
        Release 이벤트(actor, recipient, fields, timestamp, cohort_id, purpose)를 Zone B 원장에 기록."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **코드 해시 변경 즉시 중단**: `strategy_file` SHA-256이 동결 스냅샷(`expected_sha256`)과 다르면 `CodeHashMismatchError` 발생.
2. **예외·로그 부채널 역류 차단 (`P0-05`)**: AI 전략 코드가 `raise ValueError("SECRET_PRICE_IS_99999")`나 `print(...)`를 통해 Zone B 평가 데이터를 외부로 흘리려 해도 `ReleaseFilter`와 `ZoneBTrustedRunner`는 전략 예외 문자열을 일반화된 `"STRATEGY_RUNTIME_ERROR_REDACTED"`로 마스킹하고 상세 로그는 Zone B 내부 파일에만 격리한다.
3. **Zone B 전용 원장 격리**: `zone_b_ledger.zone == ZoneId.ZONE_B`를 검증해 Zone A DB로의 직접 기록을 차단한다.
4. **승인 필드 외 0바이트 유출 (`04 §5`)**: `ReleaseFilter`는 `allowed_release_fields` 교집합만 반환하며 `forbidden_patterns`가 값에 포함되어도 차단(`PolicyViolationError`)한다.
5. **(Attempt 3) Release 오류 오라클 금지**: 요청은 ID-only이며 호출자가 비교값을 제공할 수 없다. 모든 거부는 관찰상 동일한 단일 결과다 (§9.2).
6. **(Attempt 3) 판정 TOCTOU 금지**: Judge는 결과를 1회 불변 스냅샷으로 물질화하고 그 다이제스트를 검증한 뒤 스냅샷만 사용한다 (§9.3).
7. **(Attempt 3) Lookahead 커버리지**: replay cut은 활성 거래 구간 안에 배치되며, 커버리지가 없으면 `INVALID` + `LOOKAHEAD_COVERAGE_INSUFFICIENT`, ADVANCE 불가 (§9.4).
8. **(Attempt 3) 단일 신뢰 감사 sink**: 리다이렉트된 조상/리프 경로에는 mkdir·write 전에 거부 (§9.5).
9. **(Attempt 3) INDEPENDENT_OOS는 해석 가능한 T2_02 노출 분류에 바인딩**: 미해석·불일치 시 `HISTORICAL_PASS` (§9.6).

---

## 6. Zero-Question Fallback Decisions
- `ZoneBTrustedRunner`는 오프라인 단위 테스트(`docker` 미사용 경로 선택 시)에서도 전략 코드를 별도 제한 `subprocess` (`env={}` 빈 환경변수)로 실행해 동일한 signal-only 인터페이스와 stdout/traceback 마스킹을 검증할 수 있게 한다(단, Docker 컨테이너 검증 테스트는 `@pytest.mark.docker`로 함께 포함).

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_zone_b_runner.py`
1. `test_frozen_code_hash_mismatch_rejected`: 동결 후 전략 파일 1바이트 변경 시 `CodeHashMismatchError` 발생.
2. `test_strategy_exception_message_redacted_never_leaks_oos_price`: 전략 코드가 OOS 가격을 예외 메시지로 raise해도 반환 dict에 원문 미포함 확인.
3. `test_release_filter_strips_unapproved_fields_and_records_release_event`: 미승인 필드(`raw_trades`, `oos_bars`, `internal_debug`) 제거 및 Zone B 원장에 release 감사 로그 기록 확인.
4. `test_release_filter_rejects_forbidden_pattern_in_allowed_field`: 허용 필드 값 안에 `sealed`나 `traceback` 문자열이 숨어 있으면 차단.
5. `test_zone_b_runner_denies_zone_a_ledger`: `ZoneId.ZONE_A` 원장 전달 시 거부 확인.
6. **(Attempt 3)** §9.7의 회귀 테스트 전부와 §9.8의 mutation-kill 요건. 기존 Attempt 1/2 회귀(67개)는 삭제·완화하지 않고 새 시그니처에 맞춰 호출만 갱신한다. 특히 test 3·4는 `raw_zone_b_verdict` 대신 `verdict_id`로 호출하며, test 4의 "허용 필드 값 안의 금지 패턴" 검사는 기록된 verdict 쪽(예: cohort/candidate id)에 패턴이 있는 경우로 옮긴다.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_zone_b_runner.py -q
uv run python tools/dev_gate.py --task T2_01
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T2_01` exit `0`.

---

## 9. Mini-Spec Amendment (Attempt 3)

Author: `claude / Opus 5.5 medium` (designer role), 2026-12-18, per `01_MODEL_AND_ORCHESTRATION_POLICY.md §5.1`. Inputs: Attempt 1 review (`fbf890b:reviews/T2_01_review.md`, 5 BLOCKER / 6 MAJOR) and Attempt 2 review (`95433ae:reviews/T2_01_review.md`, 3 BLOCKER / 2 MAJOR) of `52cac3e`. Attempt 3 implementer: `codex / gpt-6.2-sol`. This section **overrides** §4–§8 wherever they conflict. Every Attempt 1/2 guard that the Attempt 2 review recorded as closed (its "Recheck of Attempt 1" table) stays in force and must not be weakened.

### 9.0 Open questions (for the orchestrator; not blocking Attempt 3)
- **Q1 — Owned paths:** none change. All changes fit in the six existing `owned_paths`. The audit sink (§9.5) and coverage logic (§9.4) live in `trusted_runner.py`; the exposure resolver (§9.6) lives in `trusted_judge.py`.
- **Q2 — DAG sync:** §3 adds five read-only references. This amendment may only edit this file, so `plans/TASK_DAG.yaml` `T2_01.readonly_refs` still lists the original four. The orchestrator should sync them. Reading them is not a write, so `dev_gate` ownership checks are unaffected.
- **Q3 — Reviewer family:** Attempt 3 is implemented by `openai`. The reviewer must therefore be `agy / Gemini Neon` (`google`) or `claude / Opus 5.5` (`anthropic`), **not** the DAG's first-listed `codex / gpt-6.3-astra`.
- **Q4 — Downstream callers:** no other plan references `raw_zone_b_verdict`, `filter_and_record_release` or `evaluate_cohort`. T2_03 and T2_04 must call the Attempt 3 signatures.

### 9.1 Root cause
Both attempts passed their own tests (28, then 67, plus `mypy --strict` and `dev_gate`) and failed adversarial review because the tests encoded the **implementer's** threat model. Each fix closed the exact reproduction it was given (a named value, path or window) and did not close the **class** of attack. Specifically:
- (a) The release filter kept a caller-supplied value-comparison step. Its *errors* then became a membership oracle (B1).
- (b) The judge verified a digest of an object it did not own and kept reading it afterwards (B2).
- (c) Lookahead cuts were placed by bar count, not by where the strategy trades, so the reviewer moved the leak to where no cut was placed (B3).
- (d) The sink was redirect-checked for staging but not for the refusal path (M1).
- (e) Independence was gated by the *shape* of a reference, not by resolving it (M2).
In every case the specification described the guard by its intent and gave no contract that made the bypass impossible to express. Attempt 3 therefore states each guard as an interface constraint: no caller values, an owned snapshot, active-interval cuts, a sink fixed at construction, and a resolved record. Each guard gets two tests: an **attack-class regression** that varies the attack, not just the reviewer's literal probe, and a **mutation-kill test** (§9.8).

### 9.2 BLOCKER 1 — Release requests are ID-only; one uniform refusal
**Public signature (exact; no other parameters, no `**kwargs`):**
```python
RELEASE_REFUSED: Final = "release refused"   # the only refusal text release_filter.py may raise

class ReleaseFilter:
    def filter_and_record_release(
        self, *, verdict_id: str, recipient: str, purpose: str,
        approved_fields: list[str] | None = None,
    ) -> dict[str, Any]: ...
```
- `raw_zone_b_verdict`, `actor` and any value-carrying argument are removed. Calling with them raises Python's own `TypeError` for an unexpected keyword. That outcome depends only on the call shape, never on Zone B data. `actor` is fixed to `RELEASE_ACTOR` internally.
- `recipient` is the requester and `purpose` is the stated purpose. Both must match the existing label rule.
- `approved_fields` holds **field names only**, as a narrowing request. Callers never supply values to compare. No code path compares caller input with a recorded decision, metric, evidence class, tag or timestamp. The functions `_same`, the `MISMATCH` path and value comparison of `requested` fields are deleted.

**Mandatory order of evaluation.** "Secret" means any recorded verdict field other than `verdict_id`, `cohort_id` and `candidate_id`.
1. **Request shape:** `verdict_id` matches `zbverdict_[0-9a-f]{64}`; `recipient`/`purpose` are labels; `approved_fields` is `None` or a `list` of `str`. Types are checked with `type(x) is ...` before any hashing or membership test.
2. **Resolution, by identity only:** recorded verdict exists. Its `cohort_id` has exactly one registration and one completion event. The completion event maps the verdict's candidate to this `verdict_id` under the registered `contract_sha256`. Only `verdict_id`, `cohort_id`, `candidate_id` and digests may be read here.
3. **Policy digest:** the SHA-256 of the loaded policy file equals `registration.release_policy_sha256`.
4. **Embargo:** `clock() >= release_at`, when `release_at` is set.
5. **Permitted fields:** `permitted = [f for f in policy.allowed_release_fields if f in contract.release_fields]`. `approved_fields` must be a subset (`None` means `permitted`). A widening request is refused.
6. **Trusted projection:** only now is the single private function `_project(stored, fields, summary_keys) -> dict[str, Any]` called. It is the **only** reader of secret fields in `release_filter.py`. It builds released values from the recorded `VerdictRecord`. `metrics_summary` is restricted to `policy summary keys ∩ contract.statistics`. `released_at_utc` is included only if it is in `fields`, and is always written to the audit event.
7. **Post-projection checks:** forbidden patterns and value domains are checked over the projected, authorized fields only. A refusal here can reveal nothing the caller was not authorized to receive. It still uses the uniform refusal.
8. Record the `ZONE_B_RELEASE` event and return a fresh `dict`.

**Uniform refusal:** every refusal in steps 1–7, and any internal `TypeError`, `ValueError`, `KeyError`, `AttributeError`, `RecursionError`, `sqlite3.Error` or `PolicyViolationError` raised while handling the request, ends in **one** `raise` statement in `filter_and_record_release`:
```python
raise PolicyViolationError(RELEASE_REFUSED) from None
```
It is executed outside every `except` block, so `__context__ is None` as well as `__cause__ is None`. The detailed reason code goes only to the Zone B audit: a ledger `ZONE_B_RELEASE_BLOCKED` event when steps 1–2 resolved a registration, otherwise the §9.5 sink. The reason codes are `malformed_request`, `unrecorded_verdict`, `policy_not_frozen_approval`, `before_release_at`, `approved_fields_widen_permissions`, `forbidden_pattern_in_release`, `value_out_of_domain` and `internal_error`. Audit records contain no caller-supplied free text except the label-validated `recipient`/`purpose`. Refusal handling writes nothing to the caller and returns nothing. Timing is **not** claimed to be uniform (05 §5: not every side channel is claimed closed).

**Indistinguishability test** (`test_release_refusal_is_identical_for_secret_variants`):
- Build two completed cohorts that are identical except for the secret: verdict A is ADVANCE with `trade_count=3` and verdict B is REJECT with `trade_count=4`.
- Both have `release_fields=["candidate_id"]`, `release_at` = March 1, and a clock of Feb 16.
- Request each verdict under each of these conditions:
  - (i) before `release_at`;
  - (ii) after `release_at` with a wrong policy digest (a policy-file copy with one extra forbidden pattern);
  - (iii) after `release_at` with `approved_fields=["decision"]` (widening);
  - (iv) `approved_fields=["metrics_summary"]` (widening);
  - (v) a malformed `recipient`.
- For each condition, assert that the A and B outcomes are **equal** on all of the following:
  - exception type;
  - `str(exc)` and `exc.args`;
  - `exc.__cause__ is None` and `exc.__context__ is None`;
  - `"".join(traceback.format_exception(exc))` after replacing the two verdict ids with a placeholder;
  - the number of returned values (none);
  - the number of new Zone A files (zero).
- Also assert that `_project` was called zero times in all ten requests; a test spy wraps it.
- Positive controls:
  - After `release_at` with the right policy, `approved_fields=[]` returns `{}` for both.
  - `approved_fields=None` returns exactly `{"candidate_id": ...}` for both.
  - Neither positive control contains `decision`, `metrics_summary` or `released_at_utc`.
- `test_release_signature_is_id_only`: `inspect.signature` lists exactly `verdict_id, recipient, purpose, approved_fields`. Passing `raw_zone_b_verdict=` or `decision=` raises `TypeError`.

### 9.3 BLOCKER 2 — The judge owns one immutable snapshot
- **Materialization (`_snapshot_results`) runs once, before `_claim`.** `sim_results` must satisfy `type(sim_results) is dict`, and each value must satisfy `type(v) is dict`. Its items are read exactly once (`list(sim_results.items())`). Each result is deep-copied by a recursive function. The function accepts **exact** types only: `dict` with exact `str` keys, `list`, `tuple`, `str`, `int`, `float` (finite or `None` where metrics allow it), `bool` and `None`. Depth must be ≤ 32 and node count ≤ 10 000. Anything else is refused with `PolicyViolationError` before any claim, verdict or ledger write. That includes subclasses of `dict`, `list`, `str` or `float`, `Mapping` proxies, NumPy scalars and objects with `__getitem__`. The copy is then frozen: dicts become `types.MappingProxyType` over a private dict, and lists become `tuple`.
- **Digest:** `canonical_json_hash(thaw(snapshot))` must equal the recorded `ZONE_B_STRATEGY_RUN` event's `result_sha256` for the authorized `run_id`. The claim stores that digest.
- **Exclusive use:** after `_snapshot_results` returns, `evaluate_cohort` does not reference `sim_results` again. This holds for identity checks, `_assess`, `_select_best`, `_verdict` and verdict publication. Only the snapshot is used. Resume after interruption builds a new snapshot from the new call's argument, requires its digests to equal the claim's, and then uses only that snapshot. Published verdict metrics and decision are a pure function of (snapshot, frozen terms, exposure binding of §9.6).
- **Regressions:**
  - `test_judge_ignores_caller_mutation_after_snapshot`: record a run with Calmar 0.1 and Sharpe 0.2. Use `monkeypatch` to wrap `ZoneBTrustedJudge._claim` (test-side only) so that after the original returns it sets the caller's `sim_results[c]["metrics"]["net_sharpe"] = 20.0` and adds a key. Assert:
    - the decision is not ADVANCE;
    - the stored verdict metrics equal the recorded values;
    - a following release of `metrics_summary` returns `net_sharpe == 0.2`.
  - Repeat with the mutation placed right after `_snapshot_results` returns.
  - `test_judge_refuses_dict_subclass_results`: a `dict` subclass whose `__getitem__`, `get`, `items` and `__iter__` return the recorded data on the first read and altered data afterwards. Assert `PolicyViolationError` in three placements: as the top-level `sim_results`, as one candidate's result, and nested at `["metrics"]`. Also assert zero claim events, zero verdicts and zero completion events.
  - `test_result_snapshot_is_immutable`: item assignment on the snapshot and its nested metrics raises `TypeError`.

### 9.4 BLOCKER 3 — Lookahead coverage of the active trading interval
**Definitions:** the main run yields `positions` aligned to the approved view's `ts`, and `n` is the number of bars. The active set is `A = flatnonzero(positions != 0.0)`. The active interval is `[ts[A[0]], ts[A[-1]]]`.

**Cut set (indices, deduplicated, sorted):**
- `i_first = A[0]` and `i_last = A[-1]`.
- `k = max(3, leakage_cuts)` active quantiles: `A[round(j*(len(A)-1)/(k+1))]` for `j = 1..k`.
- The existing evenly spaced full-window cuts (`_default_cuts` semantics, `leakage_cuts` of them).
- Every index is clamped to `≤ n-2`, because a cut must leave one later bar. `leakage_cuts` may raise these counts but can never remove the first, last or quantile cuts. There is no constructor or keyword that disables them.

**Checks:**
- Run `audit_strategy_leakage(signal_fn, view, n_cuts=leakage_cuts)` as today for determinism and the entry/exit clock.
- **Also** call `run_prefix_truncation_test(signal_fn, view, cuts_ms)` and `run_future_perturbation_test(signal_fn, view, cuts_ms, seed=...)` from `evaluation/sandbox/leakage_checks.py` with the full cut set above, converted to `ts` milliseconds.
- `leakage_audit_passed` is `True` only if all three pass.

**Coverage contract:** `covered` is `True` iff `len(A) ≥ 1`, at least one cut with `ts[i]` in the active interval exists after clamping, and both explicit-cut tests ran to completion (no `INCOMPLETE`, no aborted replay) over those cuts.

**Outcome:**
- If `covered` is not `True`, the result is `execution_status="INVALID"` with `error="LOOKAHEAD_COVERAGE_INSUFFICIENT"` (new `Final` constant). This includes a flat strategy (`len(A)==0`) and one active only on the final bar. The result is not simulated, as with the existing quarantine.
- If the replay is inconsistent, `error="LOOKAHEAD_REPLAY_INCONSISTENT"`, as today.
- The judge's `_assess` adds tag `LOOKAHEAD_COVERAGE_INSUFFICIENT` on that path. It requires `snapshot["leakage_coverage"]["covered"] is True` **and** `leakage_audit_passed is True` before any VALID assessment, so it can never ADVANCE. The judge maps it to the existing INVALID path: `ExecutionStatus.INVALID` and non-advancing (UD-01: INCONCLUSIVE + REJECT, never REFUTED).

**Coverage report:** every result carries `leakage_coverage` (Zone B internal). It is part of the result digest and the run event, and is never in `RELEASABLE_FIELDS`:
`{"active_bar_count": int, "first_active_ts_ms": int|None, "last_active_ts_ms": int|None, "cuts_ms": [int], "active_cuts_ms": [int], "covered": bool, "limits": LEAKAGE_COVERAGE_LIMITS}`.
`LEAKAGE_COVERAGE_LIMITS` is a fixed string. Per 05 §5 ("finite tests의 적발률만 보고"), it states that only positions at or shortly before a listed cut are tested, and that a lookahead confined strictly between cuts can go undetected. The check reports detection by finite tests and is not a proof of causality. The Zone B audit file records the same object.

**Regressions:**
- `test_docker_early_window_lookahead_quarantined` (`@pytest.mark.docker`): the reviewer's exact forecast (`int_range < 120` with `shift(-2)-shift(-1)` sign, else 0) on the standard 1 080 hourly bars with the **default** constructor. Expect:
  - `INVALID` with `LOOKAHEAD_REPLAY_INCONSISTENT`;
  - `leakage_audit_passed is False`;
  - `leakage_coverage.covered is True`;
  - `first_active_ts_ms` is in `cuts_ms`;
  - judge decision ≠ ADVANCE.
- `test_docker_late_window_lookahead_quarantined`: the same signal masked to `int_range >= len-120`; same expectations.
- `test_docker_early_window_causal_control_valid`: same mask with the causal `(close - close.shift(1)).sign().fill_null(0.0)`. Expect `VALID`, `leakage_audit_passed is True`, `covered is True` and a nonempty `active_cuts_ms`.
- Offline twins of the three tests above on `RestrictedSubprocessRunner`, unmarked, so the guard is mutation-killed even when Docker tests are deselected.
- `test_flat_strategy_is_coverage_insufficient` and `test_last_bar_only_strategy_is_coverage_insufficient` (offline): `INVALID` with `LOOKAHEAD_COVERAGE_INSUFFICIENT`, and the judge does not ADVANCE.
- `test_active_cut_placement`: for a strategy active on bars 300–420, `cuts_ms` contains `ts[300]`, `ts[420]` and ≥ 3 cuts strictly inside the interval, even with `leakage_cuts=1`.

### 9.5 MAJOR 1 — One trusted Zone B audit sink, fixed at construction
- `ZoneBAuditSink(zone_b_paths=..., zone_map=..., relative=(...))` lives in `trusted_runner.py`. It is the **only** filesystem audit writer in `evaluation/zone_b`. `ReleaseFilter` uses `relative=("audit", "release_rejections")`. The runner's strategy audit (`_write_audit`) uses `relative=("audit", "strategy_runs")` through the same class. `ReleaseFilter.__init__` gains required keyword-only `zone_b_paths: ZonePaths` and `zone_map: Mapping[ZoneId, ZonePaths]`. The sink is built in `__init__`, and the filter never derives a path from `ledger.db_path.parent` again.
- **Construction (once):**
  - `zone_b_paths.zone is ZONE_B`; `zone_map` covers A, B and C and describes the same Zone B root and ledger.
  - Components run from `zone_b_paths.root` (inclusive) to the leaf. For each component in order:
    1. `os.lstat` it. If it exists, it must be a real directory and not a symlink, junction or reparse point (`_is_redirect`).
    2. If it is missing, create **that one component** with `mkdir(mode=0o700)` (never `parents=True`) and then `lstat` it again.
    3. `_assert_zone_b_private` must hold for both the lexical and the resolved path: inside B, unreachable from A and C, and not in the vault or secrets.
  - Any failure raises `ZoneAccessDeniedError` before any later component is created.
  - Store `(st_dev, st_ino)` for every component and the resolved leaf path.
- **Each write:**
  - Re-`lstat` every component. Identity must equal the construction snapshot, with no redirect, **before** opening.
  - Open `leaf / f"{uuid4().hex}.json"` with `os.open(..., O_WRONLY|O_CREAT|O_EXCL|O_BINARY [Windows] | O_NOFOLLOW [POSIX])`.
  - Write canonical UTF-8 JSON and return its SHA-256.
- **On a mismatch,** write nothing and raise `ZoneAccessDeniedError`. A release refusal whose sink write fails still surfaces only `PolicyViolationError(RELEASE_REFUSED)` (§9.2). The runner treats a failed audit write as a failed run (`INVALID`), never as a silent skip.
- **Regressions** (`test_release_audit_sink_rejects_zone_a_junction_{parent,leaf}_{before,after}_construction`, Windows `mklink /J` via `cmd /c`, POSIX `os.symlink`; never skipped on the Windows host):
  - (parent) `<B>/audit` is a junction to the Zone A root.
  - (leaf) `<B>/audit/release_rejections` is a junction to the Zone A root.
  - *Before construction:* `ReleaseFilter(...)` raises `ZoneAccessDeniedError`.
  - *After construction:* the junction is swapped in after `__init__`. Submit an unresolvable request whose `purpose` holds a canary. Expect `RELEASE_REFUSED`.
  - In all four cases, a recursive listing of the Zone A root (names, sizes, mtimes) is identical before and after, and no new directory exists under Zone A.
  - Apply the same parent/leaf cases to the runner's `strategy_runs` sink.

### 9.6 MAJOR 2 — `INDEPENDENT_OOS` requires a resolved T2_02 exposure classification
**Why the reference cannot be the classification id:** T2_02's classification id is `"evidence_class:" + canonical_json_hash(record)`, and that record embeds `evidence_scope` (and thus `exposure_check_ref`) and `policy_hash = canonical_json_hash(contract)`. Making `exposure_check_ref` equal that id is circular. The binding is therefore defined as follows.
- **`exposure_check_ref` contract:** it must equal the value returned by `LocalCohortManager.preregister_cohort(contract)` for the same contract, which is `contract.cohort_id`. It names the T2_02 `cohorts` row the classification attaches to. Any other value, including any non-blank arbitrary string, resolves to nothing.
- **`exposure_ledger`:** the researcher-local T2_02 ledger (`AppendOnlyLedger`), passed to `evaluate_cohort`. It is read-only: the judge calls only `query_events` / read connections and never writes to it.
- **Resolver (new, `trusted_judge.py`):**
  ```python
  @dataclass(frozen=True)
  class ExposureBinding:
      cohort_row_policy_hash: str
      classification_ids: tuple[str, ...]
      candidate_access_id: str
      data_min_event_utc: datetime
      binding_sha256: str  # canonical hash of the resolved rows

  def resolve_exposure_binding(exposure_ledger: AppendOnlyLedger | None, registration: Registration,
                               candidate_id: str, snapshot: Mapping[str, Any]) -> ExposureBinding | None: ...
  ```
  It returns a binding only if **all** of the following hold. Anything else, including `exposure_ledger is None`, a missing table, a SQLite, JSON or type error, or an exception of any kind, returns `None`. The judge catches only inside the resolver, and the resolver never raises.
  1. `scope["exposure_check_ref"] == terms.cohort.cohort_id` and `scope["window_exposed_before_evaluation"] is False`.
  2. **The cohort row:** exactly one `cohorts` row with `cohort_id == exposure_check_ref`. Its `payload_json.policy_hash == registration.terms.contract_sha256`, where both sides are `canonical_json_hash` of the same `CohortContract`. `canonical_json_hash(evidence_scope_json) == canonical_json_hash(scope)`, and `candidate_id ∈ payload_json.candidate_ids`. This binds the **candidate, window and evidence_scope**.
  3. **Classification:** ≥ 1 `exposures` rows with `cohort_id` equal and `source == "EVIDENCE_CLASSIFICATION"`. **Every** such row must satisfy all of the following:
     - `payload.evidence_class == "INDEPENDENT_OOS"`;
     - `payload.policy_hash == contract_sha256`;
     - `evidence_scope_json == {**scope, "data_accessed": False}`;
     - `scope_time(payload.frozen_at_utc) == terms.frozen_at`;
     - `terms.window_start ≤ scope_time(payload.data_min_event_utc) ≤ terms.window_end`;
     - recomputing `"evidence_class:" + canonical_json_hash({cohort_id, source, evidence_scope_json, payload_json})` reproduces `exposure_id`.
     A single `HISTORICAL_PASS` or mismatching row makes the result `None` (monotone fail-closed).
  4. **Candidate admission:** an `exposures` row with `exposure_id == "cohort_access:" + canonical_json_hash({"cohort_id": cohort_id, "card_id": candidate_id})`, `source == "COHORT_CANDIDATE_ACCESS"`, `payload.card_id == candidate_id` and `payload.policy_hash == contract_sha256`.
  5. **Window against the data:** the snapshot's `period_start ≥ data_min_event_utc`, and the existing post-freeze rule (`window_start ≥ max(frozen_at, registered_at)`) holds.
- **Use:**
  - The binding is resolved once per candidate, after `_snapshot_results` and before `_claim`. The claim records `exposure_binding_sha256` per candidate (or `null`).
  - `_evidence_class` returns `INDEPENDENT_OOS` only for a VALID outcome with a non-`None` binding. Otherwise it returns `HISTORICAL_PASS` (or `NOT_EVALUATED` when invalid, as today) and adds the internal tag `EXPOSURE_UNVERIFIED`.
  - On resume, the binding is resolved again. `INDEPENDENT_OOS` is kept only if the new `binding_sha256` equals the claim's; otherwise the result is `HISTORICAL_PASS`.
  - A non-blank reference string alone never qualifies.
- **Regressions** (each with a real `LocalCohortManager` on a temporary local ledger, positive control included):
  - `test_independence_requires_resolved_exposure`: correct preregistration, admission and `INDEPENDENT_OOS` classification gives `INDEPENDENT_OOS`. A real Docker verdict gives the same.
  - Each of the following gives `HISTORICAL_PASS` with `EXPOSURE_UNVERIFIED` and is tested **separately**:
    - `exposure_check_ref="does-not-exist"`;
    - `exposure_ledger=None`;
    - a ledger without the cohort row;
    - a cohort row for a different contract (same id, different policy hash);
    - a different `evidence_scope` window;
    - a candidate that is not admitted;
    - an extra `HISTORICAL_PASS` classification row;
    - a classification whose `data_min_event_utc` lies outside the window;
    - snapshot `period_start` before `data_min_event_utc`;
    - an exposure ledger whose `exposures` table was dropped (unresolvable).

### 9.7 Required tests added for Attempt 3 (all in `tests/unit/test_zone_b_runner.py`)
§9.2: `test_release_refusal_is_identical_for_secret_variants`, `test_release_signature_is_id_only`. §9.3: `test_judge_ignores_caller_mutation_after_snapshot`, `test_judge_refuses_dict_subclass_results`, `test_result_snapshot_is_immutable`. §9.4: the three Docker regressions, their offline twins, `test_flat_strategy_is_coverage_insufficient`, `test_last_bar_only_strategy_is_coverage_insufficient` and `test_active_cut_placement`. §9.5: the eight junction cases (release and runner sinks, parent/leaf, before/after construction). §9.6: `test_independence_requires_resolved_exposure` and its ten negative cases. All fixtures use synthetic bars and disposable zone layouts. No sealed or live data is used.

### 9.8 Mutation-kill requirement (completion condition)
Each new guard must have at least one test that **fails** when the guard alone is disabled. The implementer adds a test-only helper in the same test file that applies each mutation through in-memory `monkeypatch`, never by editing production files. The helper records the killing test id in the test module docstring table `MUTATION_KILLS`. At minimum:
- **§9.2:**
  - `_project` is called before the policy, embargo or field gates;
  - the refusal is raised with a chained cause;
  - the embargo check is removed.
- **§9.3:** the judge reads `sim_results` after the snapshot, and the exact-type gate accepts `dict` subclasses.
- **§9.4:**
  - active cuts are dropped, leaving default cuts only;
  - the coverage requirement in the runner is removed;
  - the coverage requirement in `_assess` is removed.
- **§9.5:**
  - the ancestor redirect check is removed;
  - the per-write identity re-check is removed;
  - `parents=True` is used.
- **§9.6:**
  - the resolver ignores `exposure_check_ref`;
  - the resolver skips the classification rows;
  - the resolver skips the candidate admission row;
  - the resolver accepts any `HISTORICAL_PASS` row.

Each mutant must make `uv run pytest tests/unit/test_zone_b_runner.py -q` exit non-zero. The reviewer re-runs these mutants independently. A surviving mutant is a MAJOR finding.

### 9.9 Unchanged invariants
UD-01 to UD-04 and AGENTS.md §4 are unchanged. The amendment does not touch the following, and does not relax any of them:
- the Attempt 2 code-hash, attempt-claim, private staging, frozen-permission, symbol and window, policy-schema, statistics and adjustment, position and drawdown boundary, and racing-judge guards;
- `perp:stress/robust_1` as the primary cost;
- the Zone B-only ledger.
No tolerance is relaxed and no fallback is added. Every unresolved state fails closed: refused, INVALID or HISTORICAL_PASS.

---

## 10. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T2_01` exit `0`, 교차 리뷰어(구현자와 다른 계열; Attempt 3은 §9.0 Q3) attestation 완료.
- (Attempt 3) §9.7 테스트 전부 PASS (Docker 포함, 미실행·skip 없음), §9.8 mutation-kill 표 완비.
