from __future__ import annotations

from datetime import timedelta
from typing import Any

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


def kind_of(item: Equipment) -> str:
    if isinstance(item, WindMachine):
        return WIND
    if isinstance(item, SprinklerZone):
        return SPRINKLER
    if isinstance(item, HeaterSet):
        return HEATER
    raise TypeError(f"not equipment: {item!r}")


def code_of(item: Equipment) -> str:
    if isinstance(item, WindMachine):
        return item.machine_id
    if isinstance(item, SprinklerZone):
        return item.zone_id
    return item.set_id


def to_spec(item: Equipment) -> dict[str, Any]:
    if isinstance(item, WindMachine):
        return {
            "hub_height_m": item.hub_height_m,
            "coverage_radius_m": item.coverage_radius_m,
            "power": item.power.value,
            "fuel_l_per_h": item.fuel_l_per_h,
            "electric_kw": item.electric_kw,
            "efficiency": item.efficiency,
            "min_runtime_min": item.min_runtime.total_seconds() / 60.0,
        }
    if isinstance(item, SprinklerZone):
        return {
            "area_ha": item.area_ha,
            "rate_mm_h": item.rate_mm_h,
            "rotation_s": item.rotation_s,
            "under_tree": item.under_tree,
        }
    if isinstance(item, HeaterSet):
        return {
            "kind": item.kind.value,
            "count": item.count,
            "area_ha": item.area_ha,
            "kw_each": item.kw_each,
            "fuel_per_h_each": item.fuel_per_h_each,
            "burn_hours": item.burn_limit.total_seconds() / 3600.0 if item.burn_limit else None,
        }
    raise TypeError(f"not equipment: {item!r}")


def from_spec(kind: str, code: str, spec: dict[str, Any]) -> Equipment:
    try:
        if kind == WIND:
            return WindMachine(
                code,
                hub_height_m=spec.get("hub_height_m", 10.5),
                coverage_radius_m=spec.get("coverage_radius_m", 110.0),
                power=PowerSource(spec.get("power", "diesel")),
                fuel_l_per_h=spec.get("fuel_l_per_h", 28.0),
                electric_kw=spec.get("electric_kw", 0.0),
                efficiency=spec.get("efficiency", 0.4),
                min_runtime=timedelta(minutes=spec.get("min_runtime_min", 30.0)),
            )
        if kind == SPRINKLER:
            return SprinklerZone(
                code,
                spec["area_ha"],
                spec["rate_mm_h"],
                spec.get("rotation_s", 60.0),
                spec.get("under_tree", False),
            )
        if kind == HEATER:
            burn = spec.get("burn_hours")
            return HeaterSet(
                code,
                HeaterKind(spec["kind"]),
                spec["count"],
                spec["area_ha"],
                kw_each=spec.get("kw_each"),
                fuel_per_h_each=spec.get("fuel_per_h_each"),
                burn_limit=timedelta(hours=burn) if burn else None,
            )
    except KeyError as exc:
        raise SpecError(f"{kind} {code}: missing {exc.args[0]}") from None
    except (TypeError, ValueError) as exc:
        raise SpecError(f"{kind} {code}: {exc}") from None
    raise SpecError(f"unknown equipment kind {kind!r}")
