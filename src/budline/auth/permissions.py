from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum

from sqlalchemy.orm import Session

from budline.db.models import ApiTokenRow, StationRow, UserRow


class Role(IntEnum):
    VIEWER = 1
    OPERATOR = 2
    MANAGER = 3
    OWNER = 4

    @classmethod
    def parse(cls, name: str) -> Role:
        try:
            return cls[name.strip().upper()]
        except KeyError:
            raise ValueError(f"unknown role {name!r}") from None


class Action(StrEnum):
    VIEW = "view"
    ACK_ALERT = "ack_alert"
    RUN_EQUIPMENT = "run_equipment"
    RECORD_STAGE = "record_stage"
    UPLOAD_READINGS = "upload_readings"
    PUSH_READINGS = "push_readings"
    EDIT_CONTACTS = "edit_contacts"
    EDIT_EQUIPMENT = "edit_equipment"
    SYNC_FARM = "sync_farm"
    MANAGE_MEMBERS = "manage_members"
    MANAGE_TOKENS = "manage_tokens"


MIN_ROLE: dict[Action, Role] = {
    Action.VIEW: Role.VIEWER,
    Action.ACK_ALERT: Role.OPERATOR,
    Action.RUN_EQUIPMENT: Role.OPERATOR,
    Action.RECORD_STAGE: Role.OPERATOR,
    Action.UPLOAD_READINGS: Role.MANAGER,
    Action.PUSH_READINGS: Role.MANAGER,
    Action.EDIT_CONTACTS: Role.MANAGER,
    Action.EDIT_EQUIPMENT: Role.MANAGER,
    Action.SYNC_FARM: Role.MANAGER,
    Action.MANAGE_MEMBERS: Role.OWNER,
    Action.MANAGE_TOKENS: Role.OWNER,
}

BLOCK_SCOPED = frozenset({Action.VIEW, Action.ACK_ALERT, Action.RUN_EQUIPMENT, Action.RECORD_STAGE})


class Forbidden(PermissionError):
    pass


@dataclass(frozen=True, slots=True)
class Grant:
    role: Role
    blocks: frozenset[str] = frozenset()

    def covers(self, block: str | None) -> bool:
        return not self.blocks or block is None or block in self.blocks


@dataclass(frozen=True)
class Principal:
    label: str
    user_id: int | None = None
    is_admin: bool = False
    grants: dict[int, Grant] = field(default_factory=dict)
    scopes: frozenset[str] | None = None
    station: tuple[int, str] | None = None

    def can(self, action: Action, farm_id: int, block: str | None = None, station: str | None = None) -> bool:
        if self.scopes is not None and action.value not in self.scopes:
            return False
        if self.station is not None:
            st_farm, st_code = self.station
            return action is Action.PUSH_READINGS and farm_id == st_farm and station in (None, st_code)
        if self.is_admin:
            return True
        grant = self.grants.get(farm_id)
        if grant is None or grant.role < MIN_ROLE[action]:
            return False
        if action in BLOCK_SCOPED:
            return grant.covers(block)
        return not grant.blocks or grant.role >= Role.MANAGER

    def require(self, action: Action, farm_id: int, block: str | None = None, station: str | None = None) -> None:
        if not self.can(action, farm_id, block, station):
            where = f"farm {farm_id}" + (f" block {block}" if block else "")
            raise Forbidden(f"{self.label} may not {action.value} on {where}")

    def farms(self) -> set[int] | None:
        """Farm ids this principal can see at all; None means every farm."""
        if self.is_admin and self.station is None:
            return None
        if self.station is not None:
            return {self.station[0]}
        return set(self.grants)

    def visible_blocks(self, farm_id: int, blocks: Iterable[str]) -> list[str]:
        return [b for b in blocks if self.can(Action.VIEW, farm_id, b)]


def principal_for_user(user: UserRow, scopes: Iterable[str] | None = None) -> Principal:
    grants = {m.farm_id: Grant(Role.parse(m.role), frozenset(m.blocks or ())) for m in user.memberships}
    return Principal(
        label=user.email,
        user_id=user.id,
        is_admin=user.is_admin,
        grants=grants,
        scopes=frozenset(scopes) if scopes is not None else None,
    )


def principal_for_token(session: Session, token: ApiTokenRow) -> Principal | None:
    scopes = token.scopes or None
    if token.station_id is not None:
        st = session.get(StationRow, token.station_id)
        if st is None or not st.active:
            return None
        return Principal(label=f"station:{st.code}", station=(st.farm_id, st.code), scopes=None)
    user = session.get(UserRow, token.user_id)
    if user is None or not user.active:
        return None
    return principal_for_user(user, scopes)
