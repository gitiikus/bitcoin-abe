from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

from budline.api.deps import PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.auth import Action
from budline.config.farm_file.export import export_farm

router = APIRouter(prefix="/farms/{farm_id}", tags=["farms"])


@router.get("/farm-file", response_class=PlainTextResponse)
def farm_file(farm_id: int, session: SessionDep, principal: PrincipalDep) -> PlainTextResponse:
    """The farm as the database has it, in farm file form, for editing and syncing back."""
    farm_for(session, principal, farm_id, Action.SYNC_FARM)
    return PlainTextResponse(export_farm(session, farm_id), media_type="text/plain; charset=utf-8")
