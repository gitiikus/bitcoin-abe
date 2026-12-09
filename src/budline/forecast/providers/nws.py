from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta

from budline.forecast.providers.base import ForecastError, HourlyPoint
from budline.units import speed_to_mps, to_celsius

_DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$")
_TEMP_UNITS = {"degC": "C", "degF": "F", "K": "K"}
_SPEED_UNITS = {"km_h-1": "km/h", "m_s-1": "m/s", "kn": "kt"}


def parse_duration(text: str) -> timedelta:
    m = _DURATION.match(text)
    if not m or not any(m.groups()):
        raise ForecastError(f"bad ISO 8601 duration {text!r}")
    days, hours, minutes = (int(g or 0) for g in m.groups())
    return timedelta(days=days, hours=hours, minutes=minutes)


def expand_valid_times(values: Iterable[dict]) -> dict[datetime, float]:
    """NWS gives 'start/duration' spans. Spread each across the hours it covers."""
    out: dict[datetime, float] = {}
    for item in values:
        value = item.get("value")
        if value is None:
            continue
        start_txt, _, dur_txt = item["validTime"].partition("/")
        try:
            start = datetime.fromisoformat(start_txt)
        except ValueError:
            raise ForecastError(f"bad validTime {item['validTime']!r}") from None
        if start.tzinfo is None:
            raise ForecastError("validTime without an offset")
        span = parse_duration(dur_txt) if dur_txt else timedelta(hours=1)
        for h in range(max(1, int(span.total_seconds() // 3600))):
            out[start + timedelta(hours=h)] = float(value)
    return out


def _series(
    props: dict, key: str, units: dict[str, str] | None = None, default: str = "",
    convert: Callable[[float, str], float] | None = None,
) -> dict[datetime, float]:
    series = props.get(key)
    if not series:
        return {}
    raw = expand_valid_times(series.get("values", []))
    if units is None or convert is None:
        return raw
    unit = units.get(series.get("uom", "").split(":")[-1], default)
    return {k: convert(v, unit) for k, v in raw.items()}


class NwsGridpoint:
    """api.weather.gov /gridpoints/{office}/{x},{y}, the raw grid rather than the text forecast."""

    name = "nws"
    hosts = ("api.weather.gov",)

    def looks_like(self, doc: dict) -> bool:
        props = doc.get("properties")
        return isinstance(props, dict) and isinstance(props.get("temperature"), dict)

    def parse(self, doc: dict) -> list[HourlyPoint]:
        props = doc.get("properties")
        if not isinstance(props, dict):
            raise ForecastError("not a gridpoint document: no properties")
        temp = _series(props, "temperature", _TEMP_UNITS, "C", to_celsius)
        dew = _series(props, "dewpoint", _TEMP_UNITS, "C", to_celsius)
        wind = _series(props, "windSpeed", _SPEED_UNITS, "km/h", speed_to_mps)
        sky = _series(props, "skyCover")
        hours = sorted(set(temp) | set(dew) | set(wind))
        return [HourlyPoint(h, temp.get(h), dew.get(h), wind.get(h), sky.get(h)) for h in hours]
