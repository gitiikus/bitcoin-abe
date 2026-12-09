from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from budline import audit
from budline.api.deps import NowDep, PrincipalDep, SessionDep
from budline.auth import Action, hash_password, needs_rehash, verify_password
from budline.auth import tokens as token_store
from budline.db.models import ApiTokenRow, UserRow

router = APIRouter(prefix="/session", tags=["session"])

SESSION_HOURS = 12
MAX_PERSONAL_TOKENS = 10
LOGIN_COST = 3.0


class LoginIn(BaseModel):
    email: str = Field(max_length=160)
    password: str = Field(max_length=200)


class PasswordIn(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(min_length=10, max_length=200)


@router.post("")
def login(body: LoginIn, request: Request, session: SessionDep, now: NowDep):
    """Swap an email and password for a token good for one working night.

    Failed attempts cost more than successful ones against the caller's
    address, and the answer is the same whether the email exists or not.
    Failures are audited in their own transaction since the request's own
    one rolls back with the 401.
    """
    client = request.client.host if request.client else "unknown"
    if request.app.state.push_limiter.allow(("login", client), cost=LOGIN_COST) > 0:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many attempts, wait a minute")
    user = session.scalar(select(UserRow).where(UserRow.email == body.email.strip().lower()))
    if user is None or not user.active or not verify_password(body.password, user.password_hash):
        with request.app.state.db.transaction() as own:
            audit.record(own, now, body.email[:160], "session.failed", f"user:{body.email[:120]}", None)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "email or password not accepted")
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    issued = token_store.issue(session, request.app.state.settings.secret_key, "login", [], user_id=user.id,
                               expires_at=now + timedelta(hours=SESSION_HOURS))
    audit.record(session, now, user.email, "session.login", f"user:{user.email}", None, token_id=issued.row.id)
    return {"token": issued.plaintext, "expires_at": issued.row.expires_at, "name": user.name}


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep):
    row = session.get(ApiTokenRow, request.state.token_id)
    if row is not None and row.label == "login":
        token_store.revoke(session, row.id, now)


class TokenIn(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    scopes: list[str] = []
    days: int = Field(90, ge=1, le=400)


def _mine(session, principal) -> list[ApiTokenRow]:
    return list(session.scalars(
        select(ApiTokenRow).where(ApiTokenRow.user_id == principal.user_id, ApiTokenRow.revoked_at.is_(None))
        .order_by(ApiTokenRow.created_at)
    ))


@router.get("/tokens")
def my_tokens(request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep):
    """Personal tokens, for scripts and phones. Secrets are only ever shown when issued."""
    return [
        {"id": t.id, "label": t.label, "scopes": t.scopes, "created_at": t.created_at, "expires_at": t.expires_at,
         "last_used_at": t.last_used_at, "expired": not token_store.live(t, now),
         "current": t.id == request.state.token_id}
        for t in _mine(session, principal)
    ]


@router.post("/tokens", status_code=status.HTTP_201_CREATED)
def new_token(body: TokenIn, request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep):
    if principal.user_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "devices cannot make tokens")
    unknown = sorted(set(body.scopes) - {a.value for a in Action})
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"unknown scopes: {', '.join(unknown)}")
    if len(_mine(session, principal)) >= MAX_PERSONAL_TOKENS:
        raise HTTPException(status.HTTP_409_CONFLICT, "too many live tokens; revoke an old one first")
    issued = token_store.issue(session, request.app.state.settings.secret_key, body.label, body.scopes,
                               user_id=principal.user_id, expires_at=now + timedelta(days=body.days))
    audit.record(session, now, principal.label, "token.issue", f"user:{principal.label}", None, token_id=issued.row.id)
    return {"id": issued.row.id, "token": issued.plaintext, "expires_at": issued.row.expires_at}


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def drop_token(token_id: int, session: SessionDep, principal: PrincipalDep, now: NowDep):
    row = session.get(ApiTokenRow, token_id)
    if row is None or row.user_id != principal.user_id or principal.user_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "token not found")
    token_store.revoke(session, token_id, now)


@router.get("/me")
def me(session: SessionDep, principal: PrincipalDep):
    farms = principal.farms()
    return {
        "label": principal.label,
        "admin": principal.is_admin,
        "farms": None if farms is None else sorted(farms),
        "roles": {str(fid): g.role.name.lower() for fid, g in principal.grants.items()},
        "blocks": {str(fid): sorted(g.blocks) for fid, g in principal.grants.items() if g.blocks},
    }


@router.put("/password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(body: PasswordIn, request: Request, session: SessionDep, principal: PrincipalDep, now: NowDep):
    user = session.get(UserRow, principal.user_id) if principal.user_id else None
    if user is None or not verify_password(body.current, user.password_hash):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "current password not accepted")
    user.password_hash = hash_password(body.new)
    for t in session.scalars(select(ApiTokenRow).where(ApiTokenRow.user_id == user.id, ApiTokenRow.label == "login",
                                                       ApiTokenRow.revoked_at.is_(None))):
        t.revoked_at = now
    audit.record(session, now, user.email, "session.password", f"user:{user.email}", None)
