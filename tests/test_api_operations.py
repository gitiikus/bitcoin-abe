from datetime import timedelta

import pytest

from budline.alerts import AlertKind, Signal, reconcile
from budline.api.routers.hooks import signature
from budline.db.models import ContactRow
from budline.engine import RiskLevel
from tests.api_support import HOOK_SECRET, NOW


def url(farm_id, block="b7", rest=""):
    return f"/farms/{farm_id}/blocks/{block}{rest}"


def test_start_stop_run(env, api):
    _, farm_id, _ = env
    r = api.post(url(farm_id, rest="/equipment/wm-3/start"), "operator")
    assert r.status_code == 201
    assert r.json()["started_by"] == "op@x"
    again = api.post(url(farm_id, rest="/equipment/wm-3/start"), "operator")
    assert again.status_code == 409
    stop = api.post(url(farm_id, rest="/equipment/wm-3/stop"), "operator", json={"reason": "sun up"})
    assert stop.json()["stop_reason"] == "sun up"
    assert api.post(url(farm_id, rest="/equipment/wm-3/stop"), "operator", json={}).status_code == 409
    runs = api.get(url(farm_id, rest="/runs"), "owner").json()
    assert [(r["equipment"], r["stopped_at"] is not None) for r in runs] == [("wm-3", True)]


def test_operator_limited_to_own_block(env, api):
    _, farm_id, _ = env
    r = api.post(url(farm_id, "c2", "/equipment/c2-stacks/start"), "operator")
    assert r.status_code == 404
    r = api.post(url(farm_id, "c2", "/equipment/c2-stacks/start"), "viewer")
    assert r.status_code == 403


def test_unknown_equipment_and_block(env, api):
    _, farm_id, _ = env
    assert api.post(url(farm_id, rest="/equipment/nope/start"), "owner").status_code == 404
    assert api.get(url(farm_id, "zz", "/runs"), "owner").status_code == 404


def test_out_of_service_stops_and_blocks_runs(env, api):
    _, farm_id, _ = env
    api.post(url(farm_id, rest="/equipment/z7a/start"), "operator")
    r = api.put(url(farm_id, rest="/equipment/z7a/service"), "operator", json={"out_of_service": True})
    assert r.status_code == 403
    r = api.put(url(farm_id, rest="/equipment/z7a/service"), "manager", json={"out_of_service": True})
    assert r.status_code == 204
    runs = api.get(url(farm_id, rest="/runs"), "owner").json()
    assert runs[0]["stop_reason"] == "taken out of service"
    assert api.post(url(farm_id, rest="/equipment/z7a/start"), "operator").status_code == 409


def test_record_stage_validation(env, api):
    _, farm_id, _ = env
    ok = api.post(url(farm_id, rest="/stages"), "operator", json={"stage": "first_pink", "progress": 0.3})
    assert ok.status_code == 201
    assert ok.json()["observer"] == "op@x"
    bad = api.post(url(farm_id, rest="/stages"), "operator", json={"stage": "popcorn"})
    assert bad.status_code == 422
    assert "first_pink" in bad.json()["detail"]
    back = api.post(url(farm_id, rest="/stages"), "operator", json={"stage": "green_tip"})
    assert back.status_code == 409
    future = (NOW + timedelta(hours=2)).isoformat()
    fut = api.post(url(farm_id, rest="/stages"), "operator", json={"stage": "full_bloom", "observed_at": future})
    assert fut.status_code == 422
    history = api.get(url(farm_id, rest="/stages"), "owner").json()
    assert [h["stage"] for h in history] == ["first_pink"]


def test_older_observation_may_be_earlier_stage(env, api):
    _, farm_id, _ = env
    api.post(url(farm_id, rest="/stages"), "operator", json={"stage": "first_pink"})
    earlier = (NOW - timedelta(days=5)).isoformat()
    r = api.post(url(farm_id, rest="/stages"), "operator", json={"stage": "green_tip", "observed_at": earlier})
    assert r.status_code == 201


def test_viewer_cannot_record_stage(env, api):
    _, farm_id, _ = env
    r = api.post(url(farm_id, "c2", "/stages"), "viewer", json={"stage": "first_white"})
    assert r.status_code == 403


@pytest.fixture
def alert_with_contact(env, farm_db):
    client, farm_id, p = env
    db, _ = farm_db
    with db.transaction() as s:
        s.add(ContactRow(farm_id=farm_id, name="Ana", phone="+15095550101"))
        s.flush()
        out = reconcile(s, farm_id, [Signal("block:b7", AlertKind.FROST, RiskLevel.WARNING, "cold", "b7")], NOW)
        return client, out[0].alert.id


def _post_sms(client, body, secret=HOOK_SECRET):
    raw = body.encode()
    return client.post("/hooks/sms", content=raw, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Budline-Signature": signature(secret, raw),
    })


def test_inbound_sms_ack(alert_with_contact):
    client, alert_id = alert_with_contact
    r = _post_sms(client, f"From=%2B15095550101&Body=ACK+{alert_id}")
    assert r.status_code == 200
    assert "acknowledged" in r.text


def test_inbound_sms_bad_signature(alert_with_contact):
    client, alert_id = alert_with_contact
    assert _post_sms(client, f"From=%2B15095550101&Body=ACK+{alert_id}", secret="wrong").status_code == 401
    assert _post_sms(client, "Body=ACK+1").status_code == 422


def test_inbound_sms_disabled_without_secret(farm_db):
    from fastapi.testclient import TestClient

    from budline.api.app import create_app
    from budline.config import Settings

    db, _ = farm_db
    client = TestClient(create_app(Settings(secret_key="x" * 32), db, clock=lambda: NOW))
    assert client.post("/hooks/sms", content=b"From=1&Body=ACK+1").status_code == 404
