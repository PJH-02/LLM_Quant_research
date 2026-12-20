"""Read local Korea sources within Zone A's IS boundary.

The pre-open check classifies both the supplied path and its resolved target.
A hard link is classified by its own path because it resolves to itself.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, time, timedelta, timezone
from math import isfinite
from pathlib import Path
from unicodedata import normalize

import polars as pl

from adapters.crypto_legacy.data_bridge import SealedAccessError
from core.exceptions import LookaheadViolationError

# The specification gives the same end-of-day wall clock for UTC inputs.
# KST bar-end files also apply the Korea calendar boundary to offset-stamped rows.
IS_END_KST = "2024-12-31 23:59:59.999"
SEALED_FILENAME_TOKENS: tuple[str, ...] = ("sealed_2025", "2026", "UDXUSD_2025")
_SEALED_MARKERS = ("sealed", *(token.casefold() for token in SEALED_FILENAME_TOKENS))

# IS observations use modern Korea Standard Time, which has no DST.
_KST = timezone(timedelta(hours=9), "Asia/Seoul")
_IS_END_DATE = datetime.fromisoformat(IS_END_KST).date()
_LAST_MILLISECOND = time(23, 59, 59, 999000)
_UTC_TYPE = pl.Datetime("us", "UTC")
_DAY = re.compile(r"[0-9]{4}(?P<sep>[-./]?)[0-9]{2}(?P=sep)[0-9]{2}")
_SUBMICROSECOND = re.compile(r"[.,][0-9]{6}[0-9]*[1-9][0-9]*(?=Z|[+-]|$)")
_ZONE_PARTITION = re.compile(r"(?:year=|month=)?20(?:2[5-9]|[3-9][0-9])(?:[-_][0-9]{2})*")
_TIME_COLUMNS = {
    "event_time": ("event_time", "t_event"),
    "available_time": ("available_time", "t_available"),
    "decision_time": ("decision_time", "t_decision"),
    "execution_time": ("execution_time", "t_execution"),
}
_DATE_COLUMNS = (
    "bar_end",
    "bar_end_kst",
    "bas_dd",
    "date",
    "datetime",
    "timestamp",
    "ts",
    "일자",
    "거래일자",
    "날짜",
    "일시",
    "time",
)
_DAILY_DATE_COLUMNS = {"bas_dd", "date", "일자", "거래일자", "날짜"}
_IDENTITY_COLUMNS = {
    "isu_cd",
    "isu_nm",
    "prod_nm",
    "symbol",
    "ticker",
    "contract",
    "종목코드",
    "종목명",
    "investor",
    "investor_type",
    "투자자",
    "cp",
    "program_type",
}
_NUMERIC_COLUMNS = {
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "adj close",
    "open_interest",
    "settlement",
    "setl_prc",
    "spot_prc",
    "acc_trdvol",
    "acc_trdval",
    "acc_opnint_qty",
    "opnprc",
    "hgprc",
    "lwprc",
    "clprc",
    "tdd_opnprc",
    "tdd_hgprc",
    "tdd_lwprc",
    "tdd_clsprc",
    "시가",
    "고가",
    "저가",
    "종가",
    "정산가",
    "거래량",
    "거래대금",
    "미결제약정",
    "순매수",
    "기관",
    "기타",
    "개인",
    "외국인",
    "합계",
}
_Value = str | int | float | datetime | None


def _checked_zone_a_path(path: Path) -> Path:
    def normalized(component: str) -> str:
        return normalize("NFKC", component).casefold().rstrip(" .")

    def check(candidate: Path) -> None:
        filename = normalized(candidate.name)
        if any(marker in filename for marker in _SEALED_MARKERS):
            raise SealedAccessError(f"SKIP_SEALED_BY_NAME: {candidate.name}")
        for component in candidate.parts[:-1]:
            name = normalized(component)
            if (
                any(marker in name for marker in _SEALED_MARKERS)
                or name.split("=", 1)[-1] == "oos"
                or _ZONE_PARTITION.fullmatch(name)
            ):
                raise SealedAccessError(f"SKIP_SEALED_BY_PATH: {candidate.name}")

    check(path)
    resolved = path.resolve()
    check(resolved)
    return resolved


def _decode(value: str, encoding: str) -> str:
    # Decode strictly only the header, date tokens, and retained rows. A bad byte in
    # an excluded row must not change the encoding or invalidate the retained sample.
    if any("\udc80" <= char <= "\udcff" for char in value):
        codec = "utf-8" if encoding == "utf-8-sig" else encoding
        return value.encode(codec, errors="surrogateescape").decode(codec)
    return value


def _timestamp(
    text: str,
    *,
    local_clock: bool,
    label: str,
    line: int,
    cutoff: date | None,
    audit_clock: bool = False,
) -> datetime | None:
    text = text.strip()
    date_only = _DAY.fullmatch(text) is not None
    try:
        parsed = datetime.fromisoformat(re.sub(r"[-./]", "", text) if date_only else text)
        undeclared_clock = parsed.tzinfo is None and not local_clock and not date_only
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_KST if local_clock else UTC)
        utc = parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"INVALID_TIMESTAMP: {label} at row {line}") from exc

    extra_precision = _SUBMICROSECOND.search(text) is not None
    if cutoff is not None:
        # Preserve YYYY-MM-DD boundaries in both the declared source clock and UTC.
        assert parsed.tzinfo is not None
        source_cap = datetime.combine(cutoff, _LAST_MILLISECOND, tzinfo=parsed.tzinfo)
        utc_cap = datetime.combine(cutoff, _LAST_MILLISECOND, tzinfo=UTC)
        upper = min(source_cap, utc_cap)
        if local_clock:
            upper = min(upper, datetime.combine(cutoff, _LAST_MILLISECOND, tzinfo=_KST))
        if utc > upper or (utc == upper and extra_precision):
            return None
    if extra_precision:
        raise ValueError(f"UNSUPPORTED_TIMESTAMP_PRECISION: {label} at row {line}")
    if audit_clock and undeclared_clock:
        raise ValueError(f"UNDECLARED_INTRADAY_CLOCK: {label} at row {line}")
    return utc


def _date_index(columns: dict[str, int], date_col: str | None) -> int:
    if date_col is not None and date_col.casefold() in columns:
        return columns[date_col.casefold()]
    if date_col is None:
        for candidate in _DATE_COLUMNS:
            if candidate in columns:
                return columns[candidate]
    raise ValueError("MISSING_DATE_COLUMN")


def _clock_indexes(columns: dict[str, int]) -> dict[str, int]:
    result: dict[str, int] = {}
    for canonical, aliases in _TIME_COLUMNS.items():
        present = [columns[alias] for alias in aliases if alias in columns]
        if len(present) > 1:
            raise ValueError(f"AMBIGUOUS_CLOCK_COLUMN: {canonical}")
        if present:
            result[canonical] = present[0]
    if ("decision_time" in result) != ("execution_time" in result):
        raise ValueError("INCOMPLETE_DECISION_EXECUTION_CLOCKS")
    return result


def _validate_clocks(
    ts: datetime, clocks: dict[str, datetime], is_bar_end: bool, line: int
) -> None:
    event = clocks.get("event_time", ts)
    available = clocks.get("available_time")
    if available is not None and event > available:
        raise LookaheadViolationError(f"EVENT_AFTER_AVAILABLE: row {line}")
    if is_bar_end and available != ts:
        raise LookaheadViolationError(f"BAR_END_AVAILABILITY_MISMATCH: row {line}")
    if "decision_time" in clocks:
        if available is None:
            raise ValueError(f"MISSING_AVAILABLE_TIME: row {line}")
        if available > clocks["decision_time"]:
            raise LookaheadViolationError(f"AVAILABLE_AFTER_DECISION: row {line}")
        if clocks["decision_time"] >= clocks["execution_time"]:
            raise LookaheadViolationError(f"DECISION_NOT_BEFORE_EXECUTION: row {line}")


def _value(value: object, column: str, encoding: str, line: int) -> _Value:
    if value is None:
        return None
    text = _decode(str(value), encoding).strip()
    if column.casefold() not in _NUMERIC_COLUMNS:
        return text or None
    if text in {"", "-", "--"}:
        return None
    number = text.replace(",", "")
    try:
        result = float(number)
        if not isfinite(result):
            raise ValueError()
        return int(number) if re.fullmatch(r"[+-]?[0-9]+", number) else result
    except ValueError as exc:
        raise ValueError(f"INVALID_NUMERIC_VALUE: {column} at row {line}") from exc


def _source_frame(
    rows: Iterable[Sequence[object]],
    *,
    date_col: str | None,
    is_bar_end_kst: bool | None,
    cutoff: date | None,
    encoding: str,
) -> pl.DataFrame:
    iterator = iter(rows)
    header = [_decode(str(item or ""), encoding).strip() for item in next(iterator, ())]
    columns = {name.casefold(): index for index, name in enumerate(header)}
    if not all(header) or len(columns) != len(header) or not header:
        raise ValueError("INVALID_HEADER")
    date_index = _date_index(columns, date_col)
    date_label = header[date_index]
    if len(header) < 2:
        raise ValueError("MISSING_DATA_COLUMNS")
    if "ts" in columns and columns["ts"] != date_index:
        raise ValueError("AMBIGUOUS_TIMESTAMP_COLUMN: ts")
    is_bar_end = (
        header[date_index].casefold() in {"bar_end", "bar_end_kst"}
        if is_bar_end_kst is None
        else is_bar_end_kst
    )
    clock_indexes = _clock_indexes(columns)
    identity_columns = [name for name in header if name.casefold() in _IDENTITY_COLUMNS]
    records: dict[tuple[_Value, ...], dict[str, _Value]] = {}
    for line, row in enumerate(iterator, start=2):
        if not row or all(value in ("", None) for value in row):
            continue
        if date_index >= len(row):
            raise ValueError(f"INVALID_ROW_WIDTH: row {line}")
        raw_date = row[date_index]
        # Excel date cells arrive as naive midnight datetimes.
        if (
            date_label.casefold() in _DAILY_DATE_COLUMNS
            and isinstance(raw_date, datetime)
            and raw_date.tzinfo is None
            and raw_date.time() == time.min
            and not is_bar_end
        ):
            raw_date = raw_date.date()
        raw_ts = _decode(str(raw_date), encoding)
        ts = _timestamp(
            raw_ts,
            local_clock=is_bar_end,
            label=date_label,
            line=line,
            cutoff=cutoff,
            audit_clock=date_col is None,
        )
        if ts is None:
            continue
        if is_bar_end and _DAY.fullmatch(raw_ts.strip()):
            raise ValueError(f"MISSING_BAR_END_CLOCK: row {line}")
        if len(row) != len(header):
            raise ValueError(f"INVALID_ROW_WIDTH: row {line}")
        decoded_clocks = {
            name: _timestamp(
                _decode(str(row[index]), encoding),
                local_clock=is_bar_end,
                label=name,
                line=line,
                cutoff=cutoff,
            )
            for name, index in clock_indexes.items()
        }
        clocks = {name: clock for name, clock in decoded_clocks.items() if clock is not None}
        if len(clocks) != len(decoded_clocks):
            continue
        if is_bar_end:
            clocks.setdefault("available_time", ts)
        _validate_clocks(ts, clocks, is_bar_end, line)
        record = {
            name: _value(row[index], name, encoding, line)
            for index, name in enumerate(header)
            if index != date_index and index not in clock_indexes.values()
        }
        if header[date_index] != "ts":
            record[header[date_index]] = raw_ts
        record.update(clocks)
        record["ts"] = ts
        key = (ts, *(record[name] for name in identity_columns))
        previous = records.setdefault(key, record)
        if previous != record:
            raise ValueError(f"CONFLICTING_DUPLICATE: row {line}")

    schema = dict.fromkeys(clock_indexes, _UTC_TYPE)
    schema["ts"] = _UTC_TYPE
    if is_bar_end:
        schema["available_time"] = _UTC_TYPE
    if not records:
        return pl.DataFrame(schema={**dict.fromkeys(header, pl.String()), **schema})
    return pl.from_dicts(
        list(records.values()), schema_overrides=schema, infer_schema_length=None
    ).sort("ts", maintain_order=True)


def _read_csv(
    path: Path, *, date_col: str | None, is_bar_end_kst: bool | None, cutoff: date | None
) -> pl.DataFrame:
    def read(encoding: str) -> pl.DataFrame:
        with path.open("r", encoding=encoding, errors="surrogateescape", newline="") as source:
            return _source_frame(
                csv.reader(source, strict=True),
                date_col=date_col,
                is_bar_end_kst=is_bar_end_kst,
                cutoff=cutoff,
                encoding=encoding,
            )

    try:
        return read("utf-8-sig")
    except UnicodeDecodeError:
        return read("cp949")


def load_korea_csv_pit_safe(
    csv_path: Path,
    *,
    date_col: str,
    is_bar_end_kst: bool = False,
    allow_zone_b_post_is: bool = False,
) -> pl.DataFrame:
    """Normalize a single CSV to UTC.

    A date-only ts is a session label. Naive datetimes use UTC unless
    is_bar_end_kst identifies a KST wall clock.
    """
    if type(allow_zone_b_post_is) is not bool:
        raise TypeError("allow_zone_b_post_is must be a bool")
    if type(is_bar_end_kst) is not bool:
        raise TypeError("is_bar_end_kst must be a bool")
    if allow_zone_b_post_is:
        return _read_csv(csv_path, date_col=date_col, is_bar_end_kst=is_bar_end_kst, cutoff=None)
    return _read_csv(
        _checked_zone_a_path(csv_path),
        date_col=date_col,
        is_bar_end_kst=is_bar_end_kst,
        cutoff=_IS_END_DATE,
    )
