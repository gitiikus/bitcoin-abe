from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from budline.db.models import ApiTokenRow, BlockRow, EquipmentRow, MembershipRow, StationRow

PREFIX_LEN = 8
USE_STAMP_EVERY = timedelta(minutes=1)
TOKEN_TAG = "bdl"


@dataclass(frozen=True, slots=True)
class IssuedToken:
    row: ApiTokenRow
    plaintext: str


def _digest(secret: str, pepper: str) -> str:
    return hmac.new(pepper.encode(), secret.encode(), hashlib.sha256).hexdigest()


def issue(
    session: Session,
    pepper: str,
    label: str,
    scopes: list[str],
    *,
    user_id: int | None = None,
    station_id: int | None = None,
    equipment_id: int | None = None,
    expires_at: datetime | None = None,
) -> IssuedToken:
    if sum(x is not None for x in (user_id, station_id, equipment_id)) != 1:
        raise ValueError("a token belongs to exactly one user, station or controller")
    prefix = secrets.token_hex(PREFIX_LEN // 2)
    secret = secrets.token_urlsafe(32)
    row = ApiTokenRow(
        user_id=user_id,
        station_id=station_id,
        equipment_id=equipment_id,
        label=label,
        prefix=prefix,
        secret_hash=_digest(secret, pepper),
        scopes=sorted(set(scopes)),
        expires_at=expires_at,
    )
    session.add(row)
    session.flush()
    return IssuedToken(row, f"{TOKEN_TAG}_{prefix}_{secret}")


def parse(plaintext: str) -> tuple[str, str] | None:
    parts = plaintext.strip().split("_", 2)
    if len(parts) != 3 or parts[0] != TOKEN_TAG or len(parts[1]) != PREFIX_LEN or not parts[2]:
        return None
    return parts[1], parts[2]


def resolve(session: Session, pepper: str, plaintext: str, now: datetime) -> ApiTokenRow | None:
    parsed = parse(plaintext)
    if parsed is None:
        return None
    prefix, secret = parsed
    want = _digest(secret, pepper)
    row = next(
        (r for r in session.scalars(select(ApiTokenRow).where(ApiTokenRow.prefix == prefix))
         if hmac.compare_digest(r.secret_hash, want)),
        None,
    )
    if row is None or not live(row, now):
        return None
    if row.last_used_at is None or now - row.last_used_at > USE_STAMP_EVERY:
        row.last_used_at = now
    return row


def live(row: ApiTokenRow, now: datetime) -> bool:
    return row.revoked_at is None and (row.expires_at is None or row.expires_at > now)


def revoke(session: Session, token_id: int, now: datetime) -> bool:
    row = session.get(ApiTokenRow, token_id)
    if row is None or row.revoked_at is not None:
        return False
    row.revoked_at = now
    session.flush()
    return True


def issue_device_token(session: Session, pepper: str, farm_id: int, kind: str, code: str) -> IssuedToken:
    """Token for a station logger (kind 'station') or an equipment controller ('controller') on one farm."""
    if kind == "station":
        st = session.scalar(select(StationRow).where(StationRow.farm_id == farm_id, StationRow.code == code))
        if st is None or not st.active:
            raise LookupError(f"station {code!r} not found")
        return issue(session, pepper, f"logger {code}", [], station_id=st.id)
    eq = session.scalar(
        select(EquipmentRow)
        .join(BlockRow, BlockRow.id == EquipmentRow.block_id)
        .where(EquipmentRow.controller_id == code, BlockRow.farm_id == farm_id, EquipmentRow.retired_at.is_(None))
    )
    if eq is None:
        raise LookupError(f"controller {code!r} not found")
    return issue(session, pepper, f"controller {code}", [], equipment_id=eq.id)


def token_farms(session: Session, row: ApiTokenRow) -> set[int]:
    """Farms a token belongs to, for deciding who may revoke it."""
    if row.station_id is not None:
        return set(session.scalars(select(StationRow.farm_id).where(StationRow.id == row.station_id)))
    if row.equipment_id is not None:
        return set(
            session.scalars(
                select(BlockRow.farm_id)
                .join(EquipmentRow, EquipmentRow.block_id == BlockRow.id)
                .where(EquipmentRow.id == row.equipment_id)
            )
        )
    return set(session.scalars(select(MembershipRow.farm_id).where(MembershipRow.user_id == row.user_id)))
