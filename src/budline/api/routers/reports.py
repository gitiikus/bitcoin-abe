from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse

from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.auth import Action
from budline.reports import Prices, equipment_use, events_csv, farm_events, usage_csv

router = APIRouter(prefix="/farms/{farm_id}/reports", tags=["reports"])

MAX_SPAN = timedelta(days=200)


def _window(now: datetime, start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    end = end or now
    start = start or end - timedelta(days=30)
    if start.tzinfo is None or end.tzinfo is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "from/to need a timezone offset")
    if end <= start or end - start > MAX_SPAN:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "window must be positive and under 200 days")
    return start, end


@router.get("/frost-events")
def frost_events(
    farm_id: int,
    session: SessionDep,
    principal: PrincipalDep,
    now: NowDep,
    start: datetime | None = Query(None, alias="from"),
    end: datetime | None = Query(None, alias="to"),
    fmt: Literal["json", "csv"] = Query("json", alias="format"),
):
    farm = farm_for(session, principal, farm_id)
    lo, hi = _window(now, start, end)
    events = [e for e in farm_events(session, farm_id, lo, hi) if principal.can(Action.VIEW, farm_id, e.block)]
    if fmt == "csv":
        return PlainTextResponse(events_csv(events, ZoneInfo(farm.timezone)), media_type="text/csv")
    return [
        {
            "block": e.block,
            "started_at": e.started_at,
            "ended_at": e.ended_at,
            "peak": e.peak_level.label,
            "min_canopy_c": e.min_canopy_c,
            "min_margin_c": e.min_margin_c,
            "longest_below_t10_min": e.longest_below_t10_min,
            "equipment_started": sorted(e.equipment_started),
            "damage_suspected": e.damage_suspected,
        }
        for e in events
    ]


@router.get("/equipment")
def equipment(
    farm_id: int,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    now: NowDep,
    start: datetime | None = Query(None, alias="from"),
    end: datetime | None = Query(None, alias="to"),
    fmt: Literal["json", "csv"] = Query("json", alias="format"),
):
    farm_for(session, principal, farm_id)
    lo, hi = _window(now, start, end)
    prices = Prices.from_settings(request.app.state.settings)
    rows = [u for u in equipment_use(session, farm_id, lo, hi, now) if principal.can(Action.VIEW, farm_id, u.block)]
    if fmt == "csv":
        return PlainTextResponse(usage_csv(rows, prices), media_type="text/csv")
    return [
        {
            "block": u.block,
            "equipment": u.equipment,
            "kind": u.kind,
            "runs": u.runs,
            "hours": round(u.hours, 2),
            "fuel": round(u.fuel, 1),
            "fuel_unit": u.fuel_unit,
            "kwh": round(u.kwh, 1),
            "water_m3": round(u.water_m3, 1),
            "cost": round(u.cost(prices), 2),
            "currency": request.app.state.settings.prices.currency,
            "still_running": u.still_running,
        }
        for u in rows
    ]
