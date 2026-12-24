"""Candidate reports of the WQ search commands: one file per campaign and run mode."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal

from core.exceptions import PolicyViolationError

__all__ = ["RunMode", "read_entries", "report_path", "write_report"]

RunMode = Literal["live", "offline"]
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def report_path(directory: Path, kind: str, campaign_id: str) -> Path:
    """A plain ASCII id keeps its own name; any other id also gets a hash, so ids never share it."""
    safe = _UNSAFE.sub("_", campaign_id)
    if safe != campaign_id:
        safe += f"-{hashlib.sha256(campaign_id.encode()).hexdigest()[:12]}"
    return directory / f"{kind}_{safe}.json"


def read_entries(
    path: Path, campaign_id: str, mode: RunMode, *, unmarked: RunMode | None = None
) -> list[dict[str, Any]]:
    """Entries of an earlier run, refused unless campaign and mode are the same.

    ``unmarked`` is the mode to assume for a file written before reports named their mode.
    """
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("submittable"), list):
        raise TypeError(f"unexpected report format: {path}")
    found = (raw.get("campaign_id"), raw.get("mode", unmarked))
    if found != (campaign_id, mode):
        raise PolicyViolationError(
            f"report {path} belongs to campaign and mode {found}, not {(campaign_id, mode)}. "
            "Move it away or use another campaign id."
        )
    entries: list[dict[str, Any]] = raw["submittable"]
    return entries


def write_report(
    path: Path, campaign_id: str, mode: RunMode, entries: list[dict[str, Any]], body: list[str]
) -> Path:
    """Write the JSON and its Markdown twin, and return the Markdown path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = {"campaign_id": campaign_id, "mode": mode, "submittable": entries}
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
    if mode == "live":
        head = [
            f"# WQ SUBMITTABLE candidates - {campaign_id}",
            "",
            "Manual submission only (UD-04): submit these in BRAIN yourself.",
        ]
    else:
        head = [
            f"# OFFLINE TEST - {campaign_id}",
            "",
            "Invented responses from a fixture file, not BRAIN results. No real alpha is listed.",
        ]
    markdown = path.with_suffix(".md")
    markdown.write_text("\n".join([*head, "", *body]), encoding="utf-8")
    return markdown
