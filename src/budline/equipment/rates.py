from __future__ import annotations

from dataclasses import dataclass

from budline.equipment.base import PowerSource
from budline.equipment.heater import HeaterSet
from budline.equipment.sprinkler import SprinklerZone
from budline.equipment.wind_machine import WindMachine


@dataclass(frozen=True, slots=True)
class Rates:
    """What one hour of running costs in fuel, power and water."""

    fuel_per_h: float = 0.0
    fuel_unit: str = ""
    kwh_per_h: float = 0.0
    water_m3_per_h: float = 0.0

    def draw(self, kind: str) -> float:
        """Per-hour draw on a supply of the given kind (water, or a fuel)."""
        return self.water_m3_per_h if kind == "water" else self.fuel_per_h


def rates_of(item) -> Rates:
    if isinstance(item, WindMachine):
        if item.power is PowerSource.ELECTRIC:
            return Rates(kwh_per_h=item.electric_kw)
        return Rates(fuel_per_h=item.fuel_l_per_h, fuel_unit="L")
    if isinstance(item, SprinklerZone):
        return Rates(water_m3_per_h=item.flow_m3_h)
    if isinstance(item, HeaterSet):
        return Rates(fuel_per_h=item.fuel_per_h, fuel_unit=item.fuel_unit)
    raise TypeError(f"not equipment: {item!r}")
