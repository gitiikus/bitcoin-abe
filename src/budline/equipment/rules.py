from __future__ import annotations

from dataclasses import fields
from datetime import timedelta
from typing import Any

from budline.equipment.heater import HeaterRules
from budline.equipment.sprinkler import SprinklerRules
from budline.equipment.wind_machine import WindRules

Rules = WindRules | SprinklerRules | HeaterRules

BY_KIND: dict[str, type] = {
    "wind_machine": WindRules,
    "sprinkler_zone": SprinklerRules,
    "heater": HeaterRules,
}


def to_dict(rules: Rules) -> dict[str, float]:
    """Flat, JSON-safe form. Durations become <name>_min so the farm file and the stored spec read alike."""
    out: dict[str, float] = {}
    for f in fields(rules):
        value = getattr(rules, f.name)
        if isinstance(value, timedelta):
            out[f"{f.name}_min"] = value.total_seconds() / 60.0
        else:
            out[f.name] = value
    return out


def from_dict(cls: type, data: dict[str, Any]) -> Rules:
    known = {f.name for f in fields(cls)}
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        if key.endswith("_min") and key[:-4] in known:
            kwargs[key[:-4]] = timedelta(minutes=value)
        elif key in known:
            kwargs[key] = value
        else:
            raise ValueError(f"unknown rule {key!r} for {cls.__name__}")
    return cls(**kwargs)


def layered(*layers: dict[str, Any] | None) -> dict[str, Any]:
    """Later layers win key by key, so a machine can override one farm default and keep the rest."""
    out: dict[str, Any] = {}
    for layer in layers:
        out.update({k: v for k, v in (layer or {}).items() if v is not None})
    return out
