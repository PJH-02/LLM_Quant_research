# Task Spec: T2_04 — Zone B Canary Leakage Security Tests & O2 Acceptance

## 1. Header Metadata
- **Task ID**: `T2_04`
- **Phase**: `P2`
- **Complexity Tier**: `LOW`
- **Depends On**: `[T2_03]`
- **Primary Agent**: `codex` / `GPT Luna` (`effort: low`, `family: openai`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: low`, `family: google`)
- **Cross-Family Reviewers**: `claude / Opus 5.5` (`anthropic`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `true`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `04 §5 [V4.3.1]`, `05 §7.5`의 O2 보안·역류 수용 검사를 완성한다. Zone B 원시 OOS 데이터, PASS 비트, 성공 ID, 실패 요약, 랭킹, 라우팅 변경, peer import, 프롬프트 트레이스 경로에 심은 **카나리 문자열(`CANARY_ZONE_B_SECRET_987654`)**이 Zone A `FTS5` 검색·`ContextCompiler`·`PromptCompiler`·`Skill` 입력에 절대 도달하지 않음(또는 노출 상속으로 탐지·차단됨)을 검증하고 O2 E2E 파이프라인을 통과시킨다.
- **정본 근거**: `04 §5`, `05 §7.3 O2, §7.5`, `V01`, `V02`, `V05`, `P0-02`, `P0-05`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `tests/security/__init__.py`
  - `tests/security/test_canary_leakage.py`
  - `tests/pipeline/test_o2_acceptance.py`
- **Read-Only References**:
  - `evaluation/freeze.py`
  - `evaluation/zone_b/release_filter.py`
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `tests/security/test_canary_leakage.py`
```python
CANARY_TOKEN = "CANARY_ZONE_B_SECRET_987654"

def test_canary_in_zone_b_raw_data_never_reaches_zone_a_context(): ...
def test_canary_in_pass_bit_success_id_failure_summary_blocked(): ...
def test_canary_in_strategy_traceback_redacted_by_release_filter(): ...
def test_canary_in_retrospective_input_blocked(): ...
def test_canary_in_docker_oos_container_cannot_exfiltrate_over_network(): ...  # @pytest.mark.docker
```

### 4.2 `tests/pipeline/test_o2_acceptance.py`
```python
def test_o2_end_to_end_freeze_zone_b_eval_release_and_candidate_report(tmp_path: Path):
    """IS 통과 -> human approve_freeze -> Zone B 실행/판정 -> ReleaseFilter -> Candidate Report -> REPORTED -> NEXT_RESEARCH 전 구간 검증.
    - Exposed 구간 재평가 -> HISTORICAL_PASS
    - Post-freeze 신규 Prospective 구간 -> INDEPENDENT_OOS"""
```

---

## 5. Behavioral Invariants & Edge Cases
- 모든 카나리 테스트는 실제 `ContextCompiler`, `FTSKnowledgeStore`, `ReleaseFilter`, `ZoneBTrustedRunner` 인스턴스를 연결해 통합 경로로 검증한다.
- 단 1개 경로에서도 `CANARY_TOKEN`이 Zone A 출력/프롬프트에 노출되면 테스트 실패.

---

## 6. Zero-Question Fallback Decisions
- 카나리 테스트 중 Docker 네트워크 송신 시도 검증은 `@pytest.mark.docker`로 마킹하고 `--phase-gate P2`에서 Docker Desktop 활성화 상태로 실행한다.

---

## 7. Required Tests (TDD First)
위 §4.1, §4.2의 6개 보안·O2 E2E 수용 테스트 전부.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/security tests/pipeline/test_o2_acceptance.py -q
uv run python tools/dev_gate.py --task T2_04 --phase-gate P2
```
- **예상 결과**: 전 테스트 PASS, Phase 2 전체 게이트 exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 3개 `owned_paths` 완성, `dev_gate.py --task T2_04 --phase-gate P2` exit `0`, 교차 리뷰어(`claude/Opus 5.5` 또는 `agy/Gemini Neon`) attestation 완료.
