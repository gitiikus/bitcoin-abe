from datetime import timedelta

import pytest
from sqlalchemy import func, select

from budline import calibration
from budline.config import Settings
from budline.db import readings as repo
from budline.db.models import CalibrationRow, ReadingRow
from budline.ingest import ingest_readings
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import PURGE_JOBS, build_registry
from budline.retention import thin_station
from budline.stations import Reading
from tests.api_support import NOW, auth
from tests.factories import MORNING_8, tower_reading

T0 = MORNING_8
rd = tower_reading




def test_calibrations_follow_effective_dates():
    rows = [
        CalibrationRow(field="air_temp_c", offset=-0.3, effective_from=T0),
        CalibrationRow(field="air_temp_c", offset=0.2, effective_from=T0 + timedelta(hours=2)),
    ]
    cal = calibration.Calibrations(rows)
    assert cal.offset("air_temp_c", T0 - timedelta(minutes=1)) == 0.0
    assert cal.offset("air_temp_c", T0 + timedelta(hours=1)) == -0.3
    assert cal.offset("air_temp_c", T0 + timedelta(hours=3)) == 0.2
    assert cal.offset("rh_pct", T0) == 0.0
    fixed = cal.apply(rd(30, 1.0, rh_pct=80))
    assert fixed.air_temp_c == pytest.approx(0.7)
    assert fixed.rh_pct == 80
    assert "calibrated" in fixed.flags
    untouched = cal.apply(Reading("nw-tower", T0 + timedelta(minutes=5), rh_pct=80))
    assert untouched.flags == frozenset()
    assert not calibration.Calibrations([])


@pytest.mark.parametrize(("field", "offset"), [("battery_v", 0.1), ("air_temp_c", 7.0), ("soil", 0.1)])
def test_set_offset_rejects(farm_db, field, offset):
    db, farm_id = farm_db
    with db.transaction() as s:
        with pytest.raises(ValueError):
            calibration.set_offset(s, repo.station_by_code(s, farm_id, "nw-tower"), field, offset, T0, "ana")


def test_ingest_applies_calibration(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        calibration.set_offset(s, st, "air_temp_c", -0.4, T0 + timedelta(minutes=5), "ana", "swapped shield")
        ingest_readings(s, st, [rd(0, 1.0), rd(10, 1.0)], T0 + timedelta(hours=1))
        temps = [r.air_temp_c for r in repo.readings_between(s, st, T0, T0 + timedelta(hours=1))]
    assert temps == [pytest.approx(1.0), pytest.approx(0.6)]


def test_thin_keeps_coldest_per_bucket(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        rows = [rd(i * 5, 3.0 - (i % 6) * 0.1) for i in range(24)]
        rows.append(Reading("nw-tower", T0 + timedelta(hours=3), rh_pct=80))
        ingest_readings(s, st, rows, T0 + timedelta(days=1))
        rep = thin_station(s, st, T0 + timedelta(hours=4), timedelta(minutes=30))
        left = repo.readings_between(s, st, T0, T0 + timedelta(hours=4))
    assert (rep.kept, rep.removed) == (5, 20)
    assert [r.air_temp_c for r in left[:4]] == [pytest.approx(2.5)] * 4
    assert left[-1].rh_pct == 80


def test_purge_job_thins_old_readings(farm_db):
    db, farm_id = farm_db
    now = T0 + timedelta(days=100)
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        ingest_readings(s, st, [rd(i * 5, 1.0 + i * 0.01) for i in range(12)], T0 + timedelta(hours=2))
        enqueue(s, PURGE_JOBS, {}, now=now)
    Worker(db, build_registry(), clock=lambda: now, settings=Settings(retention={"raw_days": 30})).drain()
    with db.transaction() as s:
        assert s.scalar(select(func.count()).select_from(ReadingRow)) == 2


def test_calibration_api(env):
    client, farm_id, p = env
    url = f"/farms/{farm_id}/stations/nw-tower/calibration"
    r = client.post(url, json={"field": "air_temp_c", "offset": -0.25, "note": "new shield"},
                    headers=auth(p["manager"]))
    assert r.status_code == 201
    assert r.json()["set_by"] == "manager@x"
    assert client.post(url, json={"field": "air_temp_c", "offset": 9}, headers=auth(p["manager"])).status_code == 422
    assert client.post(url, json={"field": "air_temp_c", "offset": 0.1}, headers=auth(p["operator"])).status_code == 403
    history = client.get(url, headers=auth(p["viewer"])).json()
    assert [(h["field"], h["offset"]) for h in history] == [("air_temp_c", -0.25)]
    assert client.get(f"/farms/{farm_id}/stations/ghost/calibration", headers=auth(p["owner"])).status_code == 404
    _ = NOW
