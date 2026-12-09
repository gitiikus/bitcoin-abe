from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, HTTPException, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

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
    stored: int
    out_of_order: int
    run: str
    notes: list[str]


@router.post("/telemetry", response_model=TelemetryOut, status_code=status.HTTP_202_ACCEPTED)
def push_telemetry(controller_id: str, batch: TelemetryBatch, session: SessionDep, principal: PrincipalDep,
                   now: NowDep):
    eq = equipment_for_controller(session, controller_id)
    farm_id = session.get(BlockRow, eq.block_id).farm_id if eq is not None else None
    if eq is None or not principal.can(Action.PUSH_TELEMETRY, farm_id, station=controller_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "controller not found")
    future = [r for r in batch.reports if r.reported_at > now + CLOCK_SKEW]
    if future:
        detail = "reports from the future; check the controller clock"
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)
    result = record(session, eq, [Report(**r.model_dump()) for r in batch.reports])
    return TelemetryOut(stored=result.stored, out_of_order=result.out_of_order, run=result.run_change.value,
                        notes=result.notes)

