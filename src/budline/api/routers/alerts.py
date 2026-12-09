from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from budline.alerts import acknowledge
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import block_of_subject, farm_for
from budline.api.schemas import AlertDetailOut, AlertOut
from budline.auth import Action
from budline.db.models import AlertRow

router = APIRouter(tags=["alerts"])


@router.get("/farms/{farm_id}/alerts", response_model=list[AlertOut])
def list_alerts(
    farm_id: int,
    session: SessionDep,
    principal: PrincipalDep,
    open_only: bool = Query(True, alias="open"),
    limit: int = Query(100, ge=1, le=500),
):
    farm_for(session, principal, farm_id)
    stmt = select(AlertRow).where(AlertRow.farm_id == farm_id).order_by(AlertRow.opened_at.desc())
    if open_only:
        stmt = stmt.where(AlertRow.resolved_at.is_(None))
    rows = session.scalars(stmt.limit(limit)).all()
    visible = [a for a in rows if principal.can(Action.VIEW, farm_id, block_of_subject(a.subject))]
    return [AlertOut.model_validate(a) for a in visible]


@router.post("/alerts/{alert_id}/ack", response_model=AlertOut)
def ack_alert(alert_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep):
    alert = session.get(AlertRow, alert_id)
    if alert is None or not principal.can(Action.VIEW, alert.farm_id, block_of_subject(alert.subject)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alert not found")
    principal.require(Action.ACK_ALERT, alert.farm_id, block_of_subject(alert.subject))
    return AlertOut.model_validate(acknowledge(session, alert_id, principal.label, now))


def _mask(address: str) -> str:
    if "@" in address:
        name, _, domain = address.partition("@")
        return name[:1] + "***@" + domain
    if address.startswith("http"):
        return address.split("/", 3)[2] if address.count("/") >= 2 else address
    return "***" + address[-4:]


@router.get("/alerts/{alert_id}", response_model=AlertDetailOut)
def alert_detail(alert_id: int, session: SessionDep, principal: PrincipalDep):
    """One alert with who was paged. Addresses are masked below manager level."""
    alert = session.get(AlertRow, alert_id)
    if alert is None or not principal.can(Action.VIEW, alert.farm_id, block_of_subject(alert.subject)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alert not found")
    out = AlertDetailOut.model_validate(alert)
    if not principal.can(Action.EDIT_CONTACTS, alert.farm_id):
        out.deliveries = [d.model_copy(update={"address": _mask(d.address)}) for d in out.deliveries]
    return out
