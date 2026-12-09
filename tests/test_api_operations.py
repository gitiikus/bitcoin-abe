from datetime import timedelta

import pytest

from budline.alerts import AlertKind, Signal, reconcile
from budline.api.routers.hooks import signature
from budline.db.models import ContactRow
from budline.engine import RiskLevel
from tests.api_support import HOOK_SECRET, NOW, auth


def url(farm_id, block="b7", rest=""):
    return f"/farms/{farm_id}/blocks/{block}{rest}"


def test_start_stop_run(env):
    client, farm_id, p = env
    r = client.post(url(farm_id, rest="/equipment/wm-3/start"), headers=auth(p["operator"]))
    assert r.status_code == 201
    assert r.json()["started_by"] == "op@x"
    again = client.post(url(farm_id, rest="/equipment/wm-3/start"), headers=auth(p["operator"]))
    assert again.status_code == 409
    stop = client.post(url(farm_id, rest="/equipment/wm-3/stop"), json={"reason": "sun up"},
                       headers=auth(p["operator"]))
    assert stop.json()["stop_reason"] == "sun up"
    assert client.post(url(farm_id, rest="/equipment/wm-3/stop"), json={},
                       headers=auth(p["operator"])).status_code == 409
    runs = client.get(url(farm_id, rest="/runs"), headers=auth(p["owner"])).json()
    assert [(r["equipment"], r["stopped_at"] is not None) for r in runs] == [("wm-3", True)]


def test_operator_limited_to_own_block(env):
    client, farm_id, p = env
    r = client.post(url(farm_id, "c2", "/equipment/c2-stacks/start"), headers=auth(p["operator"]))
    assert r.status_code == 404
    r = client.post(url(farm_id, "c2", "/equipment/c2-stacks/start"), headers=auth(p["viewer"]))
    assert r.status_code == 403


def test_unknown_equipment_and_block(env):
    client, farm_id, p = env
    assert client.post(url(farm_id, rest="/equipment/nope/start"), headers=auth(p["owner"])).status_code == 404
    assert client.get(url(farm_id, "zz", "/runs"), headers=auth(p["owner"])).status_code == 404


def test_out_of_service_stops_and_blocks_runs(env):
    client, farm_id, p = env
    client.post(url(farm_id, rest="/equipment/z7a/start"), headers=auth(p["operator"]))
    r = client.put(url(farm_id, rest="/equipment/z7a/service"), json={"out_of_service": True},
                   headers=auth(p["operator"]))
    assert r.status_code == 403
    r = client.put(url(farm_id, rest="/equipment/z7a/service"), json={"out_of_service": True},
                   headers=auth(p["manager"]))
    assert r.status_code == 204
    runs = client.get(url(farm_id, rest="/runs"), headers=auth(p["owner"])).json()
    assert runs[0]["stop_reason"] == "taken out of service"
    assert client.post(url(farm_id, rest="/equipment/z7a/start"),
                       headers=auth(p["operator"])).status_code == 409


def test_record_stage_validation(env):
    client, farm_id, p = env
    ok = client.post(url(farm_id, rest="/stages"), json={"stage": "first_pink", "progress": 0.3},
                     headers=auth(p["operator"]))
    assert ok.status_code == 201
    assert ok.json()["observer"] == "op@x"
    bad = client.post(url(farm_id, rest="/stages"), json={"stage": "popcorn"}, headers=auth(p["operator"]))
    assert bad.status_code == 422
    assert "first_pink" in bad.json()["detail"]
    back = client.post(url(farm_id, rest="/stages"), json={"stage": "green_tip"}, headers=auth(p["operator"]))
    assert back.status_code == 409
    future = (NOW + timedelta(hours=2)).isoformat()
    fut = client.post(url(farm_id, rest="/stages"), json={"stage": "full_bloom", "observed_at": future},
                      headers=auth(p["operator"]))
    assert fut.status_code == 422
    history = client.get(url(farm_id, rest="/stages"), headers=auth(p["owner"])).json()
    assert [h["stage"] for h in history] == ["first_pink"]


def test_older_observation_may_be_earlier_stage(env):
    client, farm_id, p = env
    client.post(url(farm_id, rest="/stages"), json={"stage": "first_pink"}, headers=auth(p["operator"]))
    earlier = (NOW - timedelta(days=5)).isoformat()
    r = client.post(url(farm_id, rest="/stages"), json={"stage": "green_tip", "observed_at": earlier},
                    headers=auth(p["operator"]))
    assert r.status_code == 201


def test_viewer_cannot_record_stage(env):
    client, farm_id, p = env
    r = client.post(url(farm_id, "c2", "/stages"), json={"stage": "first_white"}, headers=auth(p["viewer"]))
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
