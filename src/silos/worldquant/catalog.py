"""Operators and data fields that one BRAIN account can use, as collected from the API."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from silos.worldquant.sim_settings import AllowedSettings

__all__ = ["CatalogField", "CatalogOperator", "WQCatalog", "load_catalog"]

FieldType = Literal["MATRIX", "VECTOR", "GROUP", "SYMBOL", "UNIVERSE"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class CatalogOperator(_Strict):
    name: str = Field(min_length=1)
    category: str
    scope: tuple[str, ...]
    definition: str
    description: str


class CatalogField(_Strict):
    id: str = Field(min_length=1)
    description: str
    dataset_id: str = Field(min_length=1)
    category: str
    type: FieldType
    coverage: float | None = Field(ge=0, le=1)
    user_count: int | None = Field(ge=0)
    alpha_count: int | None = Field(ge=0)


class WQCatalog(_Strict):
    """One region/universe/delay grid. ``missing_datasets`` names what was not collected."""

    schema_version: Literal[1] = 1
    region: str = Field(min_length=1)
    universe: str = Field(min_length=1)
    delay: Literal[0, 1]
    collected_at_utc: str = Field(min_length=1)
    operators: tuple[CatalogOperator, ...] = Field(min_length=1)
    fields: tuple[CatalogField, ...] = Field(min_length=1)
    missing_datasets: tuple[str, ...]
    # None: collected before settings could vary, or BRAIN answered in an unknown shape.
    allowed_settings: AllowedSettings | None = None

    @model_validator(mode="after")
    def _unique(self) -> WQCatalog:
        for label, names in (
            ("operator", [o.name for o in self.operators]),
            ("field", [f.id for f in self.fields]),
        ):
            if len(set(names)) != len(names):
                raise ValueError(f"duplicate {label} in the catalog")
        if self.allowed_settings is not None and self.allowed_settings.region != self.region:
            raise ValueError("the allowed settings belong to another region")
        return self


def load_catalog(path: Path) -> WQCatalog:
    return WQCatalog.model_validate_json(path.read_text(encoding="utf-8"))
