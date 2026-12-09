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


def test_farm_listing_only_shows_memberships(env, api):
    client, farm_id, p = env
    r = api.get("/farms", "viewer")
    assert [f["id"] for f in r.json()] == [farm_id]
    assert api.get(f"/farms/{p['other_farm']}", "owner").status_code == 404
    assert api.get(f"/farms/{farm_id}", "owner").json()["name"] == "Hillside Orchards"


def test_blocks_filtered_by_scope(env, db, api):
    client, farm_id, p = env
    with db.transaction() as s:
        pk = s.scalar(select(BlockRow.id).where(BlockRow.code == "b7"))
        s.add(AssessmentRow(block_id=pk, evaluated_at=NOW, level=3, canopy_temp_c=-1.9, t10_c=-2.2,
                            projected_min_c=-3.0, payload={"stage": "full_bloom", "decisions": {}}))
    owner = api.get(f"/farms/{farm_id}/blocks", "owner").json()
    assert [b["code"] for b in owner] == ["b7", "c2"]
    assert owner[0]["latest"]["level"] == "critical"
    assert owner[0]["latest"]["stage"] == "full_bloom"
    assert owner[1]["latest"] is None
    op = api.get(f"/farms/{farm_id}/blocks", "operator").json()
    assert [b["code"] for b in op] == ["b7"]


def test_station_push_and_read_back(env, api):
    client, farm_id, p = env
    body = {"readings": [
        {"observed_at": "2025-04-13T09:50:00+00:00", "air_temp_c": 0.4, "rh_pct": 88},
        {"observed_at": "2025-04-13T09:55:00+00:00", "air_temp_c": 0.1, "upper_temp_c": 2.6},
        {"observed_at": "2025-04-13T09:55:00+00:00", "air_temp_c": 0.1},
    ]}
    r = api.post(f"/farms/{farm_id}/stations/nw-tower/readings", "station", json=body)
    assert r.status_code == 202
    assert r.json()["stored"] == 2
    assert r.json()["duplicates"] == 1
    got = api.get(f"/farms/{farm_id}/stations/nw-tower/readings", "viewer").json()
    assert [g["air_temp_c"] for g in got] == [0.4, 0.1]
    assert got[1]["upper_temp_c"] == 2.6


def test_station_token_cannot_push_elsewhere_or_read(env, api):
    client, farm_id, p = env
    body = {"readings": [{"observed_at": "2025-04-13T09:50:00+00:00", "air_temp_c": 1.0}]}
    r = api.post(f"/farms/{farm_id}/stations/hilltop/readings", "station", json=body)
    assert r.status_code == 403
    assert api.get("/farms", "station").json() == []
    assert api.get(f"/farms/{farm_id}/blocks", "station").status_code == 404


def test_push_validation(env, api):
    client, farm_id, p = env
    url = f"/farms/{farm_id}/stations/nw-tower/readings"
    assert api.post(url, "owner", json={"readings": []}).status_code == 422
    naive = {"readings": [{"observed_at": "2025-04-13T09:50:00", "air_temp_c": 1}]}
    assert api.post(url, "owner", json=naive).status_code == 422
    extra = {"readings": [{"observed_at": "2025-04-13T09:50:00Z", "soil": 1}]}
    assert api.post(url, "owner", json=extra).status_code == 422
    assert client.post(f"/farms/{farm_id}/stations/ghost/readings",
                       json={"readings": [{"observed_at": "2025-04-13T09:50:00Z"}]},
                       headers=auth(p["owner"])).status_code == 404


def test_viewer_cannot_push(env, api):
    client, farm_id, p = env
    body = {"readings": [{"observed_at": "2025-04-13T09:50:00Z", "air_temp_c": 1.0}]}
    r = api.post(f"/farms/{farm_id}/stations/nw-tower/readings", "viewer", json=body)
    assert r.status_code == 403


def test_reading_window_limits(env, api):
    client, farm_id, p = env
    base = f"/farms/{farm_id}/stations/nw-tower/readings"
    r = api.get(base, "owner", params={"since": "2025-03-01T00:00:00Z"})
    assert r.status_code == 422
    r = api.get(base, "owner", params={"since": "2025-04-13T00:00:00"})
    assert r.status_code == 422


def _alerts(db, farm_id):
    with db.transaction() as s:
        reconcile(s, farm_id, [
            Signal("block:b7", AlertKind.FROST, RiskLevel.WARNING, "b7 cold", "b7"),
            Signal("block:c2", AlertKind.FROST, RiskLevel.CRITICAL, "c2 colder", "c2"),
            Signal("station:hilltop", AlertKind.STATION, RiskLevel.WARNING, "offline"),
        ], NOW - timedelta(minutes=5))


def test_alert_listing_respects_blocks(env, db, api):
    client, farm_id, p = env
    _alerts(db, farm_id)
    owner = {a["subject"] for a in api.get(f"/farms/{farm_id}/alerts", "owner").json()}
    assert owner == {"block:b7", "block:c2", "station:hilltop"}
    op = {a["subject"] for a in api.get(f"/farms/{farm_id}/alerts", "operator").json()}
    assert op == {"block:b7", "station:hilltop"}


def test_ack_rules(env, db, api):
    client, farm_id, p = env
    _alerts(db, farm_id)
    alerts = {a["subject"]: a["id"] for a in api.get(f"/farms/{farm_id}/alerts", "owner").json()}
    r = api.post(f"/alerts/{alerts['block:b7']}/ack", "operator")
    assert r.status_code == 200
    assert r.json()["acknowledged_by"] == "op@x"
    assert api.post(f"/alerts/{alerts['block:c2']}/ack", "operator").status_code == 404
    assert api.post(f"/alerts/{alerts['block:c2']}/ack", "viewer").status_code == 403
    assert api.post("/alerts/9999/ack", "owner").status_code == 404


def test_station_health_endpoint(env, api):
    client, farm_id, p = env
    got = api.get(f"/farms/{farm_id}/stations/health", "viewer").json()
    assert {g["code"]: g["status"] for g in got} == {"hilltop": "never_seen", "nw-tower": "never_seen"}


def test_app_refuses_prod_without_secret(db, api):
    from budline.api.app import create_app
    from budline.config import Settings

    with pytest.raises(RuntimeError, match="secret_key"):
        create_app(Settings(environment="prod"), db)


def test_alert_detail_shows_deliveries_and_masks_for_operators(env, db, api):
    from budline.db.models import ContactRow

    client, farm_id, p = env
    with db.transaction() as s:
        s.add(ContactRow(farm_id=farm_id, name="Ana", phone="+15095550101", email="ana@example.org",
                         webhook_url="https://ops.example.org/hook"))
    _alerts(db, farm_id)
    alerts = {a["subject"]: a["id"] for a in api.get(f"/farms/{farm_id}/alerts", "owner").json()}
    full = api.get(f"/alerts/{alerts['block:b7']}", "owner").json()
    assert full["facts"] == {}
    assert {d["address"] for d in full["deliveries"]} == {
        "+15095550101", "ana@example.org", "https://ops.example.org/hook"}
    masked = api.get(f"/alerts/{alerts['block:b7']}", "operator").json()
    assert {d["address"] for d in masked["deliveries"]} == {"***0101", "a***@example.org", "ops.example.org"}
    assert api.get(f"/alerts/{alerts['block:c2']}", "operator").status_code == 404
    assert api.get("/alerts/9999", "owner").status_code == 404


@pytest.mark.parametrize(
    ("address", "masked"),
    [("+15095550101", "***0101"), ("x@y.org", "x***@y.org"), ("https://a.b/c/d", "a.b"), ("http:", "http:")],
)
def test_mask(address, masked, api):
    from budline.api.routers.alerts import _mask

    assert _mask(address) == masked


def test_farm_summary(env, api, db):
    _, farm_id, _ = env
    with db.transaction() as s:
        for code, level in (("b7", 3), ("c2", 1)):
            pk = s.scalar(select(BlockRow.id).where(BlockRow.code == code))
            s.add(AssessmentRow(block_id=pk, evaluated_at=NOW, level=level, canopy_temp_c=-1.0, t10_c=-2.2,
                                projected_min_c=None, payload={}))
    _alerts(db, farm_id)
    owner = api.get(f"/farms/{farm_id}/summary", "owner").json()
    assert owner["worst"] == "critical"
    assert owner["blocks"] == {"b7": "critical", "c2": "watch"}
    assert (owner["open_alerts"], owner["unacknowledged"]) == (3, 3)
    assert owner["low_supplies"] == []
    viewer = api.get(f"/farms/{farm_id}/summary", "viewer").json()
    assert viewer["blocks"] == {"c2": "watch"}
    assert viewer["worst"] == "watch"
    assert viewer["open_alerts"] == 2
