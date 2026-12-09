from datetime import UTC, datetime, timedelta

import pytest

from budline.stations import Reading
from budline.stations.series import Series, by_station

T0 = datetime(2025, 4, 12, 8, 0, tzinfo=UTC)


def rd(minutes, temp=None, station="s", **kw):
    return Reading(station, T0 + timedelta(minutes=minutes), air_temp_c=temp, **kw)


@pytest.fixture
def series():
    return Series([rd(20, 1.0), rd(0, 3.0), rd(10, 2.0), rd(30, None, rh_pct=90), rd(45, 0.5)])


def test_sorted_and_sequence(series):
    assert [r.observed_at.minute for r in series] == [0, 10, 20, 30, 45]
    assert len(series) == 5
    assert series[0].air_temp_c == 3.0
    assert series.station_id == "s"
    assert Series().station_id is None


def test_mixed_stations_rejected():
    with pytest.raises(ValueError):
        Series([rd(0, 1.0, station="a"), rd(5, 1.0, station="b")])


def test_latest(series):
    assert series.latest().observed_at.minute == 45
    assert series.latest("rh_pct").observed_at.minute == 30
    assert series.latest("battery_v") is None


def test_window_and_since(series):
    w = series.window(T0 + timedelta(minutes=10), T0 + timedelta(minutes=30))
    assert [r.observed_at.minute for r in w] == [10, 20, 30]
    assert len(series.since(T0 + timedelta(minutes=21))) == 2


def test_nearest(series):
    hit = series.nearest(T0 + timedelta(minutes=28), timedelta(minutes=5))
    assert hit.observed_at.minute == 30
    hit = series.nearest(T0 + timedelta(minutes=28), timedelta(minutes=10), field="air_temp_c")
    assert hit.observed_at.minute == 20
    assert series.nearest(T0 + timedelta(hours=3), timedelta(minutes=5)) is None


def test_values_and_extreme(series):
    assert [v for _, v in series.values("air_temp_c")] == [3.0, 2.0, 1.0, 0.5]
    t, v = series.lowest("air_temp_c")
    assert (t.minute, v) == (45, 0.5)
    assert series.highest("air_temp_c") == (T0, 3.0)
    assert series.lowest("battery_v") is None
    assert series.highest("battery_v") is None
    with pytest.raises(ValueError):
        series.values("soil_temp")


def test_gaps(series):
    assert series.gaps(timedelta(minutes=12)) == [(T0 + timedelta(minutes=30), T0 + timedelta(minutes=45))]


def test_resample(series):
    out = series.resample("air_temp_c", timedelta(minutes=15))
    assert out == [(T0, 2.5), (T0 + timedelta(minutes=15), 1.0), (T0 + timedelta(minutes=45), 0.5)]
    assert Series().resample("air_temp_c", timedelta(minutes=5)) == []
    shifted = series.resample("air_temp_c", timedelta(minutes=30), start=T0 + timedelta(minutes=5))
    assert shifted[0] == (T0 + timedelta(minutes=5), 1.5)


def test_by_station():
    groups = by_station([rd(0, 1, station="a"), rd(0, 2, station="b"), rd(5, 3, station="a")])
    assert sorted(groups) == ["a", "b"]
    assert len(groups["a"]) == 2
