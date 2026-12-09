from datetime import timedelta

import pytest
from sqlalchemy import select

from budline.alerts import AlertKind, Signal, reconcile
from budline.db.models import AssessmentRow, BlockRow
from budline.engine import RiskLevel
from tests.api_support import NOW, auth


def test_health_is_public(env):
    client, _, _ = env
    assert client.get("/health").json()["ok"] is True


@pytest.mark.parametrize("header", [{}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic abc"}])
def test_auth_required(env, header):
    client, _, _ = env
    r = client.get("/farms", headers=header)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


def test_farm_listing_only_shows_memberships(env):
    client, farm_id, p = env
    r = client.get("/farms", headers=auth(p["viewer"]))
    assert [f["id"] for f in r.json()] == [farm_id]
    assert client.get(f"/farms/{p['other_farm']}", headers=auth(p["owner"])).status_code == 404
    assert client.get(f"/farms/{farm_id}", headers=auth(p["owner"])).json()["name"] == "Hillside Orchards"


def test_blocks_filtered_by_scope(env, db):
    client, farm_id, p = env
    with db.transaction() as s:
        pk = s.scalar(select(BlockRow.id).where(BlockRow.code == "b7"))
        s.add(AssessmentRow(block_id=pk, evaluated_at=NOW, level=3, canopy_temp_c=-1.9, t10_c=-2.2,
                            projected_min_c=-3.0, payload={"stage": "full_bloom", "decisions": {}}))
    owner = client.get(f"/farms/{farm_id}/blocks", headers=auth(p["owner"])).json()
    assert [b["code"] for b in owner] == ["b7", "c2"]
    assert owner[0]["latest"]["level"] == "critical"
    assert owner[0]["latest"]["stage"] == "full_bloom"
    assert owner[1]["latest"] is None
    op = client.get(f"/farms/{farm_id}/blocks", headers=auth(p["operator"])).json()
    assert [b["code"] for b in op] == ["b7"]


def test_station_push_and_read_back(env):
    client, farm_id, p = env
    body = {"readings": [
        {"observed_at": "2025-04-13T09:50:00+00:00", "air_temp_c": 0.4, "rh_pct": 88},
        {"observed_at": "2025-04-13T09:55:00+00:00", "air_temp_c": 0.1, "upper_temp_c": 2.6},
        {"observed_at": "2025-04-13T09:55:00+00:00", "air_temp_c": 0.1},
    ]}
    r = client.post(f"/farms/{farm_id}/stations/nw-tower/readings", json=body, headers=auth(p["station"]))
    assert r.status_code == 202
    assert r.json()["stored"] == 2
    assert r.json()["duplicates"] == 1
    got = client.get(f"/farms/{farm_id}/stations/nw-tower/readings", headers=auth(p["viewer"])).json()
    assert [g["air_temp_c"] for g in got] == [0.4, 0.1]
    assert got[1]["upper_temp_c"] == 2.6


def test_station_token_cannot_push_elsewhere_or_read(env):
    client, farm_id, p = env
    body = {"readings": [{"observed_at": "2025-04-13T09:50:00+00:00", "air_temp_c": 1.0}]}
    r = client.post(f"/farms/{farm_id}/stations/hilltop/readings", json=body, headers=auth(p["station"]))
    assert r.status_code == 403
    assert client.get("/farms", headers=auth(p["station"])).json() == []
    assert client.get(f"/farms/{farm_id}/blocks", headers=auth(p["station"])).status_code == 404


def test_push_validation(env):
    client, farm_id, p = env
    url = f"/farms/{farm_id}/stations/nw-tower/readings"
    assert client.post(url, json={"readings": []}, headers=auth(p["owner"])).status_code == 422
    naive = {"readings": [{"observed_at": "2025-04-13T09:50:00", "air_temp_c": 1}]}
    assert client.post(url, json=naive, headers=auth(p["owner"])).status_code == 422
    extra = {"readings": [{"observed_at": "2025-04-13T09:50:00Z", "soil": 1}]}
    assert client.post(url, json=extra, headers=auth(p["owner"])).status_code == 422
    assert client.post(f"/farms/{farm_id}/stations/ghost/readings",
                       json={"readings": [{"observed_at": "2025-04-13T09:50:00Z"}]},
                       headers=auth(p["owner"])).status_code == 404


def test_viewer_cannot_push(env):
    client, farm_id, p = env
    body = {"readings": [{"observed_at": "2025-04-13T09:50:00Z", "air_temp_c": 1.0}]}
    r = client.post(f"/farms/{farm_id}/stations/nw-tower/readings", json=body, headers=auth(p["viewer"]))
    assert r.status_code == 403


def test_reading_window_limits(env):
    client, farm_id, p = env
    base = f"/farms/{farm_id}/stations/nw-tower/readings"
    r = client.get(base, params={"since": "2025-03-01T00:00:00Z"}, headers=auth(p["owner"]))
    assert r.status_code == 422
    r = client.get(base, params={"since": "2025-04-13T00:00:00"}, headers=auth(p["owner"]))
    assert r.status_code == 422


def _alerts(db, farm_id):
    with db.transaction() as s:
        reconcile(s, farm_id, [
            Signal("block:b7", AlertKind.FROST, RiskLevel.WARNING, "b7 cold", "b7"),
            Signal("block:c2", AlertKind.FROST, RiskLevel.CRITICAL, "c2 colder", "c2"),
            Signal("station:hilltop", AlertKind.STATION, RiskLevel.WARNING, "offline"),
        ], NOW - timedelta(minutes=5))


def test_alert_listing_respects_blocks(env, db):
    client, farm_id, p = env
    _alerts(db, farm_id)
    owner = {a["subject"] for a in client.get(f"/farms/{farm_id}/alerts", headers=auth(p["owner"])).json()}
    assert owner == {"block:b7", "block:c2", "station:hilltop"}
    op = {a["subject"] for a in client.get(f"/farms/{farm_id}/alerts", headers=auth(p["operator"])).json()}
    assert op == {"block:b7", "station:hilltop"}


def test_ack_rules(env, db):
    client, farm_id, p = env
    _alerts(db, farm_id)
    alerts = {a["subject"]: a["id"] for a in client.get(f"/farms/{farm_id}/alerts", headers=auth(p["owner"])).json()}
    r = client.post(f"/alerts/{alerts['block:b7']}/ack", headers=auth(p["operator"]))
    assert r.status_code == 200
    assert r.json()["acknowledged_by"] == "op@x"
    assert client.post(f"/alerts/{alerts['block:c2']}/ack", headers=auth(p["operator"])).status_code == 404
    assert client.post(f"/alerts/{alerts['block:c2']}/ack", headers=auth(p["viewer"])).status_code == 403
    assert client.post("/alerts/9999/ack", headers=auth(p["owner"])).status_code == 404


def test_station_health_endpoint(env):
    client, farm_id, p = env
    got = client.get(f"/farms/{farm_id}/stations/health", headers=auth(p["viewer"])).json()
    assert {g["code"]: g["status"] for g in got} == {"hilltop": "never_seen", "nw-tower": "never_seen"}


def test_app_refuses_prod_without_secret(db):
    from budline.api.app import create_app
    from budline.config import Settings

    with pytest.raises(RuntimeError, match="secret_key"):
        create_app(Settings(environment="prod"), db)


def test_alert_detail_shows_deliveries_and_masks_for_operators(env, db):
    from budline.db.models import ContactRow

    client, farm_id, p = env
    with db.transaction() as s:
        s.add(ContactRow(farm_id=farm_id, name="Ana", phone="+15095550101", email="ana@example.org",
                         webhook_url="https://ops.example.org/hook"))
    _alerts(db, farm_id)
    alerts = {a["subject"]: a["id"] for a in client.get(f"/farms/{farm_id}/alerts", headers=auth(p["owner"])).json()}
    full = client.get(f"/alerts/{alerts['block:b7']}", headers=auth(p["owner"])).json()
    assert full["facts"] == {}
    assert {d["address"] for d in full["deliveries"]} == {
        "+15095550101", "ana@example.org", "https://ops.example.org/hook"}
    masked = client.get(f"/alerts/{alerts['block:b7']}", headers=auth(p["operator"])).json()
    assert {d["address"] for d in masked["deliveries"]} == {"***0101", "a***@example.org", "ops.example.org"}
    assert client.get(f"/alerts/{alerts['block:c2']}", headers=auth(p["operator"])).status_code == 404
    assert client.get("/alerts/9999", headers=auth(p["owner"])).status_code == 404


@pytest.mark.parametrize(
    ("address", "masked"),
    [("+15095550101", "***0101"), ("x@y.org", "x***@y.org"), ("https://a.b/c/d", "a.b"), ("http:", "http:")],
)
def test_mask(address, masked):
    from budline.api.routers.alerts import _mask

    assert _mask(address) == masked
