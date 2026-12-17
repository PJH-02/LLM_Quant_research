# Task Spec: T1B_02 — 3-Pool Knowledge Atoms & SQLite FTS5 Search Store

## 1. Header Metadata
- **Task ID**: `T1B_02`
- **Phase**: `P1B`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T0_03]`
- **Primary Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: Vector DB 없이 **SQLite FTS5 + 3-Pool 정형 원자(Pool A 학술, Pool B 실무 크래프트 B01~B14, Pool C 제도/시계)**를 색인·검색하고(`D-07`, `R-08`), `policies/doc_manifest.yaml`(`D04`)에 따라 **Archive·Changelog·History의 색인 유입을 원천 차단**하는 지식 저장소(`research/knowledge/`)와 초기 코퍼스(`knowledge/`)를 구축한다.
- **정본 근거**: `00 §7`, `04 §2`, `06 §2`, `08 §2`, `D-07`, `D-09`, `R-08`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `research/knowledge/__init__.py`
  - `research/knowledge/fts_store.py`
  - `research/knowledge/atom_loader.py`
  - `knowledge/atoms/` (`pool_a_initial.yaml`, `pool_b_practitioner.yaml`, `pool_c_crypto_clock.yaml`)
  - `knowledge/corpus/` (`corpus_manifest.yaml`)
  - `policies/mechanism_families.yaml`
  - `tests/unit/test_knowledge_fts5.py`
- **Read-Only References**:
  - `policies/doc_manifest.yaml`
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`
  - `06_attack_engine_v4_3_1.md`
  - `C:\Users\박제형\Desktop\crypto_research\docs\legacy_tips\다양한 알파 팁.md` (Read-Only)

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/mechanism_families.yaml`
초기 통제 어휘 목록(`forced_flow_reversal`, `funding_carry_dislocation`, `cross_asset_lead_lag`, `liquidity_absorption`, `session_clock_transition`, `volatility_regime_shift`, `correlation_breakdown`, `cross_sectional_momentum_reversal`, `missing_response_lag`, `structural_tick_regime`) + `proposed_new` 승인 워크플로 스키마.

### 4.2 `knowledge/atoms/` (초기 시드 3-Pool 원자 카드)
- `pool_a_initial.yaml`: `06 §2.2` 규격(모든 원자에 `claim_type`, `source_locator`, `evidence_scope`, `transfer_status`, `contradictory_evidence`, `is_public_literature`, `(A,C,E,B,T,F)`, `return_source`)을 갖춘 5~8개 학술 원자(예: Haddad et al. `M-FORCED-FLOW-001`, Nagel `M-LIQ-PROV-002`, Moreira & Muir `M-VOL-MANAGED-003`, Asness et al. `M-CARRY-004`, Cheng & Madhavan `M-LEV-ETF-005`).
- `pool_b_practitioner.yaml`: `06 §2.3`의 `B01`~`B14` 연산자 14종(`claim_type: practitioner_heuristic`).
- `pool_c_crypto_clock.yaml`: Binance 8h 펀딩 정산(00:00/08:00/16:00 UTC), 상폐·유지증거금·틱사이즈 제도 해부도.
- `knowledge/corpus/corpus_manifest.yaml`: 실무 면담 4종(`crypto_research/docs/legacy_tips/` 경로 참조 — 동일 면담 필기+녹취는 한 `source_family`로 묶어 이중 증거 금지) + 핵심 논문 5~8편 등록(`D-09`).

### 4.3 `research/knowledge/atom_loader.py` & `fts_store.py`
```python
class KnowledgeAtom(BaseModel):
    atom_id: str
    pool: Literal["A", "B", "C"]
    name: str
    claim_type: Literal["documented_fact", "theoretical", "empirical_finding", "practitioner_heuristic", "ai_inference"]
    source_locator: str
    source_family: str
    evidence_scope: dict[str, Any]
    transfer_status: Literal["untested", "dev_supported", "contested", "refuted_in_scope", "SUSPECT"]
    contradictory_evidence: list[str]
    is_public_literature: bool
    body_text: str
    raw_payload: dict[str, Any]

class ArchiveIndexingForbiddenError(PermissionError): ...

class FTSKnowledgeStore:
    def __init__(self, db_path: Path, doc_manifest_path: Path) -> None: ...
    def initialize(self) -> None:
        """SQLite FTS5 가상 테이블(atoms_fts, dev_notes_fts) 생성."""
    def index_atoms(self, atoms: list[KnowledgeAtom], *, source_path: Path) -> int:
        """doc_manifest.yaml에서 research_indexable == False 또는 ARCHIVE/ACTIVE_SPEC 경로면 ArchiveIndexingForbiddenError 발생."""
    def search(self, query: str, *, pool: str | None = None, limit: int = 10, public_only_for_wq: bool = False) -> list[dict[str, Any]]: ...
    def update_transfer_status_suspect(self, atom_ids: list[str], reason: str) -> None: ...
```

---

## 5. Behavioral Invariants & Edge Cases
1. **Archive/History/Changelog 색인 물리 차단 (`D04`, `00 §7`)**:
   - `index_atoms` 또는 문서 색인 메서드가 `doc_manifest.yaml`상 `ARCHIVE` / `ACTIVE_SPEC` 경로(`V4.3.1_Canonical_Research_OS.md`, `archive_v4_1/`, `history/`, `A_appendix_*`, `10_changelog_*`, `V4.3.1_Freeze_Report.md`)를 받으면 즉시 `ArchiveIndexingForbiddenError`를 발생시킨다.
2. **인용·출처 및 증거 수준 필수 (`06 §2.1`)**: `claim_type`과 `source_locator`가 비어 있는 원자는 `atom_loader`가 로드 거부(`SchemaValidationError`).
3. **동일 면담 중복 방지 (`04 §2`)**: `source_family` 필드로 필기와 Q&A 녹취(`퀀트선만` + `퀀트팀선만 Q&A`)가 동일 출처 가족임을 검색 메타데이터에 명시한다.
4. **Prompt Injection 방어**: 검색 결과 문자열은 순수 데이터 JSON/딕셔너리로만 반환하며 `data_only_untrusted: true` 플래그를 붙인다.
5. **WQ 분리 (`public_only_for_wq=True`)**: `pool == "A"` AND `is_public_literature == True` AND Own 필드 부재 원자만 반환.

---

## 6. Zero-Question Fallback Decisions
- Windows SQLite FTS5 토큰화는 `unicode61` 토크나이저를 사용해 영문·한글 혼용 키워드 검색이 추가 확장 모듈 없이 동작하도록 한다.
- FTS5 매치 시 특수문자(`-`, `:`, `*`, `"`)가 쿼리 오류를 유발하지 않도록 검색어 전처리(`_sanitize_fts_query`)를 내장한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_knowledge_fts5.py`
1. `test_load_initial_pool_a_b_c_atoms`: 실제 `knowledge/atoms/*.yaml` 3-Pool 전체 로드 및 스키마 유효성 검증 (`B01`~`B14` 포함).
2. `test_fts5_search_finds_relevant_atoms_and_sanitizes_query`: `"forced liquidation"` 및 `"호가 단위"` 검색 정상 동작, 특수문자 쿼리 무오류 확인.
3. `test_archive_path_rejected_by_indexer`: `archive_v4_1/foo.md` 또는 `V4.3.1_Canonical_Research_OS.md` 색인 시도 시 `ArchiveIndexingForbiddenError` 발생 확인.
4. `test_public_only_for_wq_excludes_own_and_practitioner_notes`: `public_only_for_wq=True` 시 `Pool B` 및 비공개 자료 제외 확인.
5. `test_suspect_transfer_status_propagation`: `update_transfer_status_suspect` 호출 시 상태 전이 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_knowledge_fts5.py -q
uv run python tools/dev_gate.py --task T1B_02
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1B_02` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 7개 `owned_paths` 완성, `dev_gate.py --task T1B_02` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 발급.
