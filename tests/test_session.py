from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from budline.api.app import create_app
from budline.auth import hash_password
from budline.config import Settings
from budline.db.models import ApiTokenRow, AuditRow, UserRow
from tests.api_support import NOW, SECRET, auth

PASSWORD = "bloom-at-dawn-22"


@pytest.fixture
def ana(env, farm_db):
    db, _ = farm_db
    with db.transaction() as s:
        u = s.scalar(select(UserRow).where(UserRow.email == "op@x"))
        u.password_hash = hash_password(PASSWORD, n=2**10)
    return env[0]


def login(client, email="op@x", password=PASSWORD):
    return client.post("/session", json={"email": email, "password": password})


def test_login_returns_working_token(ana):
    r = login(ana, email=" OP@X ")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "op"
    me = ana.get("/session/me", headers=auth(body["token"])).json()
    assert me["label"] == "op@x"
    assert me["roles"] == {"1": "operator"}
    assert me["blocks"] == {"1": ["b7"]}


def test_login_upgrades_weak_hash(ana, farm_db):
    db, _ = farm_db
    login(ana)
    with db.transaction() as s:
        assert s.scalar(select(UserRow.password_hash).where(UserRow.email == "op@x")).startswith("scrypt$16384$")


@pytest.mark.parametrize(("email", "password"), [("op@x", "wrong-password"), ("nobody@x", PASSWORD)])
def test_bad_login_is_vague_and_audited(ana, farm_db, email, password):
    r = login(ana, email, password)
    assert r.status_code == 401
    assert r.json()["detail"] == "email or password not accepted"
    db, _ = farm_db
    with db.transaction() as s:
        assert s.scalar(select(AuditRow.action)) == "session.failed"


def test_login_rate_limited(farm_db):
    db, _ = farm_db
    client = TestClient(create_app(Settings(secret_key=SECRET, api={"push_burst": 6}), db, clock=lambda: NOW))
    codes = [login(client, password="nope").status_code for _ in range(3)]
    assert codes == [401, 401, 429]


def test_logout_revokes_login_token(ana):
    tok = login(ana).json()["token"]
    assert ana.delete("/session", headers=auth(tok)).status_code == 204
    assert ana.get("/session/me", headers=auth(tok)).status_code == 401


def test_session_token_expires(ana, farm_db):
    db, _ = farm_db
    login(ana)
    with db.transaction() as s:
        row = s.scalar(select(ApiTokenRow).where(ApiTokenRow.label == "login"))
        assert row.expires_at == NOW + timedelta(hours=12)


def test_change_password_revokes_sessions(ana):
    tok = login(ana).json()["token"]
    bad = ana.put("/session/password", json={"current": "nope", "new": "x" * 12}, headers=auth(tok))
    assert bad.status_code == 403
    ok = ana.put("/session/password", json={"current": PASSWORD, "new": "frost-free-2026"}, headers=auth(tok))
    assert ok.status_code == 204
    assert ana.get("/session/me", headers=auth(tok)).status_code == 401
    assert login(ana, password="frost-free-2026").status_code == 200


def test_device_tokens_have_no_password(env):
    client, _, p = env
    r = client.put("/session/password", json={"current": "x" * 10, "new": "y" * 12}, headers=auth(p["station"]))
    assert r.status_code == 403


def test_cli_emails_are_lowercased(cli):
    cli("user", "add", "Rosa@Example.org", "--name", "Rosa")
    assert "is viewer on" in cli("user", "grant", "ROSA@example.org", "1", "viewer").output


def test_personal_tokens(ana):
    tok = login(ana).json()["token"]
    r = ana.post("/session/tokens", json={"label": "phone", "scopes": ["view", "ack_alert"], "days": 30},
                 headers=auth(tok))
    assert r.status_code == 201
    phone = r.json()["token"]
    listed = ana.get("/session/tokens", headers=auth(tok)).json()
    assert {t["label"] for t in listed} == {"login", "phone", "t"}
    assert all("token" not in t for t in listed)
    assert [t["label"] for t in listed if t["current"]] == ["login"]
    assert not any(t["expired"] for t in listed)
    me = ana.get("/session/me", headers=auth(phone)).json()
    assert me["label"] == "op@x"
    phone_id = next(t["id"] for t in listed if t["label"] == "phone")
    assert ana.delete(f"/session/tokens/{phone_id}", headers=auth(tok)).status_code == 204
    assert ana.get("/session/me", headers=auth(phone)).status_code == 401
    assert ana.delete(f"/session/tokens/{phone_id + 999}", headers=auth(tok)).status_code == 404


def test_personal_token_rules(ana, env):
    _, _, p = env
    tok = login(ana).json()["token"]
    bad = ana.post("/session/tokens", json={"label": "x", "scopes": ["fly"]}, headers=auth(tok))
    assert bad.status_code == 422
    device = ana.post("/session/tokens", json={"label": "x"}, headers=auth(p["station"]))
    assert device.status_code == 403
    for i in range(8):
        ana.post("/session/tokens", json={"label": f"t{i}"}, headers=auth(tok))
    assert ana.post("/session/tokens", json={"label": "one more"}, headers=auth(tok)).status_code == 409


def test_cannot_drop_someone_elses_token(ana, env):
    _, _, p = env
    tok = login(ana).json()["token"]
    other = ana.get("/session/tokens", headers=auth(p["owner"])).json()[0]["id"]
    assert ana.delete(f"/session/tokens/{other}", headers=auth(tok)).status_code == 404
