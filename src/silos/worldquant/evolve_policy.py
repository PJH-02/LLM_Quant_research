"""Numbers and hypothesis templates of evolve, read from the two policy files."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Final, Literal

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from core.paths import REPO_ROOT
from silos.worldquant.grammar import ROLE_SHAPES
from silos.worldquant.sim_settings import DEFAULT_SETTINGS, GRID_NAMES, complete_settings

__all__ = ["EventFields", "EvolvePolicy", "HypothesisTemplate", "load_policy", "load_templates"]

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


SettingValues = dict[str, str | int | float]


def _check_names(values: SettingValues) -> None:
    if bad := sorted(values.keys() - (DEFAULT_SETTINGS.keys() - set(GRID_NAMES))):
        raise ValueError(f"{', '.join(bad)} cannot be set here: the catalogue fixes the grid")
    complete_settings(values)


class _SettingsRule(_Strict):
    values: SettingValues = Field(min_length=1)
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def _known(self) -> _SettingsRule:
        _check_names(self.values)
        return self


def _is_pattern(text: str) -> str:
    try:
        re.compile(text)
    except re.error as exc:
        raise ValueError(f"not a regular expression: {exc}") from exc
    return text


Pattern = Annotated[str, AfterValidator(_is_pattern)]


class _Units(_Strict):
    per_share: Pattern
    relative: Pattern


class EventFields(_Strict):
    """How fields without a value on every day are made continuous."""

    category: Pattern
    types: tuple[Literal["MATRIX", "VECTOR"], ...] = Field(min_length=1)
    field: Pattern = ""  # how the description starts
    exclude: Pattern | None = None
    fill: Annotated[int, Field(ge=0)]  # days that the last value stays; 0: a missing day is zero
    mean: dict[Horizon, Positive] = Field(default_factory=dict)  # empty: not averaged


class _Excluded(_Strict):
    reason: str = Field(min_length=1)
    operators: tuple[str, ...] = Field(min_length=1)


class EvolvePolicy(_Strict):
    schema_version: Literal[1]
    settings: SettingValues
    settings_by_horizon: dict[Horizon, _SettingsRule]
    settings_search: dict[str, tuple[str | int, ...]]
    max_settings_variants: Annotated[int, Field(ge=0)]
    settings_share: Share
    complexity: _Complexity
    horizons: dict[Horizon, tuple[Positive, ...]]
    outer_windows: tuple[Positive, Positive]
    min_coverage: Share
    not_per_stock: tuple[Pattern, ...]
    units: _Units
    event_fields: tuple[EventFields, ...]
    max_similarity: Share
    correlation_limit: Share
    min_parent_sharpe: float
    objectives: dict[str, Literal["higher", "lower"]]
    generation_size: Positive
    max_category_share: Share
    max_structure_share: Share
    seed_share: Annotated[float, Field(gt=0, le=1)]
    max_lineage_depth: Annotated[int, Field(ge=0)]
    crossover_share: Share
    max_draws: Positive
    min_neighbour_sharpe_ratio: Share
    roles: dict[str, tuple[str, ...]]
    excluded_operators: tuple[_Excluded, ...]
    commutative: tuple[str, ...]
    group_fields: tuple[str, ...]

    @model_validator(mode="after")
    def _consistent(self) -> EvolvePolicy:
        names = [name for operators in self.roles.values() for name in operators]
        if self.roles.keys() != ROLE_SHAPES.keys() or len(set(names)) != len(names):
            raise ValueError("roles must cover every known role, each operator once")
        names += [name for group in self.excluded_operators for name in group.operators]
        if len(set(names)) != len(names):
            raise ValueError("an operator has either one role or one reason for its exclusion")
        if self.windows != sorted(set(self.windows)):
            raise ValueError("horizons must hold distinct, increasing look-backs")
        if not self.outer_windows[0] < self.windows[0] <= self.windows[-1] < self.outer_windows[1]:
            raise ValueError("outer_windows must lie outside the look-backs of the horizons")
        _check_names(self.settings)
        for name, ladder in self.settings_search.items():
            for value in ladder:
                _check_names({name: value})
            if len(set(ladder)) != len(ladder) or len(ladder) < 2:
                raise ValueError(f"settings_search: {name} needs at least two different values")
        if "Sharpe" not in self.objectives:
            raise ValueError("objectives must include Sharpe")
        return self

    @property
    def exclusion_reasons(self) -> dict[str, str]:
        return {name: group.reason for group in self.excluded_operators for name in group.operators}

    @property
    def windows(self) -> list[int]:
        return [window for windows in self.horizons.values() for window in windows]


class _FieldQuery(_Strict):
    category: Pattern = Field(min_length=1)
    field: Pattern = Field(min_length=1)
    exclude: Pattern | None = None


class HypothesisTemplate(_Strict):
    id: str = Field(min_length=1)
    idea: str = Field(min_length=1)
    direction: Literal[-1, 1]
    horizon: Horizon
    category: Pattern = Field(min_length=1)
    field: Pattern = Field(min_length=1)
    exclude: Pattern | None = None
    against: _FieldQuery | None = None
    measures: tuple[Measure, ...] = Field(min_length=1)
    settings: _SettingsRule | None = None  # where this idea starts instead of the general rule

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
