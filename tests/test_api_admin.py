from datetime import timedelta

import pytest
from sqlalchemy import select

from budline import audit
from budline.db.models import AuditRow, UserRow
from tests.api_support import NOW, auth


def test_contacts_crud(env, api):
    client, farm_id, p = env
    base = f"/farms/{farm_id}/contacts"
    new = {"name": "Night crew", "phone": "+1 509 555 0177", "tier": 2, "blocks": ["b7"]}
    r = api.post(base, "manager", json=new)
    assert r.status_code == 201
    cid = r.json()["id"]
    assert api.get(base, "manager").json()[0]["name"] == "Night crew"
    upd = {**new, "tier": 1, "min_level": 3}
    assert api.put(f"{base}/{cid}", "manager", json=upd).json()["min_level"] == 3
    assert api.delete(f"{base}/{cid}", "manager").status_code == 204
    assert api.delete(f"{base}/{cid}", "manager").status_code == 404


@pytest.mark.parametrize(
    "body",
    [{"name": "x"}, {"name": "x", "phone": "call me"}, {"name": "x", "email": "not-an-email"},
     {"name": "x", "phone": "+15095550100", "tier": 9}],
)
def test_contact_validation(env, body, api):
    client, farm_id, p = env
    assert api.post(f"/farms/{farm_id}/contacts", "manager", json=body).status_code == 422


def test_operators_cannot_see_phone_list(env, api):
    client, farm_id, p = env
    assert api.get(f"/farms/{farm_id}/contacts", "operator").status_code == 403


def test_member_management(env, api):
    client, farm_id, p = env
    base = f"/farms/{farm_id}/members"
    assert api.get(base, "manager").status_code == 403
    members = {m["email"]: m["role"] for m in api.get(base, "owner").json()}
    assert members["op@x"] == "operator"
    r = api.put(base, "owner", json={"email": "view@x", "role": "operator", "blocks": ["c2", "b7"]})
    assert r.json() == {"email": "view@x", "name": "view", "role": "operator", "blocks": ["b7", "c2"]}
    assert api.put(base, "owner", json={"email": "nobody@x", "role": "viewer"}).status_code == 404
    assert api.put(base, "owner", json={"email": "view@x", "role": "boss"}).status_code == 422
    assert api.delete(f"{base}/view@x", "owner").status_code == 204
    assert api.delete(f"{base}/view@x", "owner").status_code == 404


def test_last_owner_is_protected(env, api):
    client, farm_id, p = env
    base = f"/farms/{farm_id}/members"
    r = api.put(base, "owner", json={"email": "owner@x", "role": "manager"})
    assert r.status_code == 409
    assert api.delete(f"{base}/owner@x", "owner").status_code == 409
    api.put(base, "owner", json={"email": "manager@x", "role": "owner"})
    assert api.put(base, "owner", json={"email": "owner@x", "role": "manager"}).status_code == 200


def test_inactive_owner_does_not_count(env, farm_db, api):
    client, farm_id, p = env
    db, _ = farm_db
    api.put(f"/farms/{farm_id}/members", "owner", json={"email": "manager@x", "role": "owner"})
    with db.transaction() as s:
        s.scalar(select(UserRow).where(UserRow.email == "manager@x")).active = False
    r = api.delete(f"/farms/{farm_id}/members/owner@x", "owner")
    assert r.status_code == 409


def test_station_token_issue_and_revoke(env, api):
    client, farm_id, p = env
    r = api.post(f"/farms/{farm_id}/stations/hilltop/token", "owner")
    assert r.status_code == 201
    tok, tid = r.json()["token"], r.json()["id"]
    body = {"readings": [{"observed_at": "2025-04-13T09:50:00Z", "air_temp_c": 1.0}]}
    push = f"/farms/{farm_id}/stations/hilltop/readings"
    assert client.post(push, json=body, headers=auth(tok)).status_code == 202
    assert api.delete(f"/farms/{farm_id}/tokens/{tid}", "owner").status_code == 204
    assert client.post(push, json=body, headers=auth(tok)).status_code == 401
    assert api.delete(f"/farms/{farm_id}/tokens/99999", "owner").status_code == 404
    assert api.post(f"/farms/{farm_id}/stations/ghost/token", "owner").status_code == 404
    assert api.post(f"/farms/{farm_id}/stations/hilltop/token", "manager").status_code == 403


def test_cannot_revoke_another_farms_token(env, farm_db, api):
    client, farm_id, p = env
    other = p["other_farm"]
    db, _ = farm_db
    from budline.db.models import MembershipRow

    with db.transaction() as s:
        owner = s.scalar(select(UserRow).where(UserRow.email == "owner@x"))
        s.add(MembershipRow(user_id=owner.id, farm_id=other, role="owner", blocks=[]))
    r = api.post(f"/farms/{farm_id}/stations/hilltop/token", "owner")
    tid = r.json()["id"]
    assert api.delete(f"/farms/{other}/tokens/{tid}", "owner").status_code == 404


def test_audit_trail(env, api):
    client, farm_id, p = env
    api.post(f"/farms/{farm_id}/blocks/b7/equipment/wm-3/start", "operator")
    api.post(f"/farms/{farm_id}/blocks/b7/equipment/wm-3/stop", "operator", json={"reason": "warm"})
    api.post(f"/farms/{farm_id}/blocks/b7/stages", "operator", json={"stage": "first_bloom"})
    log = api.get(f"/farms/{farm_id}/audit", "manager").json()
    assert [e["action"] for e in log] == ["stage.record", "equipment.stop", "equipment.start"]
    assert log[1]["detail"]["reason"] == "warm"
    assert log[1]["actor"] == "op@x"
    only = api.get(f"/farms/{farm_id}/audit", "manager", params={"action": "equipment.start"}).json()
    assert len(only) == 1
    tgt = api.get(f"/farms/{farm_id}/audit", "manager", params={"target": "block:"}).json()
    assert [e["action"] for e in tgt] == ["stage.record"]
    assert api.get(f"/farms/{farm_id}/audit", "operator").status_code == 403


def test_audit_scrubs_secrets(db):
    with db.transaction() as s:
        row = audit.record(s, NOW, "x", "t", "t", None, password="hunter22", nested={"api_key": "k", "ok": 1},
                           when=NOW - timedelta(days=1))
        s.flush()
        stored = s.get(AuditRow, row.id).detail
    assert stored["password"] == "***"
    assert stored["nested"] == {"api_key": "***", "ok": 1}
    assert stored["when"].startswith("2025-04-12")


def test_contact_language_units_and_webhook(env, api):
    client, farm_id, p = env
    body = {"name": "Ops", "webhook_url": "https://ops.example/frost", "language": "es", "units": "F"}
    r = api.post(f"/farms/{farm_id}/contacts", "manager", json=body)
    assert r.status_code == 201
    assert r.json()["language"] == "es"
    bad = {"name": "x", "phone": "+15095550100", "language": "fr"}
    assert api.post(f"/farms/{farm_id}/contacts", "manager", json=bad).status_code == 422
