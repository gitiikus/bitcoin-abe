from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class DailyExtremes:
    day: date
    tmin_c: float
    tmax_c: float

    def __post_init__(self) -> None:
        if self.tmin_c > self.tmax_c:
            raise ValueError(f"{self.day}: tmin above tmax")


def simple_average(tmin: float, tmax: float, base: float, upper: float | None = None) -> float:
    hi = min(tmax, upper) if upper is not None else tmax
    lo = min(tmin, upper) if upper is not None else tmin
    return max(0.0, (hi + lo) / 2.0 - base)


def single_sine(tmin: float, tmax: float, base: float, upper: float | None = None) -> float:
    """Baskerville-Emin single sine, with optional horizontal upper cutoff."""
    if tmax <= base:
        return 0.0
    mean = (tmax + tmin) / 2.0
    amp = (tmax - tmin) / 2.0
    if amp == 0:
        dd = mean - base
    elif tmin >= base:
        dd = mean - base
    else:
        theta = math.asin(max(-1.0, min(1.0, (base - mean) / amp)))
        dd = ((mean - base) * (math.pi / 2 - theta) + amp * math.cos(theta)) / math.pi
    if upper is not None and tmax > upper:
        dd -= _sine_excess(tmin, tmax, upper)
    return max(0.0, dd)


def _sine_excess(tmin: float, tmax: float, threshold: float) -> float:
    mean = (tmax + tmin) / 2.0
    amp = (tmax - tmin) / 2.0
    if tmin >= threshold:
        return mean - threshold
    theta = math.asin(max(-1.0, min(1.0, (threshold - mean) / amp)))
    return ((mean - threshold) * (math.pi / 2 - theta) + amp * math.cos(theta)) / math.pi


METHODS = {
    "average": simple_average,
    "single_sine": single_sine,
}


@dataclass(frozen=True, slots=True)
class DegreeDayModel:
    base_c: float
    upper_c: float | None = None
    method: str = "single_sine"
    biofix: date | None = None

    def daily(self, tmin: float, tmax: float) -> float:
        fn = METHODS.get(self.method)
        if fn is None:
            raise ValueError(f"unknown degree day method {self.method!r}")
        return fn(tmin, tmax, self.base_c, self.upper_c)

    def accumulate(self, days: Iterable[DailyExtremes]) -> list[tuple[date, float]]:
        total = 0.0
        out: list[tuple[date, float]] = []
        last: date | None = None
        for d in sorted(days, key=lambda x: x.day):
            if last is not None and d.day == last:
                raise ValueError(f"duplicate day {d.day}")
            last = d.day
            if self.biofix is not None and d.day < self.biofix:
                continue
            total += self.daily(d.tmin_c, d.tmax_c)
            out.append((d.day, round(total, 3)))
        return out

    def total(self, days: Iterable[DailyExtremes]) -> float:
        acc = self.accumulate(days)
        return acc[-1][1] if acc else 0.0


@dataclass(frozen=True, slots=True)
class StageMilestone:
    stage: str
    gdd: float


def stage_from_gdd(milestones: Sequence[StageMilestone], gdd: float) -> tuple[str, float]:
    """Return the stage reached and progress toward the next one (0..1)."""
    if not milestones:
        raise ValueError("no milestones")
    ordered = sorted(milestones, key=lambda m: m.gdd)
    if gdd < ordered[0].gdd:
        return ordered[0].stage, 0.0
    for current, following in zip(ordered, ordered[1:], strict=False):
        if current.gdd <= gdd < following.gdd:
            span = following.gdd - current.gdd
            return current.stage, (gdd - current.gdd) / span if span else 0.0
    return ordered[-1].stage, 0.0


APPLE_RED_DELICIOUS_F = [
    ("silver_tip", 41),
    ("green_tip", 76),
    ("half_inch_green", 108),
    ("tight_cluster", 167),
    ("first_pink", 213),
    ("full_pink", 241),
    ("first_bloom", 272),
    ("full_bloom", 332),
    ("post_bloom", 392),
]


def fahrenheit_milestones(rows: Sequence[tuple[str, float]]) -> list[StageMilestone]:
    return [StageMilestone(stage, round(gdd_f * 5.0 / 9.0, 2)) for stage, gdd_f in rows]
