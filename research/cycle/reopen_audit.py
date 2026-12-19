"""Select a reproducible, REFUTED-only target for an independent audit."""

from __future__ import annotations

import json
import math
import random
from typing import Any

from core.contracts import canonical_json_hash


def _object(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    return dict(value) if isinstance(value, dict) else {}


def _score(row: dict[str, Any], payload: dict[str, Any]) -> float:
    for value in (
        row.get("audit_score"),
        payload.get("audit_score"),
        row.get("sharpe"),
        payload.get("sharpe"),
    ):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return float(value)
    return -math.inf


class ReopenAuditor:
    def select_audit_target(
        self,
        scope_verdicts: list[dict[str, Any]],
        *,
        seed: int,
    ) -> dict[str, Any] | None:
        """Sample a scope uniformly and return its highest-ranked eligible past Card."""
        current: dict[str, dict[str, Any]] = {}
        conflicts: set[str] = set()
        for row in sorted(scope_verdicts, key=lambda entry: entry.get("seq_id", 0)):
            identity = row.get("verdict_id") or canonical_json_hash(row)
            if identity in current and current[identity].get("outcome") != row.get("outcome"):
                conflicts.add(identity)
            current[identity] = row
        best: dict[str, tuple[tuple[float, str], dict[str, Any]]] = {}
        for identity, row in current.items():
            payload = _object(row.get("payload_json", row.get("payload")))
            if (
                identity in conflicts
                or row.get("outcome") != "REFUTED"
                or "SUSPECT" in (row.get("status"), payload.get("status"))
            ):
                continue
            scope = _object(row.get("scope_json", row.get("scope")))
            for field in ("card_id", "card_version", "root_id", "campaign_id", "mandate_id"):
                scope.pop(field, None)
            scope_id = (
                canonical_json_hash(scope)
                if scope
                else (
                    row.get("scope_id") or row.get("hypothesis_version") or canonical_json_hash(row)
                )
            )
            rank = (_score(row, payload), canonical_json_hash(row))
            if scope_id not in best or rank > best[scope_id][0]:
                best[scope_id] = (rank, row)
        if not best:
            return None
        chosen = random.Random(seed).choice(sorted(best))
        return dict(best[chosen][1])
