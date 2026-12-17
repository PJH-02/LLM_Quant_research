# Phase 0 Plan: Day-1 공통 기반 (Foundation)

- **대상 Phase**: `P0` (`05 §7.1` Day-1 기반)
- **소속 태스크**: `T0_01`, `T0_02`, `T0_03`, `T0_04`, `T0_05`, `T0_06`, `T0_07`
- **목표**: 이후 Own(`P1B`, `P2`)과 WQ(`P1A`) 경로가 공통으로 의존하는 **로컬 도메인 계약, Append-Only SQLite 원장, 4종 예산 예약/정산 엔진, Windows Zone A/B/C ACL 격리, G: 드라이브 Prospective Vault 수집기, 구독 CLI 전용 Model Gateway**를 구축한다.

---

## 1. 아키텍처 및 데이터 흐름

```mermaid
flowchart TD
  T0_01["T0_01: Scaffold, doc_manifest, dev_gate, review_attest"] --> T0_02["T0_02: Contracts, Schemas, Exceptions"]
  T0_01 --> T0_05["T0_05: Windows Zone A/B/C & NTFS ACL"]
  T0_02 --> T0_03["T0_03: Append-Only SQLite Ledger & msvcrt Lock"]
  T0_02 --> T0_04["T0_04: Budget Reservation & Sub-CLI Breaker"]
  T0_02 --> T0_06["T0_06: Prospective Vault Ingestor (G:)"]
  T0_05 --> T0_06
  T0_02 --> T0_07["T0_07: Subscription CLI Model Gateway"]
```

---

## 2. Wave 스케줄 및 병렬성 규칙

| Wave | 실행 태스크 | 최대 동시 워커 | 비고 |
|---|---|---|---|
| **Wave 1** | `T0_01` | 1 | `pyproject.toml`, `tools/dev_gate.py`, `tools/validate_dag.py` 확립 |
| **Wave 2** | `T0_02 \|\| T0_05` | 2 | 계약 스키마(`core/`)와 Windows Zone 격리(`policies/zones.yaml`, `scripts/`) 완전 분리 |
| **Wave 3** | `T0_03 \|\| T0_04 \|\| T0_06 \|\| T0_07` | 3 (2+2 또는 3+1) | `core/contracts.py`의 `LedgerProtocol`과 모델에 의존하므로 파일 충돌 0 |

---

## 3. 태스크 간 인터페이스 계약 (Inter-Task Contracts)
1. **`T0_01 → ALL`**: `pyproject.toml`(`dev-mode-exact = true`), `policies/doc_manifest.yaml`(`doc_type: ARCHIVE | ACTIVE_SPEC | RUNTIME_POLICY | PROMPT`), `tools/dev_gate.py`가 모든 후속 태스크의 게이트 기준을 제공한다.
2. **`T0_02 → T0_03, T0_04, T0_06, T0_07`**:
   - `ZoneId` (`ZONE_A | ZONE_B | ZONE_C`), `BudgetReservation`, `BudgetDelta`, `CliProvider` (`agy | claude | codex`), `PromptJob`, `JobResult`, `LedgerEvent`, `LedgerProtocol`이 `core/contracts.py`에 확정된다.
   - `T0_04`는 `T0_03`의 구현 파일(`registry/ledger.py`)을 직접 import하지 않고 `core.contracts.LedgerProtocol` 및 `budget_reservations` 테이블 스키마 계약을 통해 느슨하게 결합한다(Wave 3 병렬성 보장).
3. **`T0_05 → T0_06`**: `core/zones.py`가 Zone별 DB/Cache/Vault 경로 해석기(`ZonePaths.resolve(ZoneId.ZONE_B)`)를 제공하고, `T0_06`은 이를 통해 `G:` Zone B vault 경로와 권한 검증을 수행한다.
4. **구독 CLI 전용 원칙 (`Q6`)**: `T0_04`와 `T0_07`은 **월간 USD/API 비용 로직을 구현하지 않는다.** 오직 CLI별 `daily_calls`, `session_wall_seconds`, `quota_exhausted_until` 서킷브레이커만 추적한다.
5. **`G:` 드라이브 NUL-Byte 방어 (`Q7`)**: `T0_06`은 Binance USD-M 수집 데이터를 `.tmp`에 쓰고 `fsync` → 0x00 연속 NUL 블록 스캔 → `pyarrow` Parquet 무결성 확인 → SHA-256 기록 → `os.replace` 순서로 저장하며, 디스크 임계 초과 시 알람 이벤트를 발생시킨다.

---

## 4. Phase 0 종료 게이트 (`P0 Exit Gate`)
Wave 3 모든 태스크가 교차 리뷰 attestation 후 `main`에 병합되면 오케스트레이터가 아래를 검증한다:
1. `uv run python tools/dev_gate.py --phase-gate P0` exit code `0`.
2. **통합 확인 항목**:
   - SQLite `events`, `budget_reservations` 테이블에 `UPDATE`/`DELETE` 시도 시 `sqlite3.IntegrityError` / `OperationalError`로 거부됨.
   - `BudgetManager` + `AppendOnlyLedger` 실제 통합에서 4종 예산(Compute, Model/CLI, Search, Evidence) 중 1개라도 초과 시 예약 거부 및 실패 정산 후 잔여분 반환 검증.
   - CLI `quota_exhausted` 발생 시 `ModelGateway`가 즉시 서킷브레이커를 열고 잔여 예약 해제 검증.
   - `policies/doc_manifest.yaml`에 `archive_v4_1/`, `history/`, `V4.3.1_Canonical_Research_OS.md`가 `researcher_indexable: false`로 분류됨.
   - `crypto_research`와 `GenomicWQB` 레포 `git status` 변경 `0`.
