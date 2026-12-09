from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Query, status

from budline.api.deps import PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.auth import Action
from budline.engine import EquipmentRules
from budline.equipment.wind_machine import WindRules
from budline.replay import replay_night

router = APIRouter(prefix="/farms/{farm_id}/replay", tags=["replay"])


@router.get("")
def replay(
    farm_id: int,
    session: SessionDep,
    principal: PrincipalDep,
    night: date = Query(...),
    step: int = Query(10, ge=2, le=60),
    block: list[str] | None = Query(None),
    wind_start_margin: float | None = Query(None, ge=0, le=5),
):
    """Rerun a stored night through today's rules. wind_start_margin tries a different wind machine trigger."""
    farm_for(session, principal, farm_id, Action.EDIT_EQUIPMENT)
    rules = EquipmentRules(wind=WindRules(start_margin_c=wind_start_margin)) if wind_start_margin is not None else None
    try:
        result = replay_night(session, farm_id, night, timedelta(minutes=step), rules, blocks=block)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc.args[0])) from None
    blocks = {code: r for code, r in result.blocks.items() if principal.can(Action.VIEW, farm_id, code)}
    return {
        "farm": result.farm,
        "night": {"evening": result.night.evening, "sunset": result.night.sunset, "sunrise": result.night.sunrise},
        "step_min": step,
        "blocks": {
            code: {
                "peak": r.peak.label,
                "steps": [
                    {"at": s.at, "canopy_c": s.canopy_c, "level": s.level.label, "starts": s.starts,
                     "stops": s.stops, "running": s.running}
                    for s in r.steps
                ],
                "runs": [{"equipment": x.equipment, "started_at": x.started_at, "stopped_at": x.stopped_at}
                         for x in r.runs],
                "comparison": [
                    {"equipment": c.equipment, "engine_start": c.engine_start, "actual_start": c.actual_start,
                     "engine_hours": c.engine_hours, "actual_hours": c.actual_hours,
                     "start_gap_min": c.start_gap_min, "verdict": c.verdict}
                    for c in r.comparisons
                ],
            }
            for code, r in blocks.items()
        },
    }
