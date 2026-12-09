from datetime import UTC, datetime, timedelta

import pytest

from budline.config import Settings
from budline.engine import (
    EvaluationContext,
    RiskBands,
    RiskLevel,
    StageState,
    StationLink,
    classify_risk,
    estimate_canopy,
    evaluate_block,
    minutes_below,
)
from budline.equipment import SprinklerZone, Verdict, WindMachine
from budline.equipment.heater import HeaterKind, HeaterSet
from budline.forecast import Projection
from budline.phenology import DEFAULT_TABLES, critical_table
from budline.stations import Reading
from budline.stations.series import Series
from tests.factories import FROST_NIGHT, make_block, trailing_series

NOW = FROST_NIGHT
SUNRISE = datetime(2025, 4, 12, 13, 20, tzinfo=UTC)
BLOOM = critical_table("apple").stage("full_bloom")
CTX = EvaluationContext(NOW)


def test_block_validation():
    with pytest.raises(ValueError):
        make_block(area_ha=0)
    with pytest.raises(ValueError):
        make_block(stations=(StationLink("a"), StationLink("a")))
    with pytest.raises(ValueError):
        StationLink("a", weight=0)
    with pytest.raises(ValueError):
        StageState("full_bloom", progress=2)


def test_block_threshold_interpolates():
    b = make_block()
    th = b.threshold(DEFAULT_TABLES, StageState("green_tip", 0.5))
    table = critical_table("apple")
    assert th.t10_c == pytest.approx((table.stage("green_tip").t10_c + table.stage("half_inch_green").t10_c) / 2)


def test_equipment_ids():
    b = make_block(
        wind_machines=(WindMachine("wm1"),),
        sprinkler_zones=(SprinklerZone("z1", 2, 3),),
        heaters=(HeaterSet("h1", HeaterKind.PROPANE, 30, 1),),
    )
    assert b.equipment_ids == ["wm1", "z1", "h1"]


def test_minutes_below_counts_trailing_run():
    s = trailing_series("a", [0.0, -2.5, -2.6, -3.0, -3.1])
    assert minutes_below(s, -2.22, 0.0, NOW - timedelta(hours=1)) == 30
    assert minutes_below(s, -5.0, 0.0, NOW - timedelta(hours=1)) == 0
    assert minutes_below(s, -2.22, -2.5, NOW - timedelta(hours=1)) == 40
    assert minutes_below(Series(), -2.0, 0.0, NOW) == 0


@pytest.mark.parametrize(
    ("now", "proj", "minutes", "level"),
    [
        (10.0, 8.0, 0, RiskLevel.CLEAR),
        (0.5, None, 0, RiskLevel.WATCH),
        (None, -1.0, 0, RiskLevel.WATCH),
        (None, -3.0, 0, RiskLevel.WARNING),
        (-1.0, None, 0, RiskLevel.WARNING),
        (-2.0, None, 0, RiskLevel.CRITICAL),
        (-3.0, -4.0, 45, RiskLevel.DAMAGE_LIKELY),
    ],
)
def test_classify_risk(now, proj, minutes, level):
    call = classify_risk(BLOOM, now, proj, minutes)
    assert call.level is level


def test_classify_risk_no_data():
    call = classify_risk(BLOOM, None, None)
    assert call.level is RiskLevel.CLEAR
    assert call.reasons == ("no temperature data",)


def test_custom_bands():
    call = classify_risk(BLOOM, BLOOM.t10_c + 4.0, None, bands=RiskBands(watch_c=5.0))
    assert call.level is RiskLevel.WATCH
    assert RiskLevel.WATCH.label == "watch"


def test_estimate_canopy_weights_offsets_and_stale():
    b = make_block(
        stations=(StationLink("a", weight=3), StationLink("b", weight=1, offset_c=-1.0), StationLink("c")),
        cold_offset_c=-0.5,
    )
    stations = {
        "a": trailing_series("a", [1.0], upper_delta=2.0, rh=80, wind=0.4),
        "b": trailing_series("b", [3.0], wind=1.2),
        "c": Series([Reading("c", NOW - timedelta(hours=1), air_temp_c=0.0)]),
    }
    est = estimate_canopy(b, stations, NOW)
    assert est.temp_c == pytest.approx((1.0 * 3 + 2.0 * 1) / 4 - 0.5)
    assert est.inversion_c == pytest.approx(2.0)
    assert est.wind_mps == 1.2
    assert est.stations_used == ("a", "b")
    assert est.stale == ("c",)
    assert est.dew_point_c is not None


def test_evaluate_block_calm_night_starts_equipment():
    b = make_block(
        wind_machines=(WindMachine("wm1"),),
        sprinkler_zones=(SprinklerZone("z1", 2, 3),),
    )
    stations = {"st-a": trailing_series("st-a", [1.0, 0.0, -1.2, -1.8], upper_delta=2.5, rh=85, wind=0.3)}
    a = evaluate_block(b, StageState("full_bloom"), stations, EvaluationContext(NOW, sunrise=SUNRISE))
    assert a.level is RiskLevel.CRITICAL
    assert a.decisions["wm1"].verdict is Verdict.START
    assert a.decisions["z1"].verdict is Verdict.START
    assert sorted(a.to_start()) == ["wm1", "z1"]
    assert a.with_verdict(Verdict.STOP) == []
    assert 0 < a.kill_fraction_now < 0.1


def test_evaluate_block_uses_pessimistic_projection():
    stations = {"st-a": trailing_series("st-a", [6.0, 5.5], rh=60)}
    proj = Projection("blend", -1.5, 0.6)
    a = evaluate_block(make_block(cold_offset_c=-0.5), StageState("full_bloom"), stations, CTX, projection=proj)
    assert a.projected_min_c == pytest.approx(proj.pessimistic_c - 0.5)
    assert a.level is RiskLevel.WARNING


def test_evaluate_block_without_data_skips_equipment():
    b = make_block(wind_machines=(WindMachine("wm1"),))
    a = evaluate_block(b, StageState("full_bloom"), {}, CTX)
    assert a.canopy.temp_c is None
    assert a.decisions == {}
    assert any("no canopy" in n for n in a.notes)
    assert any("stale" in n for n in a.notes)


def test_evaluate_block_running_equipment_passed_through():
    b = make_block(heaters=(HeaterSet("h1", HeaterKind.RETURN_STACK, 40, 1),))
    stations = {"st-a": trailing_series("st-a", [4.0, 4.5])}
    ctx = EvaluationContext(NOW, running={"h1": NOW - timedelta(hours=3)})
    a = evaluate_block(b, StageState("full_bloom"), stations, ctx)
    assert a.decisions["h1"].verdict is Verdict.STOP


def test_damage_flag_after_long_cold_spell():
    temps = [-3.0] * 7
    a = evaluate_block(make_block(), StageState("full_bloom"), {"st-a": trailing_series("st-a", temps)}, CTX)
    assert a.level is RiskLevel.DAMAGE_LIKELY
    assert a.risk.minutes_below_t10 == 60


def test_context_from_settings_controls_staleness():
    ctx = EvaluationContext.from_settings(Settings(stale_station_minutes=90), NOW)
    old = Series([Reading("st-a", NOW - timedelta(hours=1), air_temp_c=0.0)])
    assert evaluate_block(make_block(), StageState("full_bloom"), {"st-a": old}, ctx).canopy.temp_c == 0.0
    assert evaluate_block(make_block(), StageState("full_bloom"), {"st-a": old}, CTX).canopy.temp_c is None


def test_short_lookback_limits_damage_run():
    temps = [-3.0] * 7
    ctx = EvaluationContext(NOW, damage_lookback=timedelta(minutes=20))
    a = evaluate_block(make_block(), StageState("full_bloom"), {"st-a": trailing_series("st-a", temps)}, ctx)
    assert a.risk.minutes_below_t10 == 20


def test_canopy_takes_each_field_from_its_freshest_reading():
    rs = Series(
        [
            Reading("st-a", NOW - timedelta(minutes=10), air_temp_c=0.5, rh_pct=85, wind_speed_mps=0.6),
            Reading("st-a", NOW, air_temp_c=0.2),
        ]
    )
    est = estimate_canopy(make_block(), {"st-a": rs}, NOW)
    assert est.temp_c == pytest.approx(0.2)
    assert est.dew_point_c is not None
    assert est.wind_mps == 0.6


def test_canopy_ignores_stale_humidity():
    rs = Series(
        [
            Reading("st-a", NOW - timedelta(hours=2), air_temp_c=3.0, rh_pct=50),
            Reading("st-a", NOW, air_temp_c=0.2),
        ]
    )
    assert estimate_canopy(make_block(), {"st-a": rs}, NOW).dew_point_c is None


def test_inversion_respects_station_sensor_heights():
    rs = trailing_series("st-a", [0.0, 0.0], upper_delta=2.0)
    default = estimate_canopy(make_block(), {"st-a": rs}, NOW)
    tall = estimate_canopy(make_block(), {"st-a": rs}, NOW, sensor_heights={"st-a": (1.5, 15.0)})
    assert default.inversion_c == pytest.approx(2.0)
    assert tall.inversion_c < default.inversion_c


def test_series_minutes_at_or_below():
    s = trailing_series("x", [0.0, -2.5, None, -2.6])
    assert s.minutes_at_or_below("air_temp_c", -2.2) == 20
    assert s.minutes_at_or_below("air_temp_c", -3.0) == 0


def test_payload_is_json_ready():
    import json

    b = make_block(wind_machines=(WindMachine("wm1"),))
    stations = {"st-a": trailing_series("st-a", [0.5, -1.9], upper_delta=2.5, rh=85, wind=0.3)}
    a = evaluate_block(b, StageState("full_bloom", 0.2, source="scout"), stations, CTX)
    payload = json.loads(json.dumps(a.to_payload(StageState("full_bloom", 0.2, source="scout"))))
    assert payload["stage"] == "full_bloom"
    assert payload["stage_source"] == "scout"
    assert payload["decisions"]["wm1"]["verdict"] == "start"
    assert "stage" not in a.to_payload()


@pytest.mark.parametrize(("night", "expected"), [(True, 1.0 - 0.6), (False, 1.0 + 0.65)])
def test_height_adjusted(night, expected):
    from budline.engine.evaluate import height_adjusted

    assert height_adjusted(1.0, 300.0, 200.0, night) == pytest.approx(expected)


def test_virtual_canopy_when_linked_stations_are_silent():
    b = make_block(elevation_m=220.0, cold_offset_c=-0.3)
    stations = {
        "st-a": Series([Reading("st-a", NOW - timedelta(hours=2), air_temp_c=5.0)]),
        "ridge": trailing_series("ridge", [2.0, 1.0], wind=0.4),
        "valley": trailing_series("valley", [0.0, -0.5]),
        "nowhere": trailing_series("nowhere", [9.0]),
    }
    elevations = {"ridge": 320.0, "valley": 200.0}
    est = estimate_canopy(b, stations, NOW, elevations=elevations, night=True)
    assert est.virtual
    assert set(est.stations_used) == {"virtual:ridge", "virtual:valley"}
    ridge = 1.0 - 0.6
    valley = -0.5 + 0.12
    w_ridge, w_valley = 1 / (1 + 100 / 50), 1 / (1 + 20 / 50)
    assert est.temp_c == pytest.approx((ridge * w_ridge + valley * w_valley) / (w_ridge + w_valley) - 0.3)
    assert est.wind_mps == 0.4


def test_no_virtual_without_elevations():
    b = make_block()
    est = estimate_canopy(b, {"ridge": trailing_series("ridge", [1.0])}, NOW)
    assert est.temp_c is None
    assert not est.virtual


def test_virtual_note_in_assessment():
    b = make_block(elevation_m=200.0)
    stations = {"ridge": trailing_series("ridge", [0.5])}
    ctx = EvaluationContext(NOW, elevations={"ridge": 250.0})
    a = evaluate_block(b, StageState("full_bloom"), stations, ctx)
    assert a.canopy.virtual
    assert any("borrowed from other stations" in n for n in a.notes)
