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
    from budline.units import station_pressure_kpa

    assert psychro.wet_bulb(5.0, -5.0, station_pressure_kpa(1500)) < psychro.wet_bulb(5.0, -5.0)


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
