from datetime import UTC, date, datetime, timedelta

import pytest

from budline.solar import CIVIL_ZENITH, frost_night, sun_times

WENATCHEE = (47.42, -120.31)


def _close(a: datetime, b: datetime, minutes: int = 3) -> bool:
    return abs(a - b) <= timedelta(minutes=minutes)


LONDON = (51.5074, -0.1278)


@pytest.mark.parametrize(
    ("day", "rise", "set_"),
    [
        (date(2025, 6, 21), datetime(2025, 6, 21, 3, 43, tzinfo=UTC), datetime(2025, 6, 21, 20, 21, tzinfo=UTC)),
        (date(2025, 12, 21), datetime(2025, 12, 21, 8, 4, tzinfo=UTC), datetime(2025, 12, 21, 15, 53, tzinfo=UTC)),
    ],
)
def test_matches_published_london_times(day, rise, set_):
    st = sun_times(day, *LONDON)
    assert _close(st.sunrise, rise)
    assert _close(st.sunset, set_)
    assert st.polar is None


def test_spring_day_length_wenatchee():
    st = sun_times(date(2025, 4, 12), *WENATCHEE)
    assert timedelta(hours=13, minutes=20) < st.sunset - st.sunrise < timedelta(hours=13, minutes=40)


def test_equinox_day_is_about_twelve_hours_at_equator():
    st = sun_times(date(2025, 3, 20), 0.0, 0.0)
    length = st.sunset - st.sunrise
    assert timedelta(hours=12) <= length <= timedelta(hours=12, minutes=10)


def test_civil_twilight_widens_the_day():
    normal = sun_times(date(2025, 4, 12), *WENATCHEE)
    civil = sun_times(date(2025, 4, 12), *WENATCHEE, zenith=CIVIL_ZENITH)
    assert civil.sunrise < normal.sunrise
    assert civil.sunset > normal.sunset


def test_polar_cases():
    assert sun_times(date(2025, 6, 21), 78.2, 15.6).polar == "day"
    assert sun_times(date(2025, 12, 21), 78.2, 15.6).polar == "night"


def test_bad_coordinates():
    with pytest.raises(ValueError):
        sun_times(date(2025, 4, 12), 95, 0)


def test_frost_night_spans_midnight():
    sunset, sunrise = frost_night(date(2025, 4, 12), *WENATCHEE)
    assert sunrise > sunset
    length = sunrise - sunset
    assert timedelta(hours=10) < length < timedelta(hours=11)


def test_frost_night_length_from_sun_times():
    st = sun_times(date(2025, 4, 12), *WENATCHEE)
    nxt = sun_times(date(2025, 4, 13), *WENATCHEE)
    assert st.night_length(nxt.sunrise) == nxt.sunrise - st.sunset
    assert st.night_length(None) is None


def test_frost_night_polar_raises():
    with pytest.raises(ValueError):
        frost_night(date(2025, 6, 21), 78.2, 15.6)


def test_southern_hemisphere_orchard():
    # Central Otago, apricot country
    st = sun_times(date(2025, 9, 20), -45.25, 169.38)
    assert st.sunrise < st.sunset
