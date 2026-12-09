from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from budline import inventory
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.api.schemas import EventIn, LevelOut
from budline.auth import Action

router = APIRouter(prefix="/farms/{farm_id}/supplies", tags=["supplies"])






@router.get("", response_model=list[LevelOut])
def list_levels(farm_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep):
    farm_for(session, principal, farm_id)
    return [
        LevelOut(code=lv.code, kind=lv.kind, unit=lv.unit, capacity=lv.capacity, on_hand=round(lv.on_hand, 1),
                 pct=round(lv.pct, 1), low=lv.low, counted_at=lv.counted_at)
        for lv in inventory.levels(session, farm_id, now)
    ]


@router.post("/{code}/events", status_code=status.HTTP_201_CREATED)
def add_event(farm_id: int, code: str, body: EventIn, session: SessionDep, principal: PrincipalDep, now: NowDep):
    farm_for(session, principal, farm_id, Action.RUN_EQUIPMENT)
    try:
        row = inventory.supply(session, farm_id, code)
        inventory.log_event(session, row, inventory.EventKind(body.kind), body.amount, body.at or now,
                            principal.label, body.note)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc.args[0])) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    lv = inventory.level(session, row, now)
    return {"code": lv.code, "on_hand": round(lv.on_hand, 1), "low": lv.low}
