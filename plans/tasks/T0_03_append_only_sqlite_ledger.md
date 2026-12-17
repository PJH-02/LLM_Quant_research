# Task Spec: T0_03 — Append-Only SQLite Ledger & Windows `msvcrt` File Lock

## 1. Header Metadata
- **Task ID**: `T0_03`
- **Phase**: `P0`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T0_02]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: Zone별(Zone A / Zone B / Zone C)로 물리 분리되는 **Append-Only SQLite 원장(`registry/ledger.py`)**, 11+2 테이블군 DDL(`001_init.sql`), 그리고 `crypto_research/registry.py` 검증 패턴을 계승한 Windows `msvcrt.locking` / POSIX `fcntl.flock` 기반 크로스 플랫폼 파일 락(`core/file_lock.py`)을 구현한다.
- **정본 근거**: `03 §7`, `04 §2`, `05 §3–4`, `09 §5`, `UD-01`, `UD-02`, `UD-04`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `core/file_lock.py`
  - `registry/ledger.py`
  - `registry/migrations/001_init.sql`
  - `tests/unit/test_ledger.py`
- **Read-Only References**:
  - `core/contracts.py`
  - `core/schemas.py`
  - `05_architecture_and_migration_v4_3_1.md`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `core/file_lock.py`
```python
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

@contextmanager
def exclusive_file_lock(lock_path: Path, timeout_sec: float = 10.0, poll_interval: float = 0.05) -> Iterator[None]:
    """Windows에서는 msvcrt.locking(LK_NBLCK) 재시도, POSIX에서는 fcntl.flock(LOCK_EX | LOCK_NB) 사용."""
```

### 4.2 `registry/migrations/001_init.sql`
11개 핵심 테이블군 + WQ/예산 테이블 (모두 `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;` 적용):
1. `events` (append-only 범용 이벤트 로그, `event_id PK`, `idempotency_key UNIQUE`, `zone`, `event_type`, `payload_json`, `created_at_utc`)
2. `mandates`
3. `cycle_plans`
4. `observations`, `eda_requests`, `eda_queries`, `data_opportunities`
5. `cards` (`card_id PK`, `version`, `root_id`, `lifecycle_state`, `spec_hash`, `payload_json`)
6. `runs`, `trials` (`N_raw`, `N_unique`, `N_hypothesis`)
7. `verdicts`, `scope_verdicts`, `cohorts`
8. `exposures`, `artifact_refs`, `evidence_warnings`
9. `lessons`, `map_cells`, `map_cells_history`
10. `budget_reservations`, `prompt_jobs`
11. `wq_checks`, `wq_submission_history` (수동 `SUBMITTED` 이력 append-only)
12. `skill_proposals`, `knowledge_atoms_meta`
- **SQLite Immutable Trigger**: 아래 테이블 모두에 `BEFORE UPDATE` 및 `BEFORE DELETE` 트리거로 `SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden')` 설치:
  `events`, `runs`, `trials`, `verdicts`, `scope_verdicts`, `exposures`, `lessons`, `map_cells_history`, `budget_reservations`, `wq_checks`, `wq_submission_history`, `prompt_jobs`.
- **View**: `process_stats_view` (`route`, `operator`, `model_manifest`, `skill_version`, `context_mode`별 집계).
- 정정은 UPDATE가 아니라 `supersedes_event_id`를 가진 새 행 INSERT로만 기록한다.

### 4.3 `registry/ledger.py`
```python
class AppendOnlyLedger:
    def __init__(self, db_path: Path, zone: ZoneId) -> None: ...
    def initialize(self) -> None: ...
    def append_event(self, event: LedgerEvent) -> str: ...
    def insert_record(self, table: str, record: dict[str, Any], *, idempotency_key: str | None = None) -> int: ...
    def query_events(self, *, table: str = "events", filters: dict[str, Any] | None = None, limit: int = 500) -> list[dict[str, Any]]: ...
    def get_card_refinement_count(self, root_id: str, campaign_id: str) -> int: ...
    def append_wq_manual_submit(self, record: WQManualSubmitRecord) -> str: ...
```
- **Zone 검증**: `AppendOnlyLedger`는 초기화 시 자신의 `db_path`가 다른 Zone 경로와 섞이지 않았음을 확인하고(`zone_mismatch` 차단), 모든 쓰기에서 `exclusive_file_lock(db_path.with_suffix(".lock"))` + `sqlite3` `BEGIN IMMEDIATE` 트랜잭션 사용.

---

## 5. Behavioral Invariants & Edge Cases
1. **Append-Only 강제**: `UPDATE` / `DELETE` SQL을 직접 실행해도 SQLite 트리거가 `sqlite3.DatabaseError('append_only_table_mutation_forbidden')`를 발생시켜 차단한다.
2. **Idempotency**: 동일 `idempotency_key`로 `append_event` 재호출 시 중복 row를 삽입하지 않고 기존 `event_id`를 반환한다(retry-safe).
3. **Zero Shared SQLite Across Researchers/Zones**: Zone A, Zone B, Zone C는 별도 파일(`zone_a_ledger.sqlite`, `zone_b_ledger.sqlite`, `zone_c_ledger.sqlite`)을 사용하며 원격/네트워크 경로(`Google Drive` 등)에 SQLite DB를 두는 경로 생성을 거부한다.
4. **Windows Mandatory Lock 회피**: 락 파일은 DB 파일 자체가 아니라 별도 `.lock` 빈 파일을 잠그므로(reading thread 차단 방지) 동시 읽기 스레드와 충돌하지 않는다.
5. **화이트리스트 테이블 검증**: `insert_record`/`query_events`의 `table` 파라미터는 엄격한 화이트리스트(`ALLOWED_TABLES`) 검증으로 SQL injection을 원천 차단한다.

---

## 6. Zero-Question Fallback Decisions
- `001_init.sql`은 idempotent(`CREATE TABLE IF NOT EXISTS`, `CREATE TRIGGER IF NOT EXISTS`, `CREATE VIEW IF NOT EXISTS`)하게 작성하고 `schema_migrations` 테이블에 적용 버전 `1`을 기록한다.
- Windows `msvcrt.locking`은 파일 크기 `>= 1 byte` 필요하므로 `.lock` 파일 오픈 후 `1`바이트 영역을 seek(0)해 잠근다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_ledger.py`
1. `test_schema_initializes_all_tables_and_views`: `001_init.sql` 적용 후 모든 11+ 테이블과 `process_stats_view` 존재 확인.
2. `test_append_only_triggers_block_update_and_delete`: `events`, `runs`, `verdicts`, `wq_submission_history` 등에 `UPDATE`/`DELETE` 실행 시 예외 발생 확인.
3. `test_idempotent_append_event_ignores_duplicate_key`: 같은 `idempotency_key` 2회 호출 시 row count == 1.
4. `test_concurrent_thread_writes_with_file_lock`: 다중 스레드 동시 `append_event` 50건 무손실·무락에러 검증.
5. `test_sql_injection_table_name_rejected`: 미등록 테이블명 전달 시 `ValueError` 발생.
6. `test_remote_drive_path_rejected_for_sqlite`: GDrive/UNC 경로 패턴 지정 시 차단.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_ledger.py -q
uv run python tools/dev_gate.py --task T0_03
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T0_03` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- `core/file_lock.py`, `registry/ledger.py`, `registry/migrations/001_init.sql`, `tests/unit/test_ledger.py` 작성 및 `dev_gate.py --task T0_03` exit `0`.
- 교차 계열 리뷰어(`codex / 6.3 Sol` 또는 `agy / Gemini Neon`) attestation 완료.
