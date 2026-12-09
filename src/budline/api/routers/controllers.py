from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, HTTPException, status

from budline import commands
from budline.api.deps import NowDep, PrincipalDep, PushLimit, SessionDep
from budline.api.schemas import AckIn, PendingCommand, TelemetryBatch, TelemetryOut
from budline.auth import Action
from budline.db.models import BlockRow
from budline.telemetry import Report, equipment_for_controller, record

router = APIRouter(prefix="/controllers/{controller_id}", tags=["controllers"])

CLOCK_SKEW = timedelta(minutes=5)








def _controller(session, principal, controller_id: str):
    eq = equipment_for_controller(session, controller_id)
    farm_id = session.get(BlockRow, eq.block_id).farm_id if eq is not None else None
    if eq is None or not principal.can(Action.PUSH_TELEMETRY, farm_id, station=controller_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "controller not found")
    return eq






@router.get("/commands", response_model=list[PendingCommand])
def poll_commands(controller_id: str, session: SessionDep, principal: PrincipalDep, now: NowDep):
    _controller(session, principal, controller_id)
    return commands.poll(session, controller_id, now)


@router.post("/commands/{command_id}/ack", status_code=status.HTTP_204_NO_CONTENT)
def ack_command(controller_id: str, command_id: int, body: AckIn, session: SessionDep, principal: PrincipalDep,
                now: NowDep):
    _controller(session, principal, controller_id)
    commands.acknowledge(session, controller_id, command_id, body.ok, now, body.detail)


@router.post("/telemetry", response_model=TelemetryOut, status_code=status.HTTP_202_ACCEPTED, dependencies=[PushLimit])
def push_telemetry(controller_id: str, batch: TelemetryBatch, session: SessionDep, principal: PrincipalDep,
                   now: NowDep):
    eq = _controller(session, principal, controller_id)
    if any(r.reported_at > now + CLOCK_SKEW for r in batch.reports):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "reports from the future; check controller clock")
    result = record(session, eq, [Report(**r.model_dump()) for r in batch.reports])
    return TelemetryOut(**{**result.__dict__, "run": result.run_change.value})

