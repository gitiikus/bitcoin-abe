from __future__ import annotations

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


def block_of_subject(subject: str) -> str | None:
    kind, _, rest = subject.partition(":")
    return rest if kind == "block" else None
