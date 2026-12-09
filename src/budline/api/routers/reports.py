from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request
from fastapi.responses import PlainTextResponse

from budline import damage
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for, time_window
from budline.auth import Action
from budline.reports import Prices, damage_csv, equipment_use, events_csv, farm_events, usage_csv

router = APIRouter(prefix="/farms/{farm_id}/reports", tags=["reports"])

MAX_SPAN = timedelta(days=200)


def _window(now: datetime, start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    return time_window(now, start, end, timedelta(days=30), MAX_SPAN)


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
    return [e.as_dict() for e in events]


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
    currency = request.app.state.settings.prices.currency
    return [u.as_dict(prices, currency) for u in rows]


@router.get("/damage")
def damage_table(farm_id: int, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id)
    rows = [(b, c) for b, c in damage.farm_comparisons(session, farm_id) if principal.can(Action.VIEW, farm_id, b)]
    return PlainTextResponse(damage_csv(rows), media_type="text/csv")
