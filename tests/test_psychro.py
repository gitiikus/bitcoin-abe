import pytest

from budline import psychro


def test_saturation_vapor_pressure_reference_points():
    assert psychro.saturation_vapor_pressure(0.0) == pytest.approx(0.6112, abs=1e-3)
    assert psychro.saturation_vapor_pressure(20.0) == pytest.approx(2.339, abs=5e-3)
    assert psychro.saturation_vapor_pressure(-10.0, over_ice=True) == pytest.approx(0.2599, abs=3e-3)


def test_ice_pressure_lower_than_water_below_freezing():
    for t in (-1.0, -5.0, -15.0):
        assert psychro.saturation_vapor_pressure(t, over_ice=True) < psychro.saturation_vapor_pressure(t)


@pytest.mark.parametrize(("t", "rh", "td"), [(20.0, 50.0, 9.3), (5.0, 80.0, 1.9), (0.0, 100.0, 0.0)])
def test_dew_point(t, rh, td):
    assert psychro.dew_point(t, rh) == pytest.approx(td, abs=0.15)


def test_dew_point_rejects_bad_rh():
    with pytest.raises(ValueError):
        psychro.dew_point(10, 0)
    with pytest.raises(ValueError):
        psychro.dew_point(10, 130)


def test_relative_humidity_inverts_dew_point():
    td = psychro.dew_point(12.0, 63.0)
    assert psychro.relative_humidity(12.0, td) == pytest.approx(63.0, abs=0.05)


def test_relative_humidity_rejects_supersaturation():
    with pytest.raises(ValueError):
        psychro.relative_humidity(1.0, 3.0)


def test_frost_point_warmer_than_dew_point_below_zero():
    td = psychro.dew_point(-2.0, 70.0)
    tf = psychro.frost_point(-2.0, 70.0)
    assert tf > td
    assert tf < -2.0


def test_wet_bulb_between_dew_point_and_air():
    tw = psychro.wet_bulb(4.0, -6.0)
    assert -6.0 < tw < 4.0


def test_wet_bulb_saturated_air_equals_air_temp():
    assert psychro.wet_bulb(2.0, 2.0) == pytest.approx(2.0, abs=1e-3)


def test_wet_bulb_known_value():
    # 25C / 50% RH at sea level is close to 18C wet bulb
    td = psychro.dew_point(25.0, 50.0)
    assert psychro.wet_bulb(25.0, td) == pytest.approx(18.0, abs=0.3)


def test_wet_bulb_drops_with_altitude():
    sea = psychro.wet_bulb(5.0, -5.0, 101.325)
    high = psychro.wet_bulb_at_elevation(5.0, -5.0, 1500)
    assert high < sea


def test_wet_bulb_rejects_inverted_inputs():
    with pytest.raises(ValueError):
        psychro.wet_bulb(1.0, 4.0)


def test_air_temp_for_wet_bulb_roundtrip():
    crit = -2.2
    td = -7.0
    air = psychro.air_temp_for_wet_bulb(crit, td)
    assert air > crit
    assert psychro.wet_bulb(air, td) == pytest.approx(crit, abs=0.01)


def test_air_temp_for_wet_bulb_when_dew_point_high():
    assert psychro.air_temp_for_wet_bulb(-1.0, 0.5) == -1.0


def test_drier_air_needs_warmer_start():
    wet = psychro.air_temp_for_wet_bulb(-1.0, -3.0)
    dry = psychro.air_temp_for_wet_bulb(-1.0, -12.0)
    assert dry > wet


def test_evaporative_cooling_depth_positive():
    assert psychro.evaporative_cooling_depth(3.0, -8.0) > 2.0
