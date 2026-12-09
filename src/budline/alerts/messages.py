from __future__ import annotations

from dataclasses import dataclass

from budline.engine import Assessment, RiskLevel
from budline.stations.health import HealthStatus, StationHealth
from budline.units import c_to_f, delta_c_to_f


@dataclass(frozen=True, slots=True)
class Formatter:
    units: str = "C"

    def temp(self, celsius: float) -> str:
        if self.units == "F":
            return f"{c_to_f(celsius):.0f}F"
        return f"{celsius:.1f}C"

    def delta(self, celsius: float) -> str:
        if self.units == "F":
            return f"{delta_c_to_f(celsius):+.0f}F"
        return f"{celsius:+.1f}C"


CELSIUS = Formatter("C")


def level_word(level: int) -> str:
    return RiskLevel(level).label.upper().replace("_", " ")


def frost_summary(a: Assessment, fmt: Formatter = CELSIUS, stage_label: str | None = None) -> str:
    parts = []
    if a.canopy.temp_c is not None:
        parts.append(f"canopy {fmt.temp(a.canopy.temp_c)}")
    parts.append(f"T10 {fmt.temp(a.threshold.t10_c)}" + (f" at {stage_label}" if stage_label else ""))
    if a.projected_min_c is not None:
        parts.append(f"low may reach {fmt.temp(a.projected_min_c)}")
    starts = a.to_start()
    if starts:
        parts.append("start " + ", ".join(sorted(starts)))
    return "; ".join(parts)


def station_summary(h: StationHealth) -> str:
    detail = h.status.value.replace("_", " ")
    if h.minutes_silent is not None and h.status is not HealthStatus.LOW_BATTERY:
        detail += f", silent {h.minutes_silent} min"
    if h.battery_v is not None:
        detail += f", battery {h.battery_v:.1f}V"
    return detail


def alert_text(alert_id: int, subject: str, level: int, summary: str, resolved: bool = False) -> str:
    if resolved:
        return f"CLEAR {subject}: {summary}"
    return f"{level_word(level)} {subject}: {summary} (reply ACK {alert_id})"
