# Task Spec: T0_05 — Windows Zone A/B/C Local Account & NTFS ACL Isolation

## 1. Header Metadata
- **Task ID**: `T0_05`
- **Phase**: `P0`
- **Complexity Tier**: `MEDIUM`
- **Depends On**: `[T0_01]`
- **Primary Agent**: `claude` / `Sonnet` (`effort: medium`, `family: anthropic`)
- **Fallback Agent**: `agy` / `Hydrogen` (`effort: medium`, `family: google`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: Windows 11 네이티브 환경에서 Zone A(`quant_dev`), Zone B(`quant_eval`), Zone C(`wq_user`)의 디스크 경로·SQLite·자격증명·캐시 경계를 정의하고(`core/zones.py`, `policies/zones.yaml`), 로컬 계정 생성·NTFS `icacls` 격리·권한 거부 테스트 PowerShell 스크립트를 구현한다.
- **정본 근거**: `00 §3`, `04 §1, §5`, `05 §1, §7.1`, **사용자 확정 Q2**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `core/zones.py`
  - `policies/zones.yaml`
  - `scripts/bootstrap_zones_windows.ps1`
  - `scripts/verify_zone_acl.ps1`
  - `tests/unit/test_zone_isolation.py`
- **Read-Only References**:
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`
  - `05_architecture_and_migration_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/zones.yaml`
```yaml
schema_version: "1.0"
base_root: "C:/QuantResearchOS/zones"
prospective_vault_root: "G:/QuantResearch_ZoneB_Vault"
zones:
  ZONE_A:
    os_account: "quant_dev"
    root: "C:/QuantResearchOS/zones/zone_a"
    ledger_db: "C:/QuantResearchOS/zones/zone_a/zone_a_ledger.sqlite"
    cache_dir: "C:/QuantResearchOS/zones/zone_a/cache"
    secrets_dir: null
  ZONE_B:
    os_account: "quant_eval"
    root: "C:/QuantResearchOS/zones/zone_b"
    ledger_db: "C:/QuantResearchOS/zones/zone_b/zone_b_ledger.sqlite"
    sealed_vault: "G:/QuantResearch_ZoneB_Vault"
    secrets_dir: "C:/QuantResearchOS/zones/zone_b/secrets"
  ZONE_C:
    os_account: "wq_user"
    root: "C:/QuantResearchOS/zones/zone_c"
    ledger_db: "C:/QuantResearchOS/zones/zone_c/zone_c_ledger.sqlite"
    vault_dir: "C:/QuantResearchOS/zones/zone_c/vault"
    sessions_dir: "C:/QuantResearchOS/zones/zone_c/wqb_sessions"
```

### 4.2 `core/zones.py`
```python
@dataclass(frozen=True)
class ZonePaths:
    zone: ZoneId
    os_account: str
    root: Path
    ledger_db: Path
    cache_dir: Path | None
    secrets_dir: Path | None

def load_zone_config(config_path: Path, override_root: Path | None = None) -> dict[ZoneId, ZonePaths]: ...
def resolve_zone_paths(zone: ZoneId, config_path: Path | None = None, override_root: Path | None = None) -> ZonePaths: ...
def assert_zone_boundary(actor_zone: ZoneId, target_path: Path, zone_map: dict[ZoneId, ZonePaths]) -> None: ...
def assert_no_order_keys(env: Mapping[str, str] | None = None, scan_dir: Path | None = None) -> None: ...
```

### 4.3 `scripts/bootstrap_zones_windows.ps1` & `scripts/verify_zone_acl.ps1`
- **`bootstrap_zones_windows.ps1`**:
  - 관리자 권한(`IsInRole Administrator`) 체크, 미달 시 명확한 에러 코드 1 종료.
  - 로컬 계정 `quant_dev`, `quant_eval`, `wq_user` 생성(이미 존재 시 유지; 비밀번호는 대화형 `Read-Host -AsSecureString` 또는 난수 초기화).
  - 각 Zone 디렉터리 생성 후 `icacls <dir> /inheritance:r`로 상속 제거, `SYSTEM:(OI)(CI)F`, `Administrators:(OI)(CI)F`, 해당 Zone 계정만 `(OI)(CI)M` 부여 (타 Zone 계정은 명시적 미부여 및 Deny ACL 설정 옵션 지원).
- **`verify_zone_acl.ps1`**:
  - `icacls` 출력 파싱 및 권한 매트릭스 검증(`zone_a`에 `quant_eval`/`wq_user` 권한 없음, `zone_b`에 `quant_dev`/`wq_user` 권한 없음, `zone_c`에 `quant_dev` 권한 없음).

---

## 5. Behavioral Invariants & Edge Cases
1. **Cross-Zone 파일 접근 차단 (코드 레벨 + OS 레벨 이중화)**:
   - `assert_zone_boundary(ZoneId.ZONE_A, zone_b_path)` 호출 시 즉시 `ZoneAccessDeniedError` 발생.
   - `ZONE_C` 경로가 `ZONE_A`로, `ZONE_B` 경로가 `ZONE_A`/`ZONE_C`로 넘어가면 차단.
2. **주문 Key 부재 검증 (`05 §7.5`)**: `assert_no_order_keys`는 `BINANCE_API_KEY`, `BINANCE_SECRET`, `UPBIT_ACCESS_KEY`, `KIS_APP_SECRET`, `LIVE_ORDER_KEY` 등 실주문 환경변수/파일이 OS 런타임에 존재하면 `PolicyViolationError` 발생 (WQ 전용 Zone C credential은 별도 vault 디렉터리로만 관리).
3. **오프라인/비관리자 테스트 안전성**: 단위 테스트(`test_zone_isolation.py`)는 `tmp_path` + `override_root`와 PowerShell 스크립트 정적 구문/모의 검증으로 실행하며, 호스트 OS 계정을 실제로 변경하지 않는다(실적용은 `BOOTSTRAP_RUNBOOK.md` §3).

---

## 6. Zero-Question Fallback Decisions
- `ZONE_A`에 할당된 `secrets_dir`은 항상 `None`이다(Zone A 개발 영역에는 어떠한 비밀 키도 보관하지 않음).
- `override_root`가 주어지면(`pytest` 용) 모든 Zone 경로를 `override_root/{zone_a,zone_b,zone_c}` 아래로 리매핑해 경계 검증을 동일하게 실행한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_zone_isolation.py`
1. `test_zone_config_loads_three_distinct_paths`: Zone A/B/C `root`, `ledger_db`가 상호 비중복인지 확인.
2. `test_assert_zone_boundary_denies_cross_zone_access`: A→B, A→C, C→A, C→B 모두 `ZoneAccessDeniedError` 발생 확인.
3. `test_assert_no_order_keys_detects_live_trading_env`: `BINANCE_SECRET` env 주입 시 `PolicyViolationError` 발생 확인.
4. `test_powershell_scripts_syntax_and_no_heredoc`: 두 `.ps1` 파일이 PowerShell AST 파서(`System.Management.Automation.Language.Parser`) 에러 0건으로 파싱됨을 검증.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_zone_isolation.py -q
uv run python tools/dev_gate.py --task T0_05
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T0_05` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 5개 `owned_paths` 파일 완성, `dev_gate.py` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 발급.
