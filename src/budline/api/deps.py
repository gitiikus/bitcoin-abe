from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from budline.auth import Principal, principal_for_token
from budline.auth import tokens as token_store


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.db.transaction() as session:
        yield session


def get_now(request: Request) -> datetime:
    return request.app.state.clock()


SessionDep = Annotated[Session, Depends(get_session)]
NowDep = Annotated[datetime, Depends(get_now)]


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value:
        return None
    return value.strip()


def get_principal(request: Request, session: SessionDep, now: NowDep) -> Principal:
    raw = _bearer(request)
    if raw is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token", {"WWW-Authenticate": "Bearer"})
    row = token_store.resolve(session, request.app.state.settings.secret_key, raw, now)
    principal = principal_for_token(session, row) if row is not None else None
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token not accepted", {"WWW-Authenticate": "Bearer"})
    request.state.principal = principal
    request.state.token_id = row.id
    return principal


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def push_rate_limit(request: Request, principal: PrincipalDep) -> None:
    """Loggers and controllers that loop on retries should not be able to swamp the worker database."""
    wait = request.app.state.push_limiter.allow(principal.label)
    if wait > 0:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "slow down", {"Retry-After": str(int(wait) + 1)})


PushLimit = Depends(push_rate_limit)
