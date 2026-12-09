from __future__ import annotations

from collections.abc import Iterable

from budline.alerts.lifecycle import AlertKind, Signal
from budline.alerts.messages import frost_facts, station_facts, summary
from budline.engine import Assessment, RiskLevel
from budline.stations.health import HealthStatus, StationHealth

STATION_LEVELS = {
    HealthStatus.OFFLINE: RiskLevel.WARNING,
    HealthStatus.STALE: RiskLevel.WATCH,
    HealthStatus.LOW_BATTERY: RiskLevel.WATCH,
}


def frost_signal(a: Assessment, stage_label: str | None = None) -> Signal:
    facts = frost_facts(a, stage_label)
    return Signal(f"block:{a.block_id}", AlertKind.FROST, a.level, summary("frost", facts), block=a.block_id,
                  facts=facts)


def frost_signals(assessments: Iterable[Assessment]) -> list[Signal]:
    return [frost_signal(a) for a in assessments]


def station_signals(health: Iterable[StationHealth]) -> list[Signal]:
    out = []
    for h in health:
        if h.status not in STATION_LEVELS:
            continue
        facts = station_facts(h)
        out.append(Signal(f"station:{h.code}", AlertKind.STATION, STATION_LEVELS[h.status],
                          summary("station", facts), facts=facts))
    return out
