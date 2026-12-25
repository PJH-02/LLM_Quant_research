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

__all__ = ["IDENTITY_CHECK", "canonical_expression", "conflicts", "same_expression"]

# Marks an evaluation whose alpha was compared with the request by this module. A new number makes
# recover read the simulations again that only older evaluations could close.
IDENTITY_CHECK: Final = 1

_NUMBER = r"(?P<whole>\d*)(?:\.(?P<part>\d*))?(?:[eE](?P<power>[+-]?\d{1,9})(?!\d))?"
_TOKEN: Final = re.compile(
    rf"\s*(?:(?P<text>\"[^\"]*\"|'[^']*')|(?P<name>[A-Za-z_][\w.]*)"
    rf"|(?P<number>(?=\.?\d){_NUMBER})|(?P<sign><=|>=|==|!=|&&|\|\||\S))",
    re.ASCII,
)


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
    tokens = _tokens(code)
    while needless := _needless_brackets(tokens):
        tokens = [token for at, token in enumerate(tokens) if at not in needless]
    return " ".join(tokens)


def same_expression(left: object, right: object) -> bool:
    known = canonical_expression(left)
    return known is not None and known == canonical_expression(right)


def conflicts(body: Mapping[str, Any], alpha_id: str, expression: str | None) -> list[str]:
    """What ``body`` says about its alpha that is not true of the one that was sent.

    Something that it does not say is no conflict. Settings are compared in sim_settings.
    """
    found: list[str] = []
    owners: list[tuple[Any, int]] = [(body, 0)]
    for owner, depth in owners:
        if not isinstance(owner, dict):
            continue
        for key, value in owner.items():
            name = folded(key)
            if name in ("is", "alpha") and isinstance(value, dict) and depth < 3:
                owners.append((value, depth + 1))
            elif name in ("id", "alphaid", "alpha") and value != alpha_id:
                found.append("it belongs to another alpha")
            elif name in ("type", "alphatype") and value != "REGULAR":
                found.append("its type is not REGULAR")
            elif name in ("combo", "selection") and value:
                found.append("it describes a SUPER alpha")
            elif name in ("regular", "code", "expression") and expression is not None:
                code = value.get("code", expression) if isinstance(value, dict) else value
                if not same_expression(code, expression):
                    found.append("it has another expression than was sent")
    return list(dict.fromkeys(found))
