"""Polite GETs through the guarded client, and strict parsing of the correlation response."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from typing import Any, NoReturn

from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade
from core.exceptions import PolicyViolationError
from silos.worldquant.check_response import identifier, subject_problems, trust_problems

__all__ = [
    "BrainReadError",
    "BrainStopError",
    "Correlation",
    "PoliteReader",
    "parse_correlation",
    "retry_after_seconds",
    "run_steps",
]

_BACKOFF_FIRST_SEC = 5.0
_BACKOFF_MAX_SEC = 120.0
_ROUNDING = 1e-4  # max and the rows may be rounded differently. The higher one is used


# Work that hands back the seconds it wants to wait. One thread can so take turns between several.
type Steps[T] = Generator[float, None, T]


def run_steps[T](steps: Steps[T]) -> T:
    """Do the work alone, sleeping whenever it wants to wait."""
    while True:
        try:
            wait = next(steps)
        except StopIteration as done:
            result: T = done.value
            return result
        if wait > 0:
            time.sleep(wait)


class BrainReadError(PolicyViolationError):
    """One request failed for good. Another request may still work."""


class BrainStopError(BrainReadError):
    """Session, connection or rate limit: no further request makes sense now."""


def retry_after_seconds(retry_after: str | None) -> float | None:
    try:
        value = float(retry_after or "")
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


class PoliteReader:
    """Serial reads that honour Retry-After within a time limit.

    ``wait_sec`` limits each read, or with ``shared`` all reads together. After a refusal that
    another request cannot change, no further request is sent.
    """

    def __init__(
        self,
        client: SafeWqbSessionFacade,
        *,
        wait_sec: float,
        interval_sec: float = 0.0,
        shared: bool = False,
    ) -> None:
        self.client = client
        self.requests = 0
        self.session_lost = False
        self._wait = wait_sec
        self._interval = interval_sec
        self._deadline = time.monotonic() + wait_sec if shared else None
        self._stopped: str | None = None

    def remaining(self) -> float:
        return self._wait if self._deadline is None else self._deadline - time.monotonic()

    def _stop(self, reason: str) -> NoReturn:
        self._stopped = reason
        raise BrainStopError(reason)

    def read(
        self, call: Callable[[SafeWqbSessionFacade], Any], *, pending_until: float | None = None
    ) -> Any:
        return run_steps(self.read_steps(call, pending_until=pending_until))

    def read_steps(
        self, call: Callable[[SafeWqbSessionFacade], Any], *, pending_until: float | None = None
    ) -> Steps[Any]:
        """The result of ``call``, repeated while BRAIN throttles or still calculates.

        A calculation that is not ready at ``pending_until`` fails alone, so that the time that
        is left can go to other reads.
        """
        if self._stopped is not None:
            raise BrainStopError(self._stopped)
        yield self._interval if self.requests else 0.0  # others get a turn before each request
        if self.remaining() <= 0:
            self._stop("The time for this alpha is used up. Try again later")
        deadline = time.monotonic() + self.remaining()
        backoff = _BACKOFF_FIRST_SEC
        while True:
            self.requests += 1
            body = call(self.client)
            status, error = self.client.http_status, self.client.request_error
            throttled = status in (429, 503)
            ready = status is None or status >= 300 or self.client.retry_after is None
            if not throttled and ready:
                break
            wait = retry_after_seconds(self.client.retry_after)
            if wait is None:
                wait, backoff = backoff, min(backoff * 2, _BACKOFF_MAX_SEC)
            alone = not throttled and pending_until is not None
            limit = min(deadline, pending_until) if alone and pending_until else deadline
            text = f"{error}. BRAIN wants {wait:.0f}s more. Try again later"
            if in_time := time.monotonic() + wait <= limit:
                yield wait
                in_time = time.monotonic() <= limit  # the PC may have slept longer
            if not in_time:
                if alone:
                    raise BrainReadError(text)
                self._stop(text)
        self.session_lost = status == 401
        if status in (401, 403) or (status is None and error):
            self._stop(error or f"BRAIN HTTP {status}")
        return body

    def get(self, path: str, *, pending_until: float | None = None) -> Any:
        return run_steps(self.get_steps(path, pending_until=pending_until))

    def get_steps(self, path: str, *, pending_until: float | None = None) -> Steps[Any]:
        # Deadline 0: the pinned client must not wait by itself, it caps Retry-After.
        body = yield from self.read_steps(
            lambda client: client.get_json(path, 0), pending_until=pending_until
        )
        if self.client.request_error or body is None:
            raise BrainReadError(self.client.request_error or "BRAIN returned no JSON")
        return body


@dataclass(frozen=True)
class Correlation:
    value: float
    peers: tuple[tuple[str, float], ...] = ()  # highest first, self correlation only
    note: str = ""


def _ratio(value: object, label: str) -> float:
    if type(value) not in (int, float) or not -1 <= value <= 1:  # type: ignore[operator]
        raise BrainReadError(f"{label} is not a correlation ({type(value).__name__})")
    return float(value)  # type: ignore[arg-type]


def parse_correlation(
    kind: str,
    body: object,
    alpha_id: str,
    explain: Callable[[object], str],
    *,
    settings: Mapping[str, Any] | None = None,
    expression: str | None = None,
) -> Correlation:
    """Read one /alphas/{id}/correlations/{self|prod} body. Any unexpected shape raises.

    The self list has one row per alpha, so its value comes from the ``correlation`` column
    without the alpha itself. The prod body is a histogram, so only its ``max`` is usable.
    """
    if not isinstance(body, dict):
        raise BrainReadError("not a JSON object")
    if problems := trust_problems(body):
        raise BrainReadError("; ".join(problems))
    if wrong := subject_problems(body, alpha_id, settings, expression):  # its rows are peers
        raise BrainReadError("; ".join(wrong))
    if kind == "prod":
        return Correlation(_ratio(body.get("max"), "max"))
    schema, records = body.get("schema"), body.get("records")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, list) or not isinstance(records, list):
        raise BrainReadError("no schema or records")
    columns = [item.get("name") if isinstance(item, dict) else None for item in properties]
    if columns.count("id") != 1 or columns.count("correlation") != 1:
        shown = explain(", ".join(map(str, columns)))[:200]
        raise BrainReadError(f"expected the columns id and correlation, got: {shown}")
    at_id, at_value = columns.index("id"), columns.index("correlation")
    rows: dict[str, float] = {}
    for row in records:
        if not isinstance(row, list) or len(row) != len(columns):
            raise BrainReadError("a row does not match the columns")
        peer = identifier(row[at_id])
        if peer is None or peer in rows:
            raise BrainReadError("unusable or repeated alpha id")
        rows[peer] = _ratio(row[at_value], "a row")
    peers = {peer: value for peer, value in rows.items() if peer != alpha_id}
    if not peers:
        raise BrainReadError("no other alpha in the list")
    highest = max(peers.values())

    # The list may be cut short. Its max proves that nothing higher is missing, unless the max
    # is the alpha itself. Then only the row count can prove it.
    count = body.get("count")
    if type(count) is int and count < len(rows):
        raise BrainReadError("count is smaller than the number of rows")
    complete = type(count) is int and count == len(rows)
    if body.get("max") is not None:
        top = _ratio(body["max"], "max")
        if abs(top - max(rows.values())) > _ROUNDING:
            raise BrainReadError("max disagrees with the rows")
        if abs(top - highest) <= _ROUNDING:
            highest, complete = max(highest, top), True
    if not complete:
        raise BrainReadError("nothing shows that the list has every alpha")
    return Correlation(
        highest,
        tuple(sorted(peers.items(), key=lambda p: (-p[1], p[0]))),
        "The list contains the alpha itself. Its own row was left out" if alpha_id in rows else "",
    )
