from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from budline.config.farm_file.loader import Farm


class Severity(StrEnum):
    NOTE = "note"
    WARN = "warn"


@dataclass(frozen=True, slots=True)
class Finding:
    severity: Severity
    where: str
    message: str

    def __str__(self) -> str:
        return f"{self.severity.value:4}  {self.where}: {self.message}"


MAX_SENSIBLE_OFFSET_C = 3.0
MIN_HEATERS_PER_HA = 25.0
WIND_MACHINE_HA = 4.0

Check = Callable[[Farm], list[Finding]]
CHECKS: list[Check] = []


def check(fn: Check) -> Check:
    CHECKS.append(fn)
    return fn


@check
def blocks_without_stations(farm: Farm) -> list[Finding]:
    return [
        Finding(Severity.WARN, f"blocks.{code}", "no stations linked; it will only ever get borrowed readings")
        for code, b in farm.blocks.items()
        if not b.stations
    ]


@check
def unused_stations(farm: Farm) -> list[Finding]:
    linked = {link.station_id for b in farm.blocks.values() for link in b.stations}
    return [
        Finding(Severity.NOTE, f"stations.{code}", "not linked to any block")
        for code in farm.stations
        if code not in linked
    ]


@check
def odd_offsets(farm: Farm) -> list[Finding]:
    out = []
    for code, b in farm.blocks.items():
        if abs(b.cold_offset_c) > MAX_SENSIBLE_OFFSET_C:
            out.append(Finding(Severity.WARN, f"blocks.{code}.cold_offset_c",
                               f"{b.cold_offset_c:+.1f}C is a lot; check it against a temporary logger"))
        for link in b.stations:
            if abs(link.offset_c) > MAX_SENSIBLE_OFFSET_C:
                out.append(Finding(Severity.WARN, f"blocks.{code}.stations.{link.station_id}",
                                   f"link offset {link.offset_c:+.1f}C is a lot"))
    return out


@check
def thin_heating(farm: Farm) -> list[Finding]:
    return [
        Finding(Severity.WARN, f"blocks.{code}.heaters.{h.set_id}",
                f"{h.density_per_ha:.0f} heaters/ha will not lift a block on their own")
        for code, b in farm.blocks.items()
        for h in b.heaters
        if h.density_per_ha < MIN_HEATERS_PER_HA
    ]


@check
def wind_coverage(farm: Farm) -> list[Finding]:
    out = []
    for code, b in farm.blocks.items():
        if not b.wind_machines:
            continue
        covered = sum(m.coverage_ha for m in b.wind_machines)
        if covered < b.area_ha * 0.8:
            out.append(Finding(Severity.NOTE, f"blocks.{code}.wind_machines",
                               f"machines cover about {covered:.1f} of {b.area_ha:.1f} ha"))
    return out


@check
def unsupplied_zones(farm: Farm) -> list[Finding]:
    if len(farm.water) <= 1:
        return []
    return [
        Finding(Severity.WARN, f"blocks.{code}.sprinkler_zones.{z.zone_id}",
                "several water sources and no source named; water planning will skip it")
        for code, b in farm.blocks.items()
        for z in b.sprinkler_zones
        if z.zone_id not in farm.supply_of
    ]


@check
def auto_without_controllers(farm: Farm) -> list[Finding]:
    if not farm.auto_control:
        return []
    return [
        Finding(Severity.WARN, f"blocks.{code}.{m.machine_id}",
                "auto_control is on but this machine has no controller_id, so it stays manual")
        for code, b in farm.blocks.items()
        for m in (*b.wind_machines,)
        if m.machine_id not in farm.controllers
    ]


@check
def repeated_names(farm: Farm) -> list[Finding]:
    """Crews pick blocks by name on the dashboard; two with the same name is how the wrong one gets watered."""
    seen: dict[str, str] = {}
    out = []
    for code, b in farm.blocks.items():
        key = b.name.strip().lower()
        if key in seen:
            out.append(Finding(Severity.WARN, f"blocks.{code}.name", f"same name as block {seen[key]}"))
        else:
            seen[key] = code
    return out


@check
def stations_far_from_blocks(farm: Farm) -> list[Finding]:
    out = []
    for code, b in farm.blocks.items():
        for link in b.stations:
            st = farm.stations.get(link.station_id)
            if st is None:
                continue
            gap = abs(st.elevation_m - b.elevation_m) if b.elevation_m else 0.0
            if gap > 60:
                out.append(Finding(Severity.NOTE, f"blocks.{code}.stations.{link.station_id}",
                                   f"station sits {gap:.0f} m from the block's elevation; consider a link offset"))
    return out


@check
def risky_rules(farm: Farm) -> list[Finding]:
    """Tuned rules that would stop protection too early or start it too late to matter."""
    out = []
    for code, b in farm.blocks.items():
        for m in b.wind_machines:
            r = m.rules
            if r is None:
                continue
            where = f"blocks.{code}.{m.machine_id}.rules"
            if r.start_margin_c > 3.0:
                note = f"start margin {r.start_margin_c:g}C burns fuel on safe nights"
                out.append(Finding(Severity.WARN, where, note))
            if r.stop_margin_c < r.start_margin_c:
                out.append(Finding(Severity.WARN, where, "stops below its own start margin, it will cycle on and off"))
            if r.lockout_wind_mps <= r.max_wind_mps:
                out.append(Finding(Severity.WARN, where, "blade lockout at or under the mixing wind limit"))
        for z in b.sprinkler_zones:
            r = z.rules
            if r is None:
                continue
            where = f"blocks.{code}.{z.zone_id}.rules"
            if r.stop_wet_bulb_margin_c < 0:
                out.append(Finding(Severity.WARN, where, "stops with the wet bulb still under critical; ice will "
                                                         "pull heat out of the buds as it melts"))
            if r.min_after_sunrise.total_seconds() < 15 * 60:
                out.append(Finding(Severity.WARN, where, "may stop within 15 minutes of sunrise"))
        for h in b.heaters:
            r = h.rules
            if r is not None and r.out_margin_c < r.light_margin_c:
                out.append(Finding(Severity.WARN, f"blocks.{code}.{h.set_id}.rules",
                                   "put out below the lighting margin, heaters will flicker on and off"))
    return out


def review(farm: Farm) -> list[Finding]:
    found = [f for c in CHECKS for f in c(farm)]
    return sorted(found, key=lambda f: (f.severity != Severity.WARN, f.where))
