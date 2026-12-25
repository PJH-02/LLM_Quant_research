"""One reading step for raw BRAIN responses: validated fields, or the reasons to refuse them.

Raw values are never copied into a message or a detail. Names must look like identifiers, and
anything that is not a finite number is reported by its type only.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from silos.worldquant.identity import METADATA as _METADATA
from silos.worldquant.identity import conflicts
from silos.worldquant.sim_settings import contradictions, stated

__all__ = [
    "CheckResponse",
    "finite_number",
    "has_fallback_marker",
    "identifier",
    "is_correlation_check",
    "is_correlation_value",
    "read_check_response",
    "subject_problems",
    "trust_problems",
]

GRID_KEYS = ("region", "universe", "delay")
_CORRELATION_CHECKS = frozenset({"SELF_CORRELATION", "PROD_CORRELATION", "POWER_POOL_CORRELATION"})
_WORST_FIRST = ("ERROR", "FAIL", "UNVERIFIED", "PENDING", "WARNING", "PASS")
_RESULTS = frozenset(_WORST_FIRST)
_AT_SUBMISSION = "UNVERIFIABLE_WITHOUT_SUBMIT"
_CORR_TOO_HIGH = "CORR_TOO_HIGH"
_FALLBACK_FLAGS = frozenset({"is_summary_fallback", "summary_fallback", "fallback"})
_FALLBACK_REASONS = frozenset({"fallback_reason", "summary_fallback_reason"})
_FINAL = frozenset({"COMPLETE", "COMPLETED", "OK", "PASS", "SUCCESS", "UNSUBMITTED"})
# These state a requirement or a block, wherever they are.
_CONTROL = frozenset(
    {
        "checks",
        "required_checks",
        "requires_submit_only_check",
        "submit_only",
        "corr_blocked_ids",
    }
)
_PEER_KEYS = ("blocked_ids", "corr_blocked_ids", "alpha_ids", "related_alphas")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,64}", re.ASCII)


def is_correlation_check(name: str) -> bool:
    return name in _CORRELATION_CHECKS


def is_correlation_value(name: str) -> bool:
    """Any check whose number is a correlation, also one with a name not seen before."""
    return "CORR" in name.upper()


def identifier(value: object) -> str | None:
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else None


def finite_number(value: object) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _dicts(root: object, *, skip: frozenset[str] = frozenset()) -> list[dict[Any, Any]]:
    """Every dict below ``root``. Iterative, so cyclic or very deep payloads terminate."""
    found: list[dict[Any, Any]] = []
    seen: set[int] = set()
    stack: list[Any] = [root]
    while stack:
        current = stack.pop()
        if not isinstance(current, (dict, list, tuple)) or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, dict):
            found.append(current)
            stack += [v for k, v in current.items() if k not in skip]
        else:
            stack += current
    return found


def _items(root: object, *, skip: frozenset[str] = frozenset()) -> list[tuple[str, Any]]:
    return [(str(k).strip().lower(), v) for d in _dicts(root, skip=skip) for k, v in d.items()]


def has_fallback_marker(root: object) -> bool:
    """A summary-fallback marker at any depth. Only None and False clear a flag."""
    for name, value in _items(root):
        blank = value is None or value is False
        if name in _FALLBACK_FLAGS and not blank:
            return True
        if name in _FALLBACK_REASONS and not blank and str(value).strip():
            return True
        if name == "source" and isinstance(value, str) and value.strip().upper() == "FALLBACK":
            return True
    return False


def trust_problems(root: object) -> list[str]:
    """Why a body is not a final, official answer. Holds for every BRAIN endpoint."""
    problems = ["the response is a summary fallback"] if has_fallback_marker(root) else []
    for name, value in _items(root, skip=_METADATA):
        text = value.strip().upper() if isinstance(value, str) else ""
        if name == "source" and value is not None and text != "OFFICIAL":
            problems.append("its source is not OFFICIAL")
        if name == "status" and value is not None and text not in _FINAL:
            problems.append("its status is not final")
    return list(dict.fromkeys(problems))


def subject_problems(
    body: dict[str, Any],
    alpha_id: str,
    requested: Mapping[str, Any] | None,
    expression: str | None,
) -> list[str]:
    """Every sign, at any depth, that a body is about another alpha or simulation."""
    found = [
        f"{name} differs from the requested simulation"
        for part in _dicts(body, skip=_METADATA)
        for name, _ in contradictions(requested or {}, part)
    ]
    return list(dict.fromkeys([*found, *conflicts(body, alpha_id, expression)]))


@dataclass(frozen=True)
class CheckResponse:
    """A /check body after validation. With ``problems`` it must not support any verdict."""

    checks: dict[str, str] = field(default_factory=dict)
    details: list[dict[str, Any]] = field(default_factory=list)
    required: tuple[str, ...] = ()
    grid: dict[str, Any] = field(default_factory=dict)
    submit_only: bool = False
    corr_failed: bool = False
    blocked_ids: tuple[str, ...] = ()
    malformed_numbers: tuple[str, ...] = ()
    fallback: bool = False
    problems: tuple[str, ...] = ()
    repeated: tuple[str, ...] = ()  # ``checks`` has the worst result, ``details`` every entry

    def named(self, result: str) -> list[str]:
        return [name for name, value in self.checks.items() if value == result]

    @property
    def waits_for_correlation(self) -> bool:
        """BRAIN still calculates a correlation and nothing else has settled the verdict."""
        repeated = any(map(is_correlation_check, self.repeated))
        settled = self.problems or repeated or self.named("FAIL")
        return not settled and any(map(is_correlation_check, self.named("PENDING")))


def _check_list(body: dict[str, Any], problems: list[str]) -> list[Any]:
    nested = body.get("is")
    envelopes = [body, nested] if isinstance(nested, dict) else [body]
    lists = [envelope["checks"] for envelope in envelopes if "checks" in envelope]
    known = {id(envelope) for envelope in envelopes}
    if any("checks" in d for d in _dicts(body, skip=frozenset({"checks"})) if id(d) not in known):
        problems.append("checks appear in an unknown place")
    if not lists:
        problems.append("there are no checks")
        return []
    if any(other != lists[0] for other in lists[1:]):
        problems.append("two check lists disagree")
    raw = lists[0]
    if isinstance(raw, dict):
        return [{"name": name, "result": result} for name, result in raw.items()]
    if not isinstance(raw, list) or not raw:
        problems.append("checks is not a filled list")
        return []
    return raw


def read_check_response(
    body: object,
    alpha_id: str,
    requested: Mapping[str, Any] | None = None,
    expression: str | None = None,
) -> CheckResponse:
    """Validate one /check body against the alpha and the simulation that it belongs to."""
    if not isinstance(body, dict):
        return CheckResponse(
            grid=_read_grid([dict(requested or {})], []), problems=("there is no check response",)
        )
    problems = trust_problems(body)
    metadata = [v for d in _dicts(body) for k, v in d.items() if k in _METADATA]
    misplaced = {name for name, _ in _items(metadata)} & _CONTROL
    problems += [f"{name} appears in an unknown place" for name in sorted(misplaced)]
    envelopes = _dicts(body, skip=_METADATA | {"checks"})
    grid = _read_grid([dict(requested or {}), *envelopes], problems)
    # Not every answer repeats the other settings, but one that does must repeat the same.
    problems += subject_problems(body, alpha_id, requested, expression)
    submit_only = False

    def flag(owner: dict[str, Any], key: str, label: str) -> bool:
        if key in owner and type(owner[key]) is not bool:
            problems.append(f"{label}{key} is {type(owner[key]).__name__}, not bool")
        return owner.get(key) is True

    required: list[str] = []
    listed_peers: list[str] = []
    for envelope in envelopes:
        submit_only |= flag(envelope, "requires_submit_only_check", "")
        for key, into in (("required_checks", required), ("corr_blocked_ids", listed_peers)):
            if key not in envelope:
                continue
            names = envelope[key]
            if not isinstance(names, list) or not all(map(identifier, names)):
                problems.append(f"{key} is not a list of names")
            else:
                into += names

    checks: dict[str, str] = {}
    details: list[dict[str, Any]] = []
    peers: list[str] = []
    malformed: list[str] = []
    repeated: list[str] = []
    corr_failed = False
    for item in _check_list(body, problems):
        name = identifier(item.get("name")) if isinstance(item, dict) else None
        if name is None:
            problems.append("a check has no usable name")
            continue
        if name in checks:
            repeated.append(name)
        raw = item.get("result")
        raw = raw.strip().upper() if isinstance(raw, str) else ""
        at_submission = flag(item, "submit_only", f"{name}: ")
        at_submission |= flag(item, "requires_submit_only_check", f"{name}: ")
        at_submission |= _AT_SUBMISSION in (raw, name)
        submit_only |= at_submission
        if raw in _RESULTS:
            result = raw
        elif raw == _CORR_TOO_HIGH:
            result = "FAIL"
        else:
            result = "UNVERIFIED" if at_submission else "ERROR"
        if result == "ERROR":
            problems.append(f"{name} is ERROR or has an unknown result")
        checks[name] = min(checks.get(name, result), result, key=_WORST_FIRST.index)

        known = raw in _RESULTS or raw in (_CORR_TOO_HIGH, _AT_SUBMISSION)
        detail: dict[str, Any] = {"name": name, "result": raw if known else result}
        for key in ("value", "limit"):
            if key not in item:
                continue
            value = item[key]
            detail[key] = value if value is None or finite_number(value) is not None else None
            if value is not None and detail[key] is None:
                malformed.append(name)
                if isinstance(value, float):
                    problems.append(f"{name}: {key} is not finite")
                else:
                    detail[key] = f"<{type(value).__name__}>"
        number = finite_number(detail.get("value"))
        if is_correlation_value(name) and number is not None and not -1 <= number <= 1:
            problems.append(f"{name}: value is not a correlation")
        if at_submission:
            detail["submit_only"] = True
        details.append(detail)

        if raw == _CORR_TOO_HIGH or (result == "FAIL" and is_correlation_check(name)):
            corr_failed = True
            for key in _PEER_KEYS:
                ids = item.get(key)
                peers += [i for i in ids if identifier(i)] if isinstance(ids, list) else []
    if listed_peers and not corr_failed:
        problems.append("correlated alphas are listed without a failed correlation check")
    return CheckResponse(
        checks=checks,
        details=details,
        required=tuple(dict.fromkeys(required)),
        grid=grid,
        submit_only=submit_only,
        corr_failed=corr_failed,
        blocked_ids=tuple(dict.fromkeys([*peers, *listed_peers])) if corr_failed else (),
        malformed_numbers=tuple(dict.fromkeys(malformed)),
        fallback=has_fallback_marker(body),
        problems=tuple(dict.fromkeys(problems)),
        repeated=tuple(dict.fromkeys(repeated)),
    )


def _read_grid(sources: list[dict[str, Any]], problems: list[str]) -> dict[str, Any]:
    """The grid that every source agrees on. The first source is the requested simulation."""
    grid: dict[str, Any] = {}
    for source in sources:
        for key, value in stated(source):
            if key not in GRID_KEYS:
                continue
            if key == "delay" and type(value) is float and value.is_integer():
                value = int(value)
            valid = type(value) is int and value >= 0 if key == "delay" else identifier(value)
            if not valid:
                problems.append(f"{key} is an unusable {type(value).__name__}")
            elif grid.setdefault(key, value) != value:
                problems.append(f"{key} differs from the requested simulation")
    return grid
