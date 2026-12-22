"""3-Pool knowledge atom schema and YAML loader (T1B_02, 06 §2.1-2.3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from core.exceptions import SchemaValidationError

_KNOWN_FIELDS = (
    "atom_id",
    "pool",
    "name",
    "claim_type",
    "source_locator",
    "source_family",
    "evidence_scope",
    "transfer_status",
    "contradictory_evidence",
    "is_public_literature",
    "body_text",
)


class KnowledgeAtom(BaseModel):
    """One evidence-graded knowledge atom (all provenance fields mandatory)."""

    model_config = ConfigDict(extra="forbid")

    atom_id: str
    pool: Literal["A", "B", "C"]
    name: str
    claim_type: Literal[
        "documented_fact",
        "theoretical",
        "empirical_finding",
        "practitioner_heuristic",
        "ai_inference",
    ]
    source_locator: str
    source_family: str
    evidence_scope: dict[str, Any]
    transfer_status: Literal[
        "untested", "dev_supported", "contested", "refuted_in_scope", "SUSPECT"
    ]
    contradictory_evidence: list[str]
    is_public_literature: bool
    body_text: str
    raw_payload: dict[str, Any]

    @field_validator("atom_id", "name", "source_locator", "source_family", "body_text")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @model_validator(mode="after")
    def _pool_invariants(self) -> KnowledgeAtom:
        if self.pool == "B":
            if self.claim_type != "practitioner_heuristic":
                raise ValueError("Pool B atoms must have claim_type practitioner_heuristic")
            if self.is_public_literature:
                raise ValueError("Pool B atoms must not be public literature")
        return self


def _load_yaml(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise SchemaValidationError(f"cannot read atom file {path}: {exc}") from exc


def load_atoms_from_yaml(path: Path) -> list[KnowledgeAtom]:
    """Load and validate atoms; any invalid atom raises SchemaValidationError."""
    data = _load_yaml(path)
    if not isinstance(data, dict) or not isinstance(data.get("atoms"), list):
        raise SchemaValidationError(f"{path}: top-level mapping with an 'atoms' list is required")
    atoms: list[KnowledgeAtom] = []
    seen: set[str] = set()
    for index, item in enumerate(data["atoms"]):
        if not isinstance(item, dict):
            raise SchemaValidationError(f"{path}: atoms[{index}] must be a mapping")
        missing = [key for key in _KNOWN_FIELDS if key not in item]
        if missing:
            raise SchemaValidationError(f"{path}: atoms[{index}] missing fields {missing}")
        payload = {key: item[key] for key in _KNOWN_FIELDS}
        payload["raw_payload"] = dict(item)
        try:
            atom = KnowledgeAtom.model_validate(payload)
        except ValidationError as exc:
            raise SchemaValidationError(f"{path}: atoms[{index}] invalid: {exc}") from exc
        if atom.atom_id in seen:
            raise SchemaValidationError(f"{path}: duplicate atom_id {atom.atom_id}")
        seen.add(atom.atom_id)
        atoms.append(atom)
    if not atoms:
        raise SchemaValidationError(f"{path}: no atoms defined")
    return atoms
