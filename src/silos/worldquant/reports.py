"""Candidate reports of the WQ search commands: one file per campaign and run mode."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from core.exceptions import PolicyViolationError

__all__ = ["RunMode", "append_report", "read_entries", "report_path"]

RunMode = Literal["live", "offline"]
Render = Callable[[int, dict[str, Any]], list[str]]  # number and entry -> Markdown lines


def report_path(directory: Path, kind: str, campaign_id: str) -> Path:
    """The hash keeps ids apart that differ only in letter case or in unsafe characters."""
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", campaign_id)
    digest = hashlib.sha256(campaign_id.encode()).hexdigest()[:12]
    return directory / f"{kind}_{safe}-{digest}.json"


def read_entries(
    path: Path, campaign_id: str, mode: RunMode, render: Render
) -> list[dict[str, Any]]:
    """Entries of earlier runs, refused unless this run could write them again."""
    source = path
    if not path.exists():  # written before every name got a hash
        source = path.with_name(re.sub(r"-[0-9a-f]{12}\.json$", ".json", path.name))
        if not source.exists():
            return []
    raw = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("submittable"), list):
        raise PolicyViolationError(f"unexpected report format: {source}")
    if source != path and raw.get("campaign_id") != campaign_id:
        return []  # an old name that another campaign got first
    found = (raw.get("campaign_id"), raw.get("mode"))
    if found != (campaign_id, mode):
        raise PolicyViolationError(
            f"report {source} belongs to campaign and mode {found}, not {(campaign_id, mode)}. "
            "Move it away or use another campaign id."
        )
    entries: list[dict[str, Any]] = raw["submittable"]
    for number, entry in enumerate(entries, 1):
        try:
            render(number, entry)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise PolicyViolationError(
                f"entry {number} of report {source} is not readable: {type(exc).__name__}: {exc}"
            ) from exc
    return entries


def append_report(
    path: Path, campaign_id: str, mode: RunMode, new: list[dict[str, Any]], render: Render
) -> dict[str, str | None]:
    """Add entries to the JSON and its Markdown twin.

    A failure is returned, not raised: the caller still has to print the successes it paid for.
    """
    markdown = path.with_suffix(".md")
    try:
        entries = [*read_entries(path, campaign_id, mode, render), *new]
        path.parent.mkdir(parents=True, exist_ok=True)
        content = {"campaign_id": campaign_id, "mode": mode, "submittable": entries}
        _replace(path, json.dumps(content, ensure_ascii=False, indent=2))
        if mode == "live":
            title = f"# WQ SUBMITTABLE candidates - {campaign_id}"
            note = "Manual submission only (UD-04): submit these in BRAIN yourself."
        else:
            title = f"# OFFLINE TEST - {campaign_id}"
            note = "Invented responses from a fixture file, not BRAIN results. No real alpha is listed."
        body = [line for number, e in enumerate(entries, 1) for line in render(number, e)]
        _replace(markdown, "\n".join([title, "", note, "", *body]))
    except (OSError, TypeError, ValueError, PolicyViolationError) as exc:
        return {"report_path": None, "report_error": f"{type(exc).__name__}: {exc}"}
    return {"report_path": str(markdown), "report_error": None}


def _replace(path: Path, text: str) -> None:
    """An interrupted write must not destroy the entries of earlier runs."""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)
