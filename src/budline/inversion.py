from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from budline.numeric import least_squares
from budline.stations.readings import Reading
from budline.stations.series import Series


class InversionClass(StrEnum):
    NONE = "none"
    WEAK = "weak"
    MODERATE = "moderate"
    STRONG = "strong"


WEAK_BELOW_C = 1.0
STRONG_FROM_C = 2.5


@dataclass(frozen=True, slots=True)
class SensorLevel:
    height_m: float
    temp_c: float


@dataclass(frozen=True, slots=True)
class Profile:
    levels: tuple[SensorLevel, ...]

    @classmethod
    def from_pairs(cls, pairs: Iterable[tuple[float, float]]) -> Profile:
        levels = tuple(sorted((SensorLevel(h, t) for h, t in pairs), key=lambda s: s.height_m))
        if len(levels) < 2:
            raise ValueError("a profile needs at least two heights")
        heights = [lv.height_m for lv in levels]
        if len(set(heights)) != len(heights):
            raise ValueError("duplicate sensor heights")
        if heights[0] <= 0:
            raise ValueError("sensor heights must be above ground")
        return cls(levels)

    def temp_at(self, height_m: float) -> float:
        """Interpolate in log height, which follows the surface layer better than straight lines."""
        if height_m <= 0:
            raise ValueError("height must be positive")
        lv = self.levels
        if height_m <= lv[0].height_m:
            lo, hi = lv[0], lv[1]
        elif height_m >= lv[-1].height_m:
            lo, hi = lv[-2], lv[-1]
        else:
            lo, hi = next((a, b) for a, b in zip(lv, lv[1:], strict=False) if a.height_m <= height_m <= b.height_m)
        x0, x1 = math.log(lo.height_m), math.log(hi.height_m)
        frac = (math.log(height_m) - x0) / (x1 - x0)
        return lo.temp_c + (hi.temp_c - lo.temp_c) * frac

    def strength(self, canopy_m: float = 1.5, aloft_m: float = 10.0) -> float:
        return self.temp_at(aloft_m) - self.temp_at(canopy_m)

    def warmest(self) -> SensorLevel:
        return max(self.levels, key=lambda s: s.temp_c)


def classify(strength_c: float) -> InversionClass:
    if strength_c <= 0.0:
        return InversionClass.NONE
    if strength_c < WEAK_BELOW_C:
        return InversionClass.WEAK
    if strength_c < STRONG_FROM_C:
        return InversionClass.MODERATE
    return InversionClass.STRONG


def profile_from_reading(reading: Reading, canopy_m: float = 1.5, upper_m: float = 10.0) -> Profile | None:
    if reading.air_temp_c is None or reading.upper_temp_c is None:
        return None
    return Profile.from_pairs([(canopy_m, reading.air_temp_c), (upper_m, reading.upper_temp_c)])


@dataclass(frozen=True, slots=True)
class InversionTrend:
    latest_c: float
    mean_c: float
    slope_c_per_h: float
    samples: int

    @property
    def collapsing(self) -> bool:
        return self.slope_c_per_h < -0.5 and self.latest_c < WEAK_BELOW_C


def trend(readings: Sequence[Reading], canopy_m: float = 1.5, upper_m: float = 10.0) -> InversionTrend | None:
    pts = []
    for r in Series(readings):
        prof = profile_from_reading(r, canopy_m, upper_m)
        if prof is not None:
            pts.append((r.observed_at, prof.strength(canopy_m, upper_m)))
    if not pts:
        return None
    values = [v for _, v in pts]
    if len(pts) == 1:
        return InversionTrend(values[0], values[0], 0.0, 1)
    t0 = pts[0][0]
    xs = [(t - t0).total_seconds() / 3600.0 for t, _ in pts]
    try:
        slope = least_squares(xs, values).slope
    except ValueError:
        slope = 0.0
    return InversionTrend(values[-1], sum(values) / len(values), slope, len(values))
