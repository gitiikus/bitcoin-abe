from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum


class PowerSource(StrEnum):
    DIESEL = "diesel"
    PROPANE = "propane"
    ELECTRIC = "electric"


class Verdict(StrEnum):
    START = "start"
    KEEP_RUNNING = "keep_running"
    STOP = "stop"
    STAY_OFF = "stay_off"


@dataclass(frozen=True, slots=True)
class Conditions:
    """What the block looks like right now, as far as equipment rules care."""

    at: datetime
    canopy_temp_c: float
    critical_temp_c: float
    inversion_c: float | None = None
    wind_mps: float | None = None
    sunrise: datetime | None = None
    dew_point_c: float | None = None
    wet_bulb_c: float | None = None

    @property
    def margin_c(self) -> float:
        return self.canopy_temp_c - self.critical_temp_c

    def past_sunrise(self, hold: timedelta = timedelta(0)) -> bool:
        return self.sunrise is not None and self.at >= self.sunrise + hold


@dataclass(frozen=True, slots=True)
class Decision:
    verdict: Verdict
    reasons: tuple[str, ...] = field(default_factory=tuple)
    expected_gain_c: float = 0.0
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def running(self) -> bool:
        return self.verdict in (Verdict.START, Verdict.KEEP_RUNNING)

    @property
    def changes_state(self) -> bool:
        return self.verdict in (Verdict.START, Verdict.STOP)


def ran_for(cond: Conditions, running_since: datetime | None) -> timedelta | None:
    if running_since is None:
        return None
    return cond.at - running_since
