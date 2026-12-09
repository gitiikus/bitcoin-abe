from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from budline.engine.model import Block, StageState
from budline.engine.risk import RiskBands, RiskCall, RiskLevel, classify_risk, minutes_below
from budline.equipment import heater, sprinkler, wind_machine
from budline.equipment.base import Conditions, Decision, Verdict
from budline.forecast import Projection
from budline.inversion import profile_from_reading
from budline.phenology import DEFAULT_TABLES, StageThreshold, TableRegistry
from budline.stations.series import Series

STALE_AFTER = timedelta(minutes=20)


@dataclass(frozen=True, slots=True)
class CanopyEstimate:
    temp_c: float | None
    dew_point_c: float | None
    inversion_c: float | None
    wind_mps: float | None
    stations_used: tuple[str, ...]
    stale: tuple[str, ...]


@dataclass
class Assessment:
    block_id: str
    at: datetime
    threshold: StageThreshold
    canopy: CanopyEstimate
    risk: RiskCall
    kill_fraction_now: float | None
    projected_min_c: float | None
    decisions: dict[str, Decision] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def level(self) -> RiskLevel:
        return self.risk.level

    def with_verdict(self, verdict: Verdict) -> list[str]:
        return [k for k, d in self.decisions.items() if d.verdict is verdict]

    def to_start(self) -> list[str]:
        return self.with_verdict(Verdict.START)

    def to_stop(self) -> list[str]:
        return self.with_verdict(Verdict.STOP)


def estimate_canopy(block: Block, stations: Mapping[str, Series], now: datetime) -> CanopyEstimate:
    temps: list[tuple[float, float]] = []
    dews: list[tuple[float, float]] = []
    inversions: list[float] = []
    winds: list[float] = []
    used: list[str] = []
    stale: list[str] = []
    for link in block.stations:
        series = stations.get(link.station_id)
        latest = series.latest("air_temp_c") if series else None
        if latest is None or now - latest.observed_at > STALE_AFTER:
            stale.append(link.station_id)
            continue
        used.append(link.station_id)
        temps.append((latest.air_temp_c + link.offset_c, link.weight))
        dp = latest.resolved_dew_point()
        if dp is not None:
            dews.append((dp, link.weight))
        prof = profile_from_reading(latest)
        if prof is not None:
            inversions.append(prof.strength())
        if latest.wind_speed_mps is not None:
            winds.append(latest.wind_speed_mps)

    def wmean(pairs: list[tuple[float, float]]) -> float | None:
        if not pairs:
            return None
        total = sum(w for _, w in pairs)
        return sum(v * w for v, w in pairs) / total

    temp = wmean(temps)
    if temp is not None:
        temp += block.cold_offset_c
    return CanopyEstimate(
        temp,
        wmean(dews),
        max(inversions) if inversions else None,
        max(winds) if winds else None,
        tuple(used),
        tuple(stale),
    )


def evaluate_block(
    block: Block,
    stage: StageState,
    stations: Mapping[str, Series],
    now: datetime,
    projection: Projection | None = None,
    running: Mapping[str, datetime] | None = None,
    sunrise: datetime | None = None,
    registry: TableRegistry = DEFAULT_TABLES,
    bands: RiskBands | None = None,
) -> Assessment:
    running = running or {}
    threshold = block.threshold(registry, stage)
    canopy = estimate_canopy(block, stations, now)
    notes: list[str] = []
    if canopy.stale:
        notes.append(f"stale or missing stations: {', '.join(canopy.stale)}")

    below = 0
    for link in block.stations:
        if link.station_id in canopy.stations_used:
            offset = link.offset_c + block.cold_offset_c
            run = minutes_below(stations[link.station_id], threshold.t10_c, offset, now - timedelta(hours=6))
            below = max(below, run)

    projected = projection.pessimistic_c + block.cold_offset_c if projection else None
    risk = classify_risk(threshold, canopy.temp_c, projected, below, bands)
    kill = threshold.kill_fraction(canopy.temp_c) if canopy.temp_c is not None else None

    out = Assessment(block.block_id, now, threshold, canopy, risk, kill, projected, notes=notes)
    if canopy.temp_c is None:
        out.notes.append("no canopy temperature; equipment left to the operator")
        return out

    cond = Conditions(
        at=now,
        canopy_temp_c=canopy.temp_c,
        critical_temp_c=threshold.t10_c,
        inversion_c=canopy.inversion_c,
        wind_mps=canopy.wind_mps,
        sunrise=sunrise,
        dew_point_c=canopy.dew_point_c,
    )
    for machine in block.wind_machines:
        out.decisions[machine.machine_id] = wind_machine.decide(machine, cond, running.get(machine.machine_id))
    for zone in block.sprinkler_zones:
        out.decisions[zone.zone_id] = sprinkler.decide(zone, cond, running.get(zone.zone_id))
    for hs in block.heaters:
        out.decisions[hs.set_id] = heater.decide(hs, cond, running.get(hs.set_id))
    return out
