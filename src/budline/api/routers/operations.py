from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from budline import commands
from budline import operations as ops
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.api.schemas import RunOut, ServiceIn, StageIn, StageOut, StopIn
from budline.auth import Action
from budline.db.models import EquipmentRunRow

router = APIRouter(prefix="/farms/{farm_id}/blocks/{block}", tags=["operations"])


def _run_out(code: str, run: EquipmentRunRow) -> RunOut:
    return RunOut.model_validate({**{k: getattr(run, k) for k in RunOut.model_fields if k != "equipment"},
                                  "equipment": code})


def _guard(session, principal, farm_id: int, block: str, action: Action) -> None:
    farm_for(session, principal, farm_id)
    if not principal.can(Action.VIEW, farm_id, block):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "block not found")
    principal.require(action, farm_id, block)


@router.post("/equipment/{code}/start", response_model=RunOut, status_code=status.HTTP_201_CREATED)
def start(farm_id: int, block: str, code: str, session: SessionDep, principal: PrincipalDep, now: NowDep):
    _guard(session, principal, farm_id, block, Action.RUN_EQUIPMENT)
    run = ops.start_run(session, ops.EquipmentRef(farm_id, block, code), now, principal.label)
    return _run_out(code, run)


@router.post("/equipment/{code}/stop", response_model=RunOut)
def stop(
    farm_id: int, block: str, code: str, body: StopIn, session: SessionDep, principal: PrincipalDep, now: NowDep
):
    _guard(session, principal, farm_id, block, Action.RUN_EQUIPMENT)
    run = ops.stop_run(session, ops.EquipmentRef(farm_id, block, code), now, principal.label, body.reason)
    return _run_out(code, run)


@router.put("/equipment/{code}/service", status_code=status.HTTP_204_NO_CONTENT)
def service(
    farm_id: int, block: str, code: str, body: ServiceIn, session: SessionDep, principal: PrincipalDep, now: NowDep
):
    _guard(session, principal, farm_id, block, Action.EDIT_EQUIPMENT)
    ops.set_out_of_service(session, ops.EquipmentRef(farm_id, block, code), body.out_of_service, now, principal.label)


@router.get("/runs", response_model=list[RunOut])
def runs(
    farm_id: int,
    block: str,
    session: SessionDep,
    principal: PrincipalDep,
    now: NowDep,
    since: datetime | None = Query(None),
):
    _guard(session, principal, farm_id, block, Action.VIEW)
    start_at = since or now - timedelta(days=2)
    return [_run_out(code, run) for code, run in ops.runs_for_block(session, farm_id, block, start_at)]


@router.post("/stages", response_model=StageOut, status_code=status.HTTP_201_CREATED)
def add_stage(farm_id: int, block: str, body: StageIn, session: SessionDep, principal: PrincipalDep, now: NowDep):
    _guard(session, principal, farm_id, block, Action.RECORD_STAGE)
    observed = body.observed_at or now
    if observed > now + timedelta(minutes=5):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "observation is in the future")
    try:
        return ops.record_stage(
            session, farm_id, block, body.stage, body.progress, observed, principal.label, body.note
        )
    except ValueError as exc:
        if isinstance(exc, ops.Conflict):
            raise
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


@router.get("/stages", response_model=list[StageOut])
def stages(farm_id: int, block: str, session: SessionDep, principal: PrincipalDep):
    _guard(session, principal, farm_id, block, Action.VIEW)
    return ops.stage_history(session, farm_id, block)


class CommandIn(BaseModel):
    action: Literal["start", "stop"]
    reason: str | None = Field(None, max_length=200)


class CommandOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    action: str
    status: str
    requested_by: str
    requested_at: datetime
    expires_at: datetime
    reason: str | None


@router.post("/equipment/{code}/command", response_model=CommandOut, status_code=status.HTTP_201_CREATED)
def command(
    farm_id: int, block: str, code: str, body: CommandIn, session: SessionDep, principal: PrincipalDep, now: NowDep
):
    _guard(session, principal, farm_id, block, Action.RUN_EQUIPMENT)
    ref = ops.EquipmentRef(farm_id, block, code)
    return commands.request(session, ref, commands.Action(body.action), principal.label, now, reason=body.reason)
