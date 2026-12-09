from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline import inventory
from budline.db.models import BlockRow, EquipmentRow, FarmRow, SupplyRow
from budline.equipment import codec
from budline.equipment.rates import rates_of
from budline.evaluation import current_stage
from budline.phenology import DEFAULT_TABLES
from budline.snapshot import FarmSnapshot, block_projection, external_projection, primary_station_pk
from budline.solar import Night, frost_night

PLAN_MARGIN_C = 1.0


@dataclass
class BlockPlan:
    block: str
    stage: str
    t10_c: float
    projected_low_c: float | None
    at_risk: bool
    start_by: datetime | None
    hours: float
    equipment: list[str] = field(default_factory=list)


@dataclass
class SupplyCheck:
    supply: str
    unit: str
    on_hand: float
    needed: float

    @property
    def short_by(self) -> float:
        return max(0.0, self.needed - self.on_hand)


@dataclass
class NightPlan:
    farm: str
    night: Night
    blocks: list[BlockPlan]
    supplies: list[SupplyCheck]
    notes: list[str] = field(default_factory=list)

    @property
    def quiet(self) -> bool:
        return not any(b.at_risk for b in self.blocks)


def crossing_time(night: Night, sunset_temp: float, projected_low: float, trigger: float) -> datetime | None:
    """When a square-root cooling curve from sunset temp down to the projected dawn low passes trigger."""
    if projected_low > trigger:
        return None
    if sunset_temp <= trigger:
        return night.sunset
    frac = (sunset_temp - trigger) / (sunset_temp - projected_low)
    return night.sunset + timedelta(hours=night.hours * frac * frac)


def tonight(now: datetime, lat: float, lon: float, tz: ZoneInfo) -> Night:
    """The night to plan for: tonight until morning, then the coming one."""
    local = now.astimezone(tz)
    n = frost_night(local.date() - timedelta(days=1), lat, lon)
    return n if now < n.sunrise else frost_night(local.date(), lat, lon)


def plan_night(session: Session, farm_id: int, now: datetime, margin_c: float = PLAN_MARGIN_C) -> NightPlan:
    farm = session.get(FarmRow, farm_id)
    tz = ZoneInfo(farm.timezone)
    night = tonight(now, farm.lat, farm.lon, tz)
    snap = FarmSnapshot.load(session, farm_id, now)
    snap.night = night
    extra = external_projection(session, farm_id, night, now)
    plans: list[BlockPlan] = []
    notes: list[str] = []
    for code, block in sorted(snap.blocks.items()):
        pk = snap.block_pks[code]
        stage = current_stage(session, pk, block, DEFAULT_TABLES, now, tz, primary_station_pk(snap, block))
        t10 = block.threshold(DEFAULT_TABLES, stage).t10_c
        proj = block_projection(block, snap, extra)
        low = proj.pessimistic_c + block.cold_offset_c if proj is not None else None
        at_risk = low is not None and low <= t10 + margin_c
        start_by = None
        hours = 0.0
        if at_risk:
            latest = [snap.stations[s.station_id].latest("air_temp_c") for s in block.stations
                      if s.station_id in snap.stations]
            temps = [r.air_temp_c for r in latest if r is not None]
            sunset_temp = max(temps) if temps else t10 + 6.0
            start_by = crossing_time(night, sunset_temp, low, t10 + margin_c) or night.sunset
            hours = math.ceil(((night.sunrise + timedelta(hours=1)) - start_by).total_seconds() / 1800) / 2
        if low is None:
            notes.append(f"{code}: no projection, nothing to plan against")
        plans.append(BlockPlan(code, stage.stage, t10, low, at_risk, start_by, hours,
                               block.equipment_ids if at_risk else []))
    return NightPlan(farm.name, night, plans, _supplies(session, farm_id, plans, now), notes)


def _supplies(session: Session, farm_id: int, plans: list[BlockPlan], now: datetime) -> list[SupplyCheck]:
    hours = {p.block: p.hours for p in plans if p.at_risk}
    if not hours:
        return []
    eq_rows = session.execute(
        select(EquipmentRow, EquipmentRow.block_id).where(EquipmentRow.supply.is_not(None),
                                                          EquipmentRow.retired_at.is_(None))
    ).all()
    codes = dict(session.execute(select(BlockRow.id, BlockRow.code).where(BlockRow.farm_id == farm_id)).all())
    needed: dict[str, float] = {}
    for eq, block_id in eq_rows:
        block = codes.get(block_id)
        if block not in hours or eq.out_of_service:
            continue
        supply = session.scalar(select(SupplyRow).where(SupplyRow.farm_id == farm_id, SupplyRow.code == eq.supply))
        if supply is None:
            continue
        rate = rates_of(codec.from_spec(eq.kind, eq.code, eq.spec)).draw(supply.kind)
        needed[supply.code] = needed.get(supply.code, 0.0) + rate * hours[block]
    out = []
    for code, need in sorted(needed.items()):
        lv = inventory.level(session, inventory.supply(session, farm_id, code), now)
        out.append(SupplyCheck(code, lv.unit, lv.on_hand, round(need, 1)))
    return out
