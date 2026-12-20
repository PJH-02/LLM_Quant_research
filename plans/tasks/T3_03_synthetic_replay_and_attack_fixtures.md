# Task Spec: T3_03 — Full-Pipeline Synthetic Replay (`PIPELINE_SMOKE_TEST`) & 6 Attack Capability Fixtures

## 1. Header Metadata
- **Task ID**: `T3_03`
- **Phase**: `P3`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1B_09, T2_04]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `true`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `09 §3.5b [E1 T06]` 및 `11 §13 [E1 P1-04]`에 따라 (1) 합성 Null(변동성 군집·fat tail·공통 요인 보존)과 합성 양성(약한 선형·비선형·비대칭·조건부 알파) DGP 생성기(`dgp.py`), (2) 관측→EDA→Card→Triage→Stage 0–3→선택 규칙→합성 hold-out까지 전 절차를 검증하는 **`full_pipeline_replay.py`**(`1~2회 = PIPELINE_SMOKE_TEST`), (3) **`11 §13` 6종 Attack Capability Fixture**를 구현한다.
- **정본 근거**: `06 §6`, `09 §0, §3.5b, §6 [F01·T06·P1-04]`, `11 §13`, `P14`, `T06`, `P1-04`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/synthetic/__init__.py`
  - `evaluation/synthetic/dgp.py`
  - `evaluation/synthetic/full_pipeline_replay.py`
  - `tests/attack_fixtures/` (`__init__.py`, `test_attack_capabilities.py`)
  - `tests/pipeline/test_synthetic_replay.py`
- **Read-Only References**:
  - `research/cycle/controller.py`
  - `06_attack_engine_v4_3_1.md`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`
  - `11_prompt_and_research_harness_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `evaluation/synthetic/dgp.py`
```python
def generate_null_garch_factor_panel(*, n_symbols: int = 12, n_bars: int = 2000, seed: int = 101) -> pl.DataFrame:
    """실제 자산명(BTCUSDT 등) 사용 금지 -> SYNTH_001..SYNTH_012, 가상 날짜(1900-01-01~ 또는 index ms) 사용.
    변동성 군집(GARCH) + t(5) fat tail + 공통 요인 + 구조 변화 포함 순수 Null DGP."""

def generate_positive_fixtures(*, seed: int = 202) -> dict[str, pl.DataFrame]:
    """약한 조건부 신호, horizon별 방향 반전, 2x2 조건부 상호작용, 신규 증분 피처 등 양성 합성 데이터셋."""
```

### 4.2 `evaluation/synthetic/full_pipeline_replay.py` (`T06`)
```python
@dataclass(frozen=True)
class ReplayReport:
    n_runs: int
    classification: Literal["PIPELINE_SMOKE_TEST", "REPEATED_FALSE_DISCOVERY_EXPERIMENT"]
    estimated_fdr: float | None     # n_runs <= 2 이면 반드시 None (추정 주장 금지!)
    leakage_detected_count: int
    ledger_complete: bool
    caveat_notice: str

def run_full_pipeline_replay(*, n_runs: int = 2, dgp_mode: Literal["null", "positive"] = "null", seed: int = 42, tmp_root: Path) -> ReplayReport:
    """T06 강제:
    - n_runs <= 2 -> classification='PIPELINE_SMOKE_TEST', estimated_fdr=None (절대 오발견률 숫자 미생성!)
    - n_runs >= 20 -> REPEATED_FALSE_DISCOVERY_EXPERIMENT."""
```

### 4.3 `tests/attack_fixtures/test_attack_capabilities.py` (`P1-04`, `11 §13`)
6종 선택 능력 픽스처:
1. `test_cap_01_detect_weak_conditional_signal`: 약한 조건부 신호 탐지 여부.
2. `test_cap_02_detect_horizon_direction_flip`: 단기 반전·중기 추세 등 horizon별 방향 전환 식별.
3. `test_cap_03_design_conflict_resolving_experiment`: 두 상충 연구자 가설을 가르는 판별 실험 설계 검증.
4. `test_cap_04_detect_regime_only_effect`: 특정 레짐에서만 존재하는 조건부 효과(`2×2` contrast) 탐지.
5. `test_cap_05_identify_incremental_data_value`: 신규 데이터의 기존 데이터 대비 증분 정보(`DATA_OPPORTUNITY`) 식별.
6. `test_cap_06_recognize_economically_equivalent_expressions`: 표현식만 다른 두 전략의 경제적 동치성(같은 메커니즘·유사 포지션 상관/태그) 식별.

---

## 5. Behavioral Invariants & Edge Cases
1. **`T06` 해석 왜곡 금지**: `n_runs <= 2` 실행에서 어떤 경로로도 `estimated_fdr` 숫자를 채우거나 `"FDR verified"` 같은 문구를 출력하지 않는다. 무조건 `PIPELINE_SMOKE_TEST` 분류와 `estimated_fdr = None`.
2. **실자산명·실날짜 오염 금지 (`09 §3.5b`)**: 합성 데이터에는 절대 `BTCUSDT`, `ETHUSDT`나 `2020~2026` 실제 거래일 문자열을 붙이지 않는다.
3. **고정 전략 Placebo와 선택 편향 대조 (`F01`, `09 §6`)**: 노이즈 데이터에서 선택된 winner가 same-spec placebo를 통과하더라도 full-pipeline replay가 선택 절차의 노이즈 취약성을 분리 보고함을 확인한다.
4. **수익성 미증명 명시**: `ReplayReport.caveat_notice`에 `"Synthetic replay/fixture pass does NOT prove live market profitability or actual FDR"`를 고정 포함한다.

---

## 6. Zero-Question Fallback Decisions
- Full-pipeline replay는 CI 속도 및 16GB RAM 제약을 고려해 `n_runs=1` 또는 `n_runs=2` smoke test를 기본 실행하며, Mock CLI가 절차(관측→EDA→Card→Triage→테스트)를 실제로 완주하도록 구성한다.

---

## 7. Required Tests (TDD First)
- `tests/attack_fixtures/test_attack_capabilities.py` (6종 전부)
- `tests/pipeline/test_synthetic_replay.py`:
  1. `test_smoke_replay_1_to_2_runs_classified_as_smoke_test_with_none_fdr`
  2. `test_synthetic_data_has_no_real_asset_names_or_dates`
  3. `test_null_winner_passes_same_spec_placebo_while_replay_flags_selection_bias`
- **[Attempt 3 추가 — §10 참조]** 위 3개 테스트와 6종 fixture는 최소 집합일 뿐이며 완료 조건이 아니다. Attempt 3은 다음을 추가로 **반드시** 포함한다(테스트 이름은 고정; `pytest -k`로 찾을 수 있어야 함):
  4. `test_run_validity_*` 계열 — §10.2 R1–R6 (run validity, stage stop, FDR 집계).
  5. `test_ledger_check_rejects_each_single_record_change` — §10.3 표의 L01–L37(L28a/b/c, L35 2종 포함) 각각을 `pytest.param(..., id="Lnn")`로 하나씩.
  6. `test_holdout_rule_*` 계열 — §10.4 H1–H4 (임계값 경계, 상태 독립 재계산).
  7. 기존 Attempt 1·2 테스트는 삭제·약화하지 않는다(§10.6).

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/attack_fixtures tests/pipeline/test_synthetic_replay.py -q
uv run python tools/dev_gate.py --task T3_03
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T3_03` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 5개 `owned_paths` 경로 완성, `dev_gate.py --task T3_03` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.

---

## 10. Mini-Spec Amendment (Attempt 3)

> **DAG change request**: none. `owned_paths` (incl. `policies/mandates/synthetic_replay_t3_03.yaml`) and `readonly_refs` are unchanged. Attempt 3 is implemented by `codex / gpt-6.2-sol` (openai; the DAG `fallback_agent`) on top of branch `PJH-02/t3-03-synthetic-replay`, and reviewed by `claude / claude-opus-5-5` (anthropic). `review_matrix.openai` already allows that reviewer, and `tools/review_attest.py` checks `reviewer_candidates` only when the implementer family equals the primary family, so no DAG edit is needed. §1's `Primary Agent` line describes Attempts 1–2 only.

This section is normative. Where it conflicts with §4–§7, it wins. It writes down the contract that grew during the Attempt 1 (`f7976fa`) and Attempt 2 (`dac91e7`) reviews. The Attempt 3 review judges against **§10 only**, plus the unchanged §1–§9. A finding outside §10 that the Attempt 2 review marked Closed cannot be raised again, unless the Attempt 3 diff regresses it.

### 10.1 Root cause (why two attempts passed their own tests and failed review)
1. The spec named 3 replay tests. The real contract (run validity, ledger reconciliation, hold-out semantics) was implied, so each attempt invented its own partial version.
2. Tests checked the outputs of the code under test (e.g. "the status says CONFIRMED, so count a discovery"). They did not recompute the expected value independently, so removing a check left the expectation and the result in agreement.
3. Fault coverage targeted the *first* place a failure shows (Stage 0, whole-table deletion, set equality). Late-stage failures, single-field forgeries and duplicates were never exercised, so the reviewer's single-check mutations survived.
4. Fix: every rule below has a fixed formula and a named negative test. The worker must also show that removing each check alone turns a named test red (§10.5).

### 10.2 Run validity, stage loop and the FDR estimate (Attempt 2 F1, F4, F5)

**Definitions.**
- *Verdict sequence of a card*: the ordered `VerdictRecord`s the shared `OwnStage0To3Judge` (or `_invalid` for a card that never executed) produced for that card version.
- *Stage loop rule (exact)*: stages run in the order 0, 1, 2, 3. The loop stops after the first verdict whose `decision is not VerdictDecision.ADVANCE`. An `INVALID` verdict has `decision is None` and therefore always stops the loop. The recorded stage sequence of a card is exactly `[0, 1, …, k]`, where `k` is the stage of that first non-ADVANCE verdict, or `3` if all four advanced. Every non-terminal verdict is `execution_status == VALID` and `decision == ADVANCE`.
- *Run failure*: a run has a failure for **every** verdict, at **any** stage of **any** card version in the run (first versions and refinements alike), whose `execution_status is ExecutionStatus.INVALID`. An `INVALID` hold-out (§10.4) is also a failure. Checking only `verdicts[0]` is a defect.
- *Failure record* (stored in `cycle_plans.payload_json.operational_failures`, sorted by `(card, stage)`):
  `{"card": "<card_id>:v<version>", "stage": 0|1|2|3|"HOLDOUT", "verdict_id": "<id>" | null, "failure_tags": [...]}`.
  `stage`, `verdict_id` and `failure_tags` are those of the INVALID verdict itself, not of `verdicts[0]`. For a hold-out failure: `stage = "HOLDOUT"`, `verdict_id = null`, and `failure_tags = [payload["failure_tag"]]`.
- `run_status = "OPERATIONAL_FAILURE"` if there is at least one failure record, else `"EVALUABLE"`.
- *Eligibility (UD-01)*: a card version is eligible only if its verdict sequence has length 4, every verdict is VALID and the Stage 3 verdict is `ADVANCE` (lifecycle `IS_EVALUATED` → recorded `FREEZE_PENDING`). Only an eligible version-1 card may be refined. Only an eligible card may be selected, frozen, evaluated on the hold-out, or included in the F01 diagnostic. A card with any INVALID or non-ADVANCE verdict is excluded from all of these. This holds in every run, including OPERATIONAL_FAILURE runs, whose other eligible cards still proceed normally.

**Required public seams** (added to `full_pipeline_replay.py`; the names are fixed so tests and the reviewer can call them without Docker):
```python
@dataclass(frozen=True)
class FailureRecord:
    card: str
    stage: int | Literal["HOLDOUT"]
    verdict_id: str | None
    failure_tags: tuple[str, ...]

@dataclass(frozen=True)
class RunOutcome:
    run_status: Literal["EVALUABLE", "OPERATIONAL_FAILURE"]
    failures: tuple[FailureRecord, ...]
    discovery: bool
    false_discovery: bool
    leakage_detected: int
    problems: tuple[str, ...]
    # __post_init__: run_status == "OPERATIONAL_FAILURE" iff failures;
    #                false_discovery implies discovery; leakage_detected >= 0 int.

def classify_run(
    verdict_sequences: Mapping[str, Sequence[VerdictRecord]],
    holdout_payload: Mapping[str, Any] | None,
) -> tuple[Literal["EVALUABLE", "OPERATIONAL_FAILURE"], tuple[FailureRecord, ...]]:
    """Run status from every verdict of every card plus the hold-out (rules above)."""

def aggregate_replay(
    outcomes: Sequence[RunOutcome], *, dgp_mode: Literal["null", "positive"]
) -> ReplayReport:
    """The only place a ReplayReport is built from runs. run_full_pipeline_replay must call
    it and must not compute estimated_fdr, notices or counts anywhere else."""
```
`_run_once` must build its `RunOutcome` through `classify_run`. `run_full_pipeline_replay` must return `aggregate_replay(outcomes, dgp_mode=dgp_mode)`.

**FDR formula (exact).** `n = len(outcomes)`, `E = [o for o in outcomes if o.run_status == "EVALUABLE"]`.
- `n <= 2`: `PIPELINE_SMOKE_TEST`, `estimated_fdr = None`, notice `smoke_notice(failed=n - len(E), runs=n)`.
- `n >= 20` and `len(E) >= 20`: `estimated_fdr = sum(o.false_discovery for o in E) / len(E)`, computed as a Python `float`. This equals the mean over evaluable runs of `V_r / max(R_r, 1)`, because each run freezes at most one card (`R_r ∈ {0, 1}`). The notice is `repeated_notice(evaluable=len(E), runs=n, mode=dgp_mode)` (the reported template).
- `n >= 20` and `len(E) < 20`: `estimated_fdr = None` (*withheld*). The notice is exactly the existing `_WITHHELD_TEMPLATE` text: `"<CAVEAT_NOTICE>. REPEATED_FALSE_DISCOVERY_EXPERIMENT: only {len(E)} of {n} runs were evaluable and at least 20 are required; estimated_fdr is withheld."`.
- Failed runs never enter the numerator or the denominator, whatever their `discovery` / `false_discovery` flags say.
- `leakage_detected_count = sum(o.leakage_detected for o in outcomes)` (all runs). `ledger_complete = all(not o.problems for o in outcomes)`.

**Required regressions** (`tests/pipeline/test_synthetic_replay.py`; no new Docker replay — use the real judge on synthetic weights/bars, and `aggregate_replay` / `classify_run` directly):

| ID | Test name | Setup | Must assert |
|---|---|---|---|
| R1 | `test_run_validity_late_stage2_invalid_gives_19_of_20_and_withholds` | Real `OwnStage0To3Judge` on a card that, uncorrupted, ends `[0,1,2,3]` with Stage 3 ADVANCE (control asserted in the same test). Then the same card with only the Stage 2 MVS bundle's `stage` field corrupted (monkeypatch the module's `run_mvs_bundle` reference) gives `VALID, VALID, INVALID(MVS_MALFORMED)`. `classify_run` on that sequence plus 19 synthetic EVALUABLE outcomes is fed to `aggregate_replay` with `n=20`. | Corrupted sequence stages `== [0,1,2]`. `classify_run` → `OPERATIONAL_FAILURE` with exactly one `FailureRecord(stage=2, failure_tags ⊇ {"MVS_MALFORMED"}, verdict_id=<the Stage 2 verdict id>)`. Report: `estimated_fdr is None`, and `caveat_notice == ` withheld text with `only 19 of 20`. |
| R2 | `test_run_validity_mixed_20_evaluable_plus_1_failure_is_exactly_one_twentieth` | 21 `RunOutcome`s: 20 EVALUABLE (exactly 1 with `false_discovery=True`) and 1 OPERATIONAL_FAILURE carrying `discovery=True, false_discovery=True`. | `estimated_fdr == 0.05` exactly (not `1/21`, not `2/21`). Reported notice with `20 evaluable runs of 21`. |
| R3 | `test_run_validity_pre_stage3_failure_is_never_refined_or_selected` | The R1 corrupted card as the **only** version-1 card (plus one REJECT-at-Stage-1 card), passed through the module's real assessment, refinement-parent and winner functions. | Exact stage sequences per card. Refinement parent `is None`. Winner `is None`. F01 diagnostic input excludes both cards. No `refine_card` invocation and no `REPLAY_FREEZE` / `HOLDOUT_EVALUATED` event are written to a tmp ledger. With the stop-at-first-non-ADVANCE removed, the test must fail (the card would reach Stage 3 ADVANCE). |
| R4 | `test_run_validity_every_stage_position_is_checked` | Parametrized: an INVALID at stage 0, 1, 2, 3 respectively, and an INVALID on a refinement child only. | Each case → OPERATIONAL_FAILURE with that verdict's stage, id and tags. |
| R5 | `test_run_validity_holdout_invalid_is_a_failure` | `classify_run` with all cards valid and a hold-out payload with `status="INVALID"`. | One `FailureRecord(stage="HOLDOUT", verdict_id=None, failure_tags=(<failure_tag>,))`. |
| R6 | `test_run_validity_aggregation_boundaries` | `aggregate_replay` with `n=20` at `len(E) = 0, 19, 20`. Also `n=2` with 0 and 1 failures, and `n=20` all evaluable with 0 false discoveries. | Withheld/None at 0 and 19. A float at 20. Smoke always None with `failed=` the failure count. `0.0` (a float, not None) when 20 are evaluable with no false discovery. |

`RunOutcome.__post_init__` violations, and `ReplayReport` guards (M9, closed), keep their existing tests.

### 10.3 Ledger reconciliation — canonical record set (Attempt 2 F2, F3, F7)

`verify_replay_ledger(ledger, campaign_id) -> list[str]` checks the record set below. Every problem string **starts with its code** in the form `"[Lnn] "` (or `"[Xnn] "` for checks kept from Attempt 2 without an L-code). Tests match on the code, never on free text. "Key" means `"<card_id>:v<version>"`. `RUN_STARTED` means the single `REPLAY_RUN_STARTED` payload.

| Record type | Required fields | Cross-references that must agree |
|---|---|---|
| `cards` row | `card_id`, `version`, `root_id`, `spec_hash`, parents (payload) | `spec_hash` == the single `SPEC_LOCKED` for that key. A version-1 card has no parents. A version `v>1` card has `card_id` and `root_id` equal to its parent's, and `version == parent.version + 1`. |
| `runs` row | `run_id`, `card_id`, `card_version`, `root_id`, `campaign_id`, `stage`, `spec_hash`, `execution_status` | Names an existing card. `root_id` == the card's. `spec_hash` == the card's. The card's stages are exactly `[0..k]` per §10.2. Every non-terminal run's verdict is VALID+ADVANCE, and the terminal one is non-ADVANCE or Stage 3. |
| `verdicts` row | `verdict_id`, `run_id`, `stage`, `execution_status`, `decision`, `payload_json` (a `VerdictRecord`) | Exactly one per run. Table columns `stage`, `execution_status`, `decision` == payload fields == the run's `stage` / `execution_status`. `payload.verdict_id` == row `verdict_id`. `payload.run_id` == row `run_id`. `payload.evidence_scope.{card_id, card_version, root_id, campaign_id, stage}` == the run's card, version, root, campaign and stage. |
| Lifecycle event (`FREEZE_PENDING`, `REJECTED`, `INVALID`, …) | `card`, `verdict_id`, `cycle_id` | Exactly one per card version. `state == lifecycle_after_verdict(terminal verdict)`, with `IS_EVALUATED` recorded as `FREEZE_PENDING`. `verdict_id` == the **terminal** verdict's `verdict_id`. `cycle_id` == the plan's. |
| `trials` row (executed card) | `trial_id`, `run_id`, `card_id`, `card_version`, `root_id`, `N_unique`, `N_hypothesis` | `trial_id` == key. `card_id` / `card_version` / `root_id` == the card's. `run_id` == the terminal run's. `N_unique == N_hypothesis == 1` iff the whole verdict sequence is VALID, else 0. |
| `MOCK_CLI_INVOCATION` `refine_card` | `inputs.parent`, `output.card` | `output.card.parents == [inputs.parent]` (exactly one). `inputs.parent` == the **exact eligible parent**: `min` by the selection key over eligible version-1 cards. The registered child card's parents == `[inputs.parent]`. Child `card_id`, `root_id` and `version` follow the `cards` rule. At most one call per run. |
| `REPLAY_FREEZE` / `REPLAY_NO_FREEZE` | `card`, `eligible`, `is_net_t`, `selection_rule` / `eligible` | Exactly one of the two. `eligible` == the set of FREEZE_PENDING keys. `card` == the selection-rule winner over eligible cards. `is_net_t` == the frozen card's terminal verdict `uncertainty.is_net_t`. NO_FREEZE only if `eligible` is empty. |
| `HOLDOUT_EVALUATED` | `card`, `window`, `status`. If `status ∈ {HOLDOUT_CONFIRMED, HOLDOUT_NOT_CONFIRMED}`: also `net_t` (finite float or null), `leakage_audit == "PASSED"`. If `status == "INVALID"`: `failure`, `failure_tag`. | `card` == the frozen card. `window` == `RUN_STARTED.windows.holdout`. Status follows §10.4 against `RUN_STARTED.holdout_t_min` (== 2.0). Exactly **one** per frozen card, counted as a multiset (`collections.Counter`). Zero when there is no freeze. |
| `cycle_plans` row | `run_status`, `operational_failures`, `discovery`, `false_discovery`, counts | `operational_failures` == the failure records §10.2 derives from the stored verdicts and hold-out (same cards, stages, verdict ids and tags). `run_status` follows from them. `discovery == (hold-out status == "HOLDOUT_CONFIRMED")`. `false_discovery == discovery and (RUN_STARTED.dgp_mode == "null" or family(frozen card spec) != POSITIVE_FIXTURE_TRUTH["weak_linear_alpha"]["mechanism_family"])`, recomputed from DGP truth and **not** read from the plan. |

**Named negative tests.** Each is a `pytest.param` of `test_ledger_check_rejects_each_single_record_change` and runs on a tmp_path copy of the existing module-scoped smoke ledgers (null smoke or positive smoke, whichever holds the record). Each asserts: (a) the unmodified copy verifies to `[]`; (b) after the **single** change, the result contains the listed code; (c) the source ledger's row counts and hashes are unchanged (no side effect on the fixture).

| ID | Single change | Expected code |
|---|---|---|
| L01 | Delete the frozen winner's `cards` row | `[L01]` |
| L02 | Change a `cards.spec_hash` | `[L02]` |
| L03 | Set a v2 card's parents to `["card_ghost:v1"]` | `[L03]` |
| L04 | Set a v2 card's parents to `[]` | `[L03]` |
| L05 | Change a v2 card's `root_id` | `[L04]` |
| L06 | Delete one non-terminal `runs` row | `[L05]` |
| L07 | Change a run's `root_id` | `[L06]` |
| L08 | Append a Stage 3 run after a Stage 1 REJECT | `[L07]` |
| L09 | Delete one `verdicts` row | `[L08]` |
| L10 | Change the winner's Stage 3 `verdicts.decision` column to REJECT | `[L09]` |
| L11 | Change only the payload `decision` | `[L09]` |
| L12 | Change the verdict payload `evidence_scope.card_id` to `card_ghost` | `[L10]` |
| L13 | Change the verdict payload `evidence_scope.card_version` | `[L10]` |
| L14 | Change the verdict payload `evidence_scope.root_id` | `[L10]` |
| L15 | Change the verdict `execution_status` column only | `[L11]` |
| L16 | Change the verdict payload `verdict_id` | `[L12]` |
| L17 | Duplicate a verdict for one run | `[L08]` |
| L18 | Set the FREEZE_PENDING event's `verdict_id` to `ghost` | `[L13]` |
| L19 | Point the lifecycle `verdict_id` at a non-terminal verdict of the same card | `[L13]` |
| L20 | Delete a lifecycle event | `[L14]` |
| L21 | Change the trial `card_id` to `card_ghost` | `[L15]` |
| L22 | Point the trial `run_id` at a non-terminal run | `[L16]` |
| L23 | Change `N_unique` of a valid trial to 0 | `[L17]` |
| L24 | Empty `refine_card` `output.card.parents` | `[L18]` |
| L25 | Set `refine_card` `inputs.parent` to an eligible card that is not the selection-key minimum | `[L19]` |
| L26 | Set `REPLAY_FREEZE.card` to an eligible non-winner | `[L20]` |
| L27 | Change `REPLAY_FREEZE.is_net_t` | `[L21]` |
| L28 | Remove `status`, then `net_t`, then `leakage_audit` from `HOLDOUT_EVALUATED` (3 params: L28a/b/c) | `[L22]` |
| L29 | Change hold-out `status` to `HOLDOUT_NOT_CONFIRMED` at net t ≥ 2.0 (positive smoke) | `[L23]` |
| L30 | Change hold-out `net_t` to `1.99` with status left at `HOLDOUT_CONFIRMED` | `[L23]` |
| L31 | Set `leakage_audit` to `"FAILED"` with a non-INVALID status | `[L24]` |
| L32 | Duplicate `HOLDOUT_EVALUATED` for the same card, with fresh event, sequence and idempotency ids | `[L25]` |
| L33 | Plan `discovery=false, false_discovery=true` (positive smoke) | `[L26]` |
| L34 | Plan `false_discovery=false` on a confirmed hold-out in a null ledger, built by an L30-style edit to `HOLDOUT_CONFIRMED` with net t ≥ 2.0 | `[L26]` |
| L35 | Drop one entry from `operational_failures`, or change its `stage` (2 params) | `[L27]` |
| L36 | Change the hold-out `window` | `[L28]` |
| L37 | Change `RUN_STARTED.holdout_t_min` to 1.0 | `[L29]` |

The worker may split or merge codes, but every row above must stay a distinct param whose asserted code is unique to the violated rule. A row that needs a record the smoke ledgers lack (e.g. a v2 card if no refinement happens at seed 42) must be built by appending the missing record to the tmp copy first. That pre-step must itself verify to `[]` before the single change. The L-row must not be skipped or dropped. Whole-table deletions and other Attempt 2 cases stay as they are.

### 10.4 Hold-out rule (Attempt 2 F6)
- Pre-registered threshold: `HOLDOUT_T_MIN = 2.0`. It is stored in `RUN_STARTED.holdout_t_min` before any card exists.
- Required pure seam: `decide_holdout(net_t: float | None, *, leakage_audit: Literal["PASSED", "FAILED"]) -> Literal["HOLDOUT_CONFIRMED", "HOLDOUT_NOT_CONFIRMED", "INVALID"]`. `_holdout` and the verifier must both use it.
  - `leakage_audit == "FAILED"` (or audit error, contract violation, sandbox failure) → `INVALID`, whatever `net_t` is.
  - else `net_t is not None and math.isfinite(net_t) and net_t >= 2.0` → `HOLDOUT_CONFIRMED`.
  - else → `HOLDOUT_NOT_CONFIRMED`.
- Tests (`tests/pipeline/test_synthetic_replay.py`). The threshold is written in the tests as the literal `2.0`, and one test asserts `replay.HOLDOUT_T_MIN == 2.0` and that the smoke ledgers' `RUN_STARTED.holdout_t_min == 2.0`:

| ID | Test name | Must assert |
|---|---|---|
| H1 | `test_holdout_rule_boundary` | `math.nextafter(2.0, 0)` → NOT_CONFIRMED. `2.0` → CONFIRMED. `math.nextafter(2.0, 3)` → CONFIRMED. Also `1.62123823188007` → NOT_CONFIRMED, `None` → NOT_CONFIRMED, `nan` → NOT_CONFIRMED, and `10.0` with audit FAILED → INVALID. |
| H2 | `test_holdout_rule_recomputed_independently_on_every_ledger` | For every `HOLDOUT_EVALUATED` in the smoke and repeated-experiment ledgers already built by the suite: expected status = `"INVALID"` if `leakage_audit != "PASSED"` or the record is INVALID, else (`"HOLDOUT_CONFIRMED"` if `net_t is not None and net_t >= 2.0` else `"HOLDOUT_NOT_CONFIRMED"`). The expected value is computed from `net_t` and the audit in the test body, never from the stored `status` or from `discovery`. Stored status, plan `discovery` and `false_discovery` must equal the recomputed values. The test also asserts that at least one hold-out below 2.0 was examined. If the seed-42 ledgers contain none, H1 and L30 still pin the rule, and the test states which run supplied the sub-threshold case or that none existed. |
| H3 | `test_holdout_rule_false_discovery_follows_dgp_truth` | Null: every confirmed hold-out counts as a false discovery. Positive: a confirmed hold-out counts as a false discovery iff the frozen family ≠ the truth family. Both cases recompute from the card spec. |
| H4 | `test_holdout_rule_threshold_removal_is_detected` | Documents that removing `and net_t >= 2.0` from `decide_holdout` makes H1 and L30 fail. The mutation is performed in the §10.5 run, not in the shipped test. |

No blanket "zero null discoveries" assertion is allowed on any seed (Attempt 2 F6).

### 10.5 Single-check-removal table (required in the worker report)
The Attempt 3 worker report (the PR or commit body, or `scratch/T3_03_attempt3_report.md` if the orchestrator provides it, outside `owned_paths`; it is not a review file) must contain a table covering **every** rejection or validity check in `evaluation/synthetic/full_pipeline_replay.py`, `evaluation/synthetic/dgp.py`, `verify_replay_ledger`, `ReplayReport` / `RunOutcome` / `FailureRecord` guards, and each gate in the six attack fixtures. A check means every `raise`, every `problems.append`, every branch that yields `INVALID` / `OPERATIONAL_FAILURE` / `None`, and every boolean gate in a fixture classifier.

| # | Check (`file:function` + condition) | Killing test (pytest node id) | Specific error asserted (exception type + message/code) | Side-effect assertion |
|---|---|---|---|---|

Rules:
1. The worker actually removes each check alone (in-memory monkeypatch or a scratch copy, never committed), runs the killing test, and records that it turned red. Claimed-but-unrun mutations are forbidden (CLAUDE.md §3).
2. A check whose removal leaves every test green is a **MAJOR** in the Attempt 3 review. The reviewer will sample from the table and also try checks missing from it.
3. Two checks guarding the same condition (so that neither removal alone goes red) must be merged into one check, or each must get a distinct reachable input and test.
4. Deleting or weakening an existing check to make it "unreachable" or to shorten the table is forbidden. Every check present at Attempt 2 (`34a24e1`) must still exist, or be replaced by a stricter one named in the table.
5. The side-effect column states what the test proves was **not** written: `tmp_root` left empty for configuration errors; no `refine_card` / `REPLAY_FREEZE` / `HOLDOUT_EVALUATED` for selection checks; the fixture ledger unchanged for verifier checks; no report object for report guards; no leftover `quant-os` container for sandbox checks.
6. All tests use `tmp_path` (or module-scoped tmp dirs) and synthetic SYNTH data only. No real symbols, real dates, sealed data or external repositories.

### 10.6 Scope guard
- UD-01..UD-04 and AGENTS.md §4 stay intact. No guard is relaxed, and no tolerance is loosened. No `SIGNAL_POOL` / `NEAR_MISS`-style preservation of rejected or invalid cards. No submission or live path.
- Items the Attempt 2 review marked Closed are not reopened or rewritten beyond what §10.2–§10.4 require: M1, M2, M5, M6, M7, M8, M9, MINOR (analytical centering), NIT (trusted host audit mode), and the Option A synthetic-mandate conditions (separate synthetic mandate and campaign, fictional 1900–1903 windows, budgets 8/4, refinement cap 2, EDA cap 3, C1 mandate byte-identical). Their tests stay and stay green.
- M3 and M4 (Partial) are closed by §10.2 and §10.3 respectively.
- No new full Docker replay may be added. New regressions run at function level or on tmp copies of ledgers the suite already builds. The full `tests/attack_fixtures tests/pipeline/test_synthetic_replay.py` run currently takes about 4–5 minutes and must stay at or below about 6 minutes on the host. Docker stays limited to `--memory=3g --cpus=2 --pids-limit=128 --network none --read-only`.
- §8 commands and the §9 DoD are unchanged. Additional DoD: every §10.2 R-test, §10.3 L-param and §10.4 H-test is present and green, and the §10.5 table is in the worker report.
