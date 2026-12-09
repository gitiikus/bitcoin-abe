from __future__ import annotations

from fastapi import APIRouter

from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.auth import Action
from budline.planning import plan_night

router = APIRouter(prefix="/farms/{farm_id}/plan", tags=["planning"])


@router.get("")
def night_plan(farm_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep):
    """Tonight at a glance: which blocks look at risk, roughly when to start, and whether fuel and water last."""
    farm_for(session, principal, farm_id)
    plan = plan_night(session, farm_id, now)
    blocks = [b for b in plan.blocks if principal.can(Action.VIEW, farm_id, b.block)]
    return {
        "farm": plan.farm,
        "night": {"evening": plan.night.evening, "sunset": plan.night.sunset, "sunrise": plan.night.sunrise},
        "quiet": not any(b.at_risk for b in blocks),
        "blocks": [b.__dict__ for b in blocks],
        "supplies": [{**s.__dict__, "short_by": round(s.short_by, 1)} for s in plan.supplies],
        "notes": plan.notes,
    }
