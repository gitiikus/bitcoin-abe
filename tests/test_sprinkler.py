import math
from datetime import UTC, datetime, timedelta

import pytest

from budline import psychro
from budline.equipment import SprinklerRules, SprinklerZone, Verdict, WaterSource
from budline.equipment import sprinkler as sp
from tests.factories import conditions

NOW = datetime(2025, 4, 12, 10, 0, tzinfo=UTC)
SUNRISE = datetime(2025, 4, 12, 13, 20, tzinfo=UTC)
CRIT = -2.2


def zone(**kw):
    base = {"zone_id": "z1", "area_ha": 2.0, "rate_mm_h": 3.0}
    base.update(kw)
    return SprinklerZone(**base)


def cond(air, dew=-6.0, at=NOW, wet_bulb=None, sunrise=SUNRISE):
    return conditions(air, at=at, sunrise=sunrise, dew_point_c=dew, wet_bulb_c=wet_bulb)


def test_zone_flow():
    z = zone()
    assert z.flow_m3_h == pytest.approx(60.0)
    assert z.flow_l_s == pytest.approx(16.67, abs=0.01)


@pytest.mark.parametrize("kw", [{"area_ha": 0}, {"rate_mm_h": -1}, {"rotation_s": 0}])
def test_zone_validation(kw):
    with pytest.raises(ValueError):
        zone(**kw)


def test_water_source_hours():
    pond = WaterSource("pond", pump_m3_h=200, stored_m3=1200, recharge_m3_h=20)
    assert pond.hours_available(140) == pytest.approx(10.0)
    assert pond.hours_available(250) == 0.0
    assert pond.hours_available(0) == math.inf
    assert pond.hours_available(15) == math.inf
    well = WaterSource("well", pump_m3_h=100)
    assert well.hours_available(90) == math.inf


def test_required_rate_grows_with_cold_and_wind():
    calm = sp.required_rate_mm_h(-3.0, 0.5)
    windy = sp.required_rate_mm_h(-3.0, 3.0)
    colder = sp.required_rate_mm_h(-5.0, 0.5)
    assert 1.0 < calm < 4.0
    assert windy > calm
    assert colder > calm


def test_required_rate_accounts_for_dry_air():
    humid = sp.required_rate_mm_h(-2.0, 1.0, dew_point_c=-2.5)
    dry = sp.required_rate_mm_h(-2.0, 1.0, dew_point_c=-12.0)
    assert dry > humid


def test_required_rate_zero_above_freezing_wet_bulb():
    assert sp.required_rate_mm_h(1.5, 1.0) == 0.0
    with pytest.raises(ValueError):
        sp.required_rate_mm_h(-2, 1, efficiency=0)


def test_start_air_temp_dry_air_is_warmer():
    humid = sp.start_air_temp(CRIT, -3.0)
    dry = sp.start_air_temp(CRIT, -10.0)
    assert dry > humid > CRIT
    assert psychro.wet_bulb(dry, -10.0) == pytest.approx(CRIT + 1.0, abs=0.02)


def test_ice_accumulation():
    assert sp.ice_accumulation_mm(3.0, 8.0) == pytest.approx(13.09, abs=0.01)


def test_starts_at_trigger():
    trigger = sp.start_air_temp(CRIT, -6.0)
    d = sp.decide(zone(), cond(trigger - 0.05), None)
    assert d.verdict is Verdict.START
    d = sp.decide(zone(), cond(trigger + 0.5), None)
    assert d.verdict is Verdict.STAY_OFF


def test_start_without_dew_point_uses_wide_margin():
    assert sp.decide(zone(), cond(CRIT + 2.0, dew=None), None).verdict is Verdict.START
    assert sp.decide(zone(), cond(CRIT + 6.0, dew=None), None).verdict is Verdict.STAY_OFF


def test_slow_rotation_warns():
    d = sp.decide(zone(rotation_s=90), cond(5.0), None)
    assert any("rotation" in w for w in d.warnings)


def test_never_stops_before_sunrise():
    d = sp.decide(zone(), cond(3.0, dew=1.0), NOW - timedelta(hours=3))
    assert d.verdict is Verdict.KEEP_RUNNING


AFTER = SUNRISE + timedelta(hours=1)


@pytest.mark.parametrize(
    ("air", "dew", "wet_bulb", "verdict", "fragment"),
    [
        (2.5, -1.0, None, Verdict.STOP, "clear of critical"),
        (0.5, -14.0, None, Verdict.KEEP_RUNNING, "still too close"),
        (1.0, None, -0.5, Verdict.STOP, "clear of critical"),
        (1.0, None, None, Verdict.KEEP_RUNNING, "no wet bulb"),
        (-0.5, -1.0, -0.6, Verdict.KEEP_RUNNING, "still too close"),
    ],
)
def test_after_sunrise_stop_rules(air, dew, wet_bulb, verdict, fragment):
    d = sp.decide(zone(), cond(air, dew=dew, at=AFTER, wet_bulb=wet_bulb), NOW)
    assert d.verdict is verdict
    assert fragment in d.reasons[0]


def test_ice_load_warning_after_long_run():
    d = sp.decide(zone(rate_mm_h=4.0), cond(-1.0), NOW - timedelta(hours=14), SprinklerRules(ice_load_warn_mm=20))
    assert any("ice" in w for w in d.warnings)


def test_plan_water_fits_by_priority():
    zones = [zone(zone_id="a", area_ha=2), zone(zone_id="b", area_ha=3), zone(zone_id="c", area_ha=1)]
    pond = WaterSource("pond", pump_m3_h=200, stored_m3=1200)
    plan = sp.plan_water(zones, pond, NOW, NOW + timedelta(hours=8), priority=["b", "c"])
    assert plan.zones == ("b", "c")
    assert plan.shortfall_zones == ("a",)
    assert plan.demand_m3_h == pytest.approx(120)
    assert plan.source("pond").hours_available == pytest.approx(10)
    assert not plan.feasible


def test_plan_water_all_fit():
    pond = WaterSource("pond", pump_m3_h=500)
    plan = sp.plan_water([zone(zone_id="a"), zone(zone_id="b")], pond, NOW, NOW + timedelta(hours=6))
    assert plan.feasible
    assert plan.zones == ("a", "b")
    assert plan.hours_needed == 6


def test_plan_water_splits_by_source():
    zones = [zone(zone_id="a", area_ha=3), zone(zone_id="b", area_ha=3), zone(zone_id="c", area_ha=1)]
    pond = WaterSource("pond", pump_m3_h=100)
    well = WaterSource("well", pump_m3_h=100)
    plan = sp.plan_water(
        zones, [pond, well], NOW, NOW + timedelta(hours=8), zone_sources={"a": "pond", "b": "pond", "c": "well"}
    )
    assert plan.source("pond").zones == ("a",)
    assert plan.source("well").zones == ("c",)
    assert plan.shortfall_zones == ("b",)
    assert plan.source("lake") is None


def test_plan_water_flags_unmapped_zones():
    zones = [zone(zone_id="a"), zone(zone_id="x")]
    plan = sp.plan_water(
        zones, [WaterSource("p", 500), WaterSource("q", 500)], NOW, NOW + timedelta(hours=4), zone_sources={"a": "p"}
    )
    assert plan.unsourced_zones == ("x",)
    assert plan.zones == ("a",)
    assert not plan.feasible


def test_plan_water_bad_window():
    with pytest.raises(ValueError):
        sp.plan_water([], WaterSource("p", 10), NOW, NOW)


def test_high_blocks_start_sprinklers_warmer():
    from budline.units import station_pressure_kpa

    low = sp.start_air_temp(CRIT, -8.0)
    high = sp.start_air_temp(CRIT, -8.0, pressure_kpa=station_pressure_kpa(900))
    assert high > low
    trigger_low = low - 0.05
    assert sp.decide(zone(), cond(trigger_low, dew=-8.0), None).verdict is Verdict.START
    hill = conditions(high - 0.05, dew_point_c=-8.0, pressure_kpa=station_pressure_kpa(900))
    assert sp.decide(zone(), hill, None).verdict is Verdict.START
