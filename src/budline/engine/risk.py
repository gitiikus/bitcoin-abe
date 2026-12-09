from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import IntEnum

from budline.phenology import StageThreshold
from budline.stations.series import Series


class RiskLevel(IntEnum):
    CLEAR = 0
    WATCH = 1
    WARNING = 2
    CRITICAL = 3
    DAMAGE_LIKELY = 4

    @property
    def label(self) -> str:
        return self.name.lower()


@dataclass(frozen=True, slots=True)
class RiskBands:
    watch_c: float = 3.0
    warning_c: float = 1.5
    critical_c: float = 0.5
    damage_minutes: int = 30


@dataclass(frozen=True, slots=True)
class RiskCall:
    level: RiskLevel
    reasons: tuple[str, ...]
    margin_now_c: float | None
    margin_projected_c: float | None
    minutes_below_t10: int


def minutes_below(series: Series, threshold_c: float, offset_c: float, since: datetime) -> int:
    """Longest unbroken stretch at or under threshold, in minutes, ending at the latest reading."""
    vals = [(t, v + offset_c) for t, v in series.since(since).values("air_temp_c")]
    if not vals or vals[-1][1] > threshold_c:
        return 0
    start = vals[-1][0]
    for t, v in reversed(vals):
        if v > threshold_c:
            break
        start = t
    return int((vals[-1][0] - start) / timedelta(minutes=1))


def classify_risk(
    threshold: StageThreshold,
    canopy_now_c: float | None,
    projected_min_c: float | None,
    minutes_below_t10: int = 0,
    bands: RiskBands | None = None,
) -> RiskCall:
    bands = bands or RiskBands()
    t10 = threshold.t10_c
    now_margin = canopy_now_c - t10 if canopy_now_c is not None else None
    proj_margin = projected_min_c - t10 if projected_min_c is not None else None
    reasons: list[str] = []
    level = RiskLevel.CLEAR

    def bump(to: RiskLevel, why: str) -> None:
        nonlocal level
        if to > level:
            level = to
        reasons.append(why)

    if minutes_below_t10 >= bands.damage_minutes:
        bump(RiskLevel.DAMAGE_LIKELY, f"{minutes_below_t10} min at or below T10")
    if now_margin is not None:
        if now_margin <= bands.critical_c:
            bump(RiskLevel.CRITICAL, f"canopy {now_margin:+.1f}C from T10")
        elif now_margin <= bands.warning_c:
            bump(RiskLevel.WARNING, f"canopy {now_margin:+.1f}C from T10")
        elif now_margin <= bands.watch_c:
            bump(RiskLevel.WATCH, f"canopy {now_margin:+.1f}C from T10")
    if proj_margin is not None:
        if proj_margin <= 0:
            bump(RiskLevel.WARNING, f"projected low {proj_margin:+.1f}C from T10")
        elif proj_margin <= bands.watch_c:
            bump(RiskLevel.WATCH, f"projected low {proj_margin:+.1f}C from T10")
    if now_margin is None and proj_margin is None:
        reasons.append("no temperature data")
    return RiskCall(level, tuple(reasons), now_margin, proj_margin, minutes_below_t10)
