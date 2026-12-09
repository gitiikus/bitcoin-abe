from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from budline import units

COMPASS = [
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
]


class Quantity(StrEnum):
    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    SPEED = "speed"
    DIRECTION = "direction"
    PERCENT = "percent"
    VOLTAGE = "voltage"


@dataclass(frozen=True, slots=True)
class FieldSpec:
    name: str
    quantity: Quantity
    lo: float
    hi: float
    max_step: float | None = None
    stuck_after: int | None = None

    def tuned(self, **changes) -> FieldSpec:
        return replace(self, **changes)


FIELDS: dict[str, FieldSpec] = {
    spec.name: spec
    for spec in (
        FieldSpec("air_temp_c", Quantity.TEMPERATURE, -40.0, 50.0, max_step=6.0, stuck_after=12),
        FieldSpec("rh_pct", Quantity.HUMIDITY, 0.0, 103.0, max_step=40.0, stuck_after=36),
        FieldSpec("dew_point_c", Quantity.TEMPERATURE, -60.0, 35.0, max_step=8.0),
        FieldSpec("wind_speed_mps", Quantity.SPEED, 0.0, 60.0, max_step=25.0),
        FieldSpec("wind_dir_deg", Quantity.DIRECTION, 0.0, 360.0),
        FieldSpec("upper_temp_c", Quantity.TEMPERATURE, -40.0, 50.0, max_step=6.0, stuck_after=12),
        FieldSpec("leaf_wetness", Quantity.PERCENT, 0.0, 100.0),
        FieldSpec("battery_v", Quantity.VOLTAGE, 9.0, 16.5),
    )
}

MEASURED_FIELDS: tuple[str, ...] = tuple(FIELDS)

_TEMP_ALIASES = {
    "c": "C", "degc": "C", "deg c": "C", "°c": "C", "celsius": "C",
    "f": "F", "degf": "F", "deg f": "F", "°f": "F", "fahrenheit": "F",
    "k": "K", "kelvin": "K",
}
_SPEED_ALIASES = {
    "m/s": "m/s", "meters/second": "m/s", "ms": "m/s", "m s-1": "m/s",
    "km/h": "km/h", "kph": "km/h", "kmh": "km/h",
    "mph": "mph", "miles/hour": "mph",
    "kt": "kt", "kts": "kt", "knots": "kt",
}


class UnitError(ValueError):
    pass


def normalise_unit(quantity: Quantity, unit: str | None) -> str | None:
    if unit is None:
        return None
    key = unit.strip().lower()
    if quantity is Quantity.TEMPERATURE:
        found = _TEMP_ALIASES.get(key)
    elif quantity is Quantity.SPEED:
        found = _SPEED_ALIASES.get(key)
    elif quantity is Quantity.DIRECTION:
        found = "deg" if key in {"deg", "degrees", "°", "compass", ""} else None
    elif quantity in (Quantity.HUMIDITY, Quantity.PERCENT):
        found = "%" if key in {"%", "pct", "percent", ""} else None
    else:
        found = "V" if key in {"v", "volts", ""} else None
    if found is None:
        raise UnitError(f"unrecognised {quantity.value} unit {unit!r}")
    return found


def to_canonical(quantity: Quantity, value: float, unit: str | None) -> float:
    unit = normalise_unit(quantity, unit)
    if unit is None:
        return value
    if quantity is Quantity.TEMPERATURE:
        return units.to_celsius(value, unit)
    if quantity is Quantity.SPEED:
        return units.speed_to_mps(value, unit)
    return value


def compass_to_degrees(text: str) -> float | None:
    key = text.strip().upper()
    if key in COMPASS:
        return COMPASS.index(key) * 22.5
    return None


def parse_number(raw: str | None) -> float | None:
    if raw is None:
        return None
    text = raw.strip().strip('"')
    if text in {"", "NAN", "NaN", "nan", "---", "--", "-", "N/A", "null", "INF", "-INF"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None
