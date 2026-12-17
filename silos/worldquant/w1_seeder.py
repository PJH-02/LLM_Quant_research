"""Zone C knowledge seeding from public academic mechanisms."""

from __future__ import annotations

import ast
import itertools
import json
import logging
import math
import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, TypeGuard
from uuid import uuid4

from pydantic import ConfigDict, TypeAdapter, ValidationError
from pydantic.dataclasses import dataclass

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.headless_runner import WQCandidateSpec
from core.contracts import JobStatus, SiloId, ZoneId, canonical_json_hash
from core.exceptions import BudgetExceededError, CliQuotaExhaustedError, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from core.schemas import BudgetRequest, JobResult, PromptJob
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from skills.wq import WQ_TEMPLATE, WQSkill, load_skill

_LOG = logging.getLogger(__name__)
_MAX_DEPTH = 8
_MAX_CANDIDATES_PER_TEMPLATE = 8
_CALL_SECONDS = 60.0
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*", re.ASCII)
_SLOT = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", re.ASCII)
_EXPRESSION_CHARS = re.compile(r"[A-Za-z0-9_.,()+*/%<>=!^\- \t\n\r]+", re.ASCII)
_PUBLIC_LITERATURE = {"public_literature", "public_paper", "public_academic_literature"}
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
    ast.Pow: "power",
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


@dataclass(frozen=True, config=_DRAFT_CONFIG)
class _TemplateBatch:
    templates: list[WQTemplateDraft]


_TEMPLATES: TypeAdapter[_TemplateBatch] = TypeAdapter(_TemplateBatch)


class ZoneIsolationFilterError(PermissionError):
    """An atom carries restricted research material or ambiguous provenance."""


def _label(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    return re.sub(r"[^a-z0-9]+", "_", separated.lower()).strip("_")


def _check_atom(value: Any, ancestors: set[int], *, origin_metadata: bool = False) -> None:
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
                    or name in {"experiment_id", "lesson_id"}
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
                    item, ancestors, origin_metadata=origin_metadata or name in _ORIGIN_KEYS
                )
        else:
            for item in value:
                _check_atom(item, ancestors, origin_metadata=origin_metadata)
        ancestors.remove(object_id)
    elif value is not None and not isinstance(value, (int, float, bool)):
        raise ZoneIsolationFilterError("Pool A atom must contain only JSON data")


def _is_public_literature(atom: dict[str, Any]) -> bool:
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
    public = bool(source_types & _PUBLIC_LITERATURE) or any(
        metadata.get("public") is True
        or metadata.get("is_public") is True
        or _label(metadata.get("visibility")) == "public"
        for metadata in (atom, origin)
    )
    return _label(atom.get("pool")) in {"a", "pool_a"} and public


def filter_public_atoms_for_wq(atoms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Check all atoms before allowing copies of public Pool A literature through."""
    for atom in atoms:
        _check_atom(atom, set())
    return [deepcopy(atom) for atom in atoms if _is_public_literature(atom)]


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


def _execute_wq_skill(
    gateway: ModelGateway,
    skill_dir: Path,
    skill: WQSkill,
    campaign_id: str,
    context: dict[str, Any],
    artifact_schema: dict[str, Any],
) -> JobResult | None:
    # The caller supplies a gateway configured for Zone C transcripts and budgeting.
    ledger = getattr(gateway, "_ledger", None)
    if ledger is not None and (
        gateway._silo is not SiloId.WQ or getattr(ledger, "zone", None) is not ZoneId.ZONE_C
    ):
        raise ZoneAccessDeniedError("WorldQuant skill jobs require a Zone C gateway ledger")
    skill_text = load_skill(skill_dir, skill)
    context_json = json.dumps(context, ensure_ascii=False, allow_nan=False, sort_keys=True)
    prompt = f"{skill_text.rstrip()}\n\nInput JSON\n{context_json}"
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
    try:
        with TemporaryDirectory(prefix="wq-skill-") as work_dir:
            provider, model, effort = gateway.select_route("RESEARCHER")
            # The gateway settles the initial reservation and reserves any retries itself.
            reservation = gateway._budget.reserve(
                BudgetRequest(
                    request_id=job_id,
                    cli_provider=provider,
                    calls=1,
                    session_wall_sec=_CALL_SECONDS,
                ),
                campaign_id=campaign_id,
            )
            skill_hash = canonical_json_hash({"skill": skill_text})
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
                model_manifest_id=canonical_json_hash(
                    {"cli": provider.value, "model": model, "effort": effort}
                ),
                context_snapshot_id=canonical_json_hash(context),
                context_mode="Zone C WorldQuant",
                allowed_tools=[],
                allowed_dataset_ids=[],
                allowed_windows=[],
                budget_reservation_id=reservation.reservation_id,
                max_tool_calls=0,
                max_output_tokens=4096,
                output_schema_version="1.0",
                deadline=(datetime.now(UTC) + timedelta(seconds=_CALL_SECONDS))
                .isoformat()
                .replace("+00:00", "Z"),
            )
            result = gateway.execute_job(job, prompt, schema, work_dir=Path(work_dir))
    except (BudgetExceededError, CliQuotaExhaustedError) as exc:
        _LOG.info("%s deferred (%s)", skill, type(exc).__name__)
        return None
    if result.status is not JobStatus.OK:
        _LOG.warning("%s returned %s", skill, result.status.value)
        return None
    return result


class W1KnowledgeSeeder:
    def __init__(self, gateway: ModelGateway, mirror: WQZoneCLedgerMirror, skill_dir: Path) -> None:
        self._gateway = gateway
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
    ) -> list[WQCandidateSpec]:
        atoms = [atom for atom in filter_public_atoms_for_wq(public_atoms) if _atom_id(atom)]
        if not atoms:
            return []
        atom_ids = {_atom_id(atom) for atom in atoms}
        categories = {
            field: category
            for field, category in (field_categories or {}).items()
            if field in allowed_fields
        }
        settings = {"region": region, "universe": universe, "delay": delay}
        context = settings | {
            "public_atoms": atoms,
            "allowed_fields": sorted(allowed_fields),
            "allowed_ops": sorted(allowed_ops),
            "recent_families": recent_families,
            "field_categories": categories,
        }
        result = _execute_wq_skill(
            self._gateway,
            self._skill_dir,
            WQ_TEMPLATE,
            campaign_id,
            context,
            _TEMPLATES.json_schema(),
        )
        if result is None:
            return []
        try:
            batch = _TEMPLATES.validate_python(result.artifact)
        except ValidationError:
            _LOG.warning("WQ_TEMPLATE returned an invalid artifact")
            return []

        candidates: list[WQCandidateSpec] = []
        for draft in batch.templates:
            fields, ops = set(draft.fields), set(draft.operators)
            if (
                not fields <= allowed_fields
                or not ops <= allowed_ops
                or not draft.source_atom_ids
                or not set(draft.source_atom_ids) <= atom_ids
            ):
                continue
            for expression in _expanded_expressions(draft):
                if validate_generator_grammar(
                    expression, allowed_fields=fields, allowed_ops=ops, field_categories=categories
                ):
                    continue
                candidates.append(
                    WQCandidateSpec(
                        expression=expression,
                        settings=settings.copy(),
                        family=draft.family,
                        source_tag="w1_knowledge",
                        genome={
                            "source_atom_ids": list(draft.source_atom_ids),
                            "family": draft.family,
                            "economic_idea": draft.economic_idea,
                        },
                    )
                )
        return candidates
