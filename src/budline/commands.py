from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline import audit
from budline.db.models import BlockRow, CommandRow, EquipmentRow
from budline.engine import Assessment
from budline.equipment.base import Verdict
from budline.operations import Conflict, EquipmentRef, equipment_row
from budline.telemetry import equipment_for_controller, latest_report

COMMAND_TTL = timedelta(minutes=10)


class Action(StrEnum):
    START = "start"
    STOP = "stop"


class Status(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    DONE = "done"
    FAILED = "failed"
    EXPIRED = "expired"
    SUPERSEDED = "superseded"


OPEN = (Status.PENDING.value, Status.DELIVERED.value)


@dataclass(frozen=True, slots=True)
class Interlocks:
    """Things that make a remote start unsafe whatever the operator wants."""

    max_wind_mps: float = 9.0
    min_fuel_pct: float = 5.0
    telemetry_max_age: timedelta = timedelta(minutes=15)


def check_start(session: Session, eq: EquipmentRow, now: datetime, wind_mps: float | None, rules: Interlocks) -> None:
    if eq.out_of_service:
        raise Conflict(f"{eq.code} is out of service")
    if wind_mps is not None and wind_mps >= rules.max_wind_mps:
        raise Conflict(f"wind {wind_mps:.1f} m/s is over the start lockout")
    t = latest_report(session, eq)
    if t is None or now - t.reported_at > rules.telemetry_max_age:
        raise Conflict(f"no recent word from {eq.controller_id}; start it by hand")
    if t.fault:
        raise Conflict(f"{eq.code} reports fault {t.fault}")
    if t.fuel_pct is not None and t.fuel_pct < rules.min_fuel_pct:
        raise Conflict(f"{eq.code} fuel at {t.fuel_pct:.0f}%")


def request(
    session: Session,
    ref: EquipmentRef,
    action: Action,
    who: str,
    now: datetime,
    wind_mps: float | None = None,
    reason: str | None = None,
    rules: Interlocks | None = None,
) -> CommandRow:
    """Queue a command. A newer command for the same machine replaces anything still waiting."""
    eq = equipment_row(session, ref)
    if not eq.controller_id:
        raise Conflict(f"{eq.code} has no controller to send commands to")
    if action is Action.START:
        check_start(session, eq, now, wind_mps, rules or Interlocks())
    for old in session.scalars(
        select(CommandRow).where(CommandRow.equipment_id == eq.id, CommandRow.status.in_(OPEN))
    ):
        old.status = Status.SUPERSEDED.value
        old.finished_at = now
    cmd = CommandRow(
        equipment_id=eq.id,
        action=action.value,
        requested_by=who,
        requested_at=now,
        expires_at=now + COMMAND_TTL,
        reason=reason,
    )
    session.add(cmd)
    session.flush()
    audit.record(session, now, who, f"command.{action.value}", f"equipment:{ref.block}/{ref.code}", ref.farm_id,
                 command_id=cmd.id, reason=reason)
    return cmd


def poll(session: Session, controller_id: str, now: datetime) -> list[CommandRow]:
    """What a controller should do now. Old commands expire rather than firing late."""
    eq = equipment_for_controller(session, controller_id)
    if eq is None:
        return []
    out = []
    for cmd in session.scalars(
        select(CommandRow)
        .where(CommandRow.equipment_id == eq.id, CommandRow.status.in_(OPEN))
        .order_by(CommandRow.requested_at)
    ):
        if cmd.expires_at <= now:
            cmd.status = Status.EXPIRED.value
            cmd.finished_at = now
            continue
        if cmd.status == Status.PENDING.value:
            cmd.status = Status.DELIVERED.value
            cmd.delivered_at = now
        out.append(cmd)
    session.flush()
    return out


def acknowledge(session: Session, controller_id: str, command_id: int, ok: bool, now: datetime,
                detail: str | None = None) -> CommandRow:
    cmd = session.get(CommandRow, command_id)
    eq = session.get(EquipmentRow, cmd.equipment_id) if cmd is not None else None
    if cmd is None or eq is None or eq.controller_id != controller_id:
        raise LookupError(f"command {command_id} not found")
    if cmd.status not in OPEN:
        raise Conflict(f"command {command_id} is already {cmd.status}")
    cmd.status = (Status.DONE if ok else Status.FAILED).value
    cmd.finished_at = now
    if detail:
        cmd.reason = f"{cmd.reason}; {detail}" if cmd.reason else detail
    session.flush()
    return cmd


def auto_commands(session: Session, farm_id: int, assessments: Iterable[Assessment], now: datetime) -> list[CommandRow]:
    """On farms with auto_control, turn engine start/stop calls into commands for machines with controllers.

    Only wind machines and heaters are driven this way. Sprinklers stay
    manual: a wrong stop on a sprinkler block does more harm than a late start.
    """
    out = []
    codes = dict(
        session.execute(
            select(EquipmentRow.code, EquipmentRow.kind)
            .join(BlockRow, BlockRow.id == EquipmentRow.block_id)
            .where(BlockRow.farm_id == farm_id, EquipmentRow.controller_id.is_not(None))
        ).all()
    )
    for a in assessments:
        for code, decision in a.decisions.items():
            if codes.get(code) not in ("wind_machine", "heater"):
                continue
            if decision.verdict not in (Verdict.START, Verdict.STOP):
                continue
            action = Action.START if decision.verdict is Verdict.START else Action.STOP
            try:
                out.append(request(session, EquipmentRef(farm_id, a.block_id, code), action, "engine", now,
                                   a.canopy.wind_mps, "; ".join(decision.reasons)))
            except Conflict:
                continue
    return out
