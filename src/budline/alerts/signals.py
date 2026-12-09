from __future__ import annotations

from collections.abc import Iterable

from budline.alerts.lifecycle import AlertKind, Signal
from budline.engine import Assessment, RiskLevel
from budline.stations.health import HealthStatus, StationHealth

STATION_LEVELS = {
    HealthStatus.OFFLINE: RiskLevel.WARNING,
    HealthStatus.STALE: RiskLevel.WATCH,
    HealthStatus.LOW_BATTERY: RiskLevel.WATCH,
}


def frost_signal(a: Assessment, stage_label: str | None = None) -> Signal:
    parts = []
    if a.canopy.temp_c is not None:
        parts.append(f"canopy {a.canopy.temp_c:.1f}C")
    parts.append(f"T10 {a.threshold.t10_c:.1f}C" + (f" at {stage_label}" if stage_label else ""))
    if a.projected_min_c is not None:
        parts.append(f"low may reach {a.projected_min_c:.1f}C")
    starts = a.to_start()
    if starts:
        parts.append("start " + ", ".join(sorted(starts)))
    return Signal(f"block:{a.block_id}", AlertKind.FROST, a.level, "; ".join(parts), block=a.block_id)


def frost_signals(assessments: Iterable[Assessment]) -> list[Signal]:
    return [frost_signal(a) for a in assessments]


def station_signals(health: Iterable[StationHealth]) -> list[Signal]:
    out = []
    for h in health:
        level = STATION_LEVELS.get(h.status)
        if level is None:
            continue
        detail = h.status.value.replace("_", " ")
        if h.minutes_silent is not None and h.status is not HealthStatus.LOW_BATTERY:
            detail += f", silent {h.minutes_silent} min"
        if h.battery_v is not None:
            detail += f", battery {h.battery_v:.1f}V"
        out.append(Signal(f"station:{h.code}", AlertKind.STATION, level, detail))
    return out
