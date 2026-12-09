from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db.models import BlockRow, EquipmentRow, EquipmentRunRow
from budline.equipment import codec
from budline.equipment.base import PowerSource
from budline.equipment.heater import HeaterSet
from budline.equipment.sprinkler import SprinklerZone
from budline.equipment.wind_machine import WindMachine


@dataclass(frozen=True, slots=True)
class Prices:
    diesel_per_l: float = 0.0
    propane_per_kg: float = 0.0
    kwh: float = 0.0
    water_per_m3: float = 0.0

    @classmethod
    def from_settings(cls, settings) -> Prices:
        p = settings.prices
        return cls(p.diesel_per_l, p.propane_per_kg, p.kwh, p.water_per_m3)


@dataclass
class Usage:
    block: str
    equipment: str
    kind: str
    runs: int = 0
    hours: float = 0.0
    fuel: float = 0.0
    fuel_unit: str = ""
    kwh: float = 0.0
    water_m3: float = 0.0
    still_running: bool = False

    def cost(self, prices: Prices) -> float:
        fuel_price = prices.propane_per_kg if self.fuel_unit == "kg" else prices.diesel_per_l
        return self.fuel * fuel_price + self.kwh * prices.kwh + self.water_m3 * prices.water_per_m3

    def as_dict(self, prices: Prices, currency: str) -> dict:
        return {
            "block": self.block,
            "equipment": self.equipment,
            "kind": self.kind,
            "runs": self.runs,
            "hours": round(self.hours, 2),
            "fuel": round(self.fuel, 1),
            "fuel_unit": self.fuel_unit,
            "kwh": round(self.kwh, 1),
            "water_m3": round(self.water_m3, 1),
            "cost": round(self.cost(prices), 2),
            "currency": currency,
            "still_running": self.still_running,
        }


def clipped_hours(started: datetime, stopped: datetime | None, start: datetime, end: datetime, now: datetime) -> float:
    """Hours of a run that fall inside [start, end). Open runs count up to now."""
    s = max(started, start)
    e = min(stopped or now, end)
    return max(0.0, (e - s).total_seconds() / 3600.0)


def _apply(u: Usage, item, hours: float) -> None:
    if isinstance(item, WindMachine):
        if item.power is PowerSource.ELECTRIC:
            u.kwh += hours * item.electric_kw
        else:
            u.fuel += hours * item.fuel_l_per_h
            u.fuel_unit = "L"
    elif isinstance(item, SprinklerZone):
        u.water_m3 += hours * item.flow_m3_h
    elif isinstance(item, HeaterSet):
        u.fuel += hours * item.fuel_per_h
        u.fuel_unit = item.fuel_unit


def equipment_use(session: Session, farm_id: int, start: datetime, end: datetime, now: datetime) -> list[Usage]:
    rows = session.execute(
        select(BlockRow.code, EquipmentRow, EquipmentRunRow)
        .join(EquipmentRow, EquipmentRow.block_id == BlockRow.id)
        .join(EquipmentRunRow, EquipmentRunRow.equipment_id == EquipmentRow.id)
        .where(
            BlockRow.farm_id == farm_id,
            EquipmentRunRow.started_at < end,
            (EquipmentRunRow.stopped_at.is_(None)) | (EquipmentRunRow.stopped_at > start),
        )
        .order_by(BlockRow.code, EquipmentRow.code, EquipmentRunRow.started_at)
    ).all()
    usage: dict[tuple[str, str], Usage] = {}
    for block, eq, run in rows:
        item = codec.from_spec(eq.kind, eq.code, eq.spec)
        u = usage.setdefault((block, eq.code), Usage(block, eq.code, eq.kind))
        hours = clipped_hours(run.started_at, run.stopped_at, start, end, now)
        u.runs += 1
        u.hours += hours
        u.still_running |= run.stopped_at is None
        _apply(u, item, hours)
    return list(usage.values())
