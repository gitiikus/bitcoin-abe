from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from budline import audit
from budline.alerts.lifecycle import AlertKind, Signal
from budline.alerts.messages import summary
from budline.db.models import BlockRow, EquipmentRow, EquipmentRunRow, TelemetryRow
from budline.engine import RiskLevel
from budline.operations import open_run

CONTROLLER_ACTOR = "controller"


@dataclass(frozen=True, slots=True)
class Report:
    reported_at: datetime
    running: bool
    rpm: float | None = None
    fuel_pct: float | None = None
    engine_temp_c: float | None = None
    pressure_kpa: float | None = None
    fault: str | None = None


@dataclass
class TelemetryLimits:
    low_fuel_pct: float = 20.0
    critical_fuel_pct: float = 8.0
    hot_engine_c: float = 105.0
    silent_after: timedelta = timedelta(minutes=10)
    min_running_rpm: float = 200.0


class RunChange(StrEnum):
    OPENED = "opened"
    CLOSED = "closed"
    NONE = "none"


@dataclass
class TelemetryResult:
    stored: int = 0
    out_of_order: int = 0
    run_change: RunChange = RunChange.NONE
    notes: list[str] = field(default_factory=list)


def equipment_for_controller(session: Session, controller_id: str) -> EquipmentRow | None:
    eq = session.scalar(select(EquipmentRow).where(EquipmentRow.controller_id == controller_id))
    if eq is None or eq.retired_at is not None:
        return None
    return eq


def _latest(session: Session, eq: EquipmentRow) -> TelemetryRow | None:
    return session.scalar(
        select(TelemetryRow)
        .where(TelemetryRow.equipment_id == eq.id)
        .order_by(TelemetryRow.reported_at.desc())
        .limit(1)
    )


def record(
    session: Session, eq: EquipmentRow, reports: Iterable[Report], limits: TelemetryLimits | None = None
) -> TelemetryResult:
    """Store controller reports and keep the run log in step with what the machine says.

    A machine that says it is turning with no open run gets one, credited
    to the controller; one that stops closes its run. Reports older than the
    newest stored one are kept for history but do not touch the run log, so
    a controller replaying its buffer after a radio dropout cannot reopen a
    run someone already closed.
    """
    limits = limits or TelemetryLimits()
    result = TelemetryResult()
    latest = _latest(session, eq)
    newest_at = latest.reported_at if latest else None
    for r in sorted(reports, key=lambda x: x.reported_at):
        session.add(
            TelemetryRow(
                equipment_id=eq.id,
                reported_at=r.reported_at,
                running=r.running,
                rpm=r.rpm,
                fuel_pct=r.fuel_pct,
                engine_temp_c=r.engine_temp_c,
                pressure_kpa=r.pressure_kpa,
                fault=r.fault,
            )
        )
        result.stored += 1
        if newest_at is not None and r.reported_at <= newest_at:
            result.out_of_order += 1
            continue
        newest_at = r.reported_at
        turning = r.running and (r.rpm is None or r.rpm >= limits.min_running_rpm)
        run = open_run(session, eq)
        target = f"equipment:{eq.code}"
        if turning and run is None:
            if eq.out_of_service:
                result.notes.append("running while marked out of service")
            session.add(EquipmentRunRow(equipment_id=eq.id, started_at=r.reported_at, started_by=CONTROLLER_ACTOR))
            session.flush()
            audit.record(session, r.reported_at, CONTROLLER_ACTOR, "equipment.start", target, _farm_id(session, eq))
            result.run_change = RunChange.OPENED
        elif not turning and run is not None:
            run.stopped_at = r.reported_at
            run.stop_reason = r.fault or "controller reported stopped"
            audit.record(session, r.reported_at, CONTROLLER_ACTOR, "equipment.stop", target, _farm_id(session, eq),
                         reason=run.stop_reason)
            result.run_change = RunChange.CLOSED
    session.flush()
    return result


def _farm_id(session: Session, eq: EquipmentRow) -> int:
    return session.scalar(select(BlockRow.farm_id).where(BlockRow.id == eq.block_id))


def equipment_signals(session: Session, farm_id: int, now: datetime, limits: TelemetryLimits | None = None):
    """Alert signals for fuel, heat, faults and controllers that went quiet while their machine runs."""
    limits = limits or TelemetryLimits()
    newest = (
        select(TelemetryRow.equipment_id, func.max(TelemetryRow.reported_at).label("at"))
        .group_by(TelemetryRow.equipment_id)
        .subquery()
    )
    rows = session.execute(
        select(EquipmentRow, BlockRow.code, TelemetryRow)
        .join(BlockRow, BlockRow.id == EquipmentRow.block_id)
        .join(newest, newest.c.equipment_id == EquipmentRow.id)
        .join(
            TelemetryRow,
            (TelemetryRow.equipment_id == newest.c.equipment_id) & (TelemetryRow.reported_at == newest.c.at),
        )
        .where(BlockRow.farm_id == farm_id, EquipmentRow.retired_at.is_(None))
    ).all()
    out: list[Signal] = []
    for eq, block, t in rows:
        facts: dict = {"equipment": eq.code, "block": block}
        level = RiskLevel.CLEAR
        if t.fault:
            facts["fault"] = t.fault
            level = max(level, RiskLevel.CRITICAL)
        if t.fuel_pct is not None and t.fuel_pct <= limits.low_fuel_pct:
            facts["fuel_pct"] = t.fuel_pct
            level = max(level, RiskLevel.CRITICAL if t.fuel_pct <= limits.critical_fuel_pct else RiskLevel.WARNING)
        if t.engine_temp_c is not None and t.engine_temp_c >= limits.hot_engine_c:
            facts["engine_temp_c"] = t.engine_temp_c
            level = max(level, RiskLevel.WARNING)
        silent = now - t.reported_at
        if t.running and silent > limits.silent_after:
            facts["silent_min"] = int(silent.total_seconds() // 60)
            level = max(level, RiskLevel.WARNING)
        if level is RiskLevel.CLEAR:
            continue
        out.append(Signal(f"equipment:{eq.code}", AlertKind.EQUIPMENT, level, summary("equipment", facts), block,
                          facts))
    return out
