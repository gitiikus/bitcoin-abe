from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from budline.equipment.base import Conditions, Decision, Verdict, ran_for


class HeaterKind(StrEnum):
    RETURN_STACK = "return_stack"
    PROPANE = "propane"
    PELLET_CANDLE = "pellet_candle"


_DEFAULTS = {
    HeaterKind.RETURN_STACK: (26.0, 2.6, "L"),
    HeaterKind.PROPANE: (30.0, 2.2, "kg"),
    HeaterKind.PELLET_CANDLE: (9.0, 0.9, "kg"),
}


@dataclass(frozen=True, slots=True)
class HeaterSet:
    set_id: str
    kind: HeaterKind
    count: int
    area_ha: float
    kw_each: float | None = None
    fuel_per_h_each: float | None = None
    burn_limit: timedelta | None = None

    def __post_init__(self) -> None:
        if self.count <= 0 or self.area_ha <= 0:
            raise ValueError("heater count and area must be positive")

    @property
    def kw(self) -> float:
        each = self.kw_each if self.kw_each is not None else _DEFAULTS[self.kind][0]
        return each * self.count

    @property
    def fuel_per_h(self) -> float:
        each = self.fuel_per_h_each if self.fuel_per_h_each is not None else _DEFAULTS[self.kind][1]
        return each * self.count

    @property
    def fuel_unit(self) -> str:
        return _DEFAULTS[self.kind][2]

    @property
    def density_per_ha(self) -> float:
        return self.count / self.area_ha

    @property
    def watts_per_m2(self) -> float:
        return self.kw * 1000.0 / (self.area_ha * 10_000.0)

    def expected_rise_c(self, inversion_c: float | None) -> float:
        """Canopy lift from heat output, capped by how much of it the inversion keeps near the trees.

        A strong inversion is a low lid, so heat stays put; with no inversion
        most of it rises away. The 0.012 C per W/m2 slope matches the usual
        rule of thumb that 40 return stacks a hectare buy one to two degrees.
        """
        raw = 0.012 * self.watts_per_m2
        lid = 0.5 + 0.6 * max(inversion_c or 0.0, 0.0)
        return min(raw, lid)


@dataclass(frozen=True, slots=True)
class HeaterRules:
    light_margin_c: float = 0.5
    out_margin_c: float = 1.5
    min_density_per_ha: float = 25.0


def decide(heaters: HeaterSet, cond: Conditions, lit_since: datetime | None, rules: HeaterRules | None = None):
    rules = rules or HeaterRules()
    rise = heaters.expected_rise_c(cond.inversion_c)
    warnings = []
    if heaters.density_per_ha < rules.min_density_per_ha:
        warnings.append(f"only {heaters.density_per_ha:.0f} heaters/ha; expect little lift on their own")
    if lit_since is None:
        if cond.margin_c <= rules.light_margin_c:
            return Decision(Verdict.START, (f"canopy {cond.margin_c:.1f}C from critical",), rise, tuple(warnings))
        return Decision(Verdict.STAY_OFF, (), warnings=tuple(warnings))
    burned = ran_for(cond, lit_since)
    if heaters.burn_limit is not None and burned >= heaters.burn_limit:
        warnings.append("fuel load spent; refill before relighting")
        return Decision(Verdict.STOP, ("burn time exhausted",), warnings=tuple(warnings))
    if cond.margin_c >= rules.out_margin_c and (cond.sunrise is None or cond.past_sunrise()):
        return Decision(Verdict.STOP, ("canopy safely above critical",))
    return Decision(Verdict.KEEP_RUNNING, ("still within reach of critical",), rise, tuple(warnings))


def fuel_needed(heaters: HeaterSet, start: datetime, end: datetime) -> float:
    if end <= start:
        raise ValueError("end must follow start")
    return heaters.fuel_per_h * (end - start).total_seconds() / 3600.0
