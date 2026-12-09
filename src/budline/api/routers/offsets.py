from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status

from budline import offsets
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.api.schemas import SuggestionOut
from budline.auth import Action

router = APIRouter(prefix="/farms/{farm_id}/offsets", tags=["offsets"])


@router.get("", response_model=SuggestionOut | None)
def suggest_offset(
    farm_id: int,
    session: SessionDep,
    principal: PrincipalDep,
    now: NowDep,
    probe: str = Query(...),
    reference: str = Query(...),
    days: int = Query(21, ge=3, le=90),
):
    farm = farm_for(session, principal, farm_id, Action.EDIT_EQUIPMENT)
    try:
        s = offsets.suggest_from_db(session, farm, probe, reference, now, days)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc.args[0])) from None
    if s is None:
        return None
    return SuggestionOut(**{k: getattr(s, k) for k in SuggestionOut.model_fields})
