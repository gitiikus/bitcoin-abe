from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy import func, select

from budline import inventory
from budline.alerts import open_alerts
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import block_of_subject, farm_for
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
    return {row.block_id: LatestAssessment.from_row(row) for row in rows}


@router.get("/{farm_id}/blocks", response_model=list[BlockOut])
def list_blocks(farm_id: int, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id)
    blocks = load_blocks(session, farm_id)
    pks = dict(session.execute(select(BlockRow.code, BlockRow.id).where(BlockRow.farm_id == farm_id)).all())
    latest = _latest_by_block(session, farm_id)
    return [
        BlockOut.from_block(blocks[code], latest.get(pks[code]))
        for code in principal.visible_blocks(farm_id, sorted(blocks))
    ]


@router.get("/{farm_id}/stations/health", response_model=list[StationHealthOut])
def stations_health(farm_id: int, request: Request, now: NowDep, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id)
    policy = HealthPolicy.from_settings(request.app.state.settings)
    minute = now.replace(second=0, microsecond=0)
    return request.app.state.cache.get_or_set(
        ("health", farm_id, minute),
        lambda: [StationHealthOut.model_validate(h) for h in station_health(session, farm_id, now, policy)],
    )


@router.get("/{farm_id}/summary")
def farm_summary(farm_id: int, request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep):
    """One small payload for a phone home screen: worst level, open alerts, low supplies."""
    farm_for(session, principal, farm_id)
    latest = _latest_by_block(session, farm_id)
    codes = dict(session.execute(select(BlockRow.id, BlockRow.code).where(BlockRow.farm_id == farm_id)).all())
    visible = {codes[pk]: a for pk, a in latest.items() if principal.can(Action.VIEW, farm_id, codes[pk])}
    order = [lvl.label for lvl in RiskLevel]
    worst = max((a.level for a in visible.values()), key=order.index, default="clear")
    alerts = [a for a in open_alerts(session, farm_id).values() if principal.can(Action.VIEW, farm_id,
                                                                                  block_of_subject(a.subject))]
    return {
        "farm_id": farm_id,
        "worst": worst,
        "blocks": {code: a.level for code, a in sorted(visible.items())},
        "open_alerts": len(alerts),
        "unacknowledged": sum(1 for a in alerts if a.acknowledged_at is None),
        "low_supplies": [lv.code for lv in inventory.levels(session, farm_id, now) if lv.low],
        "as_of": now,
    }
