"""State the rules the host enforces on an artifact inside the schema the model receives.

Each validator builds its own rule list from the constants it checks with, so the prompt
and the validator cannot drift apart.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

__all__ = ["REQUIREMENTS_HEADER", "listed", "with_requirements"]

REQUIREMENTS_HEADER = "Host-enforced requirements (an artifact that breaks one is rejected):"


def listed(values: Iterable[str]) -> str:
    return ", ".join(sorted(values))


def with_requirements(schema: dict[str, Any], requirements: Sequence[str]) -> dict[str, Any]:
    """``schema`` with ``requirements`` as its description (compiled into prompt layer 6)."""
    return {**schema, "description": "\n- ".join([REQUIREMENTS_HEADER, *requirements])}
