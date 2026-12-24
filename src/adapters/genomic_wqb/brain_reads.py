"""Polite GETs through the guarded client, and strict parsing of the correlation response."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any

from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade
from core.exceptions import PolicyViolationError

__all__ = ["BrainReadError", "BrainStopError", "Correlation", "PoliteReader", "parse_correlation"]

_BACKOFF_FIRST_SEC = 5.0
_BACKOFF_MAX_SEC = 120.0


class BrainReadError(PolicyViolationError):
    """One request failed for good. Another request may still work."""


class BrainStopError(BrainReadError):
    """Session, connection or rate limit: no further request makes sense now."""


def _seconds(retry_after: str | None) -> float | None:
    try:
        value = float(retry_after or "")
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


class PoliteReader:
    """Serial reads that honour Retry-After and never wait longer than ``max_wait_sec`` each."""

    def __init__(
        self, client: SafeWqbSessionFacade, *, max_wait_sec: float, interval_sec: float = 0.0
    ) -> None:
        self._client = client
        self._max_wait = max_wait_sec
        self._interval = interval_sec
        self.requests = 0

    def get(self, path: str) -> Any:
        waited = 0.0
        backoff = _BACKOFF_FIRST_SEC
        if self._interval and self.requests:
            time.sleep(self._interval)
        while True:
            self.requests += 1
            # Deadline 0: the pinned client must not wait by itself, it caps Retry-After.
            body = self._client.get_json(path, 0)
            status, error = self._client.http_status, self._client.request_error
            pending = status is not None and status < 300 and self._client.retry_after is not None
            if status not in (429, 503) and not pending:
                break
            wait = _seconds(self._client.retry_after)
            if wait is None:
                wait, backoff = backoff, min(backoff * 2, _BACKOFF_MAX_SEC)
            if waited + wait > self._max_wait:
                raise BrainStopError(
                    f"{error}. Waited {waited:.0f}s, BRAIN wants {wait:.0f}s more. Try again later"
                )
            time.sleep(wait)
            waited += wait
        if status in (401, 403):
            raise BrainStopError(error or f"BRAIN HTTP {status}")
        if status is None and error:
            raise BrainStopError(error)
        if error or body is None:
            raise BrainReadError(error or "BRAIN returned no JSON")
        return body


@dataclass(frozen=True)
class Correlation:
    value: float
    peers: tuple[tuple[str, float], ...] = ()  # highest first, self correlation only


def _ratio(value: object, label: str) -> float:
    if type(value) not in (int, float) or not -1 <= value <= 1:  # type: ignore[operator]
        raise BrainReadError(f"{label} is not a correlation: {value!r}")
    return float(value)  # type: ignore[arg-type]


def parse_correlation(kind: str, body: object, alpha_id: str) -> Correlation:
    """Read one /alphas/{id}/correlations/{self|prod} body. Any unexpected shape raises.

    The self list has one row per alpha, so its value comes from the ``correlation`` column
    without the alpha itself. The prod body is a histogram, so only its ``max`` is usable.
    """
    if not isinstance(body, dict):
        raise BrainReadError(f"{kind} correlation: not a JSON object")
    if kind == "prod":
        return Correlation(_ratio(body.get("max"), "prod max"))
    schema, records = body.get("schema"), body.get("records")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, list) or not isinstance(records, list):
        raise BrainReadError("self correlation: no schema or records")
    columns = [item.get("name") if isinstance(item, dict) else None for item in properties]
    if columns.count("id") != 1 or columns.count("correlation") != 1:
        raise BrainReadError(f"self correlation: unexpected columns {columns}")
    at_id, at_value = columns.index("id"), columns.index("correlation")
    peers: dict[str, float] = {}
    for row in records:
        if not isinstance(row, list) or len(row) != len(columns):
            raise BrainReadError("self correlation: a row does not match the columns")
        peer = row[at_id]
        if not isinstance(peer, str) or not peer.strip() or peer in peers:
            raise BrainReadError("self correlation: missing or repeated alpha id")
        peers[peer] = _ratio(row[at_value], "self correlation")
    has_itself = peers.pop(alpha_id, None) is not None
    values = list(peers.values())
    if body.get("max") is not None:
        top = _ratio(body["max"], "self max")
        # The list may be cut short, so a higher max counts, unless it is the alpha itself.
        if not has_itself:
            values.append(top)
    if not values:
        raise BrainReadError("self correlation: no other alpha in the list")
    return Correlation(max(values), tuple(sorted(peers.items(), key=lambda p: (-p[1], p[0]))))
