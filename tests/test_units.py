import math

import pytest

from budline import units
from budline.units import PressureUnit, SpeedUnit, Temperature, TempUnit


@pytest.mark.parametrize(
    ("f", "c"),
    [(32.0, 0.0), (212.0, 100.0), (-40.0, -40.0), (28.0, -2.2222), (15.0, -9.4444)],
)
def test_f_c_roundtrip(f, c):
    assert units.f_to_c(f) == pytest.approx(c, abs=1e-3)
    assert units.c_to_f(c) == pytest.approx(f, abs=1e-3)


def test_kelvin_conversion():
    assert units.to_celsius(273.15, "K") == pytest.approx(0.0)
    assert units.from_celsius(-10.0, TempUnit.K) == pytest.approx(263.15)


def test_unknown_unit_rejected():
    with pytest.raises(ValueError):
        units.to_celsius(10, "R")


def test_deltas():
    assert units.delta_f_to_c(9.0) == pytest.approx(5.0)
    assert units.delta_c_to_f(5.0) == pytest.approx(9.0)


@pytest.mark.parametrize(
    ("value", "unit", "mps"),
    [(1.0, SpeedUnit.MPS, 1.0), (3.6, SpeedUnit.KMH, 1.0), (1.0, SpeedUnit.MPH, 0.44704), (1.0, "kt", 0.514444)],
)
def test_speed(value, unit, mps):
    assert units.speed_to_mps(value, unit) == pytest.approx(mps, rel=1e-5)
    assert units.speed_from_mps(mps, unit) == pytest.approx(value, rel=1e-5)


def test_pressure():
    assert units.pressure_to_kpa(1013.25, PressureUnit.HPA) == pytest.approx(101.325)
    assert units.pressure_to_kpa(29.92, "inHg") == pytest.approx(101.32, abs=0.02)


def test_station_pressure_sea_level_and_altitude():
    assert units.station_pressure_kpa(0) == pytest.approx(101.325)
    p = units.station_pressure_kpa(1200)
    assert 87.0 < p < 89.0


def test_station_pressure_bounds():
    with pytest.raises(ValueError):
        units.station_pressure_kpa(12000)


def test_sprinkler_rate_conversions():
    rate = units.gpm_per_acre_to_mm_per_hour(50)
    assert rate == pytest.approx(2.806, abs=0.01)
    assert units.mm_per_hour_to_gpm_per_acre(rate) == pytest.approx(50)


def test_area_and_length():
    assert units.acres_to_hectares(10) == pytest.approx(4.0469, abs=1e-4)
    assert units.feet_to_m(33) == pytest.approx(10.0584)
    assert units.inches_to_mm(units.mm_to_inches(17.0)) == pytest.approx(17.0)


def test_temperature_value_object():
    t = Temperature.of(28, "F")
    assert t.celsius == pytest.approx(-2.2222, abs=1e-3)
    assert t.fahrenheit == pytest.approx(28)
    assert t.format("F") == "28.0°F"
    assert t.shifted(1.0).celsius == pytest.approx(t.celsius + 1.0)
    assert Temperature(-3) < t
    assert Temperature(1) - Temperature(-1) == pytest.approx(2)


def test_temperature_rejects_nan():
    with pytest.raises(ValueError):
        Temperature.of(math.nan)
