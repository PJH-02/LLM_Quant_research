# Task Spec: T0_06 — Day-1 Prospective Vault Ingestor (`G:` Drive + NUL-Byte Guard)

## 1. Header Metadata
- **Task ID**: `T0_06`
- **Phase**: `P0`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T0_02, T0_05]`
- **Primary Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Fallback Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: Binance USD-M 선물(1분봉 OHLCV, 펀딩비, 미결제약정 OI)의 **일일 Prospective 데이터**를 `G:` 드라이브 Zone B 볼트로 안전하게 수집·저장하는 수집기를 구현한다. `G:` 드라이브의 과거 NUL 바이트 쓰기 손상 이력(`crypto_research/docs/data_inventory.md` L163)에 대응하는 **원자적 쓰기 + NUL-Byte 스캔 + SHA-256 검증 + 디스크 용량 한도 알림/Google Drive 오프로드 트리거**를 내장한다.
- **정본 근거**: `04 §4`, `05 §7.1`, **사용자 확정 Q7**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/prospective/__init__.py`
  - `evaluation/prospective/binance_ingestor.py`
  - `evaluation/prospective/vault_storage.py`
  - `policies/prospective_vault.yaml`
  - `scripts/register_prospective_task.ps1`
  - `tests/unit/test_prospective_ingestor.py`
- **Read-Only References**:
  - `core/contracts.py`
  - `core/zones.py`
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/prospective_vault.yaml`
```yaml
schema_version: "1.0"
vault_root: "G:/QuantResearch_ZoneB_Vault"
zone: "ZONE_B"
binance_fapi_base: "https://fapi.binance.com"
endpoints: [klines_1m, funding_rate, open_interest_hist]
disk_alert:
  min_free_gb: 20.0
  max_used_pct: 85.0
  action: "ALERT_AND_TRIGGER_OFFLOAD"
nul_guard:
  contiguous_nul_threshold_bytes: 512
manifest_file: "prospective_manifest.jsonl"
```

### 4.2 `evaluation/prospective/vault_storage.py`
```python
@dataclass(frozen=True)
class VaultWriteReceipt:
    target_path: Path
    sha256: str
    row_count: int
    bytes_written: int
    captured_at_utc: str

@dataclass(frozen=True)
class DiskCapacityStatus:
    total_gb: float
    free_gb: float
    used_pct: float
    alert_triggered: bool
    message: str

class VaultCorruptionError(RuntimeError): ...

def scan_for_nul_corruption(file_path: Path, threshold_bytes: int = 512) -> None: ...
def atomic_write_parquet_to_vault(df: pl.DataFrame, target_path: Path, *, nul_threshold: int = 512) -> VaultWriteReceipt: ...
def check_vault_capacity(vault_root: Path, *, min_free_gb: float = 20.0, max_used_pct: float = 85.0) -> DiskCapacityStatus: ...
def append_prospective_manifest(vault_root: Path, receipt: VaultWriteReceipt, metadata: dict[str, Any]) -> None: ...
```

### 4.3 `evaluation/prospective/binance_ingestor.py`
```python
class BinancePublicFetcher(Protocol):
    def fetch_klines_1m(self, symbol: str, start_ms: int, end_ms: int) -> list[dict]: ...
    def fetch_funding_rate(self, symbol: str, start_ms: int, end_ms: int) -> list[dict]: ...
    def fetch_open_interest(self, symbol: str, period: str, start_ms: int, end_ms: int) -> list[dict]: ...

class HttpBinanceFetcher: ...  # Public REST only, NO API key / NO order endpoint!

class ProspectiveIngestor:
    def __init__(self, vault_root: Path, fetcher: BinancePublicFetcher, ledger: LedgerProtocol | None = None, *, min_free_gb: float = 20.0, max_used_pct: float = 85.0, offload_callback: Callable[[Path], None] | None = None) -> None: ...
    def ingest_date(self, symbols: list[str], date_utc: str) -> dict[str, Any]: ...
```
- `scripts/register_prospective_task.ps1`: Windows Task Scheduler에 매일 `00:15 UTC` (`09:15 KST`) `quant_eval` 권한으로 `uv run python -m evaluation.prospective.binance_ingestor --date yesterday` 등록.

---

## 5. Behavioral Invariants & Edge Cases
1. **원자적 쓰기 & NUL-Byte 방어**:
   - 반드시 `<target>.tmp.<pid>`에 Parquet(ZSTD)을 쓰고 `flush()` + `os.fsync()`를 호출한다.
   - `scan_for_nul_corruption`으로 파일 내 `b"\x00" * threshold_bytes` 연속 NUL 손상 블록 존재 여부를 스캔하고(참고: Parquet 정상 헤더/바이너리에 짧은 0 바이트가 나올 수 있으나 `512`바이트 이상 연속 0x00 블록 + `pyarrow.parquet.read_table()` 스키마/행수 재독출 실패 시 즉시 손상 판정), 검증 통과 후에만 `os.replace(tmp, target)` 실행.
2. **용량 한도 경보 & 오프로드 훅**:
   - `shutil.disk_usage(vault_root)` 확인 결과 `free_gb < min_free_gb` 또는 `used_pct > max_used_pct`이면 구조화된 `VAULT_CAPACITY_ALERT` 이벤트를 원장에 기록하고 `offload_callback`(Phase 3 `T3_07`에서 `rclone` 연결)을 호출한다.
   - 용량이 완전히 `0`에 가까워 쓰기 불가 시 부분 파일을 지우고 예외 전파(조용한 성공 금지).
3. **주문 키·사설 API 미사용**: 공개 시세 엔드포인트만 사용하며 API Key/Signature 헤더를 전혀 구성하지 않는다.
4. **Prospective 독립성 타임스탬프**: 각 파티션 매니페스트에 `captured_at_utc`와 `data_max_event_time_ms`를 반드시 기록해, 향후 O2 Zone B(`T2_03`)가 `frozen_at < data_min_event_time` 기반 `INDEPENDENT_OOS` 판정에 사용하도록 보장한다.

---

## 6. Zero-Question Fallback Decisions
- `scan_for_nul_corruption`은 `pyarrow.parquet.read_metadata` + `read_table` 검증과 연속 NUL(`>= 512` bytes) 동시 검사를 수행한다(실제 유효 ZSTD 압축 Parquet 스트림은 512B 연속 `0x00`을 생성하지 않으며, NUL 덮어쓰기 손상은 파일 전체/청크가 `0x00`으로 채워짐).
- `date_utc` 데이터 건수가 0인 경우(상장 전 심볼) 빈 파티션을 생성하지 않고 `MISSING_REMOTE_DATA` 사유를 매니페스트에 기록한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_prospective_ingestor.py`
1. `test_atomic_write_and_sha256_verify`: 합성 Polars DataFrame 저장 후 Parquet 재독출 및 SHA-256 일치 검증.
2. `test_nul_corruption_detector_catches_zero_filled_file`: 1KB `0x00` 블록 삽입 파일에 대해 `VaultCorruptionError` 발생 확인.
3. `test_disk_capacity_alert_and_offload_callback`: `shutil.disk_usage` monkeypatch(`free_gb=10.0`) 시 `alert_triggered=True` 및 `offload_callback` 호출 + 원장 이벤트 기록 확인.
4. `test_ingestor_records_captured_timestamp_with_mock_fetcher`: Mock `BinancePublicFetcher`로 1m/funding/OI 수집 시 Partition + Manifest 정상 기록 검증.
5. `test_no_api_key_headers_in_http_fetcher`: `HttpBinanceFetcher` 소스/요청에 `X-MBX-APIKEY` 등 인증 헤더 부재 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_prospective_ingestor.py -q
uv run python tools/dev_gate.py --task T0_06
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T0_06` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T0_06` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `claude/Opus 5.5`) attestation 발급.
