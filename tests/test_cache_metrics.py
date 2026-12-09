from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from budline.api.app import create_app
from budline.auth import tokens
from budline.cache import RateLimiter, TtlCache
from budline.config import Settings
from budline.db.models import AssessmentRow, BlockRow, UserRow
from tests.api_support import NOW, SECRET, auth


class Tick:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_ttl_cache_expiry_and_lru():
    clock = Tick()
    c = TtlCache(max_entries=2, ttl_s=10, clock=clock)
    c.put("a", 1)
    c.put("b", 2)
    assert c.get("a") == 1
    c.put("c", 3)
    assert c.get("b") is None
    assert c.stats.evictions == 1
    clock.t = 11
    assert c.get("a") is None
    assert len(c) == 1
    assert c.stats.hits == 1


def test_get_or_set_calls_once():
    calls = []
    c = TtlCache()
    for _ in range(3):
        assert c.get_or_set("k", lambda: calls.append(1) or "v") == "v"
    assert calls == [1]


def test_invalidate_by_prefix():
    c = TtlCache()
    c.put(("health", 1, "a"), 1)
    c.put(("health", 2, "a"), 2)
    c.put("plain", 3)
    assert c.invalidate(("health", 1)) == 1
    assert c.get(("health", 2, "a")) == 2
    assert c.invalidate() == 2


def test_cache_validation():
    with pytest.raises(ValueError):
        TtlCache(max_entries=0)
    with pytest.raises(ValueError):
        RateLimiter(0, 1)


def test_rate_limiter_refills():
    clock = Tick()
    rl = RateLimiter(rate_per_s=1, burst=2, clock=clock)
    assert rl.allow("x") == 0
    assert rl.allow("x") == 0
    assert rl.allow("x") == pytest.approx(1.0)
    assert rl.allow("y") == 0
    clock.t = 1.5
    assert rl.allow("x") == 0


def test_push_rate_limit(env, farm_db):
    db, _ = farm_db
    _, farm_id, p = env
    client = TestClient(create_app(Settings(secret_key=SECRET, api={"push_burst": 2, "push_per_minute": 1}), db,
                                   clock=lambda: NOW))
    body = {"readings": [{"observed_at": "2025-04-13T09:50:00Z", "air_temp_c": 1.0}]}
    url = f"/farms/{farm_id}/stations/nw-tower/readings"
    codes = [client.post(url, json=body, headers=auth(p["station"])).status_code for _ in range(3)]
    assert codes == [202, 202, 429]
    last = client.post(url, json=body, headers=auth(p["station"]))
    assert int(last.headers["retry-after"]) >= 1


def test_health_cached_until_new_readings(env):
    client, farm_id, p = env
    url = f"/farms/{farm_id}/stations/health"
    first = client.get(url, headers=auth(p["viewer"])).json()
    assert {h["status"] for h in first} == {"never_seen"}
    body = {"readings": [{"observed_at": "2025-04-13T09:59:00Z", "air_temp_c": 1.0}]}
    client.post(f"/farms/{farm_id}/stations/nw-tower/readings", json=body, headers=auth(p["station"]))
    again = {h["code"]: h["status"] for h in client.get(url, headers=auth(p["viewer"])).json()}
    assert again["nw-tower"] == "ok"


def test_metrics_need_admin_unless_public(env, farm_db):
    client, farm_id, p = env
    db, _ = farm_db
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers=auth(p["owner"])).status_code == 403
    with db.transaction() as s:
        admin = UserRow(email="root@x", name="root", is_admin=True)
        s.add(admin)
        s.flush()
        tok = tokens.issue(s, SECRET, "ops", [], user_id=admin.id).plaintext
        pk = s.scalar(select(BlockRow.id).where(BlockRow.code == "b7"))
        s.add(AssessmentRow(block_id=pk, evaluated_at=NOW - timedelta(minutes=4), level=1, canopy_temp_c=2.0,
                            t10_c=-2.2, projected_min_c=None, payload={}))
    client.get("/health")
    text = client.get("/metrics", headers=auth(tok)).text
    assert 'budline_evaluation_age_seconds{farm="Hillside Orchards"} 240' in text
    assert "budline_deliveries_pending 0" in text
    assert 'budline_http_requests{route="/health",status="200"}' in text
    public = TestClient(create_app(Settings(secret_key=SECRET, api={"metrics_public": True}), db, clock=lambda: NOW))
    assert public.get("/metrics").status_code == 200
