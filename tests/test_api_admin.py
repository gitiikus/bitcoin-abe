from datetime import timedelta

import pytest
from sqlalchemy import select

from budline import audit
from budline.db.models import AuditRow, UserRow
from tests.api_support import NOW, auth


def test_contacts_crud(env):
    client, farm_id, p = env
    base = f"/farms/{farm_id}/contacts"
    new = {"name": "Night crew", "phone": "+1 509 555 0177", "tier": 2, "blocks": ["b7"]}
    r = client.post(base, json=new, headers=auth(p["manager"]))
    assert r.status_code == 201
    cid = r.json()["id"]
    assert client.get(base, headers=auth(p["manager"])).json()[0]["name"] == "Night crew"
    upd = {**new, "tier": 1, "min_level": 3}
    assert client.put(f"{base}/{cid}", json=upd, headers=auth(p["manager"])).json()["min_level"] == 3
    assert client.delete(f"{base}/{cid}", headers=auth(p["manager"])).status_code == 204
    assert client.delete(f"{base}/{cid}", headers=auth(p["manager"])).status_code == 404


@pytest.mark.parametrize(
    "body",
    [{"name": "x"}, {"name": "x", "phone": "call me"}, {"name": "x", "email": "not-an-email"},
     {"name": "x", "phone": "+15095550100", "tier": 9}],
)
def test_contact_validation(env, body):
    client, farm_id, p = env
    assert client.post(f"/farms/{farm_id}/contacts", json=body, headers=auth(p["manager"])).status_code == 422


def test_operators_cannot_see_phone_list(env):
    client, farm_id, p = env
    assert client.get(f"/farms/{farm_id}/contacts", headers=auth(p["operator"])).status_code == 403


def test_member_management(env):
    client, farm_id, p = env
    base = f"/farms/{farm_id}/members"
    assert client.get(base, headers=auth(p["manager"])).status_code == 403
    members = {m["email"]: m["role"] for m in client.get(base, headers=auth(p["owner"])).json()}
    assert members["op@x"] == "operator"
    r = client.put(base, json={"email": "view@x", "role": "operator", "blocks": ["c2", "b7"]},
                   headers=auth(p["owner"]))
    assert r.json() == {"email": "view@x", "name": "view", "role": "operator", "blocks": ["b7", "c2"]}
    assert client.put(base, json={"email": "nobody@x", "role": "viewer"}, headers=auth(p["owner"])).status_code == 404
    assert client.put(base, json={"email": "view@x", "role": "boss"}, headers=auth(p["owner"])).status_code == 422
    assert client.delete(f"{base}/view@x", headers=auth(p["owner"])).status_code == 204
    assert client.delete(f"{base}/view@x", headers=auth(p["owner"])).status_code == 404


def test_last_owner_is_protected(env):
    client, farm_id, p = env
    base = f"/farms/{farm_id}/members"
    r = client.put(base, json={"email": "owner@x", "role": "manager"}, headers=auth(p["owner"]))
    assert r.status_code == 409
    assert client.delete(f"{base}/owner@x", headers=auth(p["owner"])).status_code == 409
    client.put(base, json={"email": "manager@x", "role": "owner"}, headers=auth(p["owner"]))
    assert client.put(base, json={"email": "owner@x", "role": "manager"},
                      headers=auth(p["owner"])).status_code == 200


def test_inactive_owner_does_not_count(env, farm_db):
    client, farm_id, p = env
    db, _ = farm_db
    client.put(f"/farms/{farm_id}/members", json={"email": "manager@x", "role": "owner"}, headers=auth(p["owner"]))
    with db.transaction() as s:
        s.scalar(select(UserRow).where(UserRow.email == "manager@x")).active = False
    r = client.delete(f"/farms/{farm_id}/members/owner@x", headers=auth(p["owner"]))
    assert r.status_code == 409


def test_station_token_issue_and_revoke(env):
    client, farm_id, p = env
    r = client.post(f"/farms/{farm_id}/stations/hilltop/token", headers=auth(p["owner"]))
    assert r.status_code == 201
    tok, tid = r.json()["token"], r.json()["id"]
    body = {"readings": [{"observed_at": "2025-04-13T09:50:00Z", "air_temp_c": 1.0}]}
    push = f"/farms/{farm_id}/stations/hilltop/readings"
    assert client.post(push, json=body, headers=auth(tok)).status_code == 202
    assert client.delete(f"/farms/{farm_id}/tokens/{tid}", headers=auth(p["owner"])).status_code == 204
    assert client.post(push, json=body, headers=auth(tok)).status_code == 401
    assert client.delete(f"/farms/{farm_id}/tokens/99999", headers=auth(p["owner"])).status_code == 404
    assert client.post(f"/farms/{farm_id}/stations/ghost/token", headers=auth(p["owner"])).status_code == 404
    assert client.post(f"/farms/{farm_id}/stations/hilltop/token", headers=auth(p["manager"])).status_code == 403


def test_cannot_revoke_another_farms_token(env, farm_db):
    client, farm_id, p = env
    other = p["other_farm"]
    db, _ = farm_db
    from budline.db.models import MembershipRow

    with db.transaction() as s:
        owner = s.scalar(select(UserRow).where(UserRow.email == "owner@x"))
        s.add(MembershipRow(user_id=owner.id, farm_id=other, role="owner", blocks=[]))
    r = client.post(f"/farms/{farm_id}/stations/hilltop/token", headers=auth(p["owner"]))
    tid = r.json()["id"]
    assert client.delete(f"/farms/{other}/tokens/{tid}", headers=auth(p["owner"])).status_code == 404


def test_audit_trail(env):
    client, farm_id, p = env
    client.post(f"/farms/{farm_id}/blocks/b7/equipment/wm-3/start", headers=auth(p["operator"]))
    client.post(f"/farms/{farm_id}/blocks/b7/equipment/wm-3/stop", json={"reason": "warm"},
                headers=auth(p["operator"]))
    client.post(f"/farms/{farm_id}/blocks/b7/stages", json={"stage": "first_bloom"}, headers=auth(p["operator"]))
    log = client.get(f"/farms/{farm_id}/audit", headers=auth(p["manager"])).json()
    assert [e["action"] for e in log] == ["stage.record", "equipment.stop", "equipment.start"]
    assert log[1]["detail"]["reason"] == "warm"
    assert log[1]["actor"] == "op@x"
    only = client.get(f"/farms/{farm_id}/audit", params={"action": "equipment.start"},
                      headers=auth(p["manager"])).json()
    assert len(only) == 1
    tgt = client.get(f"/farms/{farm_id}/audit", params={"target": "block:"}, headers=auth(p["manager"])).json()
    assert [e["action"] for e in tgt] == ["stage.record"]
    assert client.get(f"/farms/{farm_id}/audit", headers=auth(p["operator"])).status_code == 403


def test_audit_scrubs_secrets(db):
    with db.transaction() as s:
        row = audit.record(s, NOW, "x", "t", "t", None, password="hunter22", nested={"api_key": "k", "ok": 1},
                           when=NOW - timedelta(days=1))
        s.flush()
        stored = s.get(AuditRow, row.id).detail
    assert stored["password"] == "***"
    assert stored["nested"] == {"api_key": "***", "ok": 1}
    assert stored["when"].startswith("2025-04-12")


def test_contact_language_units_and_webhook(env):
    client, farm_id, p = env
    body = {"name": "Ops", "webhook_url": "https://ops.example/frost", "language": "es", "units": "F"}
    r = client.post(f"/farms/{farm_id}/contacts", json=body, headers=auth(p["manager"]))
    assert r.status_code == 201
    assert r.json()["language"] == "es"
    bad = {"name": "x", "phone": "+15095550100", "language": "fr"}
    assert client.post(f"/farms/{farm_id}/contacts", json=bad, headers=auth(p["manager"])).status_code == 422
