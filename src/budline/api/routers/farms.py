from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy import func, select

from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.api.schemas import BlockOut, FarmOut, LatestAssessment, StationHealthOut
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
    return farm_for(session, principal, farm_id)


def _latest_by_block(session, farm_id: int) -> dict[int, LatestAssessment]:
    newest = (
        select(AssessmentRow.block_id, func.max(AssessmentRow.evaluated_at).label("at"))
        .join(BlockRow, BlockRow.id == AssessmentRow.block_id)
        .where(BlockRow.farm_id == farm_id)
        .group_by(AssessmentRow.block_id)
        .subquery()
    )
    rows = session.scalars(
        select(AssessmentRow).join(
            newest, (AssessmentRow.block_id == newest.c.block_id) & (AssessmentRow.evaluated_at == newest.c.at)
        )
    )
    return {
        row.block_id: LatestAssessment(
            evaluated_at=row.evaluated_at,
            level=RiskLevel(row.level).label,
            canopy_temp_c=row.canopy_temp_c,
            t10_c=row.t10_c,
            projected_min_c=row.projected_min_c,
            stage=row.payload.get("stage"),
            decisions=row.payload.get("decisions", {}),
        )
        for row in rows
    }


@router.get("/{farm_id}/blocks", response_model=list[BlockOut])
def list_blocks(farm_id: int, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id)
    blocks = load_blocks(session, farm_id)
    pks = dict(session.execute(select(BlockRow.code, BlockRow.id).where(BlockRow.farm_id == farm_id)).all())
    latest = _latest_by_block(session, farm_id)
    return [
        BlockOut(
            code=code,
            name=blocks[code].name,
            crop=blocks[code].crop,
            variety=blocks[code].variety,
            area_ha=blocks[code].area_ha,
            stations=[s.station_id for s in blocks[code].stations],
            equipment=blocks[code].equipment_ids,
            latest=latest.get(pks[code]),
        )
        for code in principal.visible_blocks(farm_id, sorted(blocks))
    ]


@router.get("/{farm_id}/stations/health", response_model=list[StationHealthOut])
def stations_health(farm_id: int, request: Request, now: NowDep, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id)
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
