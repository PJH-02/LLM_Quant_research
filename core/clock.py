"""UTC timestamp format shared with core.schemas._UtcTimestamp."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

UTC_TIMESTAMP_FORMAT: Final = "%Y-%m-%dT%H:%M:%S.%fZ"


def utc_iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("utc_iso requires a timezone-aware datetime")
    return moment.astimezone(UTC).strftime(UTC_TIMESTAMP_FORMAT)


def utc_now_iso() -> str:
    return utc_iso(datetime.now(UTC))
