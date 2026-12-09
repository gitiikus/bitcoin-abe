from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline import audit
from budline.auth import Role
from budline.db.models import MembershipRow, UserRow


class MembershipError(ValueError):
    pass


class LastOwner(MembershipError):
    pass


def members(session: Session, farm_id: int) -> list[tuple[MembershipRow, UserRow]]:
    return list(
        session.execute(
            select(MembershipRow, UserRow)
            .join(UserRow, UserRow.id == MembershipRow.user_id)
            .where(MembershipRow.farm_id == farm_id)
            .order_by(UserRow.email)
        ).all()
    )


def _other_owners(session: Session, farm_id: int, user_id: int) -> int:
    return sum(1 for m, u in members(session, farm_id) if m.role == "owner" and u.id != user_id and u.active)


def _membership(session: Session, user_id: int, farm_id: int) -> MembershipRow | None:
    return session.scalar(
        select(MembershipRow).where(MembershipRow.user_id == user_id, MembershipRow.farm_id == farm_id)
    )


def user_by_email(session: Session, email: str) -> UserRow:
    user = session.scalar(select(UserRow).where(UserRow.email == email.strip().lower()))
    if user is None:
        raise LookupError(f"no user {email}")
    return user


def put_member(
    session: Session, farm_id: int, email: str, role: str, blocks: list[str], actor: str, at: datetime
) -> MembershipRow:
    """Add someone to a farm or change their role. A farm always keeps one active owner."""
    parsed = Role.parse(role)
    user = user_by_email(session, email)
    m = _membership(session, user.id, farm_id)
    demoting = m is not None and m.role == "owner" and parsed is not Role.OWNER
    if demoting and not _other_owners(session, farm_id, user.id):
        raise LastOwner("a farm needs at least one owner")
    if m is None:
        m = MembershipRow(user_id=user.id, farm_id=farm_id, role=parsed.name.lower(), blocks=[])
        session.add(m)
    m.role = parsed.name.lower()
    m.blocks = sorted(set(blocks))
    audit.record(session, at, actor, "member.put", f"user:{email}", farm_id, role=m.role, blocks=m.blocks)
    session.flush()
    return m


def remove_member(session: Session, farm_id: int, email: str, actor: str, at: datetime) -> None:
    user = user_by_email(session, email)
    m = _membership(session, user.id, farm_id)
    if m is None:
        raise LookupError(f"{email} is not a member")
    if m.role == "owner" and not _other_owners(session, farm_id, user.id):
        raise LastOwner("a farm needs at least one owner")
    audit.record(session, at, actor, "member.remove", f"user:{email}", farm_id)
    session.delete(m)
    session.flush()
