from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone, tzinfo

from budline.forecast.providers.base import ForecastError, HourlyPoint
from budline.units import speed_to_mps, to_celsius

_TEMP_UNITS = {"°C": "C", "°F": "F", "C": "C", "F": "F"}
_SPEED_UNITS = {"km/h": "km/h", "m/s": "m/s", "mp/h": "mph", "mph": "mph", "kn": "kt"}
_COLUMNS = ("temperature_2m", "dew_point_2m", "wind_speed_10m", "cloud_cover")


class OpenMeteo:
    """api.open-meteo.com /v1/forecast with hourly temperature_2m, dew_point_2m, wind_speed_10m, cloud_cover.

    Times come back as local wall clock with no offset unless the request
    asked for timezone=GMT. utc_offset_seconds says which, so it is applied
    whatever the timezone name was.
    """

    name = "open-meteo"
    hosts = ("open-meteo.com",)

    def looks_like(self, doc: dict) -> bool:
        hourly = doc.get("hourly")
        return isinstance(hourly, dict) and "time" in hourly

    def parse(self, doc: dict) -> list[HourlyPoint]:
        hourly = doc.get("hourly")
        if not isinstance(hourly, dict) or not isinstance(hourly.get("time"), list):
            raise ForecastError("not an Open-Meteo hourly document")
        zone = self._zone(doc.get("utc_offset_seconds", 0))
        times = [self._time(t, zone) for t in hourly["time"]]
        units = doc.get("hourly_units", {})
        temp_unit = self._unit(units.get("temperature_2m", "°C"), _TEMP_UNITS, "temperature")
        dew_unit = self._unit(units.get("dew_point_2m", "°C"), _TEMP_UNITS, "dew point")
        wind_unit = self._unit(units.get("wind_speed_10m", "km/h"), _SPEED_UNITS, "wind speed")
        temps, dews, winds, sky = (self._column(hourly, name, len(times)) for name in _COLUMNS)
        return [
            HourlyPoint(
                at.astimezone(UTC),
                None if t is None else to_celsius(float(t), temp_unit),
                None if td is None else to_celsius(float(td), dew_unit),
                None if w is None else speed_to_mps(float(w), wind_unit),
                None if c is None else float(c),
            )
            for at, t, td, w, c in zip(times, temps, dews, winds, sky, strict=True)
        ]

    @staticmethod
    def _zone(offset) -> tzinfo:
        try:
            seconds = int(offset or 0)
        except (TypeError, ValueError):
            raise ForecastError(f"bad utc_offset_seconds {offset!r}") from None
        return UTC if seconds == 0 else timezone(timedelta(seconds=seconds))

    @staticmethod
    def _column(hourly: dict, name: str, n: int) -> list:
        values = hourly.get(name)
        if values is None:
            return [None] * n
        if len(values) != n:
            raise ForecastError(f"{name} has {len(values)} values for {n} hours")
        return values

    @staticmethod
    def _time(text: str, zone: tzinfo) -> datetime:
        try:
            parsed = datetime.fromisoformat(text)
        except (TypeError, ValueError):
            raise ForecastError(f"bad hourly time {text!r}") from None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)

    @staticmethod
    def _unit(raw: str, table: dict[str, str], what: str) -> str:
        found = table.get(str(raw).strip())
        if found is None:
            raise ForecastError(f"unknown {what} unit {raw!r}")
        return found
