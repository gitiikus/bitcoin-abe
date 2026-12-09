from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline import audit
from budline.alerts.lifecycle import AlertKind, Signal
from budline.db.models import BlockRow, EquipmentRow, SupplyEventRow, SupplyRow
from budline.engine import RiskLevel
from budline.reports.equipment_use import equipment_use


class EventKind(StrEnum):
    COUNT = "count"
    DELIVERY = "delivery"
    DRAW = "draw"


@dataclass(frozen=True, slots=True)
class Level:
    code: str
    kind: str
    unit: str
    capacity: float
    on_hand: float
    since_count: float
    counted_at: datetime | None
    low_mark: float

    @property
    def pct(self) -> float:
        return 100.0 * self.on_hand / self.capacity if self.capacity else 0.0

    @property
    def low(self) -> bool:
        return self.on_hand <= self.low_mark


def supply(session: Session, farm_id: int, code: str) -> SupplyRow:
    row = session.scalar(select(SupplyRow).where(SupplyRow.farm_id == farm_id, SupplyRow.code == code))
    if row is None:
        raise LookupError(f"no supply {code!r}")
    return row


def log_event(session: Session, row: SupplyRow, kind: EventKind, amount: float, at: datetime, by: str,
              note: str | None = None) -> SupplyEventRow:
    if amount < 0:
        raise ValueError("amounts are positive; the kind says which way they go")
    if kind is EventKind.COUNT and amount > row.capacity * 1.05:
        raise ValueError(f"{row.code} holds {row.capacity:g} {row.unit}; a count of {amount:g} cannot be right")
    ev = SupplyEventRow(supply_id=row.id, at=at, kind=kind.value, amount=amount, note=note, by=by)
    session.add(ev)
    session.flush()
    audit.record(session, at, by, f"supply.{kind.value}", f"supply:{row.code}", row.farm_id, amount=amount)
    return ev


def _equipment_draw(session: Session, row: SupplyRow, start: datetime, end: datetime) -> float:
    """What the equipment fed by this supply used since the last count, from run hours."""
    fed = set(
        session.scalars(
            select(EquipmentRow.code)
            .join(BlockRow, BlockRow.id == EquipmentRow.block_id)
            .where(BlockRow.farm_id == row.farm_id, EquipmentRow.supply == row.code)
        )
    )
    if not fed:
        return 0.0
    total = 0.0
    for u in equipment_use(session, row.farm_id, start, end, end):
        if u.equipment not in fed:
            continue
        total += u.water_m3 if row.kind == "water" else u.fuel
    return total


def level(session: Session, row: SupplyRow, now: datetime) -> Level:
    """Last count, plus deliveries, minus logged draws and the equipment's estimated use since then."""
    last_count = session.scalar(
        select(SupplyEventRow)
        .where(SupplyEventRow.supply_id == row.id, SupplyEventRow.kind == EventKind.COUNT.value)
        .order_by(SupplyEventRow.at.desc())
        .limit(1)
    )
    start = last_count.at if last_count else now - timedelta(days=365)
    on_hand = last_count.amount if last_count else row.capacity
    since = session.scalars(
        select(SupplyEventRow).where(
            SupplyEventRow.supply_id == row.id,
            SupplyEventRow.at > start,
            SupplyEventRow.at <= now,
            SupplyEventRow.kind != EventKind.COUNT.value,
        )
    )
    moved = 0.0
    for ev in since:
        moved += ev.amount if ev.kind == EventKind.DELIVERY.value else -ev.amount
    used = _equipment_draw(session, row, start, now)
    on_hand = max(0.0, min(row.capacity, on_hand + moved - used))
    return Level(row.code, row.kind, row.unit, row.capacity, on_hand, moved - used,
                 last_count.at if last_count else None, row.low_mark)


def levels(session: Session, farm_id: int, now: datetime) -> list[Level]:
    rows = session.scalars(select(SupplyRow).where(SupplyRow.farm_id == farm_id).order_by(SupplyRow.code))
    return [level(session, r, now) for r in rows]


def supply_signals(session: Session, farm_id: int, now: datetime) -> list[Signal]:
    out = []
    for lv in levels(session, farm_id, now):
        if not lv.low:
            continue
        lvl = RiskLevel.CRITICAL if lv.on_hand <= lv.low_mark / 2 else RiskLevel.WARNING
        facts = {"supply": lv.code, "on_hand": round(lv.on_hand, 1), "unit": lv.unit, "pct": round(lv.pct)}
        out.append(Signal(f"supply:{lv.code}", AlertKind.SUPPLY, lvl,
                          f"{lv.code} down to {lv.on_hand:.0f} {lv.unit} ({lv.pct:.0f}%)", facts=facts))
    return out
