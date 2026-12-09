from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from budline import psychro

MEASURED_FIELDS = (
    "air_temp_c",
    "rh_pct",
    "dew_point_c",
    "wind_speed_mps",
    "wind_dir_deg",
    "upper_temp_c",
    "leaf_wetness",
    "battery_v",
)


@dataclass(frozen=True, slots=True)
class Reading:
    station_id: str
    observed_at: datetime
    air_temp_c: float | None = None
    rh_pct: float | None = None
    dew_point_c: float | None = None
    wind_speed_mps: float | None = None
    wind_dir_deg: float | None = None
    upper_temp_c: float | None = None
    leaf_wetness: float | None = None
    battery_v: float | None = None
    flags: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.station_id:
            raise ValueError("reading needs a station id")
        if self.observed_at.tzinfo is None:
            raise ValueError("observed_at must be timezone aware")
        for name in MEASURED_FIELDS:
            v = getattr(self, name)
            if v is not None and isinstance(v, float) and math.isnan(v):
                object.__setattr__(self, name, None)

    @property
    def observed_utc(self) -> datetime:
        return self.observed_at.astimezone(UTC)

    def resolved_dew_point(self) -> float | None:
        if self.dew_point_c is not None:
            return self.dew_point_c
        if self.air_temp_c is None or self.rh_pct is None or self.rh_pct <= 0:
            return None
        return psychro.dew_point(self.air_temp_c, min(self.rh_pct, 100.0))

    def wet_bulb(self, pressure_kpa: float = psychro.SEA_LEVEL_KPA) -> float | None:
        td = self.resolved_dew_point()
        if td is None or self.air_temp_c is None:
            return None
        return psychro.wet_bulb(self.air_temp_c, min(td, self.air_temp_c), pressure_kpa)

    def inversion_c(self) -> float | None:
        if self.upper_temp_c is None or self.air_temp_c is None:
            return None
        return self.upper_temp_c - self.air_temp_c

    def with_flags(self, *flags: str) -> Reading:
        return replace(self, flags=self.flags | frozenset(flags))

    def without(self, *names: str) -> Reading:
        bad = set(names) - set(MEASURED_FIELDS)
        if bad:
            raise ValueError(f"not measured fields: {sorted(bad)}")
        return replace(self, **{n: None for n in names})

    def has_any_measurement(self) -> bool:
        return any(getattr(self, n) is not None for n in MEASURED_FIELDS)
