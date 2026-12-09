from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from budline.engine.canopy import CanopyEstimate, estimate_canopy
from budline.engine.model import Block, StageState
from budline.engine.risk import RiskBands, RiskCall, RiskLevel, classify_risk, minutes_below
from budline.equipment import codec, heater, sprinkler, wind_machine
from budline.equipment import rules as rules_mod
from budline.equipment.base import Conditions, Decision, Verdict
from budline.equipment.heater import HeaterRules
from budline.equipment.sprinkler import SprinklerRules
from budline.equipment.wind_machine import WindRules
from budline.forecast import Projection
from budline.phenology import DEFAULT_TABLES, StageThreshold, TableRegistry
from budline.stations.series import Series
from budline.units import station_pressure_kpa


@dataclass(frozen=True)
class EquipmentRules:
    """Rule overrides per equipment kind; None keeps each module's defaults. Used for what-if replays."""

    wind: WindRules | None = None
    sprinkler: SprinklerRules | None = None
    heater: HeaterRules | None = None


@dataclass(frozen=True)
class EvaluationContext:
    now: datetime
    sunrise: datetime | None = None
    running: Mapping[str, datetime] = field(default_factory=dict)
    registry: TableRegistry = DEFAULT_TABLES
    bands: RiskBands = field(default_factory=RiskBands)
    stale_after: timedelta = timedelta(minutes=20)
    damage_lookback: timedelta = timedelta(hours=6)
    sensor_heights: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    elevations: Mapping[str, float] = field(default_factory=dict)
    rules: EquipmentRules = field(default_factory=EquipmentRules)

    @classmethod
    def from_settings(cls, settings, now: datetime, **kw) -> EvaluationContext:
        return cls(now=now, stale_after=timedelta(minutes=settings.stale_station_minutes), **kw)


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

    def to_payload(self, stage: StageState | None = None) -> dict:
        """Plain JSON-able view, stored with each assessment and served by the API."""
        out = {
            "t10_c": self.threshold.t10_c,
            "t90_c": self.threshold.t90_c,
            "kill_fraction": self.kill_fraction_now,
            "reasons": list(self.risk.reasons),
            "minutes_below_t10": self.risk.minutes_below_t10,
            "stations_used": list(self.canopy.stations_used),
            "stale": list(self.canopy.stale),
            "inversion_c": self.canopy.inversion_c,
            "wind_mps": self.canopy.wind_mps,
            "dew_point_c": self.canopy.dew_point_c,
            "decisions": {
                k: {
                    "verdict": d.verdict.value,
                    "reasons": list(d.reasons),
                    "warnings": list(d.warnings),
                    "rules": dict(d.rules),
                }
                for k, d in self.decisions.items()
            },
            "notes": list(self.notes),
        }
        if stage is not None:
            out.update(stage=stage.stage, stage_progress=stage.progress, stage_source=stage.source)
        return out

    def with_verdict(self, verdict: Verdict) -> list[str]:
        return [k for k, d in self.decisions.items() if d.verdict is verdict]

    def to_start(self) -> list[str]:
        return self.with_verdict(Verdict.START)


def _longest_cold_run(block: Block, stations: Mapping[str, Series], canopy: CanopyEstimate, t10: float, ctx):
    since = ctx.now - ctx.damage_lookback
    runs = [
        minutes_below(stations[link.station_id], t10, link.offset_c + block.cold_offset_c, since)
        for link in block.stations
        if link.station_id in canopy.stations_used
    ]
    return max(runs, default=0)


DECIDERS = {
    codec.WIND: wind_machine.decide,
    codec.SPRINKLER: sprinkler.decide,
    codec.HEATER: heater.decide,
}


def _equipment_decisions(
    block: Block, cond: Conditions, running: Mapping[str, datetime], what_if: EquipmentRules
) -> dict[str, Decision]:
    """Each machine decides under its own tuned rules, or the defaults; the payload records which.

    A what-if override on the context (replays) beats both, so a replay can
    ask how a whole kind of machine would have behaved under other rules.
    """
    overrides = {codec.WIND: what_if.wind, codec.SPRINKLER: what_if.sprinkler, codec.HEATER: what_if.heater}
    out: dict[str, Decision] = {}
    for item in (*block.wind_machines, *block.sprinkler_zones, *block.heaters):
        kind, code = codec.kind_of(item), codec.code_of(item)
        effective = overrides[kind] or item.rules or rules_mod.BY_KIND[kind]()
        decision = DECIDERS[kind](item, cond, running.get(code), effective)
        out[code] = replace(decision, rules=rules_mod.to_dict(effective))
    return out


def evaluate_block(
    block: Block,
    stage: StageState,
    stations: Mapping[str, Series],
    ctx: EvaluationContext,
    projection: Projection | None = None,
) -> Assessment:
    threshold = block.threshold(ctx.registry, stage)
    night = ctx.sunrise is None or ctx.now < ctx.sunrise
    canopy = estimate_canopy(block, stations, ctx.now, ctx.stale_after, ctx.sensor_heights, ctx.elevations, night)
    notes: list[str] = []
    if canopy.stale:
        notes.append(f"stale or missing stations: {', '.join(canopy.stale)}")
    if canopy.virtual:
        notes.append("no linked station is reporting; canopy borrowed from other stations, adjusted for height")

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
        pressure_kpa=station_pressure_kpa(block.elevation_m),
    )
    out.decisions = _equipment_decisions(block, cond, ctx.running, ctx.rules)
    return out
