from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse

from budline import damage
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for, time_window
from budline.auth import Action
from budline.reports import (
    Prices,
    damage_csv,
    equipment_use,
    events_csv,
    farm_events,
    farm_seasons,
    seasons_csv,
    usage_csv,
)

router = APIRouter(prefix="/farms/{farm_id}/reports", tags=["reports"])

MAX_SPAN = timedelta(days=200)


def _window(now: datetime, start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    return time_window(now, start, end, timedelta(days=30), MAX_SPAN)


Fmt = Literal["json", "csv"]
FromQ = Query(None, alias="from")
ToQ = Query(None, alias="to")
FmtQ = Query("json", alias="format")


def _respond(fmt: Fmt, csv_text: Callable[[], str], json_rows: Callable[[], list]):
    if fmt == "csv":
        return PlainTextResponse(csv_text(), media_type="text/csv")
    return json_rows()


@router.get("/frost-events")
def frost_events(farm_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep,
                 start: datetime | None = FromQ, end: datetime | None = ToQ, fmt: Fmt = FmtQ):
    farm = farm_for(session, principal, farm_id)
    lo, hi = _window(now, start, end)
    events = [e for e in farm_events(session, farm_id, lo, hi) if principal.can(Action.VIEW, farm_id, e.block)]
    return _respond(fmt, lambda: events_csv(events, ZoneInfo(farm.timezone)), lambda: [e.as_dict() for e in events])


@router.get("/equipment")
def equipment(farm_id: int, request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep,
              start: datetime | None = FromQ, end: datetime | None = ToQ, fmt: Fmt = FmtQ):
    farm_for(session, principal, farm_id)
    lo, hi = _window(now, start, end)
    settings = request.app.state.settings
    prices = Prices.from_settings(settings)
    rows = [u for u in equipment_use(session, farm_id, lo, hi, now) if principal.can(Action.VIEW, farm_id, u.block)]
    return _respond(fmt, lambda: usage_csv(rows, prices),
                    lambda: [u.as_dict(prices, settings.prices.currency) for u in rows])


@router.get("/damage")
def damage_table(farm_id: int, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id)
    rows = [(b, c) for b, c in damage.farm_comparisons(session, farm_id) if principal.can(Action.VIEW, farm_id, b)]
    return PlainTextResponse(damage_csv(rows), media_type="text/csv")


@router.get("/seasons")
def seasons(farm_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep,
            season: list[int] | None = Query(None), fmt: Fmt = FmtQ):
    farm = farm_for(session, principal, farm_id)
    years = sorted(set(season or [now.year - 1, now.year]))
    if len(years) > 15 or any(y < 1990 or y > now.year for y in years):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "pick up to 15 seasons, none in the future")
    rows = farm_seasons(session, farm_id, years, farm.lat)
    return _respond(fmt, lambda: seasons_csv(rows), lambda: [r.as_dict() for r in rows])
