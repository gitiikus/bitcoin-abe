from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum


class TempUnit(StrEnum):
    C = "C"
    F = "F"
    K = "K"


class SpeedUnit(StrEnum):
    MPS = "m/s"
    KMH = "km/h"
    MPH = "mph"
    KNOT = "kt"


class PressureUnit(StrEnum):
    KPA = "kPa"
    HPA = "hPa"
    INHG = "inHg"
    MB = "mb"


_SPEED_TO_MPS = {
    SpeedUnit.MPS: 1.0,
    SpeedUnit.KMH: 1000.0 / 3600.0,
    SpeedUnit.MPH: 0.44704,
    SpeedUnit.KNOT: 1852.0 / 3600.0,
}

_PRESSURE_TO_KPA = {
    PressureUnit.KPA: 1.0,
    PressureUnit.HPA: 0.1,
    PressureUnit.MB: 0.1,
    PressureUnit.INHG: 3.386389,
}


def f_to_c(value: float) -> float:
    return (value - 32.0) * 5.0 / 9.0


def c_to_f(value: float) -> float:
    return value * 9.0 / 5.0 + 32.0


def to_celsius(value: float, unit: TempUnit | str) -> float:
    unit = TempUnit(unit)
    if unit is TempUnit.C:
        return value
    if unit is TempUnit.F:
        return f_to_c(value)
    return value - 273.15


def from_celsius(value: float, unit: TempUnit | str) -> float:
    unit = TempUnit(unit)
    if unit is TempUnit.C:
        return value
    if unit is TempUnit.F:
        return c_to_f(value)
    return value + 273.15


def delta_f_to_c(delta: float) -> float:
    return delta * 5.0 / 9.0


def delta_c_to_f(delta: float) -> float:
    return delta * 9.0 / 5.0


def speed_to_mps(value: float, unit: SpeedUnit | str) -> float:
    return value * _SPEED_TO_MPS[SpeedUnit(unit)]


def speed_from_mps(value: float, unit: SpeedUnit | str) -> float:
    return value / _SPEED_TO_MPS[SpeedUnit(unit)]


def pressure_to_kpa(value: float, unit: PressureUnit | str) -> float:
    return value * _PRESSURE_TO_KPA[PressureUnit(unit)]


def station_pressure_kpa(elevation_m: float) -> float:
    if elevation_m < -500 or elevation_m > 9000:
        raise ValueError(f"elevation out of range: {elevation_m}")
    return 101.325 * ((293.0 - 0.0065 * elevation_m) / 293.0) ** 5.26


def feet_to_m(value: float) -> float:
    return value * 0.3048


def mm_to_inches(value: float) -> float:
    return value / 25.4


def inches_to_mm(value: float) -> float:
    return value * 25.4


def acres_to_hectares(value: float) -> float:
    return value * 0.40468564224


def gpm_per_acre_to_mm_per_hour(gpm_per_acre: float) -> float:
    liters_per_minute = gpm_per_acre * 3.785411784
    liters_per_hour = liters_per_minute * 60.0
    return liters_per_hour / 4046.8564224


def mm_per_hour_to_gpm_per_acre(mm_per_hour: float) -> float:
    return mm_per_hour / gpm_per_acre_to_mm_per_hour(1.0)


@dataclass(frozen=True, slots=True)
class Temperature:
    celsius: float

    @classmethod
    def of(cls, value: float, unit: TempUnit | str = TempUnit.C) -> Temperature:
        if math.isnan(value):
            raise ValueError("temperature is NaN")
        return cls(to_celsius(value, unit))

    @property
    def fahrenheit(self) -> float:
        return c_to_f(self.celsius)

    def as_unit(self, unit: TempUnit | str) -> float:
        return from_celsius(self.celsius, unit)

    def __lt__(self, other: Temperature) -> bool:
        return self.celsius < other.celsius

    def __le__(self, other: Temperature) -> bool:
        return self.celsius <= other.celsius

    def __sub__(self, other: Temperature) -> float:
        return self.celsius - other.celsius

    def shifted(self, delta_c: float) -> Temperature:
        return Temperature(self.celsius + delta_c)

    def format(self, unit: TempUnit | str = TempUnit.C, digits: int = 1) -> str:
        unit = TempUnit(unit)
        return f"{self.as_unit(unit):.{digits}f}°{unit.value}"
