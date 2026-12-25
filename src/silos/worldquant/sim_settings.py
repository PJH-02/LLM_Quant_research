"""The settings of a simulation: names, types, defaults, and the values that BRAIN offers.

The names and defaults are those of the pinned client (GenomicWQB ``_full_settings``). It drops a
name it does not know without a word, so an unknown name is refused here.

The allowed values come from ``OPTIONS /simulations`` and are kept in the catalogue. No recorded
answer of that request exists in this repository: the shape read by ``parse_options`` is an
assumption. An answer of another shape gives no list, and without a list only the defaults can be
simulated.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

__all__ = [
    "DEFAULT_SETTINGS",
    "GRID_NAMES",
    "AllowedSettings",
    "SettingsError",
    "brain_names",
    "complete_settings",
    "contradictions",
    "differences",
    "folded",
    "parse_options",
    "parse_setting",
    "refusal",
    "settings_key",
    "stated",
]

GRID_NAMES: Final = ("region", "universe", "delay")
_ALIASES: Final = {"unit_handling": "unitHandling", "nan_handling": "nanHandling"}


class SettingsError(ValueError):
    """These settings must not be sent."""


class _Settings(BaseModel):
    # Not strict: the W0.5 generator writes numbers as text.
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    region: str = Field("USA", min_length=1)
    universe: str = Field("TOP3000", min_length=1)
    delay: int = Field(1, ge=0, le=1)
    decay: int = Field(0, ge=0)
    neutralization: str = Field("INDUSTRY", min_length=1)
    truncation: float = Field(0.08, ge=0, le=1)
    pasteurization: str = Field("ON", min_length=1)
    unitHandling: str = Field("VERIFY", min_length=1)  # BRAIN's own spelling
    nanHandling: str = Field("OFF", min_length=1)


DEFAULT_SETTINGS: Final[dict[str, Any]] = _Settings().model_dump()  # type: ignore[call-arg]


def brain_names(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The same settings under BRAIN's own spelling."""
    named = {_ALIASES.get(name, name): value for name, value in raw.items()}
    if len(named) != len(raw):
        raise SettingsError("a setting is given twice under two spellings")
    return named


def complete_settings(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Every setting with its right type, defaults filled in. Says nothing about allowed values."""
    named = brain_names(raw)
    if wrong := sorted(name for name, value in named.items() if isinstance(value, bool)):
        raise SettingsError(f"setting {wrong[0]}: true and false are not values")
    try:
        full = _Settings.model_validate(named).model_dump()
        # -0.0 equals 0.0 but is written otherwise, so it would make a second alpha of one.
        return {
            name: value + 0.0 if type(value) is float else value for name, value in full.items()
        }
    except ValidationError as exc:
        first = exc.errors()[0]
        raise SettingsError(f"setting {first['loc'][0]}: {first['msg']}") from exc


def settings_key(raw: Mapping[str, Any]) -> str:
    """The same text for the same complete settings."""
    return json.dumps(complete_settings(raw), sort_keys=True)


def parse_setting(text: str) -> tuple[str, Any]:
    """``decay=4`` from the command line, with the type that this setting has."""
    name, found, value = text.partition("=")
    name = _ALIASES.get(name.strip(), name.strip())
    if not found or not value.strip():
        raise SettingsError(f"{text!r} is not NAME=VALUE")
    return name, complete_settings({name: value.strip()})[name]


def _same(left: object, right: object) -> bool:
    numbers = [type(value) in (int, float) for value in (left, right)]
    return left == right and (all(numbers) or type(left) is type(right))


def folded(name: object) -> str:
    """A key without the differences between ``nanHandling``, ``nan_handling`` and ``NanHandling``."""
    return str(name).replace("_", "").lower()


# The pinned client always sends these two with the settings above.
_ALWAYS_SENT: Final = {"instrumentType": "EQUITY", "language": "FASTEXPR"}
_BY_FOLDED: Final = {folded(name): name for name in (*DEFAULT_SETTINGS, *_ALWAYS_SENT)}


def stated(reported: Mapping[Any, Any]) -> list[tuple[str, Any]]:
    """Every setting in an answer by its right name, in whatever spelling and as often as given."""
    return [
        (_BY_FOLDED[folded(key)], value)
        for key, value in reported.items()
        if folded(key) in _BY_FOLDED
    ]


def contradictions(
    requested: Mapping[str, Any], reported: Mapping[Any, Any]
) -> list[tuple[str, Any]]:
    """Names and values that BRAIN reports otherwise. What it does not say is no contradiction."""
    wanted = _ALWAYS_SENT | dict(requested)
    return [
        (name, value)
        for name, value in stated(reported)
        if name in wanted and not _same(value, wanted[name])
    ]


def differences(requested: Mapping[str, Any], reported: object) -> list[str]:
    """As ``contradictions``, but a requested setting that BRAIN does not report counts too."""
    if not isinstance(reported, dict):
        return ["BRAIN reports no settings for this alpha"]
    names = {name for name, _ in stated(reported)}
    missing = [
        f"BRAIN does not report {name}, requested was {wanted!r}"
        for name, wanted in requested.items()
        if name not in names
    ]
    wrong = [
        f"BRAIN reports {name} {str(value)[:40]!r}, requested was "
        f"{(_ALWAYS_SENT | dict(requested))[name]!r}"
        for name, value in contradictions(requested, reported)
    ]
    return wrong + missing


class AllowedSettings(BaseModel):
    """What BRAIN offers one account in one region."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    region: str = Field(min_length=1)
    choices: dict[str, tuple[str | int, ...]]  # by setting name, region excluded
    ranges: dict[str, tuple[float, float]]  # decay and truncation, both ends allowed

    def problem(self, settings: Mapping[str, Any]) -> str | None:
        for name, value in settings.items():
            if name == "region":
                if value != self.region:
                    return f"region {value!r}: the allowed values are those of {self.region}"
            elif name in self.ranges:
                low, high = self.ranges[name]
                if not low <= value <= high:
                    return f"{name} {value!r} is outside {low:g} to {high:g}"
            elif name not in self.choices:
                return f"BRAIN gave no allowed values for {name}"
            elif not any(_same(value, choice) for choice in self.choices[name]):
                offered = ", ".join(map(str, self.choices[name]))
                return f"{name} {value!r} is not one of {offered}"
        return None

    def for_prompt(self) -> dict[str, Any]:
        """The settings a model may choose. The grid is fixed by the catalogue."""
        lists = {k: list(v) for k, v in self.choices.items() if k not in GRID_NAMES}
        return lists | {k: {"min": low, "max": high} for k, (low, high) in self.ranges.items()}


def refusal(
    settings: Mapping[str, Any],
    allowed: AllowedSettings | None,
    *,
    grid: Mapping[str, Any] | None = None,
) -> str | None:
    """Why these complete settings must not be simulated, or None.

    ``grid`` is the one of the catalogue: fields belong to a region, universe and delay.
    """
    for name, value in (grid or {}).items():
        if not _same(settings[name], value):
            return f"{name} {settings[name]!r}: the catalogue is for {value!r}"
    if allowed is not None:
        return allowed.problem(settings)
    changed = [n for n, v in settings.items() if n not in (grid or {}) and v != DEFAULT_SETTINGS[n]]
    if changed:
        return (
            f"{', '.join(changed)}: without BRAIN's list of allowed values only the defaults can "
            "be used. Collect a catalogue, or add the list to one with catalog --add-settings-to"
        )
    return None


# ---------------------------------------------------------------------- OPTIONS /simulations

_RANGES: Final = ("decay", "truncation")


def _values(node: object, name: str) -> tuple[str | int, ...]:
    """The choices, all of the kind that is sent: "1" would never match a delay of 1."""
    if not isinstance(node, list) or not node:
        raise SettingsError(f"{name}: no list of choices")
    found = [item.get("value") if isinstance(item, dict) else None for item in node]
    kind = type(DEFAULT_SETTINGS[name])
    if any(type(value) is not kind or value == "" for value in found):
        raise SettingsError(f"{name}: a choice has no usable value, expected {kind.__name__}")
    return tuple(found)  # type: ignore[arg-type]


def _branch(node: object, region: str, name: str) -> object:
    """Choices are a plain list, or depend on the instrument type and then on the region."""
    for key, wanted in (("instrumentType", "EQUITY"), ("region", region)):
        if isinstance(node, dict):
            if node.keys() != {key} or not isinstance(node[key], dict) or wanted not in node[key]:
                raise SettingsError(f"{name}: no choices for {key} {wanted}")
            node = node[key][wanted]
    return node


def parse_options(body: object, region: str) -> AllowedSettings:
    """Read the assumed shape ``actions.POST.settings.children.<name>``, or raise SettingsError."""
    node: Any = body
    for key in ("actions", "POST", "settings", "children"):
        node = node.get(key) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            raise SettingsError(f"OPTIONS /simulations has no {key}")
    choices: dict[str, tuple[str | int, ...]] = {}
    ranges: dict[str, tuple[float, float]] = {}
    for name in DEFAULT_SETTINGS:
        entry = node.get(name)
        if not isinstance(entry, dict):
            raise SettingsError(f"OPTIONS /simulations has no {name}")
        if name in _RANGES:
            ends: list[Any] = [entry.get("minValue"), entry.get("maxValue")]
            if not all(type(end) in (int, float) for end in ends):
                raise SettingsError(f"{name}: no minValue and maxValue")
            if not all(map(math.isfinite, ends)) or ends[0] > ends[1]:
                raise SettingsError(f"{name}: {ends[0]} to {ends[1]} is not a range")
            ranges[name] = (float(ends[0]), float(ends[1]))
            continue
        values = _values(_branch(entry.get("choices"), region, name), name)
        if name != "region":
            choices[name] = values
        elif region not in values:
            raise SettingsError(f"region {region} is not offered to this account")
    return AllowedSettings(region=region, choices=choices, ranges=ranges)
