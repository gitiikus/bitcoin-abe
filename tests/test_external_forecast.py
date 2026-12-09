import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from budline.db.models import FarmRow, ForecastSnapshotRow
from budline.forecast import (
    OvernightForecast,
    Projection,
    forecast_night,
    night_projection,
    parse_nws_gridpoint,
)
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import FETCH_FORECAST, build_registry
from budline.snapshot import external_projection
from budline.solar import Night

FIX = Path(__file__).parent / "fixtures" / "forecasts" / "nws_gridpoint_otx.json"
NIGHT = Night(date(2025, 4, 12), datetime(2025, 4, 13, 2, 45, tzinfo=UTC), datetime(2025, 4, 13, 13, 18, tzinfo=UTC))


def test_night_projection():
    points = parse_nws_gridpoint(json.loads(FIX.read_text()))
    proj = night_projection(points, NIGHT, bias_c=-0.8)
    assert proj.method == "external"
    assert proj.min_c == pytest.approx(-2.5)
    assert "forecast calm most of the night" in proj.notes
    assert "forecast clear skies" in proj.notes
    assert night_projection(points[:2], NIGHT) is None


def test_forecast_night_blends_extra_projection():
    extra = Projection("external", -3.0, 1.2)
    alone = forecast_night(NIGHT, [], extra=[extra])
    assert alone.best is extra
    assert isinstance(alone, OvernightForecast)


def test_fetch_job_stores_snapshot_and_prunes(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        s.get(FarmRow, farm_id).forecast_url = FIX.as_uri()
    base = datetime(2025, 4, 12, 22, tzinfo=UTC)
    for i in range(14):
        at = base + timedelta(minutes=i)
        with db.transaction() as s:
            enqueue(s, FETCH_FORECAST, {"farm_id": farm_id}, now=at)
        Worker(db, build_registry(), clock=lambda at=at: at).drain()
    with db.transaction() as s:
        snaps = s.scalars(select(ForecastSnapshotRow)).all()
        assert len(snaps) == 12
        night = Night(
            date(2025, 4, 12), datetime(2025, 4, 13, 2, 45, tzinfo=UTC), datetime(2025, 4, 13, 13, 18, tzinfo=UTC)
        )
        proj = external_projection(s, farm_id, night, datetime(2025, 4, 13, 6, tzinfo=UTC))
        assert proj.min_c == pytest.approx(-1.7)
        assert external_projection(s, farm_id, night, datetime(2025, 4, 14, 6, tzinfo=UTC)) is None


def test_fetch_job_without_url_is_skipped(farm_db):
    db, farm_id = farm_db
    now = datetime(2025, 4, 12, 22, tzinfo=UTC)
    with db.transaction() as s:
        enqueue(s, FETCH_FORECAST, {"farm_id": farm_id}, now=now)
    Worker(db, build_registry(), clock=lambda: now).drain()
    with db.transaction() as s:
        assert s.scalars(select(ForecastSnapshotRow)).all() == []
