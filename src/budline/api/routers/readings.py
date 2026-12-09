from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import select

from budline import calibration
from budline.api.deps import NowDep, PrincipalDep, PushLimit, SessionDep
from budline.api.routers.common import farm_for, time_window
from budline.api.schemas import CalibrationIn, CalibrationOut, IngestOut, ReadingBatch, ReadingOut
from budline.auth import Action
from budline.db import readings as repo
from budline.db.models import CalibrationRow
from budline.ingest import ingest_readings
from budline.stations.qc import QcConfig
from budline.stations.readings import Reading

router = APIRouter(prefix="/farms/{farm_id}/stations/{code}/readings", tags=["readings"])

MAX_WINDOW = timedelta(days=7)


@router.post("", response_model=IngestOut, status_code=status.HTTP_202_ACCEPTED, dependencies=[PushLimit])
def push_readings(
    farm_id: int,
    code: str,
    batch: ReadingBatch,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    now: NowDep,
):
    if not principal.can(Action.PUSH_READINGS, farm_id, station=code):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"cannot push readings for station {code}")
    station = repo.station_by_code(session, farm_id, code)
    if station is None or not station.active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "station not found")
    readings = [Reading(code, r.observed_at, **r.model_dump(exclude={"observed_at"})) for r in batch.readings]
    report = ingest_readings(
        session, station, readings, now, source="push", qc_config=QcConfig.from_settings(request.app.state.settings)
    )
    if report.stored:
        request.app.state.cache.invalidate(("health", farm_id))
    return IngestOut.model_validate({**report.__dict__, "issues": report.issue_counts()})


@router.get("", response_model=list[ReadingOut])
def get_readings(
    farm_id: int,
    code: str,
    session: SessionDep,
    principal: PrincipalDep,
    now: NowDep,
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
):
    farm_for(session, principal, farm_id)
    station = repo.station_by_code(session, farm_id, code)
    if station is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "station not found")
    start, end = time_window(now, since, until, timedelta(hours=12), MAX_WINDOW)
    return [ReadingOut.model_validate(r) for r in repo.readings_between(session, station, start, end)]


calibration_router = APIRouter(prefix="/farms/{farm_id}/stations/{code}/calibration", tags=["readings"])


@calibration_router.get("", response_model=list[CalibrationOut])
def list_calibration(farm_id: int, code: str, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id)
    station = repo.station_by_code(session, farm_id, code)
    if station is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "station not found")
    return session.scalars(
        select(CalibrationRow)
        .where(CalibrationRow.station_id == station.id)
        .order_by(CalibrationRow.field, CalibrationRow.effective_from)
    ).all()


@calibration_router.post("", response_model=CalibrationOut, status_code=status.HTTP_201_CREATED)
def add_calibration(
    farm_id: int, code: str, body: CalibrationIn, session: SessionDep, principal: PrincipalDep, now: NowDep
):
    farm_for(session, principal, farm_id, Action.EDIT_EQUIPMENT)
    station = repo.station_by_code(session, farm_id, code)
    if station is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "station not found")
    try:
        return calibration.set_offset(session, station, body.field, body.offset, body.effective_from or now,
                                      principal.label, body.note)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
