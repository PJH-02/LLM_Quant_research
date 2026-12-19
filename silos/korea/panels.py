"""Deterministic Korea monitoring for price series admitted by the caller."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from math import isfinite
from pathlib import Path
from statistics import StatisticsError, correlation, mean
from typing import Any

import polars as pl
import yaml

from .data_adapter import _DAILY_DATE_COLUMNS, _DAY, _KST

_OPEN = time(9)
_CASH_CLOSE = time(15, 30)
_FUTURES_CLOSE = time(15, 45)
_B14_RADIUS = timedelta(minutes=5)
_CORRELATION_WINDOW = 20


@dataclass(frozen=True)
class _Quote:
    opening: float | None
    closing: float
    available_at: datetime


@dataclass
class _Session:
    daily: _Quote | None = None
    quotes: dict[time, _Quote] = field(default_factory=dict)
    uses_bar_end: bool = False

    def open_price(self) -> float | None:
        if self.daily is not None:
            return self.daily.opening
        # The first research minute ends at 09:01 on a bar-end feed.
        quote = self.quotes.get(time(9, 1) if self.uses_bar_end else _OPEN)
        return quote.opening if quote is not None else None

    def close_price(self, closing_time: time | None) -> float | None:
        if self.daily is not None:
            return self.daily.closing
        if closing_time is not None:
            quote = self.quotes.get(closing_time)
        else:
            quote = self.quotes.get(_FUTURES_CLOSE) or self.quotes.get(_CASH_CLOSE)
        return quote.closing if quote is not None else None


def _positive_price(value: object) -> float | None:
    if value is None:
        return None
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        raise TypeError("Korea panel price must be numeric")
    number = float(value.replace(",", "") if isinstance(value, str) else value)
    if not isfinite(number) or number <= 0:
        raise ValueError("Korea panel price must be finite and positive")
    return number


def _sessions(frame: pl.DataFrame) -> dict[date, _Session]:
    """Read one instrument from an adapter frame or a frame with Date-valued ts."""
    names = {name.casefold(): name for name in frame.columns}
    close_col = names.get("close") or names.get("종가") or names.get("tdd_clsprc")
    time_col = names.get("ts", names.get("date"))
    if frame.is_empty() or close_col is None or time_col is None:
        return {}
    open_col = names.get("open") or names.get("시가") or names.get("tdd_opnprc")
    uses_bar_end = "bar_end" in names or "bar_end_kst" in names
    date_col = next((name for key, name in names.items() if key in _DAILY_DATE_COLUMNS), None)
    sessions: dict[date, _Session] = {}
    for row in frame.iter_rows(named=True):
        ts = row[time_col]
        closing = _positive_price(row[close_col])
        if closing is None:
            continue
        if not isinstance(ts, date):
            raise TypeError("Korea panel ts must be Date or a timezone-aware Datetime")
        opening = _positive_price(row[open_col]) if open_col is not None else None
        if isinstance(ts, datetime):
            if ts.utcoffset() is None:
                raise ValueError("Korea panel ts must be timezone-aware")
            local = ts.astimezone(_KST)
            session_date = local.date()
            raw_date = row.get(date_col) if date_col is not None else None
            daily = (
                ts.time() == time(0)
                and isinstance(raw_date, str)
                and _DAY.fullmatch(raw_date) is not None
            )
            available = row.get("available_time", ts)
            if not isinstance(available, datetime) or available.utcoffset() is None:
                raise ValueError("Korea panel available_time must be timezone-aware")
            if available < ts:
                raise ValueError("Korea panel available_time precedes ts")
        else:
            session_date = ts
            daily = True
            local = datetime.combine(ts, _FUTURES_CLOSE, tzinfo=_KST)
            available = local
        session = sessions.setdefault(session_date, _Session(uses_bar_end=uses_bar_end))
        quote = _Quote(opening, closing, available)
        if daily:
            if session.daily is not None:
                raise ValueError("Korea panels require a single instrument per session")
            session.daily = quote
        else:
            clock = local.time()
            if clock in session.quotes:
                raise ValueError("Korea panels require a single instrument per timestamp")
            session.quotes[clock] = quote
    return dict(sorted(sessions.items()))


def _decompose(bars: dict[date, _Session]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    previous_close: float | None = None
    for day, session in bars.items():
        opening = session.open_price()
        closing = session.close_price(None)
        if opening is not None:
            overnight = opening / previous_close - 1 if previous_close is not None else None
            intraday = closing / opening - 1 if closing is not None else None
            if overnight is not None or intraday is not None:
                rows.append(
                    {
                        "session_date": day.isoformat(),
                        "overnight_return": overnight,
                        "intraday_return": intraday,
                    }
                )
        previous_close = closing
    return rows


def _usdkrw_gaps(
    bars: dict[date, _Session], usdkrw: dict[date, _Session], decomposition: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, dict[str, int | float]]]:
    intraday = {row["session_date"]: row["intraday_return"] for row in decomposition}
    rows: list[dict[str, Any]] = []
    for prior, day in pairwise(bars):
        previous, session = usdkrw.get(prior), usdkrw.get(day)
        if previous is None or session is None:
            continue
        timestamp = datetime.combine(day, _OPEN, tzinfo=_KST)
        quote = session.quotes.get(_OPEN)
        previous_quote = previous.daily or previous.quotes.get(_FUTURES_CLOSE)
        result = intraday.get(day.isoformat())
        if (
            quote is None
            or quote.opening is None
            or quote.available_at > timestamp
            or previous_quote is None
            or previous_quote.available_at > timestamp
            or result is None
        ):
            continue
        gap = quote.opening / previous_quote.closing - 1
        condition = "positive" if gap > 0 else "negative" if gap < 0 else "flat"
        rows.append(
            {
                "session_date": day.isoformat(),
                "usdkrw_gap": gap,
                "intraday_return": result,
                "condition": condition,
            }
        )
    conditional = {}
    for condition in ("positive", "negative", "flat"):
        group = [row["intraday_return"] for row in rows if row["condition"] == condition]
        if group:
            conditional[condition] = {"count": len(group), "mean_intraday_return": mean(group)}
    return rows, conditional


def _b14_windows() -> dict[str, tuple[time, time]]:
    path = Path(__file__).with_name("factsheet.yaml")
    sheet = yaml.safe_load(path.read_text(encoding="utf-8"))
    windows = {}
    for name, value in sheet["sessions"]["b14"].items():
        if isinstance(value, str):
            center = datetime.combine(date.min, time.fromisoformat(value))
            windows[name] = ((center - _B14_RADIUS).time(), (center + _B14_RADIUS).time())
        else:
            start, end = value
            windows[name] = (time.fromisoformat(start), time.fromisoformat(end))
    return windows


def _session_returns(bars: dict[date, _Session]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, (start, end) in _b14_windows().items():
        for day, session in bars.items():
            first, last = session.quotes.get(start), session.quotes.get(end)
            if (
                first is not None
                and last is not None
                and first.available_at <= datetime.combine(day, start, tzinfo=_KST)
                and last.available_at <= datetime.combine(day, end, tzinfo=_KST)
            ):
                rows.append(
                    {
                        "session_date": day.isoformat(),
                        "window": name,
                        "window_return": last.closing / first.closing - 1,
                    }
                )
    return rows


def _correlation_breakdown(
    bars: dict[date, _Session], usdkrw: dict[date, _Session], ktb: dict[date, _Session]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    days = sorted(bars.keys() & usdkrw.keys() & ktb.keys())
    closes: dict[date, tuple[float, float, float]] = {}
    for day in days:
        kospi = bars[day].close_price(None)
        usd = usdkrw[day].close_price(_FUTURES_CLOSE)
        bond = ktb[day].close_price(_FUTURES_CLOSE)
        if kospi is not None and usd is not None and bond is not None:
            closes[day] = kospi, usd, bond

    returns = [
        (day, tuple(value / prior - 1 for value, prior in zip(current, previous, strict=True)))
        for (_, previous), (day, current) in pairwise(closes.items())
    ]
    rows: list[dict[str, Any]] = []
    skipped_pairs: dict[str, int] = {}
    for end in range(2 * _CORRELATION_WINDOW, len(returns) + 1):
        latest = returns[end - _CORRELATION_WINDOW : end]
        baseline = returns[end - 2 * _CORRELATION_WINDOW : end - _CORRELATION_WINDOW]
        for name, x, y in (("ktb_kospi", 2, 0), ("kospi_usdkrw", 0, 1), ("ktb_usdkrw", 2, 1)):
            try:
                prior_corr = correlation([r[x] for _, r in baseline], [r[y] for _, r in baseline])
                recent_corr = correlation([r[x] for _, r in latest], [r[y] for _, r in latest])
            except StatisticsError:  # Pearson correlation is undefined for a constant series.
                skipped_pairs[name] = skipped_pairs.get(name, 0) + 1
                continue
            rows.append(
                {
                    "session_date": latest[-1][0].isoformat(),
                    "pair": name,
                    "baseline_correlation": prior_corr,
                    "rolling_correlation": recent_corr,
                    "absolute_correlation_change": abs(recent_corr) - abs(prior_corr),
                }
            )
    return rows, skipped_pairs


def _result(panel_id: str, rows: list[dict[str, Any]], **metadata: Any) -> dict[str, Any]:
    return {
        "panel_id": panel_id,
        "status": "AVAILABLE" if rows else "NOT_AVAILABLE",
        "rows": rows,
        **metadata,
    }


def run_korea_fixed_panels(
    bars: pl.DataFrame, usdkrw: pl.DataFrame, ktb: pl.DataFrame
) -> list[dict[str, Any]]:
    """Run the four panels supported by KOSPI, USD/KRW and KTB inputs.

    The Nasdaq beta-relative gap and leveraged ETF closing-flow proxy require
    their own source series.
    """
    kospi_sessions = _sessions(bars)
    usdkrw_sessions = _sessions(usdkrw)
    ktb_sessions = _sessions(ktb)
    decomposition = _decompose(kospi_sessions)
    gaps, conditional = _usdkrw_gaps(kospi_sessions, usdkrw_sessions, decomposition)
    correlations, skipped_pairs = _correlation_breakdown(
        kospi_sessions, usdkrw_sessions, ktb_sessions
    )
    return [
        _result("overnight_intraday", decomposition),
        _result("usdkrw_0900_gap", gaps, conditional=conditional),
        _result("b14_session_windows", _session_returns(kospi_sessions)),
        _result(
            "ktb_kospi_usd_correlation",
            correlations,
            window_sessions=_CORRELATION_WINDOW,
            skipped_pairs=skipped_pairs,
        ),
    ]
