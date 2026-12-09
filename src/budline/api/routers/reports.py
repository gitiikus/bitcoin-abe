from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from budline import damage
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for, time_window
from budline.auth import Action, Principal
from budline.db.models import FarmRow
from budline.reports import (
    Prices,
    build_claim,
    claim_filename,
    claim_zip,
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

Fmt = Literal["json", "csv"]
FromQ = Query(None, alias="from")
ToQ = Query(None, alias="to")
FmtQ = Query("json", alias="format")


@dataclass(frozen=True)
class Scope:
    """The farm a report is for and which of its blocks the caller may see."""

    farm: FarmRow
    principal: Principal

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.farm.timezone)

    def sees(self, block: str) -> bool:
        return self.principal.can(Action.VIEW, self.farm.id, block)


def _scope(session: Session, principal: Principal, farm_id: int, action: Action = Action.VIEW) -> Scope:
    return Scope(farm_for(session, principal, farm_id, action), principal)


def _window(now: datetime, start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    return time_window(now, start, end, timedelta(days=30), MAX_SPAN)


def _respond(fmt: Fmt, csv_text: Callable[[], str], json_rows: Callable[[], list]):
    if fmt == "csv":
        return PlainTextResponse(csv_text(), media_type="text/csv")
    return json_rows()


@router.get("/frost-events")
def frost_events(farm_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep,
                 start: datetime | None = FromQ, end: datetime | None = ToQ, fmt: Fmt = FmtQ):
    scope = _scope(session, principal, farm_id)
    events = [e for e in farm_events(session, farm_id, *_window(now, start, end)) if scope.sees(e.block)]
    return _respond(fmt, lambda: events_csv(events, scope.tz), lambda: [e.as_dict() for e in events])


@router.get("/equipment")
def equipment(farm_id: int, request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep,
              start: datetime | None = FromQ, end: datetime | None = ToQ, fmt: Fmt = FmtQ):
    scope = _scope(session, principal, farm_id)
    settings = request.app.state.settings
    prices = Prices.from_settings(settings)
    rows = [u for u in equipment_use(session, farm_id, *_window(now, start, end), now) if scope.sees(u.block)]
    return _respond(fmt, lambda: usage_csv(rows, prices),
                    lambda: [u.as_dict(prices, settings.prices.currency) for u in rows])


@router.get("/damage")
def damage_table(farm_id: int, session: SessionDep, principal: PrincipalDep):
    scope = _scope(session, principal, farm_id)
    rows = [(b, c) for b, c in damage.farm_comparisons(session, farm_id) if scope.sees(b)]
    return PlainTextResponse(damage_csv(rows), media_type="text/csv")


@router.get("/seasons")
def seasons(farm_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep,
            season: list[int] | None = Query(None), fmt: Fmt = FmtQ):
    scope = _scope(session, principal, farm_id)
    years = sorted(set(season or [now.year - 1, now.year]))
    if len(years) > 15 or any(y < 1990 or y > now.year for y in years):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "pick up to 15 seasons, none in the future")
    rows = farm_seasons(session, farm_id, years, scope.farm.lat)
    return _respond(fmt, lambda: seasons_csv(rows), lambda: [r.as_dict() for r in rows])


@router.get("/claim")
def claim(farm_id: int, request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep,
          start: datetime | None = FromQ, end: datetime | None = ToQ):
    """Zip of everything an adjuster usually asks for: events, coldest nights, equipment, cuttings, sensors."""
    scope = _scope(session, principal, farm_id, Action.EDIT_EQUIPMENT)
    pkg = build_claim(session, farm_id, *_window(now, start, end), now, scope.sees)
    body = claim_zip(pkg, Prices.from_settings(request.app.state.settings))
    headers = {"Content-Disposition": f'attachment; filename="{claim_filename(pkg)}"'}
    return Response(body, media_type="application/zip", headers=headers)
