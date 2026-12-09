from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

UTAH_BANDS: tuple[tuple[float, float, float], ...] = (
    (float("-inf"), 1.4, 0.0),
    (1.4, 2.4, 0.5),
    (2.4, 9.1, 1.0),
    (9.1, 12.4, 0.5),
    (12.4, 15.9, 0.0),
    (15.9, 18.0, -0.5),
    (18.0, float("inf"), -1.0),
)


def utah_units(hourly_temps: Iterable[float]) -> float:
    """Richardson et al. 1974. Warm hours take chill back off."""
    total = 0.0
    for t in hourly_temps:
        for lo, hi, weight in UTAH_BANDS:
            if lo <= t < hi:
                total += weight
                break
    return total


def chill_hours(hourly_temps: Iterable[float], lo: float = 0.0, hi: float = 7.2) -> float:
    return float(sum(1 for t in hourly_temps if lo <= t <= hi))


@dataclass(frozen=True, slots=True)
class ChillTally:
    chill_hours: float
    utah_units: float

    def __add__(self, other: ChillTally) -> ChillTally:
        return ChillTally(self.chill_hours + other.chill_hours, self.utah_units + other.utah_units)


def season_utah(daily_units: Iterable[float]) -> float:
    """Running Utah total that never drops below zero, as the original model clamps it in autumn."""
    total = 0.0
    for u in daily_units:
        total = max(0.0, total + u)
    return total
