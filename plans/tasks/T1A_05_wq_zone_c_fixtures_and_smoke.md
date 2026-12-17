# Task Spec: T1A_05 — WQ Zone C Fixtures & W0->W0.5->W1 E2E Smoke Suite

## 1. Header Metadata
- **Task ID**: `T1A_05`
- **Phase**: `P1A`
- **Complexity Tier**: `LOW`
- **Depends On**: `[T1A_03, T1A_04]`
- **Primary Agent**: `codex` / `GPT Luna` (`effort: low`, `family: openai`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: low`, `family: google`)
- **Cross-Family Reviewers**: `claude / Opus 5.5` (`anthropic`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `11 §10/§13`의 WQ 검수 시나리오(필드·타입 불일치, 제출 호출 불가, `PENDING`/`ERROR`/fallback `SUBMITTABLE` 거부, 다계정 Tier-1→Tier-2 RC 라우팅, 수동 `SUBMITTED` append-only 기록)를 검증하는 Zone C 전용 픽스처 및 W0→W0.5→W1 E2E 파이프라인 스모크 테스트를 구현한다.
- **정본 근거**: `05 §7.5`, `06 §8`, `11 §13 [UD-04]`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `tests/fixtures/wq/` (픽스처 JSON/YAML 파일들)
  - `tests/pipeline/test_wq_zone_c_smoke.py`
- **Read-Only References**:
  - `silos/worldquant/w05_baseline.py`
  - `silos/worldquant/w1_seeder.py`
  - `11_prompt_and_research_harness_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `tests/fixtures/wq/`
- `mock_wqb_responses.json`: Tier-1 통과 알파, `PENDING` 보류 응답, `ERROR` 응답, `PASS 6 capping` fallback 응답, `CORR_BLOCKED` 응답, `SUBMITTABLE` 전체 PASS 응답, 미등록 필드 오류 응답.
- `public_pool_a_sample.yaml`: WQ용 공개 Pool A atom 3건 + Own 오염 차단 테스트용 금지 atom 1건.

### 4.2 `tests/pipeline/test_wq_zone_c_smoke.py`
```python
def test_w0_static_and_runtime_nosubmit_gate(): ...
def test_w05_to_w1_full_round_with_two_tier_routing(tmp_path: Path): ...
def test_wq_field_type_mismatch_rejected_before_sim(tmp_path: Path): ...
def test_manual_submit_and_append_only_immutability(tmp_path: Path): ...
```

---

## 5. Behavioral Invariants & Edge Cases
- 모든 픽스처는 오프라인에서 외부 네트워크·실계정 없이 100% 결정론적으로 실행된다.
- Zone C SQLite 원장은 `tmp_path/zone_c/zone_c_ledger.sqlite`에 생성하며 테스트 내에서도 Zone A 경로 접근이 차단됨을 재확인한다.
- W1 시더 → W0.5 베이스라인 시드 투입 → Tier-1 `standard` 계정 시뮬 → Tier-2 `research_consultant` 계정 `check_alpha` → `SUBMITTABLE` 보고서 생성 → 사용자 수동 `SUBMITTED` 기록까지 전 구간이 단절 없이 연결되어야 한다.

---

## 6. Zero-Question Fallback Decisions
- `tests/pipeline/__init__.py`가 필요할 경우 이 테스트 모듈은 패키지 import 없이 `pytest` 파일로 단독 발견되므로 `__init__.py` 생성 없이 작성한다 (`T1A_05` `owned_paths` 준수).

---

## 7. Required Tests (TDD First)
파일: `tests/pipeline/test_wq_zone_c_smoke.py`
1. `test_w0_static_and_runtime_nosubmit_gate`: 전체 저장소 AST 스캔에서 금지 WQB 모듈 import 및 `submit_alpha` 호출 부재 확인.
2. `test_w05_to_w1_full_round_with_two_tier_routing`: W1 지식 시딩 + W0.5 baseline 라운드 실행 시 Tier-1(`standard`) → Tier-2(`research_consultant`) → `SUBMITTABLE` 리포트 생성 및 `SUBMITTED` 수동 기록 검증.
3. `test_wq_field_type_mismatch_rejected_before_sim`: 잘못된 필드/타입 시드 시뮬레이션 전 단계 거부 확인.
4. `test_pending_error_fallback_blocked_from_submittable`: `CHECKS_PENDING`, `CHECK_UNVERIFIED` 상태가 보고서/상태 머신에서 절대 `SUBMITTABLE`로 승격되지 않음 확인.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/pipeline/test_wq_zone_c_smoke.py -q
uv run python tools/dev_gate.py --task T1A_05 --phase-gate P1A
```
- **예상 결과**: 전 테스트 PASS, Phase 1A 전체 게이트 exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 2개 `owned_paths` 경로 완성, `dev_gate.py --task T1A_05 --phase-gate P1A` exit `0`, 교차 리뷰어(`claude/Opus 5.5` 또는 `agy/Gemini Neon`) attestation 발급.
