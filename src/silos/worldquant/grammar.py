"""Typed expression trees built only from the operators and fields of one BRAIN catalogue.

Argument kinds come from each operator's definition text. The text does not state the result type
or what the operator does to the sign of its input, so only operators with a role in the policy file
are usable. Everything else is listed with a reason (``excluded``, ``excluded_fields``).
"""

from __future__ import annotations

import ast
import keyword
import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Final, Literal

from silos.worldquant.catalog import CatalogField, CatalogOperator, WQCatalog

__all__ = [
    "ZERO_FILL",
    "Grammar",
    "GrammarError",
    "Node",
    "Param",
    "parse_signature",
    "replace",
    "walk",
]

ArgKind = Literal["MATRIX", "VECTOR", "GROUP", "WINDOW"]

_WINDOW_NAMES: Final = frozenset({"d", "days", "lookback", "window"})
_MATRIX_NAMES: Final = frozenset({"x", "y"})
_ELLIPSIS: Final = frozenset({"...", "..", "…"})
_QUOTES: Final = "\"'“”"
_DISTRIBUTIONS: Final = frozenset({"gaussian", "cauchy", "uniform"})  # written without quotes
_LITERAL: Final = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)|true|false", re.IGNORECASE)
_SYMBOL: Final = {"add": "+", "subtract": "-", "multiply": "*", "divide": "/"}
_NEGATION: Final = re.compile(r"\s*-\s*x\s*")
_INFIX: Final[dict[type[ast.operator], str]] = {
    ast.Add: "add",
    ast.Sub: "subtract",
    ast.Mult: "multiply",
    ast.Div: "divide",
}
_MAX_TEXT: Final = 3000  # the platform's own expression limit, also applied by alpha_lint
_MAX_READ_DEPTH: Final = 50  # keeps the recursive functions below far from Python's limit
_MAX_NUMBER: Final = 10**9
_RESERVED: Final = frozenset({"true", "false", "nan", "null", "none", "inf"})
_ARITHMETIC_ROLES: Final = frozenset({"combine", "ratio", "arithmetic"})
# The size of the input does not change the result, only its sign does.
_SCALE_FREE: Final = frozenset({"cross_section", "group_norm", "own_history", "comovement"})
# A constant added to the input does not change the result.
_SHIFT_FREE: Final = _SCALE_FREE | {"change", "dispersion", "group_center", "recency"}
# By BRAIN's text the result lies between 0 and 1, so a reversed input gives 1 - y and not -y.
_ZERO_TO_ONE: Final = frozenset({"rank", "group_rank", "ts_rank", "ts_scale"})
# ``add(x, 0, filter=true)``: x, and 0 where it has no value ("treat NaNs as 0 before summing").
# The only optional argument that is ever written, so it gets a name of its own in the trees.
ZERO_FILL: Final = "zero_fill"
# A second one with the same group or the same y gives the same values again.
_IDEMPOTENT: Final = frozenset(
    {"rank", "zscore", "quantile", "scale", "normalize"}
    | {"group_rank", "group_zscore", "group_neutralize", "vector_neut"}
)
_CONSTANT, _DAILY = 1, 2  # an added number: the same always, or the same for all stocks of a day

# The argument kinds an operator must have to play a role of the policy file. Every role returns
# a MATRIX and passes a minus sign of its input on, except dispersion, orthogonal and recency.
# The operators of _ZERO_TO_ONE also add 1 then, which matters beside another varying input.
ROLE_SHAPES: Final[dict[str, tuple[ArgKind, ...]]] = {
    "cross_section": ("MATRIX",),
    "group_norm": ("MATRIX", "GROUP"),
    "level": ("MATRIX", "WINDOW"),
    "change": ("MATRIX", "WINDOW"),
    "own_history": ("MATRIX", "WINDOW"),
    "dispersion": ("MATRIX", "WINDOW"),
    "comovement": ("MATRIX", "MATRIX", "WINDOW"),
    "vector_reduce": ("VECTOR",),
    "ratio": ("MATRIX", "MATRIX"),
    "combine": ("MATRIX", "MATRIX"),
    "reverse": ("MATRIX",),
    "arithmetic": ("MATRIX", "MATRIX"),
    "pointwise": ("MATRIX",),
    "windowed": ("MATRIX", "WINDOW"),
    "group_center": ("MATRIX", "GROUP"),
    "orthogonal": ("MATRIX", "MATRIX"),
    "recency": ("MATRIX", "WINDOW"),
}


class GrammarError(ValueError):
    """An operator definition or an expression that the typed grammar does not accept."""


@dataclass(frozen=True)
class Param:
    name: str
    kind: ArgKind
    by_keyword: bool = False  # written as ``name=value``, like ``lookback = d``


@dataclass(frozen=True)
class Node:
    kind: Literal["op", "field", "window", "number"]
    value: str
    args: tuple[Node, ...] = ()


def walk(node: Node, path: tuple[int, ...] = ()) -> Iterator[tuple[tuple[int, ...], Node]]:
    yield path, node
    for index, child in enumerate(node.args):
        yield from walk(child, (*path, index))


def replace(root: Node, path: tuple[int, ...], new: Node) -> Node:
    if not path:
        return new
    args = list(root.args)
    args[path[0]] = replace(args[path[0]], path[1:], new)
    return Node(root.kind, root.value, tuple(args))


def _split_arguments(text: str) -> list[str]:
    parts, current, quoted = [], "", False
    for char in text:
        if char in _QUOTES:
            quoted = not quoted
        if char == "," and not quoted:
            parts.append(current.strip())
            current = ""
        elif char in "()" and not quoted:
            raise GrammarError("nested call in the definition")
        else:
            current += char
    if quoted:
        raise GrammarError("unbalanced quotes in the definition")
    return [*parts, current.strip()]


def _closing_parenthesis(text: str, start: int) -> int:
    depth, quoted = 0, False
    for index in range(start, len(text)):
        char = text[index]
        if char in _QUOTES:
            quoted = not quoted
        elif not quoted and char in "()":
            depth += 1 if char == "(" else -1
            if depth == 0:
                return index
    raise GrammarError("unbalanced parentheses in the definition")


def parse_signature(operator: CatalogOperator) -> tuple[Param, ...]:
    """Read the required arguments from text such as ``ts_mean(x, d)``.

    Arguments with a literal default (``dense = false``, ``std=4``) are optional and never written.
    A default that is itself a look-back symbol (``lookback = d``) marks a required keyword.
    """
    definition = operator.definition.strip()
    if operator.name == "reverse" and _NEGATION.fullmatch(definition):
        return (Param("x", "MATRIX"),)
    head = re.match(rf"{re.escape(operator.name)}\s*\(", definition)
    if head is None:
        raise GrammarError("definition does not start with a call of the operator")
    end = _closing_parenthesis(definition, head.end() - 1)
    rest = "".join(definition[end + 1 :].split())
    if rest and rest != f",x{_SYMBOL.get(operator.name)}y":
        raise GrammarError(f"text after the call is not its infix form: {rest!r}")

    is_vector = operator.name.startswith("vec_") or operator.category.casefold() == "vector"
    params: list[Param] = []
    names: set[str] = set()
    ellipsis_seen = required_over = False  # after ``...`` or an optional argument
    for argument in _split_arguments(definition[head.end() : end]):
        if argument in _ELLIPSIS:
            if ellipsis_seen:
                raise GrammarError("repeated ellipsis")
            ellipsis_seen = required_over = True
            continue
        name, has_default, default = (part.strip() for part in argument.partition("="))
        if name in names:
            raise GrammarError(f"repeated argument {name!r}")
        names.add(name)
        if has_default and default not in _WINDOW_NAMES:
            quoted = len(default) >= 2 and default[0] in _QUOTES and default[-1] in _QUOTES
            known = quoted or default in _DISTRIBUTIONS or _LITERAL.fullmatch(default)
            if not name.isidentifier() or not known:
                raise GrammarError(f"unclear default in {argument!r}")
            required_over = True
            continue
        kind: ArgKind
        if name in _WINDOW_NAMES:
            kind = "WINDOW"
        elif name == "group" and not has_default:
            kind = "GROUP"
        elif name in _MATRIX_NAMES and not has_default:
            kind = "VECTOR" if is_vector else "MATRIX"
        else:
            raise GrammarError(f"unknown argument {argument!r}")
        if required_over and not has_default:
            raise GrammarError(f"required argument {name!r} after optional ones")
        params.append(Param(name, kind, by_keyword=bool(has_default)))
    if not params:
        raise GrammarError("no required argument")
    return tuple(params)


def _lead(terms: Mapping[str, Fraction]) -> Fraction:
    return terms[min(filter(None, terms), default="")]


def _text(terms: Mapping[str, Fraction]) -> str:
    """The same text for inputs that differ only by a factor."""
    return "+".join(f"{factor / _lead(terms)}*{term}" for term, factor in sorted(terms.items()))


def _fills_with_zero(call: ast.Call) -> bool:
    if len(call.args) != 2 or len(call.keywords) != 1:
        return False
    zero, (option,) = call.args[1], call.keywords
    return (
        isinstance(zero, ast.Constant)
        and type(zero.value) is int
        and zero.value == 0
        and option.arg == "filter"
        and isinstance(option.value, ast.Name)
        and option.value.id == "true"
    )


def _never_missing(node: Node) -> bool:
    """Whether a sum or product of values that are all there. A ratio may still divide by zero."""
    if node.value == ZERO_FILL or node.kind == "number":
        return True
    known = node.kind == "op" and node.value in ("reverse", "add", "subtract", "multiply")
    return known and all(map(_never_missing, node.args))


def _reversed(tree: Node) -> bool:
    """Whether a minus sign acts on data anywhere, also where two of them cancel."""
    return any(
        node.value == "reverse"
        or (node.kind == "number" and node.value.startswith("-"))
        or (node.value == "subtract" and node.args[0].kind == "number")
        for _, node in walk(tree)
    )


def _times(left: int | None, right: int | None) -> int | None:
    return None if left is None or right is None else left * right


class Grammar:
    def __init__(
        self,
        catalog: WQCatalog,
        roles: Mapping[str, tuple[str, ...]],
        commutative: Collection[str] = (),
        min_coverage: float = 0.0,
        reasons: Mapping[str, str] | None = None,
    ) -> None:
        self._commutative = frozenset(commutative)
        operators = {operator.name for operator in catalog.operators}
        self.fields: dict[str, CatalogField] = {}
        self.excluded_fields: dict[str, str] = {}
        for f in catalog.fields:
            if f.type not in ("MATRIX", "VECTOR", "GROUP"):
                self.excluded_fields[f.id] = f"type {f.type} has no place in an expression"
            elif not (f.id.isascii() and f.id.isidentifier()):
                self.excluded_fields[f.id] = "not a plain name"
            elif keyword.iskeyword(f.id) or f.id.lower() in _RESERVED or f.id in operators:
                self.excluded_fields[f.id] = "reserved name"
            elif f.coverage is not None and f.coverage < min_coverage:
                self.excluded_fields[f.id] = f"coverage below {min_coverage}"
            else:
                self.fields[f.id] = f
        self.signatures: dict[str, tuple[Param, ...]] = {}
        self.excluded: dict[str, str] = {}
        self.role_of = {name: role for role, names in roles.items() for name in names}
        for operator in catalog.operators:
            try:
                if "REGULAR" not in operator.scope:
                    raise GrammarError("not usable in a regular alpha")
                if operator.name not in self.role_of and operator.name in (reasons or {}):
                    raise GrammarError((reasons or {})[operator.name])
                signature = parse_signature(operator)
                if operator.name not in self.role_of:
                    raise GrammarError(
                        "result type and sign unknown: nobody has given it a role yet"
                    )
                shape = ROLE_SHAPES[self.role_of[operator.name]]
                if tuple(p.kind for p in signature) != shape:
                    raise GrammarError(f"arguments differ from its role {shape}")
            except GrammarError as exc:
                self.excluded[operator.name] = str(exc)
            else:
                self.signatures[operator.name] = signature
        add = next(
            (o for o in catalog.operators if o.name in self.signatures and o.name == "add"), None
        )
        if add is not None and re.search(r"\bfilter\s*=\s*false\b", add.definition):
            self.role_of[ZERO_FILL] = "pointwise"
            self.signatures[ZERO_FILL] = (Param("x", "MATRIX"),)
        self.by_role = {
            role: tuple(name for name in names if name in self.signatures)
            for role, names in roles.items()
        }
        if not self.by_role.get("vector_reduce"):
            for name in [f.id for f in self.fields.values() if f.type == "VECTOR"]:
                del self.fields[name]
                self.excluded_fields[name] = "no usable operator reads a VECTOR"

    # ---------------------------------------------------------------- text

    def render(self, node: Node) -> str:
        """Write ``node`` and fail on anything that the catalogue does not hold."""
        if node.kind != "op":
            if node.kind == "field" and node.value not in self.fields:
                raise GrammarError(f"field {node.value!r} is not in the catalogue")
            return node.value
        params = self._typed(node)
        texts = [self.render(arg) for arg in node.args]
        if node.value == "reverse":
            return f"-{texts[0]}"
        if node.value == ZERO_FILL:
            return f"add({texts[0]}, 0, filter=true)"
        written = [
            f"{param.name}={text}" if param.by_keyword else text
            for param, text in zip(params, texts, strict=True)
        ]
        return f"{node.value}({', '.join(written)})"

    def _typed(self, node: Node) -> tuple[Param, ...]:
        params = self.signatures.get(node.value)
        if params is None:
            reason = self.excluded.get(node.value, "not in the catalogue")
            raise GrammarError(f"operator {node.value!r}: {reason}")
        if len(params) != len(node.args):
            raise GrammarError(f"{node.value} takes {len(params)} arguments, got {len(node.args)}")
        for param, arg in zip(params, node.args, strict=True):
            kind = "WINDOW" if arg.kind == "window" else "MATRIX"
            if arg.kind == "field":
                known = self.fields.get(arg.value)
                missing = self.excluded_fields.get(arg.value, "not in the catalogue")
                kind = known.type if known else f"unusable field {arg.value!r}: {missing}"
            if kind != param.kind:
                raise GrammarError(f"{node.value}: {param.name} must be {param.kind}, got {kind}")
        return params

    def parse(self, text: str) -> Node:
        """Read one expression (W1 seed or ledger row) into a checked tree."""
        return self.read(text)[0]

    def read(self, text: str) -> tuple[Node, list[str]]:
        """``parse``, and which repeated operators were left out because they change nothing."""
        if len(text) > _MAX_TEXT:
            raise GrammarError(f"expression longer than {_MAX_TEXT} characters")
        try:
            body = ast.parse(text.strip(), mode="eval").body
        except (SyntaxError, RecursionError, MemoryError) as exc:
            raise GrammarError(f"malformed expression: {type(exc).__name__}") from None
        changes: list[str] = []
        root = self._once(self._read(body), changes)
        self.check(root)
        return root, changes

    def _once(self, node: Node, changes: list[str]) -> Node:
        node = Node(node.kind, node.value, tuple(self._once(arg, changes) for arg in node.args))
        if node.kind != "op":
            return node
        inner = node.args[0]
        twice = (
            node.value in _IDEMPOTENT
            and (inner.kind, inner.value) == ("op", node.value)
            and inner.args[1:] == node.args[1:]
        )
        if twice or (node.value == ZERO_FILL and _never_missing(inner)):
            changes.append(f"{self.render(node)} -> {self.render(inner)} (the same)")
            return inner
        return node

    def check(self, tree: Node) -> None:
        """Refuse anything outside the catalogue and any part that is constant by construction."""
        self.render(tree)
        if tree.kind != "op":
            raise GrammarError("an expression needs at least one operator")
        self._terms(tree)

    def _terms(self, node: Node) -> dict[str, Fraction]:
        """``node`` as a sum of factor * term, where the term "" is a plain number.

        Unlike ``signed``, which groups similar ideas, this keeps every number, so ``(x + 1) / x``
        passes and ``2 * x / x`` does not. Every part that needs no data to compute is refused.
        This is a filter against obvious duplicates and constants. It proves nothing: two different
        texts can still be the same values.
        """
        if node.kind == "number":
            return {"": Fraction(node.value)}
        if node.kind != "op":
            return {node.value: Fraction(1)}
        role = self.role_of[node.value]
        args = [self._terms(arg) for arg in node.args]
        numbers = [arg[""] for arg in args if not any(arg)]
        if numbers and (role not in _ARITHMETIC_ROLES or len(numbers) == len(args)):
            raise GrammarError(f"{node.value} works on a constant instead of data")
        if 0 in numbers and (role == "ratio" or node.value == "multiply"):
            raise GrammarError(f"{node.value} with zero is constant or undefined")
        if role == "reverse":
            return {term: -factor for term, factor in args[0].items()}
        if role == "combine" or node.value == "subtract":
            left, right = args
            sign = -1 if node.value == "subtract" else 1
            total = {t: left.get(t, 0) + sign * right.get(t, Fraction(0)) for t in left | right}
            total = {term: factor for term, factor in total.items() if factor}
            if not any(total):
                raise GrammarError(f"{node.value} cancels its inputs")
            return total
        if numbers and (node.value == "multiply" or not any(args[1])):
            factor = numbers[0] if node.value == "multiply" else 1 / numbers[0]
            data = next(arg for arg in args if any(arg))
            return {term: value * factor for term, value in data.items()}
        if role in _SHIFT_FREE or node.value == "normalize":
            args = [{term: value for term, value in arg.items() if term} for arg in args]
        texts = [_text(arg) for arg in args]
        if role in ("ratio", "comovement", "orthogonal") and texts[0] == texts[1]:
            raise GrammarError(f"{node.value} gets the same input twice")
        if role == "orthogonal":  # y only gives a direction to remove, so its size does not matter
            return {f"{node.value}({','.join(texts)})": _lead(args[0])}
        if role == "recency":  # the high of -x is the low of x, so the sign stays in the text
            minus = "-" if _lead(args[0]) < 0 else ""
            return {f"{node.value}({minus}{','.join(texts)})": Fraction(1)}
        factor = Fraction(1)
        for index, arg in enumerate(args):
            factor *= 1 / _lead(arg) if role == "ratio" and index == 1 else _lead(arg)
        if role in _SCALE_FREE or node.value == "scale":
            factor = Fraction(1 if factor > 0 else -1)
        if role == "dispersion":
            factor = abs(factor)
        if node.value in self._commutative:
            texts.sort()
        term = f"{node.value}({','.join(texts)})"
        if node.value in _ZERO_TO_ONE and factor < 0:
            return {term: factor, "": Fraction(1)}
        return {term: factor}

    # ---------------------------------------------------------------- sign and shape

    def signed(self, node: Node) -> tuple[int | None, Node]:
        """Split a tree into its direction and the same tree without signs, factors and offsets.

        The direction is None when it cannot be told, as for ``x - y`` or ``1 / x``. This is the
        only place that knows how a minus sign can be written.
        """
        return self._signed(node)[:2]

    def _signed(self, node: Node) -> tuple[int | None, Node, int]:
        """``signed`` and which offset it left out: ``1 - y`` is -1, y and _CONSTANT."""
        if node.kind != "op":
            negative = node.kind == "number" and node.value.startswith("-")
            return (-1, Node("number", node.value[1:]), 0) if negative else (1, node, 0)
        parts = [self._signed(arg) for arg in node.args]
        signs = [part[0] for part in parts]
        cores = [part[1] for part in parts]
        offsets = [part[2] for part in parts]
        role = self.role_of[node.value]
        numbers = [index for index, arg in enumerate(node.args) if arg.kind == "number"]
        if role == "reverse":
            return _times(-1, signs[0]), cores[0], offsets[0]
        adds = role == "combine" or node.value == "subtract"
        if node.value == "subtract":
            signs[1] = _times(-1, signs[1])
        if adds and numbers:
            kept = 1 - numbers[0]
            return signs[kept], cores[kept], max(offsets[kept], _CONSTANT)
        if numbers and (node.value == "multiply" or numbers == [1]):
            kept = 1 - numbers[0]
            return _times(signs[0], signs[1]), cores[kept], offsets[kept]
        alike = len(cores) > 1 and cores[0] == cores[1]
        offset = 0
        for index, found in enumerate(offsets):
            if (after := self._offset_after(node.value, found)) is not None:
                offset = max(offset, after)
                continue
            # This operator does not just pass the offset on, so it stays part of the tree. A
            # reversal behind it cannot be taken out: (1 - y) * z is not a reversed y * z.
            if signs[index] is not None:
                one, old = Node("number", "1"), cores[index]
                cores[index] = (
                    Node("op", "add", (old, one))
                    if signs[index] == 1
                    else Node("op", "subtract", (one, old))
                )
            if _reversed(node.args[index]):
                signs[index] = None
        core = Node("op", "add" if adds else node.value, tuple(cores))
        if adds:
            return (signs[0] if signs[0] == signs[1] else None), core, offset
        if role == "orthogonal":
            return signs[0], core, offset
        if role == "recency":
            return (1 if signs[0] == 1 else None), core, offset
        sign: int | None = 1
        for factor in signs:
            sign = _times(sign, factor)
        if role == "dispersion":
            sign = 1
        elif numbers or alike:
            sign = None  # 1 / x falls when x rises; (x + 1) / x and x * x follow no single input
        if node.value in _ZERO_TO_ONE and sign == -1:
            offset = _CONSTANT
        return sign, core, offset

    def _offset_after(self, name: str, offset: int) -> int | None:
        """What an offset of an input becomes in the result, None when it does more than shift it."""
        role = self.role_of[name]
        if not offset or role in ("cross_section", "group_norm"):
            return 0
        if role == "combine" or name == "subtract":
            return offset if offset == _CONSTANT else None
        if offset == _CONSTANT:
            if role in _SHIFT_FREE or name == "normalize":
                return 0
            if role in ("level", "windowed") or name == "winsorize":
                return _CONSTANT
            return _DAILY if name == "scale" else None  # divided by a sum that the offset changes
        return _DAILY if name in ("winsorize", "scale", "normalize", "group_neutralize") else None

    def shape(self, core: Node) -> str:
        """Text of a signless tree, without its numbers and the order of commutative operands."""
        if core.kind in ("window", "number"):
            return "#"
        if core.kind == "field":
            return core.value
        args = [self.shape(arg) for arg in core.args]
        if core.value in self._commutative:
            args.sort()
        return f"{core.value}({','.join(args)})"

    # ---------------------------------------------------------------- reading

    def _read(self, node: ast.expr, depth: int = 0) -> Node:
        if depth > _MAX_READ_DEPTH:
            raise GrammarError(f"nested deeper than {_MAX_READ_DEPTH}")
        depth += 1
        if isinstance(node, ast.Name):
            return Node("field", node.id)
        if isinstance(node, ast.Constant):
            return self._number(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            operand = self._read(node.operand, depth)
            if isinstance(node.op, ast.UAdd):
                return operand
            if operand.kind == "number":
                return Node(
                    "number", operand.value[1:] if operand.value[0] == "-" else f"-{operand.value}"
                )
            return Node("op", "reverse", (operand,))
        if isinstance(node, ast.BinOp) and type(node.op) in _INFIX:
            return Node(
                "op",
                _INFIX[type(node.op)],
                (self._read(node.left, depth), self._read(node.right, depth)),
            )
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            return self._read_call(node.func.id, node, depth)
        raise GrammarError(f"unsupported syntax {type(node).__name__}")

    def _read_call(self, name: str, node: ast.Call, depth: int) -> Node:
        if name == "add" and ZERO_FILL in self.signatures and _fills_with_zero(node):
            return Node("op", ZERO_FILL, (self._read(node.args[0], depth),))
        params = self.signatures.get(name) if name != ZERO_FILL else None
        if params is None:
            raise GrammarError(
                f"operator {name!r}: {self.excluded.get(name, 'not in the catalogue')}"
            )
        given: dict[str | None, ast.expr] = {}
        if len(node.args) > len(params):
            raise GrammarError(f"{name} takes {len(params)} arguments, got {len(node.args)}")
        for param, value in zip(params, node.args, strict=False):
            given[param.name] = value
        for item in node.keywords:
            if item.arg in given or item.arg not in {param.name for param in params}:
                raise GrammarError(f"{name}: optional or repeated argument {item.arg!r}")
            given[item.arg] = item.value
        args = []
        for param in params:
            if param.name not in given:
                raise GrammarError(f"{name}: missing argument {param.name!r}")
            arg = self._read(given[param.name], depth)
            if param.kind == "WINDOW" and arg.kind == "number":
                if not arg.value.isdigit() or int(arg.value) < 1:
                    raise GrammarError(f"{name}: look-back must be a positive integer")
                arg = Node("window", arg.value)
            args.append(arg)
        return Node("op", name, tuple(args))

    @staticmethod
    def _number(value: object) -> Node:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not value <= _MAX_NUMBER  # also refuses inf; a literal is never negative
        ):
            raise GrammarError("unsupported constant")
        text = repr(value)
        if "e" in text:
            raise GrammarError("scientific notation is not allowed")
        return Node("number", text)
