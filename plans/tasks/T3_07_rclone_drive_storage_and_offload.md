# Task Spec: T3_07 — Windows Native `rclone` Drive 5TB Integration, SHA-256 SSD Cache & `G:` Vault Offload

## 1. Header Metadata
- **Task ID**: `T3_07`
- **Phase**: `P3`
- **Complexity Tier**: `LOW`
- **Depends On**: `[T0_06, T3_06]`
- **Primary Agent**: `codex` / `GPT Luna` (`effort: low`, `family: openai`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: low`, `family: google`)
- **Cross-Family Reviewers**: `claude / Opus 5.5` (`anthropic`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `07 §5` 및 **사용자 확정 Q9 (`rclone` CLI copy + SHA-256 로컬 SSD 캐시, WinFsp FUSE 마운트 미사용)**에 따라 (1) Zone A/B/C별 독립 `rclone` 설정·토큰으로 동작하는 `RcloneDriveClient`, (2) content/SHA-256 키 기반 용량 제한 로컬 SSD 캐시(`ssd_cache.py`), (3) `T0_06` `G:` 드라이브 용량 초과 알림에 연결되는 냉각 스냅샷 오프로더(`vault_offload.py`), (4) PowerShell 설치/OAuth 설정 스크립트(`setup_rclone_zones.ps1`)를 구현한다.
- **정본 근거**: `07 §5`, `D-08`, **사용자 확정 Q7, Q9**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `collaboration/storage/__init__.py`
  - `collaboration/storage/rclone_client.py`
  - `collaboration/storage/ssd_cache.py`
  - `collaboration/storage/vault_offload.py`
  - `policies/drive_storage.yaml`
  - `scripts/setup_rclone_zones.ps1`
  - `tests/unit/test_rclone_storage.py`
- **Read-Only References**:
  - `evaluation/prospective/vault_storage.py`
  - `07_collaboration_models_and_shared_data_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/drive_storage.yaml`
```yaml
schema_version: "1.0"
mode: "rclone_cli_copy"   # NO FUSE mount
local_ssd_cache_max_gb: 30.0
zone_remotes:
  ZONE_A: { config_path: "C:/QuantResearchOS/zones/zone_a/rclone_zone_a.conf", remote_root: "zone_a_gdrive:QuantResearch/own_development" }
  ZONE_B: { config_path: "C:/QuantResearchOS/zones/zone_b/rclone_zone_b.conf", remote_root: "zone_b_vault_gdrive:QuantResearch_ZoneB_Vault" }
  ZONE_C: { config_path: "C:/QuantResearchOS/zones/zone_c/rclone_zone_c.conf", remote_root: "zone_c_gdrive:QuantResearch/wq_commercial" }
backoff: { max_retries: 4, base_delay_sec: 2.0 }   # 429/403 지수 백오프
```

### 4.2 `collaboration/storage/rclone_client.py`
```python
class DriveIntegrityError(RuntimeError): ...

class RcloneDriveClient:
    def __init__(self, zone: ZoneId, storage_cfg_path: Path, *, cmd_runner: Callable[..., subprocess.CompletedProcess] | None = None) -> None:
        """Zone A/B/C별 물리 분리된 --config 파일만 사용. FUSE mount 명령 절대 미호출."""
    def upload_immutable_snapshot(self, local_file: Path, remote_rel_path: str, *, expected_sha256: str) -> dict[str, Any]:
        """1. rclone copyto 실행 (429/403 지수 백오프)
        2. rclone sha256sum / size 원격 검증 (일치 실패 시 DriveIntegrityError)
        3. 완료 후 최종 manifest 반환 (미완료 파일 읽기/덮어쓰기 금지)."""
    def selective_download(self, remote_rel_path: str, local_dest: Path, *, expected_sha256: str) -> Path: ...
```

### 4.3 `collaboration/storage/ssd_cache.py` & `vault_offload.py`
```python
class LocalSSDCache:
    def __init__(self, cache_root: Path, *, max_bytes: int) -> None: ...
    def get_verified(self, content_sha256: str) -> Path | None: ...   # 손상 시 삭제 후 None(re-fetch 유도)
    def put(self, source_file: Path, *, expected_sha256: str) -> Path: ...  # LRU 용량 초과 축출

def offload_old_vault_partitions(vault_root: Path, rclone_zone_b: RcloneDriveClient, *, min_age_days: int = 14, ledger: AppendOnlyLedger | None = None) -> list[str]:
    """T0_06 offload_callback 구현체:
    1. rclone upload_immutable_snapshot + 원격 SHA-256 검증 완료 전까지 로컬 G: 파일 절대 삭제 금지!
    2. 검증 완료된 14일 이상 경과 냉각 파티션만 매니페스트 업데이트 후 로컬 정리해 G: 공간 확보."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **5TB 전체 복제 및 FUSE 마운트 금지 (`D-08`, `Q9`)**: `rclone mount` 서브커맨드를 호출하지 않고 선택적 파티션 `copyto`만 수행한다.
2. **Zone별 Rclone Config 물리 분리 (`04 §1`)**: `ZONE_A` 클라이언트가 `ZONE_B` 설정/리모트(`zone_b_vault_gdrive`)에 접근하려 하면 즉시 `ZoneAccessDeniedError`.
3. **검증 없는 로컬 삭제 절대 금지**: `offload_old_vault_partitions`는 원격 `sha256` 및 `bytes` 검증을 통과하기 전에 절대 `G:` 드라이브 로컬 파일을 삭제하지 않는다.
4. **Remote SQLite 금지 (`07 §5`)**: `.sqlite` / `.db` 파일의 원격 직접 마운트/쓰기 거부.
5. **캐시 손상 자동 복구**: `get_verified` 시 저장 파일의 SHA-256이 불일치하면 손상 캐시를 삭제하고 `None`을 반환해 재다운로드를 유도한다.

---

## 6. Zero-Question Fallback Decisions
- `rclone` 바이너리가 PATH에 없는 환경(오프라인 단위 테스트)에서는 `cmd_runner` 프로토콜 모의로 전체 백오프·체크섬 검증·오프로드 로직을 테스트하며, 실제 CLI 실행 전 `shutil.which("rclone")` 미검출 시 `"winget install Rclone.Rclone"` 안내 메시지를 포함한 `FileNotFoundError`를 발생시킨다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_rclone_storage.py`
1. `test_zone_separation_enforces_distinct_rclone_configs`: Zone A/B/C별 독립 `--config` 인자 전달 확인.
2. `test_429_rate_limit_retries_with_backoff_and_verifies_sha256`: 429 1회 실패 후 재시도 성공 및 SHA-256 불일치 시 `DriveIntegrityError`.
3. `test_ssd_cache_evicts_lru_and_drops_corrupted_entry`: 용량 초과 시 LRU 제거 및 변조 파일 감지 후 삭제 확인.
4. `test_vault_offload_never_deletes_local_file_if_remote_verify_fails`: 원격 검증 실패 시 로컬 `G:` 파일 보존 확인; 성공 시에만 정리 및 원장 기록.
5. `test_setup_rclone_zones_ps1_valid_powershell_syntax`: `.ps1` 구문 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_rclone_storage.py -q
uv run python tools/dev_gate.py --task T3_07 --phase-gate P3
```
- **예상 결과**: 전 테스트 PASS, Phase 3 전체 최종 게이트 exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 7개 `owned_paths` 완성, `dev_gate.py --task T3_07 --phase-gate P3` exit `0`, 교차 리뷰어(`claude/Opus 5.5` 또는 `agy/Gemini Neon`) attestation 완료.
