from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from budline.inversion import InversionClass, classify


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
class WindMachine:
    machine_id: str
    hub_height_m: float = 10.5
    coverage_radius_m: float = 110.0
    power: PowerSource = PowerSource.DIESEL
    fuel_l_per_h: float = 28.0
    electric_kw: float = 0.0
    efficiency: float = 0.4
    min_runtime: timedelta = timedelta(minutes=30)

    def __post_init__(self) -> None:
        if not 0 < self.efficiency <= 1:
            raise ValueError("efficiency must be in (0, 1]")
        if self.coverage_radius_m <= 0:
            raise ValueError("coverage radius must be positive")

    @property
    def coverage_ha(self) -> float:
        return math.pi * self.coverage_radius_m**2 / 10_000.0

    def gain_at(self, inversion_c: float, distance_m: float) -> float:
        """Canopy warming at a distance from the tower.

        Field trials land around a third to a half of the inversion near the
        tower, fading with distance. Exponential fall-off fitted so the edge of
        the rated radius gets roughly a third of the peak.
        """
        if inversion_c <= 0 or distance_m < 0:
            return 0.0
        peak = inversion_c * self.efficiency
        return peak * math.exp(-distance_m / (self.coverage_radius_m * 0.91))

    def run_cost(self, hours: float, fuel_price: float = 0.0, kwh_price: float = 0.0) -> float:
        if hours < 0:
            raise ValueError("negative hours")
        if self.power is PowerSource.ELECTRIC:
            return hours * self.electric_kw * kwh_price
        return hours * self.fuel_l_per_h * fuel_price


@dataclass(frozen=True, slots=True)
class WindRules:
    start_margin_c: float = 1.0
    stop_margin_c: float = 1.5
    min_inversion_c: float = 1.0
    max_wind_mps: float = 2.5
    hold_after_sunrise: timedelta = timedelta(minutes=30)


@dataclass(frozen=True, slots=True)
class Conditions:
    at: datetime
    canopy_temp_c: float
    critical_temp_c: float
    inversion_c: float | None
    wind_mps: float | None
    sunrise: datetime | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    verdict: Verdict
    reasons: tuple[str, ...] = field(default_factory=tuple)
    expected_gain_c: float = 0.0

    @property
    def running(self) -> bool:
        return self.verdict in (Verdict.START, Verdict.KEEP_RUNNING)


def decide(
    machine: WindMachine,
    cond: Conditions,
    running_since: datetime | None,
    rules: WindRules | None = None,
) -> Decision:
    rules = rules or WindRules()
    running = running_since is not None
    reasons: list[str] = []
    margin = cond.canopy_temp_c - cond.critical_temp_c
    inv = cond.inversion_c
    gain = machine.gain_at(inv, 0.0) if inv is not None else 0.0

    blockers = []
    if inv is None:
        blockers.append("no inversion reading")
    elif inv < rules.min_inversion_c:
        blockers.append(f"inversion {inv:.1f}C below {rules.min_inversion_c:.1f}C ({classify(inv).value})")
    if cond.wind_mps is not None and cond.wind_mps > rules.max_wind_mps:
        blockers.append(f"wind {cond.wind_mps:.1f} m/s already mixing the air")

    if not running:
        if margin > rules.start_margin_c:
            return Decision(Verdict.STAY_OFF, (f"canopy {margin:.1f}C above critical",))
        if blockers:
            return Decision(Verdict.STAY_OFF, tuple(blockers))
        reasons.append(f"canopy within {rules.start_margin_c:.1f}C of critical")
        if inv is not None and classify(inv) is InversionClass.STRONG:
            reasons.append("strong inversion")
        return Decision(Verdict.START, tuple(reasons), gain)

    ran_for = cond.at - running_since
    if ran_for < machine.min_runtime:
        return Decision(Verdict.KEEP_RUNNING, ("inside minimum runtime",), gain)
    if blockers and margin > 0:
        return Decision(Verdict.STOP, tuple(blockers))
    after_sunrise = cond.sunrise is not None and cond.at >= cond.sunrise + rules.hold_after_sunrise
    if margin >= rules.stop_margin_c and (after_sunrise or cond.sunrise is None):
        return Decision(Verdict.STOP, (f"canopy {margin:.1f}C above critical",))
    if margin >= rules.stop_margin_c:
        reasons.append("warm enough but holding until after sunrise")
    else:
        reasons.append("canopy still near critical")
    return Decision(Verdict.KEEP_RUNNING, tuple(reasons), gain)
