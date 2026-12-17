# Task Spec: T3_06 — Private Git Exchange Export/Import, Commit-Reveal, FTS5 Matcher & ACL Gate

## 1. Header Metadata
- **Task ID**: `T3_06`
- **Phase**: `P3`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T2_02, T1A_02]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `07 §2–4, §6` 및 `UD-02` 정본에 따라 (1) Own/WQ 분리 비공개 교환 Git 저장소용 **Immutable `ResearchExport` 빌더(`exporter.py`)**(`evaluation_accounting` 전체 포함), (2) **Commit-Reveal 공통 과제 프로토콜(`commit_reveal.py`)**, (3) 검증 실패 격리(quarantine)·시크릿/봉인 차단·**중첩 표본/시행 합산/`evidence_warnings` 자동 부착 임포터(`importer.py`)**, (4) **태그→spec hash→FTS5 Matcher MVP(`fts_matcher.py`, `D-07`)**, (5) **솔로 파일럿 우선 / 외부 참여자 권리 합의 ACL 게이트(`policies/peer_acl.yaml`)**를 구현한다.
- **정본 근거**: `04 §3`, `07 §2–4, §6`, `UD-02`, `D-07`, `D-20`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `collaboration/schema/__init__.py`
  - `collaboration/schema/export_models.py`
  - `collaboration/export/__init__.py`
  - `collaboration/export/exporter.py`
  - `collaboration/export/commit_reveal.py`
  - `collaboration/ingest/__init__.py`
  - `collaboration/ingest/importer.py`
  - `collaboration/matcher/__init__.py`
  - `collaboration/matcher/fts_matcher.py`
  - `policies/peer_acl.yaml`
  - `tests/unit/test_collaboration.py`
- **Read-Only References**:
  - `evaluation/exposure.py`
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`
  - `07_collaboration_models_and_shared_data_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/peer_acl.yaml`
```yaml
schema_version: "1.0"
mode: "SOLO_INDEPENDENT_SESSIONS"   # SOLO_INDEPENDENT_SESSIONS | MULTI_RESEARCHER
external_peers_charter_signed: false
allowed_solo_nodes: ["node_a", "node_b"]
external_peers: []                  # charter_signed: true 전까지 외부 peer import/export 거부
repos:
  own_exchange_dir: "C:/QuantResearchOS/exchange/own-research-exchange"
  wq_exchange_dir: "C:/QuantResearchOS/exchange/wq-research-exchange"
```

### 4.2 `collaboration/schema/export_models.py`
`07 §3` 정본 `ResearchExport` 전체 필드 + `UD-02` `evaluation_accounting` (`hypothesis_root_id`, `strategy_lineage`, `dataset_manifest_id`, `periods_used`, `windows`, `window_exposed_before_evaluation`, `search_trials_total`, `evaluation_count`, `evaluation_policy_version`, `cohort_id`, `evidence_scope`, `evidence_class`, `parent_ids`, `peer_records_referenced`, `peer_evaluation_info_used`, `selection_bias_adjustment`, `statistical_limitations`, `evidence_warnings`).

### 4.3 `collaboration/export/exporter.py` & `commit_reveal.py`
```python
def export_research_record(record: ResearchExport, *, exchange_root: Path, acl_path: Path) -> Path:
    """1. peer ACL 및 namespace 분리(OWN_DEV vs WQ_COMMERCIAL) 검증.
    2. secret / Zone B sealed / API key 패턴 스캔 후 존재 시 ExportBlockedError.
    3. <exchange_root>/export/<researcher_id>/<run_id>_v<n>.json 으로 immutable append-only 쓰기 (타인 파일 덮어쓰기 금지)."""

def commit_challenge_hashes(researcher_id: str, challenge_id: str, card_hashes: list[str], *, exchange_root: Path) -> Path: ...
def reveal_and_verify_challenge(commit_file: Path, revealed_cards: list[dict[str, Any]]) -> tuple[bool, float]:
    """해시 일치 여부 및 아이디어 중복/일치율 산출."""
```

### 4.4 `collaboration/ingest/importer.py` & `collaboration/matcher/fts_matcher.py`
```python
class PeerImporter:
    def __init__(self, acl_path: Path, ledger: AppendOnlyLedger, exposure_graph: ExposureGraph, quarantine_dir: Path) -> None: ...
    def import_peer_file(self, peer_json_path: Path, *, active_namespace: Literal["OWN_DEV", "WQ_COMMERCIAL"]) -> tuple[bool, dict[str, Any]]:
        """1. schema/hash/namespace 일치 검증 실패 시 quarantine_dir 이동.
        2. external_peers_charter_signed == False 상태에서 허용되지 않은 외부 researcher_id 거부.
        3. Idempotency key (namespace+researcher+run+version) 중복 무시.
        4. UD-02 경고 자동 계산:
           - 동일 시장/기간/종목 겹침 -> OVERLAPPING_MARKET_SAMPLE
           - peer 평가 결과 활용 시 -> SHARED_EVALUATION_EXPOSURE + 노출 상속
           - 전체 네트워크 시행 수 불명 시 -> UNKNOWN_NETWORK_TRIAL_COUNT
           - CROSS_RESEARCH_MULTIPLE_TESTING, POST_SELECTION_COMPARISON."""

class FTSPeerMatcher:
    def match(self, card: HypothesisCard, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """D-07 MVP 순서: 1. mechanism/input/time/action/falsification tags -> 2. canonical spec hash -> 3. SQLite FTS5.
        LLM semantic matching 미구현(Deferred). 반환 라벨: exact_duplicate | variant | same_mechanism | contradictory | unrelated."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **외부 동료 ACL 게이트 (`Q9`, `07 §6`)**: `external_peers_charter_signed: false` 상태에서는 오직 `allowed_solo_nodes` (`node_a`, `node_b`) 간 파일 교환만 허용되며 미등록 외부 연구자 파일은 거부·격리한다.
2. **타인 파일 덮어쓰기 0건**: 동일 `(researcher_id, run_id, version)` 이미 존재 시 덮어쓰지 않고 오류 또는 `supersedes` 새 버전으로만 작성한다.
3. **시크릿·봉인 데이터 Export 차단**: `password`, `fernet`, `cookie`, `ZONE_B_SEALED`, `ALPHA_UNSEAL` 등 민감 패턴 포함 시 Export 즉시 차단.
4. **Own ↔ WQ 교차 Export/Import 차단**: `OWN_DEV` 저장소에 `WQ_COMMERCIAL` 레코드를 넣거나 반대로 임포트하려 하면 즉시 거부.
5. **태그만으로 독립성 복구 불가 (`UD-02`)**: `importer.py`가 생성하는 모든 peer 참조 결과에는 `independence_restored_by_warnings: False`와 함께 해당 `evidence_warnings`가 강제 부착된다.

---

## 6. Zero-Question Fallback Decisions
- `PeerImporter`의 네트워크 시행 수(`network_trials_sum`)는 확인 가능한 peer `search_trials_total`의 합 + `has_unknown_peers: True` 플래그(`UNKNOWN` 표기, `03 §5.1`)를 반환한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_collaboration.py`
1. `test_solo_pilot_allows_node_a_node_b_but_blocks_unapproved_external_peer`: `charter_signed=false`에서 `peer_ext` 차단, `node_a`/`node_b` 허용.
2. `test_export_rejects_secrets_and_never_overwrites_existing_file`: 시크릿 포함 및 중복 경로 덮어쓰기 거부 확인.
3. `test_import_attaches_ud02_evidence_warnings_and_inherits_exposure`: 겹치는 기간 peer 결과 임포트 시 `SHARED_EVALUATION_EXPOSURE`, `OVERLAPPING_MARKET_SAMPLE`, `UNKNOWN_NETWORK_TRIAL_COUNT` 부착 확인.
4. `test_corrupted_import_moved_to_quarantine`: 잘못된 스키마/해시 불일치 파일이 `quarantine_dir`로 격리됨 확인.
5. `test_commit_reveal_verifies_hashes_and_computes_overlap`: commit 후 원문 공개 시 해시 일치 검증.
6. `test_fts_matcher_mvp_classifies_exact_duplicate_and_same_mechanism`: 태그+해시+FTS5 매칭 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_collaboration.py -q
uv run python tools/dev_gate.py --task T3_06
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T3_06` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 11개 `owned_paths` 완성, `dev_gate.py --task T3_06` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.
