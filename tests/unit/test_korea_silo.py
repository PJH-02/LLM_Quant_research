from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
import yaml

from adapters.crypto_legacy.data_bridge import SealedAccessError
from core.contracts import SiloStatus
from core.exceptions import LookaheadViolationError, ZoneAccessDeniedError
from silos.korea.data_adapter import load_korea_csv_pit_safe
from silos.korea.panels import run_korea_fixed_panels
from silos.korea.pit_audit import audit_korea_sources


def _csv(root: Path, name: str, contents: str, *, encoding: str = "utf-8") -> Path:
    path = root / name
    path.write_text(contents, encoding=encoding)
    return path


def test_activation_requires_both_pit_audit_and_external_execution(tmp_path: Path) -> None:
    path = _csv(tmp_path, "daily.csv", "date,close\n2024-12-30,100\n")
    staged = audit_korea_sources([path])
    assert staged.pit_audit_passed is True
    assert staged.external_execution_confirmed is False
    assert staged.silo_effective_status is SiloStatus.STAGED
    active = audit_korea_sources([path], external_execution_confirmed=True)
    assert active.silo_effective_status is SiloStatus.ACTIVE
    assert active.verified_sources[0]["rows"] == 1


def test_reverse_sorted_csv_normalized_ascending_and_hard_cut_at_is_end(tmp_path: Path) -> None:
    path = _csv(
        tmp_path,
        "KOSDAQ_150_ohlcv.csv",
        "일자,종가\n2026-01-02,future\n2025-01-01,future\n2024-12-31,110\n"
        "2024-12-30,100\n2024-12-30,100\n",
        encoding="cp949",
    )
    before = path.read_bytes()
    frame = load_korea_csv_pit_safe(path, date_col="일자")
    assert frame["ts"].dt.date().to_list() == [date(2024, 12, 30), date(2024, 12, 31)]
    assert frame["종가"].to_list() == [100, 110]
    assert path.read_bytes() == before
    report = audit_korea_sources([path])
    assert report.verified_sources[0]["rows"] == 2


@pytest.mark.parametrize(
    "name", ["KQ150fut_1m_SEALED_2025.csv", "flow_2026.csv", "UDXUSD_2025.csv"]
)
def test_sealed_2025_and_2026_filenames_never_opened_in_zone_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    path = _csv(tmp_path, name, "date,close\n2025-01-02,123\n")
    with monkeypatch.context() as patch:

        def forbidden_open(*args: Any, **kwargs: Any) -> Any:
            pytest.fail("sealed source was opened")

        patch.setattr(Path, "open", forbidden_open)
        patch.setattr("builtins.open", forbidden_open)
        with pytest.raises(ZoneAccessDeniedError, match="SKIP_SEALED_BY_NAME") as error:
            load_korea_csv_pit_safe(path, date_col="date")
        assert isinstance(error.value, SealedAccessError)
        audit = audit_korea_sources([path], external_execution_confirmed=True)
    assert audit.silo_effective_status is SiloStatus.BLOCKED_DATA
    assert audit.verified_sources == []
    assert audit.issues == [f"SKIP_SEALED_BY_NAME: {name}", "NO_VERIFIED_SOURCES"]
    assert path.read_text(encoding="utf-8") == "date,close\n2025-01-02,123\n"
    assert load_korea_csv_pit_safe(path, date_col="date", allow_zone_b_post_is=True).height == 1


def test_toss_1m_kst_bar_end_converts_to_utc_without_lookahead(tmp_path: Path) -> None:
    path = _csv(
        tmp_path,
        "TOSS_1m.csv",
        "bar_end,close\n2024-12-31 09:01:00,100\n"
        "2024-12-31 23:59:59.999,105\n2024-12-31 23:59:59.999001,106\n"
        "2025-01-01 00:01:00,future,unusable\n",
        encoding="utf-8-sig",
    )
    frame = load_korea_csv_pit_safe(path, date_col="bar_end", is_bar_end_kst=True)
    assert (
        frame["available_time"].to_list()
        == frame["ts"].to_list()
        == [
            datetime(2024, 12, 31, 0, 1, tzinfo=UTC),
            datetime(2024, 12, 31, 14, 59, 59, 999000, tzinfo=UTC),
        ]
    )
    assert frame["close"].to_list() == [100, 105]
    assert audit_korea_sources([path]).verified_sources[0]["rows"] == 2


def test_utc_cutoff_is_inclusive_to_the_exact_millisecond(tmp_path: Path) -> None:
    path = _csv(
        tmp_path,
        "utc.csv",
        "ts,close\n2024-12-31T23:59:59.999Z,100\n"
        "2024-12-31T23:59:59.999001Z,200\n2025-01-01T00:00:00Z,300\n"
        "2025-01-01T00:00:00+09:00,400\n",
    )
    assert load_korea_csv_pit_safe(path, date_col="ts")["close"].to_list() == [100]
    assert load_korea_csv_pit_safe(path, date_col="ts", allow_zone_b_post_is=True)[
        "close"
    ].to_list() == [400, 100, 200, 300]


def test_post_cut_submicrosecond_timestamp_cannot_round_into_is(tmp_path: Path) -> None:
    path = _csv(
        tmp_path,
        "utc.csv",
        "ts,close\n2024-12-31T23:59:59.999Z,100\n2024-12-31T23:59:59.999000001Z,200\n",
    )
    assert load_korea_csv_pit_safe(path, date_col="ts")["close"].to_list() == [100]


def test_skipped_source_does_not_invalidate_an_audited_source(tmp_path: Path) -> None:
    safe = _csv(tmp_path, "data.csv", "date,close\n2024-01-02,100\n")
    sealed = tmp_path / "data_2026.csv"
    audit = audit_korea_sources([sealed, safe], external_execution_confirmed=True)
    assert audit.silo_effective_status is SiloStatus.ACTIVE
    assert audit.issues == ["SKIP_SEALED_BY_NAME: data_2026.csv"]
    assert [entry["path"] for entry in audit.verified_sources] == [str(safe)]
    assert set(tmp_path.iterdir()) == {safe}


@pytest.mark.parametrize("through_alias", [False, True])
def test_sealed_path_and_resolved_alias_are_rejected_before_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, through_alias: bool
) -> None:
    target = tmp_path / "sealed" / "daily.csv"
    path = tmp_path / "alias.csv" if through_alias else target

    def fail_if_opened(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("sealed source was opened")

    if through_alias:
        monkeypatch.setattr(Path, "resolve", lambda self: target)
    monkeypatch.setattr(Path, "open", fail_if_opened)
    with pytest.raises(SealedAccessError, match="SKIP_SEALED_BY_PATH"):
        load_korea_csv_pit_safe(path, date_col="date")
    assert audit_korea_sources([path]).issues == [
        "SKIP_SEALED_BY_PATH: daily.csv",
        "NO_VERIFIED_SOURCES",
    ]


def test_truthy_text_cannot_enable_zone_b_or_confirm_execution(tmp_path: Path) -> None:
    sealed = tmp_path / "data_2026.csv"
    truthy_text = cast(bool, "true")
    with pytest.raises(TypeError, match="allow_zone_b_post_is must be a bool"):
        load_korea_csv_pit_safe(sealed, date_col="date", allow_zone_b_post_is=truthy_text)
    with pytest.raises(TypeError, match="is_bar_end_kst must be a bool"):
        load_korea_csv_pit_safe(sealed, date_col="date", is_bar_end_kst=truthy_text)
    with pytest.raises(TypeError, match="external_execution_confirmed must be a bool"):
        audit_korea_sources([sealed], external_execution_confirmed=truthy_text)
    assert list(tmp_path.iterdir()) == []


def test_krx_contracts_and_daily_investor_groups_survive_deduplication(tmp_path: Path) -> None:
    futures = _csv(
        tmp_path,
        "krx_fut_2024.csv",
        "BAS_DD,PROD_NM,ISU_CD,SETL_PRC\n"
        "20241230,KOSPI200,001,310\n20241230,KOSPI200,002,315\n"
        "20241230,KOSPI200,002,315\n",
    )
    flows = _csv(
        tmp_path,
        "naver_fut_investor_daily.csv",
        "일자,투자자,순매수\n2024.12.30,외국인,-12\n2024.12.30,개인,12\n",
    )
    assert load_korea_csv_pit_safe(futures, date_col="BAS_DD")["ISU_CD"].to_list() == ["001", "002"]
    audit = audit_korea_sources([futures, flows])
    assert audit.pit_audit_passed
    assert [source["rows"] for source in audit.verified_sources] == [2, 2]


@pytest.mark.parametrize(
    ("contents", "error"),
    [
        ("close,volume\n100,12\n", "MISSING_DATE_COLUMN"),
        ("date,close,close\n2024-12-30,1,2\n", "INVALID_HEADER"),
        ("date,close\nnot-a-date,100\n", "INVALID_TIMESTAMP"),
        ("date,close\n2024-12-30,invalid\n", "INVALID_NUMERIC_VALUE"),
        ("date,close\n2024-12-30,nan\n", "INVALID_NUMERIC_VALUE"),
        ("date\n2024-12-30\n", "MISSING_DATA_COLUMNS"),
        ("date,ts,close\n2024-12-30,2024-12-30,100\n", "AMBIGUOUS_TIMESTAMP_COLUMN"),
        (
            "date,close,available_time,t_available\n2024-12-30,100,2024-12-30,2024-12-30\n",
            "AMBIGUOUS_CLOCK_COLUMN",
        ),
        (
            "date,close,decision_time\n2024-12-30,100,2024-12-30\n",
            "INCOMPLETE_DECISION_EXECUTION_CLOCKS",
        ),
        (
            (
                "date,close,decision_time,execution_time\n"
                "2024-12-30,100,2024-12-30 09:01,2024-12-30 09:02\n"
            ),
            "MISSING_AVAILABLE_TIME",
        ),
        ("date,close\n2024-12-30\n", "INVALID_ROW_WIDTH"),
        ("date,close\n2024-12-30,100\n2024-12-30,101\n", "CONFLICTING_DUPLICATE"),
    ],
)
def test_invalid_source_cannot_activate_or_change_files(
    tmp_path: Path, contents: str, error: str
) -> None:
    path = _csv(tmp_path, "invalid.csv", contents)
    good = _csv(tmp_path, "valid.csv", "date,close\n2024-12-30,100\n")
    with pytest.raises(ValueError, match=error):
        load_korea_csv_pit_safe(path, date_col="date")
    report = audit_korea_sources([good, path], external_execution_confirmed=True)
    assert report.pit_audit_passed is False
    assert report.silo_effective_status is SiloStatus.BLOCKED_DATA
    assert [entry["path"] for entry in report.verified_sources] == [str(good)]
    assert any(error in issue for issue in report.issues)
    assert path.read_text(encoding="utf-8") == contents
    assert set(tmp_path.iterdir()) == {path, good}


def test_toss_audit_uses_kst_when_the_date_header_is_timestamp(tmp_path: Path) -> None:
    data = _csv(tmp_path, "069500_TOSS_1m.csv", "timestamp,close\n2024-12-30 09:01,100\n")
    report = audit_korea_sources([data])
    assert report.verified_sources[0]["first_ts"] == "2024-12-30T00:01:00+00:00"
    assert report.verified_sources[0]["has_available_time"] is True


def test_toss_requires_an_actual_bar_end_clock(tmp_path: Path) -> None:
    path = _csv(tmp_path, "TOSS_1m.csv", "bar_end,close\n2024-12-30,100\n")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="MISSING_BAR_END_CLOCK"):
        load_korea_csv_pit_safe(path, date_col="bar_end", is_bar_end_kst=True)
    report = audit_korea_sources([path], external_execution_confirmed=True)
    assert report.silo_effective_status is SiloStatus.BLOCKED_DATA
    assert any("MISSING_BAR_END_CLOCK" in issue for issue in report.issues)
    assert path.read_bytes() == before


def test_hard_cut_ignores_decoding_errors_in_excluded_payload(tmp_path: Path) -> None:
    path = tmp_path / "mixed.csv"
    contents = b"date,close\n2025-01-02,\xff\n2024-12-30,123\n"
    path.write_bytes(contents)
    assert load_korea_csv_pit_safe(path, date_col="date")["close"].to_list() == [123]
    assert audit_korea_sources([path]).verified_sources[0]["rows"] == 1
    assert path.read_bytes() == contents


def test_toss_availability_must_equal_the_bar_end(tmp_path: Path) -> None:
    path = _csv(
        tmp_path,
        "TOSS_1m.csv",
        "bar_end,close,available_time\n2024-12-30 09:01,100,2024-12-30 09:02\n",
    )
    before = path.read_bytes()
    with pytest.raises(LookaheadViolationError, match="BAR_END_AVAILABILITY_MISMATCH"):
        load_korea_csv_pit_safe(path, date_col="bar_end", is_bar_end_kst=True)
    report = audit_korea_sources([path], external_execution_confirmed=True)
    assert report.silo_effective_status is SiloStatus.BLOCKED_DATA
    assert any("BAR_END_AVAILABILITY_MISMATCH" in issue for issue in report.issues)
    assert path.read_bytes() == before


def test_cutoff_applies_to_supplied_availability_clock(tmp_path: Path) -> None:
    path = _csv(
        tmp_path,
        "flow.csv",
        "date,close,available_time\n2024-12-30,100,2024-12-30T16:00:00Z\n"
        "2024-12-31,110,2025-01-01T00:00:00Z\n",
    )
    frame = load_korea_csv_pit_safe(path, date_col="date")
    assert frame["close"].to_list() == [100]
    assert audit_korea_sources([path]).verified_sources[0]["rows"] == 1


@pytest.mark.parametrize(
    ("clocks", "error"),
    [
        ("09:02,09:01,09:02,09:03", "EVENT_AFTER_AVAILABLE"),
        ("09:00,09:01,09:00,09:03", "AVAILABLE_AFTER_DECISION"),
        ("09:00,09:01,09:02,09:02", "DECISION_NOT_BEFORE_EXECUTION"),
    ],
)
def test_each_pit_clock_inequality_is_checked(tmp_path: Path, clocks: str, error: str) -> None:
    timed = ",".join(f"2024-12-30 {clock}:00" for clock in clocks.split(","))
    contents = "bar_end,close,event_time,available_time,decision_time,execution_time\n"
    contents += f"2024-12-30 09:01:00,100,{timed}\n"
    path = _csv(tmp_path, "TOSS_1m.csv", contents)
    with pytest.raises(LookaheadViolationError, match=error):
        load_korea_csv_pit_safe(path, date_col="bar_end", is_bar_end_kst=True)
    report = audit_korea_sources([path], external_execution_confirmed=True)
    assert any(error in issue for issue in report.issues)
    assert report.silo_effective_status is SiloStatus.BLOCKED_DATA
    assert report.verified_sources == []
    assert path.read_text(encoding="utf-8") == contents


def test_custom_audit_cutoff_cannot_widen_zone_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _csv(tmp_path, "daily.csv", "date,close\n2024-12-30,100\n2024-12-31,110\n")
    report = audit_korea_sources([path], is_end_date="2024-12-30")
    assert report.verified_sources[0]["rows"] == 1

    def fail_if_opened(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("invalid audit cutoff attempted a file read")

    monkeypatch.setattr(Path, "open", fail_if_opened)
    with pytest.raises(ZoneAccessDeniedError, match="IS_END"):
        audit_korea_sources([path], is_end_date="2025-01-01")


def test_empty_or_post_cut_only_input_supplies_no_audited_data(tmp_path: Path) -> None:
    path = _csv(tmp_path, "daily.csv", "date,close\n2025-01-02,123\n")
    assert load_korea_csv_pit_safe(path, date_col="date").is_empty()
    audit = audit_korea_sources([path], external_execution_confirmed=True)
    assert audit.silo_effective_status is SiloStatus.BLOCKED_DATA
    assert audit.verified_sources == []
    assert audit.issues == ["NO_IS_ROWS: daily.csv", "NO_VERIFIED_SOURCES"]
    assert audit.unavailable_categories == [
        "pre_2025_futures_1m",
        "intraday_investor_flow_is",
        "options_iv_history",
    ]


def test_excel_without_legacy_reader_reports_conversion(tmp_path: Path) -> None:
    path = _csv(tmp_path, "historical.xls", "fixture remains unread")
    audit = audit_korea_sources([path], external_execution_confirmed=True)
    assert audit.silo_effective_status is SiloStatus.BLOCKED_DATA
    assert audit.verified_sources == []
    assert any("MISSING_EXCEL_READER" in issue and "CSV" in issue for issue in audit.issues)
    assert path.read_text(encoding="utf-8") == "fixture remains unread"


def test_excel_missing_optional_reader_reports_conversion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _csv(tmp_path, "historical.xlsx", "fixture remains unread")

    def missing_reader(name: str) -> Any:
        raise ModuleNotFoundError(name, name=name)

    monkeypatch.setattr("silos.korea.pit_audit.import_module", missing_reader)
    report = audit_korea_sources([path], external_execution_confirmed=True)
    assert report.verified_sources == []
    assert report.silo_effective_status is SiloStatus.BLOCKED_DATA
    assert any("MISSING_EXCEL_READER" in issue and "CSV" in issue for issue in report.issues)
    assert path.read_text(encoding="utf-8") == "fixture remains unread"


def test_excel_reader_audits_only_is_rows_when_installed(tmp_path: Path) -> None:
    engine = pytest.importorskip("openpyxl")
    path = tmp_path / "flows.xlsx"
    workbook = engine.Workbook()
    sheet = workbook.active
    sheet.append(["일자", "외국인"])
    sheet.append([date(2025, 1, 2), "out of scope"])
    sheet.append([date(2024, 12, 30), -12])
    workbook.save(path)
    workbook.close()
    before = path.read_bytes()
    report = audit_korea_sources([path])
    assert report.pit_audit_passed
    assert report.issues == []
    assert report.verified_sources[0]["rows"] == 1
    assert report.verified_sources[0]["first_ts"] == "2024-12-30T00:00:00+00:00"
    assert path.read_bytes() == before


def _prices(rows: list[tuple[int, int, int, float, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ts": [
                datetime(2024, 12, day, hour, minute, tzinfo=UTC)
                for day, hour, minute, _, _ in rows
            ],
            "open": [opening for _, _, _, opening, _ in rows],
            "close": [close for _, _, _, _, close in rows],
        }
    )


def test_korea_fixed_panels_compute_usdkrw_gap_and_b14_session() -> None:
    bars = _prices(
        [
            (30, 6, 30, 100.0, 100.0),
            (31, 0, 0, 105.0, 105.0),
            (31, 1, 25, 106.0, 106.0),
            (31, 1, 35, 108.0, 108.0),
            (31, 6, 30, 110.0, 110.0),
        ]
    ).reverse()
    usdkrw = _prices(
        [(30, 6, 45, 1300.0, 1300.0), (31, 0, 0, 1313.0, 1313.0), (31, 6, 45, 1340.0, 1340.0)]
    )
    panels = {panel["panel_id"]: panel for panel in run_korea_fixed_panels(bars, usdkrw, bars)}
    records = panels["overnight_intraday"]["rows"]
    assert records[-1]["overnight_return"] == pytest.approx(0.05)
    assert records[-1]["intraday_return"] == pytest.approx(110 / 105 - 1)
    gap = panels["usdkrw_0900_gap"]["rows"]
    assert gap == [
        {
            "session_date": "2024-12-31",
            "usdkrw_gap": pytest.approx(0.01),
            "intraday_return": pytest.approx(110 / 105 - 1),
            "condition": "positive",
        }
    ]
    assert panels["usdkrw_0900_gap"]["conditional"] == {
        "positive": {"count": 1, "mean_intraday_return": pytest.approx(110 / 105 - 1)}
    }
    windows = panels["b14_session_windows"]["rows"]
    assert windows == [
        {
            "session_date": "2024-12-31",
            "window": "china_hong_kong_open",
            "window_return": pytest.approx(108 / 106 - 1),
        }
    ]
    assert panels["ktb_kospi_usd_correlation"]["status"] == "NOT_AVAILABLE"


@pytest.mark.parametrize("late_quote", [False, True])
def test_fixed_panels_never_substitute_a_later_usdkrw_open(late_quote: bool) -> None:
    bars = _prices([(30, 6, 30, 100, 100), (31, 0, 0, 105, 105), (31, 6, 30, 110, 110)])
    usdkrw = _prices([(30, 6, 45, 1300, 1300), (31, 0, int(not late_quote), 1500, 1500)])
    if late_quote:
        usdkrw = usdkrw.with_columns(
            pl.when(pl.col("ts").dt.day() == 31)
            .then(pl.col("ts") + pl.duration(minutes=1))
            .otherwise(pl.col("ts"))
            .alias("available_time")
        )
    result = run_korea_fixed_panels(bars, usdkrw, bars)
    assert next(item for item in result if item["panel_id"] == "usdkrw_0900_gap")["rows"] == []


def test_rolling_correlation_reports_a_measured_breakdown() -> None:
    days = [date(2024, 10, 1) + timedelta(days=index) for index in range(41)]
    returns = [index / 10_000 for index in range(1, 41)]
    bond_returns = returns[:20] + [(-1) ** index / 1000 for index in range(20)]

    def prices(changes: list[float]) -> pl.DataFrame:
        closes = [100.0]
        for change in changes:
            closes.append(closes[-1] * (1 + change))
        return pl.DataFrame({"ts": days, "close": closes})

    panels = run_korea_fixed_panels(prices(returns), prices(returns), prices(bond_returns))
    result = next(panel for panel in panels if panel["panel_id"] == "ktb_kospi_usd_correlation")
    assert result["window_sessions"] == 20
    assert result["status"] == "AVAILABLE"
    assert len(result["rows"]) == 3
    row = next(row for row in result["rows"] if row["pair"] == "ktb_kospi")
    assert row["session_date"] == days[-1].isoformat()
    assert row["baseline_correlation"] == pytest.approx(1.0)
    expected = -((3 / (20**2 - 1)) ** 0.5)
    assert row["rolling_correlation"] == pytest.approx(expected)
    assert row["absolute_correlation_change"] == pytest.approx(abs(expected) - 1)


def test_factsheet_has_confirmed_clocks_costs_and_data_gaps() -> None:
    path = Path(__file__).resolve().parents[2] / "silos" / "korea" / "factsheet.yaml"
    sheet = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert sheet["timezone"] == "Asia/Seoul"
    assert sheet["sessions"]["research_regular"] == ["09:00", "15:45"]
    assert sheet["sessions"]["krx_cash"] == ["09:00", "15:30"]
    assert sheet["sessions"]["b14"]["japan_lunch"] == ["11:30", "12:30"]
    assert sheet["sessions"]["b14"]["taiwan_close"] == "14:30"
    assert [
        sheet["costs"][key]["pessimistic_round_trip_ticks"]
        for key in ("kosdaq150_futures", "kospi200_futures", "usdkrw_futures")
    ] == [12, 4, 3.2]
    assert sheet["costs"]["domestic_etf"]["b07_stock_reference"][-2] == [200000, 500]
    assert set(sheet["unavailable"].values()) == {"NOT_AVAILABLE"}
