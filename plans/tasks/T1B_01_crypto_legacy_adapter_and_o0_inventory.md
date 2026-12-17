# Task Spec: T1B_01 — `crypto_research` Read-Only Bridge, O0 Inventory, Factsheet & Prior Exposure Import

## 1. Header Metadata
- **Task ID**: `T1B_01`
- **Phase**: `P1B`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T0_02, T0_05]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: 외부 `C:\Users\박제형\Desktop\crypto_research` (`main` `59e13d6`, 수정 0)의 데이터·백테스트·비용·통계 모듈을 안전하게 래핑하는 **Read-Only 어댑터**, **O0 PIT 인벤토리**, **Own Crypto 비용 Factsheet** (`perp:stress/robust_1` primary), **`silo_backlog.yaml`**, 및 기존 `crypto_research`/`crypto_research_ag` 과거 이력의 **사전 노출 임포터**를 구현한다.
- **정본 근거**: `02 §2–3`, `03 §3.1`, `04 §3`, `05 §1, §7.3 O0`, **사용자 확정 Q3, Q6 (`Discovery=2020~2021`, `IS=2022~2024`, `OOS=2025+`)**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `adapters/crypto_legacy/__init__.py`
  - `adapters/crypto_legacy/data_bridge.py`
  - `adapters/crypto_legacy/bt_bridge.py`
  - `adapters/crypto_legacy/exposure_importer.py`
  - `adapters/crypto_legacy/o0_inventory.py`
  - `silos/crypto/__init__.py`
  - `silos/crypto/factsheet.yaml`
  - `policies/silo_backlog.yaml`
  - `tests/unit/test_crypto_adapter.py`
- **Read-Only References**:
  - `core/contracts.py`
  - `02_silos_and_research_profiles_v4_3_1.md`
  - `03_defense_engine_v4_3_1.md`
  - `05_architecture_and_migration_v4_3_1.md`
  - `C:\Users\박제형\Desktop\crypto_research\src\alpha\data\load.py` (Read-Only)
  - `C:\Users\박제형\Desktop\crypto_research\src\alpha\bt\engine.py` (Read-Only)
  - `C:\Users\박제형\Desktop\crypto_research\docs\stats_calibration.md` (Read-Only)

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/silo_backlog.yaml`
```yaml
schema_version: "1.0"
silos:
  CR: { status: "ACTIVE", runtime: "own_quant", primary_clocks: ["UTC"] }
  WQ: { status: "ACTIVE", runtime: "wq_commercial" }
  KR: { status: "STAGED", runtime: "own_quant", pit_audit_passed: false, external_execution_confirmed: false }
  US: { status: "BLOCKED_DATA", runtime: "own_quant" }
  FX: { status: "BLOCKED_DATA", runtime: "own_quant" }
```

### 4.2 `silos/crypto/factsheet.yaml`
- **구간 정의(Q6)**:
  - `discovery`: `2020-01-01T00:00:00Z` ~ `2021-12-31T23:59:59.999Z` (2020년은 `low_breadth_warning: true`, 11~25종목)
  - `is`: `2022-01-01T00:00:00Z` ~ `2024-12-31T23:59:59.999Z`
  - `oos`: `2025-01-01T00:00:00Z`~ (Zone A 접근 전면 차단)
- **실행 방식별 비용 (`T05`, Q3)**:
  - `perp_taker_pessimistic` (`perp:stress/robust_1`, **Stage 3 primary**): 편도 수수료 `5.0 bp` (왕복 `10.0 bp`) + 편도 슬리피지 `1.0 * tick_bp` (왕복 `2 * tick_bp`)
  - `perp_taker_base` (`perp:stress/base`, 기본 참고): 편도 수수료 `5.0 bp` + 편도 `0.5 * tick_bp`
  - `perp_zero_fee_info` (`perp:base/base`, **정보성 열 전용, 판정 금지**): `0.0 bp` + `0.5 * tick_bp`
  - `spot_taker_pessimistic`: 편도 `10.0 bp` + `1.0 * tick_bp`
  - `maker`: `capability_available: false` (`BLOCKED_CAPABILITY` — `bt/engine.py`에 maker 모델 없음)
  - `multi_leg`: 다리별 `perp_taker_pessimistic` 합 + `legging_slippage_ticks: 1.0`
  - `carry`: `realized_full` 펀딩 + 헤지 리밸런싱 `perp_taker_pessimistic`
- **사전 등록 Stress Episodes (`06 B13`)**: `2020-03` COVID 급락, `2021-05` 크립토 디레버리징, `2022-05` LUNA/UST, `2022-11` FTX 붕괴, `2023-03` USDC 디페그.

### 4.3 `adapters/crypto_legacy/data_bridge.py`
```python
ZONE_A_ALLOWED_END_MS: int = 1735689599999  # 2024-12-31T23:59:59.999Z (IS_END_MS)

class CryptoLegacyDataBridge:
    def __init__(self, legacy_repo_root: Path, *, data_root: Path | None = None, allow_zone_b_sealed: bool = False) -> None: ...
    def load_bars_window(self, dataset: str, venue: str, *, logical_window: Literal["discovery", "is"], start_utc: str, end_utc: str, symbols: list[str] | None = None) -> pl.DataFrame:
        """- Zone A에서는 end_ms > ZONE_A_ALLOWED_END_MS 요청 시 무조건 SealedAccessError(ZoneAccessDeniedError) 발생.
        - legacy crypto_research에서 alpha.explore는 in-process IS 로드를 영구 차단하므로,
          2020년(discovery 저장소) vs 2021~2024년(is 저장소) 호출 시 alpha.data.load 또는 격리된 helper 프로세스로
          안전하게 로드해 2020~2021 Discovery와 2022~2024 IS를 정확히 분리 반환한다."""
    def get_pit_universe(self, dataset: str, venue: str, as_of_date: str, history_start: str) -> list[str]: ...
    def load_tick_bp_table(self) -> dict[str, float]: ...
```

### 4.4 `adapters/crypto_legacy/bt_bridge.py`
```python
LEGACY_STATS_CALIBRATION: dict[str, bool] = {
    "nw_lags_h": True, "nw_lags_2h": True, "stationary_bootstrap": True,
    "holm": True, "romano_wolf": True, "dsr": True,
    "fama_macbeth": False, "ecm": False, "event_bootstrap": False, "panel_bootstrap": False,
}

def build_cost_model(scenario: str, tick_bp_map: dict[str, float], legacy_repo_root: Path) -> Any:
    """perp:stress/robust_1 | perp:stress/base | perp:base/base | spot:stress/robust_1 등 해석."""

def run_legacy_backtest(bars: pl.DataFrame, orders: pl.DataFrame, cost_model: Any, funding: pl.DataFrame | None = None, *, exec_lag_bars: int = 1, max_exec_delay_ms: int = 120_000) -> dict[str, Any]:
    """alpha.bt.engine.run_backtest 호출 후 fills, daily_nav, summary, skipped를 정규화된 dict로 반환."""

def check_no_lookahead_and_causality(signal_fn: Any, run_fn: Any, bars: pl.DataFrame, cuts: list[int], signal_interval_ms: int) -> None:
    """alpha.bt.invariants.assert_no_lookahead & assert_fills_causal 호출."""
```

### 4.5 `adapters/crypto_legacy/exposure_importer.py` & `o0_inventory.py`
- `import_legacy_exposures(crypto_research_root: Path, crypto_ag_root: Path | None, ledger: LedgerProtocol) -> list[ExposureEvent]`:
  `crypto_research/registry/runs.jsonl` 및 `crypto_research_ag` 커밋/레지스트리(`Cycle 39` 등)에서 사용된 기간·심볼·전략 가족을 읽어 `ExposureEvent`(source_kind=`LEGACY_IMPORT`)로 임포트한다(단, 2025+ 또는 `sealed/` 내용은 열지 않음).
- `build_o0_inventory(legacy_root: Path, data_root: Path | None) -> DataManifest`: PIT 컬럼, 날짜 범위, 2020 저유동 경고, 결측(BTCST/JUP 등 `status.md` 문서화 사항)을 `DataManifest` JSON으로 기록.

---

## 5. Behavioral Invariants & Edge Cases
1. **`crypto_research` 원본 0변경 (`P4`)**: 어떤 어댑터 함수도 `crypto_research` 내부 파일이나 `registry/runs.jsonl`에 쓰지 않는다.
2. **Zone A의 2025+ / `sealed/` 접근 물리 차단**: `end_utc > "2024-12-31T23:59:59.999Z"` 또는 `ALPHA_UNSEAL` 감지가 `allow_zone_b_sealed=False`에서 발생하면 무조건 `ZoneAccessDeniedError`.
3. **Maker 전략 차단**: `silos/crypto/factsheet.yaml`에 근거해 `order_type == "MAKER"` 요청 시 `BLOCKED_CAPABILITY` 반환(`alpha.bt.engine`은 taker 전용).
4. **`alpha.stats` 미보정 메서드 경고**: `LEGACY_STATS_CALIBRATION[method] is False`인 메서드(`fama_macbeth`, `ecm`, `event_bootstrap`, `panel_bootstrap`) 호출 시 명시적 `uncalibrated_warning` 메타데이터를 반환/기록한다.
5. **오프라인 테스트 독립성**: `test_crypto_adapter.py`는 실제 `$ALPHA_DATA_ROOT`가 없어도 `tmp_path` 합성 `DataRoot`(`DATA_ROOT_ID` + 월별 Parquet + `tick_bp.parquet`)를 만들어 `alpha.data` / `alpha.bt` 실제 라이브러리(또는 sys.path 주입된 `crypto_research/src`)로 검증한다.

---

## 6. Zero-Question Fallback Decisions
- `crypto_research`의 `src/` 모듈을 임포트할 때 `sys.path`에 `C:/Users/박제형/Desktop/crypto_research/src`를 동적으로 추가하되(`readonly`), `importlib.metadata`나 `pyproject.toml` 수정 없이 어댑터 런타임에만 연결한다.
- `crypto_research_ag` 경로가 없으면 경고 로그만 남기고 `crypto_research/registry/runs.jsonl`만 임포트한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_crypto_adapter.py`
1. `test_zone_a_blocks_2025_or_sealed_access`: `2025-01-01` 로드 시 `ZoneAccessDeniedError` 발생.
2. `test_discovery_2020_2021_and_is_2022_2024_window_split`: 합성 DataRoot에서 Discovery(2020~2021, 2020 low-breadth 경고)와 IS(2022~2024)가 정확히 분리 반환됨을 확인.
3. `test_factsheet_primary_cost_is_pessimistic_not_zero_fee`: `factsheet.yaml` 파싱 시 Stage 3 primary가 `perp:stress/robust_1`(10bp+2틱)이고 `0% fee`가 primary가 아님을 검증.
4. `test_maker_capability_blocked`: maker 비용 모델 요청 시 `BLOCKED_CAPABILITY` 예외/상태 반환.
5. `test_bt_bridge_runs_backtest_with_crypto_research_engine`: 실제 `alpha.bt.engine.run_backtest` 호출해 체결·펀딩·수수료(10bp+2틱) 회계 확인.
6. `test_exposure_importer_records_legacy_runs_and_ag_history`: 샘플 `runs.jsonl` 임포트 시 `ExposureEvent` 적재 확인.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_crypto_adapter.py -q
uv run python tools/dev_gate.py --task T1B_01
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T1B_01` exit `0`, `crypto_research` `git status` clean.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 9개 `owned_paths` 완성, `dev_gate.py --task T1B_01` exit `0`, 교차 리뷰어(`agy/Gemini Neon` 또는 `claude/Opus 5.5`) attestation 완료.
