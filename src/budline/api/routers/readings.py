from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Query, Request, status

from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.api.schemas import IngestOut, ReadingBatch, ReadingOut
from budline.auth import Action
from budline.db import readings as repo
from budline.ingest import ingest_readings
from budline.stations.qc import QcConfig
from budline.stations.readings import Reading

router = APIRouter(prefix="/farms/{farm_id}/stations/{code}/readings", tags=["readings"])

MAX_WINDOW = timedelta(days=7)


@router.post("", response_model=IngestOut, status_code=status.HTTP_202_ACCEPTED)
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
    return IngestOut(
        received=report.received,
        stored=report.stored,
        duplicates=report.duplicates,
        rejected=report.rejected,
        partial=report.partial,
        issues=report.issue_counts(),
    )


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
    principal.require(Action.VIEW, farm_id)
    station = repo.station_by_code(session, farm_id, code)
    if station is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "station not found")
    end = until or now
    start = since or end - timedelta(hours=12)
    if start.tzinfo is None or end.tzinfo is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "since/until need a timezone offset")
    if end - start > MAX_WINDOW:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "window longer than 7 days")
    return [
        ReadingOut(observed_at=r.observed_at, flags=sorted(r.flags), **{
            f: getattr(r, f) for f in ReadingOut.model_fields if f not in ("observed_at", "flags")
        })
        for r in repo.readings_between(session, station, start, end)
    ]
