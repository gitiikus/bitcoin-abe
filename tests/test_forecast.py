import math
from datetime import UTC, date, datetime, timedelta

import pytest

from budline.forecast import (
    CoolingCurve,
    NightRecord,
    OvernightForecast,
    Projection,
    calibrate_site,
    curve_projection,
    fit_cooling_curve,
    forecast_night,
    site_projection,
)
from budline.solar import Night
from budline.stations import Reading

SUNSET = datetime(2025, 4, 13, 2, 40, tzinfo=UTC)
SUNRISE = SUNSET + timedelta(hours=10, minutes=40)
NIGHT = Night(date(2025, 4, 12), SUNSET, SUNRISE)


def cooling(hours, t0=9.0, k=2.6, dew=None, station="s", noise=None):
    out = []
    for i, h in enumerate(hours):
        t = t0 - k * math.sqrt(h) + (noise[i] if noise else 0.0)
        out.append(Reading(station, SUNSET + timedelta(hours=h), air_temp_c=t, dew_point_c=dew))
    return out


def history(n=10):
    nights = []
    for i in range(n):
        t = 8 + (i % 5)
        td = -4 + (i % 3)
        observed = -3.0 + 0.4 * t + 0.6 * td + (0.1 if i % 2 else -0.1)
        nights.append(NightRecord(date(2025, 3, 1) + timedelta(days=i), t, td, observed))
    return nights


def test_calibrate_site_recovers_coefficients():
    f = calibrate_site(history(12))
    assert f.temp_coef == pytest.approx(0.4, abs=0.05)
    assert f.dew_coef == pytest.approx(0.6, abs=0.05)
    assert f.nights == 12
    assert f.residual_sd < 0.2


def test_calibrate_site_needs_enough_nights():
    with pytest.raises(ValueError):
        calibrate_site(history(4))


def test_site_projection_notes_short_history():
    f = calibrate_site(history(8))
    p = site_projection(f, 10, -3)
    assert p.method == "site_formula"
    assert p.sd_c >= 0.3
    assert any("8 nights" in n for n in p.notes)


def test_fit_cooling_curve_exact():
    curve = fit_cooling_curve(cooling([0.25, 1, 2, 3, 4]), SUNSET)
    assert curve.t0_c == pytest.approx(9.0)
    assert curve.k == pytest.approx(2.6)
    assert curve.hours_observed == 4
    assert curve.at(9) == pytest.approx(9.0 - 2.6 * 3)
    assert curve.at(-1) == pytest.approx(9.0)


def test_fit_cooling_curve_ignores_pre_sunset_and_missing():
    rs = cooling([0.5, 1, 2, 3])
    rs.append(Reading("s", SUNSET - timedelta(hours=1), air_temp_c=15.0))
    rs.append(Reading("s", SUNSET + timedelta(hours=3.5), rh_pct=80))
    curve = fit_cooling_curve(rs, SUNSET)
    assert curve.t0_c == pytest.approx(9.0)


def test_fit_cooling_curve_needs_points():
    with pytest.raises(ValueError):
        fit_cooling_curve(cooling([1, 2]), SUNSET)


def test_curve_projection_without_dew_point():
    curve = CoolingCurve(9.0, 2.6, 0.99, 0.1, 4.0)
    p = curve_projection(curve, NIGHT)
    expected = 9.0 - 2.6 * math.sqrt(10 + 40 / 60)
    assert p.min_c == pytest.approx(expected)
    assert p.notes == ()


def test_curve_projection_damped_below_dew_point():
    curve = CoolingCurve(9.0, 2.6, 0.99, 0.1, 4.0)
    p = curve_projection(curve, NIGHT, dew_point_c=3.0)
    raw = 9.0 - 2.6 * math.sqrt(10 + 40 / 60)
    assert p.min_c == pytest.approx(3.0 - (3.0 - raw) * 0.5)
    assert p.min_c > raw
    assert "dew point" in p.notes[0]


def test_curve_projection_flat_when_warming():
    p = curve_projection(CoolingCurve(5.0, -0.3, 0.9, 0.1, 3.0), NIGHT)
    assert p.min_c == 5.0
    assert "not falling" in p.notes[0]


def test_uncertainty_grows_with_extrapolation_and_bad_fit():
    short = curve_projection(CoolingCurve(9, 2.6, 0.95, 0.3, 1.0), NIGHT)
    long = curve_projection(CoolingCurve(9, 2.6, 0.95, 0.3, 8.0), NIGHT)
    bad = curve_projection(CoolingCurve(9, 2.6, 0.3, 0.3, 8.0), NIGHT)
    assert short.sd_c > long.sd_c
    assert bad.sd_c > long.sd_c
    assert any("poor curve fit" in n for n in bad.notes)


def test_pessimistic_bound():
    assert Projection("x", 0.0, 1.0).pessimistic_c == pytest.approx(-1.645)


def test_blend_weights_by_precision():
    fc = OvernightForecast(NIGHT, [Projection("a", -2.0, 0.5), Projection("b", 0.0, 1.0)])
    best = fc.best
    assert best.method == "blend"
    assert -2.0 < best.min_c < -1.0
    assert best.sd_c < 0.5


def test_best_single_and_empty():
    assert OvernightForecast(NIGHT).best is None
    only = Projection("a", -1.0, 0.4)
    assert OvernightForecast(NIGHT, [only]).best is only


def test_forecast_night_uses_both_methods():
    rs = cooling([0, 0.5, 1, 1.5, 2, 2.5, 3], dew=-4.0)
    fc = forecast_night(NIGHT, rs, calibrate_site(history(10)))
    assert [p.method for p in fc.projections] == ["site_formula", "cooling_curve"]
    assert fc.best is not None


def test_forecast_night_without_sunset_reading_skips_formula():
    rs = cooling([1.5, 2, 2.5, 3], dew=-4.0)
    fc = forecast_night(NIGHT, rs, calibrate_site(history(10)))
    assert [p.method for p in fc.projections] == ["cooling_curve"]


def test_forecast_night_too_early_for_curve():
    rs = cooling([0, 0.25], dew=-4.0)
    fc = forecast_night(NIGHT, rs)
    assert fc.projections == []


def test_night_validates_window():
    with pytest.raises(ValueError):
        Night(date(2025, 4, 12), SUNRISE, SUNSET)


def test_forecast_night_ignores_readings_after_sunrise():
    rs = cooling([0.5, 1, 1.5, 2])
    rs += [Reading("s", SUNRISE + timedelta(hours=h), air_temp_c=15.0) for h in (1, 2, 3)]
    fc = forecast_night(NIGHT, rs)
    assert fc.projections[0].min_c < 2.0


def test_fit_cooling_curve_smoothing_buckets():
    noise = [0.4, -0.4, 0.3, -0.3, 0.2, -0.2, 0.1, -0.1]
    hours = [0.25, 0.5, 1.25, 1.5, 2.25, 2.5, 3.25, 3.5]
    rs = cooling(hours, noise=noise)
    raw = fit_cooling_curve(rs, SUNSET)
    smooth = fit_cooling_curve(rs, SUNSET, smooth=timedelta(hours=1))
    assert smooth.residual_sd < raw.residual_sd


def test_fit_cooling_curve_smoothing_needs_enough_buckets():
    with pytest.raises(ValueError):
        fit_cooling_curve(cooling([0.1, 0.2, 0.3, 0.4, 0.5]), SUNSET, smooth=timedelta(hours=1))


def test_forecast_night_ignores_readings_without_temp_at_sunset():
    rs = cooling([0.5, 1, 1.5, 2, 2.5], dew=-4.0)
    rs.append(Reading("s", SUNSET, rh_pct=60))
    fc = forecast_night(NIGHT, rs, calibrate_site(history(10)))
    assert [p.method for p in fc.projections] == ["site_formula", "cooling_curve"]


def test_formula_json_roundtrip():
    from budline.forecast.history import formula_from_json, formula_to_json

    f = calibrate_site(history(10))
    assert formula_from_json(formula_to_json(f)) == f
    assert formula_from_json(None) is None
    assert formula_from_json({}) is None


def test_night_records_and_recalibrate_from_db(farm_db):
    from budline.db import readings as repo
    from budline.forecast.history import night_records, recalibrate
    from budline.ingest import ingest_readings
    from budline.solar import frost_night

    db, farm_id = farm_db
    lat, lon = 47.42, -120.31
    with db.transaction() as s:
        st = repo.station_by_code(s, farm_id, "nw-tower")
        for i in range(8):
            evening = date(2025, 4, 1) + timedelta(days=i)
            n = frost_night(evening, lat, lon)
            t0, td = 8.0 + i % 3, -4.0 + i % 2
            rows = [Reading("nw-tower", n.sunset + timedelta(minutes=30 * k),
                            air_temp_c=t0 - 0.8 * math.sqrt(k), dew_point_c=td) for k in range(20)]
            ingest_readings(s, st, rows, n.sunrise + timedelta(hours=1))
        recs = night_records(s, st, lat, lon, date(2025, 4, 8), nights=10)
        assert len(recs) == 8
        assert recs[0].sunset_temp_c > recs[0].observed_min_c
        formula = recalibrate(s, st, lat, lon, date(2025, 4, 8))
        assert formula is not None and formula.nights == 8
        assert st.site_formula["nights"] == 8
        assert recalibrate(s, st, lat, lon, date(2025, 3, 1)) is None
