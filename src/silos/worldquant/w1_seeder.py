"""Zone C knowledge seeding from public academic mechanisms."""

from __future__ import annotations

import ast
import itertools
import json
import logging
import math
import re
from collections.abc import Collection
from dataclasses import dataclass as internal_dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, TypeGuard
from uuid import uuid4

from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError
from pydantic.dataclasses import dataclass

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.headless_runner import WQCandidateSpec
from core.contracts import JobStatus, LedgerProtocol, SiloId, ZoneId, canonical_json_hash
from core.exceptions import BudgetExceededError, CliQuotaExhaustedError, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from core.paths import REPO_ROOT
from core.schemas import BudgetRequest, JobResult, LedgerEvent, PromptJob
from core.work_dir import process_work_dir
from silos.worldquant.catalog import CatalogField, WQCatalog
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from silos.worldquant.sim_settings import (
    GRID_NAMES,
    AllowedSettings,
    SettingsError,
    brain_names,
    complete_settings,
    refusal,
)

_LOG = logging.getLogger(__name__)
_MAX_DEPTH = 8
_MAX_DATA_DEPTH = 32
_MAX_CANDIDATES_PER_TEMPLATE = 8
_PROMPT_FIELDS = 120
_DEFAULT_SKILL_DIR = REPO_ROOT / "skills" / "wq"
_Skill = Literal["WQ_TEMPLATE", "WQ_FAILURE_DIAGNOSIS"]
_SKILL_FILES: dict[_Skill, str] = {
    "WQ_TEMPLATE": "template.md",
    "WQ_FAILURE_DIAGNOSIS": "failure_diagnosis.md",
}
_SUBMISSION_TEXT = re.compile(r"submit|submission|제출", re.IGNORECASE)
_ZONE_PATH = re.compile(r"(?:^|_)zone_?([abc])(?=_|$)")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*", re.ASCII)
_SLOT = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", re.ASCII)
_EXPRESSION_CHARS = re.compile(r"[A-Za-z0-9_.,()+*/%<>=!^\- \t\n\r]+", re.ASCII)
_PUBLIC_LITERATURE = {"public_literature", "public_paper", "public_academic_literature"}
_PUBLIC_ATOM_FIELDS = ("pool", "name", "claim_type", "source_locator", "source_family", "body_text")
_LITERATURE = {
    "literature",
    "paper",
    "academic_paper",
    "journal_article",
    "working_paper",
    "preprint",
}
_RESTRICTED = re.compile(
    r"(?:^|_)(?:own|private|sealed|zone_b|zoneb|restricted|non_public|unpublished|internal|"
    r"confidential|evaluation_vault|prospective_vault)(?:_|$)"
)
_ORIGIN_KEYS = {
    "classification",
    "data_scope",
    "evidence_scope",
    "flags",
    "origin",
    "provenance",
    "source",
    "source_family",
    "source_type",
    "tag",
    "tags",
    "visibility",
    "zone",
}
_INFIX: dict[type[ast.AST], str] = {
    ast.Add: "add",
    ast.Sub: "subtract",
    ast.Mult: "multiply",
    ast.Div: "divide",
    ast.BitXor: "power",
    ast.Mod: "mod",
    ast.Eq: "equal",
    ast.NotEq: "not_equal",
    ast.Gt: "greater",
    ast.GtE: "greater_equal",
    ast.Lt: "less",
    ast.LtE: "less_equal",
}
_DRAFT_CONFIG = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)

_TEMPLATE_RULES = """
Use only status and artifact as top-level keys. No fences or commentary. Every string
must be nonblank after trimming. No key or value may contain the substring submit,
submission or 제출 (case insensitive). Use exact case for catalog names and atom IDs.
Each expansion must be a single balanced FASTEXPR, 5-3000 ASCII characters on one
line, no tabs, scientific notation, assignments, attributes, strings, keywords, trailing
commas, chained comparisons or **. Use only finite decimal numbers, field identifiers,
positional calls, parentheses, unary +/- and these catalog-mapped binary operators:
+ add, - subtract, * multiply, / divide, ^ power, % mod, == equal, != not_equal,
> greater, >= greater_equal, < less, <= less_equal. Unary minus on a nonliteral
requires reverse in operators. Only use operators from allowed_ops and fields from
allowed_fields, declaring all in the draft, including any slot choices. Directly wrap
vector fields in an allowed vec_* reduction. Each uncategorized field counts as its
own category. Keep both parenthesis nesting and AST depth at most 8.
For / or divide, the denominator must be a literal of magnitude >= 0.00000001
or exactly max(abs(x), floor) or add(abs(x), floor) with a positive numeric literal
floor >= 0.00000001. Use ASCII identifiers [A-Za-z_][A-Za-z0-9_]* as slot names
and symbolic choices. Slot keys must match all and only the {placeholders}, without
braces in the keys. No other braces or nested slot values. No booleans or nulls.
"""


@dataclass(frozen=True, config=_DRAFT_CONFIG)
class WQTemplateDraft:
    economic_idea: str
    fields: list[str]
    operators: list[str]
    expression_template: str
    parameter_slots: dict[str, list[Any]]
    expected_behavior: str
    family: str
    source_atom_ids: list[str]
    # Simulation settings that the idea needs, with the reason. skills/wq/template.md does not
    # offer them yet: it asks for exactly the keys above.
    settings: dict[str, Any] | None = None
    settings_reason: str | None = None


@dataclass(frozen=True, config=_DRAFT_CONFIG)
class _TemplateBatch:
    templates: list[WQTemplateDraft]


_TEMPLATES: TypeAdapter[_TemplateBatch] = TypeAdapter(_TemplateBatch)


class ZoneIsolationFilterError(PermissionError):
    """An atom carries restricted research material or ambiguous provenance."""


def prompt_catalog(catalog: WQCatalog) -> dict[str, Any]:
    """A bounded part of a collected catalogue, in the shape of wq_starter_catalog.json.

    Categories take turns, and within one the best covered and most used fields come first.
    Only MATRIX fields: the prompt cannot say which fields are vectors or groups, so the
    operators that need those are left out as well.
    """
    by_category: dict[str, list[CatalogField]] = {}
    for field in catalog.fields:
        if field.type == "MATRIX" and _IDENTIFIER.fullmatch(field.id):
            by_category.setdefault(field.category or "uncategorized", []).append(field)
    for group in by_category.values():
        group.sort(key=lambda f: (-(f.coverage or 0), -(f.user_count or 0), f.id))
    turns = itertools.zip_longest(*(by_category[name] for name in sorted(by_category)))
    ordered = [field for turn in turns for field in turn if field is not None]
    chosen = ordered[:_PROMPT_FIELDS]
    return {
        "allowed_fields": [field.id for field in chosen],
        "allowed_ops": [
            op.name
            for op in catalog.operators
            if "REGULAR" in op.scope
            and _IDENTIFIER.fullmatch(op.name)
            and not op.name.startswith(("vec_", "group_"))
        ],
        "field_categories": {f.id: f.category for f in chosen if f.category},
    }


def _label(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    return re.sub(r"[^a-z0-9]+", "_", separated.lower()).strip("_")


def _check_atom(
    value: Any,
    ancestors: set[int],
    *,
    origin_metadata: bool = False,
    depth: int = 0,
) -> None:
    if depth > _MAX_DATA_DEPTH:
        raise ZoneIsolationFilterError("Pool A provenance exceeds the nesting limit")
    if isinstance(value, str):
        # Recognize origin markers inside structured values such as colon-separated tags.
        if (
            any(
                (origin_metadata or not re.search(r"\s", part.strip()))
                and _RESTRICTED.search(_label(part))
                for part in re.split(r"[:,/|]", value)
            )
            or _label(value) == "zone_b"
        ):
            raise ZoneIsolationFilterError("Restricted origin or tag in Pool A atom")
    elif isinstance(value, (dict, list, tuple)):
        object_id = id(value)
        if object_id in ancestors:
            raise ZoneIsolationFilterError("Cyclic provenance in Pool A atom")
        ancestors.add(object_id)
        if isinstance(value, dict):
            for key, item in value.items():
                name = _label(key)
                if (
                    not isinstance(key, str)
                    or _RESTRICTED.search(name)
                    or (name in {"public", "is_public"} and item is not True)
                    or (
                        name == "visibility"
                        and _label(item) in {"local", "zone_a", "zone_c", "confidential"}
                    )
                ):
                    raise ZoneIsolationFilterError("Restricted field or flag in Pool A atom")
                if (name == "zone" or name.endswith("_zone")) and _label(item) in {"b", "zone_b"}:
                    raise ZoneIsolationFilterError("Restricted zone in Pool A atom")
                _check_atom(
                    item,
                    ancestors,
                    origin_metadata=origin_metadata or name in _ORIGIN_KEYS,
                    depth=depth + 1,
                )
        else:
            for item in value:
                _check_atom(item, ancestors, origin_metadata=origin_metadata, depth=depth + 1)
        ancestors.remove(object_id)
    elif value is not None and not isinstance(value, (int, float, bool)):
        raise ZoneIsolationFilterError("Pool A atom must contain only JSON data")


def _is_public_literature(atom: dict[str, Any]) -> bool:
    if _label(atom.get("pool")) not in {"a", "pool_a"}:
        return False
    if "is_public_literature" in atom:
        return atom["is_public_literature"] is True and _nonblank_text(atom.get("source_locator"))

    source = atom.get("source")
    origin = source if isinstance(source, dict) else {}
    source_types = {
        _label(atom.get("source_type")),
        _label(origin.get("type")),
        _label(origin.get("source_type")),
    } - {""}
    if _label(source) in (_PUBLIC_LITERATURE | _LITERATURE):
        source_types.add(_label(source))
    if not source_types or not source_types <= (_PUBLIC_LITERATURE | _LITERATURE):
        return False
    return bool(source_types & _PUBLIC_LITERATURE) or any(
        metadata.get("public") is True
        or metadata.get("is_public") is True
        or _label(metadata.get("visibility")) == "public"
        for metadata in (atom, origin)
    )


def _nonblank_text(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def filter_public_atoms_for_wq(atoms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Screen all provenance, then project public literature into prompt fields."""
    projected: list[dict[str, Any]] = []
    for atom in atoms:
        _check_atom(atom, set())
        if not _is_public_literature(atom):
            continue
        public = {key: atom[key] for key in _PUBLIC_ATOM_FIELDS if _nonblank_text(atom.get(key))}
        atom_id = _atom_id(atom)
        if atom_id is not None:
            public["atom_id"] = atom_id
        claim = atom.get("claim")
        if "body_text" not in public and _nonblank_text(claim):
            public["body_text"] = claim
        source = atom.get("source")
        if (
            "source_locator" not in public
            and _nonblank_text(source)
            and _label(source) not in (_PUBLIC_LITERATURE | _LITERATURE)
        ):
            public["source_locator"] = source
        projected.append(public)
    if len(projected) != len(atoms):
        _LOG.debug(
            "Filtered out %d atoms without public Pool A provenance",
            len(atoms) - len(projected),
        )
    return projected


def _has_submission_text(value: Any) -> bool:
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        if depth > _MAX_DATA_DEPTH:
            return True
        if isinstance(item, str) and _SUBMISSION_TEXT.search(item):
            return True
        if isinstance(item, dict):
            pending.extend((part, depth + 1) for pair in item.items() for part in pair)
        elif isinstance(item, (list, tuple)):
            pending.extend((part, depth + 1) for part in item)
    return False


def _nonzero_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        node = node.operand
    return isinstance(node, ast.Constant) and _numeric(node.value) and abs(node.value) >= 1e-8


def _numeric(value: Any) -> TypeGuard[int | float]:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _guarded_denominator(node: ast.AST) -> bool:
    if _nonzero_literal(node):
        return True
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"max", "add"}
        and len(node.args) == 2
    ):
        return False
    magnitude, floor = node.args
    return (
        isinstance(magnitude, ast.Call)
        and isinstance(magnitude.func, ast.Name)
        and magnitude.func.id == "abs"
        and len(magnitude.args) == 1
        and isinstance(floor, ast.Constant)
        and _numeric(floor.value)
        and floor.value >= 1e-8
    )


def _inspect_expression(root: ast.expr) -> tuple[set[str], set[str], int, list[str]]:
    fields: set[str] = set()
    ops: set[str] = set()
    issues: list[str] = []
    max_depth = 0
    pending: list[tuple[ast.expr, int]] = [(root, 0)]
    while pending:
        node, depth = pending.pop()
        max_depth = max(max_depth, depth)
        if isinstance(node, ast.Name):
            fields.add(node.id)
            continue
        if isinstance(node, ast.Constant) and _numeric(node.value):
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            operator = node.func.id
            operands = node.args
        elif isinstance(node, ast.BinOp) and type(node.op) in _INFIX:
            operator = _INFIX[type(node.op)]
            operands = [node.left, node.right]
        elif isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _INFIX:
            operator = _INFIX[type(node.ops[0])]
            operands = [node.left, node.comparators[0]]
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            pending.append((node.operand, depth + 1))
            if isinstance(node.operand, ast.Constant) or isinstance(node.op, ast.UAdd):
                continue
            ops.add("reverse")
            continue
        else:
            issues.append(f"Unsupported expression syntax: {type(node).__name__}")
            continue
        ops.add(operator)
        if operator == "divide" and len(operands) == 2 and not _guarded_denominator(operands[1]):
            issues.append("Use a fixed nonzero or explicitly guarded denominator")
        pending.extend((operand, depth + 1) for operand in operands)
    return fields, ops, max_depth, issues


def validate_generator_grammar(
    expr: str,
    *,
    allowed_fields: set[str],
    allowed_ops: set[str],
    field_categories: dict[str, str],
) -> list[str]:
    """Validate a complete expression using the guarded GenomicWQB AST when available."""
    expr = expr.strip()
    if len(expr) > 4096 or not _EXPRESSION_CHARS.fullmatch(expr):
        return ["Expected one expression with catalog names and numeric constants"]
    if "**" in expr or re.search(r",\s*\)", expr):
        return ["Malformed FASTEXPR expression"]
    parentheses = 0
    for character in expr:
        if character == "(":
            parentheses += 1
            if parentheses > _MAX_DEPTH:
                return [f"Expression depth exceeds {_MAX_DEPTH}"]
        elif character == ")":
            parentheses -= 1
    try:
        root = ast.parse(expr, mode="eval").body
    except (SyntaxError, RecursionError):
        return ["Malformed expression"]
    # The GenomicWQB parser may accept a prefix. Check the whole expression before using it.
    fields, ops, depth, issues = _inspect_expression(root)
    if issues:
        return issues
    if depth > _MAX_DEPTH:
        return [f"Expression depth exceeds {_MAX_DEPTH}"]
    try:
        alpha_ast = module_guard.load_pure_module("alpha_ast")
    except module_guard.ForbiddenModuleImportError:
        raise
    except (FileNotFoundError, ImportError) as exc:
        _LOG.debug("GenomicWQB AST unavailable (%s), using local syntax tree", type(exc).__name__)
    else:
        fields.update(alpha_ast.fields_used(expr))
        ops.update(alpha_ast.operators_used(expr))
        depth = max(depth, alpha_ast.max_depth(expr))

    categories = {
        ("category", field_categories[field]) if field_categories.get(field) else ("field", field)
        for field in fields
    }
    if fields - allowed_fields:
        issues.append(f"Unknown fields: {', '.join(sorted(fields - allowed_fields))}")
    if ops - allowed_ops:
        issues.append(f"Unknown operators: {', '.join(sorted(ops - allowed_ops))}")
    if len(categories) > 2:
        issues.append("Expression uses more than two data categories")
    if depth > _MAX_DEPTH:
        issues.append(f"Expression depth exceeds {_MAX_DEPTH}")
    return issues


def _expanded_expressions(draft: WQTemplateDraft) -> list[str]:
    template = draft.expression_template
    slots = draft.parameter_slots
    placeholders = _SLOT.findall(template)
    if (
        set(placeholders) != slots.keys()
        or template.count("{") != len(placeholders)
        or template.count("}") != len(placeholders)
    ):
        return []
    allowed_symbols = set(draft.fields) | set(draft.operators)
    options: list[list[str]] = []
    for values in slots.values():
        rendered = []
        for value in values:
            if _numeric(value):
                rendered.append(str(value))
            elif (
                isinstance(value, str) and _IDENTIFIER.fullmatch(value) and value in allowed_symbols
            ):
                rendered.append(value)
            else:
                return []
        options.append(list(dict.fromkeys(rendered)))
    combinations = itertools.islice(itertools.product(*options), _MAX_CANDIDATES_PER_TEMPLATE)
    expressions = []
    for combination in combinations:
        substitutions = dict(zip(slots, combination, strict=True))
        expressions.append(template.format_map(substitutions))
    return expressions


def _atom_id(atom: dict[str, Any]) -> str | None:
    for key in ("atom_id", "mechanism_id", "id"):
        value = atom.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _draft_settings(
    draft: WQTemplateDraft, grid: dict[str, Any], allowed: AllowedSettings | None
) -> dict[str, Any]:
    """What the draft sets beyond ``grid``, or SettingsError when it may not."""
    if draft.settings is None and draft.settings_reason is None:
        return {}
    if not draft.settings or draft.settings_reason is None:
        raise SettingsError("settings and settings_reason belong together")
    own = brain_names(draft.settings)
    if taken := sorted(own.keys() & (grid.keys() | set(GRID_NAMES))):
        raise SettingsError(f"{', '.join(taken)} is fixed by the caller")
    complete = complete_settings({**grid, **own})
    if (problem := refusal(complete, allowed, grid=grid)) is not None:
        raise SettingsError(problem)
    return {name: complete[name] for name in own}


def draft_to_candidates(
    draft: WQTemplateDraft,
    *,
    allowed_fields: set[str],
    allowed_ops: set[str],
    settings: dict[str, Any],
    field_categories: dict[str, str] | None = None,
    source_atom_ids: Collection[str] = (),
    source_tag: str = "w1_diagnosis",
    allowed_settings: AllowedSettings | None = None,
) -> list[WQCandidateSpec]:
    """Validate a W1 draft against caller-supplied catalogs before it can seed."""
    fields, ops = set(draft.fields), set(draft.operators)
    if (
        not fields <= allowed_fields
        or not ops <= allowed_ops
        or not set(draft.source_atom_ids).issubset(source_atom_ids)
        or _has_submission_text(
            (
                draft.economic_idea,
                draft.fields,
                draft.operators,
                draft.expression_template,
                draft.parameter_slots,
                draft.expected_behavior,
                draft.family,
                draft.source_atom_ids,
                draft.settings,
                draft.settings_reason,
            )
        )
    ):
        return []
    try:
        chosen = _draft_settings(draft, settings, allowed_settings)
    except SettingsError as exc:
        _LOG.warning("A draft was dropped because of its settings: %s", exc)
        return []
    reason = {"settings_reason": draft.settings_reason} if chosen else {}
    return [
        WQCandidateSpec(
            expression=expression,
            settings={**settings, **chosen},
            family=draft.family,
            source_tag=source_tag,
            genome={
                "source_atom_ids": list(draft.source_atom_ids),
                "family": draft.family,
                "economic_idea": draft.economic_idea,
                **reason,
            },
        )
        for expression in _expanded_expressions(draft)
        if not validate_generator_grammar(
            expression,
            allowed_fields=fields,
            allowed_ops=ops,
            field_categories=field_categories or {},
        )
    ]


def _require_zone_c_gateway(gateway: ModelGateway) -> None:
    ledger = gateway._ledger
    if gateway._silo is not SiloId.WQ or (
        ledger is not None and getattr(ledger, "zone", None) is not ZoneId.ZONE_C
    ):
        raise ZoneAccessDeniedError("WorldQuant skill jobs require a WQ gateway and Zone C ledger")
    # Check both the configured name and its resolved target, including junctions and symlinks.
    roots = (gateway._transcript_dir, gateway._transcript_dir.resolve())
    for root in roots:
        zones = {zone for part in root.parts for zone in _ZONE_PATH.findall(_label(part))}
        if zones != {"c"}:
            raise ZoneAccessDeniedError("WorldQuant skill transcripts require a Zone C path")


@internal_dataclass(frozen=True)
class _SkillCall:
    job_id: str
    skill: _Skill
    skill_version: str
    context_snapshot_id: str
    model_manifest_id: str | None
    result: JobResult | None

    def record(
        self,
        ledger: LedgerProtocol | None,
        campaign_id: str,
        details: dict[str, JsonValue],
    ) -> None:
        if ledger is None:
            return
        ledger.append_event(
            LedgerEvent(
                event_id=f"{self.job_id}_provenance",
                idempotency_key=f"{self.job_id}_provenance",
                event_type="WQ_SKILL_PROVENANCE",
                timestamp=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                actor=self.skill,
                node_id="local",
                campaign_id=campaign_id,
                silo=SiloId.WQ,
                spec_hash=self.context_snapshot_id,
                policy_version=self.skill_version,
                visibility="ZONE_C",
                correlation_id=self.job_id,
                payload={"model_manifest_id": self.model_manifest_id, **details},
            )
        )


def _execute_wq_skill(
    gateway: ModelGateway,
    skill_dir: Path,
    skill: _Skill,
    campaign_id: str,
    context: dict[str, Any],
    artifact_schema: dict[str, Any],
) -> _SkillCall:
    _require_zone_c_gateway(gateway)
    skill_text = (skill_dir / _SKILL_FILES[skill]).read_text(encoding="utf-8")
    context_json = json.dumps(context, ensure_ascii=False, allow_nan=False, sort_keys=True)
    rules = _TEMPLATE_RULES if skill == "WQ_TEMPLATE" else ""
    prompt = f"{skill_text.rstrip()}\n{rules}\nInput JSON\n{context_json}"
    schema = JobResult.model_json_schema()
    artifact_schema = dict(artifact_schema)
    schema["$defs"].update(artifact_schema.pop("$defs", {}))
    schema["allOf"] = [
        {
            "if": {"properties": {"status": {"const": "OK"}}},
            "then": {"properties": {"artifact": artifact_schema}, "required": ["artifact"]},
        }
    ]
    if not campaign_id.strip():
        raise ValueError("campaign_id must be nonempty")
    job_id = f"{skill.lower()}_{uuid4().hex}"
    skill_hash = canonical_json_hash({"skill": skill_text})
    context_hash = canonical_json_hash(context)
    model_manifest_id: str | None = None
    timeout = gateway._default_timeout
    try:
        with process_work_dir("wq-skill-") as work_dir:
            provider, model, effort = gateway.select_route("RESEARCHER")
            model_manifest_id = canonical_json_hash(
                {"cli": provider.value, "model": model, "effort": effort}
            )
            # The gateway settles the initial reservation and reserves any retries itself.
            reservation = gateway.budget.reserve(
                BudgetRequest(
                    request_id=job_id,
                    cli_provider=provider,
                    calls=1,
                    session_wall_sec=timeout,
                ),
                campaign_id=campaign_id,
            )
            job = PromptJob(
                job_id=job_id,
                zone=ZoneId.ZONE_C,
                role="RESEARCHER",
                task_id=skill,
                mandate_id=campaign_id,
                policy_hash=skill_hash,
                role_version="1.0",
                skill_version=skill_hash,
                adapter_version="1.0",
                model_manifest_id=model_manifest_id,
                context_snapshot_id=context_hash,
                context_mode="Zone C WorldQuant",
                allowed_tools=[],
                allowed_dataset_ids=[],
                allowed_windows=[],
                budget_reservation_id=reservation.reservation_id,
                max_tool_calls=0,
                max_output_tokens=4096,
                output_schema_version="1.0",
                deadline=(datetime.now(UTC) + timedelta(seconds=timeout))
                .isoformat()
                .replace("+00:00", "Z"),
            )
            result = gateway.execute_job(job, prompt, schema, work_dir=work_dir)
    except (BudgetExceededError, CliQuotaExhaustedError) as exc:
        _LOG.info("%s deferred (%s)", skill, type(exc).__name__)
        result = None
    if result is not None and result.status is not JobStatus.OK:
        _LOG.warning("%s returned %s", skill, result.status.value)
        result = None
    return _SkillCall(job_id, skill, skill_hash, context_hash, model_manifest_id, result)


class W1KnowledgeSeeder:
    """Generate Zone C candidates and associate accepted drafts with their literature."""

    def __init__(
        self,
        gateway: ModelGateway,
        mirror: WQZoneCLedgerMirror | None = None,
        skill_dir: Path = _DEFAULT_SKILL_DIR,
    ) -> None:
        self._gateway = gateway
        self._ledger = mirror._ledger if mirror is not None else None
        if self._ledger is not None and self._ledger.zone is not ZoneId.ZONE_C:
            raise ZoneAccessDeniedError("WorldQuant skill provenance requires a Zone C ledger")
        self._skill_dir = skill_dir

    def propose_templates(
        self,
        *,
        region: str,
        universe: str,
        delay: int,
        public_atoms: list[dict[str, Any]],
        allowed_fields: set[str],
        allowed_ops: set[str],
        recent_families: list[str],
        campaign_id: str,
        field_categories: dict[str, str] | None = None,
        allowed_settings: AllowedSettings | None = None,
        fixed_settings: dict[str, Any] | None = None,
    ) -> list[WQCandidateSpec]:
        """``fixed_settings`` come from the user and go into every candidate."""
        atoms = [atom for atom in filter_public_atoms_for_wq(public_atoms) if "atom_id" in atom]
        if not atoms:
            return []
        atom_ids: set[str] = {atom["atom_id"] for atom in atoms}
        categories = {
            field: category
            for field, category in (field_categories or {}).items()
            if field in allowed_fields
        }
        grid = {"region": region, "universe": universe, "delay": delay}
        settings = grid | (fixed_settings or {})
        offered = allowed_settings.for_prompt() if allowed_settings is not None else {}
        choices = {name: value for name, value in offered.items() if name not in settings}
        context = settings | {
            **({"allowed_settings": choices} if choices else {}),
            "public_atoms": atoms,
            "allowed_fields": sorted(allowed_fields),
            "allowed_ops": sorted(allowed_ops),
            "recent_families": recent_families,
            "field_categories": categories,
        }
        call = _execute_wq_skill(
            self._gateway,
            self._skill_dir,
            "WQ_TEMPLATE",
            campaign_id,
            context,
            _TEMPLATES.json_schema(),
        )
        candidates: list[WQCandidateSpec] = []
        cited_atom_ids: set[str] = set()
        if call.result is not None:
            try:
                batch = _TEMPLATES.validate_python(call.result.artifact)
            except ValidationError:
                _LOG.warning("WQ_TEMPLATE returned an invalid artifact")
            else:
                for draft in batch.templates:
                    if not draft.source_atom_ids:
                        continue
                    accepted = draft_to_candidates(
                        draft,
                        allowed_fields=allowed_fields,
                        allowed_ops=allowed_ops,
                        settings=settings,
                        field_categories=categories,
                        source_atom_ids=atom_ids,
                        source_tag="w1_knowledge",
                        allowed_settings=allowed_settings,
                    )
                    if accepted:
                        candidates.extend(accepted)
                        cited_atom_ids.update(draft.source_atom_ids)
        input_ids: list[JsonValue] = [*sorted(atom_ids)]
        cited_ids: list[JsonValue] = [*sorted(cited_atom_ids)]
        call.record(
            self._ledger,
            campaign_id,
            {
                "outcome": "PROPOSED" if candidates else "DEFER",
                "input_atom_ids": input_ids,
                "source_atom_ids": cited_ids,
                "candidate_count": len(candidates),
            },
        )
        return candidates
