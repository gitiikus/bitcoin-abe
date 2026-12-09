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


@dataclass(frozen=True)
class EvaluationContext:
    now: datetime
    sunrise: datetime | None = None
    running: Mapping[str, datetime] = field(default_factory=dict)
    registry: TableRegistry = DEFAULT_TABLES
    bands: RiskBands = field(default_factory=RiskBands)
    stale_after: timedelta = timedelta(minutes=20)
    damage_lookback: timedelta = timedelta(hours=6)

    @classmethod
    def from_settings(cls, settings, now: datetime, **kw) -> EvaluationContext:
        return cls(now=now, stale_after=timedelta(minutes=settings.stale_station_minutes), **kw)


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


def estimate_canopy(
    block: Block,
    stations: Mapping[str, Series],
    now: datetime,
    stale_after: timedelta = timedelta(minutes=20),
) -> CanopyEstimate:
    temps: list[tuple[float, float]] = []
    dews: list[tuple[float, float]] = []
    inversions: list[float] = []
    winds: list[float] = []
    used: list[str] = []
    stale: list[str] = []
    for link in block.stations:
        series = stations.get(link.station_id)
        latest = series.latest("air_temp_c") if series else None
        if latest is None or now - latest.observed_at > stale_after:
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


def _longest_cold_run(block: Block, stations: Mapping[str, Series], canopy: CanopyEstimate, t10: float, ctx):
    since = ctx.now - ctx.damage_lookback
    runs = [
        minutes_below(stations[link.station_id], t10, link.offset_c + block.cold_offset_c, since)
        for link in block.stations
        if link.station_id in canopy.stations_used
    ]
    return max(runs, default=0)


def _equipment_decisions(block: Block, cond: Conditions, running: Mapping[str, datetime]) -> dict[str, Decision]:
    out: dict[str, Decision] = {}
    for machine in block.wind_machines:
        out[machine.machine_id] = wind_machine.decide(machine, cond, running.get(machine.machine_id))
    for zone in block.sprinkler_zones:
        out[zone.zone_id] = sprinkler.decide(zone, cond, running.get(zone.zone_id))
    for hs in block.heaters:
        out[hs.set_id] = heater.decide(hs, cond, running.get(hs.set_id))
    return out


def evaluate_block(
    block: Block,
    stage: StageState,
    stations: Mapping[str, Series],
    ctx: EvaluationContext,
    projection: Projection | None = None,
) -> Assessment:
    threshold = block.threshold(ctx.registry, stage)
    canopy = estimate_canopy(block, stations, ctx.now, ctx.stale_after)
    notes: list[str] = []
    if canopy.stale:
        notes.append(f"stale or missing stations: {', '.join(canopy.stale)}")

    below = _longest_cold_run(block, stations, canopy, threshold.t10_c, ctx)
    projected = projection.pessimistic_c + block.cold_offset_c if projection else None
    risk = classify_risk(threshold, canopy.temp_c, projected, below, ctx.bands)
    kill = threshold.kill_fraction(canopy.temp_c) if canopy.temp_c is not None else None

    out = Assessment(block.block_id, ctx.now, threshold, canopy, risk, kill, projected, notes=notes)
    if canopy.temp_c is None:
        out.notes.append("no canopy temperature; equipment left to the operator")
        return out

    cond = Conditions(
        at=ctx.now,
        canopy_temp_c=canopy.temp_c,
        critical_temp_c=threshold.t10_c,
        inversion_c=canopy.inversion_c,
        wind_mps=canopy.wind_mps,
        sunrise=ctx.sunrise,
        dew_point_c=canopy.dew_point_c,
    )
    out.decisions = _equipment_decisions(block, cond, ctx.running)
    return out
