from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import timedelta
from enum import Enum
from typing import Any

from budline.equipment import rules as rules_mod
from budline.equipment.base import PowerSource
from budline.equipment.heater import HeaterKind, HeaterSet
from budline.equipment.sprinkler import SprinklerZone
from budline.equipment.wind_machine import WindMachine

WIND = "wind_machine"
SPRINKLER = "sprinkler_zone"
HEATER = "heater"
KINDS = (WIND, SPRINKLER, HEATER)

Equipment = WindMachine | SprinklerZone | HeaterSet


class SpecError(ValueError):
    pass


@dataclass(frozen=True)
class _Shape:
    cls: type
    code_attr: str
    durations: dict[str, tuple[str, float]]
    enums: dict[str, type[Enum]]


SHAPES: dict[str, _Shape] = {
    WIND: _Shape(WindMachine, "machine_id", {"min_runtime": ("min_runtime_min", 60.0)}, {"power": PowerSource}),
    SPRINKLER: _Shape(SprinklerZone, "zone_id", {}, {}),
    HEATER: _Shape(HeaterSet, "set_id", {"burn_limit": ("burn_hours", 3600.0)}, {"kind": HeaterKind}),
}
_BY_CLASS = {shape.cls: kind for kind, shape in SHAPES.items()}


def kind_of(item: Equipment) -> str:
    try:
        return _BY_CLASS[type(item)]
    except KeyError:
        raise TypeError(f"not equipment: {item!r}") from None


def code_of(item: Equipment) -> str:
    return getattr(item, SHAPES[kind_of(item)].code_attr)


def to_spec(item: Equipment) -> dict[str, Any]:
    """Everything but the code, in the shape the farm file uses. Rules only appear when tuned."""
    shape = SHAPES[kind_of(item)]
    spec: dict[str, Any] = {}
    for f in fields(item):
        if f.name in (shape.code_attr, "rules"):
            continue
        value = getattr(item, f.name)
        if f.name in shape.durations:
            key, seconds = shape.durations[f.name]
            spec[key] = value.total_seconds() / seconds if value is not None else None
        elif isinstance(value, Enum):
            spec[f.name] = value.value
        else:
            spec[f.name] = value
    if item.rules is not None:
        spec["rules"] = rules_mod.to_dict(item.rules)
    return spec


def from_spec(kind: str, code: str, spec: dict[str, Any]) -> Equipment:
    shape = SHAPES.get(kind)
    if shape is None:
        raise SpecError(f"unknown equipment kind {kind!r}")
    names = {f.name for f in fields(shape.cls)} - {shape.code_attr, "rules"}
    by_key = {key: (attr, seconds) for attr, (key, seconds) in shape.durations.items()}
    kwargs: dict[str, Any] = {}
    try:
        for key, value in spec.items():
            if key in by_key:
                attr, seconds = by_key[key]
                kwargs[attr] = timedelta(seconds=value * seconds) if value is not None else None
            elif key in shape.enums:
                kwargs[key] = shape.enums[key](value)
            elif key in names:
                kwargs[key] = value
        if spec.get("rules"):
            kwargs["rules"] = rules_mod.from_dict(rules_mod.BY_KIND[kind], spec["rules"])
        return shape.cls(code, **kwargs)
    except (TypeError, ValueError) as exc:
        raise SpecError(f"{kind} {code}: {exc}") from None
