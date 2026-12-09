from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import select

from budline import audit, membership
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.api.routers.common import farm_for
from budline.api.schemas import AuditOut, ContactIn, ContactOut, IssuedTokenOut, MemberIn, MemberOut
from budline.auth import Action
from budline.auth import tokens as token_store
from budline.db.models import ApiTokenRow, BlockRow, ContactRow, EquipmentRow, MembershipRow, StationRow
from budline.telemetry import equipment_for_controller

router = APIRouter(prefix="/farms/{farm_id}", tags=["admin"])


def _contact(session, farm_id: int, contact_id: int) -> ContactRow:
    row = session.get(ContactRow, contact_id)
    if row is None or row.farm_id != farm_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "contact not found")
    return row


@router.get("/contacts", response_model=list[ContactOut])
def list_contacts(farm_id: int, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id, Action.EDIT_CONTACTS)
    return session.scalars(
        select(ContactRow).where(ContactRow.farm_id == farm_id).order_by(ContactRow.tier, ContactRow.name)
    ).all()


@router.post("/contacts", response_model=ContactOut, status_code=status.HTTP_201_CREATED)
def add_contact(farm_id: int, body: ContactIn, session: SessionDep, principal: PrincipalDep, now: NowDep):
    farm_for(session, principal, farm_id, Action.EDIT_CONTACTS)
    if not (body.phone or body.email or body.webhook_url):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "a contact needs a phone, email or webhook")
    row = ContactRow(farm_id=farm_id, **body.model_dump())
    session.add(row)
    session.flush()
    audit.record(session, now, principal.label, "contact.add", f"contact:{row.id}", farm_id, name=row.name)
    return row


@router.put("/contacts/{contact_id}", response_model=ContactOut)
def update_contact(
    farm_id: int, contact_id: int, body: ContactIn, session: SessionDep, principal: PrincipalDep, now: NowDep
):
    farm_for(session, principal, farm_id, Action.EDIT_CONTACTS)
    row = _contact(session, farm_id, contact_id)
    changed = {k: v for k, v in body.model_dump().items() if getattr(row, k) != v}
    for k, v in changed.items():
        setattr(row, k, v)
    if changed:
        audit.record(
            session, now, principal.label, "contact.update", f"contact:{row.id}", farm_id, fields=sorted(changed)
        )
    return row


@router.delete("/contacts/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_contact(farm_id: int, contact_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep):
    farm_for(session, principal, farm_id, Action.EDIT_CONTACTS)
    row = _contact(session, farm_id, contact_id)
    audit.record(session, now, principal.label, "contact.remove", f"contact:{row.id}", farm_id, name=row.name)
    session.delete(row)


@router.get("/members", response_model=list[MemberOut])
def list_members(farm_id: int, session: SessionDep, principal: PrincipalDep):
    farm_for(session, principal, farm_id, Action.MANAGE_MEMBERS)
    return [
        MemberOut(email=u.email, name=u.name, role=m.role, blocks=m.blocks or [])
        for m, u in membership.members(session, farm_id)
    ]


@router.put("/members", response_model=MemberOut)
def put_member(farm_id: int, body: MemberIn, session: SessionDep, principal: PrincipalDep, now: NowDep):
    farm_for(session, principal, farm_id, Action.MANAGE_MEMBERS)
    try:
        m = membership.put_member(session, farm_id, body.email, body.role, body.blocks, principal.label, now)
    except membership.LastOwner as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except LookupError:
        detail = "no such user; an admin has to create the account first"
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return MemberOut(email=m.user.email, name=m.user.name, role=m.role, blocks=m.blocks)


@router.delete("/members/{email}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(farm_id: int, email: str, session: SessionDep, principal: PrincipalDep, now: NowDep):
    farm_for(session, principal, farm_id, Action.MANAGE_MEMBERS)
    try:
        membership.remove_member(session, farm_id, email, principal.label, now)
    except membership.LastOwner as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not a member") from None


@router.post("/stations/{code}/token", response_model=IssuedTokenOut, status_code=status.HTTP_201_CREATED)
def station_token(farm_id: int, code: str, request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep):
    farm_for(session, principal, farm_id, Action.MANAGE_TOKENS)
    issued = token_store.issue_station_token(session, request.app.state.settings.secret_key, farm_id, code)
    audit.record(session, now, principal.label, "token.issue", f"station:{code}", farm_id, token_id=issued.row.id)
    return IssuedTokenOut(id=issued.row.id, label=issued.row.label, token=issued.plaintext)


@router.post("/controllers/{controller_id}/token", response_model=IssuedTokenOut, status_code=status.HTTP_201_CREATED)
def controller_token(
    farm_id: int, controller_id: str, request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep
):
    farm_for(session, principal, farm_id, Action.MANAGE_TOKENS)
    eq = equipment_for_controller(session, controller_id)
    if eq is None or session.get(BlockRow, eq.block_id).farm_id != farm_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "controller not found")
    issued = token_store.issue_controller_token(session, request.app.state.settings.secret_key, controller_id)
    audit.record(
        session, now, principal.label, "token.issue", f"controller:{controller_id}", farm_id, token_id=issued.row.id
    )
    return IssuedTokenOut(id=issued.row.id, label=issued.row.label, token=issued.plaintext)


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_token(farm_id: int, token_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep):
    farm_for(session, principal, farm_id, Action.MANAGE_TOKENS)
    row = session.get(ApiTokenRow, token_id)
    belongs = False
    if row is not None and row.station_id is not None:
        st = session.get(StationRow, row.station_id)
        belongs = st is not None and st.farm_id == farm_id
    elif row is not None and row.equipment_id is not None:
        eq = session.get(EquipmentRow, row.equipment_id)
        belongs = eq is not None and session.get(BlockRow, eq.block_id).farm_id == farm_id
    elif row is not None and row.user_id is not None:
        belongs = (
            session.scalar(
                select(MembershipRow.id).where(MembershipRow.user_id == row.user_id, MembershipRow.farm_id == farm_id)
            )
            is not None
        )
    if not belongs:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "token not found")
    if token_store.revoke(session, token_id, now):
        audit.record(session, now, principal.label, "token.revoke", f"token:{token_id}", farm_id)


@router.get("/audit", response_model=list[AuditOut])
def audit_log(
    farm_id: int,
    session: SessionDep,
    principal: PrincipalDep,
    since: datetime | None = Query(None),
    action: list[str] | None = Query(None),
    target: str | None = Query(None),
    limit: int = Query(200, ge=1, le=1000),
):
    farm_for(session, principal, farm_id, Action.EDIT_CONTACTS)
    return audit.history(session, farm_id, since, action, target, limit)
