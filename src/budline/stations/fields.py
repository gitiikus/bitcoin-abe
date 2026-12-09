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

_UNIT_ALIASES: dict[Quantity, dict[str, str]] = {
    Quantity.TEMPERATURE: {
        "c": "C", "degc": "C", "deg c": "C", "°c": "C", "celsius": "C",
        "f": "F", "degf": "F", "deg f": "F", "°f": "F", "fahrenheit": "F",
        "k": "K", "kelvin": "K",
    },
    Quantity.SPEED: {
        "m/s": "m/s", "meters/second": "m/s", "ms": "m/s", "m s-1": "m/s",
        "km/h": "km/h", "kph": "km/h", "kmh": "km/h",
        "mph": "mph", "miles/hour": "mph",
        "kt": "kt", "kts": "kt", "knots": "kt",
    },
    Quantity.DIRECTION: {"deg": "deg", "degrees": "deg", "°": "deg", "compass": "deg", "": "deg"},
    Quantity.HUMIDITY: {"%": "%", "pct": "%", "percent": "%", "": "%"},
    Quantity.PERCENT: {"%": "%", "pct": "%", "percent": "%", "": "%", "mv": "mV"},
    Quantity.VOLTAGE: {"v": "V", "volts": "V", "": "V"},
}

_CONVERTERS = {
    Quantity.TEMPERATURE: units.to_celsius,
    Quantity.SPEED: units.speed_to_mps,
}


class UnitError(ValueError):
    pass


def normalise_unit(quantity: Quantity, unit: str | None) -> str | None:
    if unit is None:
        return None
    found = _UNIT_ALIASES[quantity].get(unit.strip().lower())
    if found is None:
        raise UnitError(f"unrecognised {quantity.value} unit {unit!r}")
    return found


def to_canonical(quantity: Quantity, value: float, unit: str | None) -> float:
    unit = normalise_unit(quantity, unit)
    convert = _CONVERTERS.get(quantity)
    if unit is None or convert is None:
        return value
    return convert(value, unit)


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
