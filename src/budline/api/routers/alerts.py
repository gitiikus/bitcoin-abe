from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from budline.alerts import acknowledge
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import block_of_subject, farm_for
from budline.api.schemas import AlertOut
from budline.auth import Action
from budline.db.models import AlertRow
from budline.engine import RiskLevel

router = APIRouter(tags=["alerts"])


def _out(a: AlertRow) -> AlertOut:
    return AlertOut(
        id=a.id,
        subject=a.subject,
        kind=a.kind,
        level=RiskLevel(a.level).label,
        peak_level=RiskLevel(a.peak_level).label,
        opened_at=a.opened_at,
        updated_at=a.updated_at,
        acknowledged_at=a.acknowledged_at,
        acknowledged_by=a.acknowledged_by,
        resolved_at=a.resolved_at,
        summary=a.summary,
    )


@router.get("/farms/{farm_id}/alerts", response_model=list[AlertOut])
def list_alerts(
    farm_id: int,
    session: SessionDep,
    principal: PrincipalDep,
    open_only: bool = Query(True, alias="open"),
    limit: int = Query(100, ge=1, le=500),
):
    farm_for(session, principal, farm_id)
    principal.require(Action.VIEW, farm_id)
    stmt = select(AlertRow).where(AlertRow.farm_id == farm_id).order_by(AlertRow.opened_at.desc())
    if open_only:
        stmt = stmt.where(AlertRow.resolved_at.is_(None))
    rows = session.scalars(stmt.limit(limit)).all()
    return [_out(a) for a in rows if principal.can(Action.VIEW, farm_id, block_of_subject(a.subject))]


@router.post("/alerts/{alert_id}/ack", response_model=AlertOut)
def ack_alert(alert_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep):
    alert = session.get(AlertRow, alert_id)
    if alert is None or not principal.can(Action.VIEW, alert.farm_id, block_of_subject(alert.subject)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alert not found")
    principal.require(Action.ACK_ALERT, alert.farm_id, block_of_subject(alert.subject))
    return _out(acknowledge(session, alert_id, principal.label, now))
