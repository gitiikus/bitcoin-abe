import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from budline.db.models import FarmRow, ForecastSnapshotRow
from budline.evaluation import external_projection
from budline.forecast import (
    ForecastError,
    HourlyPoint,
    OvernightForecast,
    Projection,
    forecast_night,
    night_projection,
    parse_nws_gridpoint,
)
from budline.forecast.external import expand_valid_times, fetch_json, parse_duration
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import FETCH_FORECAST, build_registry
from budline.solar import Night

FIX = Path(__file__).parent / "fixtures" / "forecasts" / "nws_gridpoint_otx.json"
NIGHT = Night(date(2025, 4, 12), datetime(2025, 4, 13, 2, 45, tzinfo=UTC), datetime(2025, 4, 13, 13, 18, tzinfo=UTC))


@pytest.mark.parametrize(
    ("text", "delta"),
    [
        ("PT1H", timedelta(hours=1)),
        ("PT3H", timedelta(hours=3)),
        ("P1DT2H", timedelta(hours=26)),
        ("PT30M", timedelta(minutes=30)),
        ("P2D", timedelta(days=2)),
    ],
)
def test_parse_duration(text, delta):
    assert parse_duration(text) == delta


@pytest.mark.parametrize("text", ["", "P", "1H", "PT"])
def test_parse_duration_rejects(text):
    with pytest.raises(ForecastError):
        parse_duration(text)


def test_expand_valid_times():
    out = expand_valid_times(
        [
            {"validTime": "2025-04-13T00:00:00+00:00/PT3H", "value": 1.0},
            {"validTime": "2025-04-13T03:00:00+00:00", "value": 2.0},
            {"validTime": "2025-04-13T04:00:00+00:00/PT1H", "value": None},
        ]
    )
    assert sorted(out.values()) == [1.0, 1.0, 1.0, 2.0]
    with pytest.raises(ForecastError):
        expand_valid_times([{"validTime": "2025-04-13T00:00:00/PT1H", "value": 1}])
    with pytest.raises(ForecastError):
        expand_valid_times([{"validTime": "yesterday/PT1H", "value": 1}])


def test_parse_gridpoint_fixture():
    points = parse_nws_gridpoint(json.loads(FIX.read_text()))
    by_hour = {p.at: p for p in points}
    p = by_hour[datetime(2025, 4, 13, 11, tzinfo=UTC)]
    assert p.temp_c == -1.7
    assert p.dew_point_c == -5.0
    assert p.wind_mps == pytest.approx(0.528, abs=1e-3)
    assert p.sky_pct == 8
    assert len([q for q in points if q.temp_c == 12.2]) == 26


def test_parse_gridpoint_fahrenheit_and_garbage():
    doc = {
        "properties": {
            "temperature": {
                "uom": "wmoUnit:degF",
                "values": [{"validTime": "2025-04-13T00:00:00+00:00/PT1H", "value": 32}],
            }
        }
    }
    assert parse_nws_gridpoint(doc)[0].temp_c == pytest.approx(0.0)
    with pytest.raises(ForecastError):
        parse_nws_gridpoint({"type": "Feature"})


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


def test_fetch_json_from_stub(http_stub):
    http_stub.reply = {"properties": {}}
    assert fetch_json(http_stub.url) == {"properties": {}}
    http_stub.status = 503
    with pytest.raises(ForecastError, match="503"):
        fetch_json(http_stub.url)


def test_fetch_json_file_url():
    assert fetch_json(FIX.as_uri())["properties"]["gridId"] == "OTX"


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


def test_hourly_point_defaults():
    p = HourlyPoint(datetime(2025, 4, 13, tzinfo=UTC))
    assert (p.temp_c, p.wind_mps) == (None, None)
