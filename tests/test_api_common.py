from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

from budline.api.routers.common import block_of_subject, time_window

NOW = datetime(2025, 4, 13, 10, tzinfo=UTC)
DAY = timedelta(days=1)


def test_time_window_defaults():
    assert time_window(NOW, None, None, DAY, 7 * DAY) == (NOW - DAY, NOW)
    start = NOW - 3 * DAY
    assert time_window(NOW, start, None, DAY, 7 * DAY) == (start, NOW)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (datetime(2025, 4, 12), None),
        (NOW - 30 * DAY, None),
        (NOW, NOW - DAY),
        (NOW, NOW),
    ],
)
def test_time_window_rejects(start, end):
    with pytest.raises(HTTPException) as exc:
        time_window(NOW, start, end, DAY, 7 * DAY)
    assert exc.value.status_code == 422


@pytest.mark.parametrize(
    ("subject", "block"),
    [("block:b7", "b7"), ("station:nw", None), ("equipment:wm-3", None), ("nonsense", None)],
)
def test_block_of_subject(subject, block):
    assert block_of_subject(subject) == block


def test_ingest_counts_other_stations(farm_db):
    from budline.db import readings as repo
    from budline.ingest import ingest_readings
    from tests.factories import tower_reading

    db, farm_id = farm_db
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        report = ingest_readings(s, st, [tower_reading(0, 1.0), tower_reading(5, 1.0, station="hilltop")], NOW)
    assert (report.received, report.stored, report.wrong_station) == (2, 1, 1)
