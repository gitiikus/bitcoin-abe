from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from budline.engine.model import Block
from budline.inversion import profile_from_reading
from budline.stations.series import Series


@dataclass(frozen=True, slots=True)
class CanopyEstimate:
    temp_c: float | None
    dew_point_c: float | None
    inversion_c: float | None
    wind_mps: float | None
    stations_used: tuple[str, ...]
    stale: tuple[str, ...]

    @property
    def virtual(self) -> bool:
        return any(code.startswith("virtual:") for code in self.stations_used)


class _Weighted:
    def __init__(self) -> None:
        self.total = 0.0
        self.weight = 0.0

    def add(self, value: float | None, weight: float) -> None:
        if value is not None:
            self.total += value * weight
            self.weight += weight

    def mean(self) -> float | None:
        return self.total / self.weight if self.weight else None


def _fresh(series: Series, field: str, cutoff: datetime):
    r = series.latest(field)
    return r if r is not None and r.observed_at >= cutoff else None


NIGHT_GRADIENT_C_PER_100M = 0.6
DAY_LAPSE_C_PER_100M = -0.65


def height_adjusted(temp_c: float, from_m: float, to_m: float, night: bool) -> float:
    """Move a temperature between elevations.

    By day air cools with height. On a calm frost night the slope is the
    other way round inside the inversion: cold air drains and pools low, so
    a block below its donor station runs colder, not warmer.
    """
    rate = NIGHT_GRADIENT_C_PER_100M if night else DAY_LAPSE_C_PER_100M
    return temp_c + (to_m - from_m) / 100.0 * rate


def _from_link(series: Series, cutoff: datetime, heights: tuple[float, float]):
    latest = _fresh(series, "air_temp_c", cutoff)
    if latest is None:
        return None
    humid = _fresh(series, "dew_point_c", cutoff) or _fresh(series, "rh_pct", cutoff)
    upper = _fresh(series, "upper_temp_c", cutoff)
    prof = profile_from_reading(upper, *heights) if upper else None
    wind = _fresh(series, "wind_speed_mps", cutoff)
    return (
        latest.air_temp_c,
        humid.resolved_dew_point() if humid else None,
        prof.strength() if prof is not None else None,
        wind.wind_speed_mps if wind is not None else None,
    )


def estimate_canopy(
    block: Block,
    stations: Mapping[str, Series],
    now: datetime,
    stale_after: timedelta = timedelta(minutes=20),
    sensor_heights: Mapping[str, tuple[float, float]] | None = None,
    elevations: Mapping[str, float] | None = None,
    night: bool = True,
) -> CanopyEstimate:
    """Blend linked stations into one canopy picture.

    Each field takes its own freshest value inside the staleness window, so a
    logger that dropped humidity on its last scan still lends its dew point
    from the scan before. When every linked station is silent and the farm's
    elevations are known, the other fresh stations stand in, moved to the
    block's height; the estimate is then marked virtual.
    """
    cutoff = now - stale_after
    heights = sensor_heights or {}
    temp, dew = _Weighted(), _Weighted()
    inversions: list[float] = []
    winds: list[float] = []
    used: list[str] = []
    stale: list[str] = []
    for link in block.stations:
        got = _from_link(stations.get(link.station_id) or Series(), cutoff, heights.get(link.station_id, (1.5, 10.0)))
        if got is None:
            stale.append(link.station_id)
            continue
        used.append(link.station_id)
        t, td, inv, wind = got
        temp.add(t + link.offset_c, link.weight)
        dew.add(td, link.weight)
        if inv is not None:
            inversions.append(inv)
        if wind is not None:
            winds.append(wind)

    linked = {link.station_id for link in block.stations}
    if temp.mean() is None and elevations:
        for code, series in stations.items():
            if code in linked or code not in elevations:
                continue
            got = _from_link(series, cutoff, heights.get(code, (1.5, 10.0)))
            if got is None:
                continue
            t, td, inv, wind = got
            gap = abs(block.elevation_m - elevations[code])
            temp.add(height_adjusted(t, elevations[code], block.elevation_m, night), 1.0 / (1.0 + gap / 50.0))
            dew.add(td, 1.0)
            used.append(f"virtual:{code}")
            if inv is not None:
                inversions.append(inv)
            if wind is not None:
                winds.append(wind)

    mean_temp = temp.mean()
    return CanopyEstimate(
        mean_temp + block.cold_offset_c if mean_temp is not None else None,
        dew.mean(),
        max(inversions, default=None),
        max(winds, default=None),
        tuple(used),
        tuple(stale),
    )
