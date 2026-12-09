from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db.models import AuditRow

SECRET_KEYS = frozenset({"password", "secret", "token", "plaintext", "api_key"})


def _scrub(detail: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in detail.items():
        if k.lower() in SECRET_KEYS:
            out[k] = "***"
        elif isinstance(v, dict):
            out[k] = _scrub(v)
        elif isinstance(v, datetime):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


def record(
    session: Session,
    at: datetime,
    actor: str,
    action: str,
    target: str,
    farm_id: int | None = None,
    **detail: Any,
) -> AuditRow:
    row = AuditRow(at=at, farm_id=farm_id, actor=actor, action=action, target=target, detail=_scrub(detail))
    session.add(row)
    return row


def history(
    session: Session,
    farm_id: int,
    since: datetime | None = None,
    actions: Sequence[str] | None = None,
    target_prefix: str | None = None,
    limit: int = 200,
) -> list[AuditRow]:
    stmt = select(AuditRow).where(AuditRow.farm_id == farm_id)
    if since is not None:
        stmt = stmt.where(AuditRow.at >= since)
    if actions:
        stmt = stmt.where(AuditRow.action.in_(list(actions)))
    if target_prefix:
        stmt = stmt.where(AuditRow.target.startswith(target_prefix))
    return list(session.scalars(stmt.order_by(AuditRow.at.desc(), AuditRow.id.desc()).limit(limit)))
