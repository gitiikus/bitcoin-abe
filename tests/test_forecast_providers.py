import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from budline.db.models import FarmRow, ForecastSnapshotRow, JobRow
from budline.evaluation import external_projection
from budline.forecast import night_projection
from budline.forecast.providers import (
    PROVIDERS,
    ForecastError,
    HourlyPoint,
    NwsGridpoint,
    OpenMeteo,
    by_name,
    expand_valid_times,
    fetch,
    fetch_json,
    for_url,
    parse_duration,
)
from budline.jobs import Worker, enqueue
from budline.jobs.handlers import FETCH_FORECAST, build_registry
from budline.solar import Night

FIX = Path(__file__).parent / "fixtures" / "forecasts"
NWS = FIX / "nws_gridpoint_otx.json"
METEO = FIX / "open_meteo_hourly.json"
NIGHT = Night(date(2025, 4, 12), datetime(2025, 4, 13, 2, 45, tzinfo=UTC), datetime(2025, 4, 13, 13, 18, tzinfo=UTC))


def meteo_doc(**changes):
    doc = json.loads(METEO.read_text())
    for key, value in changes.items():
        if key in ("hourly", "hourly_units"):
            doc[key].update(value)
        else:
            doc[key] = value
    return doc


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


def test_nws_gridpoint_fixture():
    points = NwsGridpoint().parse(json.loads(NWS.read_text()))
    p = {q.at: q for q in points}[datetime(2025, 4, 13, 11, tzinfo=UTC)]
    assert (p.temp_c, p.dew_point_c, p.sky_pct) == (-1.7, -5.0, 8)
    assert p.wind_mps == pytest.approx(0.528, abs=1e-3)
    assert len([q for q in points if q.temp_c == 12.2]) == 26


def test_nws_fahrenheit_and_garbage():
    doc = {"properties": {"temperature": {"uom": "wmoUnit:degF",
                                          "values": [{"validTime": "2025-04-13T00:00:00+00:00/PT1H", "value": 32}]}}}
    assert NwsGridpoint().parse(doc)[0].temp_c == pytest.approx(0.0)
    with pytest.raises(ForecastError):
        NwsGridpoint().parse({"type": "Feature"})


def test_open_meteo_fixture_converts_local_times_and_units():
    points = OpenMeteo().parse(json.loads(METEO.read_text()))
    assert len(points) == 15
    first = points[0]
    assert first.at == datetime(2025, 4, 13, 1, 0, tzinfo=UTC)
    assert first.temp_c == 12.4
    assert first.wind_mps == pytest.approx(11.2 / 3.6)
    coldest = min(points, key=lambda p: p.temp_c)
    assert coldest.at == datetime(2025, 4, 13, 12, 0, tzinfo=UTC)
    assert coldest.sky_pct is None
    assert all(p.at.tzinfo is UTC for p in points)


def test_open_meteo_gmt_and_other_units():
    doc = meteo_doc(
        utc_offset_seconds=0,
        timezone="GMT",
        hourly_units={"temperature_2m": "°F", "dew_point_2m": "°F", "wind_speed_10m": "m/s"},
        hourly={"time": ["2025-04-13T10:00"], "temperature_2m": [32.0], "dew_point_2m": [14.0],
                "wind_speed_10m": [1.5], "cloud_cover": [40]},
    )
    (p,) = OpenMeteo().parse(doc)
    assert p.at == datetime(2025, 4, 13, 10, tzinfo=UTC)
    assert p.temp_c == pytest.approx(0.0)
    assert p.dew_point_c == pytest.approx(-10.0)
    assert p.wind_mps == 1.5


def test_open_meteo_missing_columns_are_none():
    doc = {"hourly": {"time": ["2025-04-13T10:00", "2025-04-13T11:00"], "temperature_2m": [1.0, 0.5]}}
    points = OpenMeteo().parse(doc)
    assert [p.dew_point_c for p in points] == [None, None]
    assert points[1].temp_c == 0.5


@pytest.mark.parametrize(
    ("doc", "fragment"),
    [
        ({"daily": {}}, "not an Open-Meteo"),
        ({"hourly": {"time": ["2025-04-13T10:00"], "temperature_2m": [1, 2]}}, "1 hours"),
        ({"hourly": {"time": ["noon"]}}, "bad hourly time"),
        ({"hourly": {"time": []}, "hourly_units": {"temperature_2m": "K"}}, "unknown temperature unit"),
        ({"hourly": {"time": []}, "utc_offset_seconds": "soon"}, "utc_offset_seconds"),
    ],
)
def test_open_meteo_rejects(doc, fragment):
    with pytest.raises(ForecastError, match=fragment):
        OpenMeteo().parse(doc)


def test_open_meteo_projection_for_the_night():
    proj = night_projection(OpenMeteo().parse(json.loads(METEO.read_text())), NIGHT)
    assert proj.min_c == -1.5
    assert "forecast clear skies" in proj.notes
    assert "forecast calm most of the night" in proj.notes


@pytest.mark.parametrize(
    ("url", "name"),
    [
        ("https://api.weather.gov/gridpoints/OTX/50,73", "nws"),
        ("https://api.open-meteo.com/v1/forecast?latitude=47.4&longitude=-120.3", "open-meteo"),
        ("https://customer-api.open-meteo.com/v1/forecast", "open-meteo"),
    ],
)
def test_provider_from_host(url, name):
    assert for_url(url).name == name


def test_provider_from_file_shape():
    assert for_url(NWS.as_uri(), json.loads(NWS.read_text())).name == "nws"
    assert for_url(METEO.as_uri(), json.loads(METEO.read_text())).name == "open-meteo"
    with pytest.raises(ForecastError, match="no forecast provider"):
        for_url("file:///tmp/x.json", {"something": "else"})
    with pytest.raises(ForecastError):
        for_url("https://example.org/forecast")


def test_by_name():
    assert {p.name for p in PROVIDERS} == {"nws", "open-meteo"}
    assert by_name("open-meteo").hosts == ("open-meteo.com",)
    with pytest.raises(ForecastError):
        by_name("almanac")


def test_fetch_from_file():
    provider, points = fetch(METEO.as_uri())
    assert provider.name == "open-meteo"
    assert len(points) == 15


def test_fetch_json_from_stub(http_stub):
    http_stub.reply = {"properties": {}}
    assert fetch_json(http_stub.url) == {"properties": {}}
    http_stub.status = 503
    with pytest.raises(ForecastError, match="503"):
        fetch_json(http_stub.url)


def test_hourly_point_json_roundtrip():
    p = HourlyPoint(datetime(2025, 4, 13, 9, tzinfo=UTC), -1.0, -4.0, 0.5, 10.0)
    assert HourlyPoint.from_json(p.to_json()) == p
    blank = HourlyPoint(datetime(2025, 4, 13, tzinfo=UTC))
    assert (blank.temp_c, blank.wind_mps) == (None, None)


def test_fetch_job_stores_open_meteo_snapshot(farm_db):
    db, farm_id = farm_db
    with db.transaction() as s:
        s.get(FarmRow, farm_id).forecast_url = METEO.as_uri()
    at = datetime(2025, 4, 12, 22, tzinfo=UTC)
    with db.transaction() as s:
        enqueue(s, FETCH_FORECAST, {"farm_id": farm_id}, now=at)
    Worker(db, build_registry(), clock=lambda: at).drain()
    with db.transaction() as s:
        snap = s.scalar(select(ForecastSnapshotRow))
        assert snap.provider == "open-meteo"
        assert len(snap.points) == 15
        assert s.scalar(select(JobRow.result))["provider"] == "open-meteo"
        proj = external_projection(s, farm_id, NIGHT, datetime(2025, 4, 13, 6, tzinfo=UTC))
        assert proj.min_c == -1.5


def test_fetch_job_with_unrecognised_file_fails(farm_db, tmp_path):
    db, farm_id = farm_db
    odd = tmp_path / "odd.json"
    odd.write_text('{"forecast": []}')
    with db.transaction() as s:
        s.get(FarmRow, farm_id).forecast_url = odd.as_uri()
    at = datetime(2025, 4, 12, 22, tzinfo=UTC)
    with db.transaction() as s:
        enqueue(s, FETCH_FORECAST, {"farm_id": farm_id}, now=at, max_attempts=1)
    Worker(db, build_registry(), clock=lambda: at).drain()
    with db.transaction() as s:
        job = s.scalar(select(JobRow))
        assert job.status == "dead"
        assert "no forecast provider" in job.last_error
