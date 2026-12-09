from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from budline.db import readings as repo
from budline.db import sync_farm
from budline.db.models import QcIssueRow, ReadingRow
from budline.ingest import HealthStatus, IngestError, ingest_file, ingest_readings, station_health
from budline.stations import Reading

PACIFIC = ZoneInfo("America/Los_Angeles")
LOGGERS = Path(__file__).parent / "fixtures" / "loggers"
T0 = datetime(2025, 4, 12, 8, 0, tzinfo=UTC)
NOW = T0 + timedelta(hours=1)


@pytest.fixture
def farm_db(db, hillside_farm):
    with db.transaction() as s:
        farm_id = sync_farm(s, hillside_farm).farm_id
    return db, farm_id


def rd(minutes, temp, station="nw-tower", **kw):
    return Reading(station, T0 + timedelta(minutes=minutes), air_temp_c=temp, **kw)


def stored(s, station):
    return s.scalar(select(func.count()).select_from(ReadingRow).where(ReadingRow.station_id == station.id))


def test_ingest_stores_clean_readings(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        report = ingest_readings(s, st, [rd(0, 1.0), rd(5, 0.8), rd(10, 0.6, battery_v=12.6)], NOW)
        assert (report.received, report.stored, report.rejected) == (3, 3, 0)
        assert st.last_seen_at == T0 + timedelta(minutes=10)
        assert stored(s, st) == 3


def test_ingest_skips_known_and_batch_duplicates(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        ingest_readings(s, st, [rd(0, 1.0), rd(5, 0.8)], NOW)
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        report = ingest_readings(s, st, [rd(5, 0.8), rd(10, 0.7), rd(10, 0.7)], NOW)
        assert report.duplicates == 2
        assert report.stored == 1
        assert report.issues == []


def test_ingest_uses_stored_history_as_spike_baseline(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        ingest_readings(s, st, [rd(0, 1.0), rd(5, 0.9)], NOW)
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        report = ingest_readings(s, st, [rd(10, 9.5, rh_pct=80)], NOW)
        assert report.partial == 1
        assert report.issue_counts() == {"spike": 1}
        row = s.scalar(select(ReadingRow).where(ReadingRow.observed_at == T0 + timedelta(minutes=10)))
        assert row.air_temp_c is None
        assert row.rh_pct == 80
        assert "partial" in row.flags
        assert s.scalar(select(func.count()).select_from(QcIssueRow)) == 1


def test_ingest_rejects_and_wrong_station(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        report = ingest_readings(s, st, [rd(0, 99.0), rd(5, 1.0, station="hilltop"), rd(600, 1.0)], NOW)
        assert report.rejected == 2
        assert report.wrong_station == 1
        assert report.stored == 0
        assert st.last_seen_at is None


def test_ingest_empty_batch(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        assert ingest_readings(s, st, [], NOW).received == 0


def test_ingest_toa5_file_through_station_format(farm_db):
    db, farm_id = farm_db
    text = (LOGGERS / "orchard_tower_toa5.dat").read_text()
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        parsed, report = ingest_file(s, st, text, PACIFIC, datetime(2025, 4, 13, tzinfo=UTC))
        assert parsed.ok
        assert report.stored == 5
        rows = repo.readings_between(s, st, datetime(2025, 4, 12, tzinfo=UTC), datetime(2025, 4, 13, tzinfo=UTC))
        assert rows[0].upper_temp_c == pytest.approx(3.11)
        assert s.scalar(select(ReadingRow.source).limit(1)) == "toa5"


def test_ingest_file_unknown_format(farm_db, hillside_farm):
    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        st.format = "push"
        with pytest.raises(IngestError):
            ingest_file(s, st, "a,b\n1,2\n", PACIFIC, NOW)


def test_series_for_groups_by_station(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        a = repo.station_by_code(s, farm_id, "nw-tower")
        b = repo.station_by_code(s, farm_id, "hilltop")
        ingest_readings(s, a, [rd(0, 1.0), rd(5, 0.9)], NOW)
        ingest_readings(s, b, [rd(0, 2.0, station="hilltop")], NOW)
        got = repo.series_for(s, farm_id, ["nw-tower", "hilltop", "ghost"], T0, NOW)
        assert {k: len(v) for k, v in got.items()} == {"nw-tower": 2, "hilltop": 1}
        assert repo.series_for(s, farm_id, [], T0, NOW) == {}
        assert repo.latest_reading_time(s, a) == T0 + timedelta(minutes=5)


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


def test_report_merge():
    from budline.ingest import IngestReport

    a = IngestReport("s", received=2, stored=1)
    b = IngestReport("s", received=3, stored=3, duplicates=1)
    assert a.merge(b).received == 5
    assert a.stored == 4
    assert a.duplicates == 1


def test_health_policy_from_settings_shares_battery_threshold():
    from budline.config import Settings
    from budline.ingest import HealthPolicy
    from budline.stations.qc import QcConfig

    settings = Settings(qc={"low_battery_v": 12.0, "offline_minutes": 60}, stale_station_minutes=5)
    policy = HealthPolicy.from_settings(settings)
    assert policy.low_battery_v == QcConfig.from_settings(settings).low_battery_v == 12.0
    assert policy.status(timedelta(minutes=10), 12.5) is HealthStatus.STALE
    assert policy.status(timedelta(minutes=90), 12.5) is HealthStatus.OFFLINE
    assert policy.status(timedelta(minutes=1), 11.9) is HealthStatus.LOW_BATTERY
    assert policy.status(None, None) is HealthStatus.NEVER_SEEN


def test_qc_overrides_from_settings():
    from budline.config import Settings
    from budline.stations.qc import QcConfig

    cfg = QcConfig.from_settings(Settings(qc={"overrides": {"air_temp_c": {"max_step": 3.0}}}))
    assert cfg.fields["air_temp_c"].max_step == 3.0
    assert cfg.step_window == timedelta(minutes=20)
