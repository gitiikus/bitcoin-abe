import pytest

from budline import psychro

SVP_POINTS = [
    (0.0, False, 0.6112, 1e-3),
    (20.0, False, 2.339, 5e-3),
    (-10.0, True, 0.2599, 3e-3),
    (-10.0, False, 0.2865, 3e-3),
]


@pytest.mark.parametrize(("t", "ice", "expected", "tol"), SVP_POINTS)
def test_saturation_vapor_pressure(t, ice, expected, tol):
    assert psychro.saturation_vapor_pressure(t, over_ice=ice) == pytest.approx(expected, abs=tol)


@pytest.mark.parametrize("t", [-1.0, -5.0, -15.0])
def test_ice_pressure_lower_than_water(t):
    assert psychro.saturation_vapor_pressure(t, over_ice=True) < psychro.saturation_vapor_pressure(t)


@pytest.mark.parametrize(
    ("t", "rh", "td"),
    [(20.0, 50.0, 9.3), (5.0, 80.0, 1.9), (0.0, 100.0, 0.0), (2.0, 101.0, 2.0)],
)
def test_dew_point(t, rh, td):
    assert psychro.dew_point(t, rh) == pytest.approx(td, abs=0.15)


@pytest.mark.parametrize("rh", [0, -1, 130, float("nan")])
def test_dew_point_rejects_bad_rh(rh):
    with pytest.raises(ValueError):
        psychro.dew_point(10, rh)


@pytest.mark.parametrize(("t", "rh"), [(12.0, 63.0), (-3.0, 85.0), (25.0, 20.0)])
def test_relative_humidity_inverts_dew_point(t, rh):
    assert psychro.relative_humidity(t, psychro.dew_point(t, rh)) == pytest.approx(rh, abs=0.05)


def test_relative_humidity_rejects_supersaturation():
    with pytest.raises(ValueError):
        psychro.relative_humidity(1.0, 3.0)


def test_frost_point_sits_between_dew_point_and_air():
    td = psychro.dew_point(-2.0, 70.0)
    tf = psychro.frost_point(-2.0, 70.0)
    assert td < tf < -2.0


def test_frost_point_above_freezing_is_dew_point():
    assert psychro.frost_point(8.0, 60.0) == pytest.approx(psychro.dew_point(8.0, 60.0), abs=1e-3)


WET_BULB_CASES = [
    (4.0, -6.0, None),
    (2.0, 2.0, 2.0),
    (25.0, psychro.dew_point(25.0, 50.0), 18.0),
    (0.5, -20.0, None),
]


@pytest.mark.parametrize(("t", "td", "expected"), WET_BULB_CASES)
def test_wet_bulb(t, td, expected):
    tw = psychro.wet_bulb(t, td)
    assert td - 1e-3 <= tw <= t + 1e-3
    if expected is not None:
        assert tw == pytest.approx(expected, abs=0.3)


def test_wet_bulb_drops_with_altitude():
    assert psychro.wet_bulb_at_elevation(5.0, -5.0, 1500) < psychro.wet_bulb(5.0, -5.0)


def test_wet_bulb_rejects_inverted_inputs():
    with pytest.raises(ValueError):
        psychro.wet_bulb(1.0, 4.0)


@pytest.mark.parametrize(("crit", "td"), [(-2.2, -7.0), (-1.1, -3.0), (-3.9, -15.0)])
def test_air_temp_for_wet_bulb_roundtrip(crit, td):
    air = psychro.air_temp_for_wet_bulb(crit, td)
    assert air > crit
    assert psychro.wet_bulb(air, td) == pytest.approx(crit, abs=0.01)


def test_air_temp_for_wet_bulb_when_dew_point_high():
    assert psychro.air_temp_for_wet_bulb(-1.0, 0.5) == -1.0


def test_drier_air_needs_warmer_start():
    assert psychro.air_temp_for_wet_bulb(-1.0, -12.0) > psychro.air_temp_for_wet_bulb(-1.0, -3.0)


def test_evaporative_cooling_depth_positive():
    assert psychro.evaporative_cooling_depth(3.0, -8.0) > 2.0
