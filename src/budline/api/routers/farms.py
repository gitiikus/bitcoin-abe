from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy import select

from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.api.schemas import BlockOut, FarmOut, LatestAssessment, StationHealthOut
from budline.auth import Action
from budline.db.farm_sync import load_blocks
from budline.db.models import AssessmentRow, BlockRow, FarmRow
from budline.engine import RiskLevel
from budline.stations.health import HealthPolicy, station_health

router = APIRouter(prefix="/farms", tags=["farms"])


@router.get("", response_model=list[FarmOut])
def list_farms(session: SessionDep, principal: PrincipalDep):
    stmt = select(FarmRow).order_by(FarmRow.name)
    visible = principal.farms()
    if visible is not None:
        stmt = stmt.where(FarmRow.id.in_(visible))
    return session.scalars(stmt).all()


@router.get("/{farm_id}", response_model=FarmOut)
def get_farm(farm_id: int, session: SessionDep, principal: PrincipalDep):
    farm = farm_for(session, principal, farm_id)
    principal.require(Action.VIEW, farm_id)
    return farm


def _latest(session, block_pk: int) -> LatestAssessment | None:
    row = session.scalar(
        select(AssessmentRow)
        .where(AssessmentRow.block_id == block_pk)
        .order_by(AssessmentRow.evaluated_at.desc())
        .limit(1)
    )
    if row is None:
        return None
    return LatestAssessment(
        evaluated_at=row.evaluated_at,
        level=RiskLevel(row.level).label,
        canopy_temp_c=row.canopy_temp_c,
        t10_c=row.t10_c,
        projected_min_c=row.projected_min_c,
        stage=row.payload.get("stage"),
        decisions=row.payload.get("decisions", {}),
    )


@router.get("/{farm_id}/blocks", response_model=list[BlockOut])
def list_blocks(farm_id: int, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id)
    principal.require(Action.VIEW, farm_id)
    blocks = load_blocks(session, farm_id)
    pks = dict(session.execute(select(BlockRow.code, BlockRow.id).where(BlockRow.farm_id == farm_id)).all())
    out = []
    for code in principal.visible_blocks(farm_id, sorted(blocks)):
        b = blocks[code]
        out.append(
            BlockOut(
                code=code,
                name=b.name,
                crop=b.crop,
                variety=b.variety,
                area_ha=b.area_ha,
                stations=[s.station_id for s in b.stations],
                equipment=b.equipment_ids,
                latest=_latest(session, pks[code]),
            )
        )
    return out


@router.get("/{farm_id}/stations/health", response_model=list[StationHealthOut])
def stations_health(farm_id: int, request: Request, now: NowDep, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id)
    principal.require(Action.VIEW, farm_id)
    policy = HealthPolicy.from_settings(request.app.state.settings)
    return [
        StationHealthOut(
            code=h.code,
            status=h.status.value,
            last_seen_at=h.last_seen_at,
            minutes_silent=h.minutes_silent,
            battery_v=h.battery_v,
            issues_24h=h.issues_24h,
            rejects_24h=h.rejects_24h,
        )
        for h in station_health(session, farm_id, now, policy)
    ]
