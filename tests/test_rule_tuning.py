from datetime import timedelta

import pytest
from sqlalchemy import select

from budline.config import FarmFileError, parse_farm
from budline.config.farm_file import review
from budline.db import load_blocks, sync_farm
from budline.db.models import EquipmentRow
from budline.engine import EvaluationContext, StageState, evaluate_block
from budline.equipment import SprinklerRules, SprinklerZone, Verdict, WindMachine, WindRules, codec
from budline.equipment import rules as rules_mod
from budline.equipment.heater import HeaterKind, HeaterRules, HeaterSet
from tests.factories import FROST_NIGHT, make_block, trailing_series

BASE = {"name": "T", "lat": 46.0, "lon": -120.0}


def farm(farm_rules=None, **block):
    section = {**BASE, **({"rules": farm_rules} if farm_rules else {})}
    b = {"id": "a", "name": "A", "crop": "apple", "area_ha": 4, **block}
    return parse_farm({"farm": section, "blocks": [b]})


def test_rules_dict_roundtrip():
    r = WindRules(start_margin_c=0.5, hold_after_sunrise=timedelta(minutes=45))
    d = rules_mod.to_dict(r)
    assert d["hold_after_sunrise_min"] == 45
    assert rules_mod.from_dict(WindRules, d) == r
    with pytest.raises(ValueError, match="unknown rule"):
        rules_mod.from_dict(WindRules, {"warp": 1})


def test_layered_keeps_later_values_and_drops_none():
    assert rules_mod.layered({"a": 1, "b": 2}, None, {"b": 3, "c": None}) == {"a": 1, "b": 3}


@pytest.mark.parametrize(
    "item",
    [
        WindMachine("w", rules=WindRules(min_inversion_c=0.6)),
        SprinklerZone("z", 2, 3, rules=SprinklerRules(stop_wet_bulb_margin_c=1.0)),
        HeaterSet("h", HeaterKind.PROPANE, 40, 1, rules=HeaterRules(light_margin_c=1.0)),
        WindMachine("plain"),
    ],
)
def test_codec_carries_rules(item):
    spec = codec.to_spec(item)
    assert ("rules" in spec) == (item.rules is not None)
    assert codec.from_spec(codec.kind_of(item), codec.code_of(item), spec) == item


def test_farm_defaults_and_machine_override():
    f = farm(
        {"wind_machine": {"start_margin_c": 1.5, "min_inversion_c": 0.8}},
        wind_machines=[{"id": "w1"}, {"id": "w2", "rules": {"start_margin_c": 0.5}}],
    )
    w1, w2 = f.blocks["a"].wind_machines
    assert (w1.rules.start_margin_c, w1.rules.min_inversion_c) == (1.5, 0.8)
    assert (w2.rules.start_margin_c, w2.rules.min_inversion_c) == (0.5, 0.8)


def test_untuned_equipment_has_no_rules():
    f = farm(wind_machines=[{"id": "w"}], heaters=[{"id": "h", "kind": "propane", "count": 30, "area_ha": 1}])
    assert f.blocks["a"].wind_machines[0].rules is None
    assert f.blocks["a"].heaters[0].rules is None


@pytest.mark.parametrize(
    ("block", "fragment"),
    [
        ({"wind_machines": [{"id": "w", "rules": {"start_margin_c": 9}}]}, "wind_machines[0].rules.start_margin_c"),
        ({"wind_machines": [{"id": "w", "rules": {"blade_pitch": 2}}]}, "wind_machines[0].rules.blade_pitch"),
        ({"sprinkler_zones": [{"id": "z", "area_ha": 1, "rate_mm_h": 3, "rules": {"ice_load_warn_mm": 0}}]},
         "sprinkler_zones[0].rules.ice_load_warn_mm"),
    ],
)
def test_bad_rules_point_at_the_key(block, fragment):
    with pytest.raises(FarmFileError) as exc:
        farm(**block)
    assert any(fragment in p for p in exc.value.problems), exc.value.problems


def test_bad_farm_default_rejected():
    with pytest.raises(FarmFileError) as exc:
        farm({"heater": {"out_margin_c": -3}})
    assert any("farm.rules.heater.out_margin_c" in p for p in exc.value.problems)


def test_tuned_rules_change_the_decision_and_show_in_payload():
    stations = {"st-a": trailing_series("st-a", [2.0, 0.2], upper_delta=0.7, wind=0.3)}
    ctx = EvaluationContext(FROST_NIGHT)
    stock = evaluate_block(make_block(wind_machines=(WindMachine("wm"),)), StageState("full_bloom"), stations, ctx)
    assert stock.decisions["wm"].verdict is Verdict.STAY_OFF
    tuned_machine = WindMachine("wm", rules=WindRules(start_margin_c=3.0, min_inversion_c=0.5))
    tuned = evaluate_block(make_block(wind_machines=(tuned_machine,)), StageState("full_bloom"), stations, ctx)
    assert tuned.decisions["wm"].verdict is Verdict.START
    payload = tuned.to_payload()["decisions"]["wm"]["rules"]
    assert payload["start_margin_c"] == 3.0
    assert payload["hold_after_sunrise_min"] == 30
    assert stock.to_payload()["decisions"]["wm"]["rules"]["start_margin_c"] == 1.0


def test_explicit_rules_still_win_over_machine_rules():
    from budline.equipment import wind_machine as wm
    from tests.factories import conditions

    m = WindMachine("wm", rules=WindRules(start_margin_c=0.1))
    cond = conditions(-1.5, inversion_c=2.0, wind_mps=0.5)
    assert wm.decide(m, cond, None).verdict is Verdict.STAY_OFF
    assert wm.decide(m, cond, None, WindRules(start_margin_c=2.0)).verdict is Verdict.START


def test_rules_survive_sync_and_reload(db):
    f = farm({"sprinkler_zone": {"stop_wet_bulb_margin_c": 1.0}},
             sprinkler_zones=[{"id": "z", "area_ha": 1, "rate_mm_h": 3}])
    with db.transaction() as s:
        farm_id = sync_farm(s, f).farm_id
        spec = s.scalar(select(EquipmentRow.spec).where(EquipmentRow.code == "z"))
        assert spec["rules"]["stop_wet_bulb_margin_c"] == 1.0
    with db.transaction() as s:
        zone = load_blocks(s, farm_id)["a"].sprinkler_zones[0]
    assert zone.rules.stop_wet_bulb_margin_c == 1.0
    assert zone.rules.min_after_sunrise == timedelta(minutes=45)


def test_retuning_is_a_sync_update(db):
    with db.transaction() as s:
        sync_farm(s, farm(wind_machines=[{"id": "w"}]))
    with db.transaction() as s:
        report = sync_farm(s, farm(wind_machines=[{"id": "w", "rules": {"max_wind_mps": 3.0}}]))
    assert "equipment:w" in report.updated


@pytest.mark.parametrize(
    ("block", "fragment"),
    [
        ({"wind_machines": [{"id": "w", "rules": {"start_margin_c": 4}}]}, "burns fuel"),
        ({"wind_machines": [{"id": "w", "rules": {"stop_margin_c": 0.5, "start_margin_c": 1.0}}]}, "cycle"),
        ({"wind_machines": [{"id": "w", "rules": {"lockout_wind_mps": 2.0}}]}, "lockout"),
        ({"sprinkler_zones": [{"id": "z", "area_ha": 1, "rate_mm_h": 3,
                               "rules": {"stop_wet_bulb_margin_c": -0.5}}]}, "wet bulb"),
        ({"sprinkler_zones": [{"id": "z", "area_ha": 1, "rate_mm_h": 3, "rules": {"min_after_sunrise_min": 5}}]},
         "15 minutes"),
        ({"heaters": [{"id": "h", "kind": "propane", "count": 40, "area_ha": 1,
                       "rules": {"out_margin_c": 0.2, "light_margin_c": 1.0}}]}, "flicker"),
    ],
)
def test_farm_check_flags_risky_rules(block, fragment):
    found = [f for f in review(farm(**block)) if f.where.endswith(".rules")]
    assert found and fragment in found[0].message


def test_sane_rules_raise_nothing():
    f = farm(wind_machines=[{"id": "w", "rules": {"start_margin_c": 1.2, "stop_margin_c": 1.8}}])
    assert not [x for x in review(f) if x.where.endswith(".rules")]


def test_cli_farm_rules(cli, tmp_path):
    p = tmp_path / "f.toml"
    p.write_text(
        '[farm]\nname = "R"\nlat = 46\nlon = -120\n'
        '[farm.rules.wind_machine]\nstart_margin_c = 1.4\n'
        '[[blocks]]\nid = "a"\nname = "A"\ncrop = "apple"\narea_ha = 4\n'
        '  [[blocks.wind_machines]]\n  id = "w1"\n'
        '  [[blocks.sprinkler_zones]]\n  id = "z1"\n  area_ha = 1\n  rate_mm_h = 3\n'
    )
    out = cli("farm", "rules", str(p)).output
    assert "a/w1 (wind_machine, tuned): start_margin_c=1.4" in out
    assert "a/z1 (sprinkler_zone, default): start_margin_c=1" in out
    bad = tmp_path / "g.toml"
    bad.write_text('[farm]\nname = "R"\nlat = 46\nlon = -120\n[farm.rules.wind_machine]\nwarp = 2\n')
    assert cli("farm", "rules", str(bad), ok=False).exit_code == 2
