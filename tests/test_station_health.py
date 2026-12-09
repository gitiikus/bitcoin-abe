from datetime import UTC, datetime, timedelta

import pytest

from budline.config import Settings
from budline.db import readings as repo
from budline.db import sync_farm
from budline.ingest import ingest_readings
from budline.stations import Reading
from budline.stations.health import HealthPolicy, HealthStatus, station_health
from budline.stations.qc import QcConfig

T0 = datetime(2025, 4, 12, 8, 0, tzinfo=UTC)
NOW = T0 + timedelta(hours=1)


@pytest.fixture
def farm_db(db, hillside_farm):
    with db.transaction() as s:
        farm_id = sync_farm(s, hillside_farm).farm_id
    return db, farm_id


def rd(minutes, temp, station="nw-tower", **kw):
    return Reading(station, T0 + timedelta(minutes=minutes), air_temp_c=temp, **kw)


def test_station_health(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        a = repo.station_by_code(s, farm_id, "nw-tower")
        ingest_readings(s, a, [rd(0, 1.0, battery_v=11.4), rd(5, 99.0)], NOW)
        health = {h.code: h for h in station_health(s, farm_id, T0 + timedelta(minutes=10))}
        assert health["nw-tower"].status is HealthStatus.LOW_BATTERY
        assert health["nw-tower"].issues_24h == 2
        assert health["nw-tower"].rejects_24h == 1
        assert health["hilltop"].status is HealthStatus.NEVER_SEEN
        later = {h.code: h for h in station_health(s, farm_id, T0 + timedelta(minutes=45))}
        assert later["nw-tower"].status is HealthStatus.STALE
        assert later["nw-tower"].minutes_silent == 45
        much_later = {h.code: h for h in station_health(s, farm_id, T0 + timedelta(hours=5))}
        assert much_later["nw-tower"].status is HealthStatus.OFFLINE
        assert much_later["nw-tower"].battery_v is None


def test_health_policy_from_settings_shares_battery_threshold():
    settings = Settings(qc={"low_battery_v": 12.0, "offline_minutes": 60}, stale_station_minutes=5)
    policy = HealthPolicy.from_settings(settings)
    assert policy.low_battery_v == QcConfig.from_settings(settings).low_battery_v == 12.0
    assert policy.status(timedelta(minutes=10), 12.5) is HealthStatus.STALE
    assert policy.status(timedelta(minutes=90), 12.5) is HealthStatus.OFFLINE
    assert policy.status(timedelta(minutes=1), 11.9) is HealthStatus.LOW_BATTERY
    assert policy.status(None, None) is HealthStatus.NEVER_SEEN
