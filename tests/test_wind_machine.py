from datetime import UTC, datetime, timedelta

import pytest

from budline.equipment import Conditions, PowerSource, Verdict, WindMachine, WindRules
from budline.equipment import wind_machine as wm

NOW = datetime(2025, 4, 12, 11, 0, tzinfo=UTC)
SUNRISE = datetime(2025, 4, 12, 13, 20, tzinfo=UTC)
CRIT = -2.2


def cond(canopy, inversion=2.0, wind=0.5, at=NOW, sunrise=SUNRISE):
    return Conditions(at, canopy, CRIT, inversion, wind, sunrise)


@pytest.fixture
def machine():
    return WindMachine("wm-3")


def test_machine_validation():
    with pytest.raises(ValueError):
        WindMachine("x", efficiency=0)
    with pytest.raises(ValueError):
        WindMachine("x", coverage_radius_m=0)


def test_coverage_area(machine):
    assert machine.coverage_ha == pytest.approx(3.8, abs=0.05)


def test_gain_falls_with_distance(machine):
    near = machine.gain_at(3.0, 0)
    edge = machine.gain_at(3.0, machine.coverage_radius_m)
    assert near == pytest.approx(1.2)
    assert edge / near == pytest.approx(0.334, abs=0.01)
    assert machine.gain_at(-1.0, 10) == 0.0


def test_run_cost():
    diesel = WindMachine("d", fuel_l_per_h=30)
    assert diesel.run_cost(4, fuel_price=1.25) == pytest.approx(150)
    electric = WindMachine("e", power=PowerSource.ELECTRIC, electric_kw=82)
    assert electric.run_cost(2, kwh_price=0.11) == pytest.approx(18.04)
    with pytest.raises(ValueError):
        diesel.run_cost(-1)


def test_stays_off_when_warm(machine):
    d = wm.decide(machine, cond(CRIT + 4), None)
    assert d.verdict is Verdict.STAY_OFF
    assert not d.running


def test_starts_near_critical_with_inversion(machine):
    d = wm.decide(machine, cond(CRIT + 0.6, inversion=3.0), None)
    assert d.verdict is Verdict.START
    assert "strong inversion" in d.reasons
    assert d.expected_gain_c == pytest.approx(1.2)


@pytest.mark.parametrize(
    ("inv", "wind", "fragment"),
    [(0.4, 0.5, "inversion"), (None, 0.5, "no inversion"), (2.0, 4.0, "wind")],
)
def test_blocked_start(machine, inv, wind, fragment):
    d = wm.decide(machine, cond(CRIT + 0.2, inversion=inv, wind=wind), None)
    assert d.verdict is Verdict.STAY_OFF
    assert any(fragment in r for r in d.reasons)


def test_minimum_runtime_holds(machine):
    d = wm.decide(machine, cond(CRIT + 5, inversion=0.1), NOW - timedelta(minutes=10))
    assert d.verdict is Verdict.KEEP_RUNNING


def test_stops_when_inversion_gone_and_safe(machine):
    d = wm.decide(machine, cond(CRIT + 0.5, inversion=0.2), NOW - timedelta(hours=2))
    assert d.verdict is Verdict.STOP


def test_keeps_running_below_critical_even_without_inversion(machine):
    d = wm.decide(machine, cond(CRIT - 0.3, inversion=0.2), NOW - timedelta(hours=2))
    assert d.verdict is Verdict.KEEP_RUNNING


def test_holds_until_after_sunrise(machine):
    d = wm.decide(machine, cond(CRIT + 2.0), NOW - timedelta(hours=2))
    assert d.verdict is Verdict.KEEP_RUNNING
    assert "sunrise" in d.reasons[0]
    later = SUNRISE + timedelta(minutes=45)
    d2 = wm.decide(machine, cond(CRIT + 2.0, at=later), NOW - timedelta(hours=2))
    assert d2.verdict is Verdict.STOP


def test_stops_without_sunrise_info(machine):
    d = wm.decide(machine, cond(CRIT + 2.0, sunrise=None), NOW - timedelta(hours=2))
    assert d.verdict is Verdict.STOP


def test_custom_rules(machine):
    rules = WindRules(start_margin_c=3.0, min_inversion_c=0.5)
    d = wm.decide(machine, cond(CRIT + 2.5, inversion=0.7), None, rules)
    assert d.verdict is Verdict.START


def test_blade_lockout_stops_even_when_cold(machine):
    d = wm.decide(machine, cond(CRIT - 1, wind=10.0), NOW - timedelta(minutes=5))
    assert d.verdict is Verdict.STOP
    assert "lockout" in d.reasons[0]
    assert wm.decide(machine, cond(CRIT - 1, wind=10.0), None).verdict is Verdict.STAY_OFF


def test_warns_when_fan_cannot_keep_up(machine):
    d = wm.decide(machine, cond(CRIT - 2.0, inversion=1.5), NOW - timedelta(hours=1))
    assert d.verdict is Verdict.KEEP_RUNNING
    assert d.warnings and "another method" in d.warnings[0]
