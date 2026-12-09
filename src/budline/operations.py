from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline import audit
from budline.db.models import BlockRow, EquipmentRow, EquipmentRunRow, StageObservationRow
from budline.phenology import DEFAULT_TABLES, TableRegistry


class Conflict(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class EquipmentRef:
    farm_id: int
    block: str
    code: str


def _target(ref: EquipmentRef) -> str:
    return f"equipment:{ref.block}/{ref.code}"


def block_row(session: Session, farm_id: int, code: str) -> BlockRow:
    row = session.scalar(select(BlockRow).where(BlockRow.farm_id == farm_id, BlockRow.code == code))
    if row is None or row.archived:
        raise LookupError(f"block {code} not found")
    return row


def equipment_row(session: Session, ref: EquipmentRef) -> EquipmentRow:
    blk = block_row(session, ref.farm_id, ref.block)
    eq = session.scalar(select(EquipmentRow).where(EquipmentRow.block_id == blk.id, EquipmentRow.code == ref.code))
    if eq is None or eq.retired_at is not None:
        raise LookupError(f"equipment {ref.code} not found on block {ref.block}")
    return eq


def open_run(session: Session, eq: EquipmentRow) -> EquipmentRunRow | None:
    return session.scalar(
        select(EquipmentRunRow).where(EquipmentRunRow.equipment_id == eq.id, EquipmentRunRow.stopped_at.is_(None))
    )


def start_run(session: Session, ref: EquipmentRef, at: datetime, who: str) -> EquipmentRunRow:
    eq = equipment_row(session, ref)
    if eq.out_of_service:
        raise Conflict(f"{ref.code} is marked out of service")
    if open_run(session, eq) is not None:
        raise Conflict(f"{ref.code} is already running")
    run = EquipmentRunRow(equipment_id=eq.id, started_at=at, started_by=who)
    session.add(run)
    session.flush()
    audit.record(session, at, who, "equipment.start", _target(ref), ref.farm_id)
    return run


def stop_run(
    session: Session, ref: EquipmentRef, at: datetime, who: str, reason: str | None = None
) -> EquipmentRunRow:
    eq = equipment_row(session, ref)
    run = open_run(session, eq)
    if run is None:
        raise Conflict(f"{ref.code} is not running")
    if at < run.started_at:
        raise Conflict("stop time is before the run started")
    run.stopped_at = at
    run.stop_reason = reason
    session.flush()
    hours = round((at - run.started_at).total_seconds() / 3600.0, 2)
    audit.record(session, at, who, "equipment.stop", _target(ref), ref.farm_id, reason=reason, hours=hours)
    return run


def runs_for_block(session: Session, farm_id: int, block: str, since: datetime) -> list[tuple[str, EquipmentRunRow]]:
    blk = block_row(session, farm_id, block)
    rows = session.execute(
        select(EquipmentRow.code, EquipmentRunRow)
        .join(EquipmentRunRow, EquipmentRunRow.equipment_id == EquipmentRow.id)
        .where(
            EquipmentRow.block_id == blk.id,
            (EquipmentRunRow.stopped_at.is_(None)) | (EquipmentRunRow.stopped_at >= since),
        )
        .order_by(EquipmentRunRow.started_at)
    ).all()
    return [(code, run) for code, run in rows]


def set_out_of_service(session: Session, ref: EquipmentRef, flag: bool, at: datetime, who: str) -> EquipmentRow:
    eq = equipment_row(session, ref)
    if flag:
        run = open_run(session, eq)
        if run is not None:
            run.stopped_at = at
            run.stop_reason = "taken out of service"
    if eq.out_of_service != flag:
        audit.record(session, at, who, "equipment.service", _target(ref), ref.farm_id, out_of_service=flag)
    eq.out_of_service = flag
    session.flush()
    return eq


def record_stage(
    session: Session,
    farm_id: int,
    block: str,
    stage: str,
    progress: float,
    observed_at: datetime,
    observer: str,
    note: str | None = None,
    registry: TableRegistry = DEFAULT_TABLES,
) -> StageObservationRow:
    blk = block_row(session, farm_id, block)
    table = registry.lookup(blk.crop, blk.variety)
    try:
        table.stage(stage)
    except KeyError:
        valid = ", ".join(s.code for s in table)
        raise ValueError(f"{stage!r} is not a {blk.crop} stage; expected one of {valid}") from None
    if not 0.0 <= progress <= 1.0:
        raise ValueError("progress must be between 0 and 1")
    latest = latest_observation(session, blk.id)
    if latest is not None and latest.observed_at <= observed_at:
        if table.position(stage) < table.position(latest.stage):
            raise Conflict(f"buds do not go backwards: last seen at {latest.stage}")
    row = StageObservationRow(
        block_id=blk.id, stage=stage, progress=progress, observed_at=observed_at, source="scout", observer=observer,
        note=note,
    )
    session.add(row)
    session.flush()
    audit.record(session, observed_at, observer, "stage.record", f"block:{block}", farm_id, stage=stage,
                 progress=progress)
    return row


def latest_observation(session: Session, block_pk: int) -> StageObservationRow | None:
    return session.scalar(
        select(StageObservationRow)
        .where(StageObservationRow.block_id == block_pk)
        .order_by(StageObservationRow.observed_at.desc())
        .limit(1)
    )


def stage_history(session: Session, farm_id: int, block: str) -> list[StageObservationRow]:
    blk = block_row(session, farm_id, block)
    return list(
        session.scalars(
            select(StageObservationRow)
            .where(StageObservationRow.block_id == blk.id)
            .order_by(StageObservationRow.observed_at)
        )
    )
