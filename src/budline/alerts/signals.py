from __future__ import annotations

from collections.abc import Iterable

from budline.alerts.lifecycle import AlertKind, Signal
from budline.alerts.messages import CELSIUS, Formatter, frost_summary, station_summary
from budline.engine import Assessment, RiskLevel
from budline.stations.health import HealthStatus, StationHealth

STATION_LEVELS = {
    HealthStatus.OFFLINE: RiskLevel.WARNING,
    HealthStatus.STALE: RiskLevel.WATCH,
    HealthStatus.LOW_BATTERY: RiskLevel.WATCH,
}


def frost_signal(a: Assessment, fmt: Formatter = CELSIUS, stage_label: str | None = None) -> Signal:
    summary = frost_summary(a, fmt, stage_label)
    return Signal(f"block:{a.block_id}", AlertKind.FROST, a.level, summary, block=a.block_id)


def frost_signals(assessments: Iterable[Assessment], fmt: Formatter = CELSIUS) -> list[Signal]:
    return [frost_signal(a, fmt) for a in assessments]


def station_signals(health: Iterable[StationHealth]) -> list[Signal]:
    return [
        Signal(f"station:{h.code}", AlertKind.STATION, STATION_LEVELS[h.status], station_summary(h))
        for h in health
        if h.status in STATION_LEVELS
    ]
