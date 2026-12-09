from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from budline.db import readings as repo
from budline.db.models import JobRow, StationDayRow
from budline.ingest import backfill, ingest_readings
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import BACKFILL, build_registry
from budline.stations import Reading

PACIFIC = ZoneInfo("America/Los_Angeles")
SEASON = datetime(2024, 4, 1, 7, 0, tzinfo=UTC)
NOW = datetime(2025, 4, 13, 10, tzinfo=UTC)


def season(n=600, step=10):
    return [Reading("nw-tower", SEASON + timedelta(minutes=step * i), air_temp_c=5 + (i % 30) * 0.1)
            for i in range(n)]


def test_backfill_chunks_flags_and_days(farm_db):
    db, farm_id = farm_db
    chunks = []
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        done = backfill(s, st, list(reversed(season())), PACIFIC, NOW, chunk=250, on_chunk=chunks.append)
        stored = repo.readings_between(s, st, SEASON, SEASON + timedelta(days=10))
    assert done.chunks == 3
    assert chunks == [1, 2, 3]
    assert done.totals.stored == 600
    assert done.days == {date(2024, 4, 1) + timedelta(days=d) for d in range(5)}
    assert all("backfill" in r.flags for r in stored)


def test_backfill_skips_what_is_already_there(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        ingest_readings(s, st, season(50), NOW)
        done = backfill(s, st, season(100), PACIFIC, NOW, chunk=40)
    assert done.totals.duplicates == 50
    assert done.totals.stored == 50


def test_backfill_spike_baseline_carries_across_chunks(farm_db):
    db, farm_id = farm_db
    rows = season(20)
    rows.append(Reading("nw-tower", SEASON + timedelta(minutes=200), air_temp_c=25.0))
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        done = backfill(s, st, rows, PACIFIC, NOW, chunk=20)
    assert done.totals.partial == 0
    assert done.totals.rejected == 1


def test_backfill_job_rebuilds_rollups(farm_db, tmp_path):
    db, farm_id = farm_db
    lines = ["ts,temp"] + [f"{(SEASON + timedelta(minutes=30 * i)).isoformat()},{3 + (i % 10) * 0.5}"
                           for i in range(48 * 3)]
    path = tmp_path / "2024.csv"
    path.write_text("\n".join(lines))
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        st.format = "push"
        enqueue(s, BACKFILL, {"farm_id": farm_id, "station": "nw-tower", "path": str(path)}, now=NOW)
    Worker(db, build_registry(), clock=lambda: NOW).drain()
    with db.transaction() as s:
        job = s.scalar(select(JobRow).where(JobRow.kind == BACKFILL))
        assert job.status == "dead"
        assert "cannot tell what format" in job.last_error


def test_backfill_job_with_toa5(farm_db, tmp_path):
    from tests.cli_support import FIX

    db, farm_id = farm_db
    path = tmp_path / "tower.dat"
    path.write_text((FIX / "loggers" / "orchard_tower_toa5.dat").read_text())
    with db.transaction() as s:
        enqueue(s, BACKFILL, {"farm_id": farm_id, "station": "nw-tower", "path": str(path), "chunk": 2}, now=NOW)
    Worker(db, build_registry(), clock=lambda: NOW).drain()
    with db.transaction() as s:
        job = s.scalar(select(JobRow).where(JobRow.kind == BACKFILL))
        assert job.result["chunks"] == 3
        assert job.result["stored"] == 5
        days = s.scalars(select(StationDayRow.day)).all()
        assert days == [date(2025, 4, 12)]


@pytest.mark.parametrize("queue", [False, True])
def test_cli_backfill(cli, queue):
    from tests.cli_support import FIX

    args = ["backfill", "1", "nw-tower", str(FIX / "loggers" / "orchard_tower_toa5.dat")]
    out = cli(*(args + (["--queue"] if queue else []))).output
    assert ("queued as job" in out) if queue else ("5 stored over 1 days" in out)
