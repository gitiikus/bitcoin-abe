from datetime import UTC, datetime, timedelta

import pytest

from budline.inversion import InversionClass, Profile, classify, profile_from_reading, trend
from budline.stations import Reading

T0 = datetime(2025, 4, 12, 9, 0, tzinfo=UTC)


def test_profile_sorts_and_validates():
    p = Profile.from_pairs([(10, 3.0), (1.5, 0.0), (5, 2.0)])
    assert [lv.height_m for lv in p.levels] == [1.5, 5, 10]
    with pytest.raises(ValueError):
        Profile.from_pairs([(1.5, 0.0)])
    with pytest.raises(ValueError):
        Profile.from_pairs([(1.5, 0.0), (1.5, 1.0)])
    with pytest.raises(ValueError):
        Profile.from_pairs([(0, 0.0), (1.5, 1.0)])


def test_temp_at_exact_heights():
    p = Profile.from_pairs([(1.5, 0.0), (10, 3.0)])
    assert p.temp_at(1.5) == pytest.approx(0.0)
    assert p.temp_at(10) == pytest.approx(3.0)


def test_temp_at_log_interpolation_bends_low():
    p = Profile.from_pairs([(1.0, 0.0), (10.0, 2.0)])
    assert p.temp_at(3.1623) == pytest.approx(1.0, abs=1e-3)
    assert p.temp_at(5.5) > 1.0 + (5.5 - 3.1623) / (10 - 3.1623) * 0.5


def test_temp_at_extrapolates_from_nearest_pair():
    p = Profile.from_pairs([(1.5, 0.0), (5, 1.0), (10, 1.2)])
    assert p.temp_at(15) > 1.2
    assert p.temp_at(1.0) < 0.0
    with pytest.raises(ValueError):
        p.temp_at(0)


def test_strength_and_warmest():
    p = Profile.from_pairs([(1.5, -1.0), (6, 2.4), (15, 1.9)])
    assert p.strength(1.5, 6) == pytest.approx(3.4)
    assert p.warmest().height_m == 6


@pytest.mark.parametrize(
    ("value", "expected"),
    [(-0.5, InversionClass.NONE), (0.0, InversionClass.NONE), (0.6, InversionClass.WEAK),
     (1.8, InversionClass.MODERATE), (2.5, InversionClass.STRONG), (5.0, InversionClass.STRONG)],
)
def test_classify(value, expected):
    assert classify(value) is expected


def test_profile_from_reading():
    r = Reading("t", T0, air_temp_c=-0.5, upper_temp_c=2.0)
    assert profile_from_reading(r).strength() == pytest.approx(2.5)
    assert profile_from_reading(Reading("t", T0, air_temp_c=1.0)) is None


def _series(values, step_min=15):
    return [
        Reading("t", T0 + timedelta(minutes=i * step_min), air_temp_c=0.0, upper_temp_c=v)
        for i, v in enumerate(values)
    ]


def test_trend_rising_and_collapsing():
    rising = trend(_series([1.0, 1.5, 2.0, 2.5]))
    assert rising.slope_c_per_h == pytest.approx(2.0)
    assert rising.latest_c == 2.5
    assert not rising.collapsing
    falling = trend(_series([2.5, 1.8, 1.2, 0.6]))
    assert falling.collapsing


def test_trend_edge_cases():
    assert trend([]) is None
    assert trend([Reading("t", T0, air_temp_c=1.0)]) is None
    single = trend(_series([1.3]))
    assert (single.samples, single.slope_c_per_h) == (1, 0.0)
