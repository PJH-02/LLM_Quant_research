"""Whether something that BRAIN says is about the alpha that was sent.

Every path uses this: the description of an alpha, the /check body, the ledger and the key that
prevents a second simulation. Expressions are compared by their parts, so spaces, the way a number
is written and brackets without a meaning do not matter. Names, operators and texts must be equal.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

from silos.worldquant.sim_settings import folded

__all__ = ["IDENTITY_CHECK", "METADATA", "canonical_expression", "conflicts", "same_expression"]

# Marks an evaluation whose alpha was compared with the request by this module. A new number makes
# recover read the simulations again that only older evaluations could close.
IDENTITY_CHECK: Final = 2  # 1 did not look into the checks

_NUMBER = r"(?P<whole>\d*)(?:\.(?P<part>\d*))?(?:[eE](?P<power>[+-]?\d{1,9})(?!\d))?"
_TOKEN: Final = re.compile(
    rf"\s*(?:(?P<text>\"[^\"]*\"|'[^']*')|(?P<name>[A-Za-z_][\w.]*)"
    rf"|(?P<number>(?=\.?\d){_NUMBER})|(?P<sign><=|>=|==|!=|&&|\|\||\S))",
    re.ASCII,
)


METADATA: Final = frozenset({"themes", "classifications", "competitions", "pyramids"})
# What stands below these is about other things than the subject: metadata and correlated alphas.
_OTHER_THINGS: Final = METADATA | {
    *("selfcorrelated", "prodcorrelated", "schema", "records"),
    *("blockedids", "corrblockedids", "alphaids", "relatedalphas"),
}


def _tokens(code: str) -> list[str]:
    found = []
    for match in _TOKEN.finditer(code):
        if match["number"] is None:
            found.append(match[0].strip())
            continue
        part = match["part"] or ""
        digits = ((match["whole"] or "") + part).lstrip("0")
        short = digits.rstrip("0")
        power = int(match["power"] or 0) - len(part) + len(digits) - len(short)
        found.append(f"{short}e{power}" if short else "0")  # exact, never a rounded float
    return found


def _needless_brackets(tokens: list[str]) -> set[int]:
    """Places of brackets that change nothing under any order of the operators.

    They hold one name or number, or everything between two commas or brackets.
    """
    needless: set[int] = set()
    stack: list[list[int]] = []  # where a bracket opens, and how many commas it holds
    for at, token in enumerate(tokens):
        if token == "(":
            stack.append([at, 0])
        elif token == "," and stack:
            stack[-1][1] += 1
        elif token == ")":
            if not stack:
                return set()
            start, commas = stack.pop()
            before = tokens[start - 1] if start else "("
            after = tokens[at + 1] if at + 1 < len(tokens) else ")"
            call = before == ")" or before[0].isalnum() or before[0] in "_\"'"
            alone = at == start + 2 or (before in "(," and after in "),")
            if not call and not commas and at > start + 1 and alone:
                needless |= {start, at}
    return set() if stack else needless


def canonical_expression(code: object) -> str | None:
    """The same text for every way to write one expression, or None if it is none."""
    if not isinstance(code, str) or not code.strip():
        return None
    tokens = _tokens(code.rstrip("; \t\r\n"))  # a semicolon at the end only ends the statement
    while needless := _needless_brackets(tokens):
        tokens = [token for at, token in enumerate(tokens) if at not in needless]
    return " ".join(tokens) or None


def same_expression(left: object, right: object) -> bool:
    known = canonical_expression(left)
    return known is not None and known == canonical_expression(right)


def _names_other_code(value: object, expression: str) -> bool:
    """``regular`` is the code or an object with it. An object without any names no known code."""
    if not isinstance(value, dict):
        return not same_expression(value, expression)
    codes = [code for key, code in value.items() if folded(key) in ("code", "expression")]
    return not codes or any(not same_expression(code, expression) for code in codes)


def conflicts(body: Mapping[str, Any], alpha_id: str, expression: str | None) -> list[str]:
    """What ``body`` says about its alpha that is not true of the one that was sent.

    Something that it does not say is no conflict. Settings are compared in check_response. Some
    names always mean the subject. ``id``, ``type`` and ``code`` mean it only in some places: a
    check has an id of its own.
    """
    found: list[str] = []
    seen: set[int] = set()
    todo: list[tuple[Any, str]] = [(body, "subject")]
    while todo:
        node, place = todo.pop()
        if not isinstance(node, (dict, list)) or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, list):
            todo += [(item, place) for item in node]
            continue
        for key, value in node.items():
            name = folded(key)
            if name in _OTHER_THINGS:
                continue
            wrong_id = name == "alphaid" or (name == "id" and place == "subject")
            wrong_id |= name == "alpha" and not isinstance(value, dict)
            if wrong_id and value != alpha_id:
                found.append("it belongs to another alpha")
            is_type = name == "alphatype" or (name == "type" and place != "inside")
            if is_type and value != "REGULAR":
                found.append("its type is not REGULAR")
            if name in ("combo", "selection") and value:
                found.append("it describes a SUPER alpha")
            is_code = name in ("regular", "expression") or (name == "code" and place != "inside")
            if is_code and expression is not None and _names_other_code(value, expression):
                found.append("it has another expression than was sent, or an unknown one")
            if name == "checks":  # a list of checks, or their results by name
                todo += [
                    (v, "check") for v in (value.values() if isinstance(value, dict) else [value])
                ]
            elif name == "alpha" or (name == "is" and place == "subject"):
                todo.append((value, "subject"))
            else:
                todo.append((value, "inside"))
    return list(dict.fromkeys(found))
