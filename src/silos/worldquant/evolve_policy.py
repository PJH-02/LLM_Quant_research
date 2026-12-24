"""Numbers and hypothesis templates of evolve, read from the two policy files."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.paths import REPO_ROOT
from silos.worldquant.grammar import ROLE_SHAPES

__all__ = ["EvolvePolicy", "HypothesisTemplate", "load_policy", "load_templates"]

_POLICY: Final = REPO_ROOT / "policies" / "wq_evolve.yaml"
_TEMPLATES: Final = REPO_ROOT / "policies" / "wq_hypotheses.yaml"

Horizon = Literal["short", "medium", "long"]
Measure = Literal["level", "change", "own_history", "dispersion", "comovement"]
Share = Annotated[float, Field(ge=0, le=1)]
Positive = Annotated[int, Field(ge=1)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class _Complexity(_Strict):
    max_depth: Positive
    max_nodes: Positive
    max_fields: Positive
    max_constants: Annotated[int, Field(ge=0)]


class EvolvePolicy(_Strict):
    schema_version: Literal[1]
    settings: dict[str, str | int | float]
    complexity: _Complexity
    horizons: dict[Horizon, tuple[Positive, ...]]
    outer_windows: tuple[Positive, Positive]
    min_coverage: Share
    related_field_min: Share
    max_similarity: Share
    correlation_limit: Share
    min_parent_sharpe: float
    objectives: dict[str, Literal["higher", "lower"]]
    generation_size: Positive
    max_category_share: Share
    max_structure_share: Share
    min_seed_share: Share
    max_seed_share: Share
    seed_share_step: Share
    min_niche_evenness: Share
    max_lineage_depth: Annotated[int, Field(ge=0)]
    crossover_share: Share
    max_draws: Positive
    min_neighbour_sharpe_ratio: Share
    roles: dict[str, tuple[str, ...]]
    commutative: tuple[str, ...]
    group_fields: tuple[str, ...]

    @model_validator(mode="after")
    def _consistent(self) -> EvolvePolicy:
        names = [name for operators in self.roles.values() for name in operators]
        if self.roles.keys() != ROLE_SHAPES.keys() or len(set(names)) != len(names):
            raise ValueError("roles must cover every known role, each operator once")
        if self.windows != sorted(set(self.windows)):
            raise ValueError("horizons must hold distinct, increasing look-backs")
        if not self.outer_windows[0] < self.windows[0] <= self.windows[-1] < self.outer_windows[1]:
            raise ValueError("outer_windows must lie outside the look-backs of the horizons")
        if not 0 < self.min_seed_share <= self.max_seed_share:
            raise ValueError("min_seed_share must be positive and at most max_seed_share")
        if "Sharpe" not in self.objectives:
            raise ValueError("objectives must include Sharpe")
        return self

    @property
    def windows(self) -> list[int]:
        return [window for windows in self.horizons.values() for window in windows]


class _FieldQuery(_Strict):
    category: str = Field(min_length=1)
    field: str = Field(min_length=1)
    exclude: str | None = None


class HypothesisTemplate(_Strict):
    id: str = Field(min_length=1)
    idea: str = Field(min_length=1)
    direction: Literal[-1, 1]
    horizon: Horizon
    category: str = Field(min_length=1)
    field: str = Field(min_length=1)
    exclude: str | None = None
    against: _FieldQuery | None = None
    measures: tuple[Measure, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _partner(self) -> HypothesisTemplate:
        if "comovement" in self.measures and (self.against is None or len(self.measures) > 1):
            raise ValueError("comovement needs `against` and cannot be mixed with other measures")
        return self


class _TemplateFile(_Strict):
    schema_version: Literal[1]
    hypotheses: tuple[HypothesisTemplate, ...] = Field(min_length=1)


def load_policy(path: Path = _POLICY) -> EvolvePolicy:
    return EvolvePolicy.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_templates(path: Path = _TEMPLATES) -> tuple[HypothesisTemplate, ...]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return _TemplateFile.model_validate(raw).hypotheses
