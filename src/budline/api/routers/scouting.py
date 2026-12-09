from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, HTTPException, status

from budline import damage, stage_check
from budline import operations as ops
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import require_block
from budline.api.schemas import ComparisonOut, DamageIn, DamageOut, StageIn, StageOut
from budline.auth import Action
from budline.phenology import DEFAULT_TABLES

router = APIRouter(prefix="/farms/{farm_id}/blocks/{block}", tags=["scouting"])


@router.post("/stages", response_model=StageOut, status_code=status.HTTP_201_CREATED)
def add_stage(farm_id: int, block: str, body: StageIn, session: SessionDep, principal: PrincipalDep, now: NowDep):
    require_block(session, principal, farm_id, block, Action.RECORD_STAGE)
    observed = body.observed_at or now
    if observed > now + timedelta(minutes=5):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "observation is in the future")
    try:
        return ops.record_stage(
            session, farm_id, block, body.stage, body.progress, observed, principal.label, body.note
        )
    except ValueError as exc:
        if isinstance(exc, ops.Conflict):
            raise
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


@router.get("/stages", response_model=list[StageOut])
def stages(farm_id: int, block: str, session: SessionDep, principal: PrincipalDep):
    require_block(session, principal, farm_id, block, Action.VIEW)
    return ops.stage_history(session, farm_id, block)


@router.post("/damage", status_code=status.HTTP_201_CREATED)
def add_damage(farm_id: int, block: str, body: DamageIn, session: SessionDep, principal: PrincipalDep, now: NowDep):
    require_block(session, principal, farm_id, block, Action.RECORD_STAGE)
    row = ops.block_row(session, farm_id, block)
    try:
        sample = damage.record_sample(session, row, body.night_of, body.stage, body.buds_cut, body.buds_dead, now,
                                      principal.label, body.note)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc.args[0])) from None
    return {"id": sample.id}


@router.get("/damage", response_model=DamageOut)
def damage_report(farm_id: int, block: str, session: SessionDep, principal: PrincipalDep):
    require_block(session, principal, farm_id, block, Action.VIEW)
    row = ops.block_row(session, farm_id, block)
    comps = damage.compare(session, row)
    shift = damage.hardiness_shift(block, comps, DEFAULT_TABLES.lookup(row.crop, row.variety))
    return DamageOut(
        nights=[ComparisonOut.model_validate(c) for c in comps],
        shift_c=shift.shift_c if shift else None,
        verdict=shift.describe if shift else None,
    )


@router.get("/phenology")
def phenology_check(farm_id: int, block: str, session: SessionDep, principal: PrincipalDep):
    """How the degree-day model compares with this block's scouting history."""
    require_block(session, principal, farm_id, block, Action.VIEW)
    result = stage_check.check_block(session, ops.block_row(session, farm_id, block))
    return {
        "block": result.block,
        "station": result.station,
        "mean_stages_off": result.mean_off,
        "verdict": result.verdict,
        "observations": [
            {"observed_on": m.observed_on, "scouted": m.scouted, "modelled": m.modelled, "stages_off": m.stages_off}
            for m in result.misses
        ],
    }
