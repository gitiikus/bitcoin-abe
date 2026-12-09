from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from itertools import pairwise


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


def _area_above(tmin: float, tmax: float, threshold: float) -> float:
    if tmax <= threshold:
        return 0.0
    mean = (tmax + tmin) / 2.0
    if tmin >= threshold:
        return mean - threshold
    amp = (tmax - tmin) / 2.0
    theta = math.asin(max(-1.0, min(1.0, (threshold - mean) / amp)))
    return ((mean - threshold) * (math.pi / 2 - theta) + amp * math.cos(theta)) / math.pi


def single_sine(tmin: float, tmax: float, base: float, upper: float | None = None) -> float:
    """Baskerville-Emin single sine, with optional horizontal upper cutoff."""
    dd = _area_above(tmin, tmax, base)
    if upper is not None:
        dd -= _area_above(tmin, tmax, upper)
    return max(0.0, dd)


class Method(StrEnum):
    AVERAGE = "average"
    SINGLE_SINE = "single_sine"


_METHOD_FNS = {
    Method.AVERAGE: simple_average,
    Method.SINGLE_SINE: single_sine,
}


@dataclass(frozen=True, slots=True)
class DegreeDayModel:
    base_c: float
    upper_c: float | None = None
    method: Method = Method.SINGLE_SINE
    biofix: date | None = None

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "method", Method(self.method))
        except ValueError:
            raise ValueError(f"unknown degree day method {self.method!r}") from None
        if self.upper_c is not None and self.upper_c <= self.base_c:
            raise ValueError("upper threshold must be above the base")

    def daily(self, tmin: float, tmax: float) -> float:
        return _METHOD_FNS[self.method](tmin, tmax, self.base_c, self.upper_c)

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


@dataclass(frozen=True, slots=True)
class StageEstimate:
    stage: str
    progress: float
    gdd: float
    dormant: bool = False

    def gdd_to_next(self, milestones: Sequence[StageMilestone]) -> float | None:
        later = [m.gdd for m in milestones if m.gdd > self.gdd]
        return min(later) - self.gdd if later else None


def stage_from_gdd(milestones: Sequence[StageMilestone], gdd: float) -> StageEstimate:
    if not milestones:
        raise ValueError("no milestones")
    ordered = sorted(milestones, key=lambda m: m.gdd)
    if gdd < ordered[0].gdd:
        return StageEstimate(ordered[0].stage, 0.0, gdd, dormant=True)
    for current, following in pairwise(ordered):
        if current.gdd <= gdd < following.gdd:
            span = following.gdd - current.gdd
            return StageEstimate(current.stage, (gdd - current.gdd) / span if span else 0.0, gdd)
    return StageEstimate(ordered[-1].stage, 0.0, gdd)


@dataclass(frozen=True)
class PhenologyModel:
    crop: str
    model: DegreeDayModel
    milestones: tuple[StageMilestone, ...]

    def estimate(self, days: Iterable[DailyExtremes]) -> StageEstimate:
        return stage_from_gdd(self.milestones, self.model.total(days))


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


def fahrenheit_milestones(rows: Sequence[tuple[str, float]]) -> tuple[StageMilestone, ...]:
    return tuple(StageMilestone(stage, round(gdd_f * 5.0 / 9.0, 2)) for stage, gdd_f in rows)


def apple_model(season: int) -> PhenologyModel:
    return PhenologyModel(
        crop="apple",
        model=DegreeDayModel(base_c=round((43 - 32) * 5 / 9, 2), biofix=date(season, 1, 1)),
        milestones=fahrenheit_milestones(APPLE_RED_DELICIOUS_F),
    )
