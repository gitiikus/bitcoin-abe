from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from budline import psychro
from budline.equipment.base import Conditions, Decision, Verdict, ran_for

LATENT_FUSION_J_PER_KG = 334_000.0
CLEAR_SKY_NET_LW_W_M2 = 60.0
ICE_DENSITY = 917.0


@dataclass(frozen=True, slots=True)
class SprinklerZone:
    zone_id: str
    area_ha: float
    rate_mm_h: float
    rotation_s: float = 60.0
    under_tree: bool = False
    rules: SprinklerRules | None = None

    def __post_init__(self) -> None:
        if self.area_ha <= 0 or self.rate_mm_h <= 0:
            raise ValueError("zone area and rate must be positive")
        if self.rotation_s <= 0:
            raise ValueError("rotation must be positive")

    @property
    def flow_m3_h(self) -> float:
        return self.rate_mm_h / 1000.0 * self.area_ha * 10_000.0

    @property
    def flow_l_s(self) -> float:
        return self.flow_m3_h * 1000.0 / 3600.0


@dataclass(frozen=True, slots=True)
class WaterSource:
    source_id: str
    pump_m3_h: float
    stored_m3: float = math.inf
    recharge_m3_h: float = 0.0

    def hours_available(self, demand_m3_h: float) -> float:
        if demand_m3_h <= 0:
            return math.inf
        if demand_m3_h > self.pump_m3_h:
            return 0.0
        net = demand_m3_h - self.recharge_m3_h
        if net <= 0 or math.isinf(self.stored_m3):
            return math.inf
        return self.stored_m3 / net


@dataclass(frozen=True, slots=True)
class SprinklerRules:
    start_margin_c: float = 1.0
    min_after_sunrise: timedelta = timedelta(minutes=45)
    stop_wet_bulb_margin_c: float = 0.5
    max_rotation_s: float = 60.0
    ice_load_warn_mm: float = 25.0


def convective_coefficient(wind_mps: float) -> float:
    """W/m2/K for small wet surfaces in light wind. Good enough for budgeting."""
    return 5.7 + 3.8 * max(wind_mps, 0.0)


def required_rate_mm_h(
    min_air_c: float,
    wind_mps: float,
    dew_point_c: float | None = None,
    efficiency: float = 0.6,
    pressure_kpa: float = psychro.SEA_LEVEL_KPA,
) -> float:
    """Application rate that keeps the ice-water film at 0C through the coldest hour.

    Heat lost by convection to the air plus clear-sky longwave has to be paid
    by water freezing. Dry air adds evaporative loss, so we work from the wet
    bulb when a dew point is known. efficiency covers spray that misses tissue
    or drains off before freezing.
    """
    if not 0 < efficiency <= 1:
        raise ValueError("efficiency must be in (0, 1]")
    ref = min_air_c
    if dew_point_c is not None:
        ref = psychro.wet_bulb(min_air_c, min(dew_point_c, min_air_c), pressure_kpa)
    if ref >= 0:
        return 0.0
    loss = convective_coefficient(wind_mps) * (0.0 - ref) + CLEAR_SKY_NET_LW_W_M2
    kg_m2_s = loss / (LATENT_FUSION_J_PER_KG * efficiency)
    return kg_m2_s * 3600.0


def start_air_temp(
    critical_c: float,
    dew_point_c: float,
    margin_c: float = 1.0,
    pressure_kpa: float = psychro.SEA_LEVEL_KPA,
) -> float:
    """Air temperature at which sprinklers must already be running.

    Turning water on in dry air first drops the canopy toward the wet bulb, so
    the trigger is the air temp whose wet bulb sits margin above critical.
    """
    return psychro.air_temp_for_wet_bulb(critical_c + margin_c, dew_point_c, pressure_kpa)


def ice_accumulation_mm(rate_mm_h: float, hours: float, retained: float = 0.5) -> float:
    water_mm = rate_mm_h * hours * retained
    return water_mm * 1000.0 / ICE_DENSITY


def _wet_bulb(cond: Conditions) -> float | None:
    if cond.wet_bulb_c is not None:
        return cond.wet_bulb_c
    if cond.dew_point_c is None:
        return None
    return psychro.wet_bulb(cond.canopy_temp_c, min(cond.dew_point_c, cond.canopy_temp_c), cond.pressure_kpa)


def _decide_off(cond: Conditions, rules: SprinklerRules) -> tuple[Verdict, str]:
    if cond.dew_point_c is None:
        if cond.margin_c <= rules.start_margin_c + 1.5:
            return Verdict.START, "no dew point, starting on a wide air temp margin"
        return Verdict.STAY_OFF, "no dew point reading"
    trigger = start_air_temp(cond.critical_temp_c, cond.dew_point_c, rules.start_margin_c, cond.pressure_kpa)
    if cond.canopy_temp_c <= trigger:
        return Verdict.START, f"air {cond.canopy_temp_c:.1f}C at or below start temp {trigger:.1f}C"
    return Verdict.STAY_OFF, f"start temp is {trigger:.1f}C"


def _decide_on(cond: Conditions, rules: SprinklerRules) -> tuple[Verdict, str]:
    if not cond.past_sunrise(rules.min_after_sunrise):
        return Verdict.KEEP_RUNNING, "never stop before the sun is on the block"
    wet_bulb = _wet_bulb(cond)
    if wet_bulb is None:
        return Verdict.KEEP_RUNNING, "no wet bulb, hold until ice is visibly sliding"
    if wet_bulb >= cond.critical_temp_c + rules.stop_wet_bulb_margin_c and cond.canopy_temp_c > 0.0:
        return Verdict.STOP, f"wet bulb {wet_bulb:.1f}C clear of critical"
    return Verdict.KEEP_RUNNING, f"wet bulb {wet_bulb:.1f}C still too close"


def decide(
    zone: SprinklerZone,
    cond: Conditions,
    running_since: datetime | None,
    rules: SprinklerRules | None = None,
) -> Decision:
    rules = rules or zone.rules or SprinklerRules()
    warnings: list[str] = []
    if zone.rotation_s > rules.max_rotation_s:
        warnings.append(f"rotation {zone.rotation_s:.0f}s too slow; tissue drops between passes")
    if running_since is None:
        verdict, why = _decide_off(cond, rules)
    else:
        ice = ice_accumulation_mm(zone.rate_mm_h, ran_for(cond, running_since).total_seconds() / 3600.0)
        if ice > rules.ice_load_warn_mm:
            warnings.append(f"about {ice:.0f}mm of ice; check limbs and trellis")
        verdict, why = _decide_on(cond, rules)
    return Decision(verdict, (why,), warnings=tuple(warnings))


@dataclass(frozen=True, slots=True)
class SourcePlan:
    source_id: str
    zones: tuple[str, ...]
    demand_m3_h: float
    hours_available: float


@dataclass(frozen=True, slots=True)
class WaterPlan:
    hours_needed: float
    sources: tuple[SourcePlan, ...]
    shortfall_zones: tuple[str, ...]
    unsourced_zones: tuple[str, ...] = ()

    @property
    def zones(self) -> tuple[str, ...]:
        return tuple(z for sp in self.sources for z in sp.zones)

    @property
    def demand_m3_h(self) -> float:
        return sum(sp.demand_m3_h for sp in self.sources)

    @property
    def feasible(self) -> bool:
        return not self.shortfall_zones and not self.unsourced_zones

    def source(self, source_id: str) -> SourcePlan | None:
        return next((sp for sp in self.sources if sp.source_id == source_id), None)


def _fill(zones: list[SprinklerZone], source: WaterSource, hours: float) -> tuple[SourcePlan, list[str]]:
    chosen: list[str] = []
    short: list[str] = []
    demand = 0.0
    for z in zones:
        trial = demand + z.flow_m3_h
        if source.hours_available(trial) >= hours:
            chosen.append(z.zone_id)
            demand = trial
        else:
            short.append(z.zone_id)
    return SourcePlan(source.source_id, tuple(chosen), demand, source.hours_available(demand)), short


def plan_water(
    zones: list[SprinklerZone],
    sources: WaterSource | list[WaterSource],
    start: datetime,
    stop: datetime,
    priority: list[str] | None = None,
    supply_of: dict[str, str] | None = None,
) -> WaterPlan:
    """Fit zones onto their pumps for the whole night, highest priority first.

    With one source and no mapping every zone draws from it. With several,
    supply_of says which pump feeds which zone; a zone with no mapping
    cannot be planned and is reported separately so nobody assumes it is wet.
    """
    if stop <= start:
        raise ValueError("stop must follow start")
    hours = (stop - start).total_seconds() / 3600.0
    pool = [sources] if isinstance(sources, WaterSource) else list(sources)
    by_id = {s.source_id: s for s in pool}
    mapping = dict(supply_of or {})
    if len(pool) == 1 and not mapping:
        mapping = {z.zone_id: pool[0].source_id for z in zones}

    order = {zid: i for i, zid in enumerate(priority or [])}
    ranked = sorted(zones, key=lambda z: (order.get(z.zone_id, len(order)), z.zone_id))
    grouped: dict[str, list[SprinklerZone]] = {sid: [] for sid in by_id}
    unsourced: list[str] = []
    for z in ranked:
        sid = mapping.get(z.zone_id)
        if sid in grouped:
            grouped[sid].append(z)
        else:
            unsourced.append(z.zone_id)

    plans: list[SourcePlan] = []
    short: list[str] = []
    for sid, members in grouped.items():
        plan, missed = _fill(members, by_id[sid], hours)
        plans.append(plan)
        short.extend(missed)
    short.sort(key=lambda zid: (order.get(zid, len(order)), zid))
    return WaterPlan(hours, tuple(plans), tuple(short), tuple(unsourced))
