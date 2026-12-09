from datetime import UTC, datetime, timedelta

import pytest

from budline.equipment import Conditions, Verdict
from budline.equipment.heater import HeaterKind, HeaterRules, HeaterSet, decide, fuel_needed

NOW = datetime(2025, 4, 12, 11, 0, tzinfo=UTC)
SUNRISE = datetime(2025, 4, 12, 13, 20, tzinfo=UTC)
CRIT = -2.2


def stacks(count=40, area=1.0, **kw):
    return HeaterSet("h1", HeaterKind.RETURN_STACK, count, area, **kw)


def cond(canopy, inversion=2.0, at=NOW, sunrise=SUNRISE):
    return Conditions(at, canopy, CRIT, inversion_c=inversion, sunrise=sunrise)


def test_validation():
    with pytest.raises(ValueError):
        stacks(count=0)
    with pytest.raises(ValueError):
        stacks(area=0)


def test_defaults_by_kind():
    h = stacks()
    assert h.kw == pytest.approx(1040)
    assert h.fuel_per_h == pytest.approx(104)
    assert h.fuel_unit == "L"
    assert h.density_per_ha == 40
    assert h.watts_per_m2 == pytest.approx(104)
    p = HeaterSet("p", HeaterKind.PROPANE, 10, 1.0)
    assert p.fuel_unit == "kg"


def test_overrides():
    h = stacks(kw_each=10, fuel_per_h_each=1)
    assert h.kw == 400
    assert h.fuel_per_h == 40


def test_rise_capped_by_inversion():
    h = stacks()
    assert h.expected_rise_c(3.0) == pytest.approx(0.012 * 104)
    assert h.expected_rise_c(0.0) == pytest.approx(0.5)
    assert h.expected_rise_c(None) == pytest.approx(0.5)


def test_light_and_stay_off():
    assert decide(stacks(), cond(CRIT + 0.3), None).verdict is Verdict.START
    assert decide(stacks(), cond(CRIT + 3), None).verdict is Verdict.STAY_OFF


def test_sparse_heaters_warn():
    d = decide(stacks(count=10), cond(CRIT), None)
    assert d.warnings


def test_burn_limit():
    h = stacks(burn_limit=timedelta(hours=6))
    d = decide(h, cond(CRIT - 1), NOW - timedelta(hours=7))
    assert d.verdict is Verdict.STOP
    assert "refill" in d.warnings[-1]


def test_put_out_after_sunrise_only():
    assert decide(stacks(), cond(CRIT + 2), NOW - timedelta(hours=1)).verdict is Verdict.KEEP_RUNNING
    late = SUNRISE + timedelta(minutes=10)
    assert decide(stacks(), cond(CRIT + 2, at=late), NOW).verdict is Verdict.STOP
    assert decide(stacks(), cond(CRIT + 2, sunrise=None), NOW).verdict is Verdict.STOP


def test_custom_rules():
    d = decide(stacks(), cond(CRIT + 1.0), None, HeaterRules(light_margin_c=1.2))
    assert d.verdict is Verdict.START


def test_fuel_needed():
    assert fuel_needed(stacks(), NOW, NOW + timedelta(hours=5)) == pytest.approx(520)
    with pytest.raises(ValueError):
        fuel_needed(stacks(), NOW, NOW)
