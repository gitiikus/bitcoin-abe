from datetime import UTC, datetime, timedelta, timezone

import pytest

from budline.stations import QcConfig, QualityControl, Reading, Severity

T0 = datetime(2025, 4, 12, 3, 0, tzinfo=UTC)
NOW = T0 + timedelta(hours=2)


def r(minutes=0, station="nw-tower", **kw):
    return Reading(station, T0 + timedelta(minutes=minutes), **kw)


def codes(issues):
    return [(i.field, i.code) for i in issues]


def test_reading_requires_aware_timestamp():
    with pytest.raises(ValueError):
        Reading("x", datetime(2025, 4, 12, 3, 0))


def test_reading_requires_station():
    with pytest.raises(ValueError):
        Reading("", T0)


def test_reading_nan_becomes_none():
    assert r(air_temp_c=float("nan")).air_temp_c is None


def test_reading_derived_values():
    rd = r(air_temp_c=1.0, rh_pct=70.0, upper_temp_c=3.5)
    assert rd.resolved_dew_point() == pytest.approx(-3.86, abs=0.05)
    assert rd.dew_point_c is None
    assert rd.wet_bulb() < 1.0
    assert rd.inversion_c() == pytest.approx(2.5)


def test_reading_without_measurements():
    assert r().resolved_dew_point() is None
    assert r().wet_bulb() is None
    assert r(air_temp_c=1).inversion_c() is None
    assert not r().has_any_measurement()


def test_reading_without_rejects_unknown_field():
    with pytest.raises(ValueError):
        r(air_temp_c=1).without("station_id")


def test_observed_utc_normalises():
    local = Reading("x", datetime(2025, 4, 11, 20, 0, tzinfo=timezone(timedelta(hours=-7))))
    assert local.observed_utc == T0


def test_clean_reading_passes():
    qc = QualityControl()
    out, issues = qc.check(r(air_temp_c=0.4, rh_pct=88, wind_speed_mps=0.8, battery_v=12.7), NOW)
    assert issues == []
    assert out.flags == frozenset()


def test_out_of_range_field_dropped():
    qc = QualityControl()
    out, issues = qc.check(r(air_temp_c=-99.0, rh_pct=80), NOW)
    assert ("air_temp_c", "out_of_range") in codes(issues)
    assert out.air_temp_c is None
    assert out.rh_pct == 80
    assert "partial" in out.flags


def test_everything_bad_is_rejected():
    qc = QualityControl()
    out, _ = qc.check(r(air_temp_c=99.0), NOW)
    assert "rejected" in out.flags


def test_future_timestamp_rejected():
    qc = QualityControl()
    out, issues = qc.check(r(minutes=600, air_temp_c=1.0), NOW)
    assert codes(issues) == [("observed_at", "future_timestamp")]
    assert issues[0].severity is Severity.REJECT
    assert "rejected" in out.flags


def test_duplicate_timestamp_rejected():
    qc = QualityControl()
    qc.check(r(air_temp_c=1.0), NOW)
    _, issues = qc.check(r(air_temp_c=1.1), NOW)
    assert codes(issues) == [("observed_at", "duplicate")]


def test_out_of_order_warns():
    qc = QualityControl()
    qc.check(r(minutes=10, air_temp_c=1.0), NOW)
    _, issues = qc.check(r(minutes=5, air_temp_c=1.0), NOW)
    assert ("observed_at", "out_of_order") in codes(issues)


def test_spike_detected_within_window():
    qc = QualityControl()
    qc.check(r(0, air_temp_c=1.0), NOW)
    out, issues = qc.check(r(5, air_temp_c=9.5), NOW)
    assert ("air_temp_c", "spike") in codes(issues)
    assert out.air_temp_c is None


def test_spike_ignored_after_long_gap():
    qc = QualityControl()
    qc.check(r(0, air_temp_c=1.0), NOW)
    _, issues = qc.check(r(90, air_temp_c=9.5), NOW)
    assert issues == []


def test_spike_baseline_survives_partial_reading():
    qc = QualityControl()
    qc.check(r(0, air_temp_c=1.0, rh_pct=80), NOW)
    qc.check(r(5, rh_pct=81), NOW)
    _, issues = qc.check(r(10, air_temp_c=12.0, rh_pct=81), NOW)
    assert ("air_temp_c", "spike") in codes(issues)


def test_stuck_sensor_warns():
    qc = QualityControl(QcConfig().tune("air_temp_c", stuck_after=3))
    found = []
    for i in range(4):
        _, issues = qc.check(r(i * 5, air_temp_c=2.0), NOW)
        found.extend(codes(issues))
    assert found.count(("air_temp_c", "stuck")) == 2


def test_dew_point_above_air_rejected():
    qc = QualityControl()
    out, issues = qc.check(r(air_temp_c=1.0, dew_point_c=4.0), NOW)
    assert ("dew_point_c", "above_air_temp") in codes(issues)
    assert out.dew_point_c is None
    assert out.air_temp_c == 1.0


def test_low_battery_warns_but_keeps_data():
    qc = QualityControl()
    out, issues = qc.check(r(air_temp_c=1.0, battery_v=11.2), NOW)
    assert codes(issues) == [("battery_v", "low_battery")]
    assert issues[0].severity is Severity.WARN
    assert out.battery_v == 11.2


def test_stations_are_independent():
    qc = QualityControl()
    qc.check(r(0, station="a", air_temp_c=1.0), NOW)
    _, issues = qc.check(r(5, station="b", air_temp_c=9.0), NOW)
    assert issues == []


def test_run_sorts_input_and_reset():
    qc = QualityControl()
    batch = [r(10, air_temp_c=1.2), r(0, air_temp_c=1.0), r(5, air_temp_c=1.1)]
    results = list(qc.run(batch, NOW))
    assert [x[0].observed_at for x in results] == sorted(x.observed_at for x in batch)
    assert all(not issues for _, issues in results)
    qc.reset("nw-tower")
    _, issues = qc.check(r(0, air_temp_c=1.0), NOW)
    assert issues == []
    qc.reset()


def test_tune_unknown_field():
    with pytest.raises(KeyError):
        QcConfig().tune("soil_temp_c", lo=0)


def test_tune_does_not_touch_shared_registry():
    from budline.stations.fields import FIELDS

    QcConfig().tune("air_temp_c", hi=10)
    assert FIELDS["air_temp_c"].hi == 50.0
