from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from budline.equipment.base import Conditions, Decision, PowerSource, Verdict, ran_for
from budline.inversion import InversionClass, classify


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
    lockout_wind_mps: float = 9.0


def _blockers(cond: Conditions, rules: WindRules) -> list[str]:
    out = []
    inv = cond.inversion_c
    if inv is None:
        out.append("no inversion reading")
    elif inv < rules.min_inversion_c:
        out.append(f"inversion {inv:.1f}C below {rules.min_inversion_c:.1f}C ({classify(inv).value})")
    if cond.wind_mps is not None and cond.wind_mps > rules.max_wind_mps:
        out.append(f"wind {cond.wind_mps:.1f} m/s already mixing the air")
    return out


def _decide_off(cond: Conditions, rules: WindRules, gain: float) -> Decision:
    if cond.margin_c > rules.start_margin_c:
        return Decision(Verdict.STAY_OFF, (f"canopy {cond.margin_c:.1f}C above critical",))
    blockers = _blockers(cond, rules)
    if blockers:
        return Decision(Verdict.STAY_OFF, tuple(blockers))
    reasons = [f"canopy within {rules.start_margin_c:.1f}C of critical"]
    if cond.inversion_c is not None and classify(cond.inversion_c) is InversionClass.STRONG:
        reasons.append("strong inversion")
    return Decision(Verdict.START, tuple(reasons), gain)


def _decide_on(machine: WindMachine, cond: Conditions, running_since: datetime, rules: WindRules, gain: float):
    margin = cond.margin_c
    warnings = []
    if margin < -gain:
        warnings.append("canopy below critical even with the fan's expected lift; add another method")
    if ran_for(cond, running_since) < machine.min_runtime:
        return Decision(Verdict.KEEP_RUNNING, ("inside minimum runtime",), gain, tuple(warnings))
    blockers = _blockers(cond, rules)
    if blockers and margin > 0:
        return Decision(Verdict.STOP, tuple(blockers))
    if margin >= rules.stop_margin_c:
        if cond.sunrise is None or cond.past_sunrise(rules.hold_after_sunrise):
            return Decision(Verdict.STOP, (f"canopy {margin:.1f}C above critical",))
        return Decision(Verdict.KEEP_RUNNING, ("warm enough but holding until after sunrise",), gain)
    return Decision(Verdict.KEEP_RUNNING, ("canopy still near critical",), gain, tuple(warnings))


def decide(
    machine: WindMachine,
    cond: Conditions,
    running_since: datetime | None,
    rules: WindRules | None = None,
) -> Decision:
    rules = rules or WindRules()
    if cond.wind_mps is not None and cond.wind_mps >= rules.lockout_wind_mps:
        verdict = Verdict.STOP if running_since is not None else Verdict.STAY_OFF
        return Decision(verdict, (f"wind {cond.wind_mps:.1f} m/s over the blade lockout",))
    gain = machine.gain_at(cond.inversion_c, 0.0) if cond.inversion_c is not None else 0.0
    if running_since is None:
        return _decide_off(cond, rules, gain)
    return _decide_on(machine, cond, running_since, rules, gain)
