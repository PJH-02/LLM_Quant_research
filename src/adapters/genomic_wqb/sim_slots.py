"""How many simulations of one account may run at once, learned from BRAIN's own answers."""

from __future__ import annotations

import math
from typing import Final

from core.exceptions import PolicyViolationError

__all__ = ["BrainBusyError", "SlotLimit"]

_BACKOFF_FIRST_SEC: Final = 5.0
_BACKOFF_MAX_SEC: Final = 60.0  # the longest time that a slot freed by someone else stays unnoticed
# With nothing of ours running, only the user's own browser can hold the slots. One simulation
# there takes minutes, so half an hour of refusals means that waiting longer will not help.
IDLE_WAIT_SEC: Final = 1800.0


class BrainBusyError(PolicyViolationError):
    """BRAIN took no simulation for a long time although none of ours was running."""


class SlotLimit:
    """HTTP 429 lowers the working limit to what BRAIN accepted. Later it is tried higher again."""

    def __init__(self, ceiling: int) -> None:
        if ceiling < 1:
            raise ValueError("at least one simulation must be allowed")
        self.ceiling = ceiling
        self.limit = ceiling
        self.running = 0
        self._retry_at = 0.0
        self._backoff = _BACKOFF_FIRST_SEC
        self._idle_since: float | None = None

    def wait(self, now: float) -> float:
        """Seconds until one more may be sent. Infinite if only a finished one can help."""
        if self.running >= self.ceiling:
            return math.inf
        if self.running < self.limit:
            return 0.0
        return max(0.0, self._retry_at - now)

    def accepted(self) -> None:
        self.running += 1
        self._idle_since = None
        if self.running > self.limit:
            self.limit = self.running
            self._backoff = _BACKOFF_FIRST_SEC

    def released(self) -> None:
        self.running -= 1

    def refused(self, now: float, retry_after: float | None) -> None:
        """BRAIN answered 429. Raises once waiting has lasted too long with nothing running."""
        self.limit = self.running
        wait = max(self._backoff, retry_after or 0.0)
        self._backoff = min(self._backoff * 2, _BACKOFF_MAX_SEC)
        self._retry_at = now + wait
        if self.running:
            self._idle_since = None
            return
        if self._idle_since is None:
            self._idle_since = now
        if self._retry_at - self._idle_since > IDLE_WAIT_SEC:
            waited = (now - self._idle_since) / 60
            raise BrainBusyError(
                f"BRAIN refuses every new simulation (HTTP 429, for {waited:.0f} minutes) while "
                f"none of this run is active, and asks to wait {wait:.0f}s more. Simulations "
                "started in the browser use the same slots, or the daily allowance is used up. "
                "Nothing was charged. Try again later"
            )
