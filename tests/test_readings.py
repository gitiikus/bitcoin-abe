from datetime import UTC, datetime, timedelta, timezone

import pytest

from budline.stations import Reading
from budline.stations.readings import ReadingFlag

T0 = datetime(2025, 4, 12, 3, 0, tzinfo=UTC)


def test_requires_aware_timestamp():
    with pytest.raises(ValueError):
        Reading("x", datetime(2025, 4, 12, 3, 0))


def test_requires_station():
    with pytest.raises(ValueError):
        Reading("", T0)


def test_nan_becomes_none():
    r = Reading("x", T0, air_temp_c=float("nan"), rh_pct=float("nan"), battery_v=12.5)
    assert r.air_temp_c is None
    assert r.rh_pct is None
    assert r.battery_v == 12.5


def test_dew_point_from_humidity():
    rd = Reading("x", T0, air_temp_c=1.0, rh_pct=70.0)
    assert rd.dew_point_c is None
    assert rd.resolved_dew_point() == pytest.approx(-3.86, abs=0.05)


def test_reported_dew_point_wins():
    rd = Reading("x", T0, air_temp_c=1.0, rh_pct=70.0, dew_point_c=-5.0)
    assert rd.resolved_dew_point() == -5.0


def test_saturated_humidity_clamped():
    rd = Reading("x", T0, air_temp_c=0.5, rh_pct=102.0)
    assert rd.resolved_dew_point() == pytest.approx(0.5, abs=1e-6)


@pytest.mark.parametrize("kw", [{}, {"air_temp_c": 1.0}, {"rh_pct": 80.0}, {"air_temp_c": 1.0, "rh_pct": 0.0}])
def test_dew_point_missing_inputs(kw):
    assert Reading("x", T0, **kw).resolved_dew_point() is None


def test_wet_bulb_below_air():
    rd = Reading("x", T0, air_temp_c=1.0, rh_pct=60.0)
    assert rd.wet_bulb() < 1.0
    assert rd.wet_bulb(88.0) < rd.wet_bulb()
    assert Reading("x", T0, rh_pct=60).wet_bulb() is None


def test_wet_bulb_tolerates_dew_point_slightly_above_air():
    rd = Reading("x", T0, air_temp_c=1.0, dew_point_c=1.3)
    assert rd.wet_bulb() == pytest.approx(1.0)


def test_with_flags_accumulates():
    rd = Reading("x", T0, air_temp_c=1.0).with_flags(ReadingFlag.PARTIAL).with_flags(ReadingFlag.MANUAL)
    assert rd.flags == frozenset({"partial", "manual"})
    assert rd.partial
    assert not rd.rejected


def test_carry_forward_fills_only_gaps():
    old = Reading("x", T0, air_temp_c=1.0, rh_pct=80, battery_v=12.4)
    new = Reading("x", T0 + timedelta(minutes=5), air_temp_c=0.5).with_flags(ReadingFlag.PARTIAL)
    merged = new.carry_forward(old)
    assert merged.air_temp_c == 0.5
    assert merged.rh_pct == 80
    assert merged.battery_v == 12.4
    assert merged.observed_at == new.observed_at
    assert merged.partial


def test_without_clears_fields():
    rd = Reading("x", T0, air_temp_c=1.0, rh_pct=80).without("rh_pct")
    assert rd.rh_pct is None
    assert rd.air_temp_c == 1.0
    with pytest.raises(ValueError):
        rd.without("station_id")


def test_has_any_measurement():
    assert not Reading("x", T0).has_any_measurement()
    assert Reading("x", T0, battery_v=12.0).has_any_measurement()


def test_observed_utc_normalises():
    local = Reading("x", datetime(2025, 4, 11, 20, 0, tzinfo=timezone(timedelta(hours=-7))))
    assert local.observed_utc == T0
