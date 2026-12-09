import csv
import io
from datetime import date, timedelta

import pytest

from budline.db import readings as repo
from budline.db.models import StationDayRow
from budline.reports import summarise_season


def day(d, tmin, tmax=12.0, chill=8.0, utah=6.0, coverage=1.0):
    return StationDayRow(day=d, tmin_c=tmin, tmax_c=tmax, tmean_c=(tmin + tmax) / 2, samples=288, coverage=coverage,
                         chill_hours=chill, utah_units=utah)


def rows():
    out = [day(date(2024, 10, 1) + timedelta(days=i), 3.0, utah=-2.0 if i < 5 else 4.0) for i in range(30)]
    spring = [(date(2025, 3, 20), -1.0), (date(2025, 4, 2), -2.5), (date(2025, 4, 18), -0.4), (date(2025, 5, 3), 2.0)]
    out += [day(d, t) for d, t in spring]
    out += [day(date(2025, 10, 20), -4.5), day(date(2025, 11, 2), -1.0)]
    return out


def test_summarise_season():
    s = summarise_season("nw", 2025, rows())
    assert s.days == 6
    assert (s.min_c, s.min_on) == (-4.5, date(2025, 10, 20))
    assert s.frost_days == {0.0: 5, -2.2: 2, -4.0: 1}
    assert s.last_spring_frost == date(2025, 4, 18)
    assert s.first_autumn_frost == date(2025, 10, 20)
    assert s.chill_hours == pytest.approx(30 * 8 + 1 * 8)
    assert s.utah_units == pytest.approx(25 * 4.0 + 6.0)
    assert s.gdd_to_apr1 > 0


def test_southern_hemisphere_flips_spring():
    s = summarise_season("otago", 2025, [day(date(2025, 9, 10), -2.0), day(date(2025, 3, 10), -1.0)], south=True)
    assert s.last_spring_frost == date(2025, 9, 10)
    assert s.first_autumn_frost == date(2025, 3, 10)


def test_empty_season():
    s = summarise_season("x", 2023, rows())
    assert s.days == 0
    assert s.min_c is None
    assert s.as_dict()["frost_days"] == {"0": 0, "-2.2": 0, "-4": 0}


def _seed(db, farm_id):
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        for r in rows():
            r.station_id = st.id
            s.add(r)


def test_seasons_endpoint_and_csv(env, api, farm_db):
    db, farm_id = farm_db
    _seed(db, farm_id)
    got = api.get(f"/farms/{farm_id}/reports/seasons", "viewer", params={"season": [2025]}).json()
    assert [(r["station"], r["season"], r["frost_days"]["-2.2"]) for r in got] == [("nw-tower", 2025, 2)]
    text = api.get(f"/farms/{farm_id}/reports/seasons", "viewer", params={"season": [2025], "format": "csv"}).text
    assert list(csv.DictReader(io.StringIO(text)))[0]["last_spring_frost"] == "2025-04-18"
    assert api.get(f"/farms/{farm_id}/reports/seasons", "viewer", params={"season": [3000]}).status_code == 422


def test_seasons_cli(cli):
    assert cli("report", "seasons", "1", "--season", "2024").output.startswith("station,season")
