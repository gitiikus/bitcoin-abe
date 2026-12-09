from datetime import UTC, datetime, timedelta

import pytest

from budline.auth import (
    Action,
    Device,
    Forbidden,
    Grant,
    Principal,
    Role,
    hash_password,
    needs_rehash,
    principal_for_token,
    principal_for_user,
    tokens,
    verify_password,
)
from budline.db.models import FarmRow, MembershipRow, StationRow, UserRow

NOW = datetime(2025, 4, 13, 9, 0, tzinfo=UTC)
PEPPER = "test-pepper"


def test_password_roundtrip():
    h = hash_password("frost-on-the-bloom", n=2**10)
    assert h.startswith("scrypt$1024$")
    assert verify_password("frost-on-the-bloom", h)
    assert not verify_password("frost-on-the-blooms", h)
    assert needs_rehash(h)
    assert not needs_rehash(hash_password("frost-on-the-bloom"))


def test_password_rules_and_garbage():
    with pytest.raises(ValueError):
        hash_password("short")
    assert not verify_password("anything", None)
    assert not verify_password("anything", "bcrypt$x$y$z")
    assert not verify_password("anything", "not-a-hash")
    assert needs_rehash("garbage")


def test_role_parse():
    assert Role.parse(" Manager ") is Role.MANAGER
    with pytest.raises(ValueError):
        Role.parse("intern")


def principal(role, blocks=(), farm=1, scopes=None):
    return Principal("u@x", user_id=1, grants={farm: Grant(role, frozenset(blocks))}, scopes=scopes)


@pytest.mark.parametrize(
    ("role", "action", "allowed"),
    [
        (Role.VIEWER, Action.VIEW, True),
        (Role.VIEWER, Action.ACK_ALERT, False),
        (Role.OPERATOR, Action.ACK_ALERT, True),
        (Role.OPERATOR, Action.RUN_EQUIPMENT, True),
        (Role.OPERATOR, Action.SYNC_FARM, False),
        (Role.MANAGER, Action.UPLOAD_READINGS, True),
        (Role.MANAGER, Action.MANAGE_MEMBERS, False),
        (Role.OWNER, Action.MANAGE_TOKENS, True),
    ],
)
def test_role_matrix(role, action, allowed):
    assert principal(role).can(action, 1) is allowed


def test_other_farm_denied():
    assert not principal(Role.OWNER).can(Action.VIEW, 2)


def test_block_scoping():
    p = principal(Role.OPERATOR, blocks=["b7"])
    assert p.can(Action.VIEW, 1, "b7")
    assert not p.can(Action.VIEW, 1, "c2")
    assert p.can(Action.VIEW, 1)
    assert p.visible_blocks(1, ["b7", "c2"]) == ["b7"]
    assert not p.can(Action.RUN_EQUIPMENT, 1, "c2")


def test_block_scoped_manager_keeps_farm_actions():
    p = principal(Role.MANAGER, blocks=["b7"])
    assert p.can(Action.SYNC_FARM, 1)
    assert not p.can(Action.ACK_ALERT, 1, "c2")


def test_scopes_narrow_but_never_widen():
    p = principal(Role.OWNER, scopes={"view"})
    assert p.can(Action.VIEW, 1)
    assert not p.can(Action.MANAGE_TOKENS, 1)
    v = principal(Role.VIEWER, scopes={"view", "sync_farm"})
    assert not v.can(Action.SYNC_FARM, 1)


def test_admin_everywhere_but_still_scoped():
    admin = Principal("root", user_id=9, is_admin=True)
    assert admin.can(Action.MANAGE_MEMBERS, 42)
    assert admin.farms() is None
    limited = Principal("root", user_id=9, is_admin=True, scopes=frozenset({"view"}))
    assert not limited.can(Action.SYNC_FARM, 42)


def test_station_principal_only_pushes_own_readings():
    p = Principal("station:nw", device=Device("station", 1, "nw"))
    assert p.can(Action.PUSH_READINGS, 1, station="nw")
    assert not p.can(Action.PUSH_READINGS, 1, station="hilltop")
    assert not p.can(Action.PUSH_READINGS, 2, station="nw")
    assert not p.can(Action.VIEW, 1)
    assert not p.can(Action.PUSH_TELEMETRY, 1, station="nw")
    assert p.farms() == set()


def test_controller_principal_only_pushes_own_telemetry():
    p = Principal("controller:wm3", device=Device("controller", 1, "wm3"))
    assert p.can(Action.PUSH_TELEMETRY, 1, station="wm3")
    assert not p.can(Action.PUSH_TELEMETRY, 1, station="wm4")
    assert not p.can(Action.PUSH_READINGS, 1, station="wm3")


def test_people_never_push_telemetry():
    assert not principal(Role.OWNER).can(Action.PUSH_TELEMETRY, 1, station="wm3")
    assert not Principal("root", user_id=9, is_admin=True).can(Action.PUSH_TELEMETRY, 1)


def test_require_raises():
    with pytest.raises(Forbidden, match="may not sync_farm on farm 1"):
        principal(Role.VIEWER).require(Action.SYNC_FARM, 1)


@pytest.fixture
def seeded(db):
    with db.transaction() as s:
        farm = FarmRow(name="F", lat=47, lon=-120)
        s.add(farm)
        s.flush()
        st = StationRow(farm_id=farm.id, code="nw")
        user = UserRow(email="ana@example.org", name="Ana")
        s.add_all([st, user])
        s.flush()
        s.add(MembershipRow(user_id=user.id, farm_id=farm.id, role="operator", blocks=["b7"]))
        return farm.id, st.id, user.id


def test_issue_and_resolve_user_token(db, seeded):
    farm_id, _, user_id = seeded
    with db.transaction() as s:
        issued = tokens.issue(s, PEPPER, "laptop", ["view", "ack_alert"], user_id=user_id)
        plain = issued.plaintext
        assert plain.startswith("bdl_")
    with db.transaction() as s:
        row = tokens.resolve(s, PEPPER, plain, NOW)
        assert row.last_used_at == NOW
        p = principal_for_token(s, row)
        assert p.can(Action.ACK_ALERT, farm_id, "b7")
        assert not p.can(Action.RECORD_STAGE, farm_id, "b7")
        assert not p.can(Action.VIEW, farm_id, "c2")


def test_resolve_rejects_bad_tokens(db, seeded):
    _, _, user_id = seeded
    with db.transaction() as s:
        plain = tokens.issue(s, PEPPER, "x", ["view"], user_id=user_id).plaintext
        assert tokens.resolve(s, "other-pepper", plain, NOW) is None
        assert tokens.resolve(s, PEPPER, plain[:-2] + "zz", NOW) is None
        assert tokens.resolve(s, PEPPER, "nonsense", NOW) is None
        assert tokens.parse("bdl_short_x") is None


def test_expired_and_revoked(db, seeded):
    _, _, user_id = seeded
    with db.transaction() as s:
        exp = tokens.issue(s, PEPPER, "x", ["view"], user_id=user_id, expires_at=NOW)
        assert tokens.resolve(s, PEPPER, exp.plaintext, NOW) is None
        live = tokens.issue(s, PEPPER, "y", ["view"], user_id=user_id)
        assert tokens.revoke(s, live.row.id, NOW)
        assert not tokens.revoke(s, live.row.id, NOW)
        assert not tokens.revoke(s, 999, NOW)
        assert tokens.resolve(s, PEPPER, live.plaintext, NOW + timedelta(seconds=1)) is None


def test_station_token(db, seeded):
    farm_id, station_id, _ = seeded
    with db.transaction() as s:
        plain = tokens.issue(s, PEPPER, "logger", [], station_id=station_id).plaintext
        p = principal_for_token(s, tokens.resolve(s, PEPPER, plain, NOW))
        assert p.can(Action.PUSH_READINGS, farm_id, station="nw")
        s.get(StationRow, station_id).active = False
        assert principal_for_token(s, tokens.resolve(s, PEPPER, plain, NOW)) is None


def test_token_owner_validation(db, seeded):
    with db.transaction() as s:
        with pytest.raises(ValueError):
            tokens.issue(s, PEPPER, "x", [], user_id=1, station_id=1)
        with pytest.raises(ValueError):
            tokens.issue(s, PEPPER, "x", [], station_id=1, equipment_id=1)
        with pytest.raises(ValueError):
            tokens.issue(s, PEPPER, "x", [])


def test_inactive_user_token(db, seeded):
    _, _, user_id = seeded
    with db.transaction() as s:
        plain = tokens.issue(s, PEPPER, "x", ["view"], user_id=user_id).plaintext
        s.get(UserRow, user_id).active = False
        assert principal_for_token(s, tokens.resolve(s, PEPPER, plain, NOW)) is None


def test_principal_for_user_without_scopes(db, seeded):
    farm_id, _, user_id = seeded
    with db.transaction() as s:
        p = principal_for_user(s.get(UserRow, user_id))
        assert p.scopes is None
        assert p.farms() == {farm_id}
        assert p.grants[farm_id].role is Role.OPERATOR
