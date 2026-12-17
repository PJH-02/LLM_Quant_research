# Task Spec: T3_05 — Korea Silo PIT Audit, Data Adapter & Activation Gate

## 1. Header Metadata
- **Task ID**: `T3_05`
- **Phase**: `P3`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1B_04, T1B_06, T2_01]`
- **Primary Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Fallback Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Cross-Family Reviewers**: `agy / Gemini Neon` (`google`), `claude / Opus 5.5` (`anthropic`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: 현재 `STAGED` 상태인 **Korea 사일로(KOSPI200/KOSDAQ150 선물, USD/KRW, KTB, 국내 ETF 1분봉·일봉, 투자자/프로그램 수급)**의 로컬 데이터 PIT 실사기(`pit_audit.py`), 실제 로컬 파일 특이성(역순 정렬·KST `bar_end`·2025~2026 혼재 행 `IS_END` hard-cut·미개봉 봉인 파일 보호)을 안전하게 처리하는 어댑터(`data_adapter.py`), Korea Factsheet(`factsheet.yaml`: `B14` KRX/아시아 세션 시계 및 `03 §3.1` 코스닥/달러 선물 비관 비용) 및 Observation 패널(`panels.py`)을 구현한다.
- **정본 근거**: `02 §2–3`, `03 §3.1`, `06 §2.3 B14`, `08 §5`, `09 §3.1`, `D-02`, **사용자 확정 Q7**, `crypto_research/docs/data_inventory.md`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `silos/korea/__init__.py`
  - `silos/korea/pit_audit.py`
  - `silos/korea/data_adapter.py`
  - `silos/korea/factsheet.yaml`
  - `silos/korea/panels.py`
  - `tests/unit/test_korea_silo.py`
- **Read-Only References**:
  - `policies/silo_backlog.yaml`
  - `02_silos_and_research_profiles_v4_3_1.md`
  - `03_defense_engine_v4_3_1.md`
  - `09_research_cycle_and_learning_loop_v4_3_1.md`
  - `C:\Users\박제형\Desktop\crypto_research\docs\data_inventory.md` (Read-Only)

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `silos/korea/factsheet.yaml`
- **시장 시계**: `Asia/Seoul (KST, UTC+9)`, 정규장 `09:00–15:45` (현물 `09:00–15:30`), `06 B14` 연동 세션 시간표(공식 거래소 시각 확정: 중국·홍콩 개장 `10:30 KST`, 일본 점심 `11:30–12:30 KST`, 대만 마감 `14:30 KST`).
- **비관 비용 (`03 §3.1` 참고 예시 기반 사전지정)**:
  - 코스닥150 선물: 왕복 `12 ticks` (기본 참고 4 ticks)
  - 코스피200 선물: 왕복 `4 ticks`
  - USD/KRW 달러 선물: 왕복 `3.2 ticks`
  - 국내 ETF: 거래대금 수수료 + 스프레드 틱 + 호가단위 구간(`B07`: 20만원 경계 등 KRX 공식 호가표)
- **미보유 데이터 명시 (`NOT_AVAILABLE`)**: `pre_2025_futures_1m: NOT_AVAILABLE`, `intraday_investor_flow_is: NOT_AVAILABLE`, `options_iv_history: NOT_AVAILABLE`.

### 4.2 `silos/korea/pit_audit.py`
```python
SEALED_FILENAME_TOKENS: tuple[str, ...] = ("sealed_2025", "2026", "UDXUSD_2025")

@dataclass(frozen=True)
class KoreaPitAuditReport:
    pit_audit_passed: bool
    external_execution_confirmed: bool
    silo_effective_status: SiloStatus   # ACTIVE 오직 둘 다 True일 때만!
    verified_sources: list[dict[str, Any]]
    unavailable_categories: list[str]
    issues: list[str]

def audit_korea_sources(source_paths: list[Path], *, is_end_date: str = "2024-12-31", external_execution_confirmed: bool = False) -> KoreaPitAuditReport:
    """1. sealed_2025 / 2026 전용 파일은 열지 않고 SKIP_SEALED_BY_NAME 기록.
    2. 2025-2026 혼재 파일은 헤더와 <= 2024-12-31 구간만 검증하며 Zone A 노출 방지.
    3. KRX 일별 선물, ETF 1m(TOSS), 현물/선물 투자자 수급 PIT/시계 무결성 검사."""
```

### 4.3 `silos/korea/data_adapter.py` & `panels.py`
```python
IS_END_KST = "2024-12-31 23:59:59.999"

def load_korea_csv_pit_safe(
    csv_path: Path,
    *,
    date_col: str,
    is_bar_end_kst: bool = False,
    allow_zone_b_post_is: bool = False,
) -> pl.DataFrame:
    """1. 파일명에 sealed_2025 / 2026 토큰이 있으면 allow_zone_b_post_is=False 시 SealedAccessError 발생.
    2. KOSDAQ_150_ohlcv.csv, KOSDAQ_150_fut_foreign.csv, 미국달러_일봉.csv 등 역순 정렬 파일 자동 감지 및 ts 오름차순 정렬.
    3. is_bar_end_kst=True (TOSS 1m)인 경우 KST bar_end를 UTC available_time으로 정확히 변환(lookahead 0).
    4. allow_zone_b_post_is=False이면 반드시 ts <= IS_END_UTC로 hard-cut 필터링."""

def run_korea_fixed_panels(bars: pl.DataFrame, usdkrw: pl.DataFrame, ktb: pl.DataFrame) -> list[dict[str, Any]]:
    """09 §3.1 Korea 패널: overnight/intraday 분해, 09:00 USDKRW 갭 조건부 intraday, B14 세션 창, KTB-KOSPI-USD 상관 붕괴."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **이중 활성화 게이트 (`P2`, `Q7`)**: `pit_audit_passed == True` AND `external_execution_confirmed == True` 둘 다 충족하기 전에는 절대 `SiloStatus.ACTIVE`를 반환하지 않고 `SiloStatus.STAGED`(또는 결함 시 `BLOCKED_DATA` / `BLOCKED_EXECUTION`)로 유지한다.
2. **봉인 파일 절대 미개봉 (`data_inventory.md`)**: `KQ150fut_1m_sealed_2025.csv`, `*_2026.csv`, `UDXUSD_2025.csv` 등은 Zone A 모드에서 `open()` 자체를 호출하지 않고 파일명 필터 단계에서 `ZoneAccessDeniedError` 발생.
3. **2025~2026 혼재 파일 Hard-Cut**: 많은 Korea CSV(`beomgu/data/etf/*.csv`, `TOSS_1m.csv` 등)가 2020~2026 행을 같이 담고 있으므로 스트리밍/Polars 스캔 단계에서 즉시 `ts <= 2024-12-31T23:59:59.999Z`로 절단해 반환하며, 호출자에게 2025+ 행이 1행도 넘어가지 않아야 한다.
4. **역순 정렬 안전**: 날짜가 내림차순으로 저장된 CSV를 정렬 없이 `shift(1)` 하면 미래 참조 버그가 발생하므로 반드시 단조 오름차순 정규화 및 중복 제거 후 반환한다.
5. **없는 데이터 위조 금지**: 선물 분봉, 장중 투자자 수급(2026 7일분 제외), 옵션 IV 요청 시 `NOT_AVAILABLE` / `BLOCKED_DATA` 반환.

---

## 6. Zero-Question Fallback Decisions
- CSV 인코딩은 한국어 파일 특성상 `utf-8-sig` 우선 시도 후 실패 시 `cp949` 폴백으로 디코딩한다.
- Excel(`.xlsx`/`.xls`) 소스는 선택 의존성(`openpyxl`) 미설치 시 CSV 변환 안내 또는 명시적 `MISSING_EXCEL_READER` 이슈를 기록하고 크래시하지 않는다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_korea_silo.py`
1. `test_activation_requires_both_pit_audit_and_external_execution`: `pit_audit_passed=True`만으로는 `STAGED` 유지, `external_execution_confirmed=True` 동시 충족 시에만 `ACTIVE`.
2. `test_reverse_sorted_csv_normalized_ascending_and_hard_cut_at_is_end`: 역순 + 2025~2026 행 혼재 합성 CSV 로드 시 오름차순 정렬 및 `<= 2024-12-31`만 반환.
3. `test_sealed_2025_and_2026_filenames_never_opened_in_zone_a`: `sealed_2025` 파일명 전달 시 파일 열기 전 `ZoneAccessDeniedError`.
4. `test_toss_1m_kst_bar_end_converts_to_utc_without_lookahead`: `09:01 KST` bar_end가 `00:01 UTC` `available_time`으로 정확히 매핑.
5. `test_korea_fixed_panels_compute_usdkrw_gap_and_b14_session`: Korea 패널 실행 확인.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_korea_silo.py -q
uv run python tools/dev_gate.py --task T3_05
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T3_05` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 6개 `owned_paths` 완성, `dev_gate.py --task T3_05` exit `0`, 교차 리뷰어(`agy/Gemini Neon` 또는 `claude/Opus 5.5`) attestation 완료.
