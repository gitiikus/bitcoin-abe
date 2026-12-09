from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo

OFFICIAL_ZENITH = 90.833
CIVIL_ZENITH = 96.0


@dataclass(frozen=True, slots=True)
class SunTimes:
    day: date
    sunrise: datetime | None
    sunset: datetime | None
    polar: str | None = None

    def night_length(self, next_sunrise: datetime | None) -> timedelta | None:
        if self.sunset is None or next_sunrise is None:
            return None
        return next_sunrise - self.sunset


def _julian_day(d: date) -> float:
    return datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp() / 86400.0 + 2440587.5


def _solar_params(jd: float) -> tuple[float, float]:
    """Equation of time (minutes) and declination (degrees) for a Julian day."""
    t = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + t * (36000.76983 + 0.0003032 * t)) % 360
    m = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    mr = math.radians(m)
    c = (
        math.sin(mr) * (1.914602 - t * (0.004817 + 0.000014 * t))
        + math.sin(2 * mr) * (0.019993 - 0.000101 * t)
        + math.sin(3 * mr) * 0.000289
    )
    true_long = l0 + c
    omega = 125.04 - 1934.136 * t
    app_long = true_long - 0.00569 - 0.00478 * math.sin(math.radians(omega))
    seconds = 21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))
    obliq0 = 23.0 + (26.0 + seconds / 60.0) / 60.0
    obliq = obliq0 + 0.00256 * math.cos(math.radians(omega))
    decl = math.degrees(math.asin(math.sin(math.radians(obliq)) * math.sin(math.radians(app_long))))
    y = math.tan(math.radians(obliq) / 2) ** 2
    l0r = math.radians(l0)
    eq_time = 4 * math.degrees(
        y * math.sin(2 * l0r)
        - 2 * e * math.sin(mr)
        + 4 * e * y * math.sin(mr) * math.cos(2 * l0r)
        - 0.5 * y * y * math.sin(4 * l0r)
        - 1.25 * e * e * math.sin(2 * mr)
    )
    return eq_time, decl


def _hour_angle(lat: float, decl: float, zenith: float) -> float | None:
    cos_ha = (math.cos(math.radians(zenith)) / (math.cos(math.radians(lat)) * math.cos(math.radians(decl)))) - (
        math.tan(math.radians(lat)) * math.tan(math.radians(decl))
    )
    if cos_ha > 1.0:
        return None
    if cos_ha < -1.0:
        return -1.0
    return math.degrees(math.acos(cos_ha))


def sun_times(day: date, lat: float, lon: float, zenith: float = OFFICIAL_ZENITH) -> SunTimes:
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError("latitude/longitude out of range")
    jd = _julian_day(day) + 0.5
    eq_time, decl = _solar_params(jd)
    ha = _hour_angle(lat, decl, zenith)
    if ha is None:
        return SunTimes(day, None, None, polar="night")
    if ha == -1.0:
        return SunTimes(day, None, None, polar="day")
    noon_min = 720 - 4 * lon - eq_time
    eq_rise, decl_rise = _solar_params(jd + (noon_min - 4 * ha) / 1440.0)
    ha_rise = _hour_angle(lat, decl_rise, zenith) or ha
    eq_set, decl_set = _solar_params(jd + (noon_min + 4 * ha) / 1440.0)
    ha_set = _hour_angle(lat, decl_set, zenith) or ha
    rise_min = 720 - 4 * (lon + ha_rise) - eq_rise
    set_min = 720 - 4 * (lon - ha_set) - eq_set
    midnight = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return SunTimes(
        day,
        midnight + timedelta(minutes=rise_min),
        midnight + timedelta(minutes=set_min),
    )


@dataclass(frozen=True, slots=True)
class Night:
    """One frost night: sunset on the evening date to sunrise the next morning, UTC."""

    evening: date
    sunset: datetime
    sunrise: datetime

    def __post_init__(self) -> None:
        if self.sunrise <= self.sunset:
            raise ValueError("sunrise must follow sunset")

    @property
    def hours(self) -> float:
        return (self.sunrise - self.sunset).total_seconds() / 3600.0

    def contains(self, moment: datetime) -> bool:
        return self.sunset <= moment <= self.sunrise

    def hours_since_sunset(self, moment: datetime) -> float:
        return (moment - self.sunset).total_seconds() / 3600.0


def frost_night(evening: date, lat: float, lon: float) -> Night:
    tonight = sun_times(evening, lat, lon)
    tomorrow = sun_times(evening + timedelta(days=1), lat, lon)
    if tonight.sunset is None or tomorrow.sunrise is None:
        raise ValueError(f"no sunset/sunrise pair at latitude {lat} on {evening}")
    sunrise = tomorrow.sunrise
    if sunrise <= tonight.sunset:
        sunrise += timedelta(days=1)
    return Night(evening, tonight.sunset, sunrise)


def night_for(moment: datetime, lat: float, lon: float, tz: tzinfo) -> Night:
    """The frost night a timestamp belongs to. Anything before local noon counts toward the previous evening."""
    local = moment.astimezone(tz)
    evening = local.date() if local.hour >= 12 else local.date() - timedelta(days=1)
    return frost_night(evening, lat, lon)


def latest_sunrise(night: Night, now: datetime, lat: float, lon: float) -> datetime:
    """The sunrise that equipment rules should measure against at this moment.

    Before tonight's sunset that is this morning's sunrise, not tomorrow's;
    otherwise an afternoon check would think the sun is not up yet.
    """
    if now >= night.sunset:
        return night.sunrise
    return frost_night(night.evening - timedelta(days=1), lat, lon).sunrise
