from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from budline.auth import Action, Principal
from budline.db.models import FarmRow


def farm_for(session: Session, principal: Principal, farm_id: int, action: Action = Action.VIEW) -> FarmRow:
    """Load a farm the caller may act on. Farms they cannot see at all look missing, not forbidden."""
    farm = session.get(FarmRow, farm_id)
    visible = principal.farms()
    if farm is None or (visible is not None and farm_id not in visible):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "farm not found")
    if action is not Action.VIEW:
        principal.require(action, farm_id)
    return farm


def require_block(session: Session, principal: Principal, farm_id: int, block: str, action: Action) -> None:
    """Blocks the caller cannot see look missing; ones they can see but not act on are forbidden."""
    farm_for(session, principal, farm_id)
    if not principal.can(Action.VIEW, farm_id, block):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "block not found")
    principal.require(action, farm_id, block)


def block_of_subject(subject: str) -> str | None:
    kind, _, rest = subject.partition(":")
    return rest if kind == "block" else None


def time_window(
    now: datetime, start: datetime | None, end: datetime | None, default: timedelta, longest: timedelta
) -> tuple[datetime, datetime]:
    """Resolve optional from/to query values into a checked window ending at now by default."""
    end = end or now
    start = start or end - default
    if start.tzinfo is None or end.tzinfo is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "times need a timezone offset")
    if end <= start or end - start > longest:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"window must be positive and at most {longest}")
    return start, end
