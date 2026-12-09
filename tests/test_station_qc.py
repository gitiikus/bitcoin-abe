from datetime import UTC, datetime, timedelta

import pytest

from budline.stations import QcConfig, QualityControl, Reading, Severity

T0 = datetime(2025, 4, 12, 3, 0, tzinfo=UTC)
NOW = T0 + timedelta(hours=2)


def r(minutes=0, station="nw-tower", **kw):
    return Reading(station, T0 + timedelta(minutes=minutes), **kw)


def test_clean_reading_passes():
    qc = QualityControl()
    res = qc.check(r(air_temp_c=0.4, rh_pct=88, wind_speed_mps=0.8, battery_v=12.7), NOW)
    assert res.issues == ()
    assert res.reading.flags == frozenset()


def test_out_of_range_field_dropped():
    qc = QualityControl()
    res = qc.check(r(air_temp_c=-99.0, rh_pct=80), NOW)
    assert ("air_temp_c", "out_of_range") in res.codes()
    assert res.reading.air_temp_c is None
    assert res.reading.rh_pct == 80
    assert res.reading.partial


def test_everything_bad_is_rejected():
    qc = QualityControl()
    res = qc.check(r(air_temp_c=99.0), NOW)
    assert res.reading.rejected


def test_future_timestamp_rejected():
    qc = QualityControl()
    res = qc.check(r(minutes=600, air_temp_c=1.0), NOW)
    assert res.codes() == [("observed_at", "future_timestamp")]
    assert res.issues[0].severity is Severity.REJECT
    assert res.reading.rejected


def test_duplicate_timestamp_rejected():
    qc = QualityControl()
    qc.check(r(air_temp_c=1.0), NOW)
    res = qc.check(r(air_temp_c=1.1), NOW)
    assert res.codes() == [("observed_at", "duplicate")]


def test_out_of_order_warns():
    qc = QualityControl()
    qc.check(r(minutes=10, air_temp_c=1.0), NOW)
    res = qc.check(r(minutes=5, air_temp_c=1.0), NOW)
    assert ("observed_at", "out_of_order") in res.codes()


def test_spike_detected_within_window():
    qc = QualityControl()
    qc.check(r(0, air_temp_c=1.0), NOW)
    res = qc.check(r(5, air_temp_c=9.5), NOW)
    assert ("air_temp_c", "spike") in res.codes()
    assert res.reading.air_temp_c is None


def test_spike_ignored_after_long_gap():
    qc = QualityControl()
    qc.check(r(0, air_temp_c=1.0), NOW)
    res = qc.check(r(90, air_temp_c=9.5), NOW)
    assert res.issues == ()


def test_spike_baseline_survives_partial_reading():
    qc = QualityControl()
    qc.check(r(0, air_temp_c=1.0, rh_pct=80), NOW)
    qc.check(r(5, rh_pct=81), NOW)
    res = qc.check(r(10, air_temp_c=12.0, rh_pct=81), NOW)
    assert ("air_temp_c", "spike") in res.codes()


def test_stuck_sensor_warns():
    qc = QualityControl(QcConfig().tune("air_temp_c", stuck_after=3))
    found = []
    for i in range(4):
        res = qc.check(r(i * 5, air_temp_c=2.0), NOW)
        found.extend(res.codes())
    assert found.count(("air_temp_c", "stuck")) == 2


def test_dew_point_above_air_rejected():
    qc = QualityControl()
    res = qc.check(r(air_temp_c=1.0, dew_point_c=4.0), NOW)
    assert ("dew_point_c", "above_air_temp") in res.codes()
    assert res.reading.dew_point_c is None
    assert res.reading.air_temp_c == 1.0


def test_low_battery_warns_but_keeps_data():
    qc = QualityControl()
    res = qc.check(r(air_temp_c=1.0, battery_v=11.2), NOW)
    assert res.codes() == [("battery_v", "low_battery")]
    assert res.issues[0].severity is Severity.WARN
    assert res.reading.battery_v == 11.2


def test_stations_are_independent():
    qc = QualityControl()
    qc.check(r(0, station="a", air_temp_c=1.0), NOW)
    res = qc.check(r(5, station="b", air_temp_c=9.0), NOW)
    assert res.issues == ()


def test_run_sorts_input_and_reset():
    qc = QualityControl()
    batch = [r(10, air_temp_c=1.2), r(0, air_temp_c=1.0), r(5, air_temp_c=1.1)]
    results = list(qc.run(batch, NOW))
    assert [x.reading.observed_at for x in results] == sorted(x.observed_at for x in batch)
    assert all(not x.issues for x in results)
    qc.reset("nw-tower")
    res = qc.check(r(0, air_temp_c=1.0), NOW)
    assert res.issues == ()
    qc.reset()


def test_tune_unknown_field():
    with pytest.raises(KeyError):
        QcConfig().tune("soil_temp_c", lo=0)


def test_tune_does_not_touch_shared_registry():
    from budline.stations.fields import FIELDS

    QcConfig().tune("air_temp_c", hi=10)
    assert FIELDS["air_temp_c"].hi == 50.0


def test_prime_restores_spike_baseline():
    qc = QualityControl()
    assert qc.prime([r(0, air_temp_c=1.0), r(5, air_temp_c=1.2)]) == 2
    res = qc.check(r(10, air_temp_c=9.0), NOW)
    assert ("air_temp_c", "spike") in res.codes()


def test_prime_marks_timestamps_seen():
    qc = QualityControl()
    qc.prime([r(0, air_temp_c=1.0)])
    res = qc.check(r(0, air_temp_c=1.0), NOW)
    assert res.codes() == [("observed_at", "duplicate")]


def test_prime_skips_repeats_and_counts_runs():
    qc = QualityControl(QcConfig().tune("air_temp_c", stuck_after=3))
    primed = qc.prime([r(0, air_temp_c=2.0), r(5, air_temp_c=2.0), r(5, air_temp_c=2.0)])
    assert primed == 2
    res = qc.check(r(10, air_temp_c=2.0), NOW)
    assert ("air_temp_c", "stuck") in res.codes()


def test_rejected_reading_does_not_become_baseline():
    qc = QualityControl()
    qc.check(r(0, air_temp_c=1.0), NOW)
    qc.check(r(5, air_temp_c=99.0), NOW)
    res = qc.check(r(10, air_temp_c=1.5), NOW)
    assert res.issues == ()
