from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from budline import commands
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.auth import Action
from budline.db.models import BlockRow
from budline.telemetry import Report, equipment_for_controller, record

router = APIRouter(prefix="/controllers/{controller_id}", tags=["controllers"])

CLOCK_SKEW = timedelta(minutes=5)


class TelemetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reported_at: AwareDatetime
    running: bool
    rpm: float | None = Field(None, ge=0, le=5000)
    fuel_pct: float | None = Field(None, ge=0, le=100)
    engine_temp_c: float | None = Field(None, ge=-40, le=200)
    pressure_kpa: float | None = Field(None, ge=0, le=2000)
    fault: str | None = Field(None, max_length=80)


class TelemetryBatch(BaseModel):
    reports: list[TelemetryIn] = Field(min_length=1, max_length=500)


class TelemetryOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    stored: int
    out_of_order: int
    run: str
    notes: list[str]


def _controller(session, principal, controller_id: str):
    eq = equipment_for_controller(session, controller_id)
    farm_id = session.get(BlockRow, eq.block_id).farm_id if eq is not None else None
    if eq is None or not principal.can(Action.PUSH_TELEMETRY, farm_id, station=controller_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "controller not found")
    return eq


class PendingCommand(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    action: str
    expires_at: datetime


class AckIn(BaseModel):
    ok: bool
    detail: str | None = Field(None, max_length=200)


@router.get("/commands", response_model=list[PendingCommand])
def poll_commands(controller_id: str, session: SessionDep, principal: PrincipalDep, now: NowDep):
    _controller(session, principal, controller_id)
    return commands.poll(session, controller_id, now)


@router.post("/commands/{command_id}/ack", status_code=status.HTTP_204_NO_CONTENT)
def ack_command(controller_id: str, command_id: int, body: AckIn, session: SessionDep, principal: PrincipalDep,
                now: NowDep):
    _controller(session, principal, controller_id)
    commands.acknowledge(session, controller_id, command_id, body.ok, now, body.detail)


@router.post("/telemetry", response_model=TelemetryOut, status_code=status.HTTP_202_ACCEPTED)
def push_telemetry(controller_id: str, batch: TelemetryBatch, session: SessionDep, principal: PrincipalDep,
                   now: NowDep):
    eq = _controller(session, principal, controller_id)
    if any(r.reported_at > now + CLOCK_SKEW for r in batch.reports):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "reports from the future; check controller clock")
    result = record(session, eq, [Report(**r.model_dump()) for r in batch.reports])
    return TelemetryOut(**{**result.__dict__, "run": result.run_change.value})

